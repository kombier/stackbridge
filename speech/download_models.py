"""Explicit model installation; the running assistant never downloads a model."""
import hashlib
import argparse
import json
from pathlib import Path
import urllib.request

from huggingface_hub import snapshot_download


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--voice-clone", action="store_true", help="Also install the optional Base voice-cloning model")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    manifest = json.loads(Path(__file__).with_name("model_sources.json").read_text())
    models = root / "runtime/models"
    models.mkdir(parents=True, exist_ok=True)
    for key in ("asr", "tts") + (("tts_clone",) if args.voice_clone else ()):
        source = manifest[key]
        snapshot_download(source["repo_id"], revision=source["revision"], local_dir=models / source["directory"])
    vad = manifest["vad"]
    with urllib.request.urlopen(vad["url"], timeout=60) as response:
        data = response.read()
    if hashlib.sha256(data).hexdigest() != vad["sha256"]:
        raise RuntimeError("VAD model checksum mismatch")
    (models / vad["directory"]).write_bytes(data)
    print("Pinned local speech models are installed")


if __name__ == "__main__":
    main()
