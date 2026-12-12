#!/usr/bin/env python3
"""Start (or stop) a throw-away local PostgreSQL for development.

Production uses a normal PostgreSQL server (or the one in docker-compose); this
helper only exists so the app can run on a machine without a database server
installed. It uses the binaries shipped with the ``pgserver`` pip package.

    python3 scripts/dev_db.py start     # starts and prints the DATABASE_URL
    python3 scripts/dev_db.py stop
"""
from __future__ import annotations

import pathlib
import subprocess
import sys

BASE = pathlib.Path(__file__).resolve().parent.parent
DATA = BASE / "data" / "pgdata"
LOG = BASE / "data" / "logs" / "pg.log"
PORT = 5433


def bin_path(name: str) -> str:
    try:
        import pgserver

        return str(pathlib.Path(pgserver.__file__).parent / "pginstall" / "bin" / name)
    except Exception:
        return name


def start() -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    if not (DATA / "PG_VERSION").exists():
        subprocess.run([bin_path("initdb"), "-D", str(DATA), "-U", "postgres", "-A", "trust"], check=True)
    options = f"-k {DATA} -c listen_addresses=127.0.0.1 -p {PORT}"
    subprocess.run([bin_path("pg_ctl"), "-D", str(DATA), "-l", str(LOG), "-o", options, "start"], check=False)
    subprocess.run(
        [bin_path("psql"), f"postgresql://postgres:@/postgres?host={DATA}&port={PORT}", "-c", "CREATE DATABASE marsad;"],
        check=False,
        capture_output=True,
    )
    print(f"postgresql+psycopg2://postgres@/marsad?host={DATA}&port={PORT}")


def stop() -> None:
    subprocess.run([bin_path("pg_ctl"), "-D", str(DATA), "stop"], check=False)


if __name__ == "__main__":
    action = sys.argv[1] if len(sys.argv) > 1 else "start"
    if action == "stop":
        stop()
    else:
        start()
