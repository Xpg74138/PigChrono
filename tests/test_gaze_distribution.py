import ast
import json
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from annot_pipeline import gaze_runtime
from scripts import build_gaze


def test_frozen_backend_is_install_relative_not_cwd_or_old_python(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    install = tmp_path / "install with spaces"
    monkeypatch.setattr(sys, "executable", str(install / "PigChrono"))
    monkeypatch.chdir(tmp_path)
    assert gaze_runtime.bundled_backend() is None
    program = install / "gaze-runtime" / build_gaze.runtime_name()
    program.parent.mkdir(parents=True)
    program.write_text("test placeholder")
    assert gaze_runtime.bundled_backend() == program
    assert gaze_runtime.source_python() == ""


def test_windows_backend_name_and_source_environment_detection(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    monkeypatch.setattr(gaze_runtime, "__file__", str(tmp_path / "annot_pipeline/gaze_runtime.py"))
    python = tmp_path / ".venv-gaze/Scripts/python.exe"
    python.parent.mkdir(parents=True)
    python.write_text("placeholder")
    assert gaze_runtime.source_python() == str(python)
    assert build_gaze.runtime_name() == "PigChronoGaze.exe"


def test_gaze_dry_run_is_non_mutating_and_does_not_resolve_venv_symlink(tmp_path, capsys):
    interpreter = tmp_path / "python"
    try:
        interpreter.symlink_to(sys.executable)
    except OSError:
        if sys.platform == "win32":
            pytest.skip("Windows runner does not grant symlink privileges")
        raise
    output = tmp_path / "build"
    build_gaze.build(output, interpreter, dry_run=True)
    plan = json.loads(capsys.readouterr().out)
    assert plan["gaze_command"][0] == str(interpreter)
    assert "--recursive-copy-metadata" in plan["gaze_command"]
    assert not output.exists()


def test_gaze_builder_refuses_nonempty_unmarked_output(tmp_path):
    source = tmp_path / "keep.txt"
    source.write_text("keep")
    with pytest.raises(ValueError, match="未标记"):
        build_gaze.build(tmp_path)
    assert source.read_text() == "keep"


def test_windows_worker_preserves_protocol_without_console_window(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "win32")
    command = build_gaze.build_command(tmp_path, Path("C:/build/python.exe"))
    assert "--console" in command and "--windowed" not in command
    assert command[command.index("--hide-console") + 1] == "hide-early"
    assert "--collect-binaries" in command
    assert "--collect-all" not in command  # Do not ship upstream test modules.


def test_windows_worker_generated_spec_compiles(monkeypatch, tmp_path):
    pytest.importorskip("PyInstaller", reason="Requires the desktop-build extra")
    output = tmp_path / "Windows spec with spaces"
    with monkeypatch.context() as platform:
        platform.setattr(sys, "platform", "win32")
        command = build_gaze.build_command(output, Path(sys.executable))
    # Generate the real Windows spec without freezing or importing gaze models.
    # PyInstaller 6.22.0 accepted these arguments but emitted invalid Python.
    arguments = iter(command[3:])
    spec_arguments = []
    for argument in arguments:
        if argument in {"--distpath", "--workpath"}:
            next(arguments)
        elif argument not in {"--clean", "--noconfirm"}:
            spec_arguments.append(argument)
    subprocess.run(
        [sys.executable, "-B", "-m", "PyInstaller.utils.cliutils.makespec", *spec_arguments],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    spec = output / "PigChronoGaze.spec"
    source = spec.read_text(encoding="utf-8")
    compile(source, str(spec), "exec")
    exe = next(
        node
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "EXE"
    )
    options = {keyword.arg: keyword.value for keyword in exe.keywords}
    assert ast.literal_eval(options["hide_console"]) == "hide-early"
    assert ast.literal_eval(options["console"]) is True


def test_backend_check_refuses_non_success_or_camera_access(monkeypatch, tmp_path):
    program = tmp_path / "PigChronoGaze"
    from types import SimpleNamespace

    for payload in ({"ok": False, "camera_opened": False}, {"ok": True, "camera_opened": True}):
        monkeypatch.setattr(
            build_gaze.subprocess,
            "run",
            lambda *a, payload=payload, **k: SimpleNamespace(
                returncode=0, stdout=json.dumps(payload), stderr=""
            ),
        )
        with pytest.raises(RuntimeError, match="无效"):
            build_gaze.smoke_runtime(program)


@pytest.mark.parametrize(
    "protocol,clock",
    [
        (1, "perf_counter_ns"),
        (2, "perf_counter_ns"),
        (3, "perf_counter_ns"),
        (4, "perf_counter_ns"),
        (5, "monotonic_ns"),
    ],
)
def test_installer_check_rejects_old_timing_protocol(tmp_path, monkeypatch, protocol, clock):
    from types import SimpleNamespace

    payload = {"ok": True, "camera_opened": False, "protocol": protocol, "clock": clock}
    monkeypatch.setattr(
        build_gaze.subprocess,
        "run",
        lambda *a, **k: SimpleNamespace(returncode=0, stdout=json.dumps(payload), stderr=""),
    )
    with pytest.raises(RuntimeError, match="无效"):
        build_gaze.smoke_runtime(tmp_path / "PigChronoGaze")


def test_gaze_requirements_pinned_and_packaging_preserves_component_license():
    root = Path(__file__).resolve().parents[1]
    requirements = (root / "packaging/gaze-requirements.txt").read_text()
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    assert "pyinstaller==6.22.3" in requirements.splitlines()
    assert project["project"]["optional-dependencies"]["desktop-build"] == ["pyinstaller==6.22.3"]
    assert "68b89c87aa4bd789158127718184cf3a6a425d33" in requirements
    assert "MNN==3.6.2" in requirements and "mediapipe==1.3.0" in requirements
    notice = (root / "packaging/INSTALLER-NOTICES.txt").read_text()
    assert "CC BY-NC-SA 4.0" in notice and "7M" in notice and "32M" in notice
    assert "LicenseFile=INSTALLER-NOTICES.txt" in (root / "packaging/windows.iss").read_text()
    from scripts.export_source import source_files

    paths = {p.relative_to(root).as_posix() for p in source_files()}
    assert {
        "scripts/build_gaze.py",
        "packaging/gaze-requirements.txt",
        "packaging/INSTALLER-NOTICES.txt",
    }.issubset(paths)


def test_worker_self_test_flag_is_discoverable_without_dependencies():
    worker = Path(__file__).resolve().parents[1] / "annot_pipeline/gaze_worker.py"
    result = subprocess.run(
        [sys.executable, "-B", str(worker), "--help"], capture_output=True, text=True, check=True
    )
    assert "--self-test" in result.stdout


def test_bundle_includes_licenses_not_present_in_wheel_metadata(tmp_path, monkeypatch):
    lgpl = tmp_path / "LGPL.txt"
    lgpl.write_text("synthetic LGPL")
    monkeypatch.setattr(
        build_gaze.subprocess,
        "check_output",
        lambda *a, **k: json.dumps({"pygame": str(lgpl), "copyright": "test Python copyright"}),
    )
    build_gaze.copy_runtime_notices(tmp_path / "bundle", Path(sys.executable))
    licenses = tmp_path / "bundle/licenses"
    assert (licenses / "pygame-LGPL-2.1.txt").read_text() == "synthetic LGPL"
    assert "Alibaba" in (licenses / "MNN-3.6.2.txt").read_text()
    assert "PYTHON SOFTWARE FOUNDATION" in (licenses / "Python-3.11.txt").read_text()
    assert "PYTHON SOFTWARE FOUNDATION" in (licenses / "Python-3.12.txt").read_text()
    assert (licenses / "Python-COPYRIGHT.txt").read_text().strip() == "test Python copyright"
