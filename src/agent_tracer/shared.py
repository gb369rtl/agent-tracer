"""Dollar limits that every process on the machine shares: per customer, per user, and for everything, per day or month.

    shared = at.SharedBudget("runs/budgets.sqlite", per_customer=50.00, per_user=5.00, overall=200.00)  # dollars a day
    with at.run("support-agent", budget=at.Budget(usd=2.00, shared=shared), customer="acme", user="u-1042"):
        ...

A run budget (`Budget(usd=...)`) stops one run. A shared budget stops the loop that
spans many runs, agents or processes: two agents passing work back and forth, a
retrying job started again by a scheduler, a customer whose every run is cheap but
who sends thousands. Before each model call the guard reserves the call's worst
case against every limit that applies to the run, in one SQLite transaction that
takes the database's write lock (BEGIN IMMEDIATE), so two processes can never both
pass a check that only one of them fits. After the call the reservation is settled
to what the call actually cost; a call that fails releases it. A reservation left
by a process that died is released the next time any process checks, because its
process id no longer exists (or after `stale_after` seconds).

Limits are a number of dollars, or a dict of them per customer or user with "*" as
the default for the rest: `per_customer={"acme": 100.0, "*": 10.0}`. Periods are UTC
calendar days or months. Spend is recorded for the run's customer, its user and for
everything even where no limit is set, so `agent-tracer budgets` shows it, and a
limit added later counts what was already spent in its period.

The file is local: SQLite's locking is reliable on a local disk, not on a network
file system. One file is one set of ledgers; point every process that should share
them at the same path (or set AGENT_TRACER_BUDGETS).
"""

from __future__ import annotations

import contextlib
import os
import socket
import sqlite3
import threading
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

try:
    import fcntl  # POSIX: a process waiting for the lock is woken when it is released
except ImportError:  # Windows: SQLite's own busy timeout does the waiting
    fcntl = None

SCOPES = ("customer", "user", "all")
ALL = "*"  # the key of the ledger for everything
PERIODS = ("day", "month")

SCHEMA = """
CREATE TABLE IF NOT EXISTS spend (
    scope TEXT NOT NULL, key TEXT NOT NULL, period TEXT NOT NULL,
    spent REAL NOT NULL DEFAULT 0, calls INTEGER NOT NULL DEFAULT 0, limit_usd REAL, updated REAL,
    PRIMARY KEY (scope, key, period));
CREATE TABLE IF NOT EXISTS held (
    ticket TEXT NOT NULL, scope TEXT NOT NULL, key TEXT NOT NULL, period TEXT NOT NULL,
    usd REAL NOT NULL, pid INTEGER NOT NULL, host TEXT NOT NULL, at REAL NOT NULL,
    PRIMARY KEY (ticket, scope));
"""


@dataclass(frozen=True)
class Refusal:
    """A limit the call would cross."""

    scope: str  # customer | user | all
    key: str  # the customer, the user, or "*"
    period: str  # 2026-11-27, or 2026-11
    limit_usd: float
    committed: float  # spent plus what other calls hold right now
    asked: float  # this call's worst case

    @property
    def total(self) -> float:
        return self.committed + self.asked

    def words(self) -> str:
        who = {"customer": f"customer {self.key}", "user": f"user {self.key}", "all": "everything"}[self.scope]
        return f"{who} has ${self.committed:.4f} of its ${self.limit_usd:.2f} for {self.period} spent or held, so ${self.asked:.4f} more could cross it"


@dataclass(frozen=True)
class Ticket:
    """A reservation held for one model call, to be settled or released."""

    id: str
    period: str
    usd: float
    scopes: tuple[tuple[str, str], ...]  # (scope, key)


@dataclass
class Ledger:
    """One row of `agent-tracer budgets`: what a customer, a user or everything has spent in a period."""

    scope: str
    key: str
    period: str
    spent: float
    held: float
    calls: int
    limit_usd: float | None

    @property
    def left(self) -> float | None:
        return None if self.limit_usd is None else self.limit_usd - self.spent - self.held


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def default_path() -> Path:
    """$AGENT_TRACER_BUDGETS, else budgets.sqlite in the runs folder ($AGENT_TRACER_RUNS, else ./runs)."""
    if os.environ.get("AGENT_TRACER_BUDGETS"):
        return Path(os.environ["AGENT_TRACER_BUDGETS"])
    return Path(os.environ.get("AGENT_TRACER_RUNS") or "runs") / "budgets.sqlite"


class SharedBudget:
    """Dollar limits shared by every process that opens the same file. See the module's description."""

    def __init__(self, path: str | Path | None = None, *, per_customer: float | dict[str, float] | None = None,
                 per_user: float | dict[str, float] | None = None, overall: float | None = None, period: str = "day",
                 stale_after: float = 3600.0):
        if period not in PERIODS:
            raise ValueError(f"period is one of {', '.join(PERIODS)}")
        for name, value in (("per_customer", per_customer), ("per_user", per_user), ("overall", overall)):
            values = value.values() if isinstance(value, dict) else [value]
            if any(v is not None and (not isinstance(v, (int, float)) or v < 0) for v in values):
                raise ValueError(f"{name} is a number of dollars (or a dict of them), not negative")
        self.path = Path(path) if path is not None else default_path()
        self.limits = {"customer": per_customer, "user": per_user, "all": overall}
        self.period = period
        self.stale_after = stale_after
        self.host = socket.gethostname()
        self._lock = threading.Lock()
        self._conn: sqlite3.Connection | None = None
        self._lockfile: Any = None
        self._pid = 0

    def __repr__(self) -> str:
        return (f"SharedBudget({str(self.path)!r}, per_customer={self.limits['customer']!r}, per_user={self.limits['user']!r}, "
                f"overall={self.limits['all']!r}, period={self.period!r})")

    # ---- the file -------------------------------------------------------
    def _db(self) -> sqlite3.Connection:
        if self._conn is None or self._pid != os.getpid():  # a connection must not cross a fork
            self.path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(self.path, timeout=30.0, isolation_level=None, check_same_thread=False)
            conn.executescript(SCHEMA)  # the default rollback journal: no -wal or -shm files, so a read-only mount can read it
            self._lockfile = open(self.path.with_name(self.path.name + ".lock"), "a+b") if fcntl is not None else None  # noqa: SIM115
            self._conn, self._pid = conn, os.getpid()
        return self._conn

    @contextlib.contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        """One write transaction, under the database's write lock (BEGIN IMMEDIATE). On POSIX the processes also queue
        on a lock file first: SQLite's busy handler polls with growing sleeps, so a process in a tight loop could
        otherwise take the lock again and again while another waits."""
        with self._lock:
            db = self._db()
            if self._lockfile is not None:
                fcntl.flock(self._lockfile, fcntl.LOCK_EX)
            try:
                db.execute("BEGIN IMMEDIATE")
                try:
                    yield db
                    db.execute("COMMIT")
                except BaseException:
                    if db.in_transaction:
                        db.execute("ROLLBACK")
                    raise
            finally:
                if self._lockfile is not None:
                    fcntl.flock(self._lockfile, fcntl.LOCK_UN)

    def close(self) -> None:
        with self._lock:
            if self._conn is not None and self._pid == os.getpid():
                self._conn.close()
                if self._lockfile is not None:
                    self._lockfile.close()
            self._conn = self._lockfile = None

    def period_key(self, now: datetime | None = None) -> str:
        now = now or datetime.now(UTC)
        return now.strftime("%Y-%m-%d" if self.period == "day" else "%Y-%m")

    def limit_for(self, scope: str, key: str) -> float | None:
        value = self.limits[scope]
        if isinstance(value, dict):
            value = value.get(key, value.get("*"))
        return None if value is None else float(value)

    @staticmethod
    def scopes_of(run: Any) -> list[tuple[str, str]]:
        out = [("all", ALL)]
        if getattr(run, "customer", None):
            out.insert(0, ("customer", run.customer))
        if getattr(run, "user", None):
            out.insert(-1, ("user", run.user))
        return out

    def _purge(self, db: sqlite3.Connection) -> None:
        cutoff = time.time() - self.stale_after
        for ticket, pid, host, at in db.execute("SELECT DISTINCT ticket, pid, host, at FROM held").fetchall():
            if at < cutoff or (host == self.host and not _alive(pid)):
                db.execute("DELETE FROM held WHERE ticket = ?", (ticket,))

    def _committed(self, db: sqlite3.Connection, scope: str, key: str, period: str) -> float:
        spent = db.execute("SELECT spent FROM spend WHERE scope = ? AND key = ? AND period = ?", (scope, key, period)).fetchone()
        held = db.execute("SELECT COALESCE(SUM(usd), 0) FROM held WHERE scope = ? AND key = ? AND period = ?", (scope, key, period)).fetchone()
        return (spent[0] if spent else 0.0) + held[0]

    # ---- the three operations ----------------------------------------------
    def reserve(self, run: Any, usd: float, skip: frozenset[str] = frozenset(), now: datetime | None = None) -> Ticket | Refusal:
        """Hold `usd` against every limit that applies to the run, or say which limit it would cross.
        The check and the hold are one transaction under the write lock. `skip` names scopes a person lifted."""
        period = self.period_key(now)
        scopes = tuple(self.scopes_of(run))
        ticket = Ticket(uuid.uuid4().hex, period, usd, scopes)
        with self._transaction() as db:
            self._purge(db)
            for scope, key in scopes:
                limit = self.limit_for(scope, key)
                if limit is None or scope in skip:
                    continue
                committed = self._committed(db, scope, key, period)
                if committed + usd > limit + 1e-12:
                    return Refusal(scope, key, period, limit, committed, usd)  # nothing written: the commit is empty
            stamp = time.time()
            for scope, key in scopes:
                db.execute("INSERT INTO held VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (ticket.id, scope, key, period, usd, os.getpid(), self.host, stamp))
                db.execute("INSERT INTO spend (scope, key, period, limit_usd, updated) VALUES (?, ?, ?, ?, ?) "
                           "ON CONFLICT (scope, key, period) DO UPDATE SET limit_usd = excluded.limit_usd",
                           (scope, key, period, self.limit_for(scope, key), stamp))
        return ticket

    def settle(self, ticket: Ticket, usd: float) -> None:
        """Replace the reservation with what the call cost."""
        with self._transaction() as db:
            stamp = time.time()
            for scope, key in ticket.scopes:
                db.execute("UPDATE spend SET spent = spent + ?, calls = calls + 1, updated = ? WHERE scope = ? AND key = ? AND period = ?",
                           (usd, stamp, scope, key, ticket.period))
            db.execute("DELETE FROM held WHERE ticket = ?", (ticket.id,))

    def release(self, ticket: Ticket) -> None:
        """Drop the reservation of a call that did not happen or failed."""
        with self._transaction() as db:
            db.execute("DELETE FROM held WHERE ticket = ?", (ticket.id,))

    # ---- reading ------------------------------------------------------------
    def ledgers(self, period: str | None = None) -> list[Ledger]:
        return read_ledgers(self.path, period)


def read_ledgers(path: str | Path, period: str | None = None) -> list[Ledger]:
    """Every ledger in a budgets file (or those of one period), newest period first, then by scope and spend.
    Read-only: the file is never created or changed."""
    path = Path(path)
    if path.is_dir():
        path = path / "budgets.sqlite"
    if not path.is_file():
        return []
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5.0)
    except sqlite3.Error:
        return []
    try:
        held = {(s, k, p): u for s, k, p, u in conn.execute("SELECT scope, key, period, SUM(usd) FROM held GROUP BY scope, key, period")}
        rows = conn.execute("SELECT scope, key, period, spent, calls, limit_usd FROM spend" + (" WHERE period = ?" if period else ""),
                            (period,) if period else ()).fetchall()
    except sqlite3.Error:  # not a budgets file, or not one yet
        return []
    finally:
        conn.close()
    out = [Ledger(s, k, p, spent, held.get((s, k, p), 0.0), calls, limit) for s, k, p, spent, calls, limit in rows]
    order = {s: i for i, s in enumerate(SCOPES)}
    return sorted(out, key=lambda r: (r.period, -order[r.scope], r.spent), reverse=True)
