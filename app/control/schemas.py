"""控制帧演练的 Pydantic / OpenAPI 模型（中文字段说明直接显示在 /docs）。"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator

from .domain import MAX_FRAMES, MAX_TICKS


class NormalFrameIn(BaseModel):
    id: str | None = Field(
        default=None, description="普通帧编号，可不填，缺省为 N1、N2…（同拍按输入顺序）"
    )
    entry_tick: int = Field(
        ..., ge=1,
        description="入口拍：该帧最早可在瓶颈入口队列被调度的拍（≥1）",
    )
    busy_ticks: int = Field(
        ..., ge=1,
        description="占线拍数：该帧需要连续/累计占用瓶颈的服务拍数（续发开销拍不计入）",
    )


class ControlDrillRequest(BaseModel):
    path: list[str] = Field(
        ..., min_length=2,
        description="有向路径节点序列（入口→出口），如 [\"I\",\"A\",\"B\",\"E\"]，无环",
    )
    bottleneck_index: int = Field(
        ..., ge=0,
        description="瓶颈链路下标：path[bottleneck_index] -> path[bottleneck_index+1]，从 0 开始",
    )
    frames: list[NormalFrameIn | dict[str, Any]] = Field(
        ..., min_length=1, max_length=MAX_FRAMES,
        description=f"普通帧清单，至多 {MAX_FRAMES} 个；按到达顺序（同拍按输入顺序）接受调度",
    )
    horizon: int = Field(
        ..., ge=1, le=MAX_TICKS,
        description=f"演练期限（拍），1..{MAX_TICKS}",
    )
    min_delivered: int = Field(
        ..., ge=0,
        description="期限内普通帧最低送达数（普通流量的送达承诺）",
    )
    max_resumes: int = Field(
        ..., ge=0,
        description="续发次数上限：全场普通帧累计的续发次数（每次续发前多占 1 拍开销）",
    )

    @field_validator("frames", mode="before")
    @classmethod
    def _coerce_frames(cls, v: Any) -> Any:
        # 宽容：允许直接给 [{id?, entry_tick, busy_ticks}] 字典；保持输入顺序
        if isinstance(v, list):
            return v
        return v

    @model_validator(mode="after")
    def _cross_check(self) -> "ControlDrillRequest":
        if self.bottleneck_index >= len(self.path) - 1:
            raise ValueError(
                f"bottleneck_index={self.bottleneck_index} 越界：路径只有 "
                f"{len(self.path) - 1} 段链路（下标 0..{len(self.path) - 2}）"
            )
        if self.min_delivered > len(self.frames):
            raise ValueError(
                f"最低送达数 {self.min_delivered} 大于普通帧总数 {len(self.frames)}"
            )
        return self


class ControlApplyRequest(BaseModel):
    busy_ticks: int = Field(
        ..., ge=1,
        description="控制帧占线拍数：进入后必须连续占用瓶颈这么多拍，不可暂停",
    )
    latest_delivery: int = Field(
        ..., ge=1,
        description="控制帧最迟送达拍（含）；试算实际送达拍晚于它即拒绝",
    )


class StepBody(BaseModel):
    note: str | None = Field(default=None, description="可选备注，不影响执行")
