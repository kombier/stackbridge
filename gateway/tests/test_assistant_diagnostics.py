"""Keep abnormal synthesis bounded and its originating voice turn traceable."""
import asyncio
import base64
import json
from types import SimpleNamespace

import pytest

from stackchan_mcp.assistant.journal import AudioCapture, EventJournal, read_opus_packets, trace_id
from stackchan_mcp.assistant.process import WorkerError
from stackchan_mcp.assistant.speech_worker import tts_chunks, tts_token_budget

def test_short_acknowledgement_budget_does_not_allow_a_32_second_monologue():
    assert tts_token_budget("好，我来处理。") / 12.5 < 5.2
    assert tts_token_budget("这是正常的较长中文回复。" * 8) > 500
    assert tts_token_budget("很长的回复" * 2000) == 3000


def test_exhausted_synthesis_is_reported_and_generator_is_closed():
    closed = []

    def generate(**kwargs):
        assert kwargs["max_tokens"] == 64
        try:
            for _ in range(100):
                yield SimpleNamespace(token_count=16)
        finally:
            closed.append(True)

    generator = tts_chunks(SimpleNamespace(generate_custom_voice=generate), {"text": "好，我来处理。"})
    assert sum(next(generator).token_count for _ in range(3)) == 48
    with pytest.raises(RuntimeError, match="generation_limit"):
        next(generator)
    assert closed == [True]


def test_private_journal_keeps_trace_and_rotates(tmp_path):
    path = tmp_path / "assistant-events.jsonl"
    journal = EventJournal(path)
    journal.handler.maxBytes = 200
    for i in range(20):
        journal.write("tts.failed", trace_id="turn-123", reason="generation_limit", index=i)
    journal.close()
    paths = list(tmp_path.glob("assistant-events.jsonl*"))
    assert 1 < len(paths) <= 10
    for entry in paths:
        assert entry.stat().st_mode & 0o777 == 0o600
        for line in entry.read_text().splitlines():
            row = json.loads(line)
            assert row["trace_id"] == "turn-123"
            assert row["event"] == "tts.failed"


def test_audio_archive_preserves_partial_pcm_packets_timing_and_permissions(tmp_path):
    import wave
    value = AudioCapture(tmp_path, "microphone", 16000)
    value.pcm(b"\x00\x01" * 1600)
    value.packet(b"first")
    value.packet(b"second")
    value.close()
    with wave.open(str(value.path)) as reader:
        assert reader.getframerate() == 16000
        assert reader.readframes(1600) == b"\x00\x01" * 1600
    assert list(read_opus_packets(tmp_path / "microphone.opus-frames.bin")) == [b"first", b"second"]
    rows = [json.loads(line) for line in (tmp_path / "microphone.packets.jsonl").read_text().splitlines()]
    assert [r["offset"] for r in rows] == [0, 9]
    assert rows[1]["monotonic"] >= rows[0]["monotonic"]
    assert all(p.stat().st_mode & 0o777 == 0o600 for p in tmp_path.iterdir())


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["completed", "failed", "interrupted"])
@pytest.mark.parametrize("debug", [False, True])
async def test_tts_events_retain_text_trace_and_outcome(tmp_path, monkeypatch, ending, debug):
    from unittest.mock import AsyncMock
    from stackchan_mcp.assistant.config import AssistantConfig
    from stackchan_mcp.assistant.runtime import VoiceAssistant

    value = VoiceAssistant(SimpleNamespace(esp32=SimpleNamespace(connection_for=lambda _: object())),
        AssistantConfig("robot", ["unused"], ["unused"], "unused", str(tmp_path / "state.json"), debug_capture=debug),
        native=SimpleNamespace(close=AsyncMock()), speech=SimpleNamespace(close=AsyncMock()), vad=object())
    value._face = AsyncMock()
    monkeypatch.setattr("stackchan_mcp.assistant.runtime.StreamingOpusDecoder",
        lambda: SimpleNamespace(decode_frame=lambda packet: b"\0\0" * 960))

    async def frames(*args, **kwargs):
        yield {"sample_rate": 24000, "pcm": base64.b64encode(b"\0\0" * 2400).decode(),
               "generation_seconds": .05}
        if ending == "failed":
            raise WorkerError("TTS generation_limit reached")
        if ending == "interrupted":
            raise asyncio.CancelledError()

    value.speech.stream = frames

    async def send(gateway, chunks, **kwargs):
        assert "Serena/" in kwargs["source_label"]
        async for chunk in chunks:
            assert len(chunk) == 4800
            if debug:
                for packet in (b"opus-frame-1", b"opus-frame-2"):
                    kwargs["frame_observer"](packet)

    monkeypatch.setattr("stackchan_mcp.assistant.runtime.send_pcm_stream", send)
    token = trace_id.set("spoken-turn")
    try:
        if ending == "interrupted":
            with pytest.raises(asyncio.CancelledError):
                await value._play("好，我来处理。")
        else:
            await value._play("好，我来处理。")
            assert value.state == "idle"
        rows = [json.loads(line) for line in (tmp_path / "assistant-events.jsonl").read_text().splitlines()]
        events = [row for row in rows if row["event"].startswith("tts.")]
        assert [row["event"] for row in events] == ["tts.started", "tts." + ending]
        assert all(row["trace_id"] == "spoken-turn" and row["text"] == "好，我来处理。" for row in events)
        assert events[0]["id"] == events[1]["id"]
        assert events[1]["audio_seconds"] == .1
        assert events[1]["generation_seconds"] == .05
        assert value.status()["last_tts"]["status"] == ending
        if debug:
            import wave
            directory = tmp_path / "debug/spoken-turn"
            synthesized = directory / ("tts-" + events[1]["id"] + "-synthesized.wav")
            with wave.open(str(synthesized)) as reader:
                assert reader.getnframes() == 2400
            sent = directory / ("tts-" + events[1]["id"] + "-sent.wav")
            with wave.open(str(sent)) as reader:
                assert reader.getnframes() >= 1600
            assert events[1]["sent_frames"] > 0
        else:
            assert not (tmp_path / "debug").exists()
    finally:
        trace_id.reset(token)
        await value.close()
