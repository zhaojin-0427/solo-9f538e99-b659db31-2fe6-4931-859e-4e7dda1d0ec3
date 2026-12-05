"""停派领单/收尾修复的回归测试。

覆盖题面要求：
* 未领过开工票的缝整缝停派，各道工序（含转托后的 rack）都不得领单/报工/占用；
* 已开工缝照常续办，延期仍占原夹具/托架，重领旧轮返回原快照；
* 托架/夹具腾出后，在制转托缝可按实况沿用可行转托轮或提前/顺延转托；
* 方案同时给出“停派时整单预计完工轮次”与“在制缝预计收尾轮”；
* 同轮报工齐备后，下一轮预告与实际领票一致；
* 仍有未开工缝时，最后一道在制缝报干透即关闭方案。
"""
import os
import sys

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.main import app  # noqa: E402
from app.store import workshop  # noqa: E402
from app.demo import DEMO_SCENARIOS  # noqa: E402


@pytest.fixture
def client():
    workshop._plans.clear()
    with TestClient(app) as c:
        yield c


def _scenario(key):
    return next(s for s in DEMO_SCENARIOS if s["key"] == key)["request"]


def _ident(snap):
    """领单快照/预告的可比对身份：两张票的工序键 + 压制工序键集合。"""
    return {
        "clamp": (snap.get("clamp") or {}).get("op_key"),
        "rack": (snap.get("rack") or {}).get("op_key"),
        "suppressed": sorted(x["op_key"] for x in snap.get("suppressed", [])),
    }


def _claim(client, pid, r):
    resp = client.post(f"/api/plans/{pid}/rounds/{r}/claim")
    assert resp.status_code == 200, resp.text
    return resp.json()


def _report(client, pid, body):
    return client.post(f"/api/plans/{pid}/reports", json=body)


# ---------------------------------------------------------------------------
# 1. 开单即停（基线不可行）：所有缝从未领开工票 -> 全部工序停派
# ---------------------------------------------------------------------------
def test_creation_halt_blocks_rack_even_when_clamp_was_suppressed(client):
    plan = client.post("/api/plans", json=_scenario("rush-beyond-cap")).json()
    pid = plan["plan_id"]
    assert plan["status"] == "halted"
    assert plan["halt_round"] == 0
    assert plan["feasible_at_creation"] is False
    assert plan["expected_finish_round"] == 11
    # 停派时整单预计完工 = 基线最优 11；没有任何在制缝 -> 在制收尾轮为 None
    state = client.get(f"/api/plans/{pid}").json()
    assert state["halt_forecast_finish_round"] == 11
    assert state["wip_forecast_finish_round"] is None
    assert set(state["stopped_seam_ids"]) == {"S1", "S2", "S3", "S4", "S5", "S6"}

    seen_suppressed: set[str] = set()
    snaps: dict[int, dict] = {}
    previews: dict[int, dict] = {}
    for r in range(1, 12):
        snap = _claim(client, pid, r)
        snaps[r] = snap
        # 修复前的 bug：第 5 轮会发出 S2#rack（其 S2#set 在第 4 轮被压制）
        assert snap["clamp"] is None and snap["rack"] is None, (r, snap)
        seen_suppressed.update(x["op_key"] for x in snap["suppressed"])
        # 本轮领完后，GET 给出的“下一轮预告”留待与下一轮正式领票比对
        previews[r + 1] = client.get(f"/api/plans/{pid}").json()["next_round_preview"]

    # 预告（上一轮状态下计算）必须与随后的实际领票同身份
    for t in range(2, 12):
        assert _ident(previews[t]) == _ident(snaps[t]), t

    # 重放已领轮返回原快照（幂等）
    replay5 = client.post(f"/api/plans/{pid}/rounds/5/claim").json()
    assert replay5["replay"] is True
    assert _ident(replay5) == _ident(snaps[5])

    # 基线 9 道工序（3 留夹 + 3 缝×2 转托）的压制明细全部出现，
    # 关键回归点：S2#rack / S4#rack / S6#rack 这些“托架票”也在压制名单中
    all_op_keys = {op["op_key"] for op in client.get(f"/api/plans/{pid}").json()["op_states"]}
    assert seen_suppressed == all_op_keys, (seen_suppressed, all_op_keys)
    assert "S2#rack" in seen_suppressed
    assert "S4#rack" in seen_suppressed
    assert "S6#rack" in seen_suppressed

    # 对停派缝的托架工序报干透 -> 409，且带 stopped_seam 标记
    rep = _report(client, pid, {"round": 6, "seam_id": "S2", "result": "dry"})
    assert rep.status_code == 409
    detail = rep.json()["detail"]
    assert detail["code"] == "NO_DUE_REPORT"
    assert detail.get("stopped_seam") is True

    # 对第 3 轮的 S1 留夹票报工同样被拒
    rep1 = _report(client, pid, {"round": 3, "seam_id": "S1", "result": "dry"})
    assert rep1.status_code == 409
    assert rep1.json()["detail"].get("stopped_seam") is True

    # 全程没有任何报工被接受、没有缝被误判干透
    final = client.get(f"/api/plans/{pid}").json()
    assert final["reports"] == []
    assert all(v == "pending" for v in final["seam_states"].values())


# ---------------------------------------------------------------------------
# 2. 中途停派（转托后延期）：在制 S2 续办到第 9 轮关闭；
#    第 10-15 轮里 S5/S6 的夹具/托架票全部压制（旧逻辑会漏发 S6#rack）
# ---------------------------------------------------------------------------
def _drive_delay_rack(client, pid):
    """第 6 轮对 S2#rack 报延期 3；返回 (最终 state, 各轮快照, 预告对照)。"""
    snapshots: dict[int, dict] = {}
    preview_for: dict[int, dict] = {}
    r = 1
    while r <= 9:
        snap = _claim(client, pid, r)
        snapshots[r] = snap
        for res in ("clamp", "rack"):
            t = snap.get(res)
            if not t or t["due_round"] != r:
                continue
            body = {"round": r, "seam_id": t["seam_id"], "result": "dry"}
            if r == 6 and t["seam_id"] == "S2" and t["phase"] == "rack":
                body = {"round": 6, "seam_id": "S2", "result": "delay", "delay_rounds": 3}
            rep = _report(client, pid, body)
            assert rep.status_code == 200, rep.text
            rj = rep.json()
            preview_for[rj["next_claim_round"]] = rj["next_round_tickets_preview"]
        state = client.get(f"/api/plans/{pid}").json()
        if state["status"] in ("completed", "closed"):
            return state, snapshots, preview_for
        r += 1
    raise AssertionError("未在 9 轮内收尾")


def test_mid_halt_winddown_and_full_tail_suppression(client):
    plan = client.post("/api/plans", json=_scenario("transfer-delay")).json()
    pid = plan["plan_id"]
    state, snaps, previews = _drive_delay_rack(client, pid)

    assert state["status"] == "closed"
    assert state["halt_round"] == 6
    # 停派瞬间整单预测 15（冻结）；在制缝 S2 托架续占至第 9 轮 -> 收尾轮 9
    assert state["halt_forecast_finish_round"] == 15
    assert state["wip_forecast_finish_round"] == 9
    assert state["forecast_finish_round"] == 15
    assert state["stopped_seam_ids"] == ["S4", "S5", "S6"]
    assert state["seam_states"]["S1"] == "dry"
    assert state["seam_states"]["S2"] == "dry"
    assert state["seam_states"]["S3"] == "dry"
    assert all(state["seam_states"][s] == "pending" for s in ("S4", "S5", "S6"))

    # 第 7-9 轮 S2 托架 continue，到期轮 9（延期仍占原托架）
    for r in (7, 8, 9):
        t = snaps[r]["rack"]
        assert t and t["seam_id"] == "S2" and t["kind"] == "continue"
    assert snaps[9]["rack"]["due_round"] == 9

    # 同轮报工齐备后的预告必须与实际领票一致（r7 来自 r6 末次报工；r10 来自 r9 报干）
    assert _ident(previews[7]) == _ident(snaps[7])
    r10 = _claim(client, pid, 10)
    assert _ident(previews[10]) == _ident(r10)

    # 第 10-15 轮：所有票均为 None，压制覆盖 S4/S6/S5 的全部后续工序
    expected_supp = {
        10: {"S4#keep"}, 11: {"S4#keep"}, 12: {"S4#keep"},
        13: {"S6#set"},
        14: {"S5#keep", "S6#rack"}, 15: {"S5#keep", "S6#rack"},
    }
    tail_snaps = {10: r10}
    for r in range(11, 16):
        tail_snaps[r] = _claim(client, pid, r)
    for r, expected in expected_supp.items():
        snap = tail_snaps[r]
        assert snap["clamp"] is None and snap["rack"] is None, (r, snap)
        assert {x["op_key"] for x in snap["suppressed"]} == expected, (r, snap["suppressed"])

    # 旧 bug 的落点：第 14 轮 S6 的托架票曾被发出并可报干，现在报工必须被拒
    rep = _report(client, pid, {"round": 14, "seam_id": "S6", "result": "dry"})
    assert rep.status_code == 409
    assert rep.json()["detail"].get("stopped_seam") is True
    rep5 = _report(client, pid, {"round": 14, "seam_id": "S5", "result": "dry"})
    assert rep5.status_code == 409

    # 重领旧轮次仍返回原快照（replay，原 continue 票不变）
    replay9 = client.post(f"/api/plans/{pid}/rounds/9/claim").json()
    assert replay9["replay"] is True
    assert replay9["rack"]["op_key"] == "S2#rack"
    assert replay9["rack"]["kind"] == "continue"
    assert replay9["rack"]["due_round"] == 9

    # 关闭后再领第 16 轮不产生任何票/压制（基准 horizon 已尽）
    r16 = _claim(client, pid, 16)
    assert r16["clamp"] is None and r16["rack"] is None and r16["suppressed"] == []


# ---------------------------------------------------------------------------
# 3. 夹固票延期 -> 停派；已开工转托缝 S2 的托架在夹具腾出后才领新票（接力/转托），
#    同轮还可同时看到停派缝 S3 的压制明细；S2 干透即关闭方案。
# ---------------------------------------------------------------------------
def test_clamp_delay_then_wip_rack_relay_and_close(client):
    plan = client.post("/api/plans", json=_scenario("transfer-delay")).json()
    pid = plan["plan_id"]

    # 第 1-3 轮：S1 留夹，第 3 轮报干
    for r in (1, 2):
        snap = _claim(client, pid, r)
        assert snap["clamp"]["seam_id"] == "S1"
    s3 = _claim(client, pid, 3)
    assert s3["clamp"]["due_round"] == 3
    assert _report(client, pid, {"round": 3, "seam_id": "S1", "result": "dry"}).status_code == 200

    # 第 4 轮领 S2 的 1 轮夹固票，到期不报干而延期 3 轮 -> 占夹具到第 7 轮，触发停派
    s4 = _claim(client, pid, 4)
    assert s4["clamp"]["op_key"] == "S2#set"
    rep4 = _report(client, pid, {"round": 4, "seam_id": "S2", "result": "delay", "delay_rounds": 3})
    assert rep4.status_code == 200, rep4.text
    rj4 = rep4.json()
    assert rj4["status"] == "halted"
    assert rj4["halt_round"] == 4
    assert rj4["halt_forecast_finish_round"] == 15   # 停派时整单预测
    assert rj4["wip_forecast_finish_round"] == 9      # S2 夹固[4,7]+托架[8,9]
    preview_r5 = rj4["next_round_tickets_preview"]

    # 第 5-7 轮 S2 夹固 continue，仍占原定位夹，到期轮 7
    for r in (5, 6, 7):
        snap = _claim(client, pid, r)
        assert _ident(preview_r5) == _ident(snap) if r == 5 else True
        assert snap["clamp"]["op_key"] == "S2#set"
        assert snap["clamp"]["kind"] == "continue"
        assert snap["clamp"]["due_round"] == 7
        if r < 7:
            assert snap["rack"] is None
    # 第 7 轮对夹固票报干 -> 夹固完成、转托架（transfers_done=1）
    rep7 = _report(client, pid, {"round": 7, "seam_id": "S2", "result": "dry"})
    assert rep7.status_code == 200, rep7.text
    assert rep7.json()["transfers_done"] == 1
    preview_r8 = rep7.json()["next_round_tickets_preview"]

    # 第 8 轮：S2 的托架新票在夹具腾出后发出（在制缝转托续办），
    # 同一轮 S3#keep 作为停派缝工序被压制（真实票与压制明细并存）
    s8 = _claim(client, pid, 8)
    assert _ident(preview_r8) == _ident(s8)  # 预告与实际领票完全一致
    assert s8["rack"] is not None
    assert s8["rack"]["op_key"] == "S2#rack"
    assert s8["rack"]["kind"] == "new"
    assert (s8["rack"]["start_round"], s8["rack"]["due_round"]) == (8, 9)
    assert s8["clamp"] is None
    assert {x["op_key"] for x in s8["suppressed"]} == {"S3#keep"}

    # 第 9 轮托架 continue 到期，报干后最后一道在制缝收尾 -> 关闭（仍有 S3-S6 未开工）
    s9 = _claim(client, pid, 9)
    assert s9["rack"]["kind"] == "continue" and s9["rack"]["due_round"] == 9
    assert {x["op_key"] for x in s9["suppressed"]} == {"S3#keep"}
    rep9 = _report(client, pid, {"round": 9, "seam_id": "S2", "result": "dry"})
    assert rep9.status_code == 200, rep9.text
    assert rep9.json()["status"] == "closed"

    final = client.get(f"/api/plans/{pid}").json()
    assert final["status"] == "closed"
    assert final["halt_round"] == 4
    assert final["halt_forecast_finish_round"] == 15
    assert final["wip_forecast_finish_round"] == 9
    assert final["seam_states"]["S2"] == "dry"
    assert final["stopped_seam_ids"] == ["S3", "S4", "S5", "S6"]
    # 在制收尾轮表只含已开工缝 S1/S2 的工序，停派缝不占资源
    wip_keys = {
        (row["round"], (row["clamp"] or {}).get("op_key"), (row["rack"] or {}).get("op_key"))
        for row in final["wip_rounds"]
    }
    assert all(not (ck and ck.startswith(("S3", "S4", "S5", "S6"))) for _, ck, rk in wip_keys)
    assert any(rk == "S2#rack" for _, _, rk in wip_keys)


# ---------------------------------------------------------------------------
# 4. 正常零转托全流程：每轮 GET 预告与下一轮实际领票一致（非停派路径）
# ---------------------------------------------------------------------------
def test_preview_matches_claim_through_normal_full_run(client):
    plan = client.post("/api/plans", json=_scenario("zero-transfer")).json()
    pid = plan["plan_id"]
    snaps: dict[int, dict] = {}
    previews: dict[int, dict] = {}
    for r in range(1, 17):
        snap = _claim(client, pid, r)
        snaps[r] = snap
        # 对本轮到期票报干（零转托每张夹具票在其到期轮报干）
        for res in ("clamp", "rack"):
            t = snap.get(res)
            if t and t["due_round"] == r:
                rep = _report(client, pid, {"round": r, "seam_id": t["seam_id"], "result": "dry"})
                assert rep.status_code == 200, rep.text
        # 同轮报工齐备后，下一轮预告留档，与下一轮实际领票比对
        previews[r + 1] = client.get(f"/api/plans/{pid}").json()["next_round_preview"]

    for t in range(2, 17):
        assert _ident(previews[t]) == _ident(snaps[t]), t

    # 重放第 8 轮返回原票
    replay = client.post(f"/api/plans/{pid}/rounds/8/claim").json()
    assert replay["replay"] is True
    assert replay["clamp"]["seam_id"] == "S3"  # 零转托 r8 夹具上是 S3（4-7 为 S2）

    final = client.get(f"/api/plans/{pid}").json()
    assert final["status"] == "completed"
    assert all(v == "dry" for v in final["seam_states"].values())
