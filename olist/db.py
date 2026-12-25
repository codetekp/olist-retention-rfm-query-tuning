"""Database connection helpers: psycopg for COPY/EXPLAIN, SQLAlchemy 2.0 for pandas."""
from __future__ import annotations

import time
from functools import lru_cache

import psycopg
from sqlalchemy import Engine, create_engine

from olist.config import SETTINGS


def connect(autocommit: bool = False) -> psycopg.Connection:
    """Open a raw psycopg 3 connection (used for COPY, EXPLAIN and DDL)."""
    return psycopg.connect(SETTINGS.conninfo, autocommit=autocommit)


@lru_cache(maxsize=1)
def get_engine() -> Engine:
    """Shared SQLAlchemy 2.0 engine (psycopg 3 driver) for pandas reads."""
    return create_engine(SETTINGS.sqlalchemy_url, pool_pre_ping=True, future=True)


def wait_for_db(timeout_s: float = 60.0) -> None:
    """Block until PostgreSQL accepts connections or raise after timeout_s."""
    deadline = time.monotonic() + timeout_s
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            with connect(autocommit=True) as conn:
                conn.execute("SELECT 1")
            return
        except psycopg.OperationalError as exc:  # server not up yet
            last_error = exc
            time.sleep(1.0)
    raise RuntimeError(
        f"PostgreSQL not reachable at {SETTINGS.host}:{SETTINGS.port} after {timeout_s:.0f}s. "
        "Start it with `docker compose up -d --wait`."
    ) from last_error


def server_version() -> str:
    with connect(autocommit=True) as conn:
        return conn.execute("SHOW server_version").fetchone()[0]
