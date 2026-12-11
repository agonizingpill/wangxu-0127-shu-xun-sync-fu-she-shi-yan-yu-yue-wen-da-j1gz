"""Full Duty Inspection replay: coverage, 100-order SLA, late withdrawal retry, artifacts."""
from __future__ import annotations

import json
import tempfile
from pathlib import Path

from runtime import dispatch, storage
from domain.seed import seed as seed_domain
from domain import duty_inspection as duty


def prepare(database):
    with storage.transaction(database) as conn:
        seed_domain(conn)
        duty.seed_scenario(conn)
    return database


def _counts(database):
    conn = storage.connect(database)
    try:
        return {
            "total_orders": int(conn.execute("SELECT COUNT(*) AS n FROM duty_inspection_orders").fetchone()["n"]),
            "total_items": int(conn.execute("SELECT COUNT(*) AS n FROM duty_inspection_items").fetchone()["n"]),
        }
    finally:
        conn.close()


def run(database=None, out_dir="artifacts"):
    temporary = None
    if database is None:
        temporary = tempfile.TemporaryDirectory(prefix="duty-replay-")
        database = str(Path(temporary.name) / "duty-inspection.sqlite3")
    prepare(database)

    # 1) Pure 3200-shift coverage contract over the canonical 64-group roster.
    coverage = duty.coverage_report(shifts=duty.COVERAGE_SHIFTS)

    # 2) Performance SLA on a fully seeded 64 groups × 8 revisions store.
    conn = storage.connect(database)
    try:
        benchmark = duty.benchmark_open(conn, duty.PERF_ITERATIONS, duty.PERF_THRESHOLD_MS)
        conn.commit()
    finally:
        conn.close()

    shift_no = "DUTY-REPLAY-20261211"
    body = {"shift_no": shift_no, "seed": "duty-replay-acceptance"}

    # 3) First issue through the same dispatch/HTTP command path.
    first = dispatch.invoke(
        "open-duty-inspection", body, "operator", database,
        request_key="duty-replay-issue-key",
    )

    # 4) Same Idempotency-Key retry returns the stored first sheet.
    same_key = dispatch.invoke(
        "open-duty-inspection", body, "operator", database,
        request_key="duty-replay-issue-key",
    )
    same_key_replays_original = (
        same_key["order_ref"] == first["order_ref"]
        and same_key["shift_no"] == first["shift_no"]
        and same_key["selected_team_refs"] == first["selected_team_refs"]
        and same_key["document_markdown"] == first["document_markdown"]
    )

    # 5) Late regulation withdrawal record(s) arrive after the sheet is issued.
    #    A cross-station pair touches two policies; withdraw exactly the policy
    #    chains represented by the original snapshot.
    policy_refs = sorted({item["policy_ref"] for item in first["items"]})
    withdrawals = []
    for policy_ref in policy_refs:
        policy = dispatch.invoke("inspect-policy", {"ref": policy_ref}, "admin", database)
        withdrawn = dispatch.invoke(
            "withdraw-policy",
            {
                "ref": policy_ref,
                "expected_revision": policy["revision"],
                "reason": "抽查单签发后收到规程撤回的晚到记录",
            },
            "admin",
            database,
        )
        withdrawals.append(withdrawn)

    # 6) Retry by the original shift number without an idempotency key.
    retry = dispatch.invoke(
        "retry-duty-inspection", {"shift_no": shift_no}, "operator", database,
    )
    inspected = dispatch.invoke(
        "inspect-duty-inspection", {"shift_no": shift_no}, "viewer", database,
    )

    conn = storage.connect(database)
    try:
        order_count = int(conn.execute(
            "SELECT COUNT(*) AS n FROM duty_inspection_orders WHERE shift_no=?", (shift_no,)
        ).fetchone()["n"])
        item_count = int(conn.execute(
            "SELECT COUNT(*) AS n FROM duty_inspection_items WHERE shift_no=?", (shift_no,)
        ).fetchone()["n"])
        duplicate_dispatch_events = int(conn.execute(
            "SELECT COUNT(*) AS n FROM service_events WHERE operation='open-duty-inspection' AND role='operator'"
        ).fetchone()["n"])
    finally:
        conn.close()

    persistence = _counts(database)
    persistence.update({
        "replay_shift_orders": order_count,
        "replay_shift_items": item_count,
        "open_command_events": duplicate_dispatch_events,
    })

    output = Path(out_dir)
    output.mkdir(parents=True, exist_ok=True)
    markdown_path = output / "抽查单.md"
    json_path = output / "duty-inspection.json"
    markdown_path.write_text(retry["document_markdown"], encoding="utf-8")
    json_path.write_text(
        json.dumps(retry, ensure_ascii=False, indent=2, sort_keys=True),
        encoding="utf-8",
    )

    selected_after_retry = retry["selected_team_refs"]
    original_selected = first["selected_team_refs"]
    all_exempt = bool(retry["all_exempt"]) and retry["exempt_count"] == 2
    no_replacement = selected_after_retry == original_selected and item_count == 2

    checks = {
        "coverage_pass": bool(coverage["pass"]),
        "coverage_each_count": coverage["counts_by_ref"][original_selected[0]] if original_selected else None,
        "performance_pass": bool(benchmark["pass"]),
        "performance_passed": benchmark["passed_within_threshold"],
        "performance_required": benchmark["required_passed"],
        "same_key_replays_original": same_key_replays_original,
        "natural_retry_same_order": retry["order_ref"] == first["order_ref"],
        "original_names_preserved": no_replacement,
        "both_groups_marked_exempt": all_exempt,
        "no_duplicate_order": order_count == 1,
        "no_duplicate_items": item_count == 2,
    }
    report = {
        "scenario": "两座站各32组、每组8版授权；3200班均衡；100单SLA；晚到规程撤回按原班号免查重试",
        "database": database,
        "coverage": {
            key: coverage[key] for key in (
                "shifts", "group_count", "min_count", "max_count", "expected_count_each",
                "within_contract", "pass", "route_counts",
            )
        },
        "benchmark": benchmark,
        "first_order": {
            key: first[key] for key in (
                "order_ref", "shift_no", "draw_sequence", "route", "selected_team_refs",
                "same_station", "issued_at",
            )
        },
        "same_key_retry": {
            "order_ref": same_key["order_ref"],
            "replayed": same_key["replayed"],
            "same_original": same_key_replays_original,
        },
        "policy_withdrawals": withdrawals,
        "retry": {
            key: retry[key] for key in (
                "order_ref", "shift_no", "status", "replayed", "retry_count",
                "selected_team_refs", "due_count", "exempt_count", "all_exempt",
                "items",
            )
        },
        "inspect_live": [
            {
                "team_ref": item["team_ref"],
                "persisted_status": item["status"],
                "live_status": item.get("live_status"),
                "live_code": item.get("live_code"),
            }
            for item in inspected["items"]
        ],
        "persistence": persistence,
        "checks": checks,
        "pass": all(checks.values()),
        "artifacts": {
            "markdown": str(markdown_path.resolve()),
            "json": str(json_path.resolve()),
        },
        "conclusion": (
            "均衡配对使3200班中64组各入选100次（区间60–140）；100张新单至少95张≤2ms；"
            "晚到规程撤回后按原班号重试仍查回首发两组，失去资格的组标为免查；"
            "两组均免查时保留原名、不另找人顶上。"
        ),
    }

    if temporary is not None:
        temporary.cleanup()
    return report
