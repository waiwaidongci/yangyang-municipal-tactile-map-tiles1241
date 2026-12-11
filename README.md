# yangyang-municipal-tactile-map-tiles

触觉街区地图的可更换凸纹拼块进入服务后，由触觉地图拼块多路召回流程输出按接缝兼容及材料停售约束筛出的备件组合。 业务对象、数据边界和运维流程见[业务说明](DOMAIN.md)。

## 本地运行

```sh
python3 --version
python3 -m unittest
python3 -m service actions
python3 -m service --db state/demo.sqlite3 demo
python3 -m service --db state/street-demo.sqlite3 demo --scenario fixtures/street-briefing.json
python3 -m service --db state/demo.sqlite3 audit
python3 -m service --db state/demo.sqlite3 snapshot state/demo-backup.sqlite3
python3 -m service inspect-snapshot state/demo-backup.sqlite3
python3 -m service --db state/live.sqlite3 serve
```

使用 Python 3.11.2。已有 pytest 的环境也可以运行 `pytest -q`。`demo` 读取 `fixtures/demo.json` 并校验每一步的响应。首次演示使用新的 SQLite 路径，下一次完整演示可换一个路径。每个业务动作都是 CLI 子命令，可用 `--input` 接收 JSON 文件或标准输入。`snapshot` 如遇同名目标会返回结构化冲突，`inspect-snapshot --sha256` 可核对预期摘要。

`fixtures/street-briefing.json` 回放街道库存异常汇总与联合值班室简报全流程（北/南各一宗材质异常、西街正常、重复巡检单、甲乙丙丁区间权衡、同截单增刊、重试不新增刊期、复查与晚到记录、旧刊上限回读），规则与动作契约见[街道简报操作资料](docs/STREET-BRIEFING.md)。关键入口：

```sh
python3 -m service --db state/live.sqlite3 submit-street-inspection --input inspection.json
python3 -m service --db state/live.sqlite3 street-inventory-summary --json '{}'
python3 -m service --db state/live.sqlite3 issue-street-briefing --input brief.json
python3 -m service --db state/live.sqlite3 read-street-briefing --json '{"issue_no":1}'
```

## 容器运行

```sh
docker compose up -d --build --wait
docker compose exec api python3 -m service demo
docker compose exec api python3 -m service audit
curl -fsS http://127.0.0.1:20006/health
docker compose down
```

Compose 默认绑定本机端口 20006，可用 `API_PORT` 覆盖。`SEARCH_DB` 指定本地 SQLite 路径，容器默认使用 `/data/service.sqlite3`。`docker compose down` 保留命名卷。容器内 CLI 和 HTTP 共享该卷。新库演示前可用 `docker compose exec api python3 -m service --db /data/second-demo.sqlite3 demo` 显式选择另一份数据库。

## 目录结构

```text
service/             业务服务包
  __main__.py       运行 python3 -m service 的入口
  cli.py            argparse 子命令及 JSON 输入
  application.py    事务分发、重试回执和审计记录
  http_api.py       ThreadingHTTPServer 接口与错误响应
  storage.py        建表、SQLite WAL 和事务管理
  maintenance.py   SQLite 快照与摘要校验命令
  snapshot.py      复制已提交状态并原子发布备份文件
  snapshot_report.py  备份完整性、摘要与表行数
  domain/           持久化业务状态、约束和计算
    diagnostics.py     Turn derived invariant violations into replayable opening and closure events.
    dispatches.py      Create recommendations against a precise evidence revision and release only current clean plans.
    inventory.py       Compile source rows into immutable releases and activate them conditionally.
    observations.py    Ingest ordered, immutable snapshots of measurements made during one operation.
    street_inventory.py  街道巡检单、材质异常台账与版本级未结异常汇总（重复单幂等）。
    briefing.py        片区待修街数区间求解、截单快照、刊号签发/回读、增刊与复查跨期约束。
    streets.py         街道值班室工作流的兼容聚合出口。
    tile_layout.py     Place scale-consistent tactile map tiles with complementary seams and traceable lots.
    workflow.py        Connect measured operation evidence to incident reports and live decisions.
tests/               领域规则、持久化、HTTP 与 CLI 的回归测试（含 test_street_briefing.py）
fixtures/            演示步骤及可复用业务示例输入（demo.json 拼片流程、street-briefing.json 街道简报流程）
docs/                API、运维与业务操作步骤（含 STREET-BRIEFING.md）
examples/            可执行的 HTTP 请求样例
Dockerfile           Python 3.11.2 slim 镜像构建
compose.yaml         本机 API 服务、健康检查和 SQLite 命名卷
requirements.txt     依赖清单
pyproject.toml       Python 版本及项目元数据
Makefile             test、demo 和 run 快捷命令
```

## 操作资料

- [HTTP 接口](docs/API.md)与[HTTP 示例请求](examples/actions.http)
- [端到端演示](docs/SCENARIO.md)
- [街道库存异常与联合值班室简报](docs/STREET-BRIEFING.md)
- [备份与恢复](docs/OPERATIONS.md)
