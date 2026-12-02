import ast
import importlib.util
import json
from pathlib import Path

import pytest

from annot_pipeline import desktop
from scripts.create_demo import create_demo
from scripts.export_source import source_files


def test_demo_has_stable_polygon_ids_and_does_not_create_behaviour_answers(tmp_path):
    frames = create_demo(tmp_path / "demo", 4)
    assert len(list(frames.glob("*.jpg"))) == len(list(frames.glob("*.json"))) == 4
    first = None
    for frame, image in enumerate(sorted(frames.glob("*.jpg")), 1):
        rows = desktop.parse_frame_annotation_json(image.with_suffix(".json"), frame)
        assert {row.track_id for row in rows} == {"1", "2", "3"}
        assert all(row.points and row.polygons for row in rows)
        shapes = json.loads(image.with_suffix(".json").read_text())["shapes"]
        assert all(s["shape_type"] == "polygon" for s in shapes)
        facilities = [s for s in shapes if s["label"] in {"drinker", "feeder"}]
        first = facilities if first is None else first
        assert facilities == first
    assert not list(tmp_path.rglob("*__annotations.json"))


def test_demo_refuses_existing_data(tmp_path):
    output = create_demo(tmp_path / "demo", 1)
    before = {p: p.read_bytes() for p in output.iterdir()}
    with pytest.raises(ValueError, match="not empty"):
        create_demo(output, 2)
    assert {p: p.read_bytes() for p in output.iterdir()} == before


def test_source_manifest_excludes_datasets_weights_machine_config_and_caches(tmp_path):
    for name in (
        "README.md",
        "README.en.md",
        "LICENSE",
        "annot_pipeline/app.py",
        "annot_pipeline/resources/fonts/example.otf",
        "tests/test_app.py",
        "workspace/private.jpg",
        "models/private.gguf",
        "third_party/model/test_vendor.py",
        "configs/facilities.json",
        "configs/manual.example.json",
        "tests/private__annotations.json",
        "annot_pipeline/__pycache__/app.pyc",
        ".env",
        "build/PigChrono.exe",
    ):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"example")
    names = {str(p.relative_to(tmp_path)).replace("\\", "/") for p in source_files(tmp_path)}
    assert names == {
        "README.md",
        "README.en.md",
        "LICENSE",
        "annot_pipeline/app.py",
        "annot_pipeline/resources/fonts/example.otf",
        "tests/test_app.py",
        "configs/manual.example.json",
    }


def test_runtime_sources_do_not_import_removed_modules():
    package = Path(desktop.__file__).parent
    removed = {
        "correction_ui",
        "ollama_assist",
        "deepseek_assist",
        "assist_clients",
        "relation_ui",
        "prompt_optimizer",
        "temporal",
        "prelabels",
        "vlm_wire",
        "vlm_feedback",
        "annotation_protocol",
        "visual_tasks",
    }
    for name in removed:
        assert importlib.util.find_spec("annot_pipeline." + name) is None
    for source in package.glob("*.py"):
        for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and node.module:
                assert not any(node.module == "annot_pipeline." + name for name in removed)
