# 请求字段和参照关系

- `beam` 读取 station, energy，关联 无外部记录。示例请求 `{"ref": "beam-7", "station": "B7", "energy": 840}`。
- `policy` 读取 beam_key, edition, active，关联 beams。示例请求 `{"ref": "policy-7", "beam_key": "beam-7", "edition": 3, "active": true, "beams": "beam-7"}`。
- `team` 读取 team, policy_key, allowed，关联 policies。示例请求 `{"ref": "team-7", "team": "氢谱组", "policy_key": "policy-7", "allowed": true, "policies": "policy-7"}`。
- `proposal` 读取 team_key, beam_key, hours，关联 teams, beams。示例请求 `{"ref": "proposal-7", "team_key": "team-7", "beam_key": "beam-7", "hours": 6, "teams": "team-7", "beams": "beam-7"}`。
- `answer` 读取 proposal_key, evidence, cited，关联 proposals。示例请求 `{"ref": "answer-7", "proposal_key": "proposal-7", "evidence": "P7-3", "cited": true, "proposals": "proposal-7"}`。

## 值班抽查命令

- `seed-duty-roster` 无需业务字段，幂等播种两座站 `beam-duty-a`/`beam-duty-b`、两条规程、64 个 `team-duty-{a,b}-01..32`，每组 8 版 `teams_revisions` 和 `duty_roster_groups`。
- `list-duty-roster` 读取 `station_ref?`, `limit?`（1–500，默认 100），返回 64 组、站统计和 `eligible_now`。
- `duty-coverage` 读取 `shifts`（默认 3200）、`seed`（文本或整数）、`sampler_strategy`（`balanced_match` 默认 / `uniform_sample`），返回每组计数、`min_count`、`max_count`、`pass` 和路线分布。
- `open-duty-inspection` 读取 `shift_no` 或 `shift_id`（缺省按序号生成 `shift-NNNN`）、`order_ref?`（默认 `DOI-<shift_no>`）、`seed?`、`sampler_strategy?`；响应含 `order_ref`, `shift_no`, `draw_sequence`, `route`, `selected_team_refs`, `items[].authorization_revision/policy_revision/status/eligibility_code`, `document_markdown`。同一 `shift_no` 再次调用走原单刷新。
- `retry-duty-inspection` 读取 `shift_no`；按当前规程/授权链复核两个快照组，失效项写为 `status="exempt"` 和 `eligibility_code="regulation_withdrawn"` 等，订单状态为 `issued`/`partially_exempt`/`all_exempt`。
- `inspect-duty-inspection` 读取 `shift_no` 或 `order_ref`；返回持久化明细，并附带只读 `live_status/live_code/live_reason`。
- `list-duty-inspections` 读取 `limit?`（1–100）、`status?`，返回班号、单号、路线、重试次数和 due/exempt 计数。
- 规程撤回仍使用既有 `withdraw-policy`，请求 `{"ref":"policy-duty-a","expected_revision":1,"reason":"晚到撤回"}`，仅 admin 可执行。
