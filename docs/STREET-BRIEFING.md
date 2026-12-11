# 街道库存异常汇总与联合值班室简报

本模块在触觉地图拼片召回服务同一套 CLI / HTTP / SQLite 入口上，增加
**街道级巡检单、库存未结异常汇总**与**街道联合值班室简报签发**能力。
全部动作仍是 `python3 -m service <action> --json ...` 或
`POST /v1/actions/<action>`，标准库实现，状态落在同一个 SQLite 数据库。

## 1. 两类数据边界

| 数据 | 位置 | 可见入口 |
| --- | --- | --- |
| 巡检单、逐宗材质异常、内部未结总数、截单真实街态 | 值班室内部 | `submit-street-inspection`、`street-inventory-summary`、`inspect-street-briefing`（含 `true_counts`/`street_states`） |
| 各期简报：刊号、截单时刻、签发人、公开复查街名、片区划分与刊出范围 | 公开 | `read-street-briefing`、`list-street-briefings`、签发响应中的 `bulletin` |

联合值班室只关心**每个片区有几条街待修**：一条街无论有几宗材质异常，
在简报计数里都只算一条（`needs_repair = open_anomalies > 0`）。

## 2. 库存异常汇总（修复后的口径）

### 提交巡检单

`submit-street-inspection`（别名 `record-street-inspection`、
`submit-inspection-form`、`ingest-street-inspection`、
`receive-inspection-sheet`；也接受中文字段名 `巡检单号/街/异常` 等）：

```json
{
  "form_id": "north-form-1",
  "street": "北街",
  "inventory_version": 1,
  "revision": 1,
  "observed_at": 1796846400,
  "inspector": "值班员-甲",
  "anomalies": [
    {"anomaly_id": "north-material-1", "rule": "material_reconciliation",
     "subject": "north-map-tile-1", "residual": 1,
     "evidence": {"declared_material": "resin", "measured_material": "rubber"}}
  ]
}
```

- `anomalies` 为空数组表示该街本次巡检正常（如西街）。
- 同一 `form_id` 且内容相同的重复提交是**重放**，返回 `replayed: true`，
  不新增、不覆盖、不清零任何异常；同一 `(street, revision)` 不同内容返回
  `409 form_revision_conflict`；同一 `form_id` 不同内容返回
  `409 form_conflict`。
- 新单号但内容与上次相同的巡检单（“又交了一张相同的巡检单”）只会成为
  一份不可变新单，异常台账按稳定 `anomaly_id` 计未结数，不会把其他街的
  异常冲掉。

### 内部汇总

`street-inventory-summary`（别名 `inventory-anomaly-summary`、
`list-street-anomalies`、`street-anomaly-summary`、`inventory-anomalies`）：

```json
{
  "inventory_version": 1,
  "total_open_anomalies": 2,
  "street_count": 3,
  "streets_with_repair": 2,
  "scope_street": null,
  "streets": [
    {"street": "北街", "open_anomalies": 1, "needs_repair": true, "latest_form_id": "north-form-1", "latest_revision": 1},
    {"street": "南街", "open_anomalies": 1, "needs_repair": true},
    {"street": "西街", "open_anomalies": 0, "needs_repair": false}
  ],
  "anomalies": [ ... ]
}
```

**口径保证**：`total_open_anomalies` 永远是该库存版本下**全部街道的全部
未结异常**。传 `{"street": "西街"}` 或只看最近一条街时，只有 `streets`、
`anomalies` 与 `street_scope` 被收窄，`total_open_anomalies` 仍为 2。

既有动作 `list-inventory-incidents`（触觉测量帧流口径）同步修复：
`limit` 只分页返回的流列表，总数覆盖该库存版本的全部最新帧；
`{"limit": 1}`、`{"stream": "..."}` 同样返回版本级总数。

性能：汇总为带索引的单条聚合查询；三条街、两名值班员各查十次共 20 次
进程内/HTTP 查询，实测中位约 2–5 ms，20 次全部低于 80 ms
（回归测试 `tests/test_street_briefing.py` 断言至少 19/20）。

## 3. 签发简报

### 请求

`issue-street-briefing`（别名 `sign-street-briefing`、
`publish-street-briefing`、`issue-briefing`、`sign-briefing`）：

```json
{
  "signing_key": "night-material-supplement",
  "issuer": "联合值班室",
  "cutoff_at": 1796846400,
  "kind": "supplement",
  "reinspected": ["西街"],
  "inventory_version": 1,
  "districts": [
    {"district": "夜班甲丁巡查", "streets": ["甲", "丁"]},
    {"district": "材料站乙丙丁备料", "streets": ["乙", "丙", "丁"]}
  ]
}
```

- `districts` 按签发人圈定片区的**先后顺序**给出；也接受
  `{"片区名": ["街", ...]}` 对象形态与中文字段名。一条街可同时属于多个
  片区；同一片区内街名不可重复；一期最多 20 个片区、每片区最多 60 街。
- `cutoff_at` 为截单时刻（Unix 秒）。同一截单时刻的两班增刊使用相同
  `cutoff_at`，共享同一组街态变量；不同截单时刻构成新的期次纪元。
- `reinspected` 是本期**公开**的复查街名；未列出的街按“沿用原状”与上一
  纪元合并为同一变量，列出的街作为新的二元状态（复查结果仍留在值班室，
  不公开）。
- 街态真值默认由该库存版本已提交巡检单推导；也可用 `street_states`
  （街→0/1）在纯演练/样例中直接给定。
- `signing_key` 是业务幂等键（建议由签发方提供，如班次+截单+片区摘要）；
  省略时按规范化请求内容派生 `auto:` 键。同一键（或同一内容的重试）返回原
  刊号且 `replayed: true`，不新增一期；同键不同内容返回
  `409 signing_key_conflict`。巡检单以 `form_id`（及 `(street,revision)`
  内容摘要）做同样的幂等。并发同键重试由 SQLite `BEGIN IMMEDIATE` 事务与
  唯一约束串行化，只生效一次。CLI 的 `--request-id`/HTTP
  `Idempotency-Key` 走服务既有的回执机制（仅对显式登记的可重放动作生效），
  街道流程的重试保证不依赖它。

### 区间如何算出

服务把“此前全部刊出的范围 + 本期各片区范围”建成二元街态约束系统
（每个片区约束 `lo ≤ Σ x_s ≤ hi`，精确数即 `lo=hi`；跨期未复查街加
等同链）。签发算法从最宽的 `[0, 街数]` 出发，按片区圈定顺序逐区把端点
向**含真数的最窄方向**单步收拢；每一步都用 DFS 验证：

1. 整个约束系统仍可满足（范围与此前所有刊数合得上、且含真数）；
2. 截单时刻每条街在可行世界中都同时存在 `待修(x=1)` 与
   `无须维修(x=0)` 两种解释。

一轮结束后再做坐标不动点扫描，直到任何片区都不能在**不放宽其他片区**的
情况下再缩小——这正是“还能再缩小就还没到签发的时候”。若历史刊数已
强制某条街状态，签发返回 `409 briefing_deniability_failed`。

纯求解器可直接调用 `service.domain.briefing.solve_same_cutoff` 或动作
`plan-street-briefing`（只演练不落库，别名 `solve-street-briefing`、
`preview-briefing`、`compute-briefing-ranges`）。

### 甲乙丙丁算例

真值：甲、丙待修（`甲=1 乙=0 丙=1 丁=0`）。早报已刊
`{甲,乙}` 恰有 1 条待修：`x甲+x乙=1`。同一截单时刻新圈两个片区，
按题目叙述顺序（夜班 `{甲,丁}` 在前，材料站 `{乙,丙,丁}` 在后）：

- 夜班片区可收到准数 **`[1,1]`**（夜班按 1 辆车定车次）；
- 材料站片区最窄的保两种解释的范围为 **`[1,2]`**，须按上限 **2** 留料。

若签发顺序反过来（材料站片区先收紧），则材料站拿到准数 `[1,1]`，
夜班片区为 `[0,2]`，夜班按上限 **2** 备车。两套结果都由
`tests/test_street_briefing.py` 固定。若在早报约束上把两个新片区都刊成
准数，则约束唯一确定四条街状态，违反“每条街两种解释”，算法不会签发。

### 响应与回读

签发响应（值班室视角，含内部真值）关键字段：

```json
{
  "issue_no": 2,
  "issue_label": "第2期",
  "cutoff_at": 1796846400,
  "issuer": "联合值班室",
  "kind": "supplement",
  "reinspected": ["西街"],
  "ranges": {"夜班甲丁巡查": [1, 1], "材料站乙丙丁备料": [1, 2]},
  "districts": [
    {"position": 1, "district": "夜班甲丁巡查", "streets": ["甲", "丁"],
     "lo": 1, "hi": 1, "exact": true, "range": [1, 1], "range_text": "1", "upper_bound": 1},
    {"position": 2, "district": "材料站乙丙丁备料", "streets": ["乙", "丙", "丁"],
     "lo": 1, "hi": 1, "exact": false, "range": [1, 2], "range_text": "1–2", "upper_bound": 2}
  ],
  "true_counts": {"夜班甲丁巡查": 1, "材料站乙丙丁备料": 1},
  "street_states": {"甲": 1, "乙": 0, "丙": 1, "丁": 0},
  "two_explanations": {"甲": {"needs_repair_possible": true, "no_repair_possible": true}, ...},
  "bulletin": "第2期街道联合值班室简报｜...\n片区1「夜班甲丁巡查」（甲、丁）待修街数：1\n..."
}
```

公开回读 `read-street-briefing`（别名 `get-street-briefing`、
`briefing-by-issue`、`read-briefing`、`get-briefing-issue`；
入参 `{"issue_no": 2}` 或中文 `{"刊号": "第2期"}`）只返回刊号、截单、
签发人、复查街名、片区划分与**当时刊出的原范围**（含 `upper_bound` 与
`bulletin` 文本），不含 `true_counts/street_states`。内部详情用
`inspect-street-briefing`。`list-street-briefings`
（别名 `briefing-history`、`list-briefings`）列全部刊期。

### 跨期与晚到记录

- 截单后才入库的巡检记录不进入当期快照，只在下一期生效；每期快照
  （`briefing_street_snapshot`）与片区原数（`briefing_districts`）不可变。
- 下一期请求的 `reinspected` 公布复查街名；未复查街沿用旧纪元状态。
- 旧刊号永远照其当时上限备料：例如第 1 期刊 `[2,2]`，即使第 2 期真值
  变为三街全待修且新范围为 `[2,3]`，材料站凭 `issue_no=1` 回读仍取
  `upper_bound=2`。
- 两班在同一截单时刻并发提交增刊时，事务串行分配刊号；后签者的求解器
  能看到先签者已提交的全部刊数并在此基础上收紧，测试
  `test_concurrent_same_cutoff_supplements_stay_consistent` 用双线程验证
  两期都与累计公开约束合得上且每条街仍有两种解释。

## 4. 一键演示

```sh
python3 -m service --db state/street-demo.sqlite3 demo \
  --scenario fixtures/street-briefing.json
```

该脚本按题目顺序回放：北/南各一宗材质异常、西街正常 → 汇总报 2；
西街重复单不改变总数；甲乙丙丁早报 + 同截单增刊的 `[1,1]`/`[1,2]`
权衡；重试同键不新增刊期；三街首期准数 2、西街晚到复查后二期
`[2,3]`；旧刊回读与 404。共 20 步，每步校验期望字段。

HTTP 示例见 `examples/actions.http` 末尾“街道值班室简报”一节；
完整规则回归见 `tests/test_street_briefing.py`。
