#!/usr/bin/env python3
"""Consolidate a single clip's event CSVs into its editable annotation JSON."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from annot_pipeline import annotation_store as store


def convert(frame_dir: Path, archive_csv: bool = False) -> dict:
    frame_dir = frame_dir.resolve(strict=True)
    if not frame_dir.is_dir():
        raise ValueError("请选择包含图片和逐帧 SEG JSON 的片段目录。")
    images = sorted(p for p in frame_dir.iterdir() if p.suffix.lower() in {".jpg", ".jpeg", ".png"})
    if not images:
        raise ValueError("片段目录中没有图片。")
    prefix = frame_dir.parent / frame_dir.name
    source = store.paths(prefix)
    inputs = [
        source[key]
        for key in ("posture", "relation", "legacy", "meta", "manual_corrections")
        if source[key].exists()
    ]
    if not inputs and not source["annotations"].exists():
        raise ValueError("未找到可转换的标注文件。")
    if any(path.is_symlink() for path in inputs + [source["annotations"]]):
        raise ValueError("标注文件存在符号链接，停止转换。")
    hashes = {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in inputs}
    document, unified = store.load_clip(
        prefix, frame_count=len(images), frames_directory=frame_dir.name
    )
    if unified and inputs and archive_csv:
        # Do not archive newer edits or stale, divergent source files just
        # because some annotation JSON is present.
        raise ValueError("统一 JSON 已存在；请先核对遗留 CSV，不自动移走可能包含其他修改的文件。")
    if any(
        hashlib.sha256(path.read_bytes()).hexdigest() != value for path, value in hashes.items()
    ):
        raise ValueError("读取期间源标注发生变化，停止转换，原文件未移走。")
    if not unified:
        store.write(source["annotations"], document)
    output_hash = hashlib.sha256(source["annotations"].read_bytes()).hexdigest()
    loaded = store.read(source["annotations"])
    if loaded != document:
        raise ValueError("JSON 回读校验不一致，原 CSV 未移走。")
    if any(
        hashlib.sha256(path.read_bytes()).hexdigest() != value for path, value in hashes.items()
    ):
        if (
            not unified
            and hashlib.sha256(source["annotations"].read_bytes()).hexdigest() == output_hash
        ):
            subprocess.run(["gio", "trash", str(source["annotations"])], check=True)
        raise ValueError("转换期间源标注被其他程序修改，原文件未移走。请停止其他标注窗口后重试。")
    if archive_csv and inputs:
        # Reversible removal only after the complete JSON passed validation.
        subprocess.run(["gio", "trash", *map(str, inputs)], check=True)
    return {
        "path": str(source["annotations"]),
        "postures": len(document["postures"]),
        "relations": len(document["relations"]),
        "legacy_behaviors": len(document["legacy_behaviors"]),
        "archived_source_files": [str(p) for p in inputs] if archive_csv else [],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--frames-dir", type=Path, required=True)
    parser.add_argument(
        "--archive-csv", action="store_true", help="校验后将源 CSV/元数据移入回收站"
    )
    args = parser.parse_args()
    try:
        result = convert(args.frames_dir, args.archive_csv)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        raise SystemExit(str(exc)) from exc
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
