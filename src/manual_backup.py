"""A backup by hand, the same way the daily run makes its own (src/backup.py), before a migration or a risky change.

    python -m src.manual_backup --label pre-migracion-009

The database is DATABASE_URL, read from ./.env like the daily run (in C:\\BeautyMatch\\prod it is Neon's direct
URL; it is never printed). The container bm-pg is only pg_dump's client for a managed database, and it is
started if needed. The writer lock is taken first, so nothing writes between the dump and the tables zip;
if another process holds it (a daily run, a load), nothing is done and the holder is shown.

The files go to ~/bm-backups (BM_BACKUP_DIR) as beautymatch_<date>_<time>_<label>.dump + .tables.zip.
They are not daily backups: the rotation of the last 14 never deletes them. Restore one into a new local
database to check it: python -m src.restore_backup <file.dump> --into beautymatch_check
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from datetime import datetime
from pathlib import Path

from psycopg.conninfo import conninfo_to_dict

from src.backup import BACKUP_DIRECTORY, BackupFailed, backup_database, export_tables_from, manual_name
from src.daily_run import DB_CONTAINER, _find_docker, container_running, start_container
from src.db_config import describe, is_local, load_env_file
from src.db_lock import DatabaseBusy, PooledConnection, acquire_writer_lock, writer_connection
from src.loader.raw_listings import DEFAULT_DATABASE_URL


def main(argv: list[str] | None = None) -> int:
    load_env_file()
    parser = argparse.ArgumentParser(description="Back the database up by hand (same method as the daily run)")
    parser.add_argument("--label", required=True,
                        help="why, in lowercase letters, digits and dashes, e.g. pre-migracion-009")
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL", DEFAULT_DATABASE_URL))
    parser.add_argument("--dir", type=Path, default=BACKUP_DIRECTORY, help=f"where to save it (default {BACKUP_DIRECTORY})")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    now = datetime.now().astimezone()
    try:
        name = manual_name(args.label, now)
    except ValueError as error:
        parser.error(str(error))

    cli, _ = _find_docker()
    if cli is None:
        print("docker CLI not found: Docker Desktop is needed (its container runs pg_dump)", file=sys.stderr)
        return 1
    if is_local(args.database_url):
        database = conninfo_to_dict(args.database_url).get("dbname") or "beautymatch"
    else:
        database = args.database_url
    if not container_running() and not start_container(container_running):
        print(f"container {DB_CONTAINER} could not be started (it is pg_dump's client)", file=sys.stderr)
        return 1

    print(f"backup of {describe(args.database_url)} -> {args.dir / name}")
    try:
        with writer_connection(args.database_url, autocommit=True) as connection:
            acquire_writer_lock(connection, f"manual_backup {Path.cwd()}")
            report = backup_database(0, docker=cli, container=DB_CONTAINER, database=database,
                                     directory=args.dir, name=name, now=lambda: now,
                                     tables=export_tables_from(args.database_url))
    except DatabaseBusy as error:
        print(f"nothing done: {error}", file=sys.stderr)
        return 3
    except (BackupFailed, PooledConnection) as error:
        print(f"backup failed: {error}", file=sys.stderr)
        return 1

    print(f"ok: {report['file']}")
    if "tables_file" in report:
        rows = ", ".join(f"{table} {count}" for table, count in report["table_rows"].items())
        print(f"    {report['tables_file']} ({rows})")
    print(f"    {report['bytes'] / 1e6:.1f} MB, {report['entries']} entries")
    return 0


if __name__ == "__main__":
    sys.exit(main())
