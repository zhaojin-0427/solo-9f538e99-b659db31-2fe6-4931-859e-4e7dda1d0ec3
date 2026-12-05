#!/usr/bin/env python3
"""端到端自检：对正在运行的派工 API 跑三组规定动作。

用法::

    python3 scripts/e2e_check.py                 # 打 http://127.0.0.1:8000
    BASE_URL=http://localhost:8000 python3 scripts/e2e_check.py

只使用 Python 标准库，因此在容器外/宿主机上无需安装依赖即可运行；
它覆盖与 /docs 手工操作完全相同的 HTTP 调用序列：

  1. 同一组 6 道接缝：零转托（deadline=16, cap=0）→ 逐轮领单报干 → 第16轮完工；
  2. 赶工（deadline=11, cap=3）→ 3 次转托、第11轮完工；
  3. 转托后延期（deadline=12, cap=4）：第6轮 S2 托架报延期3轮
     → 预测15轮、触发 halted → S2 续占托架到第9轮报干 → 方案 closed，
     S4/S5/S6 停派，第10轮领单返回 suppressed。
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request

BASE = os.environ.get("BASE_URL", "http://127.0.0.1:8000").rstrip("/")
TIMEOUT = 20

PASS = 0
FAIL = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f"  [PASS] {name}" + (f" — {detail}" if detail else ""))
    else:
        FAIL += 1
        print(f"  [FAIL] {name}" + (f" — {detail}" if detail else ""))


def call(method: str, path: str, body=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        try:
            return exc.code, json.loads(raw)
        except json.JSONDecodeError:
            return exc.code, {"raw": raw}


def wait_for_health(retries: int = 40) -> bool:
    for i in range(retries):
        try:
            status, body = call("GET", "/health")
            if status == 200 and body.get("status") == "ok":
                return True
        except Exception:  # noqa: BLE001
            pass
        time.sleep(1)
    return False


def drive(pid: str, delay=None, max_rounds: int = 60):
    """逐轮 claim；对到期票报 dry，或在指定票上注入一次 delay。"""
    r = 1
    injected = False
    snapshots: dict[int, dict] = {}
    while r <= max_rounds:
        status, snap = call("POST", f"/api/plans/{pid}/rounds/{r}/claim")
        if status != 200:
            raise AssertionError(f"claim r{r} 失败: {status} {snap}")
        snapshots[r] = snap
        due = []
        for res in ("clamp", "rack"):
            ticket = snap.get(res)
            if ticket and ticket.get("due_round") == r:
                due.append(ticket)
        for ticket in due:
            body = {"round": r, "seam_id": ticket["seam_id"], "result": "dry"}
            if (
                delay
                and not injected
                and r == delay["round"]
                and ticket["seam_id"] == delay["seam_id"]
                and ticket["phase"] == delay["phase"]
            ):
                body = {
                    "round": r,
                    "seam_id": ticket["seam_id"],
                    "result": "delay",
                    "delay_rounds": delay["delay_rounds"],
                    "note": delay.get("note"),
                }
                injected = True
            status, rep = call("POST", f"/api/plans/{pid}/reports", body)
            if status != 200:
                raise AssertionError(f"report r{r} {ticket['seam_id']} 失败: {status} {rep}")
        status, state = call("GET", f"/api/plans/{pid}")
        if status != 200:
            raise AssertionError(f"GET plan 失败: {status} {state}")
        if state["status"] in ("completed", "closed"):
            return state, injected, snapshots
        r += 1
    raise AssertionError(f"方案 {pid} 在 {max_rounds} 轮内未收尾")


def main() -> int:
    print(f"== 道具工坊派工 API 端到端自检，目标 {BASE} ==")
    if not wait_for_health():
        print(f"[FATAL] 服务未在 {BASE} 就绪（请先 docker compose up --build 或启动 uvicorn）")
        return 2
    _, health = call("GET", "/health")
    check("健康检查 /health", health.get("status") == "ok", str(health.get("resources")))

    status, demo = call("GET", "/api/demo/scenarios")
    check("演示场景接口", status == 200 and len(demo.get("scenarios", [])) >= 3)
    req_by_key = {s["key"]: s["request"] for s in demo["scenarios"]}

    # ------------------------------------------------------------ 试一：零转托
    print("\n-- 试一：同一组接缝 · 零转托（deadline=16, cap=0）--")
    status, plan1 = call("POST", "/api/plans", req_by_key["zero-transfer"])
    check("创建零转托方案 201", status == 201, f"status={status}")
    pid1 = plan1.get("plan_id")
    check("转托次数=0", plan1.get("transfer_count") == 0, str(plan1.get("transfer_count")))
    check("预计完工=第16轮", plan1.get("expected_finish_round") == 16,
          str(plan1.get("expected_finish_round")))
    check("逐轮工序列出16轮且全程不用托架",
          len(plan1.get("rounds", [])) == 16 and all(row["rack"] is None for row in plan1["rounds"]))
    state1, injected1, _ = drive(pid1)
    check("零转托全程 dry 后 completed", state1["status"] == "completed", state1["status"])
    check("实际完工轮次=16", state1["forecast_finish_round"] == 16,
          str(state1["forecast_finish_round"]))
    check("6 道缝全部干透", all(v == "dry" for v in state1["seam_states"].values()),
          json.dumps(state1["seam_states"], ensure_ascii=False))
    check("零转托无延期注入", injected1 is False)

    # ------------------------------------------------------------ 试二：赶工
    print("\n-- 试二：同一组接缝 · 赶工（deadline=11, cap=3）--")
    status, plan2 = call("POST", "/api/plans", req_by_key["rush"])
    check("创建赶工方案 201", status == 201, f"status={status}")
    pid2 = plan2.get("plan_id")
    check("赶工方案可行", plan2.get("feasible_at_creation") is True)
    check("预计完工 <= 第11轮", plan2.get("expected_finish_round", 99) <= 11,
          str(plan2.get("expected_finish_round")))
    check("转托次数在限额内且>=1",
          1 <= plan2.get("transfer_count", 0) <= 3, str(plan2.get("transfer_count")))
    check("逐轮表中出现托架工序", any(row["rack"] for row in plan2["rounds"]))
    state2, _, snaps2 = drive(pid2)
    check("赶工循环 completed", state2["status"] == "completed", state2["status"])
    check("实际转托次数=方案次数", state2["transfers_done"] == plan2["transfer_count"],
          f"{state2['transfers_done']} vs {plan2['transfer_count']}")
    check("S2 先夹1轮（第4轮 clamp_set）",
          snaps2[4]["clamp"] and snaps2[4]["clamp"]["phase"] == "clamp_set",
          json.dumps(snaps2[4].get("clamp"), ensure_ascii=False))

    # 附：限额内不可行的极限赶工必须如实回报
    status, plan3b = call("POST", "/api/plans", req_by_key["rush-beyond-cap"])
    check("极限赶工(deadline=10,cap=3) 回包 feasible=false 且最优=11",
          status == 201 and plan3b.get("feasible_at_creation") is False
          and plan3b.get("expected_finish_round") == 11,
          f"feasible={plan3b.get('feasible_at_creation')} finish={plan3b.get('expected_finish_round')}")

    # ------------------------------------------------------- 试三：转托后延期
    print("\n-- 试三：同一组接缝 · 转托后延期（deadline=12, cap=4，S2 托架延3轮）--")
    status, plan3 = call("POST", "/api/plans", req_by_key["transfer-delay"])
    check("创建转托方案 201", status == 201, f"status={status}")
    pid3 = plan3.get("plan_id")
    check("基线预计12轮、2次转托",
          plan3.get("expected_finish_round") == 12 and plan3.get("transfer_count") == 2,
          f"finish={plan3.get('expected_finish_round')} tr={plan3.get('transfer_count')}")
    delay = {"round": 6, "seam_id": "S2", "phase": "rack", "delay_rounds": 3,
             "note": "S2 托架养护到期，延期3轮继续占托架"}
    state3, injected3, snaps3 = drive(pid3, delay=delay)
    check("延期票已注入", injected3 is True)
    check("延期后预测完工=第15轮（越过交工12轮）",
          state3["forecast_finish_round"] == 15, str(state3["forecast_finish_round"]))
    check("方案进入 halted/closed", state3["status"] == "closed" and state3["halted"] is True,
          state3["status"])
    check("停派触发轮次=第6轮", state3.get("halt_round") == 6, str(state3.get("halt_round")))
    check("S2 延期后第7-9轮仍以 continue 票占用托架（在做的仍可报工）",
          snaps3[7]["rack"] and snaps3[7]["rack"]["kind"] == "continue"
          and snaps3[9]["rack"]["due_round"] == 9,
          json.dumps(snaps3[7].get("rack"), ensure_ascii=False))
    check("S2 最终第9轮报干",
          state3["reports"][-1]["seam_id"] == "S2" and state3["reports"][-1]["result"] == "dry")
    check("未开工的 S4/S5/S6 保持 pending（停派新活）",
          all(state3["seam_states"][s] == "pending" for s in ("S4", "S5", "S6")),
          json.dumps(state3["seam_states"], ensure_ascii=False))

    status, snap10 = call("POST", f"/api/plans/{pid3}/rounds/10/claim")
    suppressed = {s["seam_id"] for s in snap10.get("suppressed", [])} if status == 200 else set()
    check("停工后第10轮领单无新票且压制 S4 等",
          status == 200 and snap10.get("clamp") is None and snap10.get("rack") is None
          and "S4" in suppressed,
          f"status={status} suppressed={sorted(suppressed)}")

    # ------------------------------------------------------------ 接口校验
    print("\n-- 接口边界与错误码 --")
    bad_deadline = dict(req_by_key["zero-transfer"], deadline_round=17)
    status, _ = call("POST", "/api/plans", bad_deadline)
    check("交工轮次>16 被 422 拒绝", status == 422, f"status={status}")

    seven = dict(req_by_key["zero-transfer"])
    seven["seams"] = DEMO_SEAMS7 = req_by_key["zero-transfer"]["seams"] + [
        {"id": "S7", "name": "第七道", "predecessors": [], "keep_clamp_rounds": 1, "rack_rounds": 1}
    ]
    status, _ = call("POST", "/api/plans", seven)
    check("接缝超过6道被 422 拒绝", status == 422, f"status={status}")

    cycle = {"deadline_round": 16, "max_transfers": 0, "seams": [
        {"id": "A", "predecessors": ["B"], "keep_clamp_rounds": 1, "rack_rounds": 1},
        {"id": "B", "predecessors": ["A"], "keep_clamp_rounds": 1, "rack_rounds": 1}]}
    status, body = call("POST", "/api/plans", cycle)
    check("前置环被 422 INVALID_SEAMS 拒绝",
          status == 422 and body.get("detail", {}).get("code") == "INVALID_SEAMS",
          f"status={status}")

    status, _ = call("GET", "/api/plans/plan_does_not_exist")
    check("不存在的方案返回 404", status == 404, f"status={status}")

    print(f"\n== 自检结果：{PASS} 通过 / {FAIL} 失败 ==")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
