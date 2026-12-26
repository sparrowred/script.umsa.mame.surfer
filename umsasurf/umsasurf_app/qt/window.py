"""The window: the software list, the sets of the chosen software, its pictures and texts."""

from __future__ import annotations

import sqlite3
import sys
import threading

import PySide6
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QSplitter,
    QTableView,
    QVBoxLayout,
    QWidget,
)
from umsa_core.archive_cache import ArchiveCache
from umsa_core.dat_texts import shown_texts
from umsa_core.library import ProfileError, open_profile
from umsa_core.logging import log
from umsa_core_python import MEDIA_CACHE_DIR

from ..library.find import open_game
from ..library.search import LIVE_LETTERS
from ..ui.search_worker import SearchWorker
from .details import DetailsPane
from .first_run import TITLE, FirstRun
from .jobs import JobThread
from .launch import start_set
from .models import SetModel, SoftwareModel
from .progress import ProgressStrip
from .software_rows import SoftwareRows

# after the last letter, before the search of Core starts
_SEARCH_PAUSE_MS = 150
_ANSWER_POLL_MS = 30
# moving through the list reads only the software it stops at
_SELECT_PAUSE_MS = 60
_ROW_HEIGHT = 22
_SOFTWARE_WIDTHS = (380, 190, 55, 190)
_SET_WIDTHS = (190, 330, 100, 100, 55, 160)


class ListView(QTableView):
    """A table of whole rows; letters typed in it go to the search."""

    typed = Signal(str)

    def __init__(self, model, widths) -> None:
        super().__init__()
        self.setModel(model)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setShowGrid(False)
        self.setAlternatingRowColors(True)
        self.setWordWrap(False)
        self.setTabKeyNavigation(False)
        rows = self.verticalHeader()
        rows.hide()
        # a fixed height: Qt does not ask every row for its size
        rows.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        rows.setDefaultSectionSize(_ROW_HEIGHT)
        for column, width in enumerate(widths):
            self.setColumnWidth(column, width)
        self.horizontalHeader().setStretchLastSection(True)

    def keyboardSearch(self, text) -> None:
        self.typed.emit(text)

    def choose(self, row: int | None) -> None:
        """Make ``row`` the current one and show it."""

        if row is not None:
            index = self.model().index(row, 0)
            self.setCurrentIndex(index)
            self.scrollTo(index)


class SearchField(QLineEdit):
    """The search; Enter and the key down lead to the list."""

    left = Signal()

    def __init__(self) -> None:
        super().__init__(placeholderText='Search (Ctrl+F)', clearButtonEnabled=True)
        self.returnPressed.connect(self.left)

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Down:
            self.left.emit()
        else:
            super().keyPressEvent(event)


class MainWindow(QMainWindow):
    """The window on the data of a ``PythonHost``; empty until :meth:`prepare` was called."""

    def __init__(self, host, kind: str) -> None:
        """Build the empty window.

        Args:
            kind: ``Home.kind`` of the data.

        Raises:
            ValueError: The settings are no XML.
            OSError: The settings cannot be read.
        """

        super().__init__()
        self._host, self._settings = host, host.settings()
        self._profile_context = None
        self._profile = None
        self._game = None
        self._shown_id: int | None = None
        # while a text is typed the best title is chosen, else the choice stays
        self._to_first = False
        self._running = ''
        self._closing = threading.Event()
        self._search: SearchWorker | None = None
        # the list and the long work of the first start
        self._list_jobs = JobThread('umsasurf-list')
        self._picture_jobs = JobThread('umsasurf-pictures', newest_only=True)
        self._start_jobs = JobThread('umsasurf-start')
        self._cache = ArchiveCache(
            str(host.temp_dir / MEDIA_CACHE_DIR), self._settings.media_cache_mb * 2**20,
            mode=self._settings.media_cache_mode)
        self._strip = ProgressStrip(self._list_jobs)
        self._first_run = FirstRun(self, host, kind, self._strip, self._wait)
        self._build()
        self._select_timer = self._timer(_SELECT_PAUSE_MS, self._show_software)
        self._search_timer = self._timer(_SEARCH_PAUSE_MS, self._start_search)
        self._answer_timer = self._timer(_ANSWER_POLL_MS, self._take_answer, single=False)

    def _timer(self, milliseconds: int, slot, single: bool = True) -> QTimer:
        timer = QTimer(self, singleShot=single, interval=milliseconds)
        timer.timeout.connect(slot)
        return timer

    def _build(self) -> None:
        self.setWindowTitle(TITLE)
        self.resize(1400, 820)
        self.search_field = SearchField()
        self.search_field.textChanged.connect(self._text_changed)
        self.search_field.left.connect(lambda: self.software_view.setFocus())
        self.software = SoftwareModel(self)
        self.software_view = ListView(self.software, _SOFTWARE_WIDTHS)
        self.software_view.setSortingEnabled(True)
        self.software_view.sortByColumn(-1, Qt.SortOrder.AscendingOrder)
        self.software_view.selectionModel().currentRowChanged.connect(
            lambda _new, _old: self._select_timer.start())
        self.software_view.typed.connect(self._type)
        self.software.modelReset.connect(self._after_change)
        self.software_view.activated.connect(lambda _index: self.start_game())
        self.sets = SetModel(self)
        self.sets_view = ListView(self.sets, _SET_WIDTHS)
        self.sets_view.selectionModel().currentRowChanged.connect(
            lambda _new, _old: self._show_set())
        self.sets_view.typed.connect(self._type)
        self.sets_view.activated.connect(lambda _index: self.start_game())
        self.details = DetailsPane(self._picture_jobs, self._settings.artwork_roots(), self._cache)

        lists = QSplitter(Qt.Orientation.Vertical)
        lists.addWidget(self.software_view)
        lists.addWidget(self.sets_view)
        lists.setSizes([580, 200])
        left = QWidget()
        layout = QVBoxLayout(left)
        layout.setContentsMargins(4, 4, 0, 0)
        layout.addWidget(self.search_field)
        layout.addWidget(self._strip)
        layout.addWidget(lists)
        middle = QSplitter()
        middle.addWidget(left)
        middle.addWidget(self.details)
        middle.setSizes([880, 520])
        self.setCentralWidget(middle)
        self._message = QLabel()
        self.statusBar().addWidget(self._message)
        self._build_menus()

    def _build_menus(self) -> None:
        game = self.menuBar().addMenu('&Game')
        self._start_action = self._action(game, 'Start', self.start_game)
        self._action(game, 'Quit', self.close, QKeySequence.StandardKey.Quit)
        options = self.menuBar().addMenu('&Options')
        self._action(options, 'Choose MAME…', self._choose_mame)
        self._action(self.menuBar().addMenu('&Help'), 'About', self._about)
        find = QAction(self, shortcut=QKeySequence.StandardKey.Find)
        find.triggered.connect(self._go_to_search)
        self.addAction(find)
        back = QAction(self, shortcut=QKeySequence(Qt.Key.Key_Escape))
        back.triggered.connect(self._clear_search)
        self.addAction(back)

    def _action(self, menu, text: str, slot, shortcut=None) -> QAction:
        action = menu.addAction(text)
        action.triggered.connect(lambda _checked=False: slot())
        if shortcut is not None:
            action.setShortcut(shortcut)
        return action

    def prepare(self) -> None:
        """Make the data usable, read the software list and look for MAME.

        Call it when the window is visible: the messages belong to it.
        """

        try:
            self._first_run.prepare_data(self._ready_to_open, self._give_up)
        except sqlite3.Error as error:
            self._cannot_open(error)

    def _ready_to_open(self) -> None:
        try:
            self.open()
        except (ProfileError, sqlite3.Error) as error:
            self._cannot_open(error)
            return
        self._first_run.find_mame()

    def _cannot_open(self, error) -> None:
        log(f'UMSA window: the databases cannot be opened: {error!r}', level='error')
        QMessageBox.critical(self, TITLE, f'The databases cannot be opened: {error}')
        self._give_up()

    def _give_up(self) -> None:
        """Close the window and end the program with exit code ``1``."""

        self.close()
        QApplication.exit(1)

    def open(self) -> None:
        """Open the databases and read the software list in the background.

        Raises:
            ProfileError: A database cannot be used.
            sqlite3.Error: A database cannot be read.
        """

        context = open_profile(self._host.paths, self._settings.region_preferences)
        self._profile = context.__enter__()
        self._profile_context = context
        self._search = SearchWorker(self._host.paths)
        self._message.setText('Reading the games …')
        self._list_jobs.run(self._read_software, self._show_list, self._list_failed)

    def _read_software(self) -> SoftwareRows:
        # a connection belongs to its thread
        with open_profile(self._host.paths) as profile:
            return SoftwareRows(profile.gamelist.all_software())

    def _show_list(self, rows) -> None:
        self.software.fill(rows)
        self._text_changed(self.search_field.text())
        self.software_view.setFocus()

    def _list_failed(self, error) -> None:
        log(f'UMSA window: the software list failed: {error}', level='error')
        self._message.setText(f'The games cannot be read: {error}')

    # --- search ---------------------------------------------------------------------------

    def _type(self, text: str) -> None:
        self.search_field.setFocus()
        self.search_field.setText(self.search_field.text() + text)

    def _go_to_search(self) -> None:
        self.search_field.setFocus()
        self.search_field.selectAll()

    def _clear_search(self) -> None:
        # with the focus in the list the chosen software stays chosen
        self.software_view.setFocus()
        self.search_field.clear()

    def _text_changed(self, text: str) -> None:
        """Show the titles that contain ``text`` at once; the search of Core follows after a pause."""

        self._answer_timer.stop()
        if self._search is not None:
            self._search.cancel()
        # a result is shown in its own order until a column is clicked
        self.software_view.horizontalHeader().setSortIndicator(-1, Qt.SortOrder.AscendingOrder)
        self._change_search(lambda rows: rows.contain(text))
        self._count()
        if len(text.strip()) >= LIVE_LETTERS:
            self._search_timer.start()
        else:
            self._search_timer.stop()

    def _start_search(self) -> None:
        if self._search is not None:
            self._search.search(self.search_field.text().strip(), None)
            self._answer_timer.start()

    def _take_answer(self) -> None:
        answer = self._search.answer()
        if answer is None:
            return
        self._answer_timer.stop()
        if answer.error:
            log(f'UMSA window: the search failed: {answer.error}', level='error')
            self._message.setText(f'The search failed: {answer.error}')
            return
        header = self.software_view.horizontalHeader()
        column, order = header.sortIndicatorSection(), header.sortIndicatorOrder()

        def add(rows) -> None:
            rows.add_found(answer.found)
            if header.isSortIndicatorShown() and column >= 0:
                rows.sort(column, order == Qt.SortOrder.DescendingOrder)

        self._change_search(add)
        self._count(' with a similar name' if answer.found.fuzzy else '')

    def _change_search(self, action) -> None:
        self._to_first = self.search_field.hasFocus()
        self.software.change(action)
        self._to_first = False

    def _count(self, note: str = '') -> None:
        shown = len(self.software.rows.shown)
        self._message.setText(self._running or f"{shown:,} {'title' if shown == 1 else 'titles'}{note}")

    # --- selection ------------------------------------------------------------------------

    def _after_change(self) -> None:
        """Choose the same software again after the list changed, else the first one."""

        rows = self.software.rows
        position = None if self._to_first else rows.index(self._shown_id)
        if position is None and rows.shown:
            position = 0
        self.software_view.choose(position)
        self._select_timer.start()

    def _software_id(self) -> int | None:
        index = self.software_view.currentIndex()
        return self.software.rows.shown[index.row()]['id'] if index.isValid() else None

    def _show_software(self) -> None:
        """Show the sets of the chosen software."""

        self._select_timer.stop()
        software_id = self._software_id()
        if self._profile is None or (software_id == self._shown_id and self._game is not None):
            return
        self._shown_id, self._game = software_id, None
        if software_id is not None:
            self._game = open_game(self._profile, software_id, self.software.rows.set_id(software_id),
                                   self._settings.vgm_show_machine_list)
        sets = [info for machine in self._game.visible for info in machine] if self._game else []
        self.sets.fill(sets)
        if self._game is None:
            self.details.show_set(None, [], {})
            return
        chosen = self._game.actset['id']
        self.sets_view.choose(next(
            (row for row, info in enumerate(sets) if info['id'] == chosen), 0))

    def _chosen_set(self) -> dict | None:
        index = self.sets_view.currentIndex()
        return self.sets.sets[index.row()] if index.isValid() else None

    def _show_set(self) -> None:
        info = self._chosen_set()
        if info is None or self._game is None:
            return
        # first the sets of the same system
        relatives = sorted(
            (other for other in self.sets.sets
             if other is not info and other['software_id'] == info['software_id']),
            key=lambda other: other['swl_name'] != info['swl_name'])
        self.details.show_set(info, relatives, shown_texts(self._game.dats.get(info['id'], {})))

    # --- start ----------------------------------------------------------------------------

    def start_game(self) -> None:
        """Start the chosen set; the window stays usable while the game runs."""

        # Enter may come before the pause of the selection is over
        self._show_software()
        info = self._chosen_set()
        if info is None or self._running:
            return
        if self._strip.busy:
            self._message.setText('Games can start as soon as the machines of MAME are read')
            return
        software_id, set_id = info['software_id'], info['id']
        self._running = f"{info['gamename']} runs …"
        self._start_action.setEnabled(False)
        self._message.setText(self._running)
        self._start_jobs.run(
            lambda: start_set(self._host, software_id, set_id, self._wait),
            self._game_ended, self._start_failed)

    def _wait(self, milliseconds: int) -> bool:
        return self._closing.wait(milliseconds / 1000.0)

    def _ready(self) -> None:
        self._running = ''
        self._start_action.setEnabled(True)
        self.raise_()
        self.activateWindow()

    def _game_ended(self, outcome) -> None:
        self._ready()
        if not outcome.failed:
            self._message.setText(f'{outcome.name}: {outcome.text}')
            return
        self._count()
        log(f'UMSA window: {outcome.name}: {outcome.text}', level='warning')
        QMessageBox.warning(self, outcome.name, outcome.text)
        if outcome.needs_mame:
            self._choose_mame()

    def _start_failed(self, error) -> None:
        self._ready()
        self._count()
        log(f'UMSA window: the start failed: {error!r}', level='error')
        QMessageBox.warning(self, TITLE, f'The game could not be started: {error}')

    def _choose_mame(self) -> None:
        if not self._strip.busy:
            self._first_run.choose_mame()

    # --- end ------------------------------------------------------------------------------

    def _about(self) -> None:
        QMessageBox.about(
            self, TITLE,
            '<p><b>UMSA MAME Surfer</b><br>Games and data: umsa.info</p>'
            '<p>Free software under the GNU GPL, version 3.</p>'
            f'<p>Uses Qt and PySide6 {PySide6.__version__}, also under the GNU GPL, version 3, '
            f'and Python {sys.version.split()[0]}.</p>')

    def closeEvent(self, event) -> None:
        """End the threads; a game that runs goes on without the window."""

        self._closing.set()
        self._strip.cancel()
        for timer in (self._select_timer, self._search_timer, self._answer_timer):
            timer.stop()
        for jobs in (self._start_jobs, self._list_jobs, self._picture_jobs):
            jobs.close()
        if self._search is not None:
            self._search.close()
        if self._profile_context is not None:
            self._profile_context.__exit__(None, None, None)
            self._profile_context = self._profile = None
        self._cache.close()
        super().closeEvent(event)
