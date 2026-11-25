"""控制帧接纳演练的 FastAPI 路由（在 /docs 的“控制帧演练”分组下）。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, HTTPException

from .examples import ALL_FIXTURES, APPLY_EXAMPLES, DRILL_EXAMPLES
from .report import bottleneck_view, frames_view, summary_view, tick_report_view, timeline_view
from .schemas import ControlApplyRequest, ControlDrillRequest, StepBody
from .sessions import store

router = APIRouter(prefix="/api/v1/control", tags=["控制帧演练"])


@router.get("/examples", summary="全部预置场景 JSON（可复制到 /docs）")
def control_examples() -> dict[str, Any]:
    return {"fixtures": ALL_FIXTURES}


@router.post("/drills/preview", summary="不开会话，直接试算基准排程（含逐拍瓶颈占用/续发/送达）")
def preview_drill(
    req: ControlDrillRequest = Body(..., openapi_examples=DRILL_EXAMPLES),
) -> dict[str, Any]:
    from .domain import ConfigError, baseline_commitment_holds, build_static

    try:
        stc = build_static(**_req_kwargs(req))
    except ConfigError as exc:
        raise HTTPException(status_code=422, detail=exc.errors)
    ok, sim, reasons = baseline_commitment_holds(stc)
    return {
        "commitment_holds": ok,
        "reasons": reasons,
        "bottleneck": bottleneck_view(stc),
        "timeline": timeline_view(sim),
        "frames": frames_view(sim),
        "ticks": [tick_report_view(r) for r in sim.tick_reports],
        "summary": summary_view(stc, sim),
    }


@router.post("/sessions", summary="建场：初始承诺无法兑现则 422 不建场；否则建逐拍会话")
def create_control_session(
    req: ControlDrillRequest = Body(..., openapi_examples=DRILL_EXAMPLES),
) -> dict[str, Any]:
    from .domain import ConfigError

    try:
        sess = store.create(req.model_dump())
    except ConfigError as exc:
        raise HTTPException(status_code=422, detail=exc.errors)
    return {
        "session_id": sess.session_id,
        "status": "created",
        "hint": "先 GET 会话查看基准排程；逐拍用 .../step，申请控制帧用 .../control-request",
        "current_tick": 0,
        "horizon": sess.stc.horizon,
        "bottleneck": bottleneck_view(sess.stc),
        "baseline_summary": summary_view(sess.stc, sess.baseline_sim),
        "baseline_timeline": timeline_view(sess.baseline_sim),
    }


@router.get("/sessions", summary="列出控制帧演练会话 id")
def list_control_sessions() -> dict[str, Any]:
    return {"session_ids": store.list_ids()}


@router.get("/sessions/{session_id}", summary="查看会话当前完整状态（占用/续发/送达/逐拍）")
def get_control_session(session_id: str) -> dict[str, Any]:
    sess = store.get(session_id)
    if sess is None:
        raise HTTPException(status_code=404, detail=f"会话 {session_id} 不存在或已随重启消失")
    return store.detail(sess)


@router.post("/sessions/{session_id}/step", summary="推进一拍，返回本拍瓶颈占用与送达事件")
def step_control_session(session_id: str, _body: StepBody | None = Body(default=None)) -> dict[str, Any]:
    sess = store.get(session_id)
    if sess is None:
        raise HTTPException(status_code=404, detail=f"会话 {session_id} 不存在或已随重启消失")
    out = store.step(sess)
    if out.get("conflict"):
        raise HTTPException(status_code=409, detail=out["detail"])
    return {
        "session_id": session_id,
        "current_tick": out["current_tick"],
        "finished": out["finished"],
        "tick": out["tick_report"],
        "summary": summary_view(sess.stc, sess.sim),
    }


@router.post("/sessions/{session_id}/run", summary="把剩余拍一次跑完，返回完整会话报告")
def run_control_session(session_id: str) -> dict[str, Any]:
    sess = store.get(session_id)
    if sess is None:
        raise HTTPException(status_code=404, detail=f"会话 {session_id} 不存在或已随重启消失")
    store.run_remaining(sess)
    return store.detail(sess)


@router.post(
    "/sessions/{session_id}/control-request",
    summary="申请控制帧下一拍进入：试算能同时守住两类送达要求才接纳并采用，否则拒绝且保留原安排",
)
def control_request(session_id: str, req: ControlApplyRequest = Body(
    ..., openapi_examples=APPLY_EXAMPLES)) -> dict[str, Any]:
    sess = store.get(session_id)
    if sess is None:
        raise HTTPException(status_code=404, detail=f"会话 {session_id} 不存在或已随重启消失")
    if sess.finished:
        raise HTTPException(status_code=409, detail="演练已到期限，不能再申请控制帧")
    decision = store.apply_control(
        sess, busy_ticks=req.busy_ticks, latest_delivery=req.latest_delivery
    )
    detail = store.detail(sess)
    return {
        "session_id": session_id,
        **decision,
        "current_tick": sess.current_tick,
        # 用全程计划视图展示“采用该安排后”的占用与送达
        "timeline": detail["full_timeline"],
        "frames": detail["planned_frames"],
        "summary": detail["planned_summary"],
    }


def _req_kwargs(req: ControlDrillRequest) -> dict[str, Any]:
    return {
        "path": req.path,
        "bottleneck_index": req.bottleneck_index,
        "frames": [f if isinstance(f, dict) else f.model_dump() for f in req.frames],
        "horizon": req.horizon,
        "min_delivered": req.min_delivered,
        "max_resumes": req.max_resumes,
    }
