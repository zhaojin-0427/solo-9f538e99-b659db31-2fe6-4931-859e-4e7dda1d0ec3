"""道具工坊 · 粘石膏模型派工 API 的请求/响应数据模型。

轮次约定（离散轮次模型）
------------------------
* 一轮是一个完整的施工/养护时段；工序占用资源的轮次为闭区间 ``[start, end]``，
  其中 ``end = start + duration - 1``，``end`` 即该工序到期报工的轮次。
* 工序在第 ``end`` 轮结束时报“干透/完成”；资源在 ``end`` 轮腾出，
  下一轮（``end + 1``）即可接新活 —— 没有额外空转轮次。
* 前置缝在第 ``p`` 轮报干透后，后继缝最早第 ``p + 1`` 轮开工。
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

MAX_SEAMS = 6
MAX_DEADLINE_ROUND = 16
MAX_DURATION_ROUNDS = 32
MAX_DELAY_ROUNDS = 64

Method = Literal["keep_clamp", "transfer"]
ReportResult = Literal["dry", "delay"]


class SeamIn(BaseModel):
    """一道接缝的工艺参数。

    - ``keep_clamp_rounds``：**留夹**做法 —— 接缝一直夹在唯一的定位夹上直到干透，
      定位夹连续占用的轮数。
    - ``rack_rounds``：**转托**做法 —— 先在定位夹上夹固定 1 轮（定位/初固），
      下一轮起转到唯一的养护托架上，托架养护直到干透所需的轮数。
      转托路线总历时 = 1 + ``rack_rounds``，其中夹具只占第 1 轮。
    - ``predecessors``：必须先报干透的前置缝 id 列表（可空）。
    """

    id: str = Field(
        min_length=1,
        max_length=40,
        pattern=r"^[A-Za-z0-9_\-\.]+$",
        description="接缝唯一编号，如 S1",
        examples=["S1"],
    )
    name: str | None = Field(default=None, max_length=80, description="接缝名称（可选）")
    predecessors: list[str] = Field(
        default_factory=list, description="前置缝 id 列表；前置缝全部报干透后本缝才能开工"
    )
    keep_clamp_rounds: int = Field(
        ge=1, le=MAX_DURATION_ROUNDS, description="留夹做法：夹具连续占用至干透的轮数"
    )
    rack_rounds: int = Field(
        ge=1, le=MAX_DURATION_ROUNDS, description="转托做法：转托架后养护干透所需轮数（夹 1 轮另计）"
    )


class PlanCreate(BaseModel):
    """创建派工方案的请求体。"""

    name: str | None = Field(default=None, max_length=120, description="方案名称")
    deadline_round: int = Field(
        ge=1,
        le=MAX_DEADLINE_ROUND,
        description="交工轮次（承诺完工轮次），最晚第 16 轮",
        examples=[16],
    )
    max_transfers: int = Field(
        ge=0,
        le=MAX_SEAMS,
        description="转托次数上限（0 表示只允许留夹）",
        examples=[2],
    )
    seams: list[SeamIn] = Field(min_length=1, max_length=MAX_SEAMS, description="最多 6 道接缝")


class ReportIn(BaseModel):
    """工位到期报工。

    - ``result="dry"``：本轮到报，该缝当前工序干透/完成。
      转托路线第 1 轮的夹固工序报 dry 表示“夹固完成、可转托架”，
      接缝本身要等托架养护工序报 dry 才算干透。
    - ``result="delay"``：到期未能完成，继续占用原夹具/托架
      ``delay_rounds`` 轮；余下工序由服务端按实况重排。
    """

    round: int = Field(ge=1, le=1000, description="报工对应的到期轮次")
    seam_id: str = Field(min_length=1, max_length=40, description="报工的接缝 id")
    result: ReportResult
    delay_rounds: int | None = Field(
        default=None,
        ge=1,
        le=MAX_DELAY_ROUNDS,
        description="延期轮数（result=delay 时必填，至少 1 轮）",
    )
    note: str | None = Field(default=None, max_length=200)


class ScenarioRequest(BaseModel):
    key: str
    title: str
    description: str
    request: PlanCreate
