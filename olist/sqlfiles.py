"""Load SQL files that contain several named statements.

A file is split on header lines of the form::

    -- name: monthly_revenue_growth

Everything up to the next header belongs to that name. Text before the first
header (file-level comments) is ignored. Blocks whose name starts with
``create_`` are DDL (views) that must run before the query blocks.
"""
from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

from olist.config import SQL_DIR

_HEADER = re.compile(r"^--\s*name:\s*([A-Za-z0-9_]+)\s*$", re.MULTILINE)


@lru_cache(maxsize=None)
def load_named_queries(filename: str) -> dict[str, str]:
    path = Path(filename) if Path(filename).is_absolute() else SQL_DIR / filename
    text = path.read_text(encoding="utf-8")
    matches = list(_HEADER.finditer(text))
    if not matches:
        raise ValueError(f"{path.name}: no '-- name: <query>' headers found")
    queries: dict[str, str] = {}
    for i, match in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        body = text[match.end():end].strip()
        body = body.rstrip(";").strip()
        if match.group(1) in queries:
            raise ValueError(f"{path.name}: duplicate query name {match.group(1)!r}")
        queries[match.group(1)] = body
    return queries


def read_sql(filename: str) -> str:
    return (SQL_DIR / filename).read_text(encoding="utf-8")
