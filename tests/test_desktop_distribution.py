import json
import subprocess
import sys
from pathlib import Path

import pytest

from annot_pipeline import desktop_resources


def test_default_config_in_checkout_works_from_unrelated_cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    path = Path(desktop_resources.default_config())
    assert path.is_absolute() and path.name == "manual.example.json" and path.is_file()


def test_installed_default_config_is_user_writable_not_install_relative(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        desktop_resources, "__file__", str(tmp_path / "install/annot_pipeline/desktop_resources.py")
    )
    monkeypatch.setattr(
        desktop_resources.QStandardPaths, "writableLocation", lambda *_: str(tmp_path / "user")
    )
    path = Path(desktop_resources.default_config())
    config = json.loads(path.read_text())
    assert path.is_relative_to(tmp_path / "user")
    assert Path(config["facilities_file"]).is_relative_to(tmp_path / "user")
    assert not (tmp_path / "install").exists()


def test_distribution_resources_have_fonts_license_and_portable_desktop_icon():
    resources = desktop_resources.RESOURCES
    assert (resources / "app.svg").is_file()
    assert len(list((resources / "fonts").glob("*.otf"))) == 2
    assert "SIL" in (resources / "fonts/LICENSE.Noto.txt").read_text()
    launcher = resources.parents[1] / "packaging/io.piglabel.Annotator.desktop"
    text = launcher.read_text()
    assert "Icon=io.piglabel.Annotator" in text
    assert "/home/" not in text and "/data/" not in text


def test_build_dry_run_creates_no_artifacts(tmp_path):
    root = Path(__file__).resolve().parents[1]
    output = tmp_path / "artifacts"
    result = subprocess.run(
        [
            sys.executable,
            str(root / "scripts/build_desktop.py"),
            "--output",
            str(output),
            "--dry-run",
            "--deb",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    plan = json.loads(result.stdout)
    assert "PyInstaller" in plan["command"] and plan["deb"].endswith(".deb")
    assert not output.exists()


def test_builder_refuses_unmarked_nonempty_output(tmp_path, monkeypatch):
    from scripts import build_desktop

    keep = tmp_path / "important.txt"
    keep.write_text("keep user data")
    monkeypatch.setattr(build_desktop.importlib.util, "find_spec", lambda *_: object())
    with pytest.raises(SystemExit):
        build_desktop.main(["--output", str(tmp_path)])
    assert keep.read_text() == "keep user data"


def test_cli_defaults_to_manual_workbench(tmp_path, monkeypatch):
    from annot_pipeline import app, workbench_ui

    called = []

    class Application:
        @staticmethod
        def setAttribute(*_args):
            pass

        @staticmethod
        def instance():
            return Application()

        def setStyle(self, *_args):
            pass

        setOrganizationName = setApplicationName = setDesktopFileName = setStyle

        def exec(self):
            return 0

    class Window:
        def __init__(self, config, clip):
            called.append((config, clip))

        def show(self):
            pass

    monkeypatch.setattr(app, "QApplication", Application)
    monkeypatch.setattr(workbench_ui, "ManualWorkbenchWindow", Window)
    with pytest.raises(SystemExit) as result:
        app.main([])
    assert result.value.code == 0
    assert Path(called[0][0]).name == "manual.example.json"
