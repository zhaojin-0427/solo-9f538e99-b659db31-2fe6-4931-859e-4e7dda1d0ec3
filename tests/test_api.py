"""FastAPI 端到端集成测试（TestClient，覆盖 /docs 背后的同一组接口）。"""
import os
import sys

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.main import app  # noqa: E402
from app.store import workshop  # noqa: E402
from app.demo import DEMO_SCENARIOS, DEMO_SEAMS  # noqa: E402


@pytest.fixture
def client():
    workshop._plans.clear()
    with TestClient(app) as c:
        yield c


def _scenario(key):
    return next(s for s in DEMO_SCENARIOS if s["key"] == key)["request"]


def _create(client, payload):
    resp = client.post("/api/plans", json=payload)
    return resp


def _drive(client, pid, delay=None, max_rounds=60):
    """逐轮 claim -> 对到期票报工；delay=(round, seam_id, phase, n) 时注入延期。"""
    r = 1
    injected = False
    snapshots = {}
    while r <= max_rounds:
        resp = client.post(f"/api/plans/{pid}/rounds/{r}/claim")
        assert resp.status_code == 200, resp.text
        snap = resp.json()
        snapshots[r] = snap
        due = []
        for res in ("clamp", "rack"):
            t = snap.get(res)
            if t and t["due_round"] == r:
                due.append(t)
        for t in due:
            body = {"round": r, "seam_id": t["seam_id"], "result": "dry"}
            if (
                delay
                and not injected
                and r == delay["round"]
                and t["seam_id"] == delay["seam_id"]
                and t["phase"] == delay["phase"]
            ):
                body = {
                    "round": r,
                    "seam_id": t["seam_id"],
                    "result": "delay",
                    "delay_rounds": delay["delay_rounds"],
                }
                injected = True
            rr = client.post(f"/api/plans/{pid}/reports", json=body)
            assert rr.status_code == 200, rr.text
        state = client.get(f"/api/plans/{pid}").json()
        if state["status"] in ("completed", "closed"):
            return state, injected, snapshots
        r += 1
    raise AssertionError(f"方案 {pid} 在 {max_rounds} 轮内未收尾")


def test_health_and_demo_scenarios(client):
    assert client.get("/health").json()["status"] == "ok"
    data = client.get("/api/demo/scenarios").json()
    assert len(data["seams"]) == 6
    keys = {s["key"] for s in data["scenarios"]}
    assert {"zero-transfer", "rush", "transfer-delay"} <= keys


def test_validation_errors(client):
    bad_deadline = {"name": "x", "deadline_round": 17, "max_transfers": 0, "seams": DEMO_SEAMS}
    assert client.post("/api/plans", json=bad_deadline).status_code == 422

    bad_cap = {"name": "x", "deadline_round": 16, "max_transfers": 7, "seams": DEMO_SEAMS}
    assert client.post("/api/plans", json=bad_cap).status_code == 422

    seven = dict(DEMO_SEAMS[0])
    seven_seams = DEMO_SEAMS + [dict(DEMO_SEAMS[0], id="S7")]
    assert client.post(
        "/api/plans", json={"deadline_round": 16, "max_transfers": 0, "seams": seven_seams}
    ).status_code == 422

    cycle = {
        "deadline_round": 16,
        "max_transfers": 0,
        "seams": [
            {"id": "A", "predecessors": ["B"], "keep_clamp_rounds": 1, "rack_rounds": 1},
            {"id": "B", "predecessors": ["A"], "keep_clamp_rounds": 1, "rack_rounds": 1},
        ],
    }
    resp = client.post("/api/plans", json=cycle)
    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "INVALID_SEAMS"

    missing_pred = {
        "deadline_round": 16,
        "max_transfers": 0,
        "seams": [
            {"id": "A", "predecessors": ["GHOST"], "keep_clamp_rounds": 1, "rack_rounds": 1}
        ],
    }
    resp = client.post("/api/plans", json=missing_pred)
    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "INVALID_SEAMS"


def test_zero_transfer_scenario_full_loop(client):
    resp = _create(client, _scenario("zero-transfer"))
    assert resp.status_code == 201, resp.text
    plan = resp.json()
    pid = plan["plan_id"]
    assert plan["transfer_count"] == 0
    assert plan["expected_finish_round"] == 16
    assert plan["feasible_at_creation"] is True
    assert len(plan["rounds"]) == 16
    assert all(row["rack"] is None for row in plan["rounds"])  # 零转托不用托架

    state, injected, _ = _drive(client, pid)
    assert injected is False
    assert state["status"] == "completed"
    assert state["forecast_finish_round"] == 16
    assert state["transfers_done"] == 0
    assert all(v == "dry" for v in state["seam_states"].values())
    # 夹具逐轮串行，第 16 轮是 S6
    assert state["claims"]["16"]["clamp"]["seam_id"] == "S6"


def test_rush_scenario_uses_transfers_and_completes(client):
    resp = _create(client, _scenario("rush"))
    assert resp.status_code == 201, resp.text
    plan = resp.json()
    pid = plan["plan_id"]
    assert plan["expected_finish_round"] <= 11
    assert 1 <= plan["transfer_count"] <= 3
    assert plan["feasible_at_creation"] is True
    # 转托路线确实用到了托架
    assert any(row["rack"] for row in plan["rounds"])

    state, _, snapshots = _drive(client, pid)
    assert state["status"] == "completed"
    assert state["transfers_done"] == plan["transfer_count"] == 3
    # S2 的夹固票只在第 4 轮（1 轮），托架票在第 5-6 轮
    assert snapshots[4]["clamp"]["seam_id"] == "S2"
    assert snapshots[4]["clamp"]["phase"] == "clamp_set"
    assert snapshots[5]["rack"]["seam_id"] == "S2"
    assert snapshots[6]["rack"]["due_round"] == 6


def test_impossible_rush_reported_not_faked(client):
    resp = _create(client, _scenario("rush-beyond-cap"))
    assert resp.status_code == 201
    plan = resp.json()
    assert plan["feasible_at_creation"] is False
    assert plan["expected_finish_round"] == 11 and plan["deadline_round"] == 10
    assert plan["status"] == "halted"  # 基线即赶不上 -> 直接停派


def test_transfer_then_delay_triggers_halt_and_stops_new_work(client):
    resp = _create(client, _scenario("transfer-delay"))
    assert resp.status_code == 201, resp.text
    plan = resp.json()
    pid = plan["plan_id"]
    assert plan["expected_finish_round"] == 12
    assert plan["transfer_count"] == 2

    delay = {"round": 6, "seam_id": "S2", "phase": "rack", "delay_rounds": 3}
    state, injected, snapshots = _drive(client, pid, delay=delay)
    assert injected is True
    # 延期后预测 15 > 交工 12 -> halted；在做的 S2 继续占托架到第 9 轮
    assert state["status"] == "closed"
    assert state["halted"] is True
    assert state["forecast_finish_round"] == 15
    assert state["halt_round"] == 6
    assert snapshots[7]["rack"]["kind"] == "continue"
    assert snapshots[7]["rack"]["seam_id"] == "S2"
    assert snapshots[9]["rack"]["due_round"] == 9
    assert state["reports"][-1]["result"] == "dry"  # S2 第 9 轮最终干透
    # 未开工的 S4/S5/S6 被停派
    assert state["seam_states"]["S4"] == "pending"
    assert state["seam_states"]["S5"] == "pending"
    assert state["seam_states"]["S6"] == "pending"
    halt_events = [e for e in state["events"] if e["type"] == "halt"]
    assert halt_events and halt_events[-1]["round"] == 6

    # 停工后再领第 10 轮：新缝首道票被压制，回包带 suppressed 明细
    r10 = client.post(f"/api/plans/{pid}/rounds/10/claim")
    assert r10.status_code == 200, r10.text
    snap10 = r10.json()
    assert snap10["clamp"] is None and snap10["rack"] is None
    suppressed_seams = {s["seam_id"] for s in snap10["suppressed"]}
    assert "S4" in suppressed_seams


def test_claim_order_barrier_replay_and_report_rules(client):
    payload = {
        "name": "单缝转托",
        "deadline_round": 2,
        "max_transfers": 1,
        "seams": [{"id": "T1", "name": "测试缝", "predecessors": [],
                   "keep_clamp_rounds": 5, "rack_rounds": 1}],
    }
    pid = _create(client, payload).json()["plan_id"]

    r1 = client.post(f"/api/plans/{pid}/rounds/1/claim")
    assert r1.status_code == 200
    assert r1.json()["clamp"]["phase"] == "clamp_set"  # 排程选了转托（2 轮 vs 留夹 5 轮）

    # 重放已领轮：幂等
    replay = client.post(f"/api/plans/{pid}/rounds/1/claim")
    assert replay.status_code == 200 and replay.json()["replay"] is True

    # 跳轮 -> 409
    skip = client.post(f"/api/plans/{pid}/rounds/3/claim")
    assert skip.status_code == 409
    assert skip.json()["detail"]["code"] == "ROUND_OUT_OF_ORDER"

    # 第 1 轮到期报工未交，领第 2 轮被屏障拦截
    blocked = client.post(f"/api/plans/{pid}/rounds/2/claim")
    assert blocked.status_code == 409
    assert blocked.json()["detail"]["code"] == "REPORTS_PENDING"

    # 未领的轮次不能报工
    early = client.post(f"/api/plans/{pid}/reports",
                        json={"round": 9, "seam_id": "T1", "result": "dry"})
    assert early.status_code == 409
    assert early.json()["detail"]["code"] == "REPORT_ROUND_NOT_CLAIMED"

    # 错误的报工轮次（该缝本轮无到期工序）
    wrong = client.post(f"/api/plans/{pid}/reports",
                       json={"round": 1, "seam_id": "T1", "result": "delay"})
    assert wrong.status_code == 422  # delay 缺 delay_rounds -> pydantic/我们的校验?

    ok1 = client.post(f"/api/plans/{pid}/reports",
                      json={"round": 1, "seam_id": "T1", "result": "dry"})
    assert ok1.status_code == 200, ok1.text
    assert ok1.json()["transfers_done"] == 1

    r2 = client.post(f"/api/plans/{pid}/rounds/2/claim")
    assert r2.status_code == 200
    assert r2.json()["rack"]["phase"] == "rack"
    ok2 = client.post(f"/api/plans/{pid}/reports",
                       json={"round": 2, "seam_id": "T1", "result": "dry"})
    assert ok2.status_code == 200
    assert ok2.json()["status"] == "completed"

    # 重复报工 -> 无可报工序
    dup = client.post(f"/api/plans/{pid}/reports",
                      json={"round": 2, "seam_id": "T1", "result": "dry"})
    assert dup.status_code == 409
    assert dup.json()["detail"]["code"] == "NO_DUE_REPORT"


def test_plan_not_found(client):
    assert client.get("/api/plans/plan_nope").status_code == 404
    assert client.post("/api/plans/plan_nope/rounds/1/claim").status_code == 404
    assert client.post("/api/plans/plan_nope/reports",
                       json={"round": 1, "seam_id": "S1", "result": "dry"}).status_code == 404


def test_list_plans(client):
    _create(client, _scenario("zero-transfer"))
    _create(client, _scenario("rush"))
    data = client.get("/api/plans").json()
    assert len(data["plans"]) == 2
    assert {p["transfer_count"] for p in data["plans"]} == {0, 3}
