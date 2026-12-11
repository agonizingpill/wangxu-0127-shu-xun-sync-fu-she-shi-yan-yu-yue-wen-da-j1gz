#!/usr/bin/env python3
"""Duty inspection SLA: 64 groups × 8 authorization versions, 100 new sheets.

Acceptance line from the task: at least 95 of 100 new inspection orders must
open within 2 milliseconds.

Usage:
    python3 scripts/duty_benchmark.py
    python3 scripts/duty_benchmark.py --database data/service.sqlite3
"""
import argparse
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from runtime import storage  # noqa: E402
from domain.seed import seed as seed_domain  # noqa: E402
from domain import duty_inspection as duty  # noqa: E402


def prepare(database):
    with storage.transaction(database) as conn:
        seed_domain(conn)
        duty.seed_scenario(conn)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", help="SQLite path; default uses a temporary seeded database")
    parser.add_argument("--iterations", type=int, default=duty.PERF_ITERATIONS)
    parser.add_argument("--threshold-ms", type=float, default=duty.PERF_THRESHOLD_MS)
    args = parser.parse_args()

    temporary = None
    if args.database:
        database = args.database
        prepare(database)
    else:
        temporary = tempfile.TemporaryDirectory(prefix="duty-bench-")
        database = str(Path(temporary.name) / "duty.sqlite3")
        prepare(database)

    conn = storage.connect(database)
    try:
        report = duty.benchmark_open(conn, args.iterations, args.threshold_ms)
        conn.commit()
    finally:
        conn.close()

    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    if temporary is not None:
        temporary.cleanup()
    return 0 if report["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
