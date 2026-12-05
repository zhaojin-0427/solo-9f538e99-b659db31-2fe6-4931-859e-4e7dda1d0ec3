#!/usr/bin/env python3
"""停派修复的 /docs 同款演示脚本（纯标准库）。

对正在运行的服务（本地 uvicorn 或 `docker compose up --build` 后的
http://localhost:8000）演示题面要求的两段闭环：

  演示 A · 开单即停：
      POST /api/plans 用 demo 场景 rush-beyond-cap（交工 10、转托上限 3，
      限额内最短仍 11 轮）-> 方案创建即 halted；逐轮 claim 1..11，
      所有票均为 null，被压制工序覆盖全部 9 道工序——重点看第 5 轮
      S2 的托架票也在 suppressed 中（修复前会漏发成可领的 rack 票）；
      再尝试对 S2 第 6 轮报干透 -> 409 拒绝。

  演示 B · 中途停派后的收尾：
      POST /api/plans 用 transfer-delay（交工 12、上限 4）；
      第 6 轮对 S2#rack 报延期 3 -> halt（整单预测 15 冻结，在制收尾轮 9）；
      第 7-9 轮 S2 托架 continue 续占原托架，第 9 轮报干 -> closed；
      继续领第 10-15 轮，S4/S5/S6 的夹固与托架工序全部 suppressed，
      对 S6 第 14 轮报工被拒；重领第 9 轮返回原票。

用法::

    python3 scripts/demo_halt_flows.py
    BASE_URL=http://localhost:8000 python3 scripts/demo_halt_flows.py
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request

BASE = os.environ.get("BASE_URL", "http://127.0.0.1:8000").rstrip("/")
PASS = 0
FAIL = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f"  ✅ {name}" + (f" — {detail}" if detail else ""))
    else:
        FAIL += 1
        print(f"  ❌ {name}" + (f" — {detail}" if detail else ""))


def call(method: str, path: str, body=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        try:
            return exc.code, json.loads(raw)
        except json.JSONDecodeError:
            return exc.code, {"raw": raw}


def wait_health() -> bool:
    for _ in range(40):
        try:
            st, body = call("GET", "/health")
            if st == 200 and body.get("status") == "ok":
                return True
        except Exception:  # noqa: BLE001
            pass
        time.sleep(1)
    return False


def ident(snap: dict) -> dict:
    return {
        "clamp": (snap.get("clamp") or {}).get("op_key"),
        "rack": (snap.get("rack") or {}).get("op_key"),
        "suppressed": sorted(x["op_key"] for x in snap.get("suppressed", [])),
    }


def docs_walkthrough_hint() -> None:
    print("\n" + "=" * 78)
    print("在浏览器打开 http://localhost:8000/docs ，按下面顺序操作（本脚本自动执行同一序列）")
    print("=" * 78)
    print("""
[演示 A · 开单即停]
  1) GET  /api/demo/scenarios            复制 key=rush-beyond-cap 的 request
  2) POST /api/plans                     粘贴该 request -> 回包 status="halted",
                                         halt_round=0, feasible_at_creation=false,
                                         expected_finish_round=11
  3) 依次 POST /api/plans/{id}/rounds/1/claim ... /rounds/11/claim
     每轮回包 clamp/rack 均为 null；suppressed 列出本轮停派工序。
     第 5 轮 suppressed 同时含 S3#keep 与 S2#rack（旧缺陷会把 S2#rack 当新票发出）。
  4) POST /api/plans/{id}/reports  {"round":6,"seam_id":"S2","result":"dry"}
     -> 409 NO_DUE_REPORT（detail.stopped_seam=true）

[演示 B · 中途停派后的收尾]
  1) POST /api/plans                     使用 key=transfer-delay 的 request
  2) r1/r2 claim；r3 claim 后对 S1 keep 报 dry
  3) r4 claim 领 S2#set（1 轮夹固）并对 r4 的 S2 报 dry -> transfers_done=1
  4) r5 claim 领 S3#keep + S2#rack；r6 claim 后先报 S3 dry，再对 S2 报：
     {"round":6,"seam_id":"S2","result":"delay","delay_rounds":3}
     -> status=halted, halt_round=6,
        halt_forecast_finish_round=15（停派时整单预计）,
        wip_forecast_finish_round=9（在制 S2 收尾轮）
  5) r7/r8/r9 claim：rack 均为 S2#rack 的 continue（续占原托架，due=9）；
     r9 对 S2 报 dry -> status=closed，S4/S5/S6 仍 pending
  6) 继续 claim r10..r15：S4#keep(r10-12)、S6#set(r13)、
     S5#keep+S6#rack(r14-15) 全部进入 suppressed，无任何新票
  7) GET /api/plans/{id} 查看 halt_forecast_finish_round / wip_forecast_finish_round /
     next_round_preview / wip_rounds / events
""".strip())


def demo_creation_halt(req: dict) -> None:
    print("\n" + "#" * 78)
    print("# 演示 A · 开单即停：基线不可行 -> 全部未开工缝停派，任何工序不得领/报/占")
    print("#" * 78)
    st, plan = call("POST", "/api/plans", req)
    check("A1 创建返回 201", st == 201, f"status={st}")
    pid = plan["plan_id"]
    check("A2 创建即 halted / halt_round=0 / 基线 11 轮",
          plan["status"] == "halted" and plan["halt_round"] == 0
          and plan["expected_finish_round"] == 11 and plan["feasible_at_creation"] is False,
          f"{plan['status']} halt_round={plan['halt_round']}")

    all_supp: set[str] = set()
    preview_ok = True
    for r in range(1, 12):
        st, snap = call("POST", f"/api/plans/{pid}/rounds/{r}/claim")
        check(f"A3-r{r} 无夹具/托架票", st == 200 and snap.get("clamp") is None
              and snap.get("rack") is None,
              f"suppressed={[x['op_key'] for x in snap.get('suppressed', [])]}")
        all_supp.update(x["op_key"] for x in snap.get("suppressed", []))
        gst, g = call("GET", f"/api/plans/{pid}")
        if r < 11:
            cst, nxt = call("POST", f"/api/plans/{pid}/rounds/{r + 1}/claim")
            # 正式领 r+1 后，下一轮循环会重放；此处只比对预告身份
            preview_ok &= gst == 200 and ident(g["next_round_preview"]) == ident(nxt)
    check("A4 每轮 GET 下一轮预告与实际领票一致", preview_ok)
    check("A5 压制名单含全部工序且重点含 S2#rack（题面缺陷点）",
          {"S2#rack", "S4#rack", "S6#rack", "S2#set", "S4#set", "S6#set",
           "S1#keep", "S3#keep", "S5#keep"} <= all_supp,
          sorted(all_supp))

    st, rep = call("POST", f"/api/plans/{pid}/reports",
                   {"round": 6, "seam_id": "S2", "result": "dry"})
    check("A6 对未领夹固票的 S2 托架报干透 -> 409 stopped_seam",
          st == 409 and rep.get("detail", {}).get("stopped_seam") is True,
          f"status={st} code={rep.get('detail', {}).get('code')}")
    st, state = call("GET", f"/api/plans/{pid}")
    check("A7 方案视图：整单预测11 / 在制收尾轮 null / 6 缝 pending / 无报工",
          state["halt_forecast_finish_round"] == 11
          and state["wip_forecast_finish_round"] is None
          and len(state["stopped_seam_ids"]) == 6 and state["reports"] == []
          and all(v == "pending" for v in state["seam_states"].values()),
          f"haltF={state.get('halt_forecast_finish_round')} wipF={state.get('wip_forecast_finish_round')}")


def demo_mid_halt_winddown(req: dict) -> None:
    print("\n" + "#" * 78)
    print("# 演示 B · 中途停派后的收尾：S2 托架延期续占 -> 第9轮报干关闭 -> 尾缝全压制")
    print("#" * 78)
    st, plan = call("POST", "/api/plans", req)
    check("B1 创建转托延期方案 201", st == 201, f"status={st}")
    pid = plan["plan_id"]

    for r in (1, 2):
        call("POST", f"/api/plans/{pid}/rounds/{r}/claim")
    call("POST", f"/api/plans/{pid}/rounds/3/claim")
    call("POST", f"/api/plans/{pid}/reports", {"round": 3, "seam_id": "S1", "result": "dry"})
    st4, s4 = call("POST", f"/api/plans/{pid}/rounds/4/claim")  # S2#set（1 轮夹固）
    check("B1b 第4轮领到 S2 夹固票并报 dry（夹固完成、转托架）",
          st4 == 200 and s4["clamp"]["op_key"] == "S2#set")
    st_r4, _ = call("POST", f"/api/plans/{pid}/reports",
                    {"round": 4, "seam_id": "S2", "result": "dry"})
    check("B1c 第4轮 S2 夹固报干 200（transfers_done=1）", st_r4 == 200)
    call("POST", f"/api/plans/{pid}/rounds/5/claim")  # S3#keep + S2#rack
    st, s6 = call("POST", f"/api/plans/{pid}/rounds/6/claim")
    check("B2 第6轮两张到期票：S3 keep 与 S2 rack",
          st == 200 and s6["clamp"]["seam_id"] == "S3" and s6["rack"]["seam_id"] == "S2"
          and s6["clamp"]["due_round"] == 6 and s6["rack"]["due_round"] == 6,
          f"status={st} body={json.dumps(s6, ensure_ascii=False)[:160]}")
    call("POST", f"/api/plans/{pid}/reports", {"round": 6, "seam_id": "S3", "result": "dry"})
    st, rep_delay = call("POST", f"/api/plans/{pid}/reports", {
        "round": 6, "seam_id": "S2", "result": "delay", "delay_rounds": 3})
    check("B3 S2 托架延期3 -> halted，整单预测15、在制收尾轮9",
          st == 200 and rep_delay["status"] == "halted" and rep_delay["halt_round"] == 6
          and rep_delay["halt_forecast_finish_round"] == 15
          and rep_delay["wip_forecast_finish_round"] == 9,
          f"status={rep_delay.get('status')}")
    preview7 = rep_delay["next_round_tickets_preview"]

    snaps = {}
    for r in (7, 8, 9):
        st, snap = call("POST", f"/api/plans/{pid}/rounds/{r}/claim")
        snaps[r] = snap
        if r == 7:
            check("B4 第7轮预告与实际领票一致", ident(preview7) == ident(snap))
        check(f"B5-r{r} S2 托架 continue 续占原托架（due=9）",
              snap["rack"] and snap["rack"]["op_key"] == "S2#rack"
              and snap["rack"]["kind"] == "continue" and snap["rack"]["due_round"] == 9,
              json.dumps(snap.get("rack"), ensure_ascii=False))
    st, rep9 = call("POST", f"/api/plans/{pid}/reports",
                    {"round": 9, "seam_id": "S2", "result": "dry"})
    check("B6 第9轮 S2 报干 -> closed，S4/S5/S6 停派",
          st == 200 and rep9["status"] == "closed"
          and rep9["stopped_seam_ids"] == ["S4", "S5", "S6"],
          f"status={rep9.get('status')}")

    expected = {10: {"S4#keep"}, 11: {"S4#keep"}, 12: {"S4#keep"}, 13: {"S6#set"},
                14: {"S5#keep", "S6#rack"}, 15: {"S5#keep", "S6#rack"}}
    ok = True
    for r, want in expected.items():
        st, snap = call("POST", f"/api/plans/{pid}/rounds/{r}/claim")
        got = {x["op_key"] for x in snap.get("suppressed", [])}
        if not (st == 200 and snap["clamp"] is None and snap["rack"] is None and got == want):
            ok = False
            print(f"     r{r} 实际 tickets={ident(snap)} supp={sorted(got)}")
    check("B7 第10-15轮尾缝全部工序（含 S6#rack）压制、无票", ok)

    st, rep_bad = call("POST", f"/api/plans/{pid}/reports",
                       {"round": 14, "seam_id": "S6", "result": "dry"})
    check("B8 对停派缝 S6 第14轮报干被拒",
          st == 409 and rep_bad["detail"].get("stopped_seam") is True)
    st, replay = call("POST", f"/api/plans/{pid}/rounds/9/claim")
    check("B9 重领第9轮返回原 S2#rack continue 票（replay）",
          st == 200 and replay.get("replay") is True
          and replay["rack"]["op_key"] == "S2#rack" and replay["rack"]["due_round"] == 9)
    st, state = call("GET", f"/api/plans/{pid}")
    check("B10 GET 同时显示两个轮次与在制轮表",
          state["halt_forecast_finish_round"] == 15
          and state["wip_forecast_finish_round"] == 9
          and any(row["rack"] and row["rack"]["op_key"] == "S2#rack" for row in state["wip_rounds"]),
          f"haltF={state.get('halt_forecast_finish_round')} wipF={state.get('wip_forecast_finish_round')}")


def main() -> int:
    print(f"== 停派修复 /docs 同款演示，目标 {BASE} ==")
    if not wait_health():
        print(f"[FATAL] 服务未就绪：请先 `docker compose up --build` 或 `uvicorn app.main:app --port 8000`")
        return 2
    _, demo = call("GET", "/api/demo/scenarios")
    req_by_key = {s["key"]: s["request"] for s in demo["scenarios"]}
    docs_walkthrough_hint()
    demo_creation_halt(req_by_key["rush-beyond-cap"])
    demo_mid_halt_winddown(req_by_key["transfer-delay"])
    print(f"\n== 演示自检结果：{PASS} 通过 / {FAIL} 失败 ==")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
