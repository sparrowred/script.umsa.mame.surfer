"""The window: folders, software and sets, the versions of the chosen software, its pictures and info."""

from __future__ import annotations

import json
import sqlite3
import threading
from functools import partial
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QSplitter,
    QToolButton,
    QVBoxLayout,
    QWidget,
)
from umsa_core.archive_cache import ArchiveCache
from umsa_core.dat_texts import shown_texts
from umsa_core.library import ProfileError, open_profile
from umsa_core.logging import log
from umsa_core_python import MEDIA_CACHE_DIR

from ..library.find import filter_selections, open_game
from ..library.folder_tree import SetFolder, folder_nodes
from ..library.list_rows import SetRows, SoftwareRows
from ..library.personal import Personal, read_personal, toggle_favourite
from ..library.scans import SCANS
from ..library.search import LIVE_LETTERS
from ..library.search_worker import SearchWorker
from . import help_menu
from .details import DetailsPane
from .emulator_dialog import EmulatorDialog
from .filter_dialog import LISTS_PLACE, FilterDialog
from .first_run import TITLE, FirstRun
from .game_lists import GameLists
from .jobs import JobThread
from .launch import start_set
from .launch_ui import Questions, WindowUi
from .models import SetModel
from .music import Music, MusicMenu
from .panes import FOLDERS, INFO, PICTURES, PLAYER, VERSIONS, PaneMenu
from .player_pane import PlayerPane
from .progress import ProgressStrip
from .settings_dialog import SettingsDialog
from .tile_pictures import TilePictures
from .tiles import TileMenu
from .track_list import TrackList
from .updates import DATABASE, Updates
from .views import FolderView, ListView, SearchField
from .window_state import WindowState

# after the last letter, before the search of Core starts
_SEARCH_PAUSE_MS = 150
_ANSWER_POLL_MS = 30
# moving through the list reads only the software it stops at
_SELECT_PAUSE_MS = 60
# a message stays longer than a glance at the list takes
_TELL_MS = 10000
_VERSION_WIDTHS = (190, 330, 100, 100, 55, 160)
_NO_FILTER = 'All games'
# who else uses a saved filter
_MUSIC_PLACE = 'music'


class MainWindow(QMainWindow):
    """The window on the data of a ``PythonHost``; empty until :meth:`prepare` was called."""

    def __init__(self, host, kind: str, state_file: Path | None = None, warnings=list) -> None:
        """Build the empty window.

        Args:
            kind: ``Home.kind`` of the data.
            state_file: Where the window remembers how it was left; ``None``: nowhere.
            warnings: Returns the warnings of Core so far, see ``Jukebox``.

        Raises:
            ValueError: The settings are no XML.
            OSError: The settings cannot be read.
        """

        super().__init__()
        self._host, self._settings = host, host.settings()
        self._profile_context = None
        self._profile = None
        self._state = WindowState(state_file)
        # what is chosen again when the lists are there, and whether that was done
        self._left = {name: self._state.text(name) for name in ('tab', 'filter', 'folder')}
        self._restored = False
        # list and name of the chosen set: another database gives it another ID
        self._left_set: tuple | None = None
        # the set of a software that is shown instead of the usual one, once
        self._version: tuple[int | None, int | None] = (None, None)
        # until the software list of these databases is there
        self._waiting = True
        # the selections of the chosen filter, ``None`` without one
        self._selections: dict | None = None
        self._game = None
        self._shown_id: int | None = None
        # the row of the long list that was handled last, see ``GameLists.choice``
        self._shown_choice: tuple | None = None
        self._running = False
        self._closing = threading.Event()
        self._search: SearchWorker | None = None
        # the list and the long work of the first start
        self._list_jobs = JobThread('umsasurf-list')
        # the sets do not wait for the long work; they are read when their list is first shown
        self._set_jobs = JobThread('umsasurf-sets')
        self._sets_asked = False
        self._filter_jobs = JobThread('umsasurf-filter', newest_only=True)
        self._count_jobs = JobThread('umsasurf-count', newest_only=True)
        self._personal_jobs = JobThread('umsasurf-personal')
        self._game_jobs = JobThread('umsasurf-game', newest_only=True)
        self._picture_jobs = JobThread('umsasurf-pictures', newest_only=True)
        self._track_jobs = JobThread('umsasurf-tracks', newest_only=True)
        self._tile_jobs = JobThread('umsasurf-tiles')
        self._start_jobs = JobThread('umsasurf-start')
        self.music = Music(self, host, self._personal_jobs, warnings)
        self._cache = self._new_cache()
        self._strip = ProgressStrip(self._list_jobs)
        self.updates = Updates(self, host, self._strip, self._wait)
        self._first_run = FirstRun(self, host, kind, self._strip, self.updates)
        self._build()
        self.music.told.connect(self.tell)
        self.music.favourites_changed.connect(self.details.pictures.tracks.read_again)
        self._questions = Questions(self)
        self.emulator_dialog = EmulatorDialog(self, host, self._personal_jobs)
        self.emulator_dialog.chosen.connect(self.start_game)
        self.settings_dialog = SettingsDialog(self, host, self._personal_jobs)
        self.settings_dialog.changed.connect(self._settings_changed)
        self.filter_dialog = FilterDialog(self, host, self._personal_jobs, self._count_jobs)
        self.filter_dialog.changed.connect(self._filters_changed)
        self._select_timer = self._timer(_SELECT_PAUSE_MS, self._show_software)
        self._search_timer = self._timer(_SEARCH_PAUSE_MS, self._start_search)
        self._answer_timer = self._timer(_ANSWER_POLL_MS, self._take_answer, single=False)
        self._restore_layout()

    def _new_cache(self) -> ArchiveCache:
        return ArchiveCache(
            str(self._host.temp_dir / MEDIA_CACHE_DIR), self._settings.media_cache_mb * 2**20,
            mode=self._settings.media_cache_mode)

    def _timer(self, milliseconds: int, slot, single: bool = True) -> QTimer:
        timer = QTimer(self, singleShot=single, interval=milliseconds)
        timer.timeout.connect(slot)
        return timer

    def _build(self) -> None:
        self.setWindowTitle(TITLE)
        self.resize(1400, 820)
        key = QKeySequence(QKeySequence.StandardKey.Find).toString(
            QKeySequence.SequenceFormat.NativeText)
        self.search_field = SearchField(f'Search ({key})')
        self.search_field.textChanged.connect(self._text_changed)
        self.search_field.left.connect(lambda: self.lists.view.setFocus())
        self.filter_box = QComboBox()
        self.filter_box.setToolTip('Filter')
        # a long name does not widen the pane
        self.filter_box.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.filter_box.addItem(_NO_FILTER, None)
        self.filter_box.currentIndexChanged.connect(lambda _index: self._choose_filter())
        self.filter_button = QToolButton(text='…', toolTip='Edit the filters')
        self.filter_button.clicked.connect(lambda _checked=False: self._edit_filters())
        self.folders = FolderView()
        self.folders.show_personal(Personal().folders())
        self.folders.chosen.connect(self._choose_folder)
        self._tile_pictures = TilePictures(self._host, self._tile_jobs)
        self.lists = GameLists(self._tile_pictures)
        self.lists.currentChanged.connect(lambda _index: self._change_view())
        self.lists.moved.connect(lambda: self._select_timer.start())
        self.lists.started.connect(self.start_game)
        self.lists.typed.connect(self._type)
        self.sets = SetModel(self)
        self.sets_view = ListView(self.sets, _VERSION_WIDTHS)
        self.sets_view.selectionModel().currentRowChanged.connect(
            lambda _new, _old: self._show_set())
        self.sets_view.typed.connect(self._type)
        self.sets_view.activated.connect(lambda _index: self.start_game())
        tracks = TrackList(self._host, self.music, self._track_jobs)
        tracks.play.connect(
            lambda track, album: self.music.play_track(track, tracks.gamename, album))
        self.details = DetailsPane(
            self._picture_jobs, self._settings.artwork_roots(), self._cache, tracks)
        self.player_pane = PlayerPane(self.music)

        self._rows = QSplitter(Qt.Orientation.Vertical, childrenCollapsible=False)
        self._rows.addWidget(self.lists)
        self._rows.addWidget(self.sets_view)
        self._rows.setSizes([580, 200])
        self._panes = QSplitter(childrenCollapsible=False)
        search = QWidget()
        line = QHBoxLayout(search)
        line.setContentsMargins(0, 0, 0, 0)
        line.addWidget(self.search_field, 2)
        line.addWidget(self.filter_box, 1)
        line.addWidget(self.filter_button)
        self._side = QSplitter(Qt.Orientation.Vertical, childrenCollapsible=False)
        self._folder_pane = _column(self.folders)
        self._side.addWidget(self._folder_pane)
        self._side.addWidget(self.player_pane)
        self._side.setSizes([640, 140])
        self._side.setStretchFactor(0, 1)
        self._panes.addWidget(self._side)
        self._panes.addWidget(_column(search, self._strip, self._rows))
        self._panes.addWidget(self.details)
        self._panes.setSizes([270, 760, 420])
        self.setCentralWidget(self._panes)
        # everything that shows the databases, not the progress
        self._parts = (search, self.folders, self._rows, self.details)
        self._message = QLabel()
        self.statusBar().addWidget(self._message)
        # the chosen folder while the tree does not show it
        self._folder_label = QLabel()
        self.statusBar().addPermanentWidget(self._folder_label)
        self._build_menus()

    def _build_menus(self) -> None:
        game = self.menuBar().addMenu('&Game')
        self._start_action = self._action(game, 'Start', self.start_game)
        self._start_with_action = self._action(
            game, 'Start with …', self._choose_emulator, help_menu.START_WITH_KEY)
        self._favourite_action = self._action(
            game, 'Favourite', self._toggle_favourite, help_menu.FAVOURITE_KEY)
        self._software_action = self._action(
            game, 'Show in the software list', self._go_to_software, help_menu.TO_SOFTWARE_KEY)
        self._software_action.setEnabled(False)
        of_software, of_sets = self.lists.tiles
        for view in (self.lists.software_view, of_software, self.lists.all_sets_view, of_sets, self.sets_view):
            view.setContextMenuPolicy(Qt.ContextMenuPolicy.ActionsContextMenu)
            view.addActions([self._start_action, self._start_with_action, self._favourite_action])
        for view in (self.lists.all_sets_view, of_sets):
            view.addAction(self._software_action)
        self._action(game, 'Quit', self.close, QKeySequence.StandardKey.Quit)
        view = self.menuBar().addMenu('&View')
        self._action(view, 'Software', lambda: self._show_tab(0), help_menu.SOFTWARE_KEY)
        self._action(view, 'Sets', lambda: self._show_tab(1), help_menu.SETS_KEY)
        self._clones_action = view.addAction('Clones below their parent')
        self._clones_action.setCheckable(True)
        self._clones_action.setChecked(True)
        self._clones_action.toggled.connect(self._put_clones_below)
        self.tile_menu = TileMenu(view, self.lists, help_menu.TILES_KEY)
        self._action(view, 'Filters …', self._edit_filters, help_menu.FILTERS_KEY)
        self.pane_menu = PaneMenu(
            view.addMenu('Show'),
            {FOLDERS: self._folder_pane, PLAYER: self.player_pane, VERSIONS: self.sets_view,
             PICTURES: self.details.pictures, INFO: self.details.info},
            {self._side: (FOLDERS, PLAYER), self.details: (PICTURES, INFO)})
        self.pane_menu.changed.connect(self._pane_changed)
        self._action(view, 'Next part of the window', lambda: self._change_pane(1), help_menu.NEXT_PANE_KEY)
        self._action(view, 'Part before', lambda: self._change_pane(-1), help_menu.PANE_BEFORE_KEY)
        self._music_menu = MusicMenu(
            self.menuBar().addMenu('&Music'), self.music, self._filter_names, self.show_settings)
        update = self.menuBar().addMenu('&Update')
        self._action(update, DATABASE, self.updates.load_database)
        update.addSeparator()
        for kind, name in SCANS.items():
            self._action(update, name, partial(self.updates.choose_scan, kind))
        options = self.menuBar().addMenu('&Options')
        self._action(options, 'Settings …', self.show_settings, QKeySequence.StandardKey.Preferences)
        about = self.menuBar().addMenu('&Help')
        self._action(about, 'Keys', lambda: help_menu.show_keys(self), help_menu.KEYS_KEY)
        self._action(about, 'About', lambda: help_menu.show_about(self))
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
        if self.open_again():
            self._first_run.find_mame()

    def open_again(self) -> bool:
        """Open the databases like :meth:`open`; a failure is told and closes the window."""

        try:
            self.open()
        except (ProfileError, sqlite3.Error) as error:
            self._cannot_open(error)
            return False
        return True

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

        Open databases are read again: tab, filter, folder and game stay chosen.

        Raises:
            ProfileError: A database cannot be used.
            sqlite3.Error: A database cannot be read.
        """

        self._close_data()
        context = open_profile(self._host.paths, self._settings.region_preferences)
        self._profile = context.__enter__()
        self._profile_context = context
        self._search = SearchWorker(self._host.paths)
        self.music.open(self._profile)
        self._tile_pictures.use(self._settings, self._cache)
        self._personal_jobs.run(self._read_personal, self._show_personal, self._list_failed)
        if self._left_set is not None:
            swl_name, name = self._left_set
            for info in self._profile.games.find_sets(name, swl_name):
                self.lists.kept = self._version = (info['software_id'], info['set_id'])
        self._fill_filters(self._profile.history.list_filter_names())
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
            read_folders,
            lambda nodes: self._show_folders(nodes, frozenset(row['id'] for row in software)),
            self._list_failed)

    def _close_data(self) -> None:
        """Close the databases and remember what is chosen; nothing happens without open ones."""

        for timer in (self._select_timer, self._search_timer, self._answer_timer):
            timer.stop()
        if self._profile_context is None:
            return
        if self._restored:
            self._left = self._choice()
        info = self._chosen_set()
        # without a set the choice of the lists stays
        self._left_set = (info['swl_name'], info['name']) if info is not None else None
        self._search.close()
        self._profile_context.__exit__(None, None, None)
        self._search = self._profile_context = self._profile = None
        self._restored = self._sets_asked = self.lists.sets_read = False
        self._shown_choice = self._shown_id = self._game = None

    def release(self) -> list[threading.Event]:
        """Close the databases, so that ``umsa.db`` can be replaced; nothing can be used until :meth:`open`.

        Returns:
            Events that are set when the threads do not read any more.
        """

        self.music.close()
        self._tile_pictures.stop()
        self._close_data()
        # the IDs of the next database may be others
        self.lists.passing, self._selections = None, None
        self.folders.show_passing(None)
        self.folders.choose_all()
        self.sets.fill([])
        for part in self._parts:
            part.setEnabled(False)
        self._waiting = True
        return [jobs.idle() for jobs in (
            self._set_jobs, self._filter_jobs, self._count_jobs, self._personal_jobs,
            self._game_jobs, self._track_jobs, self._tile_jobs)]

    def _choice(self) -> dict:
        """Return tab, filter and folder as the state of the window keeps them."""

        return {'tab': 'sets' if self.lists.shows_sets else 'software',
                'filter': self.filter_box.currentData() or '',
                'folder': json.dumps(self.folders.path())}

    def _fill_filters(self, names) -> None:
        """Offer the saved filters ``names`` and choose the last one again, if it is still there."""

        self.filter_box.blockSignals(True)
        self.filter_box.clear()
        self.filter_box.addItem(_NO_FILTER, None)
        for name in names:
            self.filter_box.addItem(name, name)
        self.filter_box.setCurrentIndex(max(0, self.filter_box.findData(self._left['filter'] or None)))
        self.filter_box.blockSignals(False)
        self._choose_filter()

    def _show_list(self, rows) -> None:
        for part in self._parts:
            part.setEnabled(True)
        self.lists.fill_software(rows)
        self._filter_view()
        if self._waiting:
            self._waiting = False
            self.lists.view.setFocus()
        if self.lists.shows_sets:
            self._read_sets()

    def _show_folders(self, nodes, software_ids) -> None:
        self.folders.fill(nodes, software_ids)
        self.folders.choose(_names(self._left['folder']))
        if self._left['tab'] == 'sets':
            self._show_tab(1)
        self._restored = True

    def _read_sets(self) -> None:
        """Read all sets in the background, once."""

        if self._sets_asked or self._profile is None:
            return
        self._sets_asked = True
        systems, tunes = self.lists.software.rows.systems(), self._settings.vgm_show_machine_list

        def read() -> SetRows:
            with open_profile(self._host.paths) as profile:
                return SetRows(profile.gamelist.all_sets(tunes), systems)

        self._set_jobs.run(read, self._show_sets, self._sets_failed)

    def _sets_failed(self, error) -> None:
        # the next look at the list tries again
        self._sets_asked = False
        self._list_failed(error)

    def _show_sets(self, rows) -> None:
        self.lists.fill_sets(rows)
        if self.lists.shows_sets:
            self._filter_view()

    def _list_failed(self, error) -> None:
        log(f'UMSA window: a list failed: {error}', level='error')
        self._message.setText(f'The games cannot be read: {error}')

    # --- filter, folder and list ------------------------------------------------------------

    def _filter_names(self) -> list[str]:
        return [self.filter_box.itemData(row) for row in range(1, self.filter_box.count())]

    def _choose_filter(self) -> None:
        """Read in the background which sets the chosen filter lets pass."""

        name = self.filter_box.currentData()

        def read() -> tuple:
            with open_profile(self._host.paths) as profile:
                selections = filter_selections(profile, name)
                profile.gamelist.define_filter(selections)
                return name, selections, profile.gamelist.passing_sets()

        if name is None:
            self._show_filter((None, None, None))
        else:
            self._filter_jobs.run(
                read, self._show_filter, lambda error: self._filter_failed(name, error))

    def _show_filter(self, result) -> None:
        name, selections, passing = result
        # another one was chosen in the meantime
        if name != self.filter_box.currentData():
            return
        self._selections, self.lists.passing = selections, passing
        self.folders.show_passing(None if passing is None else frozenset(passing.values()))
        self._filter_view()

    def _filter_failed(self, name: str, error) -> None:
        log(f'UMSA window: the filter {name} failed: {error}', level='error')
        if name != self.filter_box.currentData():
            return
        self.filter_box.setCurrentIndex(0)
        QMessageBox.warning(self, TITLE, f'The filter cannot be used: {error}')

    def _edit_filters(self) -> None:
        if self._waiting:
            self.tell('The filters can be changed as soon as the games are there')
        else:
            self.filter_dialog.ask({
                LISTS_PLACE: self.filter_box.currentData(), _MUSIC_PLACE: self.music.filter_name})

    def _filters_changed(self, used: dict) -> None:
        """Offer the changed filters and use those of ``used``, see ``FilterDialog.ask``."""

        # closing the window closes the dialog too
        if self._closing.is_set():
            return
        self._left['filter'] = used[LISTS_PLACE] or ''
        self._fill_filters(self._profile.history.list_filter_names())
        if used[_MUSIC_PLACE] or self.music.filter_name:
            self.music.choose_filter(used[_MUSIC_PLACE])

    def _choose_folder(self, folder) -> None:
        self.lists.folder = folder
        self._name_folder()
        self._filter_view()

    def _name_folder(self) -> None:
        """Name the chosen folder in the status bar while the tree is hidden: it still limits the lists."""

        hidden = self.lists.folder is not None and not self.pane_menu.is_shown(FOLDERS)
        self._folder_label.setText(f"Folder: {' > '.join(self.folders.path())}" if hidden else '')

    def _pane_changed(self, name: str, had_focus: bool) -> None:
        if name == FOLDERS:
            self._name_folder()
        if had_focus:
            self.lists.view.setFocus()

    def _show_tab(self, index: int) -> None:
        if self.lists.isTabEnabled(index):
            self.lists.setCurrentIndex(index)

    def _change_view(self) -> None:
        """Bring the list that became visible to the folder, the text and the chosen game."""

        self._software_action.setEnabled(self.lists.shows_sets)
        if self.lists.shows_sets:
            self._read_sets()
        self.lists.view.setFocus()
        self._filter_view()

    def _filter_view(self, to_first: bool = False) -> None:
        """Show what filter, folder and text leave of the visible list."""

        text = self.search_field.text()
        self.lists.apply(text, to_first)
        self._count()
        self._search_later(text)

    def _put_clones_below(self, below: bool) -> None:
        self.lists.put_clones_below(below)
        if self.lists.shows_sets:
            self._filter_view()

    def _go_to_software(self) -> None:
        """Show the software of the chosen set in the software list, if need be without folder, text, filter."""

        self._show_software()
        software_id = self._shown_id
        if software_id is None:
            return
        self._show_tab(0)
        hiding = (self.search_field.clear, self.folders.choose_all,
                  lambda: self.filter_box.setCurrentIndex(0))
        for show_more in hiding:
            if self.lists.software.rows.index(software_id) is None:
                show_more()

    def _change_pane(self, step: int) -> None:
        """Move the focus to the next part of the window, or back; from elsewhere to the list."""

        panes = [pane for pane in (
            self.folders, self.player_pane.play_button, self.lists.view, self.sets_view,
            self.details.pictures.tabBar(), self.details.info.sections)
            if pane.isVisible() and pane.isEnabled()]
        # until the games are there
        if self.lists.view not in panes:
            return
        in_list = panes.index(self.lists.view)
        place = next((place for place, pane in enumerate(panes) if pane.hasFocus()), in_list - step)
        panes[(place + step) % len(panes)].setFocus()

    # --- search ---------------------------------------------------------------------------

    def _type(self, text: str) -> None:
        self.search_field.setFocus()
        self.search_field.setText(self.search_field.text() + text)

    def _go_to_search(self) -> None:
        self.search_field.setFocus()
        self.search_field.selectAll()

    def _clear_search(self) -> None:
        # with the focus in the list the chosen game stays chosen
        self.lists.view.setFocus()
        self.search_field.clear()

    def _text_changed(self, _text: str) -> None:
        """Show the titles that contain the text at once; the search of Core follows after a pause."""

        if not self.lists.shows_sets:
            # a result is shown in its own order until a column is clicked
            self.lists.software_view.unsort()
        self._filter_view(self.search_field.hasFocus())

    def _search_later(self, text: str) -> None:
        """Drop the running search; the software list gets another one for ``text``."""

        self._search_timer.stop()
        self._answer_timer.stop()
        if self._search is not None:
            self._search.cancel()
        if not self.lists.shows_sets and len(text.strip()) >= LIVE_LETTERS:
            self._search_timer.start()

    def _start_search(self) -> None:
        if self._search is not None:
            self._search.search(self.search_field.text().strip(), self._selections)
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
        self.lists.add_found(answer.found, self.search_field.hasFocus())
        found = answer.found
        self._count(' with a similar name' if found.fuzzy else
                    f', {found.hidden:,} hidden by the filter' if found.hidden else '')

    def _count(self, note: str = '') -> None:
        # until the software list is there the message tells what is going on
        if not self.lists.isTabEnabled(1):
            return
        shown, name = len(self.lists.rows.shown), 'title'
        if self.lists.shows_sets:
            name = 'set'
            if not self.lists.sets_read:
                self._message.setText('Reading the sets …')
                return
        self._message.setText(f"{shown:,} {name}{'' if shown == 1 else 's'}{note}")

    # --- selection ------------------------------------------------------------------------

    def _show_software(self) -> None:
        """Show all versions of the chosen software."""

        self._select_timer.stop()
        choice = software_id, set_id = self.lists.choice()
        reading = self._waiting or (self.lists.shows_sets and not self.lists.sets_read)
        # another version chosen in the lower table stays chosen
        if self._profile is None or reading or choice == self._shown_choice:
            return
        self._shown_choice = choice
        if software_id == self._shown_id and self._game is not None:
            self.sets_view.choose(self.sets.index_of(set_id))
            return
        self._shown_id = software_id
        self.lists.kept = choice
        if set_id is None and self._version[0] == software_id:
            set_id = self._version[1]
        self._version = (None, None)
        tunes = self._settings.vgm_show_machine_list
        if software_id is None:
            self._show_game(None)
        elif self.updates.writing:
            self._show_game(None)
            self._read_game(choice, set_id, tunes)
        else:
            self._show_game(open_game(self._profile, software_id, set_id, tunes))

    def _read_game(self, choice: tuple, set_id: int | None, tunes: bool) -> None:
        """Show the chosen software when it is read: while a scan writes that can take seconds."""

        def read():
            with open_profile(self._host.paths, self._settings.region_preferences) as profile:
                return open_game(profile, choice[0], set_id, tunes)

        def show(game) -> None:
            if choice == self._shown_choice:
                self._show_game(game)

        def failed(error) -> None:
            log(f'UMSA window: a game cannot be read during a scan: {error}', level='warning')
            if choice == self._shown_choice:
                self._shown_choice = self._shown_id = None
                self._message.setText('The game can be shown when the scan is done')

        self._game_jobs.run(read, show, failed)

    def _show_game(self, game) -> None:
        self._game = game
        self.sets.fill([info for machine in game.visible for info in machine] if game else [])
        if game is None:
            self.details.show_set(None, [], {})
            return
        self.sets_view.choose(self.sets.index_of(game.actset['id']) or 0)

    def _chosen_set(self) -> dict | None:
        index = self.sets_view.currentIndex()
        return self.sets.sets[index.row()] if index.isValid() else None

    def _show_set(self) -> None:
        info = self._chosen_set()
        if info is None or self._game is None:
            return
        self.lists.kept = (self._shown_id, info['id'])
        self.details.show_set(
            info, self.sets.sets, shown_texts(self._game.dats.get(info['id'], {})), self._game)

    # --- favourites and play times --------------------------------------------------------

    def _read_personal(self) -> Personal:
        with open_profile(self._host.paths) as profile:
            return read_personal(profile)

    def _toggle_favourite(self) -> None:
        """Make the chosen set the favourite of its game, or take that away."""

        self._show_software()
        info = self._chosen_set()
        if info is not None:
            self._personal_jobs.run(lambda: toggle_favourite(self._host.paths, info['id']),
                                    self._show_personal, self._favourite_failed)

    def _favourite_failed(self, error) -> None:
        log(f'UMSA window: the favourite was not saved: {error}', level='error')
        QMessageBox.warning(self, TITLE, f'The favourite was not saved: {error}')

    def _show_personal(self, personal: Personal) -> None:
        self.sets.mark_favourites(personal.favourites)
        self.folders.show_personal(personal.folders())
        self.lists.show_personal(personal)
        # one of the two folders that just changed
        if isinstance(self.lists.folder, SetFolder):
            self._choose_folder(self.folders.folder())

    # --- start ----------------------------------------------------------------------------

    def _choose_emulator(self) -> None:
        self._show_software()
        info = self._chosen_set()
        if info is not None and not self._running:
            self.emulator_dialog.ask(info)

    def start_game(self, emulator: dict | None = None) -> None:
        """Start the chosen set; the window stays usable while the game runs.

        Args:
            emulator: ``None``: the default one of the set.
        """

        # Enter may come before the pause of the selection is over
        self._show_software()
        info = self._chosen_set()
        if info is None or self._running:
            return
        if self._strip.busy:
            self.tell('Games can start as soon as nothing else runs')
            return
        software_id, set_id = info['software_id'], info['id']
        self._running = True
        self._start_action.setEnabled(False)
        self._start_with_action.setEnabled(False)
        self.music.suspend()
        ui = WindowUi(info['gamename'], self._strip, self._questions, self._wait)
        self._start_jobs.run(
            lambda: start_set(self._host, software_id, set_id, emulator, ui, self._wait),
            self._game_ended, self._start_failed)

    def tell(self, text: str) -> None:
        """Show ``text`` for a while instead of the number of titles."""
        self.statusBar().showMessage(text, _TELL_MS)

    def _wait(self, milliseconds: int) -> bool:
        return self._closing.wait(milliseconds / 1000.0)

    def _ready(self) -> None:
        self._running = False
        self._strip.end()
        self._start_action.setEnabled(True)
        self._start_with_action.setEnabled(True)
        self.music.resume()
        self.raise_()
        self.activateWindow()

    def _game_ended(self, outcome) -> None:
        self._ready()
        self._personal_jobs.run(self._read_personal, self._show_personal, self._list_failed)
        if not outcome.failed:
            self._message.setText(f'{outcome.name}: {outcome.text}')
            return
        self._count()
        log(f'UMSA window: {outcome.name}: {outcome.text}', level='warning')
        QMessageBox.warning(self, outcome.name, outcome.text)
        if outcome.needs_mame:
            self.show_settings('mame_exe', 'Only MAME can start this game: choose its program file.')

    def _start_failed(self, error) -> None:
        self._ready()
        self._count()
        log(f'UMSA window: the start failed: {error!r}', level='error')
        QMessageBox.warning(self, TITLE, f'The game could not be started: {error}')

    def show_settings(self, name: str = '', hint: str = '') -> None:
        """Open the settings, with ``hint`` and at the setting ``name``."""

        if self._strip.busy or self._running:
            self.tell('The settings can be changed as soon as nothing runs')
        else:
            self.settings_dialog.ask(name, hint)

    def _settings_changed(self, names) -> None:
        """Use the changed settings ``names`` at once and offer to read what they lead to."""

        # closing the window closes the dialog too, even one that is not shown
        if self._closing.is_set():
            return
        self._settings = self._host.settings()
        old, self._cache = self._cache, self._new_cache()
        # it may wait for a copy that is still made
        self._personal_jobs.run(old.close, lambda _nothing: None, lambda _error: None)
        self.details.pictures.use(self._settings.artwork_roots(), self._cache)
        # another player, or another folder with music
        self.music.close()
        if self.open_again():
            self.updates.offer(names)

    # --- end ------------------------------------------------------------------------------

    def _restore_layout(self) -> None:
        """Give the window the size, the columns and the order it was left with."""

        self.restoreGeometry(self._state.state('window'))
        self._panes.restoreState(self._state.state('panes'))
        self._rows.restoreState(self._state.state('rows'))
        self._side.restoreState(self._state.state('side'))
        self.details.restoreState(self._state.state('details'))
        # the state of an older version allows it again; the menu hides parts, and can show them again
        for splitter in (self._panes, self._rows, self._side, self.details):
            splitter.setChildrenCollapsible(False)
        self.pane_menu.restore(self._state)
        self.tile_menu.restore(self._state)
        for name, view in self._tables():
            view.restore_columns(self._state.text(f'{name}/names'), self._state.state(f'{name}/columns'))
        self._clones_action.setChecked(self._state.text('clones') != 'apart')

    def _save_layout(self) -> None:
        values = {'window': self.saveGeometry(), 'panes': self._panes.saveState(),
                  'rows': self._rows.saveState(), 'side': self._side.saveState(),
                  'details': self.details.saveState(), **self.pane_menu.state(),
                  'clones': 'below' if self._clones_action.isChecked() else 'apart',
                  **self.tile_menu.state()}
        for name, view in self._tables():
            values[f'{name}/names'], values[f'{name}/columns'] = view.columns()
        # a window that was closed before keeps the choice of the last time
        values.update(self._choice() if self._restored else self._left)
        self._state.write(values)

    def _tables(self) -> tuple:
        return (('software', self.lists.software_view), ('sets', self.lists.all_sets_view),
                ('versions', self.sets_view))

    def closeEvent(self, event) -> None:
        """Remember the layout and end the threads; a game that runs goes on without the window."""

        self._save_layout()
        self._closing.set()
        self._strip.cancel()
        for dialog in self.findChildren(QDialog):
            dialog.reject()
        self.music.close()
        self._tile_pictures.stop()
        self._close_data()
        for jobs in (self._start_jobs, self._list_jobs, self._set_jobs, self._filter_jobs,
                     self._count_jobs, self._personal_jobs, self._game_jobs, self._picture_jobs,
                     self._track_jobs, self._tile_jobs):
            jobs.close()
        self._cache.close()
        super().closeEvent(event)


def _column(*widgets) -> QWidget:
    """Return a pane with ``widgets`` one below the other."""

    pane = QWidget()
    layout = QVBoxLayout(pane)
    layout.setContentsMargins(4, 4, 0, 0)
    for widget in widgets:
        layout.addWidget(widget)
    return pane


def _names(text: str) -> list[str]:
    """Return the list of names saved as ``text``, an empty one when it is none."""

    try:
        names = json.loads(text or '[]')
    except ValueError:
        return []
    return [str(name) for name in names] if isinstance(names, list) else []
