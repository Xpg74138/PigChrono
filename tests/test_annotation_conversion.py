import json
from pathlib import Path

import pytest

from annot_pipeline import annotation_store as store
from annot_pipeline import annotations as data
from scripts import convert_annotations_json as converter


@pytest.fixture
def clip(tmp_path):
    frames = tmp_path / "clip"
    frames.mkdir()
    (frames / "frame_00000.jpg").write_bytes(b"unchanged-image")
    (frames / "frame_00000.json").write_text('{"shapes": []}')
    row = dict(
        event_id="p1",
        track_id="0",
        posture="standing",
        fps="25.0",
        start_frame="1",
        end_frame="1",
        start_sec="0.000000",
        end_sec="0.000000",
        source="manual",
        review_status="confirmed",
    )
    data.write_events(tmp_path / "clip__posture_events.csv", [row], "posture")
    (tmp_path / "clip__behavior_events.csv").write_text(
        "track_id,behavior_type,start_sec,end_sec\n0,lying,0,0\n"
    )
    return frames


def test_convert_clip_preserves_media_and_old_csv_by_default(clip):
    before = {p: p.read_bytes() for p in clip.parent.rglob("*") if p.is_file()}
    result = converter.convert(clip)
    assert result["postures"] == result["legacy_behaviors"] == 1
    assert result["relations"] == 0 and not result["archived_source_files"]
    assert all(p.read_bytes() == value for p, value in before.items())
    assert store.read(Path(result["path"]))["frame_count"] == 1


def test_archive_only_after_verified_complete_json(clip, monkeypatch):
    archived = []

    def fake_trash(args, check):
        assert args[:2] == ["gio", "trash"] and check
        doc = store.read(clip.parent / "clip__annotations.json")
        assert len(doc["postures"]) == len(doc["legacy_behaviors"]) == 1
        archived.extend(args[2:])

    monkeypatch.setattr(converter.subprocess, "run", fake_trash)
    converter.convert(clip, archive_csv=True)
    assert {Path(p).name for p in archived} == {
        "clip__posture_events.csv",
        "clip__behavior_events.csv",
    }


def test_existing_json_with_divergent_csv_is_not_implicitly_archived(clip, monkeypatch):
    converter.convert(clip)
    before = (clip.parent / "clip__annotations.json").read_bytes()
    monkeypatch.setattr(
        converter.subprocess, "run", lambda *_args, **_kwargs: pytest.fail("trash called")
    )
    with pytest.raises(ValueError, match="已存在"):
        converter.convert(clip, archive_csv=True)
    assert (clip.parent / "clip__annotations.json").read_bytes() == before


def test_read_error_does_not_archive_original_csv(clip, monkeypatch):
    (clip.parent / "clip__annotations.json").write_text("{broken")
    monkeypatch.setattr(
        converter.subprocess, "run", lambda *_args, **_kwargs: pytest.fail("trash called")
    )
    with pytest.raises(ValueError):
        converter.convert(clip, archive_csv=True)
    assert (clip.parent / "clip__posture_events.csv").is_file()


def test_source_change_during_conversion_does_not_leave_stale_authoritative_json(clip, monkeypatch):
    original_write = store.write

    def changed_after_write(path, doc):
        original_write(path, doc)
        with (clip.parent / "clip__posture_events.csv").open("a") as handle:
            handle.write("new concurrent label\n")

    def fake_trash(args, check):
        assert args == ["gio", "trash", str(clip.parent / "clip__annotations.json")]
        Path(args[2]).rename(clip.parent / "recoverable-stale-json")

    monkeypatch.setattr(store, "write", changed_after_write)
    monkeypatch.setattr(converter.subprocess, "run", fake_trash)
    with pytest.raises(ValueError, match="修改"):
        converter.convert(clip, archive_csv=True)
    assert not (clip.parent / "clip__annotations.json").exists()
    assert (clip.parent / "clip__posture_events.csv").read_text().endswith("new concurrent label\n")
    assert json.loads((clip.parent / "recoverable-stale-json").read_text())["postures"]
