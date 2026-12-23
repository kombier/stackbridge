"""Persistent MLX speech worker. Stdout is JSONL; inference stays on one thread."""
from __future__ import annotations

import base64
import json
import math
import queue
import re
import sys
import threading
import time
from pathlib import Path
import wave


def tts_token_budget(text):
    """Allow slow speech, while keeping a short acknowledgement below 5.2 s.

    This model generates 12.5 acoustic frames per second. Half a second per
    non-punctuation character plus two seconds leaves headroom for pauses.
    """
    characters = len(re.sub(r"[\W_]", "", text))
    return min(3000, max(64, math.ceil((characters * .5 + 2) * 12.5)))


def tts_chunks(model, request):
    budget = tts_token_budget(request["text"])
    generator = model.generate_custom_voice(text=request["text"], speaker=request.get("speaker", "Serena"),
        instruct=request.get("instruct"), language="Chinese", stream=True, streaming_interval=.32,
        max_tokens=budget, temperature=.9, verbose=False)
    tokens = 0
    try:
        for chunk in generator:
            tokens += chunk.token_count
            if tokens >= budget:
                raise RuntimeError(f"TTS generation_limit reached ({budget} acoustic tokens)")
            yield chunk
    finally:
        generator.close()


def main():
    import argparse
    import numpy as np
    from mlx_audio.stt.utils import load_model as load_asr
    from mlx_audio.tts.utils import load_model as load_tts

    parser = argparse.ArgumentParser()
    parser.add_argument("--asr-model", required=True)
    parser.add_argument("--tts-model", required=True)
    args = parser.parse_args()
    requests = queue.Queue()
    cancelled = set()
    active = None

    def read():
        for line in sys.stdin:
            request = json.loads(line)
            if request.get("method") == "cancel":
                cancelled.add(request["target"])
            else:
                request["received_at"] = time.monotonic()
                requests.put(request)
        if active:
            cancelled.add(active)
        requests.put(None)

    threading.Thread(target=read, daemon=True).start()
    # Loaded once. Existing local weights only; no cloud fallback or implicit download.
    asr, tts = load_asr(args.asr_model), load_tts(args.tts_model)

    def emit(request_id, **fields):
        print(json.dumps({"id": request_id, **fields}, ensure_ascii=False), flush=True)

    while (request := requests.get()) is not None:
        active = request["id"]
        diagnostic = None
        diagnostic_audio = None
        diagnostic_path = None
        try:
            if active in cancelled:
                continue
            method = request["method"]
            if method == "health":
                from importlib.metadata import version
                emit(active, result={"ready": True, "sample_rate": 24000, "mlx_audio": version("mlx-audio"),
                    "asr_model": args.asr_model, "tts_model": args.tts_model, "language": "Chinese",
                    "tts_temperature": .9, "tts_budget": "text_length_v1"})
            elif method == "asr":
                pcm = base64.b64decode(request["pcm"], validate=True)
                audio = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
                result = asr.generate(audio, language="Chinese", temperature=0, max_tokens=256,
                    hotwords=["StackBridge", "Hermes", "Telegram", "会话", "对话"])
                if active not in cancelled:
                    emit(active, result={"text": result.text})
            elif method == "tts":
                started = time.monotonic()
                if request.get("diagnostic_audio"):
                    path = Path(request["diagnostic_audio"])
                    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                    diagnostic_audio = wave.open(str(path), "wb")
                    diagnostic_audio.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
                    diagnostic_audio.writeframes(b"")
                    path.chmod(0o600)
                    diagnostic_path = path.with_suffix(".json")
                    diagnostic = {"request_id": active, "text": request["text"],
                        "speaker": request.get("speaker", "Serena"), "instruct": request.get("instruct"),
                        "language": "Chinese", "temperature": .9, "max_tokens": tts_token_budget(request["text"]),
                        "queue_wait_seconds": started - request["received_at"],
                        "started_at": time.time(), "status": "generating", "audio_seconds": 0.0}
                for chunk in tts_chunks(tts, request):
                    if active in cancelled:
                        break
                    samples = np.clip(np.asarray(chunk.audio), -1, 1)
                    pcm = (samples * 32767).astype("<i2").tobytes()
                    if diagnostic_audio:
                        diagnostic_audio.writeframes(pcm)
                        diagnostic["audio_seconds"] += len(pcm) / 48000
                    emit(active, pcm=base64.b64encode(pcm).decode(), sample_rate=chunk.sample_rate,
                         generation_seconds=time.monotonic() - started)
                if diagnostic:
                    diagnostic["status"] = "cancelled" if active in cancelled else "completed"
            else:
                raise ValueError("unknown speech method")
        except Exception as exc:
            if diagnostic:
                diagnostic["status"], diagnostic["error"] = "failed", f"{type(exc).__name__}: {exc}"
            emit(active, error=f"{type(exc).__name__}: {exc}")
        finally:
            if diagnostic_audio:
                diagnostic_audio.close()
                diagnostic["generation_seconds"] = time.monotonic() - started
                diagnostic_path.write_text(json.dumps(diagnostic, ensure_ascii=False, indent=2) + "\n")
                diagnostic_path.chmod(0o600)
            emit(active, done=True)
            cancelled.discard(active)
            active = None


if __name__ == "__main__":
    main()
