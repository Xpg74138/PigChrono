"""Keep synchronous edit transactions responsive on slow disks."""

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import QDialog, QLabel, QProgressBar, QVBoxLayout


class _DiskTask(QThread):
    progress = Signal(int, int)

    def __init__(self, function, args, with_progress):
        super().__init__()
        self.function = function
        self.args = args
        self.with_progress = with_progress
        self.error = None
        self.result = None

    def run(self):
        try:
            kwargs = {"progress": self.progress.emit} if self.with_progress else {}
            self.result = self.function(*self.args, **kwargs)
        except Exception as exc:
            self.error = exc


class _BusyDialog(QDialog):
    def __init__(self, parent, title):
        super().__init__(parent)
        self.setWindowTitle("PigChrono")
        self.setWindowFlag(Qt.WindowCloseButtonHint, False)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(title))
        self.bar = QProgressBar()
        self.bar.setMinimumWidth(280)
        self.bar.setRange(0, 0)
        layout.addWidget(self.bar)

    def update_progress(self, done, total):
        self.bar.setRange(0, total)
        self.bar.setValue(done)

    def reject(self):
        # Esc must not return to the editor while a transaction is still writing.
        pass


def run_disk_task(parent, title, function, *args, with_progress=False):
    """Run pure file I/O off the GUI thread. Only show progress on slow paths."""
    task = _DiskTask(function, args, with_progress)
    task.start()
    if not task.wait(45):
        dialog = _BusyDialog(parent, title)
        task.progress.connect(dialog.update_progress, Qt.QueuedConnection)
        task.finished.connect(dialog.accept, Qt.QueuedConnection)
        if not task.isFinished():
            dialog.exec()
        task.wait()
        dialog.deleteLater()
    if task.error is not None:
        raise task.error
    return task.result
