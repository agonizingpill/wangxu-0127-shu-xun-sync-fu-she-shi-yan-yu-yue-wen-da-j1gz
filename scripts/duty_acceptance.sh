#!/usr/bin/env bash
# Duty inspection acceptance: contract tests + 3200-shift coverage + 100-order SLA + replay.
set -euo pipefail
cd "$(dirname "$0")/.."

echo "== 1/4 duty inspection contract tests =="
python3 -m pytest -q tests/test_duty_inspection.py

echo "== 2/4 full suite regression =="
python3 -m unittest discover -s tests

echo "== 3/4 performance benchmark (100 orders, at least 95 <= 2ms) =="
python3 scripts/duty_benchmark.py

echo "== 4/4 end-to-end withdrawal retry replay and artifacts =="
python3 scripts/run_duty_acceptance.py --out-dir artifacts

echo "ALL DUTY ACCEPTANCE CHECKS PASSED"
