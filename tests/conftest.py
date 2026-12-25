"""Shared fixtures: one autocommit psycopg connection to the loaded database."""
from __future__ import annotations

import psycopg
import pytest

from olist.analytics import ensure_views
from olist.db import connect, get_engine


@pytest.fixture(scope="session")
def conn():
    try:
        connection = connect(autocommit=True)
    except psycopg.OperationalError as exc:
        pytest.exit(f"PostgreSQL is not reachable ({exc}). Run `docker compose up -d --wait` first.",
                    returncode=2)
    loaded = connection.execute(
        "SELECT to_regclass('public.orders') IS NOT NULL AND EXISTS (SELECT 1 FROM orders)").fetchone()[0]
    if not loaded:
        pytest.exit("Olist tables are empty. Run `python -m etl.load_data --synthetic` first.", returncode=2)
    ensure_views(get_engine())
    yield connection
    connection.close()


@pytest.fixture()
def tx():
    """A NON-autocommit connection that is always rolled back (for write/DDL probes)."""
    connection = connect(autocommit=False)
    try:
        yield connection
    finally:
        connection.rollback()
        connection.close()
