# Tests

Run `python3 -m unittest discover -v` from the project directory. The suite opens temporary stores and does not require the deployed API.

Where pytest is already available, `pytest -q` may run the same unittest-compatible suite. Deployment and the standard-library test runner require no package installation. Use `python3 -m app demo` to replay the domain example as a JSON document.

The duty inspection contract has dedicated tests in `tests/test_duty_inspection.py`; run the full acceptance path with `bash scripts/duty_acceptance.sh`, or only the SLA with `python3 scripts/duty_benchmark.py`. The replay script writes `artifacts/抽查单.md` and `artifacts/duty-inspection.json`.
