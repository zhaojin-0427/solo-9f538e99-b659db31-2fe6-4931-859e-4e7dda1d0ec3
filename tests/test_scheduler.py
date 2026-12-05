"""排程引擎纯单元测试。"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

from app.schemas import SeamIn
from app.scheduler import (
    CLAMP,
    RACK,
    KEEP,
    TRANSFER,
    SchedulingError,
    build_ops,
    choose_baseline,
    enumerate_routing_plans,
    solve_schedule,
    validate_seams,
)
from app.demo import DEMO_SEAMS


def _seams():
    return [SeamIn(**s) for s in DEMO_SEAMS]


def test_validate_rejects_duplicate_missing_and_cycle():
    with pytest.raises(SchedulingError, match="重复"):
        validate_seams([SeamIn(id="S1", keep_clamp_rounds=1, rack_rounds=1),
                        SeamIn(id="S1", keep_clamp_rounds=1, rack_rounds=1)])
    with pytest.raises(SchedulingError, match="不存在"):
        validate_seams([SeamIn(id="S1", predecessors=["NOPE"], keep_clamp_rounds=1, rack_rounds=1)])
    with pytest.raises(SchedulingError, match="环"):
        validate_seams([
            SeamIn(id="S1", predecessors=["S2"], keep_clamp_rounds=1, rack_rounds=1),
            SeamIn(id="S2", predecessors=["S1"], keep_clamp_rounds=1, rack_rounds=1),
        ])
    with pytest.raises(SchedulingError, match="自身"):
        validate_seams([SeamIn(id="S1", predecessors=["S1"], keep_clamp_rounds=1, rack_rounds=1)])


def test_zero_transfer_serializes_all_on_single_clamp():
    seams = _seams()
    plan = choose_baseline(seams, deadline_round=16, max_transfers=0)
    assert plan.transfers == 0
    assert plan.routing == {s["id"]: KEEP for s in DEMO_SEAMS}
    # 所有留夹工序共用唯一夹具，总轮数 = 各留夹轮数之和 = 16
    assert plan.makespan == sum(s["keep_clamp_rounds"] for s in DEMO_SEAMS) == 16
    # 每轮夹具上至多一道工序，且无空档（DAG 顺序紧凑）
    clamp_rounds = {}
    for op in plan.ops:
        if op.resource == CLAMP and op.phase == "keep":
            p = plan.placements[op.key]
            for r in range(p.start, p.end + 1):
                assert r not in clamp_rounds
                clamp_rounds[r] = op.key
    assert sorted(clamp_rounds) == list(range(1, 17))


def test_transfer_uses_clamp_only_one_round_then_rack_parallel():
    seams = [
        SeamIn(id="S1", keep_clamp_rounds=3, rack_rounds=5),
        SeamIn(id="S2", keep_clamp_rounds=2, rack_rounds=1),
    ]
    routing = {"S1": TRANSFER, "S2": KEEP}
    ops = build_ops(seams, routing)
    placements, ms = solve_schedule(ops)
    set_p = placements["S1#set"]
    rack_p = placements["S1#rack"]
    assert set_p.start == set_p.end == 1  # 先夹一轮
    assert rack_p.start == set_p.end + 1  # 下一轮转托架
    assert (rack_p.end - rack_p.start + 1) == 5
    # 夹具在第 1 轮后腾出，S2 的留夹可与 S1 托架养护并行
    assert placements["S2#keep"].start >= 2
    assert ms == max(rack_p.end, placements["S2#keep"].end)


def test_predecessor_gate_starts_next_round_after_dry():
    seams = [
        SeamIn(id="S1", keep_clamp_rounds=2, rack_rounds=1),
        SeamIn(id="S2", predecessors=["S1"], keep_clamp_rounds=1, rack_rounds=1),
    ]
    plan = choose_baseline(seams, deadline_round=16, max_transfers=0)
    assert plan.placements["S1#keep"] == type(plan.placements["S1#keep"])(
        "S1#keep", 1, 2)
    assert plan.placements["S2#keep"].start == 3  # S1 第2轮报干透 -> 第3轮开工


def test_baseline_selection_respects_deadline_and_cap():
    seams = _seams()
    a = choose_baseline(seams, 16, 0)
    assert a.makespan == 16 and a.transfers == 0
    b = choose_baseline(seams, 11, 3)
    assert b.makespan <= 11 and b.transfers <= 3
    # 零转托最快 16，所以赶工方案必然用到转托
    assert b.transfers >= 1
    c = choose_baseline(seams, 10, 3)
    assert c.makespan == 11  # 限额内最短仍是 11 -> 不可行
    assert c.makespan > 10


def test_more_transfers_can_be_slower_due_to_single_rack():
    seams = _seams()
    by_count = {}
    for p in enumerate_routing_plans(seams, 6):
        by_count.setdefault(p.transfers, p.makespan)
    # 全转托（6 次）因唯一托架争用，比 3 次转托慢
    best3 = min(p.makespan for p in enumerate_routing_plans(seams, 3) if p.transfers == 3)
    assert by_count[6] > best3


def test_reschedule_min_start_prevents_past_placement():
    ops = build_ops([SeamIn(id="S1", keep_clamp_rounds=2, rack_rounds=2)], {"S1": KEEP})
    # S1 已在第 3 轮报干透；时钟已到第 4 轮以后，无待排工序
    placements, ms = solve_schedule(ops, completed={"S1#keep": 3}, min_start=4)
    assert placements == {}
    assert ms == 3

    ops2 = build_ops(
        [
            SeamIn(id="S1", keep_clamp_rounds=1, rack_rounds=1),
            SeamIn(id="S2", predecessors=["S1"], keep_clamp_rounds=2, rack_rounds=2),
        ],
        {"S1": TRANSFER, "S2": KEEP},
    )
    # S1 夹固已完成于第 1 轮；S1 托架仍在做（固定 [2,3]）；S2 待排且时钟下界 4
    fixed = {"S1#rack": (2, 3)}
    completed = {"S1#set": 1}
    placements, ms = solve_schedule(ops2, fixed=fixed, completed=completed, min_start=4)
    assert placements["S2#keep"].start >= 4
    # 不能与固定的 S1 托架抢资源（S2 用夹具，本就不同资源；这里主要验证时钟锚）
    assert ms >= 4
