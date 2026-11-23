"""Daily run: scrape every store, load prices, embed new listings and match.

Usage:
    python -m src.daily_run                   # full run
    python -m src.daily_run --stores maicao   # only some stores
    python -m src.daily_run --skip-scrape     # load pending files, embed, match
    python -m src.daily_run --retry-rate-limited   # the 12:00 task: a store that got 429 today, once
    python -m src.daily_run --stores maicao --replace-today   # correct a bad reading of today
    python -m src.daily_run --status          # last runs, from the database

Each step is independent: a store whose scraper fails does not stop the
others, and prices already loaded stay loaded if embeddings or matching fail.
Every run is recorded in scrape_runs / scrape_run_stores (database/004), in
artifacts/runs/run_<timestamp>.log (details) and as one line in
artifacts/runs/summary.log (to check the runs without a terminal).

If the database is down the scrapers still run; their files are loaded by the
next run (every scrape file newer than the store's last loaded price).

Before scraping, the store domains must resolve twice in a row, 30 s apart
(wait_for_network); after 10 minutes without that the run is skipped ("sin
red") instead of failing every store.

Only one run at a time (RunLock): a run started while another is in progress
does nothing and writes a SKIPPED line to summary.log.

A run that reached the database ends with a backup of it (src/backup.py: the
last 14 are kept in ~/bm-backups); a failed backup is noted in summary.log.

The database is DATABASE_URL, read from ./.env if the environment does not
set it (src/db_config.py), or the local Docker one. A managed database (Neon)
is not waited for by starting Docker: it is retried for about 2 minutes. Its
backup still uses the container's pg_dump as client. A run whose row was left
'running' (crash, shutdown, a dropped connection) is closed as failed by the
next run, which notes it in summary.log.

--retry-rate-limited (the 12:00 task) scrapes again, once, a store of
RATE_LIMIT_RETRY_STORES whose only scrape today failed on 429; that is a
normal run limited to it (load, embed, match, backup), marked "reintento tras
429" in summary.log. With nothing to retry it exits 0 without writing anything.

A listing has one price a day (Chile): every run loads only the listings
without a price today, and the ones already priced stay as they were.
--replace-today, asked for by hand to correct a bad reading, does the opposite
for the listings it reads: their new price replaces today's.

Exit code: 0 when the run is "ok", 1 when "partial" or "failed", 2 when it
crashed, 3 when skipped because another run is in progress, in this copy
(file lock) or writing to the database from another copy (database writer
lock, src/db_lock.py), or because there was no network (visible in the
Windows Task Scheduler as the last run result).
"""

from __future__ import annotations

import argparse
import logging
import os
import shutil
import socket
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

import psycopg
from psycopg.conninfo import conninfo_to_dict
from psycopg.types.json import Jsonb

from src.backup import BackupFailed, backup_database, export_tables_from
from src.db_config import connection_options, describe, is_local, load_env_file
from src.db_lock import (
    KEEP_AWAKE_SECONDS,
    DatabaseBusy,
    KeepAwake,
    LockLost,
    acquire_writer_lock,
    lock_holder,
    writer_connection,
)
from src.loader.raw_listings import (
    DEFAULT_DATABASE_URL, LOCAL_TIMEZONE, RAW_DIRECTORY, STORES, ScrapeError, load_file, pending_files,
)
from src.schema_check import SchemaNotUpToDate, require_current_schema

logger = logging.getLogger("daily_run")

# Module run with --output <path>. A store listed here but not in the
# pipeline's MATCHING_STORES is scraped and loaded, but not matched.
# In this order. Beauty Perfumes last (~09:20 instead of ~09:14): its
# products.json answered 429 from the first page at ~09:14 on 2026-10-25, 26 and 30.
SCRAPERS = {"preunic": "src.cli", "maicao": "src.maicao_cli", "salcobrand": "src.salcobrand_cli",
            "dperfumes": "src.dperfumes_cli", "dreamsparfums": "src.dreamsparfums_cli",
            "beautyperfumes": "src.beautyperfumes_cli"}
RUNS_DIRECTORY = Path("artifacts/runs")
SCRAPE_TIMEOUT_MINUTES = 30   # a normal scrape takes 2-5 minutes
DATABASE_WAIT_SECONDS = 180   # how long to wait for Docker Desktop + the container
REMOTE_ATTEMPTS = 6           # a managed database: connection tries...
REMOTE_PAUSE_SECONDS = 20     # ...this far apart (about 2 minutes in all)
REMOTE_CONNECT_TIMEOUT = 15   # Neon wakes a suspended compute in well under a second; this is for slow networks
NETWORK_CHECK_SECONDS = 30    # between two name resolutions of the store domains
NETWORK_CHECKS_NEEDED = 2     # in a row, so a connection that lasts a minute does not start a run
NETWORK_WAIT_SECONDS = 600    # then the run is skipped: "sin red"
DB_CONTAINER = os.environ.get("BM_DB_CONTAINER", "bm-pg")
# A scraper that ended on 429 Too Many Requests (the store asks us to stop) is
# recorded with this stop_reason. Only these stores get one more try the same
# day, from the 12:00 task (--retry-rate-limited): Beauty Perfumes' products.json
# answered 429 from its first page on some mornings (2026-10-26, 30, 31).
RATE_LIMITED = "rate_limited"
RATE_LIMIT_MARK = "429 Too Many Requests"
RATE_LIMIT_RETRY_STORES = ("beautyperfumes",)
# BM_DAILY_BACKUP=off (in the environment or ./.env) skips the backup at the end of the run; on by default.
# For a month short of Neon network transfer (2026-11-23: 94 % of 5 GB): the backup reads ~22 MB a day.
# The prices stay safe meanwhile: the last backup plus the scrape files in artifacts/raw, which a run
# loads into a restored database by itself (backfill). summary.log says "respaldo omitido" every time.
DAILY_BACKUP_SWITCH = "BM_DAILY_BACKUP"


def daily_backup_enabled(environ=os.environ) -> bool:
    return (environ.get(DAILY_BACKUP_SWITCH) or "on").strip().lower() not in {"off", "0", "no", "false"}
# The scheduled task runs pythonw.exe (no console). Console programs started
# from it would each open a window, so they are started with CREATE_NO_WINDOW.
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class RunLock:
    """Only one daily run at a time, whoever starts it (the scheduled task, a
    terminal). Two runs at once compete for the network and the CPU (two
    Chromiums on the same site) and load each other's files.

    An OS lock on one byte of LOCK_FILE, held by this process: the OS releases
    it when the process ends, even if it crashes or is killed, so a lock is
    never left behind. Who holds it goes to a separate file, because on
    Windows a locked region cannot even be read.
    """

    LOCK_OFFSET = 4096

    def __init__(self, path: Path) -> None:
        self.path = path
        self.info_path = path.with_suffix(".info")
        self.handle = None

    def acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(self.path, "a+b")  # noqa: SIM115 (kept open while the lock is held)
        try:
            handle.seek(self.LOCK_OFFSET)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            return False
        self.handle = handle
        self.info_path.write_text(f"pid {os.getpid()} since {datetime.now().astimezone():%Y-%m-%d %H:%M:%S}",
                                  encoding="utf-8")
        return True

    def holder(self) -> str:
        try:
            return self.info_path.read_text(encoding="utf-8").strip()
        except OSError:
            return "unknown"

    def release(self) -> None:
        if self.handle is None:
            return
        self.handle.seek(self.LOCK_OFFSET)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(self.handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(self.handle.fileno(), fcntl.LOCK_UN)
        self.handle.close()
        self.handle = None


def _console_python() -> str:
    """python.exe next to pythonw.exe: scrapers print to a pipe, which needs a console-mode interpreter."""
    executable = Path(sys.executable)
    if executable.name.lower() == "pythonw.exe" and (executable.parent / "python.exe").exists():
        return str(executable.parent / "python.exe")
    return sys.executable


# ------------------------------------------------------------------- scraping


@dataclass
class ScrapeOutcome:
    store: str
    path: Path
    duration: float
    error: str | None = None       # None = the scraper process exited cleanly
    stop_reason: str | None = None  # timeout / exit_code_<n>, when it did not


def _kill_tree(process: subprocess.Popen) -> None:
    # Killing only python.exe on Windows leaves Chromium running.
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True,
                       creationflags=NO_WINDOW)
    else:
        process.kill()


def scrape_store(store: str, timeout_minutes: float = SCRAPE_TIMEOUT_MINUTES,
                 directory: Path = RAW_DIRECTORY) -> ScrapeOutcome:
    """Run one store's scraper in its own process, with a time limit."""
    path = directory / f"{store}_{datetime.now(UTC):%Y%m%dT%H%M%SZ}.json"
    command = [_console_python(), "-m", SCRAPERS[store], "--output", str(path)]
    logger.info("[%s] scraping -> %s", store, path)
    started = time.monotonic()
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                               encoding="utf-8", errors="replace", env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                               creationflags=NO_WINDOW)
    outcome = ScrapeOutcome(store, path, 0.0)
    try:
        output, _ = process.communicate(timeout=timeout_minutes * 60)
    except subprocess.TimeoutExpired:
        _kill_tree(process)
        output, _ = process.communicate()
        outcome.error, outcome.stop_reason = f"timeout after {timeout_minutes:g} min", "timeout"
    else:
        if process.returncode != 0:
            outcome.error = f"scraper exited with code {process.returncode}"
            outcome.stop_reason = f"exit_code_{process.returncode}"
            if RATE_LIMIT_MARK in (output or ""):
                outcome.error += f" ({RATE_LIMIT_MARK})"
                outcome.stop_reason = RATE_LIMITED
    outcome.duration = time.monotonic() - started
    for line in (output or "").splitlines():
        logger.info("[%s]   %s", store, line)
    if outcome.error:
        logger.error("[%s] %s (%.0fs)", store, outcome.error, outcome.duration)
    else:
        logger.info("[%s] scraped in %.0fs", store, outcome.duration)
    return outcome


# ------------------------------------------------------------------- database


def database_ready(database_url: str, timeout: int = 5) -> bool:
    try:
        with psycopg.connect(database_url, connect_timeout=timeout, **connection_options(database_url)) as connection:
            connection.execute("SELECT 1")
        return True
    except psycopg.OperationalError:
        return False


def remote_database_ready(database_url: str, attempts: int = REMOTE_ATTEMPTS, pause: float = REMOTE_PAUSE_SECONDS,
                          ready: Callable[[str], bool] | None = None,
                          sleep: Callable[[float], None] = time.sleep) -> bool:
    """A managed database (Neon) answers? A few tries: it may be waking up, or the network blinked.

    Nothing to start here: Docker only runs the local database.
    """
    ready = ready or (lambda url: database_ready(url, timeout=REMOTE_CONNECT_TIMEOUT))
    for attempt in range(1, attempts + 1):
        if ready(database_url):
            return True
        logger.warning("database %s not answering (attempt %d of %d)", describe(database_url), attempt, attempts)
        if attempt < attempts:
            sleep(pause)
    logger.error("database %s unavailable after %d attempts", describe(database_url), attempts)
    return False


def _find_docker() -> tuple[str | None, str | None]:
    """(docker CLI, Docker Desktop executable), None when not found."""
    local = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "DockerDesktop"
    program_files = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Docker" / "Docker"
    cli = shutil.which("docker") or next(
        (str(p) for p in (local / "resources/bin/docker.exe", program_files / "resources/bin/docker.exe")
         if p.exists()), None)
    desktop = next((str(p) for p in (local / "Docker Desktop.exe", program_files / "Docker Desktop.exe")
                    if p.exists()), None)
    return cli, desktop


def start_container(ready: Callable[[], bool], wait_seconds: float = DATABASE_WAIT_SECONDS) -> bool:
    """Start Docker Desktop and the container if needed, until ready() (or wait_seconds pass)."""
    cli, desktop = _find_docker()
    if cli is None:
        logger.error("docker CLI not found")
        return False

    def docker_up() -> bool:
        return subprocess.run([cli, "info"], capture_output=True, timeout=30, creationflags=NO_WINDOW).returncode == 0

    if not docker_up() and desktop:
        subprocess.Popen([desktop])
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        if docker_up():
            subprocess.run([cli, "start", DB_CONTAINER], capture_output=True, timeout=60, creationflags=NO_WINDOW)
            if ready():
                return True
        time.sleep(5)
    return False


def container_running() -> bool:
    cli, _ = _find_docker()
    if cli is None:
        return False
    result = subprocess.run([cli, "inspect", "-f", "{{.State.Running}}", DB_CONTAINER], capture_output=True,
                            text=True, timeout=30, creationflags=NO_WINDOW)
    return result.returncode == 0 and result.stdout.strip() == "true"


def ensure_database(database_url: str, wait_seconds: float = DATABASE_WAIT_SECONDS) -> bool:
    """Is the local database up? If not, try to start Docker Desktop and the container."""
    if database_ready(database_url):
        return True
    logger.warning("database not answering; starting Docker Desktop and container %s", DB_CONTAINER)
    if start_container(lambda: database_ready(database_url), wait_seconds):
        logger.info("database is up")
        return True
    logger.error("database still down after %.0fs", wait_seconds)
    return False


def database_available(database_url: str, *, local: Callable[[str], bool] = ensure_database,
                       remote: Callable[[str], bool] = remote_database_ready) -> bool:
    """The local database (starting Docker if needed) or a managed one (retrying, no Docker)."""
    return local(database_url) if is_local(database_url) else remote(database_url)


# ------------------------------------------------------------------ network


def resolves(host: str) -> bool:
    """Does the host name resolve (DNS)? Nothing is sent to the store."""
    try:
        return bool(socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM))
    except OSError:  # socket.gaierror: ERR_NAME_NOT_RESOLVED in the scrapers
        return False


def wait_for_network(hosts: list[str], *, resolve: Callable[[str], bool] = resolves,
                     sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic,
                     interval: float = NETWORK_CHECK_SECONDS, needed: int = NETWORK_CHECKS_NEEDED,
                     max_wait: float = NETWORK_WAIT_SECONDS) -> bool:
    """True once at least one host resolves on `needed` checks in a row, `interval` seconds apart.

    False if that does not happen within max_wait seconds. One failing domain
    is that store's problem, not the network's: any host resolving counts.
    """
    deadline = clock() + max_wait
    in_a_row = 0
    waiting = False  # log once per outage, not every 30 s
    while True:
        if any(resolve(host) for host in hosts):
            in_a_row += 1
            if in_a_row >= needed:
                if waiting:
                    logger.info("store domains resolve again: starting")
                return True
        else:
            if not waiting or in_a_row:
                logger.warning("no store domain resolves (%s): waiting for the network", ", ".join(hosts))
            waiting, in_a_row = True, 0
        if clock() + interval > deadline:
            return False
        sleep(interval)


# ------------------------------------------------------------------ run log


@dataclass
class StoreRow:
    """One scrape_run_stores row."""
    store: str
    status: str
    file: str | None = None
    scraped_at: datetime | None = None
    is_backfill: bool = False
    stop_reason: str | None = None
    products_scraped: int | None = None
    listings_new: int | None = None
    listings_updated: int | None = None
    prices_added: int | None = None
    listings_deactivated: int | None = None
    rows_skipped: int | None = None
    duration_seconds: float | None = None
    notes: list[str] = field(default_factory=list)
    error: str | None = None


INSERT_STORE_ROW = """
INSERT INTO scrape_run_stores (run_id, store, file, scraped_at, is_backfill, status, stop_reason, products_scraped,
    listings_new, listings_updated, prices_added, listings_deactivated, rows_skipped, duration_seconds, notes, error)
VALUES (%(run_id)s, %(store)s, %(file)s, %(scraped_at)s, %(is_backfill)s, %(status)s::run_status, %(stop_reason)s,
    %(products_scraped)s, %(listings_new)s, %(listings_updated)s, %(prices_added)s, %(listings_deactivated)s,
    %(rows_skipped)s, %(duration_seconds)s, %(notes)s, %(error)s)
"""


def run_status(rows: list[StoreRow], errors: list[str]) -> str:
    """ok: everything worked. failed: no price was loaded. partial: anything in between."""
    if not errors and rows and all(row.status == "ok" for row in rows):
        return "ok"
    if not errors and not rows:
        return "ok"  # nothing to do (e.g. --skip-scrape with no pending files)
    return "partial" if any(row.prices_added for row in rows) else "failed"


def load_store(connection: psycopg.Connection, store: str, own: ScrapeOutcome | None,
               directory: Path = RAW_DIRECTORY, keep_priced_today: bool = False,
               replace_today: bool = False) -> list[StoreRow]:
    """Load this run's file of the store plus any pending older ones."""
    files = pending_files(connection, store, directory)
    rows = []
    for path in files:
        is_own = own is not None and path.resolve() == own.path.resolve()
        row = StoreRow(store, "failed", file=path.name, is_backfill=not is_own)
        started = time.monotonic()
        try:
            # Deactivate only from the newest file; load_file itself refuses when it is not complete.
            stats = load_file(connection, path, deactivate_missing=path == files[-1], allow_unfinished=True,
                              keep_priced_today=keep_priced_today, replace_today=replace_today)
        except (ScrapeError, psycopg.Error) as error:
            row.error = str(error)
            logger.error("[%s] loading %s failed: %s", store, path.name, error)
        else:
            row.status = "ok" if stats["complete"] else "partial" if stats["prices_added"] else "failed"
            row.scraped_at, row.stop_reason, row.notes = stats["scraped_at"], stats["stop_reason"], stats["notes"]
            row.products_scraped, row.rows_skipped = stats["products"], stats["skipped"]
            row.listings_new, row.listings_updated = stats["inserted"], stats["updated"]
            row.prices_added, row.listings_deactivated = stats["prices_added"], stats["deactivated"]
            logger.info("[%s] loaded %s: %s, %d products, +%d prices, %d new, %d deactivated%s", store, path.name,
                        row.status, row.products_scraped, row.prices_added, row.listings_new,
                        row.listings_deactivated, f" ({'; '.join(row.notes)})" if row.notes else "")
        row.duration_seconds = time.monotonic() - started + (own.duration if is_own else 0)
        if is_own and own.error:
            row.stop_reason = own.stop_reason
            row.error = "; ".join(filter(None, [own.error, row.error]))
            if row.status == "ok":  # the process failed after writing a complete file: still not clean
                row.status = "partial"
        rows.append(row)
    if own is not None and not any(not row.is_backfill for row in rows):
        # The scraper left no loadable file (no products, or it died at the start).
        rows.append(StoreRow(store, "failed", file=own.path.name if own.path.exists() else None,
                             stop_reason=own.stop_reason, duration_seconds=round(own.duration, 1),
                             error=own.error or "the scrape file has no products"))
        logger.error("[%s] nothing loaded from this run's scrape: %s", store, rows[-1].error)
    return rows


# ------------------------------------------------------------------------ run


def summary_line(started: datetime, status: str, rows: list[StoreRow], errors: list[str],
                 embeddings_added: int | None, log_path: Path | None, notes: list[str] | None = None) -> str:
    """One line per run for artifacts/runs/summary.log; notes go at the end (e.g. product IDs swapped)."""
    stores = " | ".join(
        f"{row.store}{' (backfill)' if row.is_backfill else ''} {row.status}"
        + (f" {row.products_scraped} prod +{row.prices_added} precios" if row.prices_added is not None else "")
        + (f" [{row.stop_reason}]" if row.status != "ok" and row.stop_reason else "")
        for row in rows
    ) or "sin tiendas cargadas"
    errors_count = len(errors) + sum(1 for row in rows if row.error)
    return (f"{started.astimezone():%Y-%m-%d %H:%M}  {status.upper():8} {stores} | "
            f"embeddings +{embeddings_added or 0} | errores {errors_count}"
            + (f" | {log_path.name}" if log_path else "")
            # nothing loaded: say why on the line itself (database down, schema not up to date)
            + (f" | {errors[0]}" if not rows and errors else "")
            + "".join(f" | {note}" for note in notes or []))


TODAY_BY_STORE = """
SELECT s.store, array_agg(s.status::text ORDER BY s.run_store_id), array_agg(coalesce(s.stop_reason, '') ORDER BY s.run_store_id)
FROM scrape_run_stores s JOIN scrape_runs r USING (run_id)
WHERE s.store = ANY(%(stores)s) AND NOT s.is_backfill
  AND r.started_at >= (date_trunc('day', now() AT TIME ZONE %(tz)s) AT TIME ZONE %(tz)s)
GROUP BY s.store
"""


def rate_limited_today(connection: psycopg.Connection,
                       stores: tuple[str, ...] = RATE_LIMIT_RETRY_STORES) -> list[str]:
    """The stores to retry now: today (Chile) their only scrape ended on 429. Reads only.

    One row, failed (429 on the first page) or partial (429 later on: the
    prices read were loaded, nothing deactivated), with stop_reason
    rate_limited: so a store is retried at most once a day (the retry adds a
    second row), never after another kind of failure, never after a clean scrape.
    """
    rows = connection.execute(TODAY_BY_STORE, {"stores": list(stores), "tz": LOCAL_TIMEZONE}).fetchall()
    return sorted(store for store, statuses, reasons in rows
                  if len(statuses) == 1 and statuses[0] in ("failed", "partial") and reasons == [RATE_LIMITED])


CLOSE_ABANDONED = """
UPDATE scrape_runs
SET status = 'failed', finished_at = now(),
    errors = errors || ARRAY['abandoned: the run stopped without closing its row (crash, shutdown or lost connection); '
                             || 'closed by the next run']
WHERE status = 'running' AND finished_at IS NULL
RETURNING run_id
"""


# A fingerprint of what the matching reads from raw_listings (src/matching/pipeline.py,
# load_listings): equal before and after a load means the load only added prices.
# One row: the hashing happens in the database, nothing per listing crosses the network.
MATCHING_INPUT = """
SELECT md5(coalesce(string_agg(concat_ws('|', raw_listing_id, store_id, is_active, raw_brand, raw_name,
                                         parsed_volume_ml, parsed_concentration, listing_url, declared_gender,
                                         embedding IS NULL), ',' ORDER BY raw_listing_id), ''))
FROM raw_listings
"""


def close_abandoned_runs(connection: psycopg.Connection) -> list[int]:
    """Close the runs left 'running': the caller holds the writer lock, so no run is in progress.

    A run whose process died (the PC shut down, run 42 on 2026-10-11) or whose
    connection to a remote database dropped never closes its row.
    """
    closed = sorted(row[0] for row in connection.execute(CLOSE_ABANDONED).fetchall())
    if closed:
        logger.warning("closed abandoned runs as failed: %s", closed)
    return closed


def run(
    connection_factory: Callable[[], psycopg.Connection | None],
    stores: list[str],
    *,
    skip_scrape: bool = False,
    scrape: Callable[[str], ScrapeOutcome] = scrape_store,
    embed: Callable[[psycopg.Connection], int] | None = None,
    match: Callable[[psycopg.Connection], dict] | None = None,
    directory: Path = RAW_DIRECTORY,
    log_path: Path | None = None,
    summary_path: Path | None = None,
    writer_name: str | None = None,
    network: Callable[[list[str]], bool] | None = None,
    backup: Callable[[int], dict] | None = None,
    schema_check: Callable[[psycopg.Connection], None] = require_current_schema,
    keep_awake_seconds: float = KEEP_AWAKE_SECONDS,
    summary_notes: list[str] | None = None,
    keep_priced_today: bool = False,
    replace_today: bool = False,
    match_only_if_changed: bool = False,
) -> str:
    """One daily run; returns its status. connection_factory returns None when the database is down.

    Order: network, database connection, writer lock, schema check. The
    schema check (schema_check) runs once the lock is held: if the database
    lacks a migration this code expects, or its record of migrations cannot
    be read, the run stops before scraping or writing anything ("failed").

    backup(run_id) backs the database up once the run row is closed, still
    holding the writer lock (main passes src/backup.py). A failed backup does
    not change the run's status; summary.log says "respaldo falló".

    network(hosts) says whether the network is up, waiting for it if needed
    (main passes wait_for_network; None: no check). Without network the run
    is "skipped" ("sin red") before touching the database: no writer lock, no
    scrape_runs row, nothing scraped, loaded or matched.

    With the database up, the run first takes the database writer lock (see
    src/db_lock.py) on its connection: if another process holds it (a run or
    a load from another copy of the repository), the run does nothing and is
    "skipped". Before each step that writes, it checks that its connection is
    alive and still holds the lock; if not, it stops there ("failed").

    While the scrapers run, the lock's connection sends SELECT 1 every
    keep_awake_seconds (KeepAwake), so a remote database that suspends idle
    computes (Neon, after 5 minutes) keeps it. If a SELECT 1 fails, the
    scrapers still finish (their files are loaded by the next run), and the
    run stops before loading, as with a lost lock ("failed").

    keep_priced_today (main passes it on every run but --replace-today) and
    replace_today: see load_file.

    match_only_if_changed (the 12:00 retry): embeddings and matching run only
    if loading changed something the matching reads (MATCHING_INPUT: a new,
    reactivated, deactivated or renamed listing, a new volume...). A retry
    that only adds prices skips them: matching reads every listing, and on Neon
    that transfer counts against the free plan's monthly 5 GB.
    """
    started = datetime.now(UTC)
    writer_name = writer_name or f"daily_run {Path.cwd()}"

    def write_summary(status: str, rows: list[StoreRow], errors: list[str], embeddings_added: int | None,
                      notes: list[str] | None = None) -> None:
        if summary_path is not None:
            summary_path.parent.mkdir(parents=True, exist_ok=True)
            with summary_path.open("a", encoding="utf-8") as summary:
                summary.write(summary_line(started, status, rows, errors, embeddings_added, log_path, notes) + "\n")

    if embed is None:
        from src.matching.embeddings import embed_listings
        # Offline: the model comes from the local cache, with no request to Hugging
        # Face; if it was never downloaded the step fails with a clear message
        # (the prices of the run are already loaded).
        embed = lambda connection: embed_listings(connection, show_progress=False, offline=True)  # noqa: E731
    if match is None:
        from src.matching.embedding_cache import EmbeddingCache
        from src.matching.pipeline import run_matching
        # the lock is checked again right before the plan is written (after ~1 min of matching);
        # vectors come from the local cache, only new or changed ones from the database
        match = lambda connection: run_matching(connection, before_write=lambda: lock.check(),  # noqa: E731
                                                embedding_cache=EmbeddingCache())

    if network is not None and not skip_scrape and stores:
        hosts = [urlsplit(STORES[store]).hostname for store in stores]
        if not network(hosts):
            reason = (f"sin red: ningún dominio de tienda resolvió {NETWORK_CHECKS_NEEDED} veces seguidas "
                      f"en {NETWORK_WAIT_SECONDS // 60} min ({', '.join(hosts)})")
            logger.error("not running: %s", reason)
            write_summary("skipped", [], [reason], None)
            return "skipped"

    connection = connection_factory()
    run_id = None
    lock = None
    abandoned: list[int] = []
    if connection is not None:
        try:
            lock = acquire_writer_lock(connection, writer_name)
        except DatabaseBusy as error:
            logger.error("not running: %s", error)
            write_summary("skipped", [], [str(error)], None)
            return "skipped"
        try:
            schema_check(connection)
        except SchemaNotUpToDate as error:
            logger.error("stopping before anything is scraped or written: %s", error)
            write_summary("failed", [], [f"schema: {error}"], None)
            return "failed"
        abandoned = close_abandoned_runs(connection)
        run_id = connection.execute("INSERT INTO scrape_runs (log_path) VALUES (%s) RETURNING run_id",
                                    (str(log_path) if log_path else None,)).fetchone()[0]
        logger.info("run %s started", run_id)
    else:
        logger.error("database unavailable: scraping only; the next run will load these files")

    awake = None
    if skip_scrape:
        outcomes = {}
    elif connection is None:
        outcomes = {store: scrape(store) for store in stores}
    else:
        with KeepAwake(connection, keep_awake_seconds) as awake:
            outcomes = {store: scrape(store) for store in stores}
        logger.info("database kept awake while scraping: %d SELECT 1%s", awake.pings,
                    f", then failed: {awake.error}" if awake.error else "")
    if connection is None:
        write_summary("failed", [], ["database unavailable: files will be loaded by the next run"], None)
        return "failed"

    rows: list[StoreRow] = []
    errors: list[str] = []
    embeddings_added = None
    pipeline_stats = None
    skip_matching = False
    try:
        if awake is not None and awake.error is not None:
            raise LockLost(f"{writer_name}: keeping the database connection awake failed after "
                           f"{awake.pings} SELECT 1 while scraping ({awake.error})")
        before = connection.execute(MATCHING_INPUT).fetchone()[0] if match_only_if_changed else None
        for store in stores:
            lock.check()
            rows += load_store(connection, store, outcomes.get(store), directory, keep_priced_today, replace_today)
        lock.check()
        for row in rows:
            connection.execute(INSERT_STORE_ROW, {**row.__dict__, "run_id": run_id,
                                                  "duration_seconds": round(row.duration_seconds or 0, 1)})
        if match_only_if_changed and connection.execute(MATCHING_INPUT).fetchone()[0] == before:
            skip_matching = True
            logger.info("embeddings and matching skipped: the load changed no listing the matching reads "
                        "(prices only)")

        if not skip_matching:
            lock.check()
            try:
                embeddings_added = embed(connection)
                logger.info("embeddings: %d listings", embeddings_added)
            except LockLost:
                raise
            except (Exception, SystemExit) as error:  # load_model raises SystemExit on a wrong model
                errors.append(f"embeddings: {error}")
                logger.exception("embeddings failed")

            lock.check()
            try:
                pipeline_stats = match(connection)
                logger.info("matching: %s", pipeline_stats.get("listing_status"))
            except LockLost:
                raise
            except Exception as error:
                errors.append(f"matching: {error}")
                logger.exception("matching failed")
        lock.check()
    except LockLost as error:
        # Nothing more is written: the run row stays without finished_at (visible in --status).
        logger.error("stopping: %s", error)
        write_summary("failed", rows, errors + [f"lock: {error}"], embeddings_added)
        return "failed"

    status = run_status(rows, errors)
    connection.execute(
        """UPDATE scrape_runs SET finished_at = now(), status = %s::run_status, embeddings_added = %s,
               pipeline_stats = %s, errors = %s WHERE run_id = %s""",
        (status, embeddings_added, Jsonb(pipeline_stats) if pipeline_stats else None, errors, run_id),
    )
    logger.info("run %s finished: %s", run_id, status)
    notes = list(summary_notes or [])
    if skip_matching:
        notes.append("sin emparejar: solo precios")
    if abandoned:
        notes.append(f"corrida {', '.join(map(str, abandoned))} abandonada: cerrada como failed")
    # 0 by construction (src/matching/pipeline.py, assign_product_ids): if it shows up, look at it
    swaps = ((pipeline_stats or {}).get("product_ids") or {}).get("swaps")
    if swaps:
        notes.append(f"product_id intercambiados {swaps}: revisar")
    if backup is not None:
        try:
            backup(run_id)
        except Exception as error:  # the prices are saved: a missing backup is a warning, not a failed run
            logger.exception("backup failed")
            notes.append(f"respaldo falló: {error}")
    write_summary(status, rows, errors, embeddings_added, notes or None)
    return status


# --------------------------------------------------------------------- status


STATUS_QUERY = """
SELECT r.run_id, r.started_at, r.finished_at, r.status::text, r.embeddings_added, r.pipeline_stats, r.errors,
       coalesce(json_agg(s ORDER BY s.store, s.scraped_at) FILTER (WHERE s.run_store_id IS NOT NULL), '[]')
FROM scrape_runs r LEFT JOIN scrape_run_stores s ON s.run_id = r.run_id
GROUP BY r.run_id ORDER BY r.run_id DESC LIMIT %s
"""


def print_status(connection: psycopg.Connection, limit: int) -> None:
    holder = lock_holder(connection)
    print(f"database writer lock: {'held by ' + holder if holder else 'free (nothing is writing now)'}")
    runs = connection.execute(STATUS_QUERY, (limit,)).fetchall()
    if not runs:
        print("No runs yet.")
    for run_id, started, finished, status, embedded, pipeline, errors, stores in runs:
        end = f"{finished.astimezone():%H:%M}" if finished else "-- (interrupted or running)"
        print(f"run {run_id}  {started.astimezone():%Y-%m-%d %H:%M} -> {end}  {status.upper()}")
        for s in stores:
            line = (f"    {s['store']:8} {s['status']:8}"
                    + (" backfill" if s["is_backfill"] else "")
                    + (f" {s['products_scraped']} products, +{s['prices_added']} prices, "
                       f"{s['listings_new']} new, {s['listings_deactivated']} deactivated"
                       if s["prices_added"] is not None else "")
                    + (f" [{s['stop_reason']}]" if s["stop_reason"] else ""))
            print(line)
            for note in s["notes"] or []:
                print(f"             note: {note}")
            if s["error"]:
                print(f"             ERROR: {s['error']}")
        if pipeline:
            print(f"    embeddings +{embedded or 0} | matching: {pipeline.get('listing_status')}")
        for error in errors or []:
            print(f"    ERROR: {error}")


# ----------------------------------------------------------------------- main


def configure_logging(log_path: Path) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    handlers: list[logging.Handler] = [logging.FileHandler(log_path, encoding="utf-8")]
    if sys.stdout is not None:  # None under pythonw.exe (the scheduled task)
        handlers.append(logging.StreamHandler(sys.stdout))
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    for handler in handlers:
        handler.setFormatter(formatter)
        root.addHandler(handler)


def main() -> None:
    # DATABASE_URL (and any other setting) from ./.env: prod's points to the managed database
    load_env_file()
    parser = argparse.ArgumentParser(description="Daily scrape, load, embed and match")
    parser.add_argument("--stores", default=",".join(SCRAPERS),
                        help=f"comma-separated stores (default: {','.join(SCRAPERS)})")
    parser.add_argument("--skip-scrape", action="store_true", help="only load pending files, embed and match")
    parser.add_argument("--timeout", type=float, default=SCRAPE_TIMEOUT_MINUTES,
                        help="minutes before a scraper is killed")
    parser.add_argument("--status", nargs="?", const=10, type=int, metavar="N", help="show the last N runs")
    parser.add_argument("--retry-rate-limited", action="store_true",
                        help=f"only {', '.join(RATE_LIMIT_RETRY_STORES)}, if its only scrape today got 429 "
                             "(the 12:00 task); otherwise do nothing")
    parser.add_argument("--replace-today", action="store_true",
                        help="the new prices replace today's, to correct a bad reading "
                             "(default: listings with a price today stay as they were)")
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL", DEFAULT_DATABASE_URL))
    args = parser.parse_args()

    if args.status is not None:
        with psycopg.connect(args.database_url, **connection_options(args.database_url)) as connection:
            print_status(connection, args.status)
        return

    stores = [store.strip() for store in args.stores.split(",") if store.strip()]
    unknown = [store for store in stores if store not in SCRAPERS or store not in STORES]
    if unknown:
        parser.error(f"unknown stores: {', '.join(unknown)}")
    if args.replace_today and (args.skip_scrape or args.retry_rate_limited):
        parser.error("--replace-today corrects with a new scrape: no --skip-scrape or --retry-rate-limited")
    summary_notes = ["reemplaza los precios de hoy"] if args.replace_today else None
    if args.retry_rate_limited:
        if args.skip_scrape or args.stores != ",".join(SCRAPERS):
            parser.error("--retry-rate-limited picks its own stores: no --stores or --skip-scrape")
        # Read only, before any lock or log: on most days there is nothing to do.
        try:
            with psycopg.connect(args.database_url, connect_timeout=REMOTE_CONNECT_TIMEOUT,
                                 **connection_options(args.database_url)) as connection:
                stores = rate_limited_today(connection)
        except psycopg.OperationalError:
            stores = []  # database down: nothing is retried (the next 09:00 run shows the problem)
        if not stores:
            sys.exit(0)
        summary_notes = [f"reintento tras 429: {', '.join(stores)}"]

    lock = RunLock(RUNS_DIRECTORY / "daily_run.lock")
    if not lock.acquire():
        # Another run is in progress: do nothing (no scrape, no database), leave a trace.
        line = (f"{datetime.now().astimezone():%Y-%m-%d %H:%M}  SKIPPED  another daily run is in progress "
                f"({lock.holder()})")
        with (RUNS_DIRECTORY / "summary.log").open("a", encoding="utf-8") as summary:
            summary.write(line + "\n")
        if sys.stderr is not None:
            print(line, file=sys.stderr)
        sys.exit(3)

    # Before anything imports huggingface_hub: the embedding model is read from disk.
    os.environ["HF_HUB_OFFLINE"] = "1"
    log_path = RUNS_DIRECTORY / f"run_{datetime.now(UTC):%Y%m%dT%H%M%SZ}.log"
    configure_logging(log_path)
    logger.info("daily run: stores=%s skip_scrape=%s database=%s log=%s", stores, args.skip_scrape,
                describe(args.database_url), log_path)

    opened: list[psycopg.Connection] = []

    def connect() -> psycopg.Connection | None:
        if not database_available(args.database_url):
            return None
        opened.append(writer_connection(args.database_url, autocommit=True))  # each step commits on its own
        return opened[-1]

    def backup(run_id: int) -> dict:
        cli, _ = _find_docker()
        if cli is None:
            raise BackupFailed("docker CLI not found")
        if is_local(args.database_url):
            database = conninfo_to_dict(args.database_url).get("dbname") or "beautymatch"
        else:
            # the container is only pg_dump's client here: start it if the run did not need it
            if not container_running() and not start_container(container_running):
                raise BackupFailed(f"container {DB_CONTAINER} (pg_dump client) could not be started")
            database = args.database_url
        # without the embedding columns (src/backup.py): they are most of the transfer of a backup
        return backup_database(run_id, docker=cli, container=DB_CONTAINER, database=database,
                               tables=export_tables_from(args.database_url))

    # The retry adds Beauty Perfumes' prices to a day the 09:00 run already backed up:
    # no backup of its own, and no matching unless the load changed a listing.
    retry = args.retry_rate_limited
    backup_on = daily_backup_enabled()
    if not retry and not backup_on:
        summary_notes = [*(summary_notes or []), f"respaldo omitido ({DAILY_BACKUP_SWITCH}=off)"]
        logger.info("backup skipped: %s=off", DAILY_BACKUP_SWITCH)
    try:
        status = run(connect, stores, skip_scrape=args.skip_scrape, network=wait_for_network,
                     backup=None if retry or not backup_on else backup,
                     scrape=lambda store: scrape_store(store, args.timeout), log_path=log_path,
                     summary_path=RUNS_DIRECTORY / "summary.log", summary_notes=summary_notes,
                     keep_priced_today=not args.replace_today, replace_today=args.replace_today,
                     match_only_if_changed=retry)
    except Exception:
        # The run row stays 'running' without finished_at: visible in --status.
        logger.exception("daily run crashed")
        sys.exit(2)
    finally:
        for connection in opened:
            connection.close()  # also releases the database writer lock
        lock.release()
    sys.exit(0 if status == "ok" else 3 if status == "skipped" else 1)


if __name__ == "__main__":
    main()
