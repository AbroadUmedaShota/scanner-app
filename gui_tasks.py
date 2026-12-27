"""Run blocking storage work outside the Qt event loop."""
from PySide6.QtCore import QThread, Signal


class Task(QThread):
    progress = Signal(dict)

    def __init__(self, parent, action, done):
        super().__init__(parent)
        self.action = action
        self.result = None
        self.error = None
        self.finished.connect(done)
        self.finished.connect(self.deleteLater)

    def run(self):
        try:
            self.result = self.action(self.progress.emit)
        except Exception as exc:
            self.error = exc
        finally:
            self.action = None
