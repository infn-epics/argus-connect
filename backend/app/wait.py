"""Wait for the database (`python -m app.wait`), before what cannot do without it and would not try again by itself.

At the first installation PostgreSQL starts together with this program; and where network policies are in force, a new
pod may be refused for its first seconds, until the cluster has learned of it."""
from __future__ import annotations

import logging
import sys
import time

from sqlalchemy.exc import OperationalError

from app.db import engine

log = logging.getLogger("connect.wait")


def for_database(seconds: float = 120) -> None:
    """Returns when it answers, or raises the last error."""
    end = time.monotonic() + seconds
    while True:
        try:
            with engine.connect():
                return
        except OperationalError as e:
            if time.monotonic() >= end:
                raise
            log.warning("waiting for the database", extra={"error": str(e.orig).strip().splitlines()[0]})
            time.sleep(2)


if __name__ == "__main__":
    from app import logs
    logs.install()
    try:
        for_database()
    except OperationalError as e:
        log.error("the database does not answer", extra={"error": str(e.orig).strip()})
        sys.exit(1)
