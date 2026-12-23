"""Check local TTS intelligibility through the worker and device Opus format.

Uses synthetic speech only. Does not record a microphone, contact Hermes, or play audio.
Run with gateway/.venv/bin/python; the configured speech worker owns MLX inference.
"""
import argparse
import asyncio
import base64
import json
from pathlib import Path
import re
import sys
import time
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "gateway"))
from stackchan_mcp.assistant.process import JSONWorker
from stackchan_mcp.cli import _ensure_libopus_findable
from stackchan_mcp.stt.audio_utils import decode_opus_frames
from stackchan_mcp.tts.audio_utils import encode_opus_frames, resample_pcm16_linear

SAMPLES = (
    "你好，我是白老板。现在可以开始工作了。",
    "现在的音量已经调到最大了。",
    "已切换到简洁模式。",
    "任务已取消，你可以继续发出新的指令。",
)


def character_error_rate(expected, actual):
    expected, actual = (re.sub(r"[^\w]", "", s).lower() for s in (expected, actual))
    previous = list(range(len(actual) + 1))
    for i, left in enumerate(expected, 1):
        current = [i]
        for j, right in enumerate(actual, 1):
            current.append(min(current[-1] + 1, previous[j] + 1, previous[j - 1] + (left != right)))
        previous = current
    return previous[-1] / max(1, len(expected))


async def main():
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=root / "runtime/assistant.json")
    parser.add_argument("--output", type=Path, default=root / "runtime/tts-verification")
    args = parser.parse_args()
    config = json.loads(args.config.read_text())
    args.output.mkdir(parents=True, exist_ok=True, mode=0o700)
    _ensure_libopus_findable()
    worker = JSONWorker(config["speech_command"])
    report = {"synthetic_audio_only": True, "speaker": config["speaker"],
              "tts_instruct": config.get("tts_instruct", ""), "samples": []}
    try:
        await worker.call("health")
        for i, text in enumerate(SAMPLES):
            started = time.monotonic()
            pcm = bytearray()
            first_pcm = None
            async for frame in worker.stream("tts", text=text, speaker=config["speaker"],
                                              instruct=config.get("tts_instruct") or None):
                if frame["sample_rate"] != 24000:
                    raise ValueError("Unexpected TTS sample rate")
                if first_pcm is None:
                    first_pcm = time.monotonic() - started
                pcm.extend(base64.b64decode(frame["pcm"], validate=True))
            duration = len(pcm) / 48000
            # Same resampling and codec parameters used when sending audio to the robot.
            device_pcm = resample_pcm16_linear(bytes(pcm), 24000, 16000)
            decoded = decode_opus_frames(encode_opus_frames(device_pcm))
            result = await worker.call("asr", pcm=base64.b64encode(decoded).decode())
            error_rate = character_error_rate(text, result["text"])
            passed = error_rate <= .15 and 0 < duration < 15
            with wave.open(str(args.output / f"sample-{i}.wav"), "wb") as stream:
                stream.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
                stream.writeframes(decoded)
            row = {"text": text, "recognized": result["text"], "character_error_rate": error_rate,
                   "duration_s": duration, "first_pcm_s": first_pcm, "passed": passed}
            report["samples"].append(row)
            print(json.dumps(row, ensure_ascii=False), flush=True)
    finally:
        await worker.close()
        report["passed"] = len(report["samples"]) == len(SAMPLES) and all(
            row["passed"] for row in report["samples"])
        path = args.output / "report.json"
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        path.chmod(0o600)
    if not report["passed"]:
        raise SystemExit("TTS intelligibility check failed; inspect the saved report and audio")


if __name__ == "__main__":
    asyncio.run(main())
