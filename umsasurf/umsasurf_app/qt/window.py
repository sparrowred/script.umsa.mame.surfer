"""The window: folders, software and sets, the versions of the chosen software, its pictures and texts."""

from __future__ import annotations

import sqlite3
import sys
import threading

import PySide6
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import (
    QApplication,
    QLabel,
    QMainWindow,
    QMessageBox,
    QSplitter,
    QTabWidget,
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
from ..library.search_worker import SearchWorker
from .details import DetailsPane
from .first_run import TITLE, FirstRun
from .folder_tree import folder_nodes
from .jobs import JobThread
from .launch import start_set
from .list_rows import SetRows, SoftwareRows
from .models import ListModel, SetModel
from .progress import ProgressStrip
from .views import FolderView, ListView, SearchField

# after the last letter, before the search of Core starts
_SEARCH_PAUSE_MS = 150
_ANSWER_POLL_MS = 30
# moving through the list reads only the software it stops at
_SELECT_PAUSE_MS = 60
_SOFTWARE_WIDTHS = (380, 190, 55, 190)
_ALL_SETS_WIDTHS = (300, 100, 190, 90, 90, 50, 150, 120, 90, 80)
_SET_WIDTHS = (190, 330, 100, 100, 55, 160)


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
        # the chosen folder of the tree, ``None``: all titles
        self._folder = None
        self._game = None
        self._shown_id: int | None = None
        # the row of the long list that was handled last, see ``_choice``
        self._shown_choice: tuple | None = None
        # while a text is typed the best title is chosen, else the choice stays
        self._to_first = False
        self._running = ''
        self._closing = threading.Event()
        self._search: SearchWorker | None = None
        # the list and the long work of the first start
        self._list_jobs = JobThread('umsasurf-list')
        # the sets do not wait for the long work; they are read when their list is first shown
        self._set_jobs = JobThread('umsasurf-sets')
        self._sets_asked = self._sets_read = False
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
        self.search_field.left.connect(lambda: self._view.setFocus())
        self.folders = FolderView()
        self.folders.chosen.connect(self._choose_folder)
        self.software = ListModel(SoftwareRows([]), self)
        self.software_view = self._long_list(self.software, _SOFTWARE_WIDTHS)
        self.all_sets = ListModel(SetRows([], {}), self)
        self.all_sets_view = self._long_list(self.all_sets, _ALL_SETS_WIDTHS)
        self.tabs = QTabWidget(documentMode=True)
        self.tabs.addTab(self.software_view, 'Software')
        self.tabs.addTab(self.all_sets_view, 'Sets')
        # the sets need the systems of the software list
        self.tabs.setTabEnabled(1, False)
        self.tabs.currentChanged.connect(lambda _index: self._change_view())
        self.sets = SetModel(self)
        self.sets_view = ListView(self.sets, _SET_WIDTHS)
        self.sets_view.selectionModel().currentRowChanged.connect(
            lambda _new, _old: self._show_set())
        self.sets_view.typed.connect(self._type)
        self.sets_view.activated.connect(lambda _index: self.start_game())
        self.details = DetailsPane(self._picture_jobs, self._settings.artwork_roots(), self._cache)

        lists = QSplitter(Qt.Orientation.Vertical)
        lists.addWidget(self.tabs)
        lists.addWidget(self.sets_view)
        lists.setSizes([580, 200])
        left = QWidget()
        layout = QVBoxLayout(left)
        layout.setContentsMargins(4, 4, 0, 0)
        layout.addWidget(self.search_field)
        layout.addWidget(self._strip)
        layout.addWidget(lists)
        middle = QSplitter()
        middle.addWidget(self.folders)
        middle.addWidget(left)
        middle.addWidget(self.details)
        middle.setSizes([270, 760, 420])
        self.setCentralWidget(middle)
        self._message = QLabel()
        self.statusBar().addWidget(self._message)
        self._build_menus()

    def _long_list(self, model, widths) -> ListView:
        view = ListView(model, widths)
        view.setSortingEnabled(True)
        view.unsort()
        view.selectionModel().currentRowChanged.connect(
            lambda _new, _old: self._select_timer.start())
        view.typed.connect(self._type)
        model.modelReset.connect(lambda: self._after_change(view))
        view.activated.connect(lambda _index: self.start_game())
        return view

    @property
    def _view(self) -> ListView:
        """The long list that is visible."""
        return self.tabs.currentWidget()

    def _build_menus(self) -> None:
        game = self.menuBar().addMenu('&Game')
        self._start_action = self._action(game, 'Start', self.start_game)
        self._software_action = self._action(game, 'Show in the software list', self._go_to_software)
        self._software_action.setEnabled(False)
        self.all_sets_view.setContextMenuPolicy(Qt.ContextMenuPolicy.ActionsContextMenu)
        self.all_sets_view.addActions([self._start_action, self._software_action])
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
        software: list = []

        # a connection belongs to its thread
        def read_software() -> SoftwareRows:
            with open_profile(self._host.paths) as profile:
                software.extend(profile.gamelist.all_software())
            return SoftwareRows(software)

        def read_folders() -> list:
            with open_profile(self._host.paths) as profile:
                return folder_nodes(profile.gamelist.folders(software))

        self._list_jobs.run(read_software, self._show_list, self._list_failed)
        self._list_jobs.run(
            read_folders, lambda nodes: self.folders.fill(nodes, len(software)), self._list_failed)

    def _show_list(self, rows) -> None:
        self.software.fill(rows)
        self._text_changed(self.search_field.text())
        self.software_view.setFocus()
        self.tabs.setTabEnabled(1, True)

    def _read_sets(self) -> None:
        """Read all sets in the background, once."""

        if self._sets_asked:
            return
        self._sets_asked = True
        systems, tunes = self.software.rows.systems(), self._settings.vgm_show_machine_list

        def read() -> SetRows:
            with open_profile(self._host.paths) as profile:
                return SetRows(profile.gamelist.all_sets(tunes), systems)

        self._set_jobs.run(read, self._show_sets, self._sets_failed)

    def _sets_failed(self, error) -> None:
        # the next look at the list tries again
        self._sets_asked = False
        self._list_failed(error)

    def _show_sets(self, rows) -> None:
        self._sets_read = True
        rows.limit(self._folder)
        rows.contain(self.search_field.text())
        self.all_sets.fill(rows)
        self._count()

    def _list_failed(self, error) -> None:
        log(f'UMSA window: a list failed: {error}', level='error')
        self._message.setText(f'The games cannot be read: {error}')

    # --- folders and the two lists ----------------------------------------------------------

    def _choose_folder(self, folder) -> None:
        self._folder = folder
        self._filter_view()

    def _change_view(self) -> None:
        """Bring the list that became visible to the folder, the text and the chosen game."""

        sets = self._view is self.all_sets_view
        self._software_action.setEnabled(sets)
        if sets:
            self._read_sets()
        # with the focus in the list the chosen game stays chosen
        self._view.setFocus()
        self._filter_view()

    def _filter_view(self) -> None:
        """Show what the folder and the text leave of the visible list."""

        text, view = self.search_field.text(), self._view

        def leave(rows) -> None:
            rows.limit(self._folder)
            rows.contain(text)
            view.sort_again(rows)

        self._change_rows(leave)
        self._count()
        self._search_later(text)

    def _go_to_software(self) -> None:
        """Show the software of the chosen set in the software list, if need be without folder and text."""

        self._show_software()
        software_id = self._shown_id
        self.tabs.setCurrentWidget(self.software_view)
        if self.software.rows.index(software_id) is None:
            self.search_field.clear()
        if self.software.rows.index(software_id) is None:
            self.folders.choose_all()

    # --- search ---------------------------------------------------------------------------

    def _type(self, text: str) -> None:
        self.search_field.setFocus()
        self.search_field.setText(self.search_field.text() + text)

    def _go_to_search(self) -> None:
        self.search_field.setFocus()
        self.search_field.selectAll()

    def _clear_search(self) -> None:
        # with the focus in the list the chosen game stays chosen
        self._view.setFocus()
        self.search_field.clear()

    def _text_changed(self, _text: str) -> None:
        """Show the titles that contain the text at once; the search of Core follows after a pause."""

        if self._view is self.software_view:
            # a result is shown in its own order until a column is clicked
            self.software_view.unsort()
        self._filter_view()

    def _search_later(self, text: str) -> None:
        """Drop the running search; the software list gets another one for ``text``."""

        self._search_timer.stop()
        self._answer_timer.stop()
        if self._search is not None:
            self._search.cancel()
        if self._view is self.software_view and len(text.strip()) >= LIVE_LETTERS:
            self._search_timer.start()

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

        def add(rows) -> None:
            rows.add_found(answer.found)
            self.software_view.sort_again(rows)

        self._change_rows(add)
        self._count(' with a similar name' if answer.found.fuzzy else '')

    def _change_rows(self, action) -> None:
        self._to_first = self.search_field.hasFocus()
        self._view.model().change(action)
        self._to_first = False

    def _count(self, note: str = '') -> None:
        shown, name = len(self._view.model().rows.shown), 'title'
        if self._view is self.all_sets_view:
            name = 'set'
            if not self._sets_read:
                self._message.setText(self._running or 'Reading the sets …')
                return
        self._message.setText(self._running or f"{shown:,} {name}{'' if shown == 1 else 's'}{note}")

    # --- selection ------------------------------------------------------------------------

    def _after_change(self, view) -> None:
        """Choose the same game again after a list changed, else the first one."""

        if view is not self._view:
            return
        rows = view.model().rows
        position = None
        if not self._to_first:
            info = self._chosen_set()
            position = rows.index(self._shown_id if view is self.software_view
                                  else info and info['id'])
        if position is None and rows.shown:
            position = 0
        view.choose(position)
        self._select_timer.start()

    def _choice(self) -> tuple[int | None, int | None]:
        """Return the chosen software and its set, ``None`` for the usual one."""

        index, rows = self._view.currentIndex(), self._view.model().rows
        if not index.isValid():
            return None, None
        row = rows.shown[index.row()]
        if self._view is self.all_sets_view:
            return row.software_id, row.id
        return row['id'], rows.set_id(row['id'])

    def _show_software(self) -> None:
        """Show all versions of the chosen software."""

        self._select_timer.stop()
        choice = software_id, set_id = self._choice()
        reading = self._view is self.all_sets_view and not self._sets_read
        # another version chosen in the lower table stays chosen
        if self._profile is None or reading or choice == self._shown_choice:
            return
        self._shown_choice = choice
        if software_id == self._shown_id and self._game is not None:
            self.sets_view.choose(self.sets.index_of(set_id))
            return
        self._shown_id, self._game = software_id, None
        if software_id is not None:
            self._game = open_game(
                self._profile, software_id, set_id, self._settings.vgm_show_machine_list)
        self.sets.fill([info for machine in self._game.visible for info in machine]
                       if self._game else [])
        if self._game is None:
            self.details.show_set(None, [], {})
            return
        self.sets_view.choose(self.sets.index_of(self._game.actset['id']) or 0)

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
        for jobs in (self._start_jobs, self._list_jobs, self._set_jobs, self._picture_jobs):
            jobs.close()
        if self._search is not None:
            self._search.close()
        if self._profile_context is not None:
            self._profile_context.__exit__(None, None, None)
            self._profile_context = self._profile = None
        self._cache.close()
        super().closeEvent(event)
