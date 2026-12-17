"""Single offline desktop entry point for PigChrono."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication

from annot_pipeline import __version__


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="PigChrono · pig behaviour timeline annotation")
    parser.add_argument("--version", action="version", version=f"PigChrono {__version__}")
    parser.add_argument("--config", help="Path to a JSON configuration file")
    parser.add_argument("--clip-dir", help="Directory containing image frames and SEG JSON files")
    parser.add_argument("--manual", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--smoke-test", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--smoke-test-output", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    from annot_pipeline.desktop_resources import default_config
    from annot_pipeline.workbench_ui import ManualWorkbenchWindow

    QApplication.setAttribute(Qt.AA_DontUseNativeDialogs)
    QApplication.setAttribute(Qt.AA_ShareOpenGLContexts)
    from annot_pipeline.gaze_web import prepare_webengine

    prepare_webengine()
    app = QApplication.instance() or QApplication(sys.argv)
    app.setOrganizationName("PigChrono")
    app.setApplicationName("Annotator")
    app.setDesktopFileName("io.pigchrono.Annotator")
    app.setStyle("Fusion")
    window = ManualWorkbenchWindow(args.config or default_config(), args.clip_dir)
    window.show()
    if args.smoke_test:
        from annot_pipeline.annotations import atomic_text

        def finish():
            error = window.annotation_load_error
            if args.clip_dir and not window.frames:
                error = error or "No frames loaded"
            gaze_result = None
            if getattr(sys, "frozen", False):
                try:
                    gaze_result = window.gaze.check_bundled_installation()
                except (OSError, RuntimeError, ValueError) as exc:
                    error = error or str(exc)
            result = json.dumps(
                {
                    "ok": not bool(error),
                    "error": error,
                    "frames": len(window.frames),
                    "frame_dir": str(window.frame_dir),
                    "annotation_path": str(window.output_path),
                    "mode": "manual",
                    "version": __version__,
                    "gaze": gaze_result,
                }
            )
            if args.smoke_test_output:
                atomic_text(args.smoke_test_output, result)
            if sys.stdout is not None:
                print(result, flush=True)
            window.image_thread_pool.waitForDone(5000)
            window.close()
            app.exit(2 if error else 0)

        QTimer.singleShot(500, finish)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
