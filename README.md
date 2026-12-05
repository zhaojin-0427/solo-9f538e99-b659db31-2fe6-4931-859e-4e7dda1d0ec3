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
   **从未领过开工票的缝整缝列为停派——其夹固/留夹/托架各道工序一律不得
   领单、报工或占用夹具与托架**（含“夹固票被压制后却领到托架票”的缺陷修复）；
6. 提供 Docker Compose 一键启动，`/docs` 可直接用同一组接缝试
   **零转托 → 赶工 → 转托后延期 → 开单即停 → 中途停派收尾**五组动作；
   `scripts/e2e_check.py` 把同样的操作做成了 **54 项** HTTP 自动断言，
   `scripts/demo_halt_flows.py` 另对停派修复双演示做 **31 项**核对。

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

> 本仓库在交付沙箱中开发时，沙箱**没有 Docker 守护进程/CLI（仅有
> `/usr/sbin/docker-init`）、无 `/var/run/docker.sock`，且禁止用户命名空间**
> （`unshare -U` 被拒），因此未能在沙箱内实际执行 `docker compose up`。
> 已完成的等价核对：① 下载 Compose v2.32.4 独立二进制执行
> `docker-compose -f docker-compose.yml config`，YAML/插值/端口/健康检查
> 渲染全部通过（exit 0）；② 用与镜像完全相同的固定版本
> （fastapi 0.115.14 / pydantic 2.14.4 / uvicorn 0.34.3）在干净
> `--target` 目录复现 `pip install -r requirements.txt`，并按镜像布局
> （仅 `requirements.txt` + `app/`）以容器同款命令
> `uvicorn app.main:app --host 0.0.0.0 --port 8000` 启动，
> `/docs`、`/openapi.json`、`/health` 均 200，54 项 e2e 与 31 项演示断言
> 全部通过（见第 6、9 节）。在装有 Docker 的环境执行上面的命令即可验收；
> 也可直接跑 `BASE_URL=http://localhost:8000 python3 scripts/e2e_check.py`
> 与 `python3 scripts/demo_halt_flows.py` 对容器做自检。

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

## 3. 在 `/docs` 用同一组接缝试五组动作

打开 `http://localhost:8000/docs`。为避免手填，`GET /api/demo/scenarios`
直接返回下面这组 **6 道接缝**和四个可粘贴的请求体（Swagger 里也可先调
该接口复制）。

| 接缝 | 名称 | 前置缝 | 留夹轮数 `keep_clamp_rounds` | 转托后托架轮数 `rack_rounds` |
|------|------|--------|------------------------------|-------------------------------|
| S1 | 底座接缝 | — | 3 | 2 |
| S2 | 左拼缝 | S1 | 4 | 2 |
| S3 | 右拼缝 | S1 | 2 | 3 |
| S4 | 主模合缝 | S2,S3 | 3 | 1 |
| S5 | 细部接缝 | S4 | 2 | 2 |
| S6 | 收口接缝 | S4 | 2 | 2 |

下表四个请求只改 `deadline_round` 与 `max_transfers`，`seams` 完全相同
（试四复用“附”的 `rush-beyond-cap` 做开单即停演练，试五复用 `transfer-delay`
换一个延期注入点）：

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
6. 继续领第 11–15 轮（本次修复新增核对的关键尾部）：r11–12 压制
   `S4#keep`；r13 压制 `S6#set`；**r14–15 同时压制 `S5#keep` 与
   `S6#rack`**——旧缺陷会在 r14 把从未领到 `S6#set` 的 `S6#rack` 当成托架
   新票发出甚至报干；现在这些轮次 `clamp/rack` 恒为 `null`，对 S6 在 r14
   报工返回 409 `NO_DUE_REPORT` 且 `detail.stopped_seam=true`。

### 试四：开单即停（`rush-beyond-cap`，本次修复主回归）

`POST /api/plans` 粘贴 `rush-beyond-cap` 请求（交工 10、上限 3）。回包
`feasible_at_creation=false`、`expected_finish_round=11`、
**`status="halted"`、`halt_round=0`**——开单即停。此时 GET 方案可见：

- `halt_forecast_finish_round = 11`：停派瞬间的**整单预计完工轮次**（基线最优）；
- `wip_forecast_finish_round = null`：没有任何缝领过开工票，故无在制收尾轮；
- `stopped_seam_ids = ["S1"…"S6"]`，6 缝全部 `pending`。

随后在 `/docs` 逐轮 `claim` r=1…11（无需报工，因为没有任何票）：

| 轮 | 实际票 `clamp/rack` | `suppressed` 工序键 |
|----|--------------------|---------------------|
| 1–3 | null / null | `S1#keep`（按其区间逐轮列示） |
| 4 | null / null | `S2#set` |
| **5–6** | **null / null** | **`S3#keep` + `S2#rack`**（题面缺陷点：旧版 r5 会发出 `S2#rack`） |
| 7 | null / null | `S4#set` |
| 8 | null / null | `S4#rack` |
| 9 | null / null | `S6#set` |
| 10–11 | null / null | `S5#keep` + `S6#rack` |

对 `{"round":6,"seam_id":"S2","result":"dry"}` 调 reports → **409**
（`NO_DUE_REPORT` + `stopped_seam:true`）；GET 中 `reports=[]`、
`seam_states` 全 `pending`——不会再出现“没领夹固票却把托架报干透、
缝被误判 dry”。每轮 GET 的 `next_round_preview` 与下一次 claim 身份完全一致。

### 试五：中途停派后的收尾 + 托架接力（夹固延期变体）

仍用 `transfer-delay` 请求，但把延期注入到**第 4 轮的 `S2#set` 夹固票**
（`{"round":4,"seam_id":"S2","result":"delay","delay_rounds":3}`）：

1. r1–r3 正常领单，r3 对 S1 `keep` 报 dry；r4 领到 `S2#set`（1 轮夹固票），
   报延期 3 → 夹固继续占用原定位夹 r4–7。重排后整单预测 15 > 交工 12，
   **第 4 轮即停派**；回包 `halt_forecast_finish_round=15`（冻结的整单预测）、
   `wip_forecast_finish_round=9`（S2 夹固[4,7] + 其后托架[8,9]）。
2. r5–r7 的 `clamp` 都是 `S2#set` 的 `continue` 票（延期仍占**原夹具**，
   `due_round=7`）；r7 对 S2 夹固报 dry，`transfers_done=1`。
3. **r8 claim：`rack` 发出 `S2#rack` 新票（start 8 / due 9）**——夹具腾出后，
   已开工的转托缝按实况最早可行轮转托（停派前 r5–6 的旧托架轮已因夹固延期
   不可行，重排顺延到 r8–9；若资源提前腾出，同一求解器也会把它插到更早轮次，
   即“可沿用仍可行的转托轮，也可提前转托”）。同轮回包 `clamp=null`，
   `suppressed=["S3#keep"]`——真实在制票与停派压制明细并存。
   r8 报工响应里的 `next_round_tickets_preview` 与 r8 实际 claim 逐身份一致。
4. r9 `S2#rack` 为 `continue`（due 9），报 dry 后 S2 整条缝干透；此时
   S3–S6 从未开工 → **方案立即 `closed`**（最后一道在制缝报干透即关闭），
   `wip_forecast_finish_round` 落为实际收尾轮 9。

> 主线演练（第 6 轮对 `S2#rack` 延期 3）见上文“试三”，其 r7–9 托架
> `continue` 续占原托架、r9 关闭、r10 起压制的序列同样由
> `scripts/e2e_check.py` 试三/新增尾部断言与 `scripts/demo_halt_flows.py`
> 演示 B 完整自动化。

---

## 4. API 一览

所有请求/响应均为 JSON；交互文档见 `/docs`（含字段中文说明与示例）。

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/health` | 健康检查与限额常量 |
| GET | `/api/demo/scenarios` | 同一组 6 接缝 + 四组试玩请求体（含开单即停） |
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
`expected_finish_round`（基线预计完工）、`forecast_finish_round`（按实况整单重排）、
**`halt_forecast_finish_round`（停派瞬间冻结的整单预计完工轮次；开单即停时
等于基线最优工期）**、**`wip_forecast_finish_round`（停派后仅按已开工缝重排的
在制缝预计收尾轮；无在制缝时为 `null`，关闭后为最后一道在制缝的实际完工轮）**、
`unstarted_seam_ids`（从未领票的缝）、`stopped_seam_ids`（停派/关闭后被整缝
停派的缝）、`transfer_count`（计划转托）、`transfers_done`（已实际转托）、
`routings`（每缝选定路线）、`rounds`/`baseline_rounds`（基线逐轮工序）、
`live_rounds`（最新整单重排逐轮预测，含对照用的未开工缝）、
**`wip_rounds`（停派后实际领单/占用的在制缝逐轮表，不含停派缝）**、
**`next_round_preview`（下一轮领单预告，与随后 claim 同结构、同身份）**、
`claims`（各轮领单快照）、`seam_states`、`op_states`、`outstanding_reports`、
`events`、`reports`。报工响应同样携带两个预测轮次与
`next_round_tickets_preview`（= 下一轮 claim 的只读预演）。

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
| 409 | `NO_DUE_REPORT` | 该缝在指定轮没有到期工序（响应带当前到期信息）；**停派后对从未领过开工票的缝报工同样返回此码，并带 `detail.stopped_seam=true`**（其任何工序都未发票、不在到期登记中） |

---

## 5. 排程与运行时机制（代码地图）

```
app/
  schemas.py    # Pydantic 模型、轮次约定与字段约束（6 缝 / 交工≤16）
  scheduler.py  # 纯函数排程引擎：DAG 校验、路线枚举(≤2^6)、
                # 固定路线的拓扑顺序 DFS + 资源区间最早插入（精确最小工期）、
                # 逐轮表展开、运行期 fixed/completed/min_start 重排
  store.py      # Workshop 内存仓库 + 状态机：建方案、逐轮领单、报工、
                # 延期续占、整单/在制双轨重排、halt/closed 流转、事件与序列化
  demo.py       # 同一组演示接缝与四组 /docs 试玩请求（含延期演练参数）
  errors.py     # ApiError(code,status,message)
  main.py       # FastAPI 路由、异常处理、CORS、/ -> /docs 重定向
tests/          # test_scheduler.py（7 项纯引擎）+ test_api.py（9 项 TestClient 全链路）
                # + test_halt_repair.py（4 项停派修复回归）
scripts/
  e2e_check.py        # 纯标准库 HTTP 端到端自检（54 断言），可打 Compose 服务
  demo_halt_flows.py  # 停派修复双演示（开单即停 + 中途停派收尾，31 项核对）
  selftest.sh   # 一键：pytest + 起 uvicorn + e2e + 停派演示
Dockerfile      # python:3.11-slim + 固定依赖 + healthcheck
docker-compose.yml
```

关键算法说明：

- **基线选路**：枚举所有不超过 `max_transfers` 的路线组合（最多 64），
  对每条路线用 DFS 枚举就绪工序的派发顺序、每个工序按最早可行轮插入
  夹具/托架区间——顺序枚举覆盖资源争用的全部可能次序，故固定路线得到的是
  最小完工轮次。选择策略：交工轮次内可行的方案中取 `(转托次数↑, 完工轮次↑)`
  最小者；都不可行时取限额内工期最短者并标记 `feasible=false`。
- **运行期双轨重排（本次修复核心）**：每次报工后先做**整单重排**
  （所有路线工序参与；已开工未完成工序为 `fixed` 区间，延期只推后其 `end`、
  资源继续被占；已完成工序为 `completed` 放行前置；待排工序以
  `min_start = next_claim_round` 为时钟下界），结果存入 `full_placements`
  与 `forecast_finish_round`，并在停派瞬间冻结
  `halt_forecast_finish_round` / `halt_reference_placements`。随后若方案已
  `halted/closed`，再做**在制重排**：只保留已开工缝（`seam_state != pending`）
  的工序，从未领过开工票的停派缝全部剔除——其工序不进入领单调度表
  `live_placements`，因而**不占用夹具/托架**；在制转托缝的未发托架工序按
  最早可行轮插入（旧转托轮仍可行则沿用，资源提前腾出则可提前转托），得到
  `wip_forecast_finish_round` 与 `wip_rounds`。
- **停派判定与领单一致性**：整单预测 `forecast_finish_round > deadline_round`
  即 `halted`（创建时即不可行则 `halt_round=0` 的“开单即停”）。领单与预告
  共用只读解析 `_resolve_round`：实际票只来自在制调度表；压制明细
  `suppressed` 则对照**停派冻结基准**逐轮生成，覆盖停派缝的**每一道工序**
  （`keep`/`clamp_set`/`rack` 均可），因此“夹固票被压制、托架票却漏发”的
  缺陷在领单与报工两侧都被封死（报工对停派缝直接 409 `NO_DUE_REPORT` +
  `stopped_seam`）。同轮报工齐备后，报告响应的
  `next_round_tickets_preview` 与 GET 的 `next_round_preview` 和随后的
  claim 同结构、同身份；已领轮重放永远返回当时快照。已开工缝全部收尾而仍有
  从未开工缝时，最后一道在制缝报干即转 `closed`；所有缝干透则 `completed`。

---

## 6. 自测结果（本次修复后本环境实测，2026-12-05）

环境：Debian 12 / Python 3.11.2（沙箱无系统 pip，经 get-pip 引导后按
`requirements-dev.txt` 安装；版本与 `requirements.txt` 固定值一致）。

- `python3 -m pytest tests -q`：**20 passed** = 原 16 项（7 引擎 + 9 API）
  全部保持通过 + 新增 `tests/test_halt_repair.py` 4 项停派修复回归：
  1. `test_creation_halt_blocks_rack_even_when_clamp_was_suppressed`：
     开单即停 r1–11 全部无票，9 道工序压制名单完整且含三个 `#rack`；
     r5 同时压制 `S3#keep`/`S2#rack`；S2 r6 报干 409 `stopped_seam`；
     GET 两预测字段与 6 缝 pending；GET 预告与逐轮 claim 同身份；重放幂等。
  2. `test_mid_halt_winddown_and_full_tail_suppression`：r6 S2 托架延 3 →
     `halt_forecast=15`/`wip=9`；r7–9 continue 续占；r9 closed；
     r10–15 压制期望集合逐轮精确匹配（r14–15 含 `S6#rack`）；S6/S5
     r14 报工 409；r9 重放返回原票；r10 预告==实领。
  3. `test_clamp_delay_then_wip_rack_relay_and_close`：r4 S2 夹固延 3 占
     原夹具到 r7 → r8 合法发出 `S2#rack` 新票(8–9)且同轮压制 `S3#keep`；
     r7/r8 预告与实领一致；r9 报干即 closed，`wip_rounds` 不含停派缝。
  4. `test_preview_matches_claim_through_normal_full_run`：零转托全程
     r2–16 每轮 GET 预告与下一轮实领身份一致，最终 completed、6 缝 dry。
- `bash scripts/selftest.sh`（自建临时 uvicorn + 自动跑 pytest/e2e/演示）：
  pytest **20 passed**；`scripts/e2e_check.py` 对真实 HTTP 服务输出
  **`自检结果：54 通过 / 0 失败`**（原 33 项全部保留，新增 21 项覆盖
  r11–15 尾部压制、停派报工拒绝、两个预测字段、重放、开单即停全轮、
  夹固延期托架接力与预告一致）；`scripts/demo_halt_flows.py` 输出
  **`演示自检结果：31 通过 / 0 失败`**。
- 对“容器等价运行时”的核对：用 `pip install --target /tmp/dkpy -r
  requirements.txt` 干净安装固定依赖（exit 0，版本
  fastapi 0.115.14 / uvicorn 0.34.3 / pydantic 2.14.4），复制
  `requirements.txt`+`app/` 到镜像式目录，以
  `PYTHONPATH=/tmp/dkpy python3 -s -m uvicorn app.main:app --port 8011`
  启动（与 Dockerfile 的 CMD 同构），`BASE_URL=http://127.0.0.1:8011`
  重跑 e2e 与演示：**54/0、31/0**。
- Compose 配置核对：下载 Compose v2.32.4 独立二进制执行
  `docker-compose -f docker-compose.yml config`，渲染 exit 0
  （服务、端口 8000、build context、healthcheck、restart 策略均正确）。
- `/docs`（Swagger UI）与 `/openapi.json` 在 8000/8011 两个实例均实测 200，
  8 个路径全部注册；`/` 307 重定向到 `/docs`。
- 修复前的缺陷已在同一脚本序列中复现并留档于交付说明：基线代码下
  `rush-beyond-cap` 第 5 轮返回 `rack=S2#rack` 票、第 6 轮报干后
  `seam_states.S2="dry"`（夹固票从未领取）；修复后该序列全部为压制/拒绝。

复现实验：

```bash
# 一键（会自动建 .venv 或使用系统已装依赖的 Python；含 pytest + 起服务 + 两套 HTTP 自检）
bash scripts/selftest.sh

# 或 Docker 宿主上：
docker compose up --build
BASE_URL=http://localhost:8000 python3 scripts/e2e_check.py        # 54 项
BASE_URL=http://localhost:8000 python3 scripts/demo_halt_flows.py # 31 项（打印 /docs 步骤）

# 仅跑测试：
python3 -m pytest tests -q
```

---

## 7. 本次改动核对

初始归档提交 `e001d8e`（GSB solo-baseline）包含全套基线实现；本次在其上
修复停派领单/收尾缺陷并补齐双预测与预告一致性，**未改动**
`app/schemas.py`、`app/scheduler.py`、`app/main.py`、`app/errors.py`、
`app/demo.py`、`Dockerfile`、`docker-compose.yml`、依赖文件（排程引擎与
接口路由保持原样，修复集中在运行时状态机）。改动/新增清单：

| 路径 | 本次内容 |
|------|----------|
| `app/store.py` | 修复核心：缝在首张票发出时即转 `in_progress`；领单/预告共用只读 `_resolve_round`；压制改为对照停派冻结基准、覆盖停派缝**全部工序**；停派后领单调度表收窄为仅已开工缝（停派缝不占资源）；冻结 `halt_forecast_finish_round`/`halt_reference_placements`，新增 `wip_forecast_finish_round`/`full_placements`/`wip_rounds`/`next_round_preview`/`stopped_seam_ids`；报工对停派缝显式 409；关闭判定要求仍有未开工缝且在制工序全收尾；报告响应补双预测与完整预告 |
| `tests/test_halt_repair.py` | **新增** 4 个停派修复回归用例（开单即停全工序压制、中途尾部含 rack、夹固延期托架接力、预告/领票全程一致） |
| `scripts/e2e_check.py` | 33 → **54 项**断言：新增 r11–15 尾部压制、停派报工拒绝、双预测字段、旧轮重放、试四开单即停全轮、试五夹固延期接力 |
| `scripts/demo_halt_flows.py` | **新增** 停派修复双演示脚本（31 项核对 + 打印 `/docs` 手工步骤） |
| `scripts/selftest.sh` | 一键自测在 pytest + e2e 之后追加运行 `demo_halt_flows.py` |
| `README.md` | 新增试四/试五 `/docs` 演练、新字段/错误说明、双轨机制、20+54+31 实测结果与本交付说明 |

基线既有的 16 个 pytest 用例与原 33 项 e2e 断言全部保留并继续通过。
工作区改动尚未执行 git commit（按约定仅在用户要求时提交）。

## 8. 待补事项 / 已知限制

1. **Docker 实机 `compose up` 验收仍待有守护进程的环境执行**：本交付沙箱
   无 Docker 守护进程/socket 且禁止用户命名空间，无法真正启动容器；已用
   Compose v2.32.4 二进制验证 `docker-compose.yml config`  exit 0，并用与
   镜像一致的固定依赖 + 镜像式目录 + 容器同款 CMD 完成 54/31 项 HTTP 核对。
   请在 Docker 主机执行 `docker compose up --build` 后运行
   `BASE_URL=http://localhost:8000 python3 scripts/e2e_check.py` 与
   `python3 scripts/demo_halt_flows.py` 做最终验收。
2. **内存存储**：方案保存在单进程内存（单 worker），容器重启即丢失；
   多 worker/多副本或持久化需要换 SQLite/Postgres + 跨进程锁（状态机已
   集中在 `Workshop`，替换仓库层即可）。
3. **无鉴权与多租户**：当前为工坊内部演示 API，未加认证/权限与操作审计
   导出（事件流已结构化记录，可接审计）。
4. **路线在创建时确定**：运行期只重排时间与派发顺序，不支持把未开工缝从
   留夹中途改成转托（转托上限按创建方案计数；本次已保证停派后在制转托缝
   的托架轮可按实况沿用/提前，但不新增动态改路）。
5. **严格逐轮屏障**：领第 `r` 轮前要求第 `r-1` 轮到期报工齐备；若实际
   工位允许“先领下一轮、后补报”，可把屏障改为警告/可配置模式。
6. **无图形前端**：交互入口为 `/docs` 与脚本；如需看板可基于
   `live_rounds`/`wip_rounds`/`next_round_preview`/`claims`/`events`
   加一个逐轮甘特页面。
7. 防御性上限：单工序轮数 ≤32、单次延期 ≤64、报工轮次 ≤1000；如有更长
   工艺可在 `app/schemas.py` 调整。

## 9. 本次修复交付说明（题面逐条对照）

**修复内容**

1. **堵住“未领夹固票却能领托架票并报干透”的缺陷**：旧 `_issue_round`
   只在 `halted/closed` 下压制未开工缝的**首道工序**（`keep`/`clamp_set`），
   转托缝的 `rack` 不在压制范围；而停派后的整单重排仍把所有未开工缝排进
   `live_placements`，于是夹固被压制的 S2 仍在第 5 轮领到 `S2#rack`、
   第 6 轮报干并被误置 `seam_states.S2=dry`（已用基线代码复现）。
   现改为：① 缝在首张票发出时即标记 `in_progress`，“未领过开工票”精确
   等于 `seam_state=pending`；② 停派后领单调度表只含已开工缝工序，停派缝
   的任何工序都不进入求解/占用夹具托架；③ `suppressed` 对照停派瞬间冻结的
   整单排程生成，覆盖每道工序（含全部 `rack`），并带原计划区间与原因码；
   ④ 报工入口对停派缝返回 409（`NO_DUE_REPORT` + `stopped_seam=true`），
   到期登记中也不可能出现被压制工序。
2. **已开工缝续办与旧票不变**：跨轮 `continue`、延期 `rt.end` 推后并继续
   占用原资源、重放已领轮返回原快照的逻辑保留；新增测试逐条断言。
3. **托架腾出后的转托弹性**：停派后在制重排对已开工转托缝的未发托架工序
   做最早可行插入——停派前仍可行的转托轮自然沿用，阻塞资源（如延期的
   托架/夹固）腾出后可插到更早轮次；试五用“夹固延期→r8 领 S2 托架新票”
   端到端验证。
4. **双轮次可见**：GET（及报工响应/列表摘要）新增
   `halt_forecast_finish_round`（停派时整单预计，冻结；开单即停=基线 11）
   与 `wip_forecast_finish_round`（在制缝预计收尾轮；演练中为 9，关闭后
   为实际值；无在制缝为 null），另加 `stopped_seam_ids`、`unstarted_seam_ids`、
   `wip_rounds`、`next_round_preview` 与兼容别名。
5. **预告=实领**：预告与 claim 共用 `_resolve_round`，预告是不落状态的
   同结构预演（含 `suppressed`），消除了旧预告在 closed 后返回空、与
   实际 claim 压制明细不一致的问题；多组逐轮身份比对测试通过。
6. **关闭时机**：关闭判定显式要求“存在从未开工缝且所有已开工缝工序均
   done”，最后一道在制缝报干透的当轮即 `closed`（两条演练分别在 r9
   关闭，未开工缝保持 `pending`）。
7. **演示与自测**：新增 `scripts/demo_halt_flows.py` 与 4 个 pytest 回归；
   `e2e_check.py` 扩到 54 断言；README 增补 `/docs` 试四/试五手工步骤。

**实测结果（本环境）**

- `pytest tests -q`：**20 passed**（原 16 无回归 + 新增 4）。
- `scripts/selftest.sh`：pytest 20 passed；真实 uvicorn 上
  `e2e_check.py` **54 通过 / 0 失败**；`demo_halt_flows.py` **31 通过 / 0 失败**。
- 干净固定依赖的容器等价运行时（镜像式目录 + 同款 CMD）上同样 54/0、31/0；
  `docker-compose.yml config` 校验 exit 0；`/docs`、`/openapi.json`、
  `/health` 均 200。
- 修复前缺陷复现记录：基线代码开单即停序列 r5 发 `S2#rack`、r6 报干后
  `S2=dry`；修复后同序列 r5 压制 `S2#rack`、报工 409、6 缝恒 `pending`。

**待补事项**

- 沙箱无 Docker 守护进程且禁用户命名空间，`docker compose up --build`
  未能在此实跑；需在 Docker 主机按第 2/6 节命令做最终容器验收
  （代码与 Compose/Dockerfile 未因本次修复改动，镜像仅 `COPY app`，
  新测试/脚本不进镜像，不影响构建）。
- 其余为基线既有局限（内存存储、无鉴权、路线创建时固定、严格逐轮屏障、
  无图形前端），见第 8 节。
