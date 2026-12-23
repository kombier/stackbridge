"""Generate explicitly labelled local voice-clone previews without changing the assistant.

Run with speech/.venv/bin/python. Models must already be installed locally.
Reference recordings and generated previews belong in the ignored runtime directory.
"""
import argparse
import hashlib
from importlib.metadata import version
import json
import os
from pathlib import Path
import time
import wave

SAMPLES = (
    "你好，我是白老板。现在可以开始工作了。",
    "已新建一个会话。你想先处理什么事情？",
    "任务已经取消了。还有什么需要我帮忙的吗？",
)


def main():
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, default=root / "runtime/models/qwen3-tts-1.7b-base-8bit")
    parser.add_argument("--reference", type=Path, required=True)
    parser.add_argument("--reference-text", required=True, help="Exact transcript of the reference recording")
    parser.add_argument("--text", action="append", help="Repeat for multiple preview sentences")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()
    if not args.model.is_dir() or not args.reference.is_file():
        parser.error("A local Base model and reference audio are required")
    if not args.reference_text.strip():
        parser.error("Reference transcript must not be empty")
    texts = args.text or SAMPLES
    if any(not text.strip() or len(text) > 150 for text in texts):
        parser.error("Each preview sentence must contain 1..150 characters")
    if args.output.exists() and any(args.output.iterdir()):
        parser.error("Use an empty output directory to preserve earlier previews")
    args.output.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.environ["HF_HUB_OFFLINE"] = "1"
    import mlx.core as mx
    import numpy as np
    from mlx_audio.tts.utils import load_model

    model = load_model(str(args.model.resolve()))
    if model.config.tts_model_type != "base":
        raise ValueError("Voice cloning requires a Base model")
    report = {
        "synthetic_voice_clone": True,
        "human_listening_accepted": False,
        "assistant_configuration_changed": False,
        "mlx_audio": version("mlx-audio"),
        "model": str(args.model.resolve()),
        "reference": str(args.reference.resolve()),
        "reference_sha256": hashlib.sha256(args.reference.read_bytes()).hexdigest(),
        "reference_text": args.reference_text,
        "seed": args.seed,
        "temperature": .7,
        "max_tokens": 600,
        "samples": [],
    }
    try:
        for i, text in enumerate(texts):
            mx.random.seed(args.seed)
            started = time.monotonic()
            pcm = bytearray()
            first_pcm = None
            for chunk in model.generate(text=text, ref_audio=str(args.reference.resolve()),
                    ref_text=args.reference_text, lang_code="chinese", stream=True,
                    streaming_interval=.32, max_tokens=600, temperature=.7, verbose=False):
                if chunk.sample_rate != 24000:
                    raise ValueError("Unexpected clone sample rate")
                if first_pcm is None:
                    first_pcm = time.monotonic() - started
                samples = np.asarray(chunk.audio)
                if not np.isfinite(samples).all():
                    raise ValueError("Invalid generated audio")
                pcm.extend((np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes())
            duration = len(pcm) / 48000
            if not 0 < duration < 25:
                raise ValueError("Preview duration is outside 0..25 seconds; inspect the reference and generation")
            filename = f"ai-voice-clone-{i + 1}.wav"
            path = args.output / filename
            with wave.open(str(path), "wb") as output:
                output.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
                output.writeframes(pcm)
            path.chmod(0o600)
            row = {"file": filename, "text": text, "duration_s": duration,
                   "first_pcm_s": first_pcm, "generation_s": time.monotonic() - started}
            report["samples"].append(row)
            print(json.dumps(row, ensure_ascii=False), flush=True)
    finally:
        path = args.output / "report.json"
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        path.chmod(0o600)


if __name__ == "__main__":
    main()
