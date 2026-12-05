"""道具工坊 · 粘石膏模型派工 API（FastAPI）。

启动（本地）::

    uvicorn app.main:app --host 0.0.0.0 --port 8000

Docker Compose::

    docker compose up --build

交互文档：http://localhost:8000/docs
"""
from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse

from .demo import DEMO_SCENARIOS, DEMO_SEAMS
from .errors import ApiError
from .schemas import PlanCreate, ReportIn
from .store import workshop

app = FastAPI(
    title="道具工坊 · 粘石膏模型派工 API",
    description=(
        "定位夹与养护托架各一台；最多 6 道接缝，每道可走「留夹到底」或"
        "「先夹 1 轮再转托架」两条路线。创建方案返回限额内逐轮工序、预计完工轮次"
        "与转托次数；执行期按轮领单、到期报干透/延期，延期继续占用原资源并按实况重排，"
        "预测赶不上交工轮次时停止派发新活，在做工序仍可报工。"
    ),
    version="1.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(ApiError)
async def api_error_handler(_request: Request, exc: ApiError) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail()})


@app.get("/", include_in_schema=False)
def root() -> RedirectResponse:
    return RedirectResponse(url="/docs")


@app.get("/health", tags=["meta"], summary="健康检查")
def health() -> dict:
    return {
        "status": "ok",
        "service": "prop-workshop-planning",
        "seam_limit": 6,
        "deadline_round_limit": 16,
        "resources": ["clamp(定位夹 x1)", "rack(养护托架 x1)"],
    }


@app.get(
    "/api/demo/scenarios",
    tags=["demo"],
    summary="同一组接缝的三组 /docs 试玩请求（零转托 / 赶工 / 转托后延期）",
)
def demo_scenarios() -> dict:
    return {"seams": DEMO_SEAMS, "scenarios": DEMO_SCENARIOS}


@app.post(
    "/api/plans",
    response_model=None,
    status_code=201,
    tags=["plans"],
    summary="录入接缝与限额，生成派工方案（含逐轮工序）",
)
def create_plan(payload: PlanCreate) -> dict:
    """录入最多 6 道接缝、各自前置缝与两种做法的干透轮数，以及交工轮次（≤16）
    和转托次数上限。回包 ``rounds`` 即限额内逐轮工序，另含
    ``expected_finish_round`` 与 ``transfer_count``。"""
    return workshop.create_plan_dict(payload)


@app.get("/api/plans", tags=["plans"], summary="列出全部派工方案")
def list_plans() -> dict:
    return {"plans": workshop.list_plans()}


@app.get("/api/plans/{plan_id}", tags=["plans"], summary="查看方案实况（逐轮表、状态、事件）")
def get_plan(plan_id: str) -> dict:
    return workshop.plan_dict(plan_id)


@app.post(
    "/api/plans/{plan_id}/rounds/{round_no}/claim",
    tags=["dispatch"],
    summary="工位逐轮领单：领取指定轮次的夹具/托架工单",
)
def claim_round(plan_id: str, round_no: int) -> dict:
    """严格逐轮：``round_no`` 必须等于下一应领轮次；重放已领轮返回原快照。
    领第 r 轮前，第 r-1 轮到期的报工必须齐备，否则 409 ``REPORTS_PENDING``。"""
    return workshop.claim_dict(plan_id, round_no)


@app.post(
    "/api/plans/{plan_id}/advance",
    tags=["dispatch"],
    summary="领取下一轮工单（等价于 claim 当前 next_claim_round）",
)
def claim_next(plan_id: str) -> dict:
    return workshop.claim_next(plan_id)


@app.post(
    "/api/plans/{plan_id}/reports",
    tags=["dispatch"],
    summary="到期报工：报干透(dry)或延期若干轮(delay)",
)
def report(plan_id: str, payload: ReportIn) -> dict:
    """延期时该工序继续占用原夹具/托架并推后到期轮；服务端立即按实况重排，
    返回新的预测完工轮次与停派标志。"""
    return workshop.report_dict(plan_id, payload)
