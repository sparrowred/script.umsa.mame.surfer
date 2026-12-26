"""Progress and questions of a game start in the window."""

from __future__ import annotations

import queue

from PySide6.QtCore import QObject, Qt, Signal, Slot
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QLabel, QListWidget, QVBoxLayout
from umsa_core.abort import ShutdownRequested
from umsa_core.background_call import CallCancelled
from umsa_core.launch import workflow

from ..library.launch import AskingUi

_STEPS = {workflow.STEP_SEARCH_SCRIPT: 'searching the start script of eXoDOS'}
_ANSWER_POLL_SECONDS = 0.05
_MEGABYTE = 2 ** 20


class ChoiceDialog(QDialog):
    """A list to choose one entry from; the first one is chosen at the start."""

    def __init__(self, parent, title: str, question: str, entries: list[str]) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        text = QLabel(question, wordWrap=True)
        self.list = QListWidget()
        self.list.addItems(entries)
        self.list.setCurrentRow(0)
        self.list.itemDoubleClicked.connect(lambda _item: self.accept())
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        for widget in (text, self.list, buttons):
            layout.addWidget(widget)
        self.resize(460, 280)
        self.list.setFocus()


class Questions(QObject):
    """Asks in the thread of the window what another thread wants to know."""

    # title, question, entries, function for the answer
    _asked = Signal(str, str, object, object)

    def __init__(self, window) -> None:
        super().__init__(window)
        self._window = window
        # the signal comes from the other thread, so Qt queues it for this one
        self._asked.connect(self._show)

    def ask(self, title: str, question: str, entries: list[str], wait) -> int | None:
        """Return the index of the chosen entry, ``None`` when it was cancelled; call it in a thread.

        Raises:
            ShutdownRequested: ``wait`` (``umsa_core.abort.Wait``) reported the end of the window.
        """

        answers: queue.Queue = queue.Queue()
        self._asked.emit(title, question, entries, answers.put)
        while True:
            try:
                return answers.get(timeout=_ANSWER_POLL_SECONDS)
            except queue.Empty:
                if wait(0):
                    raise ShutdownRequested('the window was closed during a question') from None

    @Slot(str, str, object, object)
    def _show(self, title: str, question: str, entries: list[str], answer) -> None:
        # it was closed while the question was on its way
        if not self._window.isVisible():
            answer(None)
            return
        dialog = ChoiceDialog(self._window, title, question, entries)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.finished.connect(lambda result: answer(dialog.list.currentRow() if result else None))
        # no event loop of its own: the window can still be closed
        dialog.open()


class WindowUi(AskingUi):
    """Shows a launch in the ``ProgressStrip`` and asks with ``Questions``; lives in the thread of the launch."""

    def __init__(self, title: str, strip, questions: Questions, wait) -> None:
        """Show the line; call it in the thread of the window.

        Args:
            title: Title of the set.
            wait: Abort-aware wait, ``True`` when the window ends.
        """

        self.progress = self
        self._title, self._strip, self._questions, self._wait = title, strip, questions, wait
        self._cancelled = strip.begin(title)

    # --- progress -------------------------------------------------------------------------

    def update(self, percent, text) -> None:
        """Show ``text`` in the line."""
        self._strip.report(percent, text)

    def iscanceled(self) -> bool:
        """Return whether the button was pressed; the end of the window leaves the emulator running."""

        # closing the window sets both, the wait first
        return self._cancelled.is_set() and not self._wait(0)

    def step(self, name):
        self.update(0, _STEPS.get(name, name))

    def before_run(self):
        # the button during a step that does not look for it
        if self.iscanceled():
            raise CallCancelled('cancelled before the start')
        # only a process of its own can be ended, not the one in a terminal
        managed = self.emulation.emurun.emulation_start in (0, 1)
        self._strip.rename(f'{self._title} runs …', 'Stop' if managed else '')

    # --- questions and download -----------------------------------------------------------

    def _ask(self, title, entries):
        return self._questions.ask(self._title, title, entries, self._wait)

    def load(self, plan):
        try:
            return super().load(plan)
        except ShutdownRequested:
            if self._wait(0):
                raise
            # cancelled by the button: the launch ends
            return True

    def wait_download(self, milliseconds):
        return self._wait(milliseconds) or self._cancelled.is_set()

    def loading(self, number, count, name, done, total):
        size = (f' ({done / _MEGABYTE:,.0f} of {total / _MEGABYTE:,.0f} MB)'
                if total and total >= _MEGABYTE else '')
        self.update(100 * done // total if total else 0, f'loading {number} of {count}: {name}{size}')
