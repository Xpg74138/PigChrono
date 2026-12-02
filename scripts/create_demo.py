#!/usr/bin/env python3
"""Create a small synthetic frame/SEG dataset without downloading private images."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from PIL import Image, ImageDraw


def create_demo(output: Path, frame_count: int = 75):
    output = output.expanduser().resolve()
    if output.exists() and any(output.iterdir()):
        raise ValueError("Output directory is not empty; no existing data was changed.")
    if not 1 <= frame_count <= 1000:
        raise ValueError("Frame count must be between 1 and 1000.")
    output.mkdir(parents=True, exist_ok=True)
    for index in range(frame_count):
        image = Image.new("RGB", (960, 540), "#e0e5ea")
        draw = ImageDraw.Draw(image)
        for x in range(0, 960, 60):
            draw.line((x, 0, x, 540), fill="#c8cfd7")
        for y in range(0, 540, 60):
            draw.line((0, y, 960, y), fill="#c8cfd7")
        shapes = []
        for instance, x, y, color in (
            (1, 90 + index * 2, 105, "#f3b8b4"),
            (2, 420, 300, "#e0a59e"),
            (3, 735, 90, "#f4c5bb"),
        ):
            points = [
                [x, y + 20],
                [x + 25, y],
                [x + 115, y],
                [x + 140, y + 30],
                [x + 130, y + 75],
                [x + 25, y + 80],
                [x, y + 60],
            ]
            draw.polygon(points, fill=color, outline="#955e5b", width=3)
            draw.ellipse((x + 100, y + 15, x + 150, y + 60), fill=color, outline="#955e5b")
            draw.ellipse((x + 130, y + 25, x + 145, y + 45), fill="#ce8585")
            shapes.append(dict(label="pig", group_id=instance, shape_type="polygon", points=points))
        for label, instance, points, color in (
            ("drinker", "D1", [[870, 110], [920, 110], [920, 150], [870, 150]], "#45d5ef"),
            ("feeder", "F1", [[800, 350], [930, 350], [930, 455], [800, 455]], "#ff86bf"),
        ):
            draw.polygon(points, fill=color, outline="#566477", width=3)
            shapes.append(dict(label=label, group_id=instance, shape_type="polygon", points=points))
        draw.text((18, 510), "SYNTHETIC DEMO - not real animal observations", fill="#334155")
        image.save(output / f"frame_{index:06d}.jpg")
        payload = dict(imageWidth=960, imageHeight=540, shapes=shapes)
        (output / f"frame_{index:06d}.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    return output


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("workspace/demo/frames"))
    parser.add_argument("--frames", type=int, default=75)
    args = parser.parse_args(argv)
    try:
        print(create_demo(args.output, args.frames))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
