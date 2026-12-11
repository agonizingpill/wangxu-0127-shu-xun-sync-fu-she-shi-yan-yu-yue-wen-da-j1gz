"""Acceptance contract for the two-station duty inspection sampler."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from domain import duty_inspection as duty
from domain import policies
from domain.seed import seed as seed_domain
from runtime import dispatch, storage
from runtime.errors import BusinessError
from tests.support import BusinessCase


class DutyRosterSeedTests(BusinessCase):
    kind = "teams"

    def setUp(self):
        super().setUp()
        self.report = duty.seed_scenario(self.conn)

    def test_two_stations_have_32_groups_each_with_eight_authorization_versions(self):
        self.assertEqual(self.report["group_count"], 64)
        self.assertEqual(self.report["groups_per_station"], 32)
        self.assertEqual(self.report["authorization_versions_per_group"], 8)
        self.assertEqual(self.report["authorization_revision_rows"], 64 * 8)
        self.assertEqual(self.report["roster_row_count"], 64)

        station_counts = dict(self.conn.execute(
            "SELECT station_ref, COUNT(*) FROM duty_roster_groups GROUP BY station_ref"
        ).fetchall())
        self.assertEqual(station_counts, {
            "beam-duty-a": 32,
            "beam-duty-b": 32,
        })
        version_counts = dict(self.conn.execute(
            """
            SELECT t.ref, COUNT(*) AS n
              FROM teams_revisions AS t
             WHERE t.ref LIKE 'team-duty-%'
             GROUP BY t.ref
            """
        ).fetchall())
        self.assertEqual(len(version_counts), 64)
        self.assertTrue(all(count == 8 for count in version_counts.values()))

        roster = duty.list_roster(self.conn, {"limit": 100}, "viewer")
        self.assertEqual(roster["roster_size"], 64)
        self.assertEqual(roster["returned"], 64)
        self.assertTrue(all(group["eligible_now"] for group in roster["entries"]))
        self.assertEqual({station["approved_groups"] for station in roster["stations"]}, {32})


class CoverageContractTests(unittest.TestCase):
    def test_3200_balanced_shifts_keep_every_group_in_60_to_140(self):
        report = duty.coverage_report(shifts=3200, seed="acceptance-seed")
        self.assertEqual(report["group_count"], 64)
        self.assertEqual(report["shifts"], 3200)
        self.assertEqual(report["total_selections"], 6400)
        self.assertEqual(report["min_count"], 100)
        self.assertEqual(report["max_count"], 100)
        self.assertTrue(report["within_contract"])
        self.assertTrue(report["pass"])
        for item in report["counts"]:
            self.assertGreaterEqual(item["count"], 60)
            self.assertLessEqual(item["count"], 140)

    def test_each_pair_is_distinct_and_route_kinds_both_occur(self):
        sampler = duty.DutySampler(seed="route-seed")
        route_counts = {"same_station_trip": 0, "split_stations": 0}
        for _ in range(3200):
            pair = sampler.draw()
            refs = [group["team_ref"] for group in pair]
            self.assertEqual(len(set(refs)), 2)
            route = duty.route_for_pair(pair)
            route_counts[route["kind"]] += 1
            if route["same_station"]:
                self.assertEqual(route["trip_count"], 1)
            else:
                self.assertEqual(route["trip_count"], 2)
        self.assertEqual(sampler.counts and min(sampler.counts.values()), 100)
        self.assertEqual(max(sampler.counts.values()), 100)
        self.assertGreater(route_counts["same_station_trip"], 0)
        self.assertGreater(route_counts["split_stations"], 0)

    def test_uniform_strategy_also_returns_two_distinct_groups(self):
        groups = duty.roster_spec()
        pair = duty.balanced_pair(groups, 0, "uniform-seed", duty.STRATEGY_UNIFORM)
        self.assertNotEqual(pair[0]["team_ref"], pair[1]["team_ref"])


class DutyOrderTests(BusinessCase):
    kind = "teams"

    def setUp(self):
        super().setUp()
        duty.seed_scenario(self.conn)
        self.shift_no = "DUTY-TEST-001"
        self.order = duty.open_shift(
            self.conn, {"shift_no": self.shift_no, "seed": "order-seed"}, "operator",
        )

    def test_first_order_has_two_distinct_snapshot_groups_and_route(self):
        self.assertFalse(self.order["replayed"])
        self.assertEqual(self.order["pair_size"], 2)
        self.assertEqual(len(self.order["selected_team_refs"]), 2)
        self.assertEqual(len(set(self.order["selected_team_refs"])), 2)
        self.assertEqual(self.order["roster_size"], 64)
        self.assertIn(self.order["route"]["kind"], {
            "same_station_trip", "split_stations",
        })
        for item in self.order["items"]:
            self.assertEqual(item["status"], "due")
            self.assertEqual(item["authorization_revision"], 8)
            self.assertEqual(item["policy_revision"], 1)
            self.assertIn(item["team_ref"], {g["team_ref"] for g in duty.roster_spec()})
        markdown = self.order["document_markdown"]
        for needle in ("抽查单", self.shift_no, "2 个不同有效组", "免查", "不另找人顶上",
                       "3200", "60–140", self.order["items"][0]["team_ref"]):
            self.assertIn(needle, markdown)

        row_count = self.conn.execute(
            "SELECT COUNT(*) AS n FROM duty_inspection_orders WHERE shift_no=?",
            (self.shift_no,),
        ).fetchone()["n"]
        item_count = self.conn.execute(
            "SELECT COUNT(*) AS n FROM duty_inspection_items WHERE shift_no=?",
            (self.shift_no,),
        ).fetchone()["n"]
        self.assertEqual((row_count, item_count), (1, 2))

    def test_retry_by_original_shift_is_idempotent_and_keeps_names(self):
        original_refs = list(self.order["selected_team_refs"])
        again = duty.open_shift(
            self.conn, {"shift_no": self.shift_no, "seed": "order-seed"}, "operator",
        )
        self.assertTrue(again["replayed"])
        self.assertEqual(again["order_ref"], self.order["order_ref"])
        self.assertEqual(again["selected_team_refs"], original_refs)
        self.assertEqual(again["retry_count"], 1)

        retried = duty.retry_shift(self.conn, {"shift_no": self.shift_no}, "operator")
        self.assertTrue(retried["replayed"])
        self.assertEqual(retried["order_ref"], self.order["order_ref"])
        self.assertEqual(retried["selected_team_refs"], original_refs)
        self.assertEqual(retried["retry_count"], 2)

        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) AS n FROM duty_inspection_orders WHERE shift_no=?",
                (self.shift_no,),
            ).fetchone()["n"],
            1,
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) AS n FROM duty_inspection_items WHERE shift_no=?",
                (self.shift_no,),
            ).fetchone()["n"],
            2,
        )

    def test_late_withdrawal_of_all_represented_policies_marks_both_exempt(self):
        original_refs = list(self.order["selected_team_refs"])
        policy_refs = {item["policy_ref"] for item in self.order["items"]}
        for policy_ref in policy_refs:
            row = policies.current(self.conn, policy_ref)
            policies.withdraw(self.conn, {
                "ref": policy_ref,
                "expected_revision": row["revision"],
                "reason": "规程撤回晚到记录",
            }, "admin")

        retry = duty.retry_shift(self.conn, {"shift_no": self.shift_no}, "operator")
        self.assertEqual(retry["status"], "all_exempt")
        self.assertEqual(retry["status_text"], "两组均免查")
        self.assertTrue(retry["all_exempt"])
        self.assertEqual((retry["due_count"], retry["exempt_count"]), (0, 2))
        self.assertEqual(retry["selected_team_refs"], original_refs)
        self.assertTrue(all(item["status"] == "exempt" for item in retry["items"]))
        self.assertTrue(all(item["status_text"] == "免查" for item in retry["items"]))
        self.assertTrue(all(item["eligibility_code"] == "regulation_withdrawn"
                            for item in retry["items"]))
        self.assertIn("两组均已免查", retry["document_markdown"])
        self.assertIn("不另抽替代组", retry["document_markdown"])

        inspected = duty.inspect_order(self.conn, {"shift_no": self.shift_no}, "viewer")
        self.assertEqual(inspected["status"], "all_exempt")
        self.assertTrue(all(item["status"] == "exempt" for item in inspected["items"]))

    def test_one_station_withdrawal_marks_only_that_original_group_exempt(self):
        # setUp already opened one sheet (sequence index 0); this new sheet uses
        # pair sequence index 1. Find a seed whose second matching slot is
        # cross-station, so withdrawing one station policy affects one item.
        seed = next(
            str(candidate)
            for candidate in range(10000)
            if not duty.route_for_pair(
                duty.balanced_pair(duty.roster_spec(), 1, str(candidate))
            )["same_station"]
        )
        order = duty.open_shift(
            self.conn, {"shift_no": "CROSS-STATION-1", "seed": seed}, "operator",
        )
        self.assertFalse(order["same_station"])
        original_refs = list(order["selected_team_refs"])
        policy_ref = order["items"][0]["policy_ref"]
        other_policy = order["items"][1]["policy_ref"]
        self.assertNotEqual(policy_ref, other_policy)
        policy_row = policies.current(self.conn, policy_ref)
        policies.withdraw(self.conn, {
            "ref": policy_ref,
            "expected_revision": policy_row["revision"],
            "reason": "其中一座站的规程撤回",
        }, "admin")

        retry = duty.retry_shift(self.conn, {"shift_no": "CROSS-STATION-1"}, "operator")
        self.assertEqual(retry["status"], "partially_exempt")
        self.assertEqual((retry["due_count"], retry["exempt_count"]), (1, 1))
        self.assertEqual(retry["selected_team_refs"], original_refs)
        exempt = [item for item in retry["items"] if item["status"] == "exempt"]
        due = [item for item in retry["items"] if item["status"] == "due"]
        self.assertEqual(len(exempt), 1)
        self.assertEqual(len(due), 1)
        self.assertEqual(exempt[0]["policy_ref"], policy_ref)
        self.assertEqual(due[0]["policy_ref"], other_policy)
        self.assertEqual(due[0]["eligibility_code"], "eligible")
        # No replacement row is inserted for the exempt slot.
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) AS n FROM duty_inspection_items WHERE shift_no=?",
                ("CROSS-STATION-1",),
            ).fetchone()["n"],
            2,
        )

    def test_unknown_shift_is_not_found(self):
        with self.assertRaises(BusinessError) as failure:
            duty.retry_shift(self.conn, {"shift_no": "NO-SUCH-SHIFT"}, "operator")
        self.assertEqual(failure.exception.status, 404)
        self.assertEqual(failure.exception.code, "shift_not_found")

    def test_database_backed_3200_shifts_cover_every_group_within_bounds(self):
        counts = {}
        for sequence in range(1, 3201):
            order = duty.open_shift(
                self.conn,
                {"shift_no": f"DB-3200-{sequence:04d}", "seed": "database-coverage"},
                "operator",
            )
            for team_ref in order["selected_team_refs"]:
                counts[team_ref] = counts.get(team_ref, 0) + 1
        self.assertEqual(len(counts), 64)
        self.assertTrue(all(60 <= count <= 140 for count in counts.values()))
        # setUp already consumed one draw, so this contiguous 3200-draw window
        # starts at pair index 1; the balanced schedule still stays far inside
        # the required interval. The zero-based full-contract schedule is tested
        # separately and is exactly 100 per group.
        self.assertGreaterEqual(min(counts.values()), 90)
        self.assertLessEqual(max(counts.values()), 110)


class DutyPerformanceTests(BusinessCase):
    kind = "teams"

    def setUp(self):
        super().setUp()
        duty.seed_scenario(self.conn)

    def test_at_least_95_of_100_new_orders_open_within_2ms(self):
        duty.open_shift(self.conn, {"shift_no": "WARMUP-DUTY"}, "operator")
        report = duty.benchmark_open(self.conn, iterations=100, threshold_ms=2.0)
        self.assertEqual(report["iterations"], 100)
        self.assertEqual(report["threshold_ms"], 2.0)
        self.assertGreaterEqual(report["passed_within_threshold"], 95)
        self.assertTrue(report["pass"], report)
        self.assertLessEqual(report["p95_ms"], 2.0)
        # The 95th fastest sample (zero-based index 94) must itself be within budget.
        self.assertLessEqual(report["p95_ms"], 2.0)


class DutyDispatchIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.directory = self.enterContext(TemporaryDirectory())
        self.path = str(Path(self.directory) / "duty-dispatch.sqlite3")
        with storage.transaction(self.path) as conn:
            seed_domain(conn)
            duty.seed_scenario(conn)

    def test_command_roles_aliases_and_idempotent_retry(self):
        operator_commands = dispatch.list_for("operator")
        viewer_commands = dispatch.list_for("viewer")
        for name in (
            "open-duty-inspection", "retry-duty-inspection", "inspect-duty-inspection",
            "list-duty-inspections", "list-duty-roster", "duty-coverage",
        ):
            self.assertIn(name, operator_commands)
        for name in ("inspect-duty-inspection", "list-duty-inspections",
                     "list-duty-roster", "duty-coverage"):
            self.assertIn(name, viewer_commands)
        self.assertNotIn("open-duty-inspection", viewer_commands)

        with self.assertRaises(BusinessError) as failure:
            dispatch.invoke(
                "open-duty-inspection", {"shift_no": "FORBIDDEN"}, "viewer", self.path,
            )
        self.assertEqual(failure.exception.code, "forbidden")

        body = {"shift_no": "DISPATCH-1", "seed": "dispatch-seed"}
        first = dispatch.invoke(
            "open-duty-inspection", body, "operator", self.path,
            request_key="duty-dispatch-key",
        )
        cached = dispatch.invoke(
            "open-duty-inspection", body, "operator", self.path,
            request_key="duty-dispatch-key",
        )
        self.assertEqual(cached, first)

        policy_refs = {item["policy_ref"] for item in first["items"]}
        for policy_ref in policy_refs:
            policy = dispatch.invoke("inspect-policy", {"ref": policy_ref}, "admin", self.path)
            dispatch.invoke(
                "withdraw-policy",
                {"ref": policy_ref, "expected_revision": policy["revision"],
                 "reason": "late regulation withdrawal"},
                "admin", self.path,
            )
        retry = dispatch.invoke(
            "retry-duty-inspection", {"shift_no": "DISPATCH-1"}, "operator", self.path,
        )
        self.assertEqual(retry["order_ref"], first["order_ref"])
        self.assertEqual(retry["selected_team_refs"], first["selected_team_refs"])
        self.assertTrue(retry["all_exempt"])

        listed = dispatch.invoke("list-duty-inspections", {"limit": 10}, "viewer", self.path)
        self.assertGreaterEqual(listed["count"], 1)
        coverage = dispatch.invoke("duty-coverage", {"shifts": 3200}, "viewer", self.path)
        self.assertTrue(coverage["pass"])


if __name__ == "__main__":
    unittest.main()
