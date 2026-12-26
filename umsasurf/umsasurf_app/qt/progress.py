"""Long work in the background and its progress inside of the window."""

from __future__ import annotations

import threading

from PySide6.QtCore import Signal, Slot
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QWidget,
)

CANCEL = 'Cancel'


class _Stopped(Exception):
    """The work was cancelled."""


class ProgressStrip(QWidget):
    """A line with text, bar and cancel button, visible while something runs.

    No dialog: on macOS a program without any other window can lose the front
    to the terminal it was started from, and its next dialog opens behind it.

    Attributes:
        busy: Whether something runs, from :meth:`begin` to :meth:`end`.
    """

    # the signals come from the other thread, so Qt queues them for this one
    _reported = Signal(int, str)
    _renamed = Signal(str, str)

    def __init__(self, jobs) -> None:
        """Build the hidden line.

        Args:
            jobs: ``JobThread`` that runs the work of :meth:`run`.
        """

        super().__init__()
        self._jobs = jobs
        self._title = ''
        self._stop = threading.Event()
        self._text, self._bar, self._button = QLabel(), QProgressBar(), QPushButton(CANCEL)
        # a long text is cut, it must not widen the window
        self._text.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self._text, 2)
        layout.addWidget(self._bar, 1)
        layout.addWidget(self._button)
        self._button.clicked.connect(self.cancel)
        self._reported.connect(self._show_progress)
        self._renamed.connect(self._show_title)
        self.busy = False
        self.hide()

    def begin(self, title: str) -> threading.Event:
        """Show the line; return the event that is set by its button."""

        self._stop = threading.Event()
        self.busy = True
        self._button.setEnabled(True)
        self._bar.show()
        self._show_title(title, CANCEL)
        self.show()
        return self._stop

    def report(self, percent: int, message: str) -> None:
        """Show how far the work is, from any thread."""
        self._reported.emit(int(percent), message)

    def rename(self, title: str, button: str) -> None:
        """Show another ``title`` without a bar, from any thread; ``button`` ``''``: it cannot be stopped."""
        self._renamed.emit(title, button)

    def end(self) -> None:
        self.busy = False
        self.hide()

    def run(self, title: str, work, done, failed) -> None:
        """Run ``work(progress, is_cancelled)``, then ``done(result)`` or ``failed(error)``.

        ``progress(percent, title, message)`` ends the work with an exception
        after :meth:`cancel`, ``is_cancelled()`` only tells it; ``done`` gets
        ``None`` then.
        """

        stop = self.begin(title)

        def progress(percent, _title, message) -> None:
            if stop.is_set():
                raise _Stopped
            self.report(percent, message or '')

        def run():
            try:
                return work(progress, stop.is_set)
            except _Stopped:
                return None

        def end(callback):
            def ended(value) -> None:
                self.end()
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

    @Slot(str, str)
    def _show_title(self, title: str, button: str) -> None:
        self._title = title
        self._show_progress(0, '')
        self._bar.setVisible(button == CANCEL)
        self._button.setText(button)
        self._button.setVisible(bool(button))
