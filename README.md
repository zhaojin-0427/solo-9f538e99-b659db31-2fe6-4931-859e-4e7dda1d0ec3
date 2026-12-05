# 道具工坊 · 粘石膏模型派工 API

道具工坊粘接石膏模型：**定位夹只有 1 台、养护托架只有 1 台**。本项目用
FastAPI 实现一套完整派工闭环：

1. 录入最多 **6 道接缝**、每道的**前置缝**，以及**留夹**、**转托**两种做法
   各需几轮干透；
2. 填入**交工轮次（最晚第 16 轮）**与**转托次数上限**；
3. 回包给出限额内的**逐轮工序**、**预计完工轮次**、**转托次数**；
4. 工位**逐轮领单**，到期报**干透**或**延期几轮**；延期继续占用原夹具/托架，
   余下工序按实况重排；
5. 预测赶不上交工轮次时**停派新活**，已在做的工序仍可继续报工；
6. 提供 Docker Compose 一键启动，`/docs` 可直接用同一组接缝试
   **零转托 → 赶工 → 转托后延期**三组动作；`scripts/e2e_check.py` 把同样的
   操作做成了 33 项 HTTP 自动断言。

---

## 1. 轮次与资源模型（重要约定）

- 轮次 `r` 是离散的一轮施工/养护时段，从 **第 1 轮**开始编号。
- 一道工序占用资源的轮次是闭区间 `[start, end]`，时长
  `duration = end - start + 1`；`end` 就是该工序**到期报工轮**。
- 工序在第 `end` 轮报干透/完成后，资源即在该轮末腾出，**下一轮
  （`end + 1`）立刻可以接新活**——没有额外空转轮。
- 前置缝在第 `p` 轮报干透后，后继缝最早第 `p + 1` 轮开工。
- 两种工艺路线（每道缝创建方案时选定一种）：
  - `keep_clamp`（**留夹**）：一道 `keep` 工序全程占用唯一**定位夹**
    `keep_clamp_rounds` 轮，直到干透，转托 0 次。
  - `transfer`（**转托**）：先一道固定 **1 轮**的 `clamp_set` 工序占用定位夹
    （题面“先夹一轮”），下一轮起转唯一**养护托架**，`rack` 工序占用
    `rack_rounds` 轮直到干透，计 **1 次转托**。转托路线总历时
    = `1 + rack_rounds`，其中夹具只占第 1 轮，之后可接别的缝。
- 资源容量：`clamp`、`rack` 各自每轮至多一道工序（排程器强制区间不重叠）。

---

## 2. 快速启动

### 方式 A：Docker Compose（题面要求）

```bash
docker compose up --build
# 服务：http://localhost:8000
# 交互文档：http://localhost:8000/docs
# 健康检查：http://localhost:8000/health
```

`docker-compose.yml` 定义单服务 `workshop-api`，映射 8000 端口，内置
`python urllib` 健康检查（镜像基于 `python:3.11-slim`，无需在镜像里装 curl）。
停止：`docker compose down`。

> 本仓库在交付沙箱中开发时，沙箱**没有 Docker 守护进程/CLI，且禁止用户
> 命名空间**，因此未能在沙箱内实际执行 `docker compose up`；Dockerfile 与
> compose 文件已做 YAML/语法核对，运行依赖在本地用同版本
> FastAPI 0.115.14 / Pydantic 2.14.4 / Uvicorn 0.34.3 完整验证（见第 6 节）。
> 在装有 Docker 的环境执行上面的命令即可验收；也可直接跑
> `BASE_URL=http://localhost:8000 python3 scripts/e2e_check.py` 对容器做自检。

### 方式 B：本地虚拟环境

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt          # 运行依赖（已固定验证版本）
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

一键自测（pytest + 临时起服务 + HTTP e2e）：

```bash
pip install -r requirements-dev.txt
bash scripts/selftest.sh
```

若服务已在运行（如 Compose）：

```bash
BASE_URL=http://localhost:8000 python3 scripts/e2e_check.py   # 仅需 Python 标准库
```

---

## 3. 在 `/docs` 用同一组接缝试三组动作

打开 `http://localhost:8000/docs`。为避免手填，`GET /api/demo/scenarios`
直接返回下面这组 **6 道接缝**和三个可粘贴的请求体（Swagger 里也可先调
该接口复制）。

| 接缝 | 名称 | 前置缝 | 留夹轮数 `keep_clamp_rounds` | 转托后托架轮数 `rack_rounds` |
|------|------|--------|------------------------------|-------------------------------|
| S1 | 底座接缝 | — | 3 | 2 |
| S2 | 左拼缝 | S1 | 4 | 2 |
| S3 | 右拼缝 | S1 | 2 | 3 |
| S4 | 主模合缝 | S2,S3 | 3 | 1 |
| S5 | 细部接缝 | S4 | 2 | 2 |
| S6 | 收口接缝 | S4 | 2 | 2 |

三组请求只改 `deadline_round` 与 `max_transfers`，`seams` 完全相同：

| 场景 | `deadline_round` | `max_transfers` | 排程结果（已实测） |
|------|------------------|-----------------|--------------------|
| 试一 零转托 `zero-transfer` | 16 | 0 | 全部留夹，**第 16 轮完工，转托 0** |
| 试二 赶工 `rush` | 11 | 3 | 选用 S2/S4/S6 转托（**3 次**），**第 11 轮完工** |
| 附 极限赶工 `rush-beyond-cap` | 10 | 3 | 限额内最短仍为 11 → `feasible=false`，如实回报 |
| 试三 转托后延期 `transfer-delay` | 12 | 4 | 基线选用 S2/S6 转托（2 次），第 12 轮完工；随后演练延期 |

### 试一：零转托

`POST /api/plans` 粘贴 `zero-transfer` 的 request。回包关键字段：

- `transfer_count = 0`、`expected_finish_round = 16`、`feasible_at_creation = true`；
- `rounds` 是 16 轮逐轮表，每轮 `clamp` 有票、`rack` 恒为 `null`：
  S1 占 1–3 轮 → S2 占 4–7 → S3 占 8–9 → S4 占 10–12 → S5 占 13–14 →
  S6 占 15–16（唯一夹具紧凑串行，腾出当轮即可被下一道使用）。

然后在 `/docs` 里按轮次循环：
`POST /api/plans/{plan_id}/rounds/{r}/claim`（r=1…16）→ 对 `due_round == r`
的票调 `POST /api/plans/{plan_id}/reports`，body
`{"round": r, "seam_id": "Sx", "result": "dry"}`。最后 `GET /api/plans/{id}`
可见 `status=completed`、6 缝全部 `dry`、`forecast_finish_round=16`。

### 试二：赶工

粘贴 `rush` 请求（交工 11 轮、转托上限 3）。排程器在限额内优先选转托最少
且工期最短的路线，得到 S2/S4/S6 转托、11 轮完工：

| 轮 | 定位夹 `clamp` | 养护托架 `rack` |
|----|----------------|-----------------|
| 1–3 | S1 `keep`（due 3） | — |
| 4 | S2 `clamp_set`（仅 1 轮，due 4） | — |
| 5–6 | S3 `keep`（due 6） | S2 `rack`（due 6） |
| 7 | S4 `clamp_set`（due 7） | — |
| 8 | — | S4 `rack`（due 8，仅 1 轮） |
| 9 | S6 `clamp_set`（due 9） | — |
| 10–11 | S5 `keep`（due 11） | S6 `rack`（due 11） |

可见夹具在第 4 轮夹完 S2 后立即于第 5 轮接 S3；托架与夹具并行，关键路径
被压缩到 11 轮。逐轮领单/报干走完全程后 `status=completed`、
`transfers_done=3`。

> 若把交工改成第 10 轮（`rush-beyond-cap`），回包 `feasible=false`、
> `expected_finish_round=11`、方案初始 `status=halted`——API 不会假装能赶上。

### 试三：转托后延期（核心演练）

粘贴 `transfer-delay` 请求（交工 12、上限 4）。基线逐轮表如上一节的 C 案
（S2 转托在第 4 轮夹固、第 5–6 轮托架养护，第 6 轮到期；S6 同理在
10–12 轮）。按下面的节奏操作（`scripts/e2e_check.py` 已自动化同一序列）：

1. 第 1–5 轮正常 `claim` + 对到期票报 `dry`（第 3 轮报 S1；第 4 轮报
   S2 的 `clamp_set`——这表示夹固完成、已转托架，`transfers_done` 变 1）。
   第 5 轮领出 S3 `keep` 与 S2 `rack` 两张新票，二者都在第 6 轮到期，
   第 5 轮无需报工。
2. **第 6 轮** `claim` 后有两张到期票：夹具上 S3 `keep`（due 6）与托架上
   S2 `rack`（due 6）。先报 S3 `dry`，再对 S2 报延期：
   ```json
   POST /api/plans/{plan_id}/reports
   {"round": 6, "seam_id": "S2", "result": "delay", "delay_rounds": 3}
   ```
3. 回包立即给出：S2 托架工序新到期轮 **9**（继续占着托架 7–9 轮）、
   重排后 `forecast_finish_round=15`（> 交工 12）、`halted=true`。
   服务端事件流写入 `halt`（第 6 轮）。
4. 第 7、8、9 轮 `claim`，托架票都是 S2 的 `continue`（延期续占原托架）；
   第 9 轮对 S2 报 `dry`。此时已开工的 S1/S2/S3 全部收尾，而 S4/S5/S6
   从未开工 → 方案 `status=closed`，`seam_states` 中三者仍为 `pending`。
5. 再领第 10 轮：`clamp/rack` 均为 `null`，`suppressed` 列出被压制的
   `S4#keep`（含原计划区间与停派原因）——**停派新活，在做的已报工收尾**。

---

## 4. API 一览

所有请求/响应均为 JSON；交互文档见 `/docs`（含字段中文说明与示例）。

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/health` | 健康检查与限额常量 |
| GET | `/api/demo/scenarios` | 同一组 6 接缝 + 三组试玩请求体 |
| POST | `/api/plans` | 创建方案；body 为 `PlanCreate`，201 返回完整方案（含 `rounds`） |
| GET | `/api/plans` | 方案摘要列表 |
| GET | `/api/plans/{plan_id}` | 方案完整实况：基线/实况逐轮表、领单快照、工序状态、事件、报工记录 |
| POST | `/api/plans/{plan_id}/rounds/{round_no}/claim` | 逐轮领单，返回本轮夹具/托架工单；已领轮重放返回原快照（`replay=true`） |
| POST | `/api/plans/{plan_id}/advance` | 领取 `next_claim_round`（便捷封装） |
| POST | `/api/plans/{plan_id}/reports` | 到期报工：`result="dry"` 或 `"delay"`（delay 必带 `delay_rounds>=1`） |

`POST /api/plans` 请求体：

```json
{
  "name": "演示·转托后延期",
  "deadline_round": 12,            // 1..16（最晚第16轮）
  "max_transfers": 4,              // 0..6 转托次数上限
  "seams": [
    {"id": "S1", "name": "底座接缝", "predecessors": [],
     "keep_clamp_rounds": 3, "rack_rounds": 2}
    // ... 最多 6 道；id 唯一、前置必须存在且无环；轮数 1..32
  ]
}
```

方案回包常用字段：`plan_id`、`status`、`feasible_at_creation`、
`halted`、`halt_round`、`halt_reason`、`deadline_round`、`max_transfers`、
`expected_finish_round`（基线预计完工）、`forecast_finish_round`（按实况重排）、
`transfer_count`（计划转托）、`transfers_done`（已实际转托）、`routings`
（每缝选定路线）、`rounds`/`baseline_rounds`（限额内逐轮工序）、
`live_rounds`（最新重排逐轮预测）、`claims`（各轮领单快照）、
`seam_states`、`op_states`、`outstanding_reports`、`events`、`reports`。

错误响应统一为 `{"detail": {"code": "...", "message": "..."}}`：

| HTTP | code | 触发条件 |
|------|------|----------|
| 422 | （Pydantic） | 轮次/数量越界、字段类型错误等 |
| 422 | `INVALID_SEAMS` | 接缝 id 重复、前置不存在、自前置、前置环 |
| 422 | `DELAY_ROUNDS_REQUIRED` | `result=delay` 未给 `delay_rounds` |
| 404 | `PLAN_NOT_FOUND` | 方案 id 不存在 |
| 409 | `ROUND_OUT_OF_ORDER` | 跳轮领单（响应带 `next_claim_round`） |
| 409 | `REPORTS_PENDING` | 上一轮到期票未报齐就领下一轮（响应带待报明细） |
| 409 | `REPORT_ROUND_NOT_CLAIMED` | 对尚未领到的轮次报工 |
| 409 | `NO_DUE_REPORT` | 该缝在指定轮没有到期工序（响应带当前到期信息） |

---

## 5. 排程与运行时机制（代码地图）

```
app/
  schemas.py    # Pydantic 模型、轮次约定与字段约束（6 缝 / 交工≤16）
  scheduler.py  # 纯函数排程引擎：DAG 校验、路线枚举(≤2^6)、
                # 固定路线的拓扑顺序 DFS + 资源区间最早插入（精确最小工期）、
                # 逐轮表展开、运行期 fixed/completed/min_start 重排
  store.py      # Workshop 内存仓库 + 状态机：建方案、逐轮领单、报工、
                # 延期续占、实况重排、halt/closed 流转、事件与序列化
  demo.py       # 同一组演示接缝与三组 /docs 试玩请求（含延期演练参数）
  errors.py     # ApiError(code,status,message)
  main.py       # FastAPI 路由、异常处理、CORS、/ -> /docs 重定向
tests/          # test_scheduler.py（7 项纯引擎）+ test_api.py（9 项 TestClient 全链路）
scripts/
  e2e_check.py  # 纯标准库 HTTP 端到端自检（33 断言），可打 Compose 服务
  selftest.sh   # 一键：pytest + 起 uvicorn + e2e
Dockerfile      # python:3.11-slim + 固定依赖 + healthcheck
docker-compose.yml
```

关键算法说明：

- **基线选路**：枚举所有不超过 `max_transfers` 的路线组合（最多 64），
  对每条路线用 DFS 枚举就绪工序的派发顺序、每个工序按最早可行轮插入
  夹具/托架区间——顺序枚举覆盖资源争用的全部可能次序，故固定路线得到的是
  最小完工轮次。选择策略：交工轮次内可行的方案中取 `(转托次数↑, 完工轮次↑)`
  最小者；都不可行时取限额内工期最短者并标记 `feasible=false`。
- **运行期重排**：每次报工后，已开工未完成工序作为 `fixed` 区间（延期只推后
  其 `end`，资源继续被占），已完成工序作为 `completed` 放行前置；待排工序
  以 `min_start = next_claim_round`（车间时钟下界，不能排进已领轮次）重新
  求解，并合并已完成工序的实际区间用于逐轮表。
- **停派判定**：重排预测 `forecast_finish_round > deadline_round` 即
  `halted`；领单时对“未开工缝的首道工序”（`keep`/`clamp_set`）发压制明细、
  不发票；已开工缝的后续工序（如转托后的 `rack`）与跨轮 `continue` 票照常
  发放和报工。已开工缝全部收尾而仍有从未开工缝时方案转 `closed`；所有缝
  干透则 `completed`。

---

## 6. 自测结果（本环境实测）

- `pytest tests -q`：**16 passed**（7 个排程引擎用例 + 9 个 API 全链路用例；
  覆盖重复/缺失/环校验、零转托串行、转托夹具仅占 1 轮且托架并行、前置
  下一轮开工、限额选路、延期重排时钟锚点，以及三组场景的 TestClient 循环、
  乱序/屏障/重放/重复报工/404/422）。
- `bash scripts/selftest.sh`（脚本自建临时 uvicorn）：pytest 16 passed 后，
  `python3 scripts/e2e_check.py` 对真实 HTTP 服务输出
  **`自检结果：33 通过 / 0 失败`**，关键断言全部符合预期：
  - 零转托：201、`transfer_count=0`、`expected_finish_round=16`、16 轮表
    全程无托架票、循环后 `completed`、6 缝全 `dry`；
  - 赶工：`finish=11`、`transfer_count=3` 且 ≤ 上限、逐轮表含托架并行、
    全程 `completed`、`transfers_done=3`、S2 第 4 轮为 1 轮 `clamp_set`；
  - 极限赶工：`feasible=false` 且最优工期 11；
  - 转托后延期：第 6 轮 S2 托架延 3 → 新到期 9、预测 15、`halt_round=6`、
    第 7–9 轮托架 `continue` 续占、第 9 轮 S2 报干、方案 `closed`、
    S4/S5/S6 保持 `pending`、第 10 轮领单返回空票与 `suppressed=['S4']`；
  - 边界：交工 17 轮/7 道接缝 → 422；前置环 → 422 `INVALID_SEAMS`；
    未知方案 → 404。
- `/docs`（Swagger UI）与 `/openapi.json` 均实测 200，8 个路径全部注册。
- 依赖版本固定在 `requirements.txt`（fastapi 0.115.14、uvicorn 0.34.3、
  pydantic 2.14.4），与上述测试环境一致。

复现实验：

```bash
# 一键（会自动建 .venv 或使用系统已装依赖的 Python）
bash scripts/selftest.sh

# 或先 docker compose up --build，再：
BASE_URL=http://localhost:8000 python3 scripts/e2e_check.py
```

---

## 7. 本次改动核对

仓库初始提交 `b727d32` 为空归档提交（无任何文件），本次全部为新增：

| 路径 | 内容 |
|------|------|
| `app/schemas.py` | 请求/响应模型、字段约束与轮次语义文档 |
| `app/scheduler.py` | DAG 校验、路线枚举、精确排程 DFS、逐轮表、运行期重排 |
| `app/store.py` | 方案仓库与领单/报工/延期/停派状态机、序列化与事件 |
| `app/demo.py` | 同一组 6 接缝与三组 `/docs` 试玩请求、延期演练参数 |
| `app/errors.py` | 统一 API 错误类型 |
| `app/main.py` | FastAPI 应用与 8 个路由、异常处理、CORS、`/`→`/docs` |
| `tests/` | 16 个 pytest 用例（引擎 + TestClient 全链路） |
| `scripts/e2e_check.py` | 33 项纯标准库 HTTP 端到端断言 |
| `scripts/selftest.sh` | 一键自测编排 |
| `Dockerfile` / `docker-compose.yml` / `.dockerignore` | Compose 启动与健康检查 |
| `requirements.txt` / `requirements-dev.txt` / `.gitignore` | 依赖与忽略规则 |
| `README.md` | 本交付说明 |

工作区改动尚未执行 git commit（按约定仅在用户要求时提交）。

## 8. 待补事项 / 已知限制

1. **Docker 实机验收待做**：开发沙箱无 Docker 守护进程且禁用户命名空间，
   未能在此真正 `docker compose up --build`；compose/Dockerfile 按标准编写、
   依赖已固定并在同版本 Python 环境验证。请在有 Docker 的机器上执行
   `docker compose up --build` 后用 `scripts/e2e_check.py` 复核。
2. **内存存储**：方案保存在单进程内存（单 worker），容器重启即丢失；
   多 worker/多副本或持久化需要换 SQLite/Postgres + 跨进程锁（状态机已
   集中在 `Workshop`，替换仓库层即可）。
3. **无鉴权与多租户**：当前为工坊内部演示 API，未加认证/权限与操作审计
   导出（事件流已结构化记录，可接审计）。
4. **路线在创建时确定**：运行期只重排时间与派发顺序，不支持把未开工缝从
   留夹中途改成转托（转托上限按创建方案计数；如需动态改路，可在重排器中
   加入路线重选并校验剩余转托额度）。
5. **严格逐轮屏障**：领第 `r` 轮前要求第 `r-1` 轮到期报工齐备；若实际
   工位允许“先领下一轮、后补报”，可把屏障改为警告/可配置模式。
6. **无图形前端**：交互入口为 `/docs` 与脚本；如需看板可基于
   `live_rounds`/`claims`/`events` 加一个逐轮甘特页面。
7. 防御性上限：单工序轮数 ≤32、单次延期 ≤64、报工轮次 ≤1000；如有更长
   工艺可在 `app/schemas.py` 调整。
