"""Single offline desktop entry point for PigLabel."""

from __future__ import annotations

import argparse
import json
import sys

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="PigLabel · manual SEG-based interval annotation")
    parser.add_argument("--config", help="Path to a JSON configuration file")
    parser.add_argument("--clip-dir", help="Directory containing image frames and SEG JSON files")
    parser.add_argument("--manual", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--smoke-test", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    from annot_pipeline.desktop_resources import default_config
    from annot_pipeline.workbench_ui import ManualWorkbenchWindow

    QApplication.setAttribute(Qt.AA_DontUseNativeDialogs)
    app = QApplication.instance() or QApplication(sys.argv)
    app.setOrganizationName("PigLabel")
    app.setApplicationName("Annotator")
    app.setDesktopFileName("io.piglabel.Annotator")
    app.setStyle("Fusion")
    window = ManualWorkbenchWindow(args.config or default_config(), args.clip_dir)
    window.show()
    if args.smoke_test:

        def finish():
            error = window.annotation_load_error
            if args.clip_dir and not window.frames:
                error = error or "No frames loaded"
            print(
                json.dumps(
                    {
                        "ok": not bool(error),
                        "error": error,
                        "frames": len(window.frames),
                        "mode": "manual",
                    }
                ),
                flush=True,
            )
            window.image_thread_pool.waitForDone(5000)
            window.close()
            app.exit(2 if error else 0)

        QTimer.singleShot(500, finish)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
