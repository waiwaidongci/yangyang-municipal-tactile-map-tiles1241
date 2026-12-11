# HTTP 接口

| 方法 | 路径 | 响应 |
| --- | --- | --- |
| GET | /health | 数据库就绪状态与 WAL 模式 |
| GET | /v1/actions | 可执行的业务动作名 |
| POST | /v1/actions/{action} | 执行 JSON 对象并返回 result 及 replayed |
| GET | /v1/audit?limit=25 | 最近已提交动作，limit 可取 1–100 |

POST 请求使用 application/json 和固定 Content-Length，最多 256 KiB。错误返回
`{"error":{"code":"…","message":"…"}}`。400 表示请求格式错误，404 表示路由或动作
不存在，409 表示状态冲突，422 表示业务参数非法，503 表示暂时不可用。

只有明确声明可重放的动作才使用 Idempotency-Key。业务读取始终重新读取状态或权限。
审计接口只返回动作、时间和输入摘要。

## 街道库存异常与联合值班室简报

业务说明、区间求解规则与甲乙丙丁算例见 [街道简报操作资料](STREET-BRIEFING.md)。
下列动作同样通过 `POST /v1/actions/{action}` 调用，CLI 同名子命令为
`python3 -m service <action> --json '<JSON>'`。

| 动作 | 用途 | 关键响应字段 |
| --- | --- | --- |
| `submit-street-inspection` | 提交/重放街道巡检单与材质异常（别名 `record-street-inspection`、`submit-inspection-form` 等） | `replayed`、`street_open_anomalies`、`needs_repair`、`revision` |
| `street-inventory-summary` | 本版库存全部未结异常汇总；`street` 只收窄明细，`total_open_anomalies` 始终为版本总数（别名 `inventory-anomaly-summary`、`list-street-anomalies`） | `total_open_anomalies`、`streets_with_repair`、`streets`、`anomalies`、`street_scope` |
| `street-duty-state` | 各街截单/当前待修状态（0/1 与中文标签） | `streets[].state`、`state_label` |
| `plan-street-briefing` | 不落库预演本期各片区可刊最窄区间（别名 `solve-street-briefing`、`preview-briefing`） | `ranges`、`planned`、`two_explanations` |
| `issue-street-briefing` | 签发一期简报；`signing_key`/幂等键保证重试不新增刊期（别名 `sign-street-briefing`、`publish-street-briefing`、`issue-briefing`） | `issue_no`、`ranges`、`districts[].lo/hi/exact/range_text/upper_bound`、`bulletin`、内部字段 `true_counts`、`street_states` |
| `read-street-briefing` | 凭刊号公开回读签发时片区与原范围（别名 `get-street-briefing`、`briefing-by-issue`、`read-briefing`） | `issue_no`、`cutoff_at`、`reinspected`、`districts`、`ranges`、`bulletin` |
| `inspect-street-briefing` | 值班室内部回读，额外含 `true_counts` 与 `street_states` | 同上加内部真值 |
| `list-street-briefings` | 刊期列表（别名 `briefing-history`、`list-briefings`） | `total_issues`、`issues[]` |

`list-inventory-incidents` 已修正为版本级汇总：`limit` 只分页
`streams_with_incidents`，`total_open_incidents` 覆盖该库存版本全部最新
测量流；可选 `stream`/`street` 过滤单个街道流而不改变总数。

公开回读另提供只读 GET 路由（返回简报对象本身，不包 `result` 信封）：

| 方法 | 路径 | 响应 |
| --- | --- | --- |
| GET | `/v1/briefings?limit=25` | `list-street-briefings` 的结果 |
| GET | `/v1/briefings/{issue_no}` | 公开简报（刊号、片区原范围、复查街名、bulletin）；不存在返回 404 `briefing_unknown` |

街道动作的输入字段同时接受任务叙述中的中文别名（如 `巡检单号`、`街`、
`异常`、`签发人`、`截单时刻`、`复查街名`、`刊号`）。
端到端回放：`python3 -m service --db state/street-demo.sqlite3 demo --scenario fixtures/street-briefing.json`。

