"""Private, bounded JSONL records for tracing one voice turn across async tasks."""
from contextvars import ContextVar
from datetime import datetime, timezone
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import struct
import time
import wave

trace_id = ContextVar("stackbridge_trace_id", default=None)


class PrivateHandler(RotatingFileHandler):
    def _open(self):
        descriptor = os.open(self.baseFilename, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        os.fchmod(descriptor, 0o600)
        return os.fdopen(descriptor, "a", encoding="utf-8")


class EventJournal:
    def __init__(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.handler = PrivateHandler(path, maxBytes=10 * 1024 * 1024, backupCount=9, encoding="utf-8")
        self.handler.setFormatter(logging.Formatter("%(message)s"))

    def write(self, event, **fields):
        row = {"at": datetime.now(timezone.utc).isoformat(), "event": event, **fields}
        self.handler.handle(logging.makeLogRecord({"msg": json.dumps(row, ensure_ascii=False), "levelno": logging.INFO}))

    def close(self):
        self.handler.close()


class AudioCapture:
    """PCM plus original Opus packets and their wall/monotonic timestamps.

    Packets use a four-byte big-endian byte length followed by the packet.
    PCM WAV headers are updated on every write, including partial recordings.
    """
    def __init__(self, directory, name, sample_rate):
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = directory / (name + ".wav")
        self.wave = wave.open(str(self.path), "wb")
        self.wave.setparams((1, 2, sample_rate, 0, "NONE", "not compressed"))
        self.wave.writeframes(b"")
        self.path.chmod(0o600)
        self.packets = self.packet_log = None
        self.directory, self.name = directory, name
        self.packet_count = self.packet_bytes = 0

    def pcm(self, data):
        self.wave.writeframes(data)

    def packet(self, data):
        if self.packets is None:
            self.packets = open(self.directory / (self.name + ".opus-frames.bin"), "wb")
            self.packet_log = open(self.directory / (self.name + ".packets.jsonl"), "w")
            os.fchmod(self.packets.fileno(), 0o600)
            os.fchmod(self.packet_log.fileno(), 0o600)
        self.packets.write(struct.pack(">I", len(data)) + data)
        self.packets.flush()
        self.packet_log.write(json.dumps({"at": time.time(), "monotonic": time.monotonic(),
            "index": self.packet_count, "offset": self.packet_bytes, "bytes": len(data)}) + "\n")
        self.packet_log.flush()
        self.packet_count += 1
        self.packet_bytes += 4 + len(data)

    def close(self):
        self.wave.close()
        if self.packets is not None:
            self.packets.close()
            self.packet_log.close()


def read_opus_packets(path):
    """Read a captured packet stream for offline decoding; never sends audio."""
    with open(path, "rb") as stream:
        while header := stream.read(4):
            if len(header) != 4:
                raise ValueError("Truncated Opus packet length")
            size = struct.unpack(">I", header)[0]
            packet = stream.read(size)
            if len(packet) != size:
                raise ValueError("Truncated Opus packet")
            yield packet
