"""派工方案的内存仓库与逐轮领单/报工状态机。

状态流转
--------
Plan.status:
``created`` 已建方案（基线可行）→ 首次 claim 后 ``running``；
任一时刻重排预测完工 > 交工轮次 → ``halted``（停派未开工缝的新活，
已开工工序继续领票/报工）；
所有接缝干透 → ``completed``；
``halted`` 后所有“已开工”的接缝都收尾、只剩从未开工的缝 → ``closed``。

轮次推进是严格逐轮的：claim(r) 只接受 r == next_claim_round（重放已领轮
返回当时快照），且领第 r 轮前必须把第 r-1 轮到期的报工补齐。
"""
from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

from .errors import ApiError
from .scheduler import (
    CLAMP,
    RACK,
    KEEP,
    TRANSFER,
    Op,
    Placement,
    RoutePlan,
    choose_baseline,
    round_table,
    solve_schedule,
    validate_seams,
)
from .schemas import PlanCreate, ReportIn, SeamIn

# 接缝运行态
ST_PENDING = "pending"  # 尚未开工（首道工序未领票）
ST_ACTIVE = "in_progress"  # 已开工，尚有工序未干透
ST_DRY = "dry"  # 整条缝已报干透

# 方案状态
PS_CREATED = "created"
PS_RUNNING = "running"
PS_HALTED = "halted"
PS_COMPLETED = "completed"
PS_CLOSED = "closed"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class OpRuntime:
    key: str
    seam_id: str
    phase: str
    method: str
    resource: str
    duration: int
    status: str = "pending"  # pending | active | done
    start: Optional[int] = None
    end: Optional[int] = None  # 当前到期末轮（延期会推后）
    done_round: Optional[int] = None
    delay_rounds: int = 0


@dataclass
class Plan:
    id: str
    created_at: str
    req: PlanCreate
    baseline: RoutePlan
    ops: list[Op]
    op_by_key: dict[str, Op]
    op_rt: dict[str, OpRuntime]
    routing: dict[str, str]
    seam_state: dict[str, str]
    live_placements: dict[str, Placement]
    forecast_finish_round: int
    transfers_planned: int
    transfers_done: int = 0
    status: str = PS_CREATED
    halt_round: Optional[int] = None
    halt_reason: Optional[str] = None
    next_claim_round: int = 1
    claimed_rounds: dict[int, dict[str, Any]] = field(default_factory=dict)
    due_registry: dict[int, set[str]] = field(default_factory=dict)
    events: list[dict[str, Any]] = field(default_factory=list)
    reports: list[dict[str, Any]] = field(default_factory=list)
    schedule_version: int = 0

    def add_event(self, etype: str, **payload: Any) -> dict[str, Any]:
        evt = {"seq": len(self.events) + 1, "type": etype, "at": _now(), **payload}
        self.events.append(evt)
        return evt


class Workshop:
    def __init__(self) -> None:
        self._plans: dict[str, Plan] = {}
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ 创建
    def create_plan(self, req: PlanCreate) -> Plan:
        with self._lock:
            try:
                validate_seams(req.seams)
            except ValueError as exc:
                raise ApiError(422, "INVALID_SEAMS", str(exc)) from exc

            baseline = choose_baseline(req.seams, req.deadline_round, req.max_transfers)
            plan_id = f"plan_{uuid.uuid4().hex[:12]}"
            ops = baseline.ops
            op_rt: dict[str, OpRuntime] = {}
            for op in ops:
                op_rt[op.key] = OpRuntime(
                    key=op.key,
                    seam_id=op.seam_id,
                    phase=op.phase,
                    method=op.method,
                    resource=op.resource,
                    duration=op.duration,
                )
            seam_state = {s.id: ST_PENDING for s in req.seams}
            forecast = baseline.makespan
            plan = Plan(
                id=plan_id,
                created_at=_now(),
                req=req,
                baseline=baseline,
                ops=ops,
                op_by_key={op.key: op for op in ops},
                op_rt=op_rt,
                routing=dict(baseline.routing),
                seam_state=seam_state,
                live_placements=dict(baseline.placements),
                forecast_finish_round=forecast,
                transfers_planned=baseline.transfers,
            )
            if baseline.makespan > req.deadline_round:
                plan.status = PS_HALTED
                plan.halt_round = 0  # 基线即不可行，尚未进入逐轮执行
                plan.halt_reason = (
                    f"限额内最优基线预计第 {baseline.makespan} 轮完工，"
                    f"晚于交工轮次 {req.deadline_round}；按规则停派新活"
                )
                plan.add_event(
                    "halt",
                    round=0,
                    reason=plan.halt_reason,
                    forecast_finish_round=forecast,
                    deadline_round=req.deadline_round,
                )
            plan.add_event(
                "plan_created",
                deadline_round=req.deadline_round,
                max_transfers=req.max_transfers,
                expected_finish_round=baseline.makespan,
                transfer_count=baseline.transfers,
                routing=dict(baseline.routing),
                feasible=baseline.makespan <= req.deadline_round,
            )
            self._plans[plan_id] = plan
            return plan

    def get_plan(self, plan_id: str) -> Plan:
        plan = self._plans.get(plan_id)
        if plan is None:
            raise ApiError(404, "PLAN_NOT_FOUND", f"派工方案不存在: {plan_id}")
        return plan

    def list_plans(self) -> list[dict[str, Any]]:
        with self._lock:
            return [self._summary(p) for p in self._plans.values()]

    # ------------------------------------------------------------------ 领单
    def claim_round(self, plan_id: str, round_no: int) -> dict[str, Any]:
        with self._lock:
            plan = self.get_plan(plan_id)
            if round_no < 1:
                raise ApiError(422, "BAD_ROUND", "轮次必须从 1 开始")

            # 重放已领轮：返回当时的领单快照（幂等）
            if round_no < plan.next_claim_round:
                snap = plan.claimed_rounds.get(round_no)
                if snap is None:  # pragma: no cover - 一致性防御
                    raise ApiError(409, "ROUND_NOT_CLAIMED", f"第 {round_no} 轮尚未领单")
                return {"replay": True, **snap}

            if round_no > plan.next_claim_round:
                raise ApiError(
                    409,
                    "ROUND_OUT_OF_ORDER",
                    f"必须逐轮领单：下一应领第 {plan.next_claim_round} 轮，"
                    f"不能直接领第 {round_no} 轮",
                    extra={"next_claim_round": plan.next_claim_round},
                )

            # 报工屏障：上一轮到期的工序必须都已报工
            prev = round_no - 1
            outstanding = {
                k: self._ticket_brief(plan, k)
                for k in plan.due_registry.get(prev, set())
                if plan.op_rt[k].status != "done"
            }
            if outstanding:
                raise ApiError(
                    409,
                    "REPORTS_PENDING",
                    f"第 {prev} 轮到期的工序尚未报工，补齐后才能领第 {round_no} 轮",
                    extra={"round": prev, "pending": list(outstanding.values())},
                )

            snap = self._issue_round(plan, round_no)
            return {"replay": False, **snap}

    def claim_next(self, plan_id: str) -> dict[str, Any]:
        with self._lock:
            plan = self.get_plan(plan_id)
            return self.claim_round(plan_id, plan.next_claim_round)

    def _issue_round(self, plan: Plan, r: int) -> dict[str, Any]:
        tickets: dict[str, Optional[dict[str, Any]]] = {CLAMP: None, RACK: None}
        suppressed: list[dict[str, Any]] = []

        for resource in (CLAMP, RACK):
            covering = self._op_covering(plan, resource, r)
            if covering is None:
                continue
            op, placement = covering
            rt = plan.op_rt[op.key]

            if rt.status == "active":
                kind = "continue"
            else:
                kind = "new"
                first_op = op.phase in ("keep", "clamp_set")
                if (
                    plan.status in (PS_HALTED, PS_CLOSED)
                    and first_op
                    and plan.seam_state[op.seam_id] == ST_PENDING
                ):
                    # 赶不上交工轮次：未开工缝的首道工序停派
                    suppressed.append(
                        {
                            "op_key": op.key,
                            "seam_id": op.seam_id,
                            "phase": op.phase,
                            "resource": resource,
                            "planned_start_round": placement.start,
                            "planned_due_round": placement.end,
                            "reason": plan.halt_reason or "方案已停派新活",
                        }
                    )
                    plan.add_event(
                        "dispatch_suppressed",
                        round=r,
                        op_key=op.key,
                        seam_id=op.seam_id,
                        resource=resource,
                    )
                    continue

                # 正式发新票：工序进入在做，锁定本次占用区间
                rt.status = "active"
                rt.start = placement.start
                rt.end = placement.end

            ticket = {
                "ticket_id": f"T{plan.id[-6:]}-r{r}-{resource[0].upper()}",
                "round": r,
                "resource": resource,
                "kind": kind,
                "op_key": op.key,
                "seam_id": op.seam_id,
                "seam_name": self._seam_name(plan, op.seam_id),
                "phase": op.phase,
                "method": op.method,
                "duration_rounds": op.duration,
                "start_round": rt.start,
                "due_round": rt.end,
                "report_due_round": rt.end,
                "delay_rounds_so_far": rt.delay_rounds,
            }
            tickets[resource] = ticket
            plan.due_registry.setdefault(rt.end, set()).add(op.key)
            plan.add_event(
                "ticket_issued",
                round=r,
                resource=resource,
                op_key=op.key,
                seam_id=op.seam_id,
                kind=kind,
                due_round=rt.end,
            )

        if plan.status == PS_CREATED:
            plan.status = PS_RUNNING

        snap = {
            "round": r,
            "clamp": tickets[CLAMP],
            "rack": tickets[RACK],
            "suppressed": suppressed,
            "halted": plan.status == PS_HALTED,
            "status": plan.status,
            "next_claim_round": r + 1,
        }
        plan.claimed_rounds[r] = snap
        plan.next_claim_round = r + 1
        return snap

    # ------------------------------------------------------------------ 报工
    def submit_report(self, plan_id: str, req: ReportIn) -> dict[str, Any]:
        with self._lock:
            plan = self.get_plan(plan_id)

            if req.round >= plan.next_claim_round:
                raise ApiError(
                    409,
                    "REPORT_ROUND_NOT_CLAIMED",
                    f"第 {req.round} 轮尚未领单，不能报工；当前已领到第 {plan.next_claim_round - 1} 轮",
                    extra={"next_claim_round": plan.next_claim_round},
                )

            due_keys = [
                k
                for k in plan.due_registry.get(req.round, set())
                if plan.op_rt[k].seam_id == req.seam_id
                and plan.op_rt[k].status == "active"
            ]
            if not due_keys:
                current = self._seam_due_info(plan, req.seam_id)
                raise ApiError(
                    409,
                    "NO_DUE_REPORT",
                    f"接缝 {req.seam_id} 在第 {req.round} 轮没有到期工序可报工",
                    extra={"seam_id": req.seam_id, "current_due": current},
                )
            key = due_keys[0]
            rt = plan.op_rt[key]
            op = plan.op_by_key[key]

            report_rec: dict[str, Any] = {
                "seq": len(plan.reports) + 1,
                "round": req.round,
                "seam_id": req.seam_id,
                "op_key": key,
                "resource": op.resource,
                "phase": op.phase,
                "result": req.result,
                "note": req.note,
                "at": _now(),
            }

            if req.result == "dry":
                rt.status = "done"
                rt.done_round = req.round
                plan.due_registry.get(req.round, set()).discard(key)
                report_rec["completed_round"] = req.round
                plan.add_event(
                    "report_dry",
                    round=req.round,
                    seam_id=req.seam_id,
                    op_key=key,
                    resource=op.resource,
                    phase=op.phase,
                )
                if op.phase == "clamp_set":
                    # 转托路线的夹固轮完成：夹具腾出，接缝转到托架
                    plan.seam_state[req.seam_id] = ST_ACTIVE
                    plan.transfers_done += 1
                    plan.add_event(
                        "transfer_to_rack",
                        round=req.round,
                        seam_id=req.seam_id,
                        transfer_count_done=plan.transfers_done,
                    )
                else:
                    plan.seam_state[req.seam_id] = ST_DRY
                    plan.add_event(
                        "seam_dry",
                        round=req.round,
                        seam_id=req.seam_id,
                    )
            else:
                n = req.delay_rounds or 0
                if n < 1:
                    raise ApiError(
                        422, "DELAY_ROUNDS_REQUIRED", "result=delay 时必须提供 >=1 的 delay_rounds"
                    )
                old_due = rt.end if rt.end is not None else req.round
                new_due = req.round + n
                rt.delay_rounds += n
                rt.end = new_due  # 延期继续占着原资源，占用末轮推后
                plan.due_registry.get(req.round, set()).discard(key)
                plan.due_registry.setdefault(new_due, set()).add(key)
                report_rec["delay_rounds"] = n
                report_rec["previous_due_round"] = old_due
                report_rec["new_due_round"] = new_due
                plan.add_event(
                    "report_delay",
                    round=req.round,
                    seam_id=req.seam_id,
                    op_key=key,
                    resource=op.resource,
                    phase=op.phase,
                    delay_rounds=n,
                    new_due_round=new_due,
                )

            plan.reports.append(report_rec)

            # 按实况重排剩余工序
            self._reschedule(plan)
            self._update_status_after_report(plan, req.round)

            return {
                "accepted": True,
                "report": report_rec,
                "plan_id": plan.id,
                "status": plan.status,
                "halted": plan.status == PS_HALTED,
                "halt_reason": plan.halt_reason,
                "forecast_finish_round": plan.forecast_finish_round,
                "deadline_round": plan.req.deadline_round,
                "transfers_done": plan.transfers_done,
                "seam_states": dict(plan.seam_state),
                "next_claim_round": plan.next_claim_round,
                "next_round_tickets_preview": self._preview_next_round(plan),
            }

    # ------------------------------------------------------------------ 重排
    def _reschedule(self, plan: Plan) -> None:
        fixed: dict[str, tuple[int, int]] = {}
        completed: dict[str, int] = {}
        for key, rt in plan.op_rt.items():
            if rt.status == "active":
                if rt.start is None or rt.end is None:  # pragma: no cover
                    continue
                fixed[key] = (rt.start, rt.end)
            elif rt.status == "done" and rt.done_round is not None:
                completed[key] = rt.done_round

        placements, makespan = solve_schedule(
            plan.ops,
            fixed=fixed,
            completed=completed,
            # 已领到第 next_claim_round-1 轮；未开工工序最早只能进下一轮
            min_start=plan.next_claim_round,
        )
        # 求解结果只含 fixed + 待排工序；补回已完成工序的实际区间，
        # 使逐轮表能完整呈现历史轮次。
        for key, rt in plan.op_rt.items():
            if (
                rt.status == "done"
                and key not in placements
                and rt.start is not None
                and rt.done_round is not None
            ):
                placements[key] = Placement(key, rt.start, rt.done_round)
        plan.live_placements = placements
        plan.schedule_version += 1
        done_max = max((rt.done_round or 0) for rt in plan.op_rt.values())
        plan.forecast_finish_round = max(makespan, done_max)

    def _update_status_after_report(self, plan: Plan, round_no: int) -> None:
        all_dry = all(st == ST_DRY for st in plan.seam_state.values())
        if all_dry:
            plan.status = PS_COMPLETED
            if plan.halt_reason is not None and plan.halt_round is not None and plan.halt_round > 0:
                # 曾触发停派，但所有缝最终都在限额前后完工（保留 halt 痕迹）
                plan.add_event(
                    "plan_completed_after_halt",
                    round=round_no,
                    final_finish_round=plan.forecast_finish_round,
                )
            else:
                plan.add_event(
                    "plan_completed",
                    round=round_no,
                    final_finish_round=plan.forecast_finish_round,
                )
            return

        if plan.forecast_finish_round > plan.req.deadline_round:
            if plan.status not in (PS_HALTED, PS_CLOSED):
                plan.status = PS_HALTED
                plan.halt_round = round_no
                plan.halt_reason = (
                    f"第 {round_no} 轮报工后按实况重排，预计第 "
                    f"{plan.forecast_finish_round} 轮完工，晚于交工轮次 "
                    f"{plan.req.deadline_round}；停止派发未开工接缝的新活，在做工序继续报工"
                )
                plan.add_event(
                    "halt",
                    round=round_no,
                    reason=plan.halt_reason,
                    forecast_finish_round=plan.forecast_finish_round,
                    deadline_round=plan.req.deadline_round,
                )
            elif plan.status == PS_HALTED and plan.halt_reason:
                # 预测进一步变化时刷新原因中的预测轮次
                plan.halt_reason = (
                    f"实况重排预计第 {plan.forecast_finish_round} 轮完工，"
                    f"晚于交工轮次 {plan.req.deadline_round}；停派新活、在做继续"
                )

        # halted 后，已开工的缝全部收尾 => 方案关闭（未开工缝不再派）
        if plan.status == PS_HALTED:
            wip_remaining = False
            for sid, st in plan.seam_state.items():
                if st == ST_PENDING:
                    continue
                for op in plan.ops:
                    if op.seam_id == sid and plan.op_rt[op.key].status != "done":
                        wip_remaining = True
                        break
                if wip_remaining:
                    break
            if not wip_remaining:
                plan.status = PS_CLOSED
                plan.add_event(
                    "plan_closed_halted",
                    round=round_no,
                    undispatched_seams=[
                        sid for sid, st in plan.seam_state.items() if st == ST_PENDING
                    ],
                )

    # ------------------------------------------------------------------ 辅助
    def _op_covering(
        self, plan: Plan, resource: str, r: int
    ) -> Optional[tuple[Op, Placement]]:
        for op in plan.ops:
            if op.resource != resource:
                continue
            p = plan.live_placements.get(op.key)
            if p is None:
                continue
            if p.start <= r <= p.end:
                return op, p
        return None

    def _seam_name(self, plan: Plan, seam_id: str) -> str:
        for s in plan.req.seams:
            if s.id == seam_id:
                return s.name or seam_id
        return seam_id

    def _ticket_brief(self, plan: Plan, key: str) -> dict[str, Any]:
        rt = plan.op_rt[key]
        return {
            "op_key": key,
            "seam_id": rt.seam_id,
            "phase": rt.phase,
            "resource": rt.resource,
            "due_round": rt.end,
        }

    def _seam_due_info(self, plan: Plan, seam_id: str) -> list[dict[str, Any]]:
        return [
            self._ticket_brief(plan, key)
            for key, rt in plan.op_rt.items()
            if rt.seam_id == seam_id and rt.status == "active"
        ]

    def _preview_next_round(self, plan: Plan) -> dict[str, Any]:
        nxt = plan.next_claim_round
        preview: dict[str, Any] = {"round": nxt, CLAMP: None, RACK: None}
        if plan.status in (PS_COMPLETED, PS_CLOSED):
            return preview
        for res in (CLAMP, RACK):
            found = self._op_covering(plan, res, nxt)
            if found is not None:
                op, p = found
                rt = plan.op_rt[op.key]
                preview[res] = {
                    "op_key": op.key,
                    "seam_id": op.seam_id,
                    "phase": op.phase,
                    "kind": "continue" if rt.status == "active" else "new",
                    "planned_start_round": p.start,
                    "due_round": p.end,
                    "dispatch_blocked": (
                        plan.status == PS_HALTED
                        and rt.status == "pending"
                        and op.phase in ("keep", "clamp_set")
                        and plan.seam_state[op.seam_id] == ST_PENDING
                    ),
                }
        return preview

    # ------------------------------------------------------------------ 序列化
    def _seam_dump(self, s: SeamIn) -> dict[str, Any]:
        return s.model_dump()

    def _summary(self, plan: Plan) -> dict[str, Any]:
        return {
            "plan_id": plan.id,
            "name": plan.req.name or plan.id,
            "created_at": plan.created_at,
            "status": plan.status,
            "deadline_round": plan.req.deadline_round,
            "max_transfers": plan.req.max_transfers,
            "expected_finish_round": plan.baseline.makespan,
            "forecast_finish_round": plan.forecast_finish_round,
            "transfer_count": plan.transfers_planned,
            "transfers_done": plan.transfers_done,
            "halted": plan.status in (PS_HALTED, PS_CLOSED),
            "next_claim_round": plan.next_claim_round,
            "seam_count": len(plan.req.seams),
        }

    def plan_dict(self, plan_id: str) -> dict[str, Any]:
        with self._lock:
            plan = self.get_plan(plan_id)
            return self._serialize(plan)

    def create_plan_dict(self, req: PlanCreate) -> dict[str, Any]:
        plan = self.create_plan(req)
        with self._lock:
            return self._serialize(plan)

    def claim_dict(self, plan_id: str, round_no: int) -> dict[str, Any]:
        return self.claim_round(plan_id, round_no)

    def report_dict(self, plan_id: str, req: ReportIn) -> dict[str, Any]:
        return self.submit_report(plan_id, req)

    def _serialize(self, plan: Plan) -> dict[str, Any]:
        baseline_rounds = round_table(plan.baseline.ops, plan.baseline.placements)
        live_rounds = round_table(
            plan.ops, plan.live_placements, up_to=max(plan.forecast_finish_round, 1)
        )
        op_states = [
            {
                "op_key": rt.key,
                "seam_id": rt.seam_id,
                "phase": rt.phase,
                "method": rt.method,
                "resource": rt.resource,
                "duration_rounds": rt.duration,
                "status": rt.status,
                "start_round": rt.start,
                "due_round": rt.end,
                "done_round": rt.done_round,
                "delay_rounds_total": rt.delay_rounds,
            }
            for rt in sorted(plan.op_rt.values(), key=lambda x: x.key)
        ]
        outstanding = {
            str(r): sorted(k for k in keys if plan.op_rt[k].status == "active")
            for r, keys in sorted(plan.due_registry.items())
            if keys
        }
        return {
            "plan_id": plan.id,
            "name": plan.req.name or plan.id,
            "created_at": plan.created_at,
            "status": plan.status,
            "deadline_round": plan.req.deadline_round,
            "max_transfers": plan.req.max_transfers,
            "feasible_at_creation": plan.baseline.makespan <= plan.req.deadline_round,
            "halted": plan.status in (PS_HALTED, PS_CLOSED),
            "halt_round": plan.halt_round,
            "halt_reason": plan.halt_reason,
            "expected_finish_round": plan.baseline.makespan,
            "forecast_finish_round": plan.forecast_finish_round,
            "transfer_count": plan.transfers_planned,
            "transfers_planned": plan.transfers_planned,
            "transfers_done": plan.transfers_done,
            "transfer_cap": plan.req.max_transfers,
            "routings": dict(plan.routing),
            "seams": [self._seam_dump(s) for s in plan.req.seams],
            # 题面回包要求的“限额内逐轮工序”
            "rounds": baseline_rounds,
            "baseline_rounds": baseline_rounds,
            "live_rounds": live_rounds,
            "claims": {str(r): snap for r, snap in sorted(plan.claimed_rounds.items())},
            "seam_states": dict(plan.seam_state),
            "op_states": op_states,
            "outstanding_reports": outstanding,
            "next_claim_round": plan.next_claim_round,
            "events": plan.events,
            "reports": plan.reports,
            "schedule_version": plan.schedule_version,
        }


# 单例，供 FastAPI 路由使用（单 worker 内存仓库）
workshop = Workshop()
