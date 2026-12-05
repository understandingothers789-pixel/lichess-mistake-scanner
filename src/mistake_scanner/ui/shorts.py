from __future__ import annotations

import sqlite3
from collections import defaultdict

import chess
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QHeaderView, QMessageBox,
    QPlainTextEdit, QTabWidget, QVBoxLayout, QWidget,
)

from ..database import SHORTLIST_STATES
from .theme import ACCENT, Task, button, cell, combo, error, label, table

PAGE = 80


class ShortsDialog(QDialog):
    def __init__(self, library, parent=None):
        super().__init__(parent)
        self.library = library
        self.target = None
        self.legend_task = None
        self.close_result = None
        self.setWindowTitle("Shorts ideas")
        self.resize(1040, 620)
        layout = QVBoxLayout(self)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs)
        self.tabs.addTab(self._ideas_tab(), "Ideas")
        shortlist, self.refresh_shortlist = self._shortlist_tab()
        self.tabs.addTab(shortlist, "Shortlist")
        legends, self.load_legends = self._legends_tab()
        self.tabs.addTab(legends, "Same position, different legends")
        self.legends_loaded = False
        self.tabs.currentChanged.connect(self._tab_changed)

    def _tab_changed(self, index):
        if index == 1:
            self.refresh_shortlist()
        elif index == 2 and not self.legends_loaded and self.legend_task is None:
            self.load_legends()

    def done(self, result):
        if self.legend_task is not None:
            self.close_result = result
            self.legend_task.requestInterruption()
        else:
            super().done(result)

    def open_position(self, scan_game, ply):
        self.target = scan_game, ply
        self.accept()

    def save_position(self, scan_game, ply, status):
        try:
            saved = self.library.save_shortlist_position(scan_game, ply)
        except ValueError as exc:
            error(self, "Save to shortlist", exc)
            return
        status.setText("Saved to the shortlist." if saved else "This position is already on the shortlist.")

    def _ideas_tab(self):
        page_widget = QWidget()
        layout = QVBoxLayout(page_widget)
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
        rows, offset = [], 0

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
            save.setEnabled(bool(rows))
            if rows:
                results.selectRow(0)
                status.setText(f"Results {offset + 1:,}–{offset + len(rows):,}")
            else:
                status.setText("No matches yet. Enable Find shorts ideas in Scanner → Search settings, then run a scan or reanalyze a game with Maia configured.")

        def open_selected():
            row = results.currentRow()
            if 0 <= row < len(rows):
                idea = rows[row]
                self.open_position(idea["scan_game"], idea["ply"] - 1)

        def save_selected():
            row = results.currentRow()
            if 0 <= row < len(rows):
                idea = rows[row]
                self.save_position(idea["scan_game"], idea["ply"] - 1, status)

        previous = button("Previous", lambda: show(-PAGE))
        following = button("Next", lambda: show(PAGE))
        open_position = button("Open position", open_selected, role="primary")
        save = button("Save to shortlist", save_selected)
        for control in (previous, following, button("Refresh", lambda: show()), save, open_position):
            controls.addWidget(control)
        results.cellDoubleClicked.connect(open_selected)
        selector.currentIndexChanged.connect(lambda: show(reset=True))
        show()
        return page_widget

    def _shortlist_tab(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        filters = combo([("All statuses", ""), *((state, state) for state in SHORTLIST_STATES)])
        filters.setAccessibleName("Shortlist status filter")
        layout.addWidget(filters)
        results = table(["Game", "Ply", "Status", "Notes"])
        results.setColumnWidth(0, 250)
        layout.addWidget(results)
        status = label("", "muted", wrap=True)
        layout.addWidget(status)
        controls = QHBoxLayout()
        layout.addLayout(controls)
        rows, offset = [], 0

        def selected():
            row = results.currentRow()
            return rows[row] if 0 <= row < len(rows) else None

        def enable_controls():
            index = results.currentRow()
            has_selection = selected() is not None
            for control in (edit, remove, open_position):
                control.setEnabled(has_selection)
            movable = has_selection and not filters.currentData()
            up.setEnabled(movable and offset + index > 0)
            down.setEnabled(movable and (index < len(rows) - 1 or following.isEnabled()))

        def show(delta=0, *, reset=False, focus=None):
            nonlocal rows, offset
            offset = 0 if reset else max(0, offset + delta)
            found = self.library.shortlist_page(offset, PAGE + 1, filters.currentData())
            if not found and offset:
                offset = max(0, offset - PAGE)
                found = self.library.shortlist_page(offset, PAGE + 1, filters.currentData())
            rows = found[:PAGE]
            results.clearContents()
            results.setRowCount(len(rows))
            index = 0
            for row, item in enumerate(rows):
                game = f"{item['white'] or 'White'} vs {item['black'] or 'Black'}"
                notes = " ".join(item["notes"].splitlines())
                for column, value in enumerate((game, item["ply"], item["status"], notes)):
                    results.setItem(row, column, cell(value, tooltip=item["notes"] if column == 3 else str(value)))
                if item["position"] == focus:
                    index = row
            previous.setEnabled(offset > 0)
            following.setEnabled(len(found) > PAGE)
            if rows:
                results.selectRow(index)
                status.setText(f"Positions {offset + 1:,}–{offset + len(rows):,}")
            else:
                status.setText("Save a position from Ideas, Same position, different legends, or the game board."
                               if not filters.currentData() else "No saved positions with this status.")
            enable_controls()

        def edit_selected():
            item = selected()
            if item is None:
                return
            dialog = QDialog(self)
            dialog.setWindowTitle("Edit shortlist entry")
            form = QFormLayout(dialog)
            state = combo(list(SHORTLIST_STATES))
            state.setCurrentText(item["status"])
            notes = QPlainTextEdit(item["notes"])
            form.addRow("Status", state)
            form.addRow("Notes", notes)
            buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save |
                                       QDialogButtonBox.StandardButton.Cancel)
            buttons.accepted.connect(dialog.accept)
            buttons.rejected.connect(dialog.reject)
            form.addRow(buttons)
            if dialog.exec():
                self.library.edit_shortlist_position(item["position"], state.currentText(), notes.toPlainText())
                show(focus=item["position"])
            dialog.deleteLater()

        def remove_selected():
            item = selected()
            if item is not None and QMessageBox.question(
                self, "Remove from shortlist", "Remove this position and its shortlist notes?"
            ) == QMessageBox.StandardButton.Yes:
                self.library.remove_shortlist_position(item["position"])
                show()

        def move_selected(direction):
            item = selected()
            if item is None:
                return
            row = results.currentRow()
            self.library.move_shortlist_position(item["position"], direction)
            destination = row + direction
            delta = -PAGE if destination < 0 else PAGE if destination >= PAGE else 0
            show(delta, focus=item["position"])

        def open_selected():
            if (item := selected()) is not None:
                self.open_position(item["scan_game"], item["ply"])

        previous = button("Previous", lambda: show(-PAGE))
        following = button("Next", lambda: show(PAGE))
        up = button("Move up", lambda: move_selected(-1), tip="Move this entry earlier in the full shortlist.")
        down = button("Move down", lambda: move_selected(1), tip="Move this entry later in the full shortlist.")
        edit = button("Edit notes and status", edit_selected)
        remove = button("Remove", remove_selected)
        open_position = button("Open position", open_selected, role="primary")
        for control in (previous, following, up, down, edit, remove, open_position):
            controls.addWidget(control)
        results.itemSelectionChanged.connect(enable_controls)
        results.cellDoubleClicked.connect(open_selected)
        filters.currentIndexChanged.connect(lambda: show(reset=True))
        return page, show

    def _legends_tab(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addWidget(label(
            "Compare positions where Carlsen, Fischer, Tal, or Kasparov were on move and chose different moves.",
            "muted", wrap=True,
        ))
        positions = table(["Legends and moves"])
        layout.addWidget(positions, 1)
        games = table(["Player", "Played", "White", "Black", "Date", "Ply"])
        games.setColumnWidth(0, 155)
        games.setColumnWidth(1, 75)
        games.setColumnWidth(2, 190)
        games.setColumnWidth(3, 190)
        layout.addWidget(games, 1)
        status = label("", "muted", wrap=True)
        layout.addWidget(status)
        controls = QHBoxLayout()
        layout.addLayout(controls)
        rows, sources, offset = [], [], 0

        def show_games():
            nonlocal sources
            row = positions.currentRow()
            sources = self.library.legend_games(rows[row]["position"]) if 0 <= row < len(rows) else []
            games.clearContents()
            games.setRowCount(len(sources))
            if sources:
                board = chess.Board(rows[row]["position"])
                for i, source in enumerate(sources):
                    values = (source["player"], board.san(chess.Move.from_uci(source["played"])),
                              source["white"], source["black"], source["day"], source["ply"])
                    for col, value in enumerate(values):
                        games.setItem(i, col, cell(value, tooltip=str(value) if value is not None else None))
                games.selectRow(0)
            enable_controls()

        def enable_controls():
            enabled = 0 <= games.currentRow() < len(sources)
            save.setEnabled(enabled)
            open_position.setEnabled(enabled)

        def show_positions(found):
            nonlocal rows
            rows = found[:PAGE]
            positions.setRowCount(len(rows))
            for i, row in enumerate(rows):
                board = chess.Board(row["position"])
                by_player = defaultdict(list)
                for choice in row["choices"]:
                    by_player[choice["player"]].append(board.san(chess.Move.from_uci(choice["move"])))
                summary = "  ·  ".join(f"{player} {' / '.join(moves)}" for player, moves in sorted(by_player.items()))
                positions.setItem(i, 0, cell(summary, tooltip=summary))
            previous.setEnabled(offset > 0)
            following.setEnabled(len(found) > PAGE)
            if rows:
                status.setText(f"Positions {offset + 1:,}–{offset + len(rows):,} · Select a source game below the position.")
                positions.selectRow(0)
            else:
                status.setText("No shared positions found. Scan games by at least two of the four players, then refresh.")

        def load(delta=0):
            nonlocal rows, offset
            if self.legend_task is not None:
                return
            offset = max(0, offset + delta)
            rows = []
            positions.setRowCount(0)
            show_games()
            status.setText("Finding shared positions…")
            for control in (previous, following, refresh):
                control.setEnabled(False)

            def lookup(worker):
                connection = self.library.connection()
                connection.set_progress_handler(worker.isInterruptionRequested, 1000)
                try:
                    return self.library.legend_positions(offset, PAGE + 1)
                except sqlite3.OperationalError:
                    if not worker.isInterruptionRequested():
                        raise
                    return []
                finally:
                    self.library.close_thread()

            def done():
                self.legend_task = None
                refresh.setEnabled(True)
                task.deleteLater()
                if self.close_result is not None:
                    self.done(self.close_result)

            task = self.legend_task = Task(lookup, self)
            task.succeeded.connect(lambda found: show_positions(found) if self.close_result is None else None)
            task.failed.connect(status.setText)
            task.finished.connect(done)
            self.legends_loaded = True
            task.start()

        def open_selected():
            row = games.currentRow()
            if 0 <= row < len(sources):
                item = sources[row]
                self.open_position(item["scan_game"], item["ply"] - 1)

        def save_selected():
            row = games.currentRow()
            if 0 <= row < len(sources):
                item = sources[row]
                self.save_position(item["scan_game"], item["ply"] - 1, status)

        previous = button("Previous", lambda: load(-PAGE))
        following = button("Next", lambda: load(PAGE))
        refresh = button("Refresh", lambda: load())
        save = button("Save to shortlist", save_selected)
        open_position = button("Open game at position", open_selected, role="primary")
        for control in (previous, following, refresh, save, open_position):
            controls.addWidget(control)
        positions.itemSelectionChanged.connect(show_games)
        games.itemSelectionChanged.connect(enable_controls)
        games.cellDoubleClicked.connect(open_selected)
        return page, load
