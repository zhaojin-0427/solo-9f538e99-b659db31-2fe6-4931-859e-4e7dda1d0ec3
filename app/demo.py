"""同一组演示接缝与可直接粘进 /docs 的三组试玩请求。

三组试用共用 ``DEMO_SEAMS`` 这 6 道接缝（对应题面“同一组接缝”）：

1. ``zero-transfer`` 零转托：``max_transfers=0``、交工第 16 轮，
   全部留夹，基线恰好 16 轮完工。
2. ``rush`` 赶工：交工收紧到第 11 轮、转托上限 3，
   排程器选择 3 次转托、11 轮完工（零转托最快也要 16 轮）。
3. ``transfer-delay`` 转托后延期：交工第 12 轮、上限 4，
   基线选用 2 次转托、12 轮完工；随后在第 6 轮对 S2 的托架养护报延期 3 轮，
   实况预测越过第 12 轮，触发停派新活。
"""
from __future__ import annotations

DEMO_SEAMS: list[dict] = [
    {
        "id": "S1",
        "name": "底座接缝",
        "predecessors": [],
        "keep_clamp_rounds": 3,
        "rack_rounds": 2,
    },
    {
        "id": "S2",
        "name": "左拼缝",
        "predecessors": ["S1"],
        "keep_clamp_rounds": 4,
        "rack_rounds": 2,
    },
    {
        "id": "S3",
        "name": "右拼缝",
        "predecessors": ["S1"],
        "keep_clamp_rounds": 2,
        "rack_rounds": 3,
    },
    {
        "id": "S4",
        "name": "主模合缝",
        "predecessors": ["S2", "S3"],
        "keep_clamp_rounds": 3,
        "rack_rounds": 1,
    },
    {
        "id": "S5",
        "name": "细部接缝",
        "predecessors": ["S4"],
        "keep_clamp_rounds": 2,
        "rack_rounds": 2,
    },
    {
        "id": "S6",
        "name": "收口接缝",
        "predecessors": ["S4"],
        "keep_clamp_rounds": 2,
        "rack_rounds": 2,
    },
]

SCENARIO_ZERO_TRANSFER = {
    "key": "zero-transfer",
    "title": "试一 · 零转托（全部留夹，交工轮次 16）",
    "description": (
        "max_transfers=0 强制所有接缝走留夹路线。唯一的定位夹逐道串行，"
        "预计第 16 轮完工、转托 0 次。创建后可逐轮 claim + dry 报工走完整流程。"
    ),
    "request": {
        "name": "演示·零转托",
        "deadline_round": 16,
        "max_transfers": 0,
        "seams": DEMO_SEAMS,
    },
}

SCENARIO_RUSH = {
    "key": "rush",
    "title": "试二 · 赶工（交工轮次 11，转托上限 3）",
    "description": (
        "同一组接缝把交工收紧到第 11 轮。零转托需 16 轮，排程器在 3 次转托限额内"
        "选出 3 条转托路线，夹具只各占 1 轮、托架并行养护，预计 11 轮完工。"
    ),
    "request": {
        "name": "演示·赶工",
        "deadline_round": 11,
        "max_transfers": 3,
        "seams": DEMO_SEAMS,
    },
}

SCENARIO_RUSH_IMPOSSIBLE = {
    "key": "rush-beyond-cap",
    "title": "附 · 极限赶工（交工轮次 10，上限 3）——限额内不可行",
    "description": (
        "同一组接缝在转托上限 3 时最短也要 11 轮，因此回包 feasible=false、"
        "expected_finish_round=11，同时给出限额内最优排程，便于核对边界。"
    ),
    "request": {
        "name": "演示·极限赶工(不可行)",
        "deadline_round": 10,
        "max_transfers": 3,
        "seams": DEMO_SEAMS,
    },
}

SCENARIO_DELAY = {
    "key": "transfer-delay",
    "title": "试三 · 转托后延期（交工轮次 12，上限 4，随后报延期）",
    "description": (
        "基线选择 S2、S6 转托，预计 12 轮完工。按逐轮领单推进：第 4 轮领 S2 的"
        "1 轮夹固票并报 dry（释放夹具）；第 5、6 轮托架上做 S2 养护，第 6 轮到期时"
        "对 seam_id=S2 提交 result=delay、delay_rounds=3。延期继续占用托架到第 9 轮，"
        "重排后预测完工越过第 12 轮，方案转为 halted：S4/S5/S6 等未开工缝不再领新票，"
        "在做的 S2 仍可在第 9 轮报 dry 收尾。"
    ),
    "request": {
        "name": "演示·转托后延期",
        "deadline_round": 12,
        "max_transfers": 4,
        "seams": DEMO_SEAMS,
    },
    "delay_drill": {
        "report_round": 6,
        "seam_id": "S2",
        "result": "delay",
        "delay_rounds": 3,
        "note": "S2 托架养护到期，延期 3 轮，继续占托架",
    },
}

DEMO_SCENARIOS = [
    SCENARIO_ZERO_TRANSFER,
    SCENARIO_RUSH,
    SCENARIO_RUSH_IMPOSSIBLE,
    SCENARIO_DELAY,
]
