from __future__ import annotations

import chess
from PySide6.QtCore import QItemSelectionModel, QSignalBlocker, QTimer, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QHBoxLayout, QHeaderView, QLineEdit, QStackedWidget, QTabWidget, QVBoxLayout, QWidget,
)

from ..model import SPEEDS, move_position
from .review import NAMES, _clock, _prob, export_ui
from .theme import ACCENT, AMBER, MUTED, Task, button, cell, combo, label, table, time_control_label

PAGE = 80
ORDERS = (
    ("Maia probability", "probability"), ("Evaluation loss", "loss"), ("Lower player rating", "rating"),
    ("Time control", "speed"), ("Opening", "opening"), ("Observed move frequency", "frequency"),
    ("Date discovered", "recent"), ("Review status", "review"),
)
GAME_ORDERS = (
    ("Recently added", "recent"), ("Game date", "date"), ("White", "white"), ("Black", "black"),
    ("Rating", "rating"), ("Time control", "speed"), ("Opening", "opening"),
)


def _time_order(value):
    base, _, increment = value.partition("+")
    return (len(base), base, len(increment), increment)


class LibraryView(QWidget):
    opened = Signal(int, object)
    position_opened = Signal(int, int)
    review_requested = Signal(str, object)
    info = Signal(str)

    def __init__(self, library, parent=None):
        super().__init__(parent)
        self.library = library
        self.page = 0
        self.rows = []
        self.task = None
        self.fetch = None
        self.wanted = None
        self.loaded = None
        self.last_signature = None
        self.active_group = None
        self.group_page = 0
        self.time_controls = {}
        self.last_time_control_game = 0
        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 14, 18, 12)
        outer.setSpacing(11)
        heading = QHBoxLayout()
        headings = QVBoxLayout()
        headings.setSpacing(3)
        headings.addWidget(label("Analysis library", "title"))
        headings.addWidget(label("Explore discoveries or open the full games they came from.", "muted"))
        heading.addLayout(headings, 1)
        self.export_selected = button("Export selected", lambda: self._export(False), tip="Save the highlighted games or findings to a file.")
        self.export_filtered = button("Export filtered collection", lambda: self._export(True), tip="Save every match for the current filters, including other pages.")
        heading.addWidget(button("Shorts ideas", self._shorts_dialog,
                                 tip="Browse short video ideas from scans with Find shorts ideas enabled."))
        heading.addWidget(self.export_selected)
        heading.addWidget(self.export_filtered)
        outer.addLayout(heading)
        time_filters = QHBoxLayout()
        self.speed_filter = combo([("Any time category", ""), *((speed.capitalize(), speed) for speed in SPEEDS)])
        self.speed_filter.setAccessibleName("Time category filter")
        self.time_filter = combo([("Any exact time", "")])
        self.time_filter.setEditable(True)
        self.time_filter.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.time_filter.setToolTip("Choose a time control or type a PGN value such as 900+10.")
        self.time_filter.setAccessibleName("Exact time control filter")
        self.time_filter.setMinimumWidth(195)
        time_filters.addWidget(label("Time control", "label"))
        time_filters.addWidget(self.speed_filter)
        time_filters.addWidget(self.time_filter)
        time_filters.addStretch()
        self.grouped = QCheckBox("Group by position and move")
        time_filters.addWidget(self.grouped)
        outer.addLayout(time_filters)
        self.tabs = QTabWidget()
        self.discoveries = QWidget()
        self.games = QWidget()
        self.tabs.addTab(self.discoveries, "Discoveries")
        self.tabs.addTab(self.games, "Games")
        self.tabs.setTabToolTip(0, "Browse mistakes and missed replies found by Stockfish.")
        self.tabs.setTabToolTip(1, "Browse full games, including games with no findings.")
        self.tabs.currentChanged.connect(self._changed)
        outer.addWidget(self.tabs, 1)

        discovery_layout = QVBoxLayout(self.discoveries)
        discovery_layout.setContentsMargins(0, 8, 0, 0)
        discovery_layout.setSpacing(7)
        tools = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search players or opening")
        self.sort = combo(ORDERS)
        self.review = combo([("All review statuses", "all"), ("Unreviewed", "unreviewed"),
                             ("Reviewed", "reviewed"), ("Bookmarked", "bookmarked")])
        self.clock = combo([("Any clock", (None, None)), ("Under 10 seconds", (10, None)),
                            ("Under 30 seconds", (30, None)), ("Over two minutes", (None, 120))])
        self.eco = QLineEdit()
        self.eco.setMaxLength(3)
        self.eco.setMaximumWidth(56)
        self.eco.setPlaceholderText("ECO")
        self.pending = QCheckBox("Include candidates")
        for widget in (self.search, self.sort, self.review, self.clock, self.eco, self.pending):
            tools.addWidget(widget, 1 if widget is self.search else 0)
        discovery_layout.addLayout(tools)
        self.discovery_table = table(
            ["Maia", "Loss", "Move", "Players", "Rating", "Speed", "Opening", "Clock", "Observed", "Status"],
            single=False,
        )
        self.discovery_table.setAccessibleName("Discovered chess mistakes")
        self.discovery_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.discovery_table.horizontalHeader().setSectionResizeMode(6, QHeaderView.ResizeMode.Stretch)
        for col, width in enumerate((68, 68, 105, 190, 96, 73, 190, 64, 78, 139)):
            self.discovery_table.setColumnWidth(col, width)
        self.discovery_table.cellDoubleClicked.connect(self._open)
        self.discovery_stack = QStackedWidget()
        self.discovery_stack.addWidget(self.discovery_table)
        self.group_table = table(["Move", "Opening example", "Observed in library", "Games with findings"])
        self.group_table.setColumnWidth(0, 110)
        self.group_table.setColumnWidth(2, 180)
        self.group_table.setColumnWidth(3, 175)
        self.group_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.group_table.cellDoubleClicked.connect(self._open)
        self.discovery_stack.addWidget(self.group_table)
        members = QWidget()
        member_layout = QVBoxLayout(members)
        member_layout.setContentsMargins(0, 0, 0, 0)
        member_heading = QHBoxLayout()
        member_heading.addWidget(button("‹ Position groups", self._back_to_groups, tip="Go back to the list of grouped discoveries."))
        self.group_title = label("", "label", wrap=True)
        member_heading.addWidget(self.group_title, 1)
        member_layout.addLayout(member_heading)
        self.member_table = table(["White", "Black", "UTC date", "Speed", "Maia", "Maia rating", "Status"])
        for column in (0, 1):
            self.member_table.horizontalHeader().setSectionResizeMode(column, QHeaderView.ResizeMode.Stretch)
        self.member_table.cellDoubleClicked.connect(self._open)
        member_layout.addWidget(self.member_table)
        self.discovery_stack.addWidget(members)
        discovery_layout.addWidget(self.discovery_stack, 1)

        game_layout = QVBoxLayout(self.games)
        game_layout.setContentsMargins(0, 8, 0, 0)
        game_layout.setSpacing(7)
        tools = QHBoxLayout()
        self.game_search = QLineEdit()
        self.game_search.setPlaceholderText("Search players or opening")
        self.game_sort = combo(GAME_ORDERS)
        self.bookmarks = QCheckBox("Bookmarks only")
        tools.addWidget(self.game_search, 1)
        tools.addWidget(self.game_sort)
        tools.addWidget(self.bookmarks)
        game_layout.addLayout(tools)
        self.game_table = table(["White", "Black", "Result", "Date", "Time", "Opening", "Mistakes", "Missed replies", "Status", "Review progress", "Done"],
                                single=False)
        self.game_table.setAccessibleName("Analyzed games")
        for column in (0, 1, 5):
            self.game_table.horizontalHeader().setSectionResizeMode(column, QHeaderView.ResizeMode.Stretch)
        for column, width in ((2, 65), (3, 104), (4, 156), (6, 82), (7, 114), (8, 115)):
            self.game_table.setColumnWidth(column, width)
        self.game_table.setColumnWidth(9, 140)
        self.game_table.setColumnWidth(10, 64)
        self.game_table.horizontalHeaderItem(9).setToolTip("Progress through the main game. Fully viewed means every position was visited.")
        self.game_table.horizontalHeaderItem(10).setToolTip("Mark a game done at any point or clear the check to continue reviewing.")
        self.game_table.cellDoubleClicked.connect(self._open)
        self.game_table.cellChanged.connect(self._game_done_changed)
        game_layout.addWidget(self.game_table, 1)

        foot = QHBoxLayout()
        self.meta = label("", "muted", wrap=True)
        self.prev = button("‹ Previous", lambda: self._turn(-1), tip="Show the previous page of results.")
        self.next = button("Next ›", lambda: self._turn(1), tip="Show the next page of results.")
        self.open = button("Open analysis", self._open_selected, role="primary", tip="Open the selected game or finding on the analysis board.")
        self.review_filtered = button("Review filtered results", self._start_review, tip="Open the filtered list in order and review it from the analysis board.")
        foot.addWidget(self.meta, 1)
        foot.addWidget(self.prev)
        foot.addWidget(self.next)
        foot.addWidget(self.review_filtered)
        foot.addWidget(self.open)
        outer.addLayout(foot)

        self.debounce = QTimer(self)
        self.debounce.setSingleShot(True)
        self.debounce.setInterval(160)
        self.debounce.timeout.connect(self._changed)
        for field in (self.search, self.game_search, self.eco):
            field.textChanged.connect(lambda _: self.debounce.start())
        self.time_filter.editTextChanged.connect(lambda _: self.debounce.start())
        for field in (self.sort, self.review, self.clock, self.game_sort, self.speed_filter):
            field.currentIndexChanged.connect(self._changed)
        for field in (self.pending, self.bookmarks, self.grouped):
            field.toggled.connect(self._changed)
        for control, tip in (
            (self.speed_filter, "Filter by speed, such as Rapid or Classical."),
            (self.grouped, "Combine findings that reached the same position and played the same move."),
            (self.search, "Find discoveries by player name or part of an opening name."),
            (self.sort, "Choose how findings are ordered. Maia probability ranks moves by how likely players are to choose them."),
            (self.review, "Filter by reviewed status or bookmarks."),
            (self.clock, "Filter by time remaining for the player who made the move. Requires recorded clocks."),
            (self.eco, "Filter findings by an opening classification code, such as C20."),
            (self.pending, "Include possible mistakes that are still awaiting a deeper Stockfish check."),
            (self.game_search, "Find analyzed games by player name or part of an opening name."),
            (self.game_sort, "Choose how full games are ordered."),
            (self.bookmarks, "Show only games you bookmarked."),
            (self.discovery_table, "Double-click a finding to open the game just before that move."),
            (self.game_table, "Double-click a game to open it at your last position."),
            (self.group_table, "Double-click a group to see the source games for that position and move."),
            (self.member_table, "Double-click a source game to see its finding and saved analysis."),
        ):
            control.setToolTip(tip)
            control.setAccessibleDescription(tip)
        for table_widget, tips in (
            (self.discovery_table, {0: "Estimated chance a player at the shown rating would choose the move.",
                                    1: "Stockfish’s estimated loss from the move, measured in pawns.",
                                    8: "Number of times this move was played in this position in the library."}),
            (self.group_table, {2: "Times this move was played out of all recorded occurrences of that position."}),
        ):
            for column, tip in tips.items():
                table_widget.horizontalHeaderItem(column).setToolTip(tip)
        self.refresh()

    def _changed(self, *_):
        self.page = 0
        self.active_group = None
        self.refresh(force=True)

    def _turn(self, delta):
        self.page = max(0, self.page + delta)
        self.refresh(force=True)

    def _time_filters(self):
        text = self.time_filter.currentText().strip()
        choice = self.time_filter.findText(text)
        exact = self.time_filter.itemData(choice) if choice >= 0 else text
        return {"speed": self.speed_filter.currentData(), "time_control": exact}

    def game_options(self):
        return {
            **self._time_filters(),
            "query": self.game_search.text().strip(), "bookmarks": self.bookmarks.isChecked(),
            "sort": self.game_sort.currentData(),
        }

    def _params(self):
        if self.tabs.currentIndex() == 1:
            return self.library.game_page, self.game_options()
        upper, lower = self.clock.currentData()
        options = {
            **self._time_filters(),
            "query": self.search.text().strip(), "sort": self.sort.currentData(), "review": self.review.currentData(),
            "clock": upper, "clock_min": lower, "eco": self.eco.text().strip(), "pending": self.pending.isChecked(),
        }
        if self.grouped.isChecked():
            if self.active_group is None:
                return self.library.discovery_groups, options
            return self.library.group_members, {**options, "position": self.active_group[0], "played": self.active_group[1]}
        return self.library.discovery_browser_page, options

    def _result_table(self, view):
        return {"games": self.game_table, "groups": self.group_table,
                "members": self.member_table, "moments": self.discovery_table}[view]

    def _result_view(self):
        if self.tabs.currentIndex() == 1:
            return "games"
        if not self.grouped.isChecked():
            return "moments"
        return "members" if self.active_group else "groups"

    def refresh(self, force=False):
        if not force and self.task and self.task.isRunning():
            return
        query, options = self._params()
        view, page = self._result_view(), self.page
        request = (view, page, options)
        self.grouped.setVisible(view != "games")
        individual = view in ("games", "moments")
        self.sort.setEnabled(individual)
        self.export_selected.setEnabled(individual)
        self.export_filtered.setEnabled(individual)
        self.open.setText("Open source games" if view == "groups" else "Open analysis")
        self.open.setToolTip("Open the source games for the selected move and position." if view == "groups"
                             else "Open the selected game or finding on the analysis board.")
        self.discovery_stack.setCurrentIndex({"groups": 1, "members": 2}.get(view, 0))
        if force and request != self.wanted:
            self.rows = []
            self.open.setEnabled(False)
            self.review_filtered.setEnabled(False)
            self.prev.setEnabled(False)
            self.next.setEnabled(False)
            self._result_table(view).setRowCount(0)
            self.meta.setText("Loading results…")
            self.last_signature = None
        self.wanted = request
        if self.fetch is not None:
            return
        revision = self.library.change_token()
        if not force and self.loaded == (request, revision):
            return
        last_game = self.last_time_control_game

        def load(_):
            try:
                latest_game, controls = self.library.time_controls_since(last_game)
                return latest_game, controls, query(**options, limit=PAGE + 1, offset=page * PAGE)
            finally:
                self.library.close_thread()

        def receive(results):
            if self.wanted == request:
                self.loaded = (request, revision)
                self.last_time_control_game, controls, rows = results
                self._show_time_controls(controls)
                self._show_results(view, page, rows)

        def done():
            self.fetch = None
            task.deleteLater()
            if self.wanted != request:
                self.refresh()

        task = self.fetch = Task(load, self)
        task.succeeded.connect(receive)
        task.failed.connect(lambda message: self.meta.setText(message) if self.wanted == request else None)
        task.finished.connect(done)
        task.start()

    def _show_time_controls(self, controls):
        updates = {value: raw for value, raw in controls.items()
                   if value not in self.time_controls or raw and not self.time_controls[value]}
        if not updates:
            return
        self.time_controls.update(updates)
        with QSignalBlocker(self.time_filter):
            text = self.time_filter.currentText()
            self.time_filter.clear()
            self.time_filter.addItem("Any exact time", "")
            for value in sorted(self.time_controls, key=_time_order):
                self.time_filter.addItem(value if self.time_controls[value] else time_control_label(value), value)
            self.time_filter.setEditText(text)

    def _show_results(self, view, page, fetched):
        next_page = len(fetched) > PAGE
        rows = fetched[:PAGE]
        signature = (view, page, rows, next_page)
        if signature == self.last_signature:
            return
        actual = self._result_table(view)
        old_view = self.last_signature[0] if self.last_signature else None
        selected = {
            self.rows[index.row()]["id"] for index in actual.selectionModel().selectedRows()
            if old_view == view and index.row() < len(self.rows) and "id" in self.rows[index.row()]
        }
        old_row = actual.currentRow()
        current = self.rows[old_row].get("id") if old_view == view and 0 <= old_row < len(self.rows) else None
        self.last_signature = signature
        self.rows = rows
        actual.setRowCount(0)
        actual.setRowCount(len(rows))
        populate = {"games": self._game_row, "moments": self._discovery_row,
                    "groups": self._group_row, "members": self._member_row}[view]
        for row, item in enumerate(rows):
            with QSignalBlocker(actual):
                populate(row, item)
            if item.get("id") in selected:
                flags = QItemSelectionModel.SelectionFlag
                actual.selectionModel().select(actual.model().index(row, 0), flags.Select | flags.Rows)
            if current is not None and item.get("id") == current:
                actual.selectionModel().setCurrentIndex(actual.model().index(row, 0), QItemSelectionModel.SelectionFlag.NoUpdate)
        self.prev.setEnabled(page > 0)
        self.next.setEnabled(next_page)
        self.open.setEnabled(bool(rows))
        self.review_filtered.setEnabled(bool(rows) and view in ("games", "moments") and self.task is None)
        if rows:
            first = page * PAGE + 1
            action = "Double-click a group to see its games" if view == "groups" else "Double-click a row to open"
            self.meta.setText(f"Results {first:,}–{first + len(rows) - 1:,}  ·  {action}")
        else:
            self.meta.setText("No matching results. Run a scan or adjust the filters.")

    def _game_row(self, row, item):
        game = ("★ " if item["bookmarked"] else "") + (item["white"] or "Unknown") + (f"  {item['white_elo']}" if item["white_elo"] is not None else "")
        other = (item["black"] or "Unknown") + (f"  {item['black_elo']}" if item["black_elo"] is not None else "")
        status = {"pending": "Discovery queued", "running": "Analyzing", "failed": "Discovery failed"}.get(item["analysis_state"])
        if status is None:
            status = f"{item['pending']} pending" if item["pending"] else "Analyzed"

        control = item["time_control"]
        time = (control if item["broadcast"] else time_control_label(control)) or (item["speed"] or "").capitalize()
        seen, total = item["positions_seen"], item["positions_total"]
        progress = ("Done" if item["reviewed"] else "Fully viewed" if total is not None and seen == total
                    else "In progress" if seen or item["cursor"] else "New")
        values = (game, other, item["result"], item["day"], time or None,
                  item["opening"], item["moments"], item["missed"], status)
        for column, value in enumerate(values):
            self.game_table.setItem(row, column, cell(value, ACCENT if column == 6 else None, str(value) if value else None))
        tip = f"{seen} of {total} main-game positions viewed." if total is not None else (
            "An earlier review saved a position." if item["cursor"] else "Open this game to start tracking progress.")
        self.game_table.setItem(row, 9, cell(progress, ACCENT if progress in ("Done", "Fully viewed") else None, tip))
        done = cell("")
        done.setFlags(done.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        done.setCheckState(Qt.CheckState.Checked if item["reviewed"] else Qt.CheckState.Unchecked)
        done.setToolTip("Mark this game done or clear the check to continue reviewing.")
        self.game_table.setItem(row, 10, done)

    def _game_done_changed(self, row, column):
        if column == 10 and self._result_view() == "games" and 0 <= row < len(self.rows):
            item = self.rows[row]
            done = self.game_table.item(row, column).checkState() == Qt.CheckState.Checked
            self.library.review(item["id"], game=True, reviewed=done)
            if self.fetch is not None:
                self.fetch.finished.connect(lambda: self.refresh(force=True))
            else:
                self.refresh(force=True)

    def _discovery_row(self, row, item):
        board = move_position(item["position"], item["root"], item["ply"])
        san = board.san(chess.Move.from_uci(item["played"]))
        turn = f"{board.fullmove_number}{'.' if board.turn else '…'}"
        ratings = " / ".join("—" if item[f"{color}_elo"] is None else str(item[f"{color}_elo"])
                             for color in ("white", "black"))
        loss = item["loss_cp"]
        loss_text = f"{loss / 100:.2f}" if loss is not None else "Mate"
        state = NAMES[item["state"]]
        if item["detail_state"] == "failed":
            state = "Verification failed"
        if item["bookmarked"]:
            state = "★ " + state
        if item["missed"] and item["state"] != "candidate":
            state = "Missed reply · " + state
        values = (_prob(item["probability"]), loss_text, f"{turn} {san}",
                  f"{item['white'] or 'White'} vs {item['black'] or 'Black'}",
                  ratings, (item["speed"] or "").capitalize() or None, item["opening"], _clock(item["clock"]),
                  item["observed"], state)
        for column, value in enumerate(values):
            color = ACCENT if column == 0 and item["probability"] is not None else AMBER if column == 1 else MUTED if column in (7, 8) else None
            self.discovery_table.setItem(row, column, cell(value, color, str(value) if value else None))

    def _group_row(self, row, item):
        san = chess.Board(item["position"]).san(chess.Move.from_uci(item["played"]))
        values = (san, item["opening"], f"{item['observed']:,} of {item['reached']:,}" if item["reached"] else "—",
                  item["source_games"])
        for column, value in enumerate(values):
            self.group_table.setItem(row, column, cell(
                value, ACCENT if column == 2 else None,
                "Times this move was played out of all recorded occurrences of the position" if column == 2 else None,
            ))

    def _member_row(self, row, item):
        values = (item["white"], item["black"], item["day"], (item["speed"] or "").capitalize(),
                  _prob(item["probability"]), item["maia_elo"], NAMES[item["state"]])
        for column, value in enumerate(values):
            self.member_table.setItem(row, column, cell(value, ACCENT if column == 4 else None,
                                                       str(value) if value is not None else None))

    def _back_to_groups(self):
        self.active_group = None
        self.page = self.group_page
        self.refresh(force=True)

    def _shorts_dialog(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("Shorts ideas")
        dialog.resize(1040, 490)
        layout = QVBoxLayout(dialog)
        categories = (
            ("Rare best move", "rare", "Maia 2600 gives the best move less than 1%. "
             "Positions within one pawn of equality or where the best move was played appear first."),
            ("Only move that saves", "save", "The best move keeps the position within half a pawn of equal, "
             "and the next best move leaves the mover at least 1.50 pawns worse."),
            ("Tempting mistake", "trap", "Maia 2600’s most likely move costs at least a pawn compared with the best move."),
            ("Three plausible moves", "three_choices", "Maia 2600’s favorite must outrank Stockfish’s best move. "
             "Both alternatives get at least 20%, and Stockfish’s best move leads both by at least half a pawn."),
            ("Rarer at 2600", "rating_reversal", "Maia 1600 gives the best move at least twice the probability and "
             "at least 10 percentage points more than Maia 2600 does."),
        )
        selector = combo([(name, kind) for name, kind, _ in categories])
        selector.setAccessibleName("Shorts idea type")
        layout.addWidget(selector)
        description = label("", "muted", wrap=True)
        layout.addWidget(description)
        results = table(["Game", "Ply", "Best move", "Played move", "Eval for mover", "Lead", "Why it matches"])
        results.horizontalHeader().setSectionResizeMode(6, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(results)
        status = label("", "muted", wrap=True)
        layout.addWidget(status)
        controls = QHBoxLayout()
        layout.addLayout(controls)
        rows, offset, selected = [], 0, None

        def show(delta=0, *, reset=False):
            nonlocal rows, offset
            offset = 0 if reset else max(0, offset + delta)
            _, kind, explanation = categories[selector.currentIndex()]
            description.setText(explanation)
            page = self.library.shorts_page(offset, PAGE + 1, kind=kind)
            rows = page[:PAGE]
            results.setRowCount(len(rows))
            for row, idea in enumerate(rows):
                evidence = idea["evidence"]
                if kind == "rare":
                    probability = f"{idea['probability']:.2%}"
                    reason = "Maia 2600 " + ("<1%" if probability == "1.00%" else probability)
                elif kind == "save":
                    reason = f"Runner-up {((idea['eval_cp'] - idea['gap_cp']) / 100):+.2f}"
                elif kind == "trap":
                    bound = "≥" if evidence["lower_bound"] else ""
                    played = " · Played" if evidence["played"] else ""
                    reason = (f"{evidence['san']} ({evidence['probability']:.1%}) loses "
                              f"{bound}{evidence['loss_cp'] / 100:.2f}{played}")
                elif kind == "three_choices":
                    favorite, other = evidence["choices"]
                    reason = (f"{favorite['san']} ({favorite['probability']:.1%}, Maia’s pick) / "
                              f"{other['san']} ({other['probability']:.1%})")
                else:
                    reason = f"1600 {evidence['at_1600']:.1%} · 2600 {evidence['at_2600']:.1%}"
                values = (f"{idea['white'] or 'White'} vs {idea['black'] or 'Black'}", idea["ply"], idea["best_san"],
                          idea["played_san"], f"{idea['eval_cp'] / 100:+.2f}", f"{idea['gap_cp'] / 100:.2f}", reason)
                for column, value in enumerate(values):
                    results.setItem(row, column, cell(value, ACCENT if column == 2 and idea["was_played"] else None, str(value)))
            previous.setEnabled(offset > 0)
            following.setEnabled(len(page) > PAGE)
            open_position.setEnabled(bool(rows))
            if rows:
                results.selectRow(0)
                status.setText(f"Results {offset + 1:,}–{offset + len(rows):,}")
            else:
                status.setText("No matches yet. Enable Find shorts ideas in Scanner → Search settings, then run a scan or reanalyze a game with Maia configured.")

        def open_selected():
            nonlocal selected
            row = results.currentRow()
            if 0 <= row < len(rows):
                selected = rows[row]
                dialog.accept()

        previous = button("Previous", lambda: show(-PAGE))
        following = button("Next", lambda: show(PAGE))
        open_position = button("Open position", open_selected, role="primary")
        for control in (previous, following, button("Refresh", lambda: show()), open_position):
            controls.addWidget(control)
        results.cellDoubleClicked.connect(open_selected)
        selector.currentIndexChanged.connect(lambda: show(reset=True))
        show()
        dialog.exec()
        if selected is not None:
            self.position_opened.emit(selected["scan_game"], selected["ply"] - 1)

    def _open_selected(self):
        actual = self._result_table(self._result_view())
        row = actual.currentRow()
        if row < 0 and self.rows:
            row = 0
        if row >= 0:
            self._open(row, 0)

    def _open(self, row, column):
        view = self._result_view()
        if view == "games" and column == 10:
            return
        item = self.rows[row]
        if view == "games":
            self.opened.emit(item["id"], None)
        elif view == "groups":
            self.active_group = item["position"], item["played"]
            san = chess.Board(item["position"]).san(chess.Move.from_uci(item["played"]))
            self.group_title.setText(f"{san} · {item['source_games']:,} source games with matching findings")
            self.group_page, self.page = self.page, 0
            self.refresh(force=True)
        else:
            self.opened.emit(item["scan_game"], item["id"])

    def _start_review(self):
        view = self._result_view()
        if self.task is not None or view not in ("games", "moments"):
            return
        _, options = self._params()
        self.review_filtered.setEnabled(False)

        def load(_):
            try:
                return self.library.review_ids(view, options)
            finally:
                self.library.close_thread()

        def done():
            self.task = None
            task.deleteLater()
            self.review_filtered.setEnabled(bool(self.rows) and self._result_view() in ("games", "moments"))

        task = self.task = Task(load, self)
        task.succeeded.connect(lambda ids: self.review_requested.emit(view, ids))
        task.failed.connect(self.info.emit)
        task.finished.connect(done)
        task.start()

    def _export(self, all_results):
        if self.task is not None or self._result_view() in ("groups", "members"):
            return
        is_games = self.tabs.currentIndex() == 1
        field = "games" if is_games else "moments"
        if all_results:
            _, params = self._params()

            def identities():
                yield from self.library.review_ids(field, params)

            targets = {field: identities()}
        else:
            widget = self.game_table if is_games else self.discovery_table
            rows = widget.selectionModel().selectedRows()
            if not rows:
                self.info.emit("Select one or more rows to export.")
                return
            targets = {field: [self.rows[i.row()]["id"] for i in rows]}
        self.task = export_ui(self, self.library, targets, self.info.emit)
        if self.task:
            self.task.finished.connect(lambda: setattr(self, "task", None))
