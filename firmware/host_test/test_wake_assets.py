import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from wake_assets import Asset, build, pack_assets, unpack_assets, unpack_models


class WakeAssetsTest(unittest.TestCase):
    def test_asset_roundtrip_preserves_dimensions_and_checks_corruption(self):
        assets = {"index.json": Asset(b"{}"), "face.bin": Asset(b"image payload", 320, 240)}
        packed = pack_assets(assets)
        self.assertEqual(unpack_assets(packed), assets)
        broken = bytearray(packed)
        broken[-1] ^= 1
        with self.assertRaisesRegex(ValueError, "checksum"):
            unpack_assets(broken)

    def test_replaces_wake_model_and_preserves_display_assets(self):
        with tempfile.TemporaryDirectory() as path:
            model = Path(path) / "mn6_cn"
            model.mkdir()
            (model / "mn6_data").write_bytes(b"model data")
            fst = Path(path) / "fst"
            fst.mkdir()
            (fst / "commands_cn.txt").write_bytes(b"command resources")
            sr = struct.pack("<I32sI32sII", 1, b"wn_old", 1, b"data", 80, 3) + b"old"
            original = {"index.json": Asset(json.dumps({"version": 1, "srmodels": "srmodels.bin"}).encode()),
                        "srmodels.bin": Asset(sr), "font.bin": Asset(b"font bytes", 20, 20)}
            config = {"pinyin": "bai lao ban qi lai gan huo le", "display": "白老板，起来干活了"}
            result, manifest = build(pack_assets(original), model, config, 1024 * 1024)
            assets = unpack_assets(result)
            self.assertEqual(assets["font.bin"], original["font.bin"])
            index = json.loads(assets["index.json"].data)
            self.assertEqual(index["multinet_model"]["commands"][0]["text"], config["display"])
            self.assertEqual(manifest["models"], ["mn6_cn", "fst"])
            self.assertEqual(unpack_models(assets["srmodels.bin"].data)["fst"]["commands_cn.txt"],
                             b"command resources")
            with self.assertRaisesRegex(ValueError, "capacity"):
                build(pack_assets(original), model, config, 100)
            (fst / "commands_cn.txt").unlink()
            with self.assertRaisesRegex(ValueError, "fst/commands_cn.txt"):
                build(pack_assets(original), model, config, 1024 * 1024)


if __name__ == "__main__":
    unittest.main()
