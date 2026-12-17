import hashlib
import json
import subprocess
import sys
import tomllib
from pathlib import Path
from textwrap import dedent

import pytest

from annot_pipeline import __version__, desktop_resources


def test_release_version_and_windows_metadata_are_consistent(tmp_path, capsys):
    from annot_pipeline import app
    from scripts import build_desktop

    root = Path(__file__).resolve().parents[1]
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["version"] == build_desktop.VERSION == __version__
    installer = (root / "packaging/windows.iss").read_text(encoding="utf-8")
    assert f'#define AppVersion "{__version__}"' in installer
    assert (root / f"docs/releases/v{__version__}.md").is_file()
    assert project["name"] == "pigchrono" and "pigchrono" in project["scripts"]
    with pytest.raises(SystemExit) as result:
        app.main(["--version"])
    assert result.value.code == 0 and f"PigChrono {__version__}" in capsys.readouterr().out
    version_file = tmp_path / "version-info.txt"
    build_desktop.windows_version_info(version_file, __version__)
    numbers = tuple(int(part) for part in __version__.split(".")) + (0,)
    assert f"filevers={numbers!r}" in version_file.read_text(encoding="utf-8")


def test_windows_installer_recipe_keeps_external_annotations_outside_uninstall():
    root = Path(__file__).resolve().parents[1]
    text = (root / "packaging/windows.iss").read_text(encoding="utf-8")
    assert "PrivilegesRequired=lowest" in text and "recursesubdirs" in text
    assert "UninstallDelete" not in text and "{#BundleDir}" in text


def test_ubuntu_build_and_package_declare_media_pipe_graphics_libraries(tmp_path, monkeypatch):
    from scripts import build_desktop

    root = Path(__file__).resolve().parents[1]
    workflow = (root / ".github/workflows/release.yml").read_text(encoding="utf-8")
    install = next(line for line in workflow.splitlines() if "sudo apt-get install -y" in line)
    assert {"libegl1", "libgles2"}.issubset(install.split())
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    (bundle / "PigChrono").write_text("synthetic runtime")
    controls = []

    def build_deb(command, **kwargs):
        assert command[:3] == ["dpkg-deb", "--root-owner-group", "--build"]
        assert kwargs["check"] is True
        controls.append((Path(command[3]) / "DEBIAN/control").read_text(encoding="utf-8"))

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(build_desktop.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(build_desktop.platform, "libc_ver", lambda: ("glibc", "2.35"))
    monkeypatch.setattr(build_desktop.shutil, "which", lambda *_: "dpkg-deb")
    # Only inspect metadata; Windows runners need not grant symlink privileges.
    monkeypatch.setattr(Path, "symlink_to", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(build_desktop.subprocess, "run", build_deb)
    build_desktop.make_deb(bundle, tmp_path / "test.deb", __version__)
    assert len(controls) == 1
    dependencies = next(line for line in controls[0].splitlines() if line.startswith("Depends:"))
    assert {"libegl1", "libgles2"}.issubset(part.strip() for part in dependencies.split(","))


def test_release_publish_configures_python_before_checksum_step():
    root = Path(__file__).resolve().parents[1]
    workflow = (root / ".github/workflows/release.yml").read_text(encoding="utf-8")
    publish = workflow.split("\n  publish:\n", 1)[1]
    setup = publish.split("      - name: Verify assets and create checksums\n", 1)[0]
    assert "uses: actions/setup-python@v5" in setup
    assert "python-version: '3.11'" in setup


@pytest.mark.parametrize(
    "event,ref_name",
    [("workflow_dispatch", "main"), ("push", "v{version}"), ("create", "release/v{version}")],
)
def test_release_plan_accepts_current_version(tmp_path, monkeypatch, event, ref_name):
    root = Path(__file__).resolve().parents[1]
    workflow = (root / ".github/workflows/release.yml").read_text(encoding="utf-8")
    step = workflow.split("      - name: Validate release version\n", 1)[1]
    code = dedent(step.split("        run: |\n", 1)[1].split("\n      - name:", 1)[0])
    output = tmp_path / "github-output"
    monkeypatch.chdir(root)
    monkeypatch.setenv("GITHUB_EVENT_NAME", event)
    monkeypatch.setenv("GITHUB_REF_NAME", ref_name.format(version=__version__))
    monkeypatch.setenv("REQUESTED_VERSION", __version__ if event == "workflow_dispatch" else "")
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    exec(compile(code, "release-version-plan", "exec"), {})
    assert output.read_text() == f"version={__version__}\ntag=v{__version__}\n"


@pytest.mark.parametrize(
    ("releases", "refs", "error"),
    [
        ("v0.0.1\n", "", None),
        ("v1.2.3\n", "", "already exists"),
        ("", "commit\trefs/tags/v1.2.3\n", None),
        ("", "object\trefs/tags/v1.2.3\ncommit\trefs/tags/v1.2.3^{}\n", None),
        ("", "old\trefs/tags/v1.2.3\n", "points to old"),
    ],
)
def test_release_destination(monkeypatch, releases, refs, error):
    from scripts.check_release import check_destination

    answers = iter([releases, refs, "commit\n"])
    monkeypatch.setattr(subprocess, "check_output", lambda *args, **kwargs: next(answers))
    if error:
        with pytest.raises(SystemExit, match=error):
            check_destination("owner/repo", "v1.2.3")
    else:
        check_destination("owner/repo", "v1.2.3")


def test_release_destination_stops_if_github_is_unreachable(monkeypatch):
    from scripts.check_release import check_destination

    def offline(args, **kwargs):
        raise subprocess.CalledProcessError(1, args)

    monkeypatch.setattr(subprocess, "check_output", offline)
    with pytest.raises(subprocess.CalledProcessError):
        check_destination("owner/repo", "v1.2.3")


def test_windows_preview_builds_installs_and_uploads_without_publishing():
    root = Path(__file__).resolve().parents[1]
    workflow = (root / ".github/workflows/windows-preview.yml").read_text(encoding="utf-8")
    assert "runs-on: windows-2022" in workflow and "branches: [main," in workflow
    assert "workflow_dispatch:" in workflow and "contents: read" in workflow
    assert "python scripts/build_desktop.py" in workflow
    assert "build_windows_installer.ps1 -Version" in workflow
    assert "name: PigChrono-Windows-Gaze-Preview" in workflow
    assert "retention-days: 14" in workflow
    assert "gh release" not in workflow and "contents: write" not in workflow
    script = (root / "scripts/build_windows_installer.ps1").read_text(encoding="utf-8")
    assert "QtWebEngineProcess.exe" in script
    assert "scripts/smoke_desktop.py" in script and "Start-Process $installer" in script
    release = (root / ".github/workflows/release.yml").read_text(encoding="utf-8")
    assert "build_windows_installer.ps1 -Version" in release


def test_windows_preview_checksum_names_cannot_be_confused_with_old_release(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[1]
    workflow = (root / ".github/workflows/windows-preview.yml").read_text(encoding="utf-8")
    step = workflow.split("      - name: Identify preview and create checksum\n", 1)[1]
    code = dedent(step.split("        run: |\n", 1)[1].split("\n      - uses:", 1)[0])
    assets = tmp_path / "release-assets"
    assets.mkdir()
    payload = b"synthetic Windows installer\x00" * 50000
    original = assets / f"PigChrono-{__version__}-Windows-x64-Setup.exe"
    original.write_bytes(payload)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("RELEASE_VERSION", __version__)
    monkeypatch.setenv("GITHUB_SHA", "abc123456789")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary.md"))
    exec(compile(code, "windows-preview-checksum", "exec"), {})
    name = f"PigChrono-{__version__}-gaze-abc1234-Windows-x64-Setup.exe"
    assert not original.exists() and (assets / name).read_bytes() == payload
    assert (
        assets / "SHA256SUMS.txt"
    ).read_text() == f"{hashlib.sha256(payload).hexdigest()}  {name}\n"
    assert "Artifacts" in (tmp_path / "summary.md").read_text()


@pytest.mark.parametrize("assets_state", ["complete", "missing", "too_small"])
def test_release_checksum_step_validates_installers(tmp_path, monkeypatch, assets_state):
    root = Path(__file__).resolve().parents[1]
    workflow = (root / ".github/workflows/release.yml").read_text(encoding="utf-8")
    step = workflow.split("      - name: Verify assets and create checksums\n", 1)[1]
    code = dedent(step.split("        run: |\n", 1)[1].split("\n      - name:", 1)[0])
    assets = tmp_path / "release-assets"
    assets.mkdir()
    names = [f"PigChrono-{__version__}-Windows-x64-Setup.exe", f"pigchrono_{__version__}_amd64.deb"]
    payload = b"synthetic installer data\x00" * 50000
    (assets / names[0]).write_bytes(payload)
    if assets_state != "missing":
        (assets / names[1]).write_bytes(b"short" if assets_state == "too_small" else payload)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("RELEASE_VERSION", __version__)
    if assets_state != "complete":
        with pytest.raises(AssertionError):
            exec(compile(code, "release-checksums", "exec"), {})
        assert not (assets / "SHA256SUMS.txt").exists()
        return
    exec(compile(code, "release-checksums", "exec"), {})
    digest = hashlib.sha256(payload).hexdigest()
    assert (assets / "SHA256SUMS.txt").read_text(encoding="utf-8") == "".join(
        f"{digest}  {name}\n" for name in names
    )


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
    launcher = resources.parents[1] / "packaging/io.pigchrono.Annotator.desktop"
    text = launcher.read_text()
    assert "Icon=io.pigchrono.Annotator" in text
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
    assert plan["gaze"]["backend"] == "GazeFollower2"
    assert plan["gaze"]["runtime"] == "QtWebEngine"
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
