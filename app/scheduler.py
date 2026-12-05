"""离散轮次排程引擎。

资源只有两种且各一台：

* ``clamp`` 定位夹（同一轮至多一道工序占用）；
* ``rack`` 养护托架（同一轮至多一道工序占用）。

每道接缝有两条工艺路线：

* ``keep_clamp`` 留夹到底：单个夹具工序，时长 ``keep_clamp_rounds``；
* ``transfer`` 转托：先一个固定 1 轮的 ``clamp_set`` 夹具工序，
  再一个时长 ``rack_rounds`` 的 ``rack`` 托架工序，计 1 次转托。

接缝级前置关系：前置缝的“最后一道工序”完工后，本缝第一道工序才能开始
（轮次上即前置最后一轮报干透的下一轮）。

求解方式：接缝最多 6 道、工序最多 12 个，对每条工艺路线枚举“就绪工序的
拓扑派发顺序”，每个工序按最早可行轮插入资源区间；顺序枚举覆盖了资源
争用的所有可能次序，因此对固定路线可得到最小完工轮次。路线组合最多
2**6=64，整体穷举足够快且结果确定。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable, Optional

from .schemas import SeamIn

CLAMP = "clamp"
RACK = "rack"

KEEP = "keep_clamp"
TRANSFER = "transfer"

#: 转托路线中“先夹一轮”的固定轮数（题面规则）。
CLAMP_SET_ROUNDS = 1

#: 搜索节点上限，仅为保险；本问题规模下不会触及。
NODE_CAP = 500_000


@dataclass(frozen=True)
class Op:
    """一道不可拆分的工序（资源占用段）。"""

    key: str
    seam_id: str
    phase: str  # "keep" | "clamp_set" | "rack"
    method: str  # KEEP | TRANSFER
    resource: str
    duration: int
    preds: tuple[str, ...] = ()


@dataclass(frozen=True)
class Placement:
    key: str
    start: int  # 首轮（含）
    end: int  # 末轮（含，= 到期报工轮）

    @property
    def due_round(self) -> int:
        return self.end


@dataclass
class RoutePlan:
    routing: dict[str, str]
    ops: list[Op]
    placements: dict[str, Placement]
    makespan: int
    transfers: int


class SchedulingError(ValueError):
    """接缝定义不合法（重复 id、引用缺失、环等）。"""


def validate_seams(seams: list[SeamIn]) -> None:
    ids = [s.id for s in seams]
    if len(ids) != len(set(ids)):
        dup = sorted({i for i in ids if ids.count(i) > 1})
        raise SchedulingError(f"接缝 id 重复: {', '.join(dup)}")
    id_set = set(ids)
    for s in seams:
        for p in s.predecessors:
            if p == s.id:
                raise SchedulingError(f"接缝 {s.id} 不能以前置自身为前置缝")
            if p not in id_set:
                raise SchedulingError(f"接缝 {s.id} 的前置缝 {p} 不存在")
    # Kahn 拓扑排序检测环
    indeg = {s.id: len(set(s.predecessors)) for s in seams}
    dependents: dict[str, list[str]] = {s.id: [] for s in seams}
    for s in seams:
        for p in set(s.predecessors):
            dependents[p].append(s.id)
    queue = [sid for sid, d in indeg.items() if d == 0]
    seen = 0
    while queue:
        cur = queue.pop()
        seen += 1
        for nxt in dependents[cur]:
            indeg[nxt] -= 1
            if indeg[nxt] == 0:
                queue.append(nxt)
    if seen != len(seams):
        cyclic = sorted(sid for sid, d in indeg.items() if d > 0)
        raise SchedulingError(f"前置缝关系存在环，涉及: {', '.join(cyclic)}")


def build_ops(seams: list[SeamIn], routing: dict[str, str]) -> list[Op]:
    """按给定路线（seam_id -> KEEP/TRANSFER）构造工序 DAG。"""
    by_id = {s.id: s for s in seams}
    last_op_key: dict[str, str] = {}
    ops: list[Op] = []

    # 先创建每条缝自身的工序，并记录其“最后工序 key”
    for s in seams:
        route = routing[s.id]
        if route == KEEP:
            key = f"{s.id}#keep"
            ops.append(
                Op(
                    key=key,
                    seam_id=s.id,
                    phase="keep",
                    method=KEEP,
                    resource=CLAMP,
                    duration=s.keep_clamp_rounds,
                )
            )
            last_op_key[s.id] = key
        elif route == TRANSFER:
            set_key = f"{s.id}#set"
            rack_key = f"{s.id}#rack"
            ops.append(
                Op(
                    key=set_key,
                    seam_id=s.id,
                    phase="clamp_set",
                    method=TRANSFER,
                    resource=CLAMP,
                    duration=CLAMP_SET_ROUNDS,
                )
            )
            ops.append(
                Op(
                    key=rack_key,
                    seam_id=s.id,
                    phase="rack",
                    method=TRANSFER,
                    resource=RACK,
                    duration=s.rack_rounds,
                    preds=(set_key,),  # 先夹满 1 轮，下一轮才能转托
                )
            )
            last_op_key[s.id] = rack_key
        else:  # pragma: no cover - 防御
            raise SchedulingError(f"未知工艺路线: {route}")

    # 接缝级前置 -> 本缝第一道工序的边
    for s in seams:
        first_key = f"{s.id}#keep" if routing[s.id] == KEEP else f"{s.id}#set"
        pred_keys = tuple(last_op_key[p] for p in dict.fromkeys(s.predecessors))
        for i, op in enumerate(ops):
            if op.key == first_key:
                ops[i] = Op(
                    key=op.key,
                    seam_id=op.seam_id,
                    phase=op.phase,
                    method=op.method,
                    resource=op.resource,
                    duration=op.duration,
                    preds=tuple(dict.fromkeys((*op.preds, *pred_keys))),
                )
                break
    return ops


def _earliest_start(
    op: Op,
    end_of: dict[str, int],
    intervals: dict[str, list[list[int]]],
    min_start: int = 1,
) -> int:
    """在已有资源区间中为 op 找最早可行起点。

    ``min_start`` 是车间时钟下界：运行期重排时，尚未领票的工序不能排进
    已经领过的轮次。
    """
    release = max((end_of[p] for p in op.preds), default=0) + 1
    s = max(release, min_start)
    while True:
        e = s + op.duration - 1
        blocker_end: Optional[int] = None
        for a, b, _key in intervals[op.resource]:
            if s <= b and e >= a:  # 区间相交
                blocker_end = b
                break
        if blocker_end is None:
            return s
        s = blocker_end + 1


def solve_schedule(
    ops: list[Op],
    *,
    fixed: Optional[dict[str, tuple[int, int]]] = None,
    completed: Optional[dict[str, int]] = None,
    min_start: int = 1,
    node_cap: int = NODE_CAP,
) -> tuple[dict[str, Placement], int]:
    """求工序的最早/最优排程。

    参数
    ----
    fixed: 已开工且仍在占用资源的工序 ``key -> (start, end)``，区间不可移动
           （延期只改 end，由调用方更新）。
    completed: 已报干透/完成的工序 ``key -> 实际完成轮次``，只参与前置放行。

    返回 ``(placements, makespan)``；makespan 含 fixed/completed 的末轮。
    """
    fixed = fixed or {}
    completed = completed or {}
    op_by_key = {op.key: op for op in ops}

    placements: dict[str, Placement] = {}
    end_of: dict[str, int] = {}
    intervals: dict[str, list[list[int]]] = {CLAMP: [], RACK: []}

    for key, (start, end) in fixed.items():
        op = op_by_key[key]
        placements[key] = Placement(key, start, end)
        intervals[op.resource].append([start, end, key])
        end_of[key] = end
    for key, end in completed.items():
        end_of[key] = end

    free_ops = [op for op in ops if op.key not in placements and op.key not in completed]
    remaining_keys = frozenset(op.key for op in free_ops)

    best: Optional[dict[str, Placement]] = None
    best_makespan: Optional[int] = None
    nodes = 0
    capped = False

    def current_makespan() -> int:
        return max(list(end_of.values()) or [0])

    def dfs(remaining: tuple[Op, ...]) -> None:
        nonlocal best, best_makespan, nodes, capped
        nodes += 1
        if nodes > node_cap:
            capped = True
            return
        if not remaining:
            ms = current_makespan()
            if best_makespan is None or ms < best_makespan:
                best_makespan = ms
                best = dict(placements)
            return

        cur_max = current_makespan()
        if best_makespan is not None and cur_max >= best_makespan:
            return  # 最终 makespan 不可能优于已找到的解

        ready = [op for op in remaining if all(p in end_of for p in op.preds)]
        if not ready:
            return  # 理论上不会发生（DAG）

        # 长工序优先、key 兜底，让高质量解先出现（也服务于剪枝）
        ready.sort(key=lambda o: (-o.duration, o.resource, o.key))
        for op in ready:
            start = _earliest_start(op, end_of, intervals, min_start)
            end = start + op.duration - 1
            placements[op.key] = Placement(op.key, start, end)
            intervals[op.resource].append([start, end, op.key])
            intervals[op.resource].sort(key=lambda iv: (iv[0], iv[1]))
            end_of[op.key] = end

            dfs(tuple(o for o in remaining if o.key != op.key))

            del placements[op.key]
            del end_of[op.key]
            intervals[op.resource] = [iv for iv in intervals[op.resource] if iv[2] != op.key]
            if capped:
                return

    dfs(tuple(free_ops))

    if best is None:  # pragma: no cover - 至少有一条完整分支
        # 兜底：贪心顺序插入（搜索被节点上限截断时）
        for op in free_ops:
            start = _earliest_start(op, end_of, intervals, min_start)
            end = start + op.duration - 1
            placements[op.key] = Placement(op.key, start, end)
            intervals[op.resource].append([start, end, op.key])
            end_of[op.key] = end
        best = dict(placements)
        best_makespan = current_makespan()

    return best, int(best_makespan or current_makespan())


def enumerate_routing_plans(
    seams: list[SeamIn], max_transfers: int
) -> list[RoutePlan]:
    """枚举所有满足转托上限的路线组合并求各自最优排程。"""
    validate_seams(seams)
    n = len(seams)
    results: list[RoutePlan] = []
    for mask in range(1 << n):
        transfers = mask.bit_count()
        if transfers > max_transfers:
            continue
        routing = {
            s.id: TRANSFER if ((mask >> i) & 1) else KEEP for i, s in enumerate(seams)
        }
        ops = build_ops(seams, routing)
        placements, makespan = solve_schedule(ops)
        results.append(
            RoutePlan(
                routing=routing,
                ops=ops,
                placements=placements,
                makespan=makespan,
                transfers=transfers,
            )
        )
    return results


def choose_baseline(
    seams: list[SeamIn], deadline_round: int, max_transfers: int
) -> RoutePlan:
    """选择基线方案：

    1. 能在交工轮次内完工且转托不超限的方案中，优先转托次数最少，
       再比较完工轮次；
    2. 都赶不上时，取完工轮次最短的限额内方案（``feasible=False``）。
    """
    plans = enumerate_routing_plans(seams, max_transfers)
    feasible = [p for p in plans if p.makespan <= deadline_round]
    if feasible:
        return min(feasible, key=lambda p: (p.transfers, p.makespan, _routing_key(p)))
    return min(plans, key=lambda p: (p.makespan, p.transfers, _routing_key(p)))


def _routing_key(plan: RoutePlan) -> tuple[str, ...]:
    return tuple(plan.routing[sid] for sid in sorted(plan.routing))


def round_table(
    ops: list[Op], placements: dict[str, Placement], up_to: Optional[int] = None
) -> list[dict]:
    """把 placements 展开成逐轮资源占用表。"""
    max_end = max((p.end for p in placements.values()), default=0)
    horizon = up_to or max_end
    by_key = {op.key: op for op in ops}
    table: list[dict] = []
    for r in range(1, horizon + 1):
        row: dict = {"round": r, CLAMP: None, RACK: None}
        for res in (CLAMP, RACK):
            for op in ops:
                if op.resource != res:
                    continue
                p = placements[op.key]
                if p.start <= r <= p.end:
                    row[res] = {
                        "op_key": op.key,
                        "seam_id": op.seam_id,
                        "phase": op.phase,
                        "method": op.method,
                        "start_round": p.start,
                        "due_round": p.end,
                        "duration_rounds": op.duration,
                    }
                    break
        table.append(row)
    return table
