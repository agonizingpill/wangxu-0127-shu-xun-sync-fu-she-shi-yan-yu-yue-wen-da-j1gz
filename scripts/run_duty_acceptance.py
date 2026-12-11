#!/usr/bin/env python3
"""Replay the complete duty inspection narrative and write the inspection sheet."""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from domain.duty_replay import run  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", help="Reuse an existing SQLite database; default uses a temp store")
    parser.add_argument("--out-dir", default="artifacts", help="Directory for 抽查单.md and duty-inspection.json")
    args = parser.parse_args()

    report = run(args.database, args.out_dir)
    summary = {
        "pass": report["pass"],
        "checks": report["checks"],
        "coverage": report["coverage"],
        "benchmark": {
            key: report["benchmark"][key]
            for key in ("iterations", "threshold_ms", "passed_within_threshold",
                        "required_passed", "p95_ms", "max_ms", "pass")
        },
        "order_ref": report["retry"]["order_ref"],
        "shift_no": report["retry"]["shift_no"],
        "selected_team_refs": report["retry"]["selected_team_refs"],
        "exempt_count": report["retry"]["exempt_count"],
        "artifacts": report["artifacts"],
        "conclusion": report["conclusion"],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if report["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
