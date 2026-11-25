"""把模拟器结果组装成 JSON 友好的报告（供 API 与 UI 使用）。"""

from __future__ import annotations

from typing import Any

from .domain import (
    CONTROL_ID,
    KIND_CONTROL,
    KIND_NORMAL,
    OCC_CONTROL,
    OCC_IDLE,
    OCC_NORMAL,
    OCC_RESUME,
    DrillStatic,
    Simulator,
)

OCC_ZH = {
    OCC_NORMAL: "普通帧服务",
    OCC_CONTROL: "控制帧连续占用",
    OCC_RESUME: "续发开销",
    OCC_IDLE: "空转",
}


def bottleneck_view(stc: DrillStatic) -> dict[str, Any]:
    a, b = stc.bottleneck_link
    return {
        "path": list(stc.path),
        "links": [{"index": i, "from": u, "to": v,
                   "is_bottleneck": i == stc.bottleneck_index}
                  for i, (u, v) in enumerate(stc.links)],
        "bottleneck_index": stc.bottleneck_index,
        "bottleneck_link": {"from": a, "to": b},
        "downstream_hops": stc.downstream_hops,
        "downstream_nodes": stc.downstream_nodes(),
        "delivery_offset": stc.delivery_offset,
        "delivery_rule_zh": (
            "瓶颈是最后一段链路：最后占线拍的下一拍送达（偏移 1 拍）"
            if stc.downstream_hops == 0
            else f"过完瓶颈后下游还有 {stc.downstream_hops} 跳，"
                 f"下一拍起每拍逐跳转发，送达拍 = 最后占线拍 + {stc.delivery_offset}"
        ),
    }


def timeline_view(sim: Simulator) -> list[dict[str, Any]]:
    return [
        {
            "tick": item["tick"],
            "occupant_kind": item["kind"],
            "occupant_kind_zh": OCC_ZH[item["kind"]],
            "frame_id": item["frame_id"],
            "busy": item["kind"] != OCC_IDLE,
            "detail_zh": item["detail_zh"],
        }
        for item in sim.timeline
    ]


def frames_view(sim: Simulator) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for fr in sim.frames:
        out.append({
            "frame_id": fr.spec.fid,
            "kind": KIND_NORMAL,
            "entry_tick": fr.spec.entry_tick,
            "busy_ticks": fr.spec.busy_ticks,
            "state": fr.state,
            "state_zh": sim._frame_view(fr)["state_zh"],
            "remaining": fr.remaining,
            "resumes_used": fr.resumes_used,
            "service_ticks": list(fr.service_ticks),
            "overhead_ticks": list(fr.overhead_ticks),
            "paused_ticks": list(fr.paused_ticks),
            "finish_bottleneck_tick": fr.finish_bottleneck_tick,
            "delivery_tick": fr.delivery_tick,
            "delivered_in_horizon": (
                fr.delivery_tick is not None and fr.delivery_tick <= sim.stc.horizon
            ),
        })
    if sim.control is not None:
        out.append({
            "frame_id": CONTROL_ID,
            "kind": KIND_CONTROL,
            "entry_tick": sim.control.enter_tick,
            "busy_ticks": sim.control.busy_ticks,
            "state": "delivered" if sim.control_delivery_tick() is not None else "scheduled",
            "state_zh": "已排定（连续占用）",
            "remaining": None,
            "resumes_used": 0,
            "service_ticks": list(
                range(sim.control.enter_tick, sim.control.enter_tick + sim.control.busy_ticks)
            ),
            "overhead_ticks": [],
            "paused_ticks": [],
            "finish_bottleneck_tick": sim._control_cross_tick,
            "delivery_tick": sim.control_delivery_tick(),
            "latest_delivery": sim.control.latest_delivery,
            "meets_latest_delivery": (
                sim.control_delivery_tick() is not None
                and sim.control_delivery_tick() <= sim.control.latest_delivery
            ),
            "delivered_in_horizon": (
                sim.control_delivery_tick() is not None
                and sim.control_delivery_tick() <= sim.stc.horizon
            ),
        })
    return out


def tick_report_view(rep: Any) -> dict[str, Any]:
    return {
        "tick": rep.tick,
        "bottleneck": {
            "busy": rep.bottleneck_busy,
            "occupant": rep.occupant,
            "occupant_kind": rep.occupant_kind,
            "occupant_kind_zh": OCC_ZH[rep.occupant_kind],
            "detail_zh": rep.detail_zh,
        },
        "arrivals": rep.arrivals,
        "control_active": rep.control_active,
        "deliveries": rep.deliveries,
        "frames_after": rep.frame_states_after,
    }


def summary_view(stc: DrillStatic, sim: Simulator) -> dict[str, Any]:
    feas = sim.feasibility()
    return {
        "horizon": stc.horizon,
        "min_delivered_required": stc.min_delivered,
        "normal_delivered_in_horizon": feas.normal_delivered,
        "normal_total": len(stc.frames),
        "max_resumes": stc.max_resumes,
        "resumes_used": feas.total_resumes,
        "resume_limit_breached": sim.resume_limit_breached,
        "control_admitted": sim.control is not None,
        "control_delivery_tick": feas.control_delivery_tick,
        "commitment_holds": feas.ok,
        "violation_reasons": feas.reasons,
    }
