from __future__ import annotations

import json
import sqlite3
import threading
from array import array
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path

from .model import GameFilter, SearchSettings, Source, Variation, board_at, encode, position_key
from .network import Interrupted

SCHEMA = """
CREATE TABLE settings (name TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE engines (id TEXT PRIMARY KEY, profile TEXT NOT NULL, installed TEXT NOT NULL);
CREATE TABLE scans (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'running',
    created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, filters TEXT NOT NULL, rules TEXT NOT NULL,
    profile TEXT NOT NULL, game_limit INTEGER NOT NULL,
    selected INTEGER NOT NULL DEFAULT 0, analyzed INTEGER NOT NULL DEFAULT 0,
    candidates INTEGER NOT NULL DEFAULT 0, verified INTEGER NOT NULL DEFAULT 0,
    predicted INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE sources (
    id INTEGER PRIMARY KEY, scan_id INTEGER NOT NULL REFERENCES scans,
    spec TEXT NOT NULL, seen INTEGER NOT NULL DEFAULT 0,
    skipped INTEGER NOT NULL DEFAULT 0, malformed INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL DEFAULT 'pending', error TEXT
);
CREATE INDEX sources_scan ON sources(scan_id, id);
CREATE TABLE games (
    id TEXT PRIMARY KEY, white TEXT, black TEXT, white_elo INTEGER, black_elo INTEGER,
    result TEXT, day TEXT, speed TEXT, time_control TEXT, opening TEXT, eco TEXT,
    payload TEXT NOT NULL
);
CREATE TABLE scan_games (
    id INTEGER PRIMARY KEY, scan_id INTEGER NOT NULL REFERENCES scans,
    game_id TEXT NOT NULL REFERENCES games,
    reviewed INTEGER NOT NULL DEFAULT 0, bookmarked INTEGER NOT NULL DEFAULT 0,
    cursor INTEGER NOT NULL DEFAULT 0, cursor_moment INTEGER, UNIQUE (scan_id, game_id)
);
CREATE INDEX scan_games_game ON scan_games(game_id, id);
CREATE TABLE game_sources (
    game_id TEXT NOT NULL REFERENCES games, source_id INTEGER NOT NULL REFERENCES sources,
    PRIMARY KEY (game_id, source_id)
);
CREATE TABLE jobs (
    id INTEGER PRIMARY KEY, scan_id INTEGER NOT NULL REFERENCES scans,
    stage TEXT NOT NULL, target INTEGER NOT NULL, state TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0, error TEXT, UNIQUE (stage, target)
);
CREATE INDEX jobs_pick ON jobs(stage, state, id);
CREATE INDEX jobs_scan ON jobs(scan_id, state, stage);
CREATE INDEX jobs_unfinished ON jobs(scan_id, state, stage) WHERE state!='done';
CREATE TABLE evaluations (
    scan_game INTEGER NOT NULL REFERENCES scan_games,
    ply INTEGER NOT NULL, score TEXT NOT NULL, depth INTEGER NOT NULL, decision TEXT,
    PRIMARY KEY (scan_game, ply)
);
CREATE TABLE searches (id TEXT PRIMARY KEY, lines TEXT NOT NULL);
CREATE TABLE policies (id TEXT PRIMARY KEY, moves TEXT NOT NULL);
CREATE TABLE mistakes (
    id INTEGER PRIMARY KEY, scan_game INTEGER NOT NULL REFERENCES scan_games,
    ply INTEGER NOT NULL, position TEXT NOT NULL, played TEXT NOT NULL,
    detected TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    discovery TEXT NOT NULL, detail TEXT, state TEXT NOT NULL DEFAULT 'candidate',
    loss_cp INTEGER, clock REAL, probability REAL, before_policy TEXT REFERENCES policies,
    after_policy TEXT REFERENCES policies, maia_elo INTEGER,
    reviewed INTEGER NOT NULL DEFAULT 0, bookmarked INTEGER NOT NULL DEFAULT 0,
    UNIQUE (scan_game, ply)
);
CREATE INDEX mistakes_probability ON mistakes(state, probability DESC, loss_cp DESC, id DESC);
CREATE INDEX verified_rank ON mistakes(probability DESC, (loss_cp IS NULL) DESC, loss_cp DESC, id DESC)
    WHERE state IN ('verified','awaiting_maia','complete');
CREATE INDEX mistakes_position ON mistakes(position);
CREATE TABLE occurrences (
    game_id TEXT NOT NULL REFERENCES games, ply INTEGER NOT NULL,
    position TEXT NOT NULL, played TEXT NOT NULL, PRIMARY KEY (game_id, ply)
);
CREATE INDEX occurrences_position ON occurrences(position, played, game_id);
CREATE TABLE position_frequency (
    position TEXT NOT NULL, played TEXT NOT NULL, count INTEGER NOT NULL,
    PRIMARY KEY (position, played)
);
CREATE TRIGGER occurrence_count AFTER INSERT ON occurrences BEGIN
    INSERT INTO position_frequency VALUES (NEW.position, NEW.played, 1)
    ON CONFLICT (position, played) DO UPDATE SET count=count+1;
END;
PRAGMA user_version=4;
"""

MISSED_REPLY = """
    EXISTS (SELECT 1 FROM mistakes prior WHERE prior.scan_game=mistakes.scan_game
            AND prior.ply=mistakes.ply-1 AND prior.state IN ('verified','awaiting_maia','complete')
            AND json_extract(prior.detail, '$.punishment.missed')=1)
"""

DISCOVERY_METADATA = f"""
    scan_games.scan_id, games.white, games.black, games.white_elo,
    games.black_elo, games.opening, games.eco, games.speed, games.day, jobs.state AS detail_state,
    COALESCE(position_frequency.count, 0) AS observed,
    {MISSED_REPLY} AS missed
"""


SHORTLIST_STATES = ("To review", "Ready", "Published")

# Names used in historical PGNs, including the PGN Mentor collections.
LEGEND_ALIASES = {
    "Magnus Carlsen": ("Magnus Carlsen", "Carlsen,M", "Carlsen, M", "Carlsen, M.",
                       "Carlsen,Magnus", "Carlsen, Magnus"),
    "Bobby Fischer": ("Bobby Fischer", "Robert James Fischer", "Robert Fischer", "Fischer, Robert James",
                     "Fischer, Robert", "Fischer, Bobby", "Fischer,R", "Fischer, R", "Fischer, R."),
    "Mikhail Tal": ("Mikhail Tal", "Mihail Tal", "Tal, Mikhail", "Tal, Mihail", "Tal,Mihail",
                    "Tal,Mikhail", "Tal,M", "Tal, M", "Tal, M."),
    "Garry Kasparov": ("Garry Kasparov", "Gary Kasparov", "Kasparov, Garry", "Kasparov, Gary",
                       "Kasparov,G", "Kasparov, G", "Kasparov, G."),
}
_LEGEND_NAMES = [(alias.lower(), player) for player, aliases in LEGEND_ALIASES.items() for alias in aliases]
_LEGEND_VALUES = ", ".join("(?, ?)" for _ in _LEGEND_NAMES)
_LEGEND_PARAMS = [value for pair in _LEGEND_NAMES for value in pair]


def _decoded(row, *names) -> dict | None:
    if row is None:
        return None
    item = dict(row)
    for name in names:
        if item[name] is not None:
            item[name] = json.loads(item[name])
    return item


class Library:
    """Thread-local readers and short serial write transactions in WAL mode."""

    def __init__(self, path: Path):
        self.path = path.resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.local = threading.local()
        self.writer = threading.RLock()
        self.runner_lock = None
        db = self.connection()
        db.execute("PRAGMA journal_mode=WAL")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version == 0:
            db.executescript("BEGIN IMMEDIATE;\n" + SCHEMA + "\nCOMMIT;")
        elif version in (1, 2, 3):
            if version == 1:
                db.executescript("""
                    BEGIN IMMEDIATE;
                    ALTER TABLE scan_games ADD COLUMN cursor_moment INTEGER;
                    CREATE INDEX jobs_unfinished ON jobs(scan_id, state, stage) WHERE state!='done';
                    PRAGMA user_version=2;
                    COMMIT;
                """)
            if version < 3:
                db.executescript("""
                    BEGIN IMMEDIATE;
                    CREATE INDEX verified_rank ON mistakes(probability DESC, (loss_cp IS NULL) DESC, loss_cp DESC, id DESC)
                        WHERE state IN ('verified','awaiting_maia','complete');
                    PRAGMA user_version=3;
                    COMMIT;
                """)
            db.executescript("""
                BEGIN IMMEDIATE;
                ALTER TABLE evaluations ADD COLUMN decision TEXT;
                PRAGMA user_version=4;
                COMMIT;
            """)
        elif version != 4:
            raise RuntimeError(f"This application cannot open database schema version {version}.")

        db.execute("""
            CREATE TABLE IF NOT EXISTS shorts_ideas (
                scan_game INTEGER NOT NULL REFERENCES scan_games(id),
                ply INTEGER NOT NULL, move TEXT NOT NULL, best_san TEXT NOT NULL,
                played_san TEXT NOT NULL, was_played INTEGER NOT NULL, eval_cp INTEGER NOT NULL,
                gap_cp INTEGER NOT NULL, depth INTEGER NOT NULL, probability REAL, runner_up TEXT,
                PRIMARY KEY (scan_game, ply)
            )
        """)
        db.execute("""
            CREATE INDEX IF NOT EXISTS shorts_ideas_rank ON shorts_ideas(
                (abs(eval_cp)<100 OR was_played) DESC, probability, gap_cp DESC, scan_game DESC, ply
            ) WHERE probability IS NOT NULL
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS shorts_matches (
                scan_game INTEGER NOT NULL, ply INTEGER NOT NULL, kind TEXT NOT NULL,
                evidence TEXT NOT NULL, verified INTEGER NOT NULL CHECK (verified IN (0, 1)),
                PRIMARY KEY (scan_game, ply, kind),
                FOREIGN KEY (scan_game, ply) REFERENCES shorts_ideas(scan_game, ply) ON DELETE CASCADE
            )
        """)
        db.execute("""
            CREATE INDEX IF NOT EXISTS shorts_matches_kind ON shorts_matches(kind, scan_game, ply) WHERE verified=1
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS shorts_shortlist (
                position TEXT PRIMARY KEY, scan_game INTEGER NOT NULL REFERENCES scan_games(id),
                ply INTEGER NOT NULL, sort_order INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'To review', notes TEXT NOT NULL DEFAULT ''
            )
        """)
        db.execute("CREATE INDEX IF NOT EXISTS shortlist_order ON shorts_shortlist(sort_order)")
        db.execute("CREATE INDEX IF NOT EXISTS games_white_name ON games(lower(trim(white)))")
        db.execute("CREATE INDEX IF NOT EXISTS games_black_name ON games(lower(trim(black)))")
        if "runner_up" not in {row["name"] for row in db.execute("PRAGMA table_info(shorts_ideas)")}:
            with self.transaction() as writer:
                if "runner_up" not in {row["name"] for row in writer.execute("PRAGMA table_info(shorts_ideas)")}:
                    writer.execute("ALTER TABLE shorts_ideas ADD COLUMN runner_up TEXT")
        db.execute("""
            CREATE TABLE IF NOT EXISTS game_review_progress (
                scan_game INTEGER PRIMARY KEY REFERENCES scan_games(id) ON DELETE CASCADE,
                visited TEXT NOT NULL, positions_seen INTEGER NOT NULL, positions_total INTEGER NOT NULL
            )
        """)

    def connection(self) -> sqlite3.Connection:
        db = getattr(self.local, "db", None)
        if db is None:
            db = sqlite3.connect(self.path, timeout=15, isolation_level=None)
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA synchronous=NORMAL")
            self.local.db = db
        return db

    def close_thread(self) -> None:
        db = getattr(self.local, "db", None)
        if db is not None:
            db.close()
            del self.local.db

    def change_token(self) -> tuple[int, int]:
        db = self.connection()
        # data_version changes for other connections; total_changes covers this one.
        return db.execute("PRAGMA data_version").fetchone()[0], db.total_changes

    @contextmanager
    def transaction(self):
        with self.writer:
            db = self.connection()
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
                db.commit()
            except BaseException:
                db.rollback()
                raise

    def setting(self, name: str, default=None):
        row = self.connection().execute("SELECT value FROM settings WHERE name=?", (name,)).fetchone()
        return json.loads(row[0]) if row else default

    def set_setting(self, name: str, value) -> None:
        with self.transaction() as db:
            db.execute("INSERT INTO settings VALUES (?, ?) ON CONFLICT(name) DO UPDATE SET value=excluded.value",
                       (name, encode(value)))

    def engines(self) -> list[dict]:
        return [json.loads(r[0]) for r in self.connection().execute(
            "SELECT profile FROM engines ORDER BY installed DESC, id",
        )]

    def engine(self, identity: str) -> dict | None:
        row = self.connection().execute("SELECT profile FROM engines WHERE id=?", (identity,)).fetchone()
        return json.loads(row[0]) if row else None

    def save_engine(self, profile: dict) -> None:
        with self.transaction() as db:
            db.execute("INSERT INTO engines VALUES (?, ?, ?) ON CONFLICT(id) DO UPDATE SET profile=excluded.profile",
                       (profile["id"], encode(profile), profile["installed"]))

    def engine_users(self, identity: str, limit: int = 10) -> list[dict]:
        return [dict(row) for row in self.connection().execute("""
            SELECT id, name, state FROM scans WHERE json_extract(profile, '$.id')=?
            AND (((game_limit=0 OR selected<game_limit) AND EXISTS (
                     SELECT 1 FROM sources WHERE scan_id=scans.id AND state IN ('pending','running','failed')))
                 OR EXISTS (
                     SELECT 1 FROM jobs WHERE scan_id=scans.id AND state!='done'
                     AND (stage NOT IN ('maia','shorts_maia') OR (stage='shorts_maia' AND EXISTS (
                         SELECT 1 FROM shorts_ideas WHERE scan_game=jobs.target AND gap_cp<100
                     )))
                 ))
            ORDER BY id DESC LIMIT ?
        """, (identity, limit))]

    def engine_needed(self, identity: str) -> bool:
        return bool(self.engine_users(identity, 1))

    def engine_removal_block(self, identity: str) -> str:
        scans = self.engine_users(identity, 6)
        pinned = ", ".join(f"#{scan['id']} {scan['name']} ({scan['state']})" for scan in scans[:5])
        if len(scans) > 5:
            pinned += ", and other scans"
        return f"Finish the Stockfish work in {pinned} before removing this engine." if pinned else ""

    def delete_engine(self, identity: str) -> None:
        with self.transaction() as db:
            if message := self.engine_removal_block(identity):
                raise ValueError(f"An unfinished scan still needs this engine. {message}")
            db.execute("DELETE FROM settings WHERE name='active_engine' AND value=?", (encode(identity),))
            db.execute("DELETE FROM engines WHERE id=?", (identity,))

    def create_scan(self, name: str, sources: list[Source], filters: GameFilter,
                    rules: SearchSettings, profile: dict, limit: int) -> int:
        if limit < 0 or not sources:
            raise ValueError("Choose at least one source and a valid game limit.")
        with self.transaction() as db:
            scan_id = db.execute("""
                INSERT INTO scans(name, filters, rules, profile, game_limit) VALUES (?, ?, ?, ?, ?)
            """, (name, encode(asdict(filters)), encode(asdict(rules)), encode(profile), limit)).lastrowid
            db.executemany("INSERT INTO sources(scan_id, spec) VALUES (?, ?)",
                           [(scan_id, encode(asdict(source))) for source in sources])
        return scan_id

    def recover(self) -> None:
        with self.transaction() as db:
            db.execute("UPDATE sources SET state='pending' WHERE state='running'")
            db.execute("UPDATE jobs SET state='pending' WHERE state='running'")
            db.execute("UPDATE scans SET state='paused' WHERE state='running'")

    def scans(self, limit: int = 100) -> list[dict]:
        return [_decoded(row, "filters", "rules", "profile") for row in self.connection().execute(
            "SELECT * FROM scans ORDER BY id DESC LIMIT ?", (limit,),
        )]

    def scan_choices(self, limit: int = 100) -> list[tuple]:
        return [tuple(row) for row in self.connection().execute(
            "SELECT id, name, state FROM scans ORDER BY id DESC LIMIT ?", (limit,),
        )]

    def scan(self, identity: int) -> dict | None:
        return _decoded(self.connection().execute("SELECT * FROM scans WHERE id=?", (identity,)).fetchone(),
                        "filters", "rules", "profile")

    def scan_day_counts(self, identity: int) -> dict[str, int]:
        return dict(self.connection().execute("""
            SELECT games.day, COUNT(*) FROM scan_games JOIN games ON games.id=scan_games.game_id
            WHERE scan_games.scan_id=? GROUP BY games.day
        """, (identity,)))

    def archive_cache_directories(self) -> set[Path]:
        return {Path(row[0]) for row in self.connection().execute("""
            SELECT DISTINCT json_extract(spec, '$.params.cache') AS directory FROM sources
            WHERE json_extract(spec, '$.kind')='archive_cache' AND directory IS NOT NULL
        """)}

    def set_state(self, scan_id: int, state: str) -> None:
        if state not in ("running", "paused", "canceled"):
            raise ValueError("Unknown scan state.")
        with self.transaction() as db:
            db.execute("UPDATE scans SET state=? WHERE id=?", (state, scan_id))
            if state == "running":
                db.execute("UPDATE sources SET state='pending', error=NULL WHERE scan_id=? AND state='failed'", (scan_id,))
                db.execute("UPDATE jobs SET state='pending', error=NULL WHERE scan_id=? AND state='failed'", (scan_id,))

    def ready_source(self) -> dict | None:
        query = """
            SELECT sources.* FROM sources JOIN scans ON scans.id=sources.scan_id
            WHERE sources.state='pending' AND scans.state='running'
            AND (scans.game_limit=0 OR scans.selected<scans.game_limit) ORDER BY sources.id LIMIT 1
        """
        if self.connection().execute(query).fetchone() is None:
            return None
        with self.transaction() as db:
            item = db.execute(query).fetchone()
            if item is not None:
                db.execute("UPDATE sources SET state='running', error=NULL WHERE id=?", (item["id"],))
            return _decoded(item, "spec")

    def source_state(self, identity: int, state: str, error: str | None = None) -> None:
        with self.transaction() as db:
            db.execute("UPDATE sources SET state=?, error=? WHERE id=?", (state, error, identity))

    def source_cursor(self, identity: int) -> int:
        return self.connection().execute("SELECT seen FROM sources WHERE id=?", (identity,)).fetchone()[0]

    def intake_status(self, scan_id: int) -> sqlite3.Row:
        return self.connection().execute("SELECT state, game_limit, selected FROM scans WHERE id=?", (scan_id,)).fetchone()

    def checkpoint(self, identity: int, index: int, skipped: int, malformed: int) -> None:
        with self.transaction() as db:
            db.execute("""
                UPDATE sources SET seen=MAX(seen, ?), skipped=skipped+?, malformed=malformed+? WHERE id=?
            """, (index, skipped, malformed, identity))

    def import_game(self, source_id: int, scan_id: int, game: dict,
                    index: int, skipped: int = 0, malformed: int = 0) -> bool:
        with self.transaction() as db:
            scan = db.execute("SELECT state FROM scans WHERE id=?", (scan_id,)).fetchone()
            if scan is None or scan["state"] != "running":
                raise Interrupted()
            db.execute("""
                UPDATE sources SET seen=MAX(seen, ?), skipped=skipped+?, malformed=malformed+? WHERE id=?
            """, (index, skipped, malformed, source_id))
            db.execute("""
                INSERT OR IGNORE INTO games VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (*[game[n] for n in ("id", "white", "black", "white_elo", "black_elo",
                                     "result", "day", "speed", "time_control", "opening", "eco")], encode(game)))
            db.execute("INSERT OR IGNORE INTO game_sources VALUES (?, ?)", (game["id"], source_id))
            result = db.execute("INSERT OR IGNORE INTO scan_games(scan_id, game_id) VALUES (?, ?)", (scan_id, game["id"]))
            if result.rowcount == 0:
                return False
            db.execute("UPDATE scans SET selected=selected+1 WHERE id=?", (scan_id,))
            db.execute("INSERT INTO jobs(scan_id, stage, target) VALUES (?, 'discovery', ?)", (scan_id, result.lastrowid))
        return True

    def claim(self, stage: str) -> dict | None:
        query = """
            SELECT jobs.* FROM jobs JOIN scans ON scans.id=jobs.scan_id
            WHERE jobs.stage=? AND jobs.state='pending' AND scans.state='running'
            AND (jobs.stage IN ('maia','shorts_maia') OR (
                SELECT COUNT(*) FROM jobs AS active
                WHERE active.scan_id=jobs.scan_id AND active.state='running' AND active.stage NOT IN ('maia','shorts_maia')
            ) < json_extract(scans.rules, '$.workers'))
            ORDER BY jobs.id LIMIT 1
        """
        if self.connection().execute(query, (stage,)).fetchone() is None:
            return None
        with self.transaction() as db:
            job = db.execute(query, (stage,)).fetchone()
            if job is None:
                return None
            db.execute("UPDATE jobs SET state='running', attempts=attempts+1, error=NULL WHERE id=?", (job["id"],))
        return dict(job)

    def fail_job(self, identity: int, error: str, *, pause_scan: bool = False) -> None:
        with self.transaction() as db:
            db.execute("UPDATE jobs SET state='failed', error=? WHERE id=?", (error, identity))
            if pause_scan:
                db.execute("""
                    UPDATE scans SET state='paused' WHERE state='running'
                    AND id=(SELECT scan_id FROM jobs WHERE id=?)
                """, (identity,))

    def release_job(self, identity: int) -> None:
        with self.transaction() as db:
            db.execute("UPDATE jobs SET state='pending', error=NULL WHERE id=?", (identity,))

    def outstanding(self, stages: tuple[str, ...], scan_id: int | None = None) -> int:
        match = ",".join("?" for _ in stages)
        sql = f"SELECT COUNT(*) FROM jobs WHERE stage IN ({match}) AND state IN ('pending','running')"
        args = list(stages)
        if scan_id is not None:
            sql += " AND scan_id=?"
            args.append(scan_id)
        return self.connection().execute(sql, args).fetchone()[0]

    def finish_discovery(self, job: dict, game: dict, traces: list, candidates: list, occurrences: list, decisions: dict, shorts=()) -> None:
        with self.transaction() as db:
            target, scan_id = job["target"], job["scan_id"]
            db.executemany("INSERT INTO evaluations VALUES (?, ?, ?, ?, ?)",
                           [(target, ply, encode(score), depth, encode(decisions[ply]) if ply in decisions else None)
                            for ply, score, depth in traces])
            db.executemany("INSERT OR IGNORE INTO occurrences VALUES (?, ?, ?, ?)",
                           [(game["id"], ply, position, played) for ply, position, played in occurrences])
            for move in candidates:
                result = db.execute("""
                    INSERT INTO mistakes(scan_game, ply, position, played, discovery, loss_cp, clock)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                """, (target, move["ply"], move["position"], move["played"], encode(move), move["loss_cp"], move["clock"]))
                db.execute("INSERT INTO jobs(scan_id, stage, target) VALUES (?, 'detail', ?)", (scan_id, result.lastrowid))
            if shorts:
                db.executemany("""
                    INSERT INTO shorts_ideas(scan_game, ply, move, best_san, played_san, was_played, eval_cp, gap_cp, depth, runner_up)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, [(target, *idea) for idea in shorts])
                db.execute("""
                    INSERT INTO shorts_matches(scan_game, ply, kind, evidence, verified)
                    SELECT scan_game, ply, 'save', '{}', 1 FROM shorts_ideas
                    WHERE scan_game=? AND abs(eval_cp)<=50 AND eval_cp-gap_cp<=-150
                """, (target,))
                db.execute("INSERT INTO jobs(scan_id, stage, target) VALUES (?, 'shorts_maia', ?)", (scan_id, target))
            db.execute("UPDATE scans SET analyzed=analyzed+1, candidates=candidates+? WHERE id=?", (len(candidates), scan_id))
            db.execute("UPDATE jobs SET state='done' WHERE id=?", (job["id"],))

    def cached_search(self, identity: str) -> list[Variation] | None:
        row = self.connection().execute("SELECT lines FROM searches WHERE id=?", (identity,)).fetchone()
        return [Variation.load(line) for line in json.loads(row[0])] if row else None

    def first_cached_line(self, identity: str) -> Variation | None:
        row = self.connection().execute("SELECT json_extract(lines, '$[0]') FROM searches WHERE id=?", (identity,)).fetchone()
        return Variation.load(json.loads(row[0])) if row and row[0] else None

    def save_search(self, identity: str, lines: list[Variation]) -> list[Variation]:
        with self.transaction() as db:
            db.execute("INSERT OR IGNORE INTO searches VALUES (?, ?)", (identity, encode([line.dump() for line in lines])))
        return self.cached_search(identity)

    def finish_detail(self, job: dict, detail: dict, elo: int | None) -> None:
        scan_id, identity = job["scan_id"], job["target"]
        verified = detail["verified"]
        state = ("awaiting_maia" if elo is not None else "verified") if verified else "rejected"
        followup = detail.pop("followup", None)
        with self.transaction() as db:
            db.execute("UPDATE mistakes SET detail=?, state=?, loss_cp=?, maia_elo=? WHERE id=?",
                       (encode(detail), state, detail["loss_cp"], elo if verified else None, identity))
            if verified:
                db.execute("UPDATE scans SET verified=verified+1 WHERE id=?", (scan_id,))
                if elo is not None:
                    db.execute("INSERT INTO jobs(scan_id, stage, target) VALUES (?, 'maia', ?)", (scan_id, identity))
            if followup:
                scan_game = db.execute("SELECT scan_game FROM mistakes WHERE id=?", (identity,)).fetchone()[0]
                result = db.execute("""
                    INSERT OR IGNORE INTO mistakes(scan_game,ply,position,played,discovery,loss_cp,clock)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                """, (scan_game, followup["ply"], followup["position"], followup["played"],
                      encode(followup), followup["loss_cp"], followup["clock"]))
                if result.rowcount:
                    db.execute("INSERT INTO jobs(scan_id, stage, target) VALUES (?, 'detail', ?)", (scan_id, result.lastrowid))
                    db.execute("UPDATE scans SET candidates=candidates+1 WHERE id=?", (scan_id,))
            db.execute("UPDATE jobs SET state='done' WHERE id=?", (job["id"],))

    def policy(self, identity: str | None) -> dict | None:
        if identity is None:
            return None
        row = self.connection().execute("SELECT moves FROM policies WHERE id=?", (identity,)).fetchone()
        return json.loads(row[0]) if row else None

    def save_policy(self, identity: str, moves: dict) -> dict:
        with self.transaction() as db:
            db.execute("INSERT OR IGNORE INTO policies VALUES (?, ?)", (identity, encode(moves)))
        return self.policy(identity)

    def pending_shorts(self, scan_game: int) -> list[dict]:
        return [dict(row) for row in self.connection().execute(
            "SELECT ply, move, gap_cp, runner_up FROM shorts_ideas WHERE scan_game=? ORDER BY ply", (scan_game,)
        )]

    def finish_shorts(self, job: dict, rare: list, matches: list) -> None:
        with self.transaction() as db:
            target = job["target"]
            db.executemany("UPDATE shorts_ideas SET probability=? WHERE scan_game=? AND ply=?",
                           [(probability, target, ply) for ply, probability in rare])
            db.executemany("INSERT INTO shorts_matches VALUES (?, ?, ?, ?, ?)",
                           [(target, ply, kind, encode(evidence), int(verified))
                            for ply, kind, evidence, verified in matches])
            if any(not verified for _, _, _, verified in matches):
                db.execute("INSERT INTO jobs(scan_id, stage, target) VALUES (?, 'shorts_verify', ?)",
                           (job["scan_id"], target))
            self._finish_shorts_job(db, job)

    def shorts_to_verify(self, scan_game: int) -> list[dict]:
        return [_decoded(row, "evidence") for row in self.connection().execute("""
            SELECT matches.ply, ideas.eval_cp, ideas.depth, matches.evidence
            FROM shorts_matches AS matches JOIN shorts_ideas AS ideas USING (scan_game, ply)
            WHERE scan_game=? AND matches.kind='trap' AND matches.verified=0 ORDER BY matches.ply
        """, (scan_game,))]

    def finish_shorts_verification(self, job: dict, verified: list) -> None:
        with self.transaction() as db:
            db.executemany("""
                UPDATE shorts_matches SET evidence=?, verified=1
                WHERE scan_game=? AND ply=? AND kind='trap'
            """, [(encode(evidence), job["target"], ply) for ply, evidence in verified])
            db.execute("DELETE FROM shorts_matches WHERE scan_game=? AND verified=0", (job["target"],))
            self._finish_shorts_job(db, job)

    def _finish_shorts_job(self, db, job: dict) -> None:
        db.execute("""
            DELETE FROM shorts_ideas WHERE scan_game=? AND probability IS NULL
            AND NOT EXISTS (SELECT 1 FROM shorts_matches WHERE scan_game=shorts_ideas.scan_game AND ply=shorts_ideas.ply)
        """, (job["target"],))
        db.execute("UPDATE jobs SET state='done' WHERE id=?", (job["id"],))

    def shorts_page(self, offset: int, limit: int, *, kind: str = "rare") -> list[dict]:
        if kind == "rare":
            matches = "SELECT scan_game, ply, '{}' AS evidence FROM shorts_ideas WHERE probability IS NOT NULL"
            args = []
            order = "(abs(ideas.eval_cp)<100 OR ideas.was_played) DESC, ideas.probability, "
        else:
            matches = "SELECT scan_game, ply, evidence FROM shorts_matches WHERE kind=? AND verified=1"
            args = [kind]
            if kind == "three_choices":
                matches += """
                    AND json_extract(evidence, '$.choices[0].probability') > json_extract(evidence, '$.best_probability')
                    AND json_extract(evidence, '$.choices[1].probability') >= 0.20
                """
            order = {
                "trap": "json_extract(matches.evidence, '$.played') DESC, json_extract(matches.evidence, '$.loss_cp') DESC, ",
                "rating_reversal": "(json_extract(matches.evidence, '$.at_1600') - json_extract(matches.evidence, '$.at_2600')) DESC, ",
            }.get(kind, "")
        return [_decoded(row, "evidence") for row in self.connection().execute(f"""
            SELECT ideas.*, games.white, games.black, matches.evidence
            FROM ({matches}) AS matches
            JOIN shorts_ideas AS ideas USING (scan_game, ply)
            JOIN scan_games ON scan_games.id=ideas.scan_game
            JOIN games ON games.id=scan_games.game_id
            ORDER BY {order} ideas.gap_cp DESC, ideas.scan_game DESC, ideas.ply
            LIMIT ? OFFSET ?
        """, (*args, limit, offset))]

    def save_shortlist_position(self, scan_game: int, ply: int) -> bool:
        game = self.game(scan_game)
        if game is None or not 0 <= ply <= len(game["moves"]):
            raise ValueError("The source position is unavailable.")
        position = position_key(board_at(game["root"], game["moves"], ply))
        with self.transaction() as db:
            result = db.execute("""
                INSERT OR IGNORE INTO shorts_shortlist(position, scan_game, ply, sort_order)
                VALUES (?, ?, ?, (SELECT COALESCE(MAX(sort_order), 0) + 1 FROM shorts_shortlist))
            """, (position, scan_game, ply))
            return bool(result.rowcount)

    def shortlist_page(self, offset: int, limit: int, status: str = "") -> list[dict]:
        where = "WHERE shortlist.status=?" if status else ""
        args = (status, limit, offset) if status else (limit, offset)
        return [dict(row) for row in self.connection().execute(f"""
            SELECT shortlist.*, games.white, games.black, games.day
            FROM shorts_shortlist AS shortlist
            JOIN scan_games ON scan_games.id=shortlist.scan_game
            JOIN games ON games.id=scan_games.game_id
            {where}
            ORDER BY shortlist.sort_order LIMIT ? OFFSET ?
        """, args)]

    def edit_shortlist_position(self, position: str, status: str, notes: str) -> None:
        if status not in SHORTLIST_STATES:
            raise ValueError("Unknown shortlist status.")
        with self.transaction() as db:
            db.execute("UPDATE shorts_shortlist SET status=?, notes=? WHERE position=?",
                       (status, notes, position))

    def remove_shortlist_position(self, position: str) -> None:
        with self.transaction() as db:
            db.execute("DELETE FROM shorts_shortlist WHERE position=?", (position,))

    def move_shortlist_position(self, position: str, direction: int) -> None:
        compare, order = ("<", "DESC") if direction < 0 else (">", "ASC")
        with self.transaction() as db:
            current = db.execute("SELECT sort_order FROM shorts_shortlist WHERE position=?", (position,)).fetchone()
            if current is None:
                return
            neighbor = db.execute(f"""
                SELECT position, sort_order FROM shorts_shortlist WHERE sort_order {compare} ?
                ORDER BY sort_order {order} LIMIT 1
            """, (current["sort_order"],)).fetchone()
            if neighbor is not None:
                db.executemany("UPDATE shorts_shortlist SET sort_order=? WHERE position=?", [
                    (neighbor["sort_order"], position), (current["sort_order"], neighbor["position"]),
                ])

    def legend_positions(self, offset: int, limit: int) -> list[dict]:
        # Keep the small set of named players on the outside of the indexed lookups.
        return [_decoded(row, "choices") for row in self.connection().execute(f"""
            WITH names(alias, player) AS (VALUES {_LEGEND_VALUES}),
            tracked(game_id, player, side) AS (
                SELECT games.id, names.player, 'w'
                FROM names CROSS JOIN games ON lower(trim(games.white))=names.alias
                UNION ALL
                SELECT games.id, names.player, 'b'
                FROM names CROSS JOIN games ON lower(trim(games.black))=names.alias
            ),
            moves AS (
                SELECT o.position, t.player, o.played, MIN(o.ply) AS earliest
                FROM tracked t CROSS JOIN occurrences o ON o.game_id=t.game_id
                WHERE substr(o.position, instr(o.position, ' ')+1, 1)=t.side
                GROUP BY o.position, t.player, o.played
            )
            SELECT position, json_group_array(json_object('player', player, 'move', played)) AS choices
            FROM moves
            GROUP BY position
            HAVING COUNT(DISTINCT player)>1 AND COUNT(DISTINCT played)>1
            ORDER BY MIN(earliest) DESC, position
            LIMIT ? OFFSET ?
        """, (*_LEGEND_PARAMS, limit, offset))]

    def legend_games(self, position: str, limit: int = 100) -> list[dict]:
        return [dict(row) for row in self.connection().execute(f"""
            WITH names(alias, player) AS (VALUES {_LEGEND_VALUES})
            SELECT names.player, games.white, games.black, games.day, o.played, MIN(o.ply) AS ply,
                   (SELECT MAX(id) FROM scan_games WHERE game_id=games.id) AS scan_game
            FROM occurrences o JOIN games ON games.id=o.game_id
            JOIN names ON names.alias=lower(trim(CASE WHEN ?='w' THEN games.white ELSE games.black END))
            WHERE o.position=?
            GROUP BY o.game_id, o.played
            ORDER BY ROW_NUMBER() OVER (
                PARTITION BY names.player, o.played ORDER BY games.day DESC, o.game_id
            ), names.player, games.day DESC, o.game_id, o.played LIMIT ?
        """, (*_LEGEND_PARAMS, position.split()[1], position, limit))]

    def finish_maia(self, job: dict, before: str, after: str, probability: float) -> None:
        with self.transaction() as db:
            db.execute("""
                UPDATE mistakes SET state='complete', before_policy=?, after_policy=?, probability=? WHERE id=?
            """, (before, after, probability, job["target"]))
            db.execute("UPDATE scans SET predicted=predicted+1 WHERE id=?", (job["scan_id"],))
            db.execute("UPDATE jobs SET state='done' WHERE id=?", (job["id"],))

    def game(self, scan_game: int) -> dict | None:
        row = self.connection().execute("""
            SELECT games.payload, scan_games.* FROM scan_games JOIN games ON games.id=scan_games.game_id
            WHERE scan_games.id=?
        """, (scan_game,)).fetchone()
        if row is None:
            return None
        result = dict(row)
        result.update(json.loads(result.pop("payload")))
        result["scan_game"] = scan_game
        return result

    def evaluations(self, scan_game: int) -> dict[int, dict]:
        return {row["ply"]: {"score": json.loads(row["score"]), "depth": row["depth"]}
                for row in self.connection().execute(
                    "SELECT ply, score, depth FROM evaluations WHERE scan_game=? ORDER BY ply", (scan_game,),
                )}

    def review_signature(self, scan_game: int) -> tuple:
        db = self.connection()
        flags = tuple(db.execute("SELECT reviewed, bookmarked FROM scan_games WHERE id=?", (scan_game,)).fetchone())
        plies = db.execute("SELECT max(ply) FROM evaluations WHERE scan_game=?", (scan_game,)).fetchone()[0]
        moments = tuple(tuple(row) for row in db.execute("""
            SELECT mistakes.id, mistakes.state, probability, reviewed, bookmarked, jobs.state
            FROM mistakes LEFT JOIN jobs ON jobs.stage='detail' AND jobs.target=mistakes.id
            WHERE scan_game=? AND mistakes.state!='rejected' ORDER BY ply
        """, (scan_game,)))
        return flags, plies, moments

    def mistake(self, identity: int) -> dict | None:
        return _decoded(self.connection().execute("SELECT * FROM mistakes WHERE id=?", (identity,)).fetchone(),
                        "discovery", "detail")

    def move_decision(self, scan_game: int, ply: int) -> tuple[dict | None, dict | None]:
        db = self.connection()
        mistake = _decoded(db.execute("""
            SELECT mistakes.*, jobs.state AS detail_state
            FROM mistakes LEFT JOIN jobs ON jobs.stage='detail' AND jobs.target=mistakes.id
            WHERE scan_game=? AND ply=?
        """, (scan_game, ply)).fetchone(), "detail", "discovery")
        evaluation = _decoded(db.execute("""
            SELECT depth, decision FROM evaluations WHERE scan_game=? AND ply=?
        """, (scan_game, ply)).fetchone(), "decision")
        return mistake, evaluation

    def moments(self, scan_game: int) -> list[dict]:
        rows = self.connection().execute("""
            SELECT * FROM mistakes WHERE scan_game=? AND state!='rejected' ORDER BY ply
        """, (scan_game,))
        return [_decoded(row, "discovery", "detail") for row in rows]

    def frequency(self, position: str) -> dict[str, int]:
        return dict(self.connection().execute("SELECT played, count FROM position_frequency WHERE position=?", (position,)))

    def position_games(self, position: str, limit: int = 50) -> list[dict]:
        return [dict(row) for row in self.connection().execute("""
            SELECT occurrences.ply, occurrences.played, games.white, games.black, games.day,
                   (SELECT MAX(id) FROM scan_games WHERE game_id=games.id) AS scan_game
            FROM occurrences JOIN games ON games.id=occurrences.game_id
            WHERE occurrences.position=? LIMIT ?
        """, (position, limit))]

    def review(self, identity: int, *, game: bool = False, positions_total: int | None = None, **values) -> None:
        allowed = {"reviewed", "bookmarked", "cursor", "cursor_moment"} if game else {"reviewed", "bookmarked"}
        if not values or not values.keys() <= allowed:
            raise ValueError("Unknown review setting.")
        ply = values.get("cursor")
        if positions_total is not None and (not game or ply is None or not 0 <= ply < positions_total):
            raise ValueError("Review position is outside the game.")
        table = "scan_games" if game else "mistakes"
        columns = ", ".join(f"{name}=?" for name in values)
        with self.transaction() as db:
            db.execute(f"UPDATE {table} SET {columns} WHERE id=?", (*values.values(), identity))
            if positions_total is not None:
                prior = db.execute("SELECT visited, positions_total FROM game_review_progress WHERE scan_game=?",
                                   (identity,)).fetchone()
                visited = int(prior["visited"], 16) if prior else 0
                updated = visited | (1 << ply)
                if prior is None or updated != visited or prior["positions_total"] != positions_total:
                    db.execute("""
                        INSERT INTO game_review_progress VALUES (?, ?, ?, ?)
                        ON CONFLICT(scan_game) DO UPDATE SET visited=excluded.visited,
                            positions_seen=excluded.positions_seen, positions_total=excluded.positions_total
                    """, (identity, format(updated, "x"), updated.bit_count(), positions_total))

    def time_controls_since(self, last_game: int) -> tuple[int, dict[str, bool]]:
        db = self.connection()
        newest = db.execute("SELECT COALESCE(MAX(rowid), 0) FROM games").fetchone()[0]
        controls = {row[0]: bool(row[1]) for row in db.execute("""
            SELECT time_control, MAX(json_type(payload, '$.event') IS NOT NULL) FROM games
            WHERE rowid>? AND rowid<=? AND time_control IS NOT NULL AND time_control!=''
            GROUP BY time_control
        """, (last_game, newest))}
        return newest, controls

    def _game_query(self, query="", *, bookmarks=False, sort="recent", speed="", time_control=""):
        order = {"date": "games.day DESC", "white": "games.white COLLATE NOCASE",
                 "black": "games.black COLLATE NOCASE", "rating": "games.white_elo DESC, games.black_elo DESC",
                 "speed": "games.speed", "opening": "games.opening COLLATE NOCASE"}.get(sort)
        args = []
        join = "JOIN" if order else "CROSS JOIN"
        sql = f"""
            FROM scan_games {join} games ON games.id=scan_games.game_id
            {join} jobs ON jobs.stage='discovery' AND jobs.target=scan_games.id
            WHERE 1=1
        """
        if query:
            sql += " AND (LOWER(games.white) LIKE ? OR LOWER(games.black) LIKE ? OR LOWER(games.opening) LIKE ?)"
            args.extend([f"%{query.lower()}%"] * 3)
        if speed:
            sql += " AND games.speed=?"
            args.append(speed)
        if time_control:
            sql += " AND games.time_control=?"
            args.append(time_control)
        if bookmarks:
            sql += " AND scan_games.bookmarked=1"
        return sql, args, f"{order},scan_games.id DESC" if order else "scan_games.id DESC"

    def game_page(self, query="", offset=0, limit=100, **options) -> list[dict]:
        source, args, order = self._game_query(query, **options)
        return [dict(row) for row in self.connection().execute(f"""
            SELECT scan_games.*, games.white, games.black, games.white_elo, games.black_elo,
                   games.result, games.day, games.speed, games.time_control, games.opening, games.eco,
                   json_type(games.payload, '$.event') IS NOT NULL AS broadcast,
                   jobs.state AS analysis_state,
                   (SELECT positions_seen FROM game_review_progress WHERE scan_game=scan_games.id) AS positions_seen,
                   (SELECT positions_total FROM game_review_progress WHERE scan_game=scan_games.id) AS positions_total,
                   (SELECT count(*) FROM mistakes WHERE scan_game=scan_games.id
                     AND state IN ('verified','awaiting_maia','complete')) AS moments,
                   (SELECT count(*) FROM mistakes WHERE scan_game=scan_games.id
                     AND state IN ('candidate','awaiting_maia')) AS pending,
                   (SELECT count(*) FROM mistakes WHERE scan_game=scan_games.id
                     AND state IN ('verified','awaiting_maia','complete') AND {MISSED_REPLY}) AS missed
            {source} ORDER BY {order} LIMIT ? OFFSET ?
        """, [*args, limit, offset])]

    def _discovery_query(
        self, query="", *, sort="probability", pending=False,
        review="all", clock: float | None = None, clock_min: float | None = None, eco="", speed="", time_control="",
        position=None, played=None,
    ):
        order = {
            "probability": "mistakes.probability DESC, (mistakes.loss_cp IS NULL) DESC,mistakes.loss_cp DESC",
            "loss": "(mistakes.loss_cp IS NULL) DESC,mistakes.loss_cp DESC",
            "rating": "MIN(games.white_elo,games.black_elo) DESC",
            "speed": "games.speed, games.time_control", "opening": "games.opening COLLATE NOCASE",
            "recent": "mistakes.detected DESC", "review": "mistakes.reviewed, mistakes.bookmarked DESC",
            "frequency": "COALESCE(position_frequency.count, 0) DESC",
        }.get(sort, "mistakes.probability DESC,mistakes.loss_cp DESC")
        args = []
        sql = """
            FROM mistakes
            JOIN scan_games ON scan_games.id=mistakes.scan_game
            JOIN games ON games.id=scan_games.game_id
            LEFT JOIN jobs ON jobs.stage='detail' AND jobs.target=mistakes.id
            LEFT JOIN position_frequency ON position_frequency.position=mistakes.position
                                        AND position_frequency.played=mistakes.played
            WHERE 1=1
        """
        if query:
            sql += " AND (LOWER(games.white) LIKE ? OR LOWER(games.black) LIKE ? OR LOWER(games.opening) LIKE ?)"
            args.extend([f"%{query.lower()}%"] * 3)
        if speed:
            sql += " AND games.speed=?"
            args.append(speed)
        if time_control:
            sql += " AND games.time_control=?"
            args.append(time_control)
        sql += " AND mistakes.state!='rejected'" if pending else " AND mistakes.state IN ('verified','awaiting_maia','complete')"
        if review == "bookmarked":
            sql += " AND mistakes.bookmarked=1"
        elif review in ("reviewed", "unreviewed"):
            sql += " AND mistakes.reviewed=?"
            args.append(int(review == "reviewed"))
        for op, value in (("<", clock), (">", clock_min)):
            if value is not None:
                sql += f" AND mistakes.clock{op}?"
                args.append(value)
        if eco:
            sql += " AND games.eco=?"
            args.append(eco.upper())
        if position is not None:
            sql += " AND mistakes.position=? AND mistakes.played=?"
            args.extend([position, played])
        return sql, args, f"{order},mistakes.id DESC"

    def discovery_page(self, query="", offset=0, limit=100, **options) -> list[dict]:
        source, args, order = self._discovery_query(query, **options)
        return [_decoded(row, "discovery", "detail") for row in self.connection().execute(
            f"SELECT mistakes.*, {DISCOVERY_METADATA} {source} ORDER BY {order} LIMIT ? OFFSET ?", [*args, limit, offset],
        )]

    def discovery_browser_page(self, query="", offset=0, limit=100, **options) -> list[dict]:
        source, args, order = self._discovery_query(query, **options)
        return [dict(row) for row in self.connection().execute(f"""
            SELECT mistakes.id, mistakes.scan_game, mistakes.ply, mistakes.position, mistakes.played,
                   mistakes.state, mistakes.loss_cp, mistakes.clock, mistakes.probability, mistakes.bookmarked,
                   json_extract(games.payload, '$.root') AS root, {DISCOVERY_METADATA}
            {source} ORDER BY {order} LIMIT ? OFFSET ?
        """, [*args, limit, offset])]

    def adjacent_game(self, current: int, direction: int, options: dict) -> int | None:
        source, args, order = self._game_query(**options)
        if order == "scan_games.id DESC":
            operator, sort = (">", "ASC") if direction < 0 else ("<", "DESC")
            row = self.connection().execute(f"""
                SELECT scan_games.id {source}
                AND scan_games.id {operator} ?
                AND EXISTS (SELECT 1 {source} AND scan_games.id=?)
                ORDER BY scan_games.id {sort} LIMIT 1
            """, [*args, current, *args, current]).fetchone()
        else:
            neighbor = "LAG" if direction < 0 else "LEAD"
            row = self.connection().execute(f"""
                SELECT neighbor FROM (
                    SELECT scan_games.id, {neighbor}(scan_games.id) OVER (ORDER BY {order}) AS neighbor
                    {source}
                ) WHERE id=?
            """, [*args, current]).fetchone()
        return row[0] if row else None

    def review_ids(self, kind: str, options: dict) -> array:
        if kind == "games":
            source, args, order = self._game_query(**options)
            identity = "scan_games.id"
        elif kind == "moments":
            source, args, order = self._discovery_query(**options)
            identity = "mistakes.id"
        else:
            raise ValueError("Unknown review collection.")
        rows = self.connection().execute(f"SELECT {identity} {source} ORDER BY {order}", args)
        return array("q", (row[0] for row in rows))

    def discovery_groups(self, query="", offset=0, limit=100, **options) -> list[dict]:
        source, args, _ = self._discovery_query(query, **options)
        return [dict(row) for row in self.connection().execute(f"""
            SELECT mistakes.position, mistakes.played, COUNT(DISTINCT scan_games.game_id) AS source_games,
                   MIN(games.opening) AS opening, COALESCE(position_frequency.count, 0) AS observed,
                   (SELECT COALESCE(SUM(count), 0) FROM position_frequency AS all_moves
                    WHERE all_moves.position=mistakes.position) AS reached
            {source}
            GROUP BY mistakes.position, mistakes.played
            ORDER BY observed DESC, source_games DESC, mistakes.position, mistakes.played
            LIMIT ? OFFSET ?
        """, [*args, limit, offset])]

    def group_members(self, position: str, played: str, offset=0, limit=100, **options) -> list[dict]:
        source, args, _ = self._discovery_query(position=position, played=played, **options)
        return [dict(row) for row in self.connection().execute(f"""
            SELECT id, scan_game, ply, white, black, day, speed, probability, maia_elo, state FROM (
                SELECT mistakes.id, mistakes.scan_game, mistakes.ply, games.white, games.black,
                       games.day, games.speed, mistakes.probability, mistakes.maia_elo, mistakes.state,
                       ROW_NUMBER() OVER (
                           PARTITION BY scan_games.game_id, mistakes.ply
                           ORDER BY mistakes.probability IS NULL,
                                    mistakes.state='candidate', scan_games.id DESC
                       ) AS analysis_rank
                {source}
            ) WHERE analysis_rank=1
            ORDER BY probability DESC, id DESC LIMIT ? OFFSET ?
        """, [*args, limit, offset])]

    def scan_progress(self, scan_id: int) -> dict:
        db = self.connection()
        sources = [dict(r) for r in db.execute(
            "SELECT id,spec,state,seen,skipped,malformed,error FROM sources WHERE scan_id=? ORDER BY id", (scan_id,),
        )]
        for source in sources:
            source["spec"] = json.loads(source["spec"])
        jobs = {(r["stage"], r["state"]): r["total"] for r in db.execute("""
            SELECT stage,state,COUNT(*) AS total FROM jobs WHERE scan_id=? AND state!='done' GROUP BY stage,state
        """, (scan_id,))}
        totals = db.execute("SELECT analyzed,candidates,predicted FROM scans WHERE id=?", (scan_id,)).fetchone()
        if totals:
            jobs["discovery", "done"] = totals["analyzed"]
            jobs["detail", "done"] = max(0, totals["candidates"] - sum(n for (stage, _), n in jobs.items() if stage == "detail"))
            jobs["maia", "done"] = totals["predicted"]
        errors = [dict(r) for r in db.execute("""
            SELECT stage,error FROM jobs WHERE scan_id=? AND state='failed' ORDER BY id DESC LIMIT 5
        """, (scan_id,))]
        return {"sources": sources, "jobs": jobs, "errors": errors}

    def settle(self) -> None:
        eligible = """
            state='running'
            AND (game_limit>0 AND selected>=game_limit OR NOT EXISTS (
                 SELECT 1 FROM sources WHERE scan_id=scans.id AND state!='done'))
            AND NOT EXISTS (SELECT 1 FROM jobs WHERE scan_id=scans.id AND state!='done')
        """
        if self.connection().execute(f"SELECT 1 FROM scans WHERE {eligible} LIMIT 1").fetchone():
            with self.transaction() as writer:
                writer.execute(f"UPDATE scans SET state='complete' WHERE {eligible}")
