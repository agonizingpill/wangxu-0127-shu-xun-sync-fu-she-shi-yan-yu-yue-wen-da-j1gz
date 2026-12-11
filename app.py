"""Run the service, inspect or invoke its commands, and replay the seeded demonstration."""
import argparse
from importlib import import_module
import json
import logging
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from runtime import auth, dispatch, gateway, services, storage, web
from runtime.errors import BusinessError


def parser():
    root = argparse.ArgumentParser(description=__doc__)
    root.add_argument("--database", help="Override the SQLite file for this invocation")
    commands = root.add_subparsers(dest="action", required=True)
    seed_parser = commands.add_parser("seed", help="Install demo records without resetting existing state")
    seed_parser.add_argument(
        "--duty-roster",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Also install the two-station 64-group × 8-version duty roster (default: enabled)",
    )
    commands.add_parser("demo", help="Replay the business example in a temporary database")
    commands.add_parser("api", help="Serve the authenticated HTTP API")
    commands.add_parser("gateway", help="Forward HTTP traffic to the API container")
    call = commands.add_parser("call", help="Invoke a business command on the local database")
    call.add_argument("command")
    call.add_argument("--body", default="{}")
    call.add_argument("--role", choices=auth.ROLES, default="viewer")
    call.add_argument("--request-key")
    ls = commands.add_parser("commands", help="List operations for a role")
    ls.add_argument("--role", choices=auth.ROLES, default="viewer")
    duty_seed = commands.add_parser("duty-seed", help="Seed the two-station duty inspection roster")
    duty_seed.set_defaults(duty_action="seed")
    duty_coverage = commands.add_parser("duty-coverage", help="Simulate 3200 shifts and check each group's count range")
    duty_coverage.add_argument("--shifts", type=int, default=3200)
    duty_coverage.add_argument("--seed", default="duty-roster-20261211")
    duty_bench = commands.add_parser("duty-bench", help="Time 100 new duty inspection orders")
    duty_bench.add_argument("--iterations", type=int, default=100)
    duty_bench.add_argument("--threshold-ms", type=float, default=2.0)
    duty_replay = commands.add_parser("duty-replay", help="Replay duty sampling, withdrawal retry and performance checks")
    duty_replay.add_argument("--out-dir", default="artifacts", help="Directory for 抽查单.md and duty-inspection.json")
    for name, help_text in (("monitor", "Run a background operation"), ("health", "Check a background process")):
        runner = commands.add_parser(name, help=help_text)
        runner.add_argument("service", choices=services.JOBS)
    return root


def seed(path, with_duty_roster=False):
    module = import_module("domain.seed")
    from domain import duty_inspection
    with storage.transaction(path) as conn:
        result = module.seed(conn)
        duty_result = duty_inspection.seed_scenario(conn) if with_duty_roster else None
    outcome = {"status": "seeded", "result": result}
    if duty_result is not None:
        outcome["duty_roster"] = duty_result
    return outcome


def demo():
    module = import_module("domain.seed")
    with TemporaryDirectory(prefix="service-replay-") as directory:
        path = Path(directory) / "scenario.sqlite3"
        seed(path)
        with storage.transaction(path) as conn:
            return module.demo(conn)


def main(argv=None):
    args = parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO)
    try:
        if args.action == "call":
            outcome = dispatch.invoke(args.command, json.loads(args.body), args.role, args.database, args.request_key)
        elif args.action == "commands":
            outcome = {"commands": dispatch.list_for(args.role)}
        elif args.action == "seed":
            outcome = seed(args.database, args.duty_roster)
        elif args.action == "duty-seed":
            outcome = seed(args.database, True)
        elif args.action == "duty-coverage":
            from domain import duty_inspection
            outcome = duty_inspection.coverage_report(
                shifts=args.shifts, seed=args.seed,
            )
            print(dispatch.canonical(outcome))
            return 0 if outcome["pass"] else 4
        elif args.action == "duty-bench":
            from domain.seed import seed as seed_domain
            from domain import duty_inspection
            with storage.transaction(args.database) as conn:
                seed_domain(conn)
                duty_inspection.seed_scenario(conn)
            conn = storage.connect(args.database)
            try:
                outcome = duty_inspection.benchmark_open(
                    conn, args.iterations, args.threshold_ms,
                )
            finally:
                conn.close()
            print(dispatch.canonical(outcome))
            return 0 if outcome["pass"] else 4
        elif args.action == "duty-replay":
            from domain.duty_replay import run as run_duty_replay
            outcome = run_duty_replay(args.database, args.out_dir)
        elif args.action == "demo":
            outcome = demo()
        elif args.action == "health":
            return 0 if services.healthy(args.service) else 1
        elif args.action == "monitor":
            services.monitor(args.service)
            return 0
        elif args.action == "api":
            seed(args.database, True)
            web.serve()
            return 0
        else:
            gateway.serve()
            return 0
        print(dispatch.canonical(outcome))
        return 0
    except (BusinessError, ValueError) as error:
        result = error.payload() if isinstance(error, BusinessError) else {"error": "invalid_input", "detail": str(error)}
        print(dispatch.canonical(result), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
