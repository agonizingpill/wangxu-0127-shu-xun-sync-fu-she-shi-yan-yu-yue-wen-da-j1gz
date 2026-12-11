"""值班抽查 · 两座光束站课题组授权名册的每班两组抽样与抽查单。

业务口径（来自任务叙述）：

* 两座站各有 32 个获准课题组，名册共 64 组；每组保留 8 版授权登记。
* 每班只抽两个**不同的当前有效组**；同站两组可一次往返，跨站两组则分头
  核对，便于当班比较两站规程执行差异。
* 名册不变的 3200 班中，每组入选次数必须落在 ``[60, 140]``。默认采用按
  64 组完整配对块洗牌的 ``balanced_match``：每 32 班把全部 64 组随机配成
  32 对，因此 3200 班恰为 100 个配对块，每组恰好入选 100 次。
* 抽查单按 ``shift_no``（原班号）幂等。重试只查回/刷新原单，不新增单据、
  不重复派单；首发的两个组名与授权版次永久保存在明细快照中。
* 签单后到达规程撤回记录时，重试按当前规程/授权链复核：失去资格的原组
  标记为 ``exempt``（免查），但仍保留原名和原槽位，绝不另抽替补组。
  两组都免查时，这一班仍只有原来的两个名字。
"""
from __future__ import annotations

import json
import random
import time
import unicodedata
from collections import Counter
from hashlib import sha256

from domain import beams as beams_module
from domain import policies as policies_module
from domain import teams as teams_module
from domain.contract import require_int, require_text
from runtime.errors import BusinessError

STATION_COUNT = 2
GROUPS_PER_STATION = 32
GROUP_COUNT = STATION_COUNT * GROUPS_PER_STATION
AUTHORIZATION_VERSIONS = 8
DRAW_SIZE = 2

COVERAGE_SHIFTS = 3200
MIN_SELECTIONS = 60
MAX_SELECTIONS = 140
EXPECTED_SELECTIONS = COVERAGE_SHIFTS * DRAW_SIZE // GROUP_COUNT  # 100

PERF_ITERATIONS = 100
PERF_THRESHOLD_MS = 2.0
PERF_REQUIRED_PASSED = 95

DEFAULT_SEED = "duty-roster-20261211"
STRATEGY_BALANCED = "balanced_match"
STRATEGY_UNIFORM = "uniform_sample"
STRATEGIES = (STRATEGY_BALANCED, STRATEGY_UNIFORM)

STATUS_DUE = "due"
STATUS_EXEMPT = "exempt"

# 固定的两座站。ref 同时接入既有 beams/policies/teams 版次链。
STATIONS = (
    {
        "key": "a",
        "ref": "beam-duty-a",
        "code": "S1",
        "name": "一号站",
        "policy_ref": "policy-duty-a",
    },
    {
        "key": "b",
        "ref": "beam-duty-b",
        "code": "S2",
        "name": "二号站",
        "policy_ref": "policy-duty-b",
    },
)
STATION_BY_KEY = {item["key"]: item for item in STATIONS}
STATION_BY_REF = {item["ref"]: item for item in STATIONS}


# ---------------------------------------------------------------------------
# 名册规格与场景播种
# ---------------------------------------------------------------------------

def roster_spec(*, stations=STATIONS, groups_per_station=GROUPS_PER_STATION,
                authorization_versions=AUTHORIZATION_VERSIONS):
    """Return the canonical 2 × 32 roster specification.

    The returned dictionaries are JSON-safe and can be used by pure coverage
    tests without opening SQLite.
    """
    groups = []
    for station in stations:
        for slot in range(1, groups_per_station + 1):
            suffix = f"{slot:02d}"
            groups.append({
                "team_ref": f"team-duty-{station['key']}-{suffix}",
                "team_name": f"{station['name']}授权组{slot:02d}",
                "station_ref": station["ref"],
                "station_code": station["code"],
                "station_name": station["name"],
                "station_slot": slot,
                "policy_ref": station["policy_ref"],
                "authorization_versions": authorization_versions,
            })
    return groups


def seed_scenario(conn, role="operator"):
    """Idempotently create two stations, two current policies and 64 teams × 8 revisions."""
    counts = {
        "stations": 0,
        "policies": 0,
        "teams": 0,
        "authorization_revisions": 0,
        "roster_groups": 0,
    }

    for station in STATIONS:
        if beams_module.current(conn, station["ref"]) is None:
            beams_module.apply(conn, {
                "ref": station["ref"],
                "station": station["name"],
                "energy": 840,
            }, role)
            counts["stations"] += 1

        if policies_module.current(conn, station["policy_ref"]) is None:
            policies_module.apply(conn, {
                "ref": station["policy_ref"],
                "beam_key": station["ref"],
                "edition": 3,
                "active": True,
                "beams": station["ref"],
            }, role)
            counts["policies"] += 1

        policy_row = policies_module.current(conn, station["policy_ref"])
        policy_revision = int(policy_row["revision"])

        for spec in roster_spec(stations=(station,)):
            team_ref = spec["team_ref"]
            existing_team = teams_module.current(conn, team_ref)
            if existing_team is None:
                for revision in range(1, AUTHORIZATION_VERSIONS + 1):
                    record = {
                        "team": spec["team_name"],
                        "policy_key": station["policy_ref"],
                        "allowed": True,
                        "rank": 1,
                        "score": 96,
                        "policies_ref": station["policy_ref"],
                        "policies_revision": policy_revision,
                    }
                    teams_module.save(
                        conn,
                        team_ref,
                        revision,
                        0,
                        f"duty-roster-authorization-v{revision}",
                        revision - 1 if revision > 1 else None,
                        record,
                    )
                    counts["authorization_revisions"] += 1
                counts["teams"] += 1
                current_revision = AUTHORIZATION_VERSIONS
            else:
                current_revision = int(existing_team["revision"])

            conn.execute(
                """
                INSERT OR IGNORE INTO duty_roster_groups
                    (team_ref, station_ref, station_code, station_name, station_slot,
                     group_name, authorization_versions, current_revision,
                     policy_ref, policy_revision)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    team_ref,
                    station["ref"],
                    station["code"],
                    station["name"],
                    spec["station_slot"],
                    spec["team_name"],
                    AUTHORIZATION_VERSIONS,
                    current_revision,
                    station["policy_ref"],
                    policy_revision,
                ),
            )
            counts["roster_groups"] += 1

    actual_teams = conn.execute(
        """
        SELECT COUNT(DISTINCT r.ref) AS n
        FROM teams_revisions AS r
        WHERE r.ref LIKE 'team-duty-%'
        """
    ).fetchone()["n"]
    actual_revisions = conn.execute(
        "SELECT COUNT(*) AS n FROM teams_revisions WHERE ref LIKE 'team-duty-%'"
    ).fetchone()["n"]
    actual_roster = conn.execute("SELECT COUNT(*) AS n FROM duty_roster_groups").fetchone()["n"]
    counts.update({
        "group_count": int(actual_teams),
        "authorization_revision_rows": int(actual_revisions),
        "roster_row_count": int(actual_roster),
        "groups_per_station": GROUPS_PER_STATION,
        "authorization_versions_per_group": AUTHORIZATION_VERSIONS,
    })
    return {"status": "seeded", **counts}


def seed_command(conn, body, role):
    return seed_scenario(conn, role)


# ---------------------------------------------------------------------------
# 抽样算法
# ---------------------------------------------------------------------------

def normalize_seed(seed):
    if seed is None:
        return DEFAULT_SEED
    if isinstance(seed, bool):
        raise BusinessError("sampler seed must be text or integer", 400, code="invalid_field")
    if isinstance(seed, int):
        return str(seed)
    if isinstance(seed, str):
        value = unicodedata.normalize("NFC", seed).strip()
        if value and len(value) <= 120 and not any(
            unicodedata.category(ch) in {"Cc", "Cs"} for ch in value
        ):
            return value
    raise BusinessError("sampler seed must be text or integer", 400, code="invalid_field")


def _seeded_rng(seed, *parts):
    digest = sha256(":".join((seed, *(str(part) for part in parts))).encode("utf-8")).digest()
    return random.Random(int.from_bytes(digest[:8], "big"))


def balanced_pair(groups, sequence, seed=DEFAULT_SEED, strategy=STRATEGY_BALANCED):
    """Draw one ordered-ish pair for zero-based ``sequence``.

    In ``balanced_match`` mode the roster is shuffled as a complete perfect
    matching for each block of ``len(groups) // 2`` shifts.  With 64 groups
    and 32 shifts/block, every group appears exactly once per block.  The
    shuffle is seeded, so a benchmark can reproduce the whole 3200-shift schedule.
    """
    groups = list(groups)
    if len(groups) < DRAW_SIZE:
        raise BusinessError("At least two valid groups are required", 409, code="roster_insufficient")
    if not isinstance(sequence, int) or isinstance(sequence, bool) or sequence < 0:
        raise BusinessError("sequence must be a non-negative integer", 400, code="invalid_field")
    seed_text = normalize_seed(seed)
    if strategy not in STRATEGIES:
        raise BusinessError("sampler_strategy must be balanced_match or uniform_sample",
                            400, code="invalid_field")

    if strategy == STRATEGY_UNIFORM or len(groups) % DRAW_SIZE:
        rng = _seeded_rng(seed_text, "uniform", sequence)
        return rng.sample(groups, DRAW_SIZE)

    pairs_per_block = len(groups) // DRAW_SIZE
    block, slot = divmod(sequence, pairs_per_block)
    rng = _seeded_rng(seed_text, "matching-block", block)
    shuffled = groups[:]
    rng.shuffle(shuffled)
    start = slot * DRAW_SIZE
    pair = shuffled[start:start + DRAW_SIZE]
    if len(pair) != DRAW_SIZE or pair[0] is pair[1] or pair[0] == pair[1]:
        # Extremely defensive: never issue a shift with fewer/distinct groups.
        raise BusinessError("Sampler produced an invalid pair", 500, code="sampling_error")
    return pair


class DutySampler:
    """Stateful wrapper used by pure acceptance simulations."""

    def __init__(self, groups=None, seed=DEFAULT_SEED, strategy=STRATEGY_BALANCED):
        self.groups = list(roster_spec() if groups is None else groups)
        self.seed = normalize_seed(seed)
        self.strategy = strategy
        self.sequence = 0
        self.counts = Counter()
        self.route_counts = Counter()

    def draw(self):
        pair = balanced_pair(self.groups, self.sequence, self.seed, self.strategy)
        self.sequence += 1
        for group in pair:
            ref = group["team_ref"] if isinstance(group, dict) else str(group)
            self.counts[ref] += 1
        route = route_for_pair(pair)
        self.route_counts[route["kind"]] += 1
        return pair

    def coverage(self, shifts=COVERAGE_SHIFTS):
        report = coverage_report(
            groups=self.groups,
            shifts=shifts,
            seed=self.seed,
            strategy=self.strategy,
        )
        self.counts = Counter(report["counts_by_ref"])
        self.route_counts = Counter(report["route_counts"])
        return report


def choose_two(groups, rng=None):
    """Convenience uniform draw for callers that want an explicit RNG."""
    groups = list(groups)
    if len(groups) < 2:
        raise BusinessError("At least two groups are required", 409, code="roster_insufficient")
    return (rng or random.SystemRandom()).sample(groups, 2)


def route_for_pair(pair):
    """Classify the operational route and describe the station work arrangement."""
    station_refs = [group["station_ref"] for group in pair]
    same_station = station_refs[0] == station_refs[1]
    stations = []
    for group in pair:
        station = {
            "station_ref": group["station_ref"],
            "station_code": group.get("station_code"),
            "station_name": group.get("station_name"),
        }
        if station not in stations:
            stations.append(station)
    if same_station:
        kind = "same_station_trip"
        note = "两组同在一座站：同一趟上门可连续核对两组，节省一次往返。"
        trip_count = 1
    else:
        kind = "split_stations"
        note = "两组分属两座站：值班员分头前往两站，可在同一当班比较两站规程执行差别。"
        trip_count = 2
    return {
        "kind": kind,
        "same_station": same_station,
        "trip_count": trip_count,
        "station_refs": station_refs,
        "stations": stations,
        "operation_note": note,
    }


def coverage_report(groups=None, shifts=COVERAGE_SHIFTS, seed=DEFAULT_SEED,
                    strategy=STRATEGY_BALANCED):
    """Run the 3200-shift coverage contract and return count statistics."""
    groups = list(roster_spec() if groups is None else groups)
    if not isinstance(shifts, int) or isinstance(shifts, bool) or not 1 <= shifts <= 100000:
        raise BusinessError("shifts must be an integer from 1 to 100000", 400, code="invalid_field")
    counts = Counter()
    station_counts = Counter()
    route_counts = Counter()
    previous = None
    for sequence in range(shifts):
        pair = balanced_pair(groups, sequence, seed, strategy)
        refs = []
        for group in pair:
            ref = group["team_ref"] if isinstance(group, dict) else str(group)
            station_ref = group.get("station_ref") if isinstance(group, dict) else None
            refs.append(ref)
            counts[ref] += 1
            if station_ref:
                station_counts[station_ref] += 1
        if len(set(refs)) != DRAW_SIZE:
            raise BusinessError("Coverage simulation selected a duplicate group", 500,
                                code="sampling_error")
        route = route_for_pair(pair) if all(isinstance(g, dict) for g in pair) else {
            "kind": "unknown", "same_station": None,
        }
        route_counts[route["kind"]] += 1
        previous = pair

    ordered_counts = [
        {"team_ref": group["team_ref"] if isinstance(group, dict) else str(group),
         "station_ref": group.get("station_ref") if isinstance(group, dict) else None,
         "count": counts[group["team_ref"] if isinstance(group, dict) else str(group)]}
        for group in groups
    ]
    values = [item["count"] for item in ordered_counts]
    minimum = min(values) if values else 0
    maximum = max(values) if values else 0
    if shifts == COVERAGE_SHIFTS and len(groups) == GROUP_COUNT:
        within_contract = all(MIN_SELECTIONS <= value <= MAX_SELECTIONS for value in values)
        expected = EXPECTED_SELECTIONS
    else:
        # For arbitrary simulations report the observed range without imposing
        # the exact 3200-shift/64-group acceptance interval.
        within_contract = True
        expected = shifts * DRAW_SIZE / len(groups) if groups else 0
    return {
        "scenario": "两座站各32组、每班2个不同有效组、3200班覆盖均衡",
        "shifts": shifts,
        "group_count": len(groups),
        "total_selections": sum(values),
        "expected_count_each": expected,
        "min_count": minimum,
        "max_count": maximum,
        "contract_min": MIN_SELECTIONS,
        "contract_max": MAX_SELECTIONS,
        "within_contract": within_contract,
        "pass": within_contract and minimum >= MIN_SELECTIONS and maximum <= MAX_SELECTIONS
        if shifts == COVERAGE_SHIFTS and len(groups) == GROUP_COUNT else within_contract,
        "counts": ordered_counts,
        "counts_by_ref": {item["team_ref"]: item["count"] for item in ordered_counts},
        "station_counts": dict(station_counts),
        "route_counts": dict(route_counts),
        "seed": normalize_seed(seed),
        "strategy": strategy,
        "last_pair": [
            group if isinstance(group, str) else {
                "team_ref": group["team_ref"],
                "station_ref": group.get("station_ref"),
                "station_code": group.get("station_code"),
            }
            for group in (previous or [])
        ],
    }


def coverage_command(conn, body, role):
    shifts = require_int(body, "shifts", 1, 100000, default=COVERAGE_SHIFTS)
    seed = body.get("seed", DEFAULT_SEED)
    strategy = body.get("sampler_strategy", body.get("strategy", STRATEGY_BALANCED))
    return coverage_report(shifts=shifts, seed=seed, strategy=strategy)


def sample_groups(conn, body, role):
    """Return one two-group draw without persisting a sheet (useful for probes)."""
    groups = load_roster_groups(conn, only_valid=True)
    seed = body.get("seed", DEFAULT_SEED)
    strategy = body.get("sampler_strategy", body.get("strategy", STRATEGY_BALANCED))
    sequence = require_int(body, "sequence", 0, 1_000_000, default=0)
    pair = balanced_pair(groups, sequence, seed, strategy)
    route = route_for_pair(pair)
    return {
        "roster_size": len(groups),
        "sequence": sequence,
        "seed": normalize_seed(seed),
        "strategy": strategy,
        "route": route,
        "groups": [
            {
                "team_ref": group["team_ref"],
                "team_name": group["team_name"],
                "station_ref": group["station_ref"],
                "station_code": group["station_code"],
                "station_name": group["station_name"],
                "authorization_revision": group["authorization_revision"],
                "policy_ref": group["policy_ref"],
                "policy_revision": group["policy_revision"],
            }
            for group in pair
        ],
        "selected_team_refs": [group["team_ref"] for group in pair],
    }


# ---------------------------------------------------------------------------
# Roster reads and effective eligibility
# ---------------------------------------------------------------------------

def load_roster_groups(conn, *, only_valid=True):
    """Load the duty roster with one set-based live-chain join."""
    where = ""
    if only_valid:
        where = """
            AND t.revision = r.current_revision
            AND t.withdrawn = 0
            AND t.allowed = 1
            AND p.revision = t.policies_revision
            AND p.withdrawn = 0
            AND p.active = 1
            AND b.revision = p.beams_revision
            AND b.withdrawn = 0
        """
    rows = conn.execute(
        f"""
        SELECT
            r.team_ref,
            r.station_ref,
            r.station_code,
            r.station_name,
            r.station_slot,
            r.group_name AS team_name,
            r.authorization_versions,
            r.current_revision AS authorization_revision,
            r.policy_ref,
            r.policy_revision,
            t.revision AS team_current_revision,
            t.allowed AS team_allowed,
            t.withdrawn AS team_withdrawn,
            p.revision AS policy_current_revision,
            p.active AS policy_active,
            p.withdrawn AS policy_withdrawn,
            b.station AS beam_station_name,
            b.withdrawn AS station_withdrawn
        FROM duty_roster_groups AS r
        JOIN teams_current AS t ON t.ref = r.team_ref
        JOIN policies_current AS p ON p.ref = t.policies_ref
        JOIN beams_current AS b ON b.ref = p.beams_ref
        WHERE 1=1 {where}
        ORDER BY r.station_code, r.station_slot, r.team_ref
        """,
    ).fetchall()
    return [dict(row) for row in rows]


def list_roster(conn, body, role):
    station_ref = body.get("station_ref")
    if station_ref is not None:
        require_text(body, "station_ref", limit=80)
    maximum = require_int(body, "limit", 1, 500, default=100)
    groups = load_roster_groups(conn, only_valid=False)
    if station_ref:
        groups = [group for group in groups if group["station_ref"] == station_ref]
    entries = []
    for group in groups[:maximum]:
        entry = dict(group)
        entry["eligible_now"] = (
            group["team_current_revision"] == group["authorization_revision"]
            and not group["team_withdrawn"]
            and bool(group["team_allowed"])
            and group["policy_current_revision"] == group["policy_revision"]
            and not group["policy_withdrawn"]
            and bool(group["policy_active"])
            and not group["station_withdrawn"]
        )
        entries.append(entry)
    stations = []
    for station in STATIONS:
        station_groups = [g for g in groups if g["station_ref"] == station["ref"]]
        stations.append({
            "station_ref": station["ref"],
            "station_code": station["code"],
            "station_name": station["name"],
            "approved_groups": len(station_groups),
            "authorization_versions_each": AUTHORIZATION_VERSIONS,
        })
    return {
        "roster_size": len(groups),
        "returned": len(entries),
        "stations": stations,
        "entries": entries,
    }


def evaluate_item(conn, item):
    """Return ``(status, code, reason)`` for one snapshot item.

    The original team/policy references are never changed.  A late withdrawal
    of the governing regulation makes the original selected group exempt.
    """
    team_ref = item["team_ref"]
    policy_ref = item["policy_ref"]
    team_row = conn.execute(
        "SELECT * FROM teams_current WHERE ref=?", (team_ref,)
    ).fetchone()
    if team_row is None:
        return STATUS_EXEMPT, "authorization_unavailable", f"授权登记 {team_ref} 已不存在"
    if team_row["withdrawn"]:
        return (
            STATUS_EXEMPT,
            "authorization_withdrawn",
            f"课题组 {team_ref} 的授权登记已撤回（当前修订 {team_row['revision']}）",
        )
    if not team_row["allowed"]:
        return (
            STATUS_EXEMPT,
            "authorization_not_allowed",
            f"课题组 {team_ref} 当前授权标记为不允许",
        )

    policy_row = conn.execute(
        "SELECT * FROM policies_current WHERE ref=?", (policy_ref,)
    ).fetchone()
    if policy_row is None:
        return STATUS_EXEMPT, "policy_unavailable", f"规程 {policy_ref} 已不存在"
    if policy_row["withdrawn"]:
        return (
            STATUS_EXEMPT,
            "regulation_withdrawn",
            f"签单后收到规程 {policy_ref} 的撤回晚到记录（撤回修订 {policy_row['revision']}），"
            "该组失去本次上门核对资格，标为免查",
        )
    if not policy_row["active"]:
        return STATUS_EXEMPT, "regulation_inactive", f"规程 {policy_ref} 当前为停用版次"

    beam_row = conn.execute(
        "SELECT * FROM beams_current WHERE ref=?", (policy_row["beams_ref"],)
    ).fetchone()
    if beam_row is None:
        return STATUS_EXEMPT, "station_unavailable", f"规程关联光束站 {policy_row['beams_ref']} 不存在"
    if beam_row["withdrawn"]:
        return STATUS_EXEMPT, "station_unavailable", f"光束站 {beam_row['ref']} 已撤回"

    # The normal read_live chain also enforces parent revision pinning.
    live_team = teams_module.read_live(conn, team_ref)
    if live_team is None:
        return (
            STATUS_EXEMPT,
            "policy_unavailable",
            f"授权 {team_ref} 所钉版次的规程/光束站链已失效",
        )
    return STATUS_DUE, "eligible", "授权登记、规程与光束站当前均有效，按原名单上门核对"


# ---------------------------------------------------------------------------
# 抽查单签发、幂等重试与视图
# ---------------------------------------------------------------------------

def _shift_no(body):
    for key in ("shift_no", "shift_id", "shift_number", "shift"):
        if key not in body or body[key] is None:
            continue
        value = body[key]
        if isinstance(value, bool):
            continue
        if isinstance(value, int):
            value = str(value)
        if isinstance(value, str):
            normalized = unicodedata.normalize("NFC", value).strip()
            if normalized and len(normalized) <= 80 and not any(
                unicodedata.category(ch) in {"Cc", "Cs"} for ch in normalized
            ):
                return normalized
        raise BusinessError("shift_no expects text or integer of at most 80 characters",
                            400, code="invalid_field")
    return None


def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())


def _route_from_row(row, snapshot=None):
    if snapshot and isinstance(snapshot.get("route"), dict):
        return snapshot["route"]
    refs = json.loads(row["station_refs_json"])
    same = bool(row["same_station"])
    stations = []
    for ref in refs:
        station = STATION_BY_REF.get(ref, {"station_ref": ref, "station_code": None, "station_name": ref})
        if station not in stations:
            stations.append({
                "station_ref": station["ref"],
                "station_code": station.get("code"),
                "station_name": station.get("name") or station.get("station_name") or ref,
            })
    return {
        "kind": row["route_kind"],
        "same_station": same,
        "trip_count": 1 if same else 2,
        "station_refs": refs,
        "stations": stations,
        "operation_note": (
            "两组同在一座站：同一趟上门可连续核对两组，节省一次往返。"
            if same else
            "两组分属两座站：值班员分头前往两站，可在同一当班比较两站规程执行差别。"
        ),
    }


def _status_label(status):
    return "待上门核对" if status == STATUS_DUE else "免查"


def render_document(*, order_ref, shift_no, sequence, seed, strategy, roster_size,
                    route, items, retry_count=0, issued_at=None, refreshed_at=None):
    lines = [
        "# 课题组授权上门核对抽查单",
        "",
        f"- 抽查单编号：`{order_ref}`",
        f"- 原班号：`{shift_no}`（重试始终按此班号查回，不另开新班、不重复派单）",
        f"- 抽样序号：第 {sequence} 个新班",
        f"- 名册规模：{roster_size} 个获准组（两座站各 {GROUPS_PER_STATION} 组；每组 {AUTHORIZATION_VERSIONS} 版授权登记）",
        f"- 抽样策略：`{strategy}`，种子 `{seed}`；每班抽取 2 个不同有效组",
        f"- 路线类型：{route['kind']}（{'同站一组往返' if route['same_station'] else '两站分头核对'}，预计往返 {route['trip_count']} 次）",
        f"- 签发时间（UTC）：{issued_at or _now()}",
    ]
    if retry_count:
        lines.append(f"- 原班号重试次数：{retry_count}；最近复核时间（UTC）：{refreshed_at or _now()}")
    lines.extend(["", "## 一、首发抽中的两个组（原名快照，永不顶替）", "",
                  "| 槽位 | 光束站 | 课题组 | 授权版次 | 规程修订 | 当班复核 | 说明 |",
                  "|---|---|---|---:|---:|---|---|"])
    for item in items:
        reason = item["eligibility_reason"] if item["status"] == STATUS_EXEMPT else "首发时为当前有效组"
        lines.append(
            f"| {item['slot'] + 1} | {item['station_name']} `{item['station_ref']}` | "
            f"{item['team_name']} `{item['team_ref']}` | r{item['authorization_revision']} | "
            f"r{item['policy_revision']} | **{_status_label(item['status'])}** | {reason} |"
        )
    exempt = [item for item in items if item["status"] == STATUS_EXEMPT]
    lines.extend([
        "",
        "## 二、上门路线与当班规程比较",
        "",
        f"- {route['operation_note']}",
        "- 同站两组合并为一次上门，核对授权原件、预约资格与现场执行记录；",
        "- 跨站两组由两名值班员分头出发，当班汇总两站对同一规程的执行差异。",
        "",
        "## 三、晚到规程撤回与原班号重试规则",
        "",
        "1. 抽查单签发后若才收到规程撤回的晚到记录，值班员在名册中按**原班号**重试；",
        "2. 系统查回同一张抽查单和首发时抽中的两个组，不新增单据、不重复派单；",
        "3. 复核失去资格的原组标记为**免查**，并记录 `eligibility_code` 与原因；",
        "4. 即使两组都免查，这一班仍保留首发的两个原名，**不另找人顶上**；",
        "5. 只有仍为 `due` 的原组需要继续上门核对。",
        "",
        "## 四、覆盖均衡验收",
        "",
        f"名册不变的 {COVERAGE_SHIFTS} 班按同一配对算法回放时，64 组每组入选 "
        f"{EXPECTED_SELECTIONS} 次（验收区间 {MIN_SELECTIONS}–{MAX_SELECTIONS} 次），"
        "不会出现 62 组从未轮到的名册前两名固定抽取问题。",
        "",
        "— 本单由值班抽查流程生成；命令入口见 `open-duty-inspection`、"
        "`retry-duty-inspection` 与 `inspect-duty-inspection`。",
        "",
    ])
    if exempt:
        lines.extend(["## 五、本次免查结论", ""])
        for item in exempt:
            lines.append(
                f"- {item['team_name']}（`{item['team_ref']}`，{item['station_name']}）："
                f"免查；原因码 `{item['eligibility_code']}`；{item['eligibility_reason']}"
            )
        if len(exempt) == DRAW_SIZE:
            lines.append("")
            lines.append("**两组均已免查：本班留两个原名，不另抽替代组、不新增派单。**")
        lines.append("")
    return "\n".join(lines)


def _items_for_view(conn, shift_no):
    return [
        dict(row)
        for row in conn.execute(
            "SELECT * FROM duty_inspection_items WHERE shift_no=? ORDER BY slot",
            (shift_no,),
        ).fetchall()
    ]


def _order_view(conn, row, *, replayed, live_annotations=False):
    items = _items_for_view(conn, row["shift_no"])
    try:
        snapshot = json.loads(row["snapshot_json"])
    except (ValueError, TypeError):
        snapshot = {}
    route = _route_from_row(row, snapshot)
    due_count = sum(item["status"] == STATUS_DUE for item in items)
    exempt_count = sum(item["status"] == STATUS_EXEMPT for item in items)
    for item in items:
        item["status_text"] = "免查" if item["status"] == STATUS_EXEMPT else "待上门核对"
    if live_annotations:
        for item in items:
            status, code, reason = evaluate_item(conn, item)
            item["live_status"] = status
            item["live_code"] = code
            item["live_reason"] = reason
            item["live_status_text"] = "免查" if status == STATUS_EXEMPT else "待上门核对"
    status_text = {
        "issued": "已签发",
        "partially_exempt": "一组免查、一组待核对",
        "all_exempt": "两组均免查",
    }.get(row["status"], row["status"])
    return {
        "order_ref": row["order_ref"],
        "order_number": row["order_ref"],
        "shift_no": row["shift_no"],
        "shift_id": row["shift_no"],
        "draw_sequence": row["draw_sequence"],
        "status": row["status"],
        "status_text": status_text,
        "replayed": bool(replayed),
        "roster_size": row["roster_size"],
        "pair_size": row["pair_size"],
        "sampler": {"seed": row["sampler_seed"], "strategy": row["sampler_strategy"]},
        "route": route,
        "same_station": bool(row["same_station"]),
        "station_refs": json.loads(row["station_refs_json"]),
        "selected_team_refs": [item["team_ref"] for item in items],
        "exempt_team_refs": [item["team_ref"] for item in items if item["status"] == STATUS_EXEMPT],
        "due_team_refs": [item["team_ref"] for item in items if item["status"] == STATUS_DUE],
        "groups": items,
        "items": items,
        "due_count": due_count,
        "exempt_count": exempt_count,
        "all_exempt": exempt_count == DRAW_SIZE,
        "retry_count": row["retry_count"],
        "issued_by": row["issued_by"],
        "issued_at": row["issued_at"],
        "refreshed_at": row["refreshed_at"],
        "document_markdown": row["document_md"],
    }


def open_shift(conn, body, role):
    """Open a new shift inspection sheet; an existing shift number is a retry."""
    if not isinstance(body, dict):
        raise BusinessError("Command body must be an object", 400)
    requested_shift = _shift_no(body)
    if requested_shift is not None:
        existing = conn.execute(
            "SELECT * FROM duty_inspection_orders WHERE shift_no=?",
            (requested_shift,),
        ).fetchone()
        if existing is not None:
            return refresh_order(conn, body, role, shift_no=requested_shift)

    max_sequence = conn.execute(
        "SELECT COALESCE(MAX(draw_sequence), 0) AS value FROM duty_inspection_orders"
    ).fetchone()["value"]
    sequence = int(max_sequence) + 1
    shift_no = requested_shift or f"shift-{sequence:04d}"

    order_ref = require_text(body, "order_ref", limit=80, default=f"DOI-{shift_no}")
    clash = conn.execute(
        "SELECT shift_no FROM duty_inspection_orders WHERE order_ref=?", (order_ref,)
    ).fetchone()
    if clash is not None and clash["shift_no"] != shift_no:
        raise BusinessError("抽查单编号已被其他班号使用", 409, code="order_ref_conflict")

    seed = normalize_seed(body.get("seed", DEFAULT_SEED))
    strategy = body.get("sampler_strategy", body.get("strategy", STRATEGY_BALANCED))
    if strategy not in STRATEGIES:
        raise BusinessError("sampler_strategy must be balanced_match or uniform_sample",
                            400, code="invalid_field")

    groups = load_roster_groups(conn, only_valid=True)
    pair = balanced_pair(groups, sequence - 1, seed, strategy)
    route = route_for_pair(pair)
    issued_at = _now()

    snapshot = {
        "roster_size": len(groups),
        "seed": seed,
        "strategy": strategy,
        "sequence": sequence,
        "selected": [
            {
                "team_ref": group["team_ref"],
                "team_name": group["team_name"],
                "station_ref": group["station_ref"],
                "station_code": group["station_code"],
                "station_name": group["station_name"],
                "authorization_revision": group["authorization_revision"],
                "policy_ref": group["policy_ref"],
                "policy_revision": group["policy_revision"],
            }
            for group in pair
        ],
        "route": route,
        "coverage_contract": {
            "shifts": COVERAGE_SHIFTS,
            "min_selections": MIN_SELECTIONS,
            "max_selections": MAX_SELECTIONS,
            "expected_each": EXPECTED_SELECTIONS,
        },
    }
    initial_items = []
    for slot, group in enumerate(pair):
        initial_items.append({
            "slot": slot,
            "team_ref": group["team_ref"],
            "team_name": group["team_name"],
            "station_ref": group["station_ref"],
            "station_code": group["station_code"],
            "station_name": group["station_name"],
            "policy_ref": group["policy_ref"],
            "policy_revision": group["policy_revision"],
            "authorization_revision": group["authorization_revision"],
            "status": STATUS_DUE,
            "eligibility_code": "eligible",
            "eligibility_reason": "首发时为当前有效组",
        })

    document = render_document(
        order_ref=order_ref,
        shift_no=shift_no,
        sequence=sequence,
        seed=seed,
        strategy=strategy,
        roster_size=len(groups),
        route=route,
        items=initial_items,
        issued_at=issued_at,
    )

    conn.execute(
        """
        INSERT INTO duty_inspection_orders
            (shift_no, order_ref, draw_sequence, sampler_seed, sampler_strategy,
             roster_size, pair_size, same_station, route_kind, station_refs_json,
             status, retry_count, issued_by, issued_at, refreshed_at,
             snapshot_json, document_md)
        VALUES (?, ?, ?, ?, ?, ?, 2, ?, ?, ?, 'issued', 0, ?, ?, NULL, ?, ?)
        """,
        (
            shift_no, order_ref, sequence, seed, strategy, len(groups),
            int(route["same_station"]), route["kind"],
            json.dumps(route["station_refs"], ensure_ascii=False),
            role or "operator", issued_at,
            json.dumps(snapshot, ensure_ascii=False, sort_keys=True), document,
        ),
    )
    for item in initial_items:
        conn.execute(
            """
            INSERT INTO duty_inspection_items
                (shift_no, slot, team_ref, team_name, station_ref, station_code,
                 station_name, policy_ref, policy_revision, authorization_revision,
                 status, eligibility_code, eligibility_reason, evaluated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                shift_no, item["slot"], item["team_ref"], item["team_name"],
                item["station_ref"], item["station_code"], item["station_name"],
                item["policy_ref"], item["policy_revision"],
                item["authorization_revision"], item["status"],
                item["eligibility_code"], item["eligibility_reason"], issued_at,
            ),
        )

    row = conn.execute(
        "SELECT * FROM duty_inspection_orders WHERE shift_no=?", (shift_no,)
    ).fetchone()
    return _order_view(conn, row, replayed=False)


def refresh_order(conn, body=None, role="operator", *, shift_no=None):
    """Retry by original shift number; recompute eligibility but preserve names."""
    if shift_no is None:
        shift_no = _shift_no(body or {})
    if not shift_no:
        raise BusinessError("shift_no is required for retry", 400, code="invalid_field")
    row = conn.execute(
        "SELECT * FROM duty_inspection_orders WHERE shift_no=?", (shift_no,)
    ).fetchone()
    if row is None:
        raise BusinessError("抽查班号不存在", 404, code="shift_not_found")

    items = _items_for_view(conn, shift_no)
    now = _now()
    exempt_count = 0
    for item in items:
        status, code, reason = evaluate_item(conn, item)
        if status == STATUS_EXEMPT:
            exempt_count += 1
        conn.execute(
            """
            UPDATE duty_inspection_items
               SET status=?, eligibility_code=?, eligibility_reason=?, evaluated_at=?
             WHERE id=?
            """,
            (status, code, reason, now, item["id"]),
        )

    if exempt_count == DRAW_SIZE:
        status = "all_exempt"
    elif exempt_count:
        status = "partially_exempt"
    else:
        status = "issued"

    updated_items = _items_for_view(conn, shift_no)
    try:
        snapshot = json.loads(row["snapshot_json"])
    except (ValueError, TypeError):
        snapshot = {}
    route = _route_from_row(row, snapshot)
    document = render_document(
        order_ref=row["order_ref"],
        shift_no=shift_no,
        sequence=row["draw_sequence"],
        seed=row["sampler_seed"],
        strategy=row["sampler_strategy"],
        roster_size=row["roster_size"],
        route=route,
        items=updated_items,
        retry_count=int(row["retry_count"]) + 1,
        issued_at=row["issued_at"],
        refreshed_at=now,
    )
    conn.execute(
        """
        UPDATE duty_inspection_orders
           SET status=?, retry_count=retry_count+1, refreshed_at=?, document_md=?
         WHERE shift_no=?
        """,
        (status, now, document, shift_no),
    )
    row = conn.execute(
        "SELECT * FROM duty_inspection_orders WHERE shift_no=?", (shift_no,)
    ).fetchone()
    return _order_view(conn, row, replayed=True)


def retry_shift(conn, body, role):
    return refresh_order(conn, body, role)


def inspect_order(conn, body, role):
    order_ref = body.get("order_ref")
    shift_no = body.get("shift_no") or body.get("shift_id") or body.get("shift")
    if order_ref:
        require_text(body, "order_ref", limit=80)
        row = conn.execute(
            "SELECT * FROM duty_inspection_orders WHERE order_ref=?", (order_ref,)
        ).fetchone()
    elif shift_no:
        if not isinstance(shift_no, str) and not isinstance(shift_no, int):
            raise BusinessError("shift_no expects text or integer", 400, code="invalid_field")
        shift_no = str(shift_no).strip()
        row = conn.execute(
            "SELECT * FROM duty_inspection_orders WHERE shift_no=?", (shift_no,)
        ).fetchone()
    else:
        raise BusinessError("需要 order_ref 或 shift_no", 400, code="invalid_field")
    if row is None:
        raise BusinessError("抽查单不存在", 404, code="order_not_found")
    return _order_view(conn, row, replayed=False, live_annotations=True)


def list_orders(conn, body, role):
    maximum = require_int(body, "limit", 1, 100, default=25)
    status = body.get("status")
    if status is not None:
        require_text(body, "status", limit=40)
        if status not in ("issued", "partially_exempt", "all_exempt"):
            raise BusinessError("status 只能是 issued、partially_exempt 或 all_exempt",
                                400, code="invalid_field")
    clauses = []
    params = []
    if status:
        clauses.append("o.status=?")
        params.append(status)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    params.append(maximum)
    rows = conn.execute(
        f"""
        SELECT o.shift_no, o.order_ref, o.draw_sequence, o.sampler_seed,
               o.sampler_strategy, o.roster_size, o.same_station, o.route_kind,
               o.status, o.retry_count, o.issued_by, o.issued_at, o.refreshed_at,
               (SELECT COUNT(*) FROM duty_inspection_items i
                 WHERE i.shift_no=o.shift_no AND i.status='due') AS due_count,
               (SELECT COUNT(*) FROM duty_inspection_items i
                 WHERE i.shift_no=o.shift_no AND i.status='exempt') AS exempt_count
          FROM duty_inspection_orders o
          {where}
         ORDER BY o.draw_sequence DESC
         LIMIT ?
        """,
        params,
    ).fetchall()
    return {"orders": [dict(row) for row in rows], "count": len(rows)}


# ---------------------------------------------------------------------------
# 性能基准：100 个新班开单，至少 95 张 <= 2ms
# ---------------------------------------------------------------------------

def benchmark_open(conn, iterations=PERF_ITERATIONS, threshold_ms=PERF_THRESHOLD_MS,
                   seed=DEFAULT_SEED, *, prefix=None):
    if not isinstance(iterations, int) or isinstance(iterations, bool) or not 1 <= iterations <= 10000:
        raise BusinessError("iterations must be an integer from 1 to 10000", 400, code="invalid_field")
    threshold_ns = int(threshold_ms * 1_000_000)
    if prefix is None:
        prefix = f"perf-{time.time_ns()}"
    samples_ms = []
    passed = 0
    last_order = None
    for index in range(iterations):
        body = {
            "shift_no": f"{prefix}-{index + 1:03d}",
            "seed": seed,
            "sampler_strategy": STRATEGY_BALANCED,
        }
        started = time.perf_counter_ns()
        last_order = open_shift(conn, body, "operator")
        elapsed_ns = time.perf_counter_ns() - started
        samples_ms.append(elapsed_ns / 1_000_000.0)
        if elapsed_ns <= threshold_ns:
            passed += 1

    ordered = sorted(samples_ms)

    def percentile(value):
        index = min(iterations - 1, max(0, int(round(value * (iterations - 1)))))
        return round(ordered[index], 6)

    required_passed = PERF_REQUIRED_PASSED if iterations == PERF_ITERATIONS else (
        -(-iterations * 95 // 100)
    )
    return {
        "scenario": "64组各8版授权登记时连开新班抽查单",
        "iterations": iterations,
        "threshold_ms": threshold_ms,
        "required_passed": required_passed,
        "passed_within_threshold": passed,
        "pass": passed >= required_passed,
        "min_ms": round(min(samples_ms), 6),
        "median_ms": percentile(0.50),
        "p95_ms": percentile(0.95),
        "p99_ms": percentile(0.99),
        "max_ms": round(max(samples_ms), 6),
        "roster_size": last_order["roster_size"] if last_order else 0,
        "slowest_shift": f"{prefix}-{samples_ms.index(max(samples_ms)) + 1:03d}",
    }


# Descriptive aliases for callers/tests that use alternative domain names.
seed_duty_roster = seed_scenario
create_shift_order = open_shift
create_inspection_order = open_shift
issue_inspection_order = open_shift
open_shift_order = open_shift
retry_inspection_order = refresh_order
retry_shift_order = retry_shift
get_inspection_order = inspect_order
list_inspection_orders = list_orders
list_shift_orders = list_orders
simulate_coverage = coverage_report
run_coverage = coverage_report
benchmark_orders = benchmark_open
draw_duty_groups = sample_groups
sample_duty_groups = sample_groups
