#!/usr/bin/env python3
"""Build custom wake assets from a verified backup, preserving fonts and images.

Uses the existing runtime MultiNet support; never writes a device or changes an app image.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import struct
import tempfile

from build_default_assets import pack_models

HEADER = struct.Struct("<III")
ENTRY = struct.Struct("<32sIIHH")


@dataclass
class Asset:
    data: bytes
    width: int = 0
    height: int = 0


def unpack_assets(blob):
    if len(blob) < HEADER.size:
        raise ValueError("Incomplete asset header")
    count, checksum, length = HEADER.unpack_from(blob)
    table_size = count * ENTRY.size
    if not 0 < count <= 1024 or table_size > length or length > len(blob) - HEADER.size:
        raise ValueError("Invalid asset bounds")
    body = blob[HEADER.size:HEADER.size + length]
    if sum(body) & 0xffff != checksum:
        raise ValueError("Asset checksum mismatch")
    assets = {}
    for i in range(count):
        raw, size, offset, width, height = ENTRY.unpack_from(body, i * ENTRY.size)
        name = raw.rstrip(b"\x00").decode("utf-8")
        start = table_size + offset
        if not name or name in assets or start < table_size or start + 2 + size > len(body):
            raise ValueError("Invalid asset entry")
        if body[start:start + 2] != b"ZZ":
            raise ValueError("Invalid asset magic")
        assets[name] = Asset(body[start + 2:start + 2 + size], width, height)
    return assets


def pack_assets(assets):
    table, data = bytearray(), bytearray()
    for name, asset in assets.items():
        encoded = name.encode("utf-8")
        if not encoded or len(encoded) > 31:
            raise ValueError("Asset filename is too long")
        table.extend(ENTRY.pack(encoded, len(asset.data), len(data), asset.width, asset.height))
        data.extend(b"ZZ" + asset.data)
    body = bytes(table + data)
    return HEADER.pack(len(assets), sum(body) & 0xffff, len(body)) + body


def unpack_models(blob):
    if len(blob) < 4:
        raise ValueError("Incomplete SR model header")
    count, = struct.unpack_from("<I", blob)
    if not 0 < count <= 32:
        raise ValueError("Invalid SR model count")
    models, cursor = {}, 4
    for _ in range(count):
        if cursor + 36 > len(blob):
            raise ValueError("Incomplete SR model table")
        raw, files = struct.unpack_from("<32sI", blob, cursor)
        name, cursor = raw.rstrip(b"\x00").decode(), cursor + 36
        if not name or name in models or not 0 < files <= 32:
            raise ValueError("Invalid SR model entry")
        models[name] = {}
        for _ in range(files):
            if cursor + 40 > len(blob):
                raise ValueError("Incomplete SR model file table")
            raw, offset, size = struct.unpack_from("<32sII", blob, cursor)
            filename, cursor = raw.rstrip(b"\x00").decode(), cursor + 40
            if not filename or filename in models[name] or offset + size > len(blob):
                raise ValueError("Invalid SR model file bounds")
            models[name][filename] = blob[offset:offset + size]
    return models


def build(base_assets, model_dir, config, capacity):
    pinyin, display = config["pinyin"], config["display"]
    threshold, duration = config.get("threshold", .2), config.get("duration_ms", 4000)
    if not pinyin or not display or any(c not in "abcdefghijklmnopqrstuvwxyz " for c in pinyin):
        raise ValueError("Wake phrase must use lowercase, space-separated pinyin")
    if not .01 <= threshold <= .99 or not 1000 <= duration <= 8000:
        raise ValueError("Invalid detection threshold or duration")
    assets = unpack_assets(base_assets)
    index = json.loads(assets["index.json"].data)
    model_asset = index.get("srmodels")
    if not isinstance(model_asset, str) or model_asset not in assets:
        raise ValueError("No existing SR model asset")
    models = unpack_models(assets[model_asset].data)
    # The runtime selects MultiNet when present. Preserve auxiliary NS/VAD models.
    models = {name: files for name, files in models.items() if not name.startswith(("wn", "mn"))}
    if not model_dir.name.startswith("mn") or "cn" not in model_dir.name:
        raise ValueError("Expected a Chinese MultiNet model directory")
    models[model_dir.name] = {p.name: p.read_bytes() for p in model_dir.iterdir() if p.is_file()}
    if not models[model_dir.name]:
        raise ValueError("Empty MultiNet directory")
    # ESP-SR's movemodel.py packages fst alongside both MultiNet 6 and 7.
    # Omitting it sends the native loader down its filesystem fallback with
    # no base path when models are memory mapped from the assets partition.
    fst_dir = model_dir.parent / "fst"
    if not fst_dir.is_dir() or not (fst_dir / "commands_cn.txt").is_file():
        raise ValueError("MultiNet requires its sibling fst/commands_cn.txt resource")
    models["fst"] = {p.name: p.read_bytes() for p in fst_dir.iterdir() if p.is_file()}
    with tempfile.TemporaryDirectory(prefix="stackbridge-wake-models-") as temporary:
        root = Path(temporary)
        for name, files in models.items():
            if Path(name).name != name:
                raise ValueError("Invalid model name")
            (root / name).mkdir()
            for filename, data in files.items():
                if Path(filename).name != filename:
                    raise ValueError("Invalid model filename")
                (root / name / filename).write_bytes(data)
        pack_models(str(root), "srmodels.bin")
        assets[model_asset] = Asset((root / "srmodels.bin").read_bytes())
    index["multinet_model"] = {"language": "cn", "duration": duration, "threshold": threshold,
        "commands": [{"command": pinyin, "text": display, "action": "wake"}]}
    assets["index.json"] = Asset(json.dumps(index, ensure_ascii=False, separators=(",", ":")).encode())
    result = pack_assets(assets)
    if len(result) > capacity:
        raise ValueError(f"Wake assets need {len(result)} bytes; partition capacity is {capacity}")
    verified = unpack_assets(result)
    original = unpack_assets(base_assets)
    preserved = [name for name in original if name not in {"index.json", model_asset}]
    if any(verified[name] != original[name] for name in preserved):
        raise ValueError("Non-speech assets changed")
    return result, {"display": display, "pinyin": pinyin, "threshold": threshold, "duration_ms": duration,
        "models": list(models), "preserved_assets": len(preserved), "size": len(result),
        "sha256": hashlib.sha256(result).hexdigest()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-assets", type=Path, required=True)
    parser.add_argument("--model-dir", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--capacity", type=lambda s: int(s, 0), default=0x800000)
    args = parser.parse_args()
    blob, manifest = build(args.base_assets.read_bytes(), args.model_dir, json.loads(args.config.read_text()), args.capacity)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(blob)
    args.output.with_suffix(".json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
    print(json.dumps(manifest, ensure_ascii=False))


if __name__ == "__main__":
    main()
