-- 060 值班抽查单：两座站各 32 个获准组、每组 8 版授权登记。
-- 抽查单按原班号幂等；单据永久保存首发抽中的两个组，晚到规程撤回只把
-- 已失去资格的明细标为 exempt（免查），绝不另抽顶替组。

CREATE TABLE IF NOT EXISTS duty_roster_groups (
    team_ref TEXT NOT NULL CHECK(length(team_ref) BETWEEN 1 AND 80),
    station_ref TEXT NOT NULL CHECK(length(station_ref) BETWEEN 1 AND 80),
    station_code TEXT NOT NULL CHECK(length(station_code) BETWEEN 1 AND 40),
    station_name TEXT NOT NULL CHECK(length(station_name) BETWEEN 1 AND 120),
    station_slot INTEGER NOT NULL CHECK(station_slot BETWEEN 1 AND 32),
    group_name TEXT NOT NULL CHECK(length(group_name) BETWEEN 1 AND 120),
    authorization_versions INTEGER NOT NULL DEFAULT 8 CHECK(authorization_versions BETWEEN 1 AND 100),
    current_revision INTEGER NOT NULL CHECK(current_revision > 0),
    policy_ref TEXT NOT NULL CHECK(length(policy_ref) BETWEEN 1 AND 80),
    policy_revision INTEGER NOT NULL CHECK(policy_revision > 0),
    PRIMARY KEY (team_ref),
    UNIQUE (station_ref, station_slot),
    FOREIGN KEY (team_ref, current_revision) REFERENCES teams_revisions (ref, revision),
    FOREIGN KEY (policy_ref, policy_revision) REFERENCES policies_revisions (ref, revision)
);
CREATE INDEX IF NOT EXISTS duty_roster_station ON duty_roster_groups (station_ref, station_slot);

CREATE TABLE IF NOT EXISTS duty_inspection_orders (
    shift_no TEXT PRIMARY KEY CHECK(length(shift_no) BETWEEN 1 AND 80),
    order_ref TEXT NOT NULL UNIQUE CHECK(length(order_ref) BETWEEN 1 AND 80),
    draw_sequence INTEGER NOT NULL UNIQUE CHECK(draw_sequence >= 1),
    sampler_seed TEXT NOT NULL CHECK(length(sampler_seed) BETWEEN 1 AND 120),
    sampler_strategy TEXT NOT NULL CHECK(sampler_strategy IN ('balanced_match', 'uniform_sample')),
    roster_size INTEGER NOT NULL CHECK(roster_size >= 2),
    pair_size INTEGER NOT NULL DEFAULT 2 CHECK(pair_size = 2),
    same_station INTEGER NOT NULL CHECK(same_station IN (0, 1)),
    route_kind TEXT NOT NULL CHECK(route_kind IN ('same_station_trip', 'split_stations')),
    station_refs_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'issued'
        CHECK(status IN ('issued', 'partially_exempt', 'all_exempt')),
    retry_count INTEGER NOT NULL DEFAULT 0 CHECK(retry_count >= 0),
    issued_by TEXT NOT NULL CHECK(length(issued_by) BETWEEN 1 AND 80),
    issued_at TEXT NOT NULL,
    refreshed_at TEXT,
    snapshot_json TEXT NOT NULL,
    document_md TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS duty_orders_sequence ON duty_inspection_orders (draw_sequence);
CREATE INDEX IF NOT EXISTS duty_orders_status ON duty_inspection_orders (status);

CREATE TABLE IF NOT EXISTS duty_inspection_items (
    id INTEGER PRIMARY KEY,
    shift_no TEXT NOT NULL REFERENCES duty_inspection_orders (shift_no) ON DELETE CASCADE,
    slot INTEGER NOT NULL CHECK(slot IN (0, 1)),
    team_ref TEXT NOT NULL CHECK(length(team_ref) BETWEEN 1 AND 80),
    team_name TEXT NOT NULL CHECK(length(team_name) BETWEEN 1 AND 120),
    station_ref TEXT NOT NULL CHECK(length(station_ref) BETWEEN 1 AND 80),
    station_code TEXT NOT NULL CHECK(length(station_code) BETWEEN 1 AND 40),
    station_name TEXT NOT NULL CHECK(length(station_name) BETWEEN 1 AND 120),
    policy_ref TEXT NOT NULL CHECK(length(policy_ref) BETWEEN 1 AND 80),
    policy_revision INTEGER NOT NULL CHECK(policy_revision > 0),
    authorization_revision INTEGER NOT NULL CHECK(authorization_revision > 0),
    status TEXT NOT NULL DEFAULT 'due' CHECK(status IN ('due', 'exempt')),
    eligibility_code TEXT NOT NULL DEFAULT 'eligible'
        CHECK(eligibility_code IN (
            'eligible',
            'regulation_withdrawn',
            'regulation_inactive',
            'policy_unavailable',
            'station_unavailable',
            'authorization_withdrawn',
            'authorization_not_allowed',
            'authorization_unavailable'
        )),
    eligibility_reason TEXT NOT NULL DEFAULT '',
    evaluated_at TEXT,
    UNIQUE (shift_no, slot),
    UNIQUE (shift_no, team_ref),
    FOREIGN KEY (team_ref, authorization_revision) REFERENCES teams_revisions (ref, revision),
    FOREIGN KEY (policy_ref, policy_revision) REFERENCES policies_revisions (ref, revision)
);
CREATE INDEX IF NOT EXISTS duty_items_shift ON duty_inspection_items (shift_no, slot);
CREATE INDEX IF NOT EXISTS duty_items_team ON duty_inspection_items (team_ref);
CREATE INDEX IF NOT EXISTS duty_items_status ON duty_inspection_items (status);
