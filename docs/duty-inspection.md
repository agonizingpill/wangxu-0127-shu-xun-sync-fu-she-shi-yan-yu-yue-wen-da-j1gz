# 值班抽查单：两座站 × 32 组 × 8 版授权

值班员每班从两座光束站的课题组授权名册中抽两个不同的有效组，上门核对预约资格。
本功能在既有“束询”版次链、SQLite 持久化、CLI/HTTP 命令表和角色体系上新增
`domain/duty_inspection.py` 与迁移 `domain/migrations/060_duty_inspection.sql`。
`domain/duty.py`、`domain/inspection.py`、`domain/inspections.py`、
`domain/sampling.py`、`domain/roster.py` 均提供同名再导出，便于按不同命名查找。

## 业务口径

- 两座站：`beam-duty-a`（`S1` 一号站）与 `beam-duty-b`（`S2` 二号站）。
- 每站 32 个获准组，共 64 组；组号为 `team-duty-a-01..32`、`team-duty-b-01..32`。
- 每个组通过既有 `teams_revisions` 保留 8 版授权登记（revision 1..8），
  并关联当前有效规程 `policy-duty-a` / `policy-duty-b` 与光束站。
- 每班恰好抽两个**不同的当前有效组**。同站 pair 的路线为
  `same_station_trip`（一次往返查两组）；跨站 pair 为 `split_stations`
  （两人分头去两站，当班可比较两站规程执行差别）。
- 3200 班覆盖契约：每组入选次数必须在 `[60, 140]`。默认 `balanced_match`
  把 64 组按随机完美配对分成每 32 班一个配对块；每个块内每组恰好出现一次，
  所以完整 3200 班 = 100 块，每组恰好 100 次。种子可复现；也可传
  `"sampler_strategy": "uniform_sample"` 使用带种子的独立均匀抽样。
- 性能契约：64 组各 8 版授权（512 条授权修订）时连开 100 个新班单，
  至少 95 张在 2 ms 内开好。`duty.benchmark_open` 输出 min/median/p95/p99/max。
- 抽查单按 `shift_no`（原班号）唯一幂等。重试只刷新原单，不新增订单或明细；
  首发两个组的 ref、名称、站、授权版次和规程修订保存在
  `duty_inspection_items` 与订单 `snapshot_json` 中。
- 签单后收到规程撤回晚到记录时，用既有 `withdraw-policy`（admin）写入撤回修订；
  再调用 `retry-duty-inspection` 按原班号复核。失去资格的原组状态改为
  `exempt`（免查），原因码为 `regulation_withdrawn` 等；原槽位和原名不变。
- 两组都免查时订单状态为 `all_exempt`，响应仍只有首发的两个
  `selected_team_refs`，不抽替补、不新增派单。仅一组失效时为
  `partially_exempt`，另一组仍为 `due`。

## 命令

| 命令 / 别名 | 角色 | 主要入参 | 结果 |
|---|---|---|---|
| `seed-duty-roster` | operator/admin | `{}` | 播种 2 站、2 规程、64 组 × 8 修订和名册表 |
| `list-duty-roster` / `duty-roster` | 全部 | `station_ref?`, `limit?` | 64 组名册及当前有效标记 |
| `duty-coverage` | 全部 | `shifts?`（默认 3200）, `seed?`, `sampler_strategy?` | 每组计数、区间判定、路线分布 |
| `open-duty-inspection`（`create-/issue-`、`open-spot-check`、`open-duty-shift` 等别名） | operator/admin | `shift_no?` 或 `shift_id?`；`order_ref?`；`seed?`；`sampler_strategy?` | 新建或按原班号查回/刷新抽查单 |
| `retry-duty-inspection`（`reissue-`、`retry-spot-check`、`retry-duty-shift`） | operator/admin | `shift_no` | 按原班号重算资格并标记免查 |
| `inspect-duty-inspection` | 全部 | `shift_no` 或 `order_ref` | 原单、两项快照、持久状态和实时资格注释 |
| `list-duty-inspections` | 全部 | `limit?`, `status?` | 班次单据摘要及 due/exempt 计数 |
| `withdraw-policy`（既有命令） | admin | `ref`, `expected_revision`, `reason` | 写入规程撤回晚到记录 |

写命令可带 `Idempotency-Key`；调度层会缓存相同 operation/role/key 的首发结果。
此外，`open-duty-inspection` 本身按 `shift_no` 做业务幂等：不带幂等键的自然重试
或再次调用仍返回同一班单，并刷新免查状态。

## CLI 示例

```sh
# 安装基础 desk 夹具并装载值班名册（写入默认 data/service.sqlite3）
python3 -m app seed --duty-roster

# 3200 班覆盖验收（纯算法回放，不写抽查单）
python3 -m app call duty-coverage --body '{"shifts":3200,"seed":"acceptance"}' --role viewer

# 开第 D-0001 班抽查单
python3 -m app call open-duty-inspection \
  --body '{"shift_no":"D-0001","seed":"morning"}' \
  --role operator --request-key duty-D-0001

# 晚到规程撤回：先查当前修订，再由 admin 撤回该单涉及的规程
python3 -m app call inspect-policy --body '{"ref":"policy-duty-a"}' --role admin
python3 -m app call withdraw-policy \
  --body '{"ref":"policy-duty-a","expected_revision":1,"reason":"签单后规程撤回"}' \
  --role admin

# 按原班号重试：原组仍可查，失效组标为免查
python3 -m app call retry-duty-inspection \
  --body '{"shift_no":"D-0001"}' --role operator
python3 -m app call inspect-duty-inspection \
  --body '{"shift_no":"D-0001"}' --role viewer

# 性能与完整回放
python3 scripts/duty_benchmark.py
python3 scripts/run_duty_acceptance.py --out-dir artifacts
bash scripts/duty_acceptance.sh
```

HTTP 路径与其他业务命令一致：`POST /session` 获取 bearer token，然后
`POST /commands/open-duty-inspection`。请求体上限 256 KiB，成功响应均为 JSON。

## 持久化

新表由 `runtime.storage.initialize` 按迁移文件名顺序自动应用：

- `duty_roster_groups`：64 行名册快照，含站序、组名、8 版登记数和钉住的修订。
- `duty_inspection_orders`：一班一单，`shift_no` 为主键，`order_ref` 唯一，
  `draw_sequence` 唯一；保存抽样种子/策略、路线、状态、重试次数、JSON 快照和 Markdown 单。
- `duty_inspection_items`：每班固定两个槽位，`(shift_no, slot)` 与
  `(shift_no, team_ref)` 均唯一；保存首发组和当前 `due/exempt` 状态、原因码。

每次成功命令仍由 `runtime.dispatch` 在同一事务写 `service_events`；带
`Idempotency-Key` 的变更由 `service_replies` 缓存结果。

## 验收结果

本机标准库 SQLite/Python 3.11 环境中：

- 3200 班默认均衡回放：64 组均为 100 次，`pass=true`。
- 100 张开单基准：通常 100/100 或 99/100 低于 2 ms，p95 约 0.6–1.4 ms。
- 端到端回放 `scripts/run_duty_acceptance.py` 验证同键缓存、自然原班号重试、
  两站规程撤回后两组均 `exempt`、原名不变、订单/明细不重复，并写出
  `artifacts/抽查单.md` 与 `artifacts/duty-inspection.json`。
- `python3 -m pytest -q`：50 个测试全部通过，其中 `tests/test_duty_inspection.py`
  覆盖播种版次、覆盖区间、配对互异、路线、幂等、部分/全部免查、性能和 dispatch 角色。
