"""Long work in the background and its progress inside of the window."""

from __future__ import annotations

import threading

from PySide6.QtCore import Signal, Slot
from PySide6.QtWidgets import QHBoxLayout, QLabel, QProgressBar, QPushButton, QWidget


class _Stopped(Exception):
    """The work was cancelled."""


class ProgressStrip(QWidget):
    """A line with text, bar and cancel button, visible while something runs.

    No dialog: on macOS a program without any other window can lose the front
    to the terminal it was started from, and its next dialog opens behind it.
    """

    _reported = Signal(int, str)

    def __init__(self, jobs) -> None:
        """Build the hidden line.

        Args:
            jobs: ``JobThread`` that runs the work.
        """

        super().__init__()
        self._jobs = jobs
        self._title = ''
        self._stop = threading.Event()
        self._text, self._bar, self._button = QLabel(), QProgressBar(), QPushButton('Cancel')
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self._text, 2)
        layout.addWidget(self._bar, 1)
        layout.addWidget(self._button)
        self._button.clicked.connect(self.cancel)
        # the signal comes from the other thread, so Qt queues it for this one
        self._reported.connect(self._show_progress)
        self.busy = False
        self.hide()

    def run(self, title: str, work, done, failed) -> None:
        """Run ``work(progress, is_cancelled)``, then ``done(result)`` or ``failed(error)``.

        ``progress(percent, title, message)`` ends the work with an exception
        after :meth:`cancel`, ``is_cancelled()`` only tells it; ``done`` gets
        ``None`` then.
        """

        stop = self._stop = threading.Event()
        self._title, self.busy = title, True
        self._button.setEnabled(True)
        self._show_progress(0, '')
        self.show()

        def progress(percent, _title, message) -> None:
            if stop.is_set():
                raise _Stopped
            self._reported.emit(int(percent), message or '')

        def run():
            try:
                return work(progress, stop.is_set)
            except _Stopped:
                return None

        def end(callback):
            def ended(value) -> None:
                self.busy = False
                self.hide()
                callback(value)
            return ended

        self._jobs.run(run, end(done), end(failed))

    @Slot()
    def cancel(self) -> None:
        """Ask the work to stop; it ends at its next step."""

        self._stop.set()
        self._button.setEnabled(False)

    @Slot(int, str)
    def _show_progress(self, percent: int, message: str) -> None:
        self._bar.setValue(percent)
        self._text.setText(f'{self._title}: {message}' if message else self._title)
