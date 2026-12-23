#!/usr/bin/env python3
"""Render the community's simple M5Stack Avatar face as the 14 existing frames.

Eye masks and mouth proportions adapt m5stack-avatar's MIT Eye.cpp/Mouth.cpp:
https://github.com/meganetaaan/m5stack-avatar/tree/7a90083edd9bbdc1a52ea13afe4d5c3b7fc7bfa8
Copyright (c) Shinya Ishikawa. See LICENSE.m5stack-avatar.
This is a code-rendered fallback; personal artwork can replace the PNGs later.
"""
import argparse
import json
from pathlib import Path

from PIL import Image, ImageDraw

BACKGROUND = (249, 249, 244)
PRIMARY = (25, 29, 34)
FRAMES = ["idle", "happy", "thinking", "sad", "surprised", "embarrassed",
          "eyes_open", "eyes_half", "eyes_closed", "mouth_closed", "mouth_half",
          "mouth_open", "mouth_e", "mouth_u"]


def render(name):
    image = Image.new("RGB", (320, 240), BACKGROUND)
    draw = ImageDraw.Draw(image)
    for left, x in [(True, 110), (False, 210)]:
        y, radius = 94, 19
        if name == "thinking":
            x, y = x + 5, y - 4
        if name == "surprised":
            radius = 23
        bounds = (x - radius, y - radius, x + radius, y + radius)
        if name == "eyes_closed":
            draw.rectangle((x - radius, y - 2, x + radius, y + 2), fill=PRIMARY)
        elif name == "happy":
            draw.arc(bounds, 190, 350, fill=PRIMARY, width=6)
        else:
            draw.ellipse(bounds, fill=PRIMARY)
            if name in ("eyes_half", "embarrassed"):
                draw.rectangle((x - radius - 1, y - radius - 1, x + radius + 1, y - 1), fill=BACKGROUND)
            if name == "sad":
                corner = x - radius if left else x + radius
                draw.polygon([(x - radius, y - radius), (x + radius, y - radius),
                              (corner, y + 3)], fill=BACKGROUND)
    ratio = {"mouth_half": .4, "mouth_open": 1, "mouth_e": .25,
             "mouth_u": .8, "surprised": .85, "happy": .25}.get(name, 0)
    width, height = int(58 - 27 * ratio), int(4 + 28 * ratio)
    draw.rectangle((160 - width // 2, 158 - height // 2, 160 + width // 2, 158 + height // 2), fill=PRIMARY)
    if name == "embarrassed":
        for x in (78, 242):
            draw.ellipse((x - 12, 125, x + 12, 133), fill=(235, 171, 181))
    return image


def main():
    root = Path(__file__).resolve().parents[3]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=root / "runtime/avatars/community")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    for name in FRAMES:
        render(name).save(args.output / (name + ".png"))
    (args.output / "source.json").write_text(json.dumps({"source": "meganetaaan/m5stack-avatar",
        "revision": "7a90083edd9bbdc1a52ea13afe4d5c3b7fc7bfa8", "license": "MIT", "frames": FRAMES}, indent=2) + "\n")
    print(f"Rendered {len(FRAMES)} community face frames in {args.output}")


if __name__ == "__main__":
    main()
