"""控制帧演练的内存逐拍会话。

建场时跑基准排程并校验初始承诺；逐拍 step 只推进当前模拟器。
申请控制帧时：以“当前拍”为申请拍，重建一个同配置模拟器、重放已执行的拍前缀，
再带控制块跑完剩余拍做试算；接纳则换用新模拟器（已执行拍不变，后续采用新安排），
拒绝则保留原模拟器与当前拍。
"""

from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass, field
from typing import Any

from .domain import (
    ConfigError,
    DrillStatic,
    Simulator,
    baseline_commitment_holds,
    build_static,
    try_admit_control,
)
from .report import (
    bottleneck_view,
    frames_view,
    summary_view,
    tick_report_view,
    timeline_view,
)


@dataclass
class ControlSession:
    session_id: str
    stc: DrillStatic
    request_dict: dict[str, Any]
    sim: Simulator                       # 运行时模拟器：只推进到当前拍
    baseline_sim: Simulator              # 全程基准排程（无控制帧），供预览/对照
    lock: threading.Lock = field(default_factory=threading.Lock)
    control_admitted: bool = False
    admission_log: list[dict[str, Any]] = field(default_factory=list)

    @property
    def current_tick(self) -> int:
        return len(self.sim.tick_reports)

    @property
    def finished(self) -> bool:
        return self.current_tick >= self.stc.horizon


class ControlSessionStore:
    def __init__(self) -> None:
        self._sessions: dict[str, ControlSession] = {}
        self._global = threading.Lock()

    def create(self, req_dict: dict[str, Any]) -> ControlSession:
        stc = build_static(
            path=req_dict["path"],
            bottleneck_index=req_dict["bottleneck_index"],
            frames=req_dict["frames"],
            horizon=req_dict["horizon"],
            min_delivered=req_dict["min_delivered"],
            max_resumes=req_dict["max_resumes"],
        )
        ok, baseline, reasons = baseline_commitment_holds(stc)
        if not ok:
            raise ConfigError(reasons)
        sid = uuid.uuid4().hex[:12]
        # 运行时模拟器从第 0 拍开始，逐拍由 step/run 推进；baseline 仅作全程对照
        runtime = Simulator(stc, control=None)
        sess = ControlSession(
            session_id=sid, stc=stc, request_dict=req_dict,
            sim=runtime, baseline_sim=baseline,
        )
        with self._global:
            self._sessions[sid] = sess
        return sess

    def get(self, sid: str) -> ControlSession | None:
        return self._sessions.get(sid)

    def list_ids(self) -> list[str]:
        return list(self._sessions)

    # -- 逐拍推进 ----------------------------------------------------------

    def step(self, sess: ControlSession) -> dict[str, Any]:
        with sess.lock:
            if sess.finished:
                return {"conflict": True, "detail": "演练已到期限，所有拍执行完毕"}
            tick = sess.current_tick + 1
            # 直接驱动当前模拟器推进一拍
            sess.sim._tick(tick)
            rep = sess.sim.tick_reports[-1]
            return {
                "conflict": False,
                "tick_report": tick_report_view(rep),
                "finished": sess.finished,
                "current_tick": sess.current_tick,
            }

    def run_remaining(self, sess: ControlSession) -> None:
        with sess.lock:
            while not sess.finished:
                tick = sess.current_tick + 1
                sess.sim._tick(tick)

    # -- 控制帧接纳 --------------------------------------------------------

    def apply_control(
        self, sess: ControlSession, *, busy_ticks: int, latest_delivery: int
    ) -> dict[str, Any]:
        with sess.lock:
            if sess.control_admitted:
                return {
                    "accepted": False,
                    "code": "control_already_admitted",
                    "reasons": ["每场最多接纳一个控制帧，本场已接纳过"],
                }
            apply_tick = sess.current_tick  # 在下一拍 enter = apply_tick + 1
            accepted, trial, reasons = try_admit_control(
                sess.stc,
                apply_tick=apply_tick,
                busy_ticks=busy_ticks,
                latest_delivery=latest_delivery,
            )
            decision = {
                "apply_tick": apply_tick,
                "enter_tick": apply_tick + 1,
                "busy_ticks": busy_ticks,
                "latest_delivery": latest_delivery,
                "accepted": accepted,
                "reasons": reasons,
                "trial_summary": summary_view(sess.stc, trial),
            }
            if accepted:
                # 完整性校验：试算模拟器已执行的前缀拍数不得少于当前进度
                if len(trial.tick_reports) < sess.current_tick:
                    decision["accepted"] = False
                    decision["reasons"] = ["试算重放拍数少于当前进度，内部错误，拒绝以策安全"]
                else:
                    # 试算用“跑完全程”的模拟器判定可行性；运行时只采用到当前拍为止的
                    # 前缀，剩余拍仍由 step/run 按同一确定性策略逐拍推进。
                    runtime = Simulator(sess.stc, trial.control)
                    for t in range(1, sess.current_tick + 1):
                        runtime._tick(t)
                    # 前缀占用必须与被替换的会话逐拍一致，否则不接纳以策安全
                    if not _prefix_equal(runtime.timeline, sess.sim.timeline, sess.current_tick):
                        decision["accepted"] = False
                        decision["reasons"] = ["接纳后已执行前缀发生变化，拒绝以策安全"]
                    else:
                        sess.sim = runtime
                        sess.control_admitted = True
                        decision["adopted"] = True
            sess.admission_log.append(decision)
            return decision

    # -- 视图 --------------------------------------------------------------

    def detail(self, sess: ControlSession) -> dict[str, Any]:
        # 全程计划时间线：已接纳控制帧时，用同一确定性策略重跑全程得到完整安排；
        # 否则就是基准排程。仅用于展示“后续安排”，不影响运行时逐拍状态。
        if sess.control_admitted and sess.sim.control is not None:
            planned = Simulator(sess.stc, sess.sim.control)
            planned.run()
            planned_timeline = timeline_view(planned)
            planned_frames = frames_view(planned)
            planned_summary = summary_view(sess.stc, planned)
        else:
            planned_timeline = timeline_view(sess.baseline_sim)
            planned_frames = frames_view(sess.baseline_sim)
            planned_summary = summary_view(sess.stc, sess.baseline_sim)
        return {
            "session_id": sess.session_id,
            "status": "running" if not sess.finished else "finished",
            "finished": sess.finished,
            "current_tick": sess.current_tick,
            "horizon": sess.stc.horizon,
            "config": sess.request_dict,
            "bottleneck": bottleneck_view(sess.stc),
            "control_admitted": sess.control_admitted,
            "admission_log": sess.admission_log,
            # 已实际执行的逐拍占用（长度 = current_tick）
            "timeline": timeline_view(sess.sim),
            # 当前安排下的全程计划时间线（含尚未执行的后续拍）
            "full_timeline": planned_timeline,
            "baseline_timeline": timeline_view(sess.baseline_sim),
            "frames": frames_view(sess.sim),
            "planned_frames": planned_frames,
            "ticks": [tick_report_view(r) for r in sess.sim.tick_reports],
            "summary": summary_view(sess.stc, sess.sim),
            "planned_summary": planned_summary,
        }


store = ControlSessionStore()


def _prefix_equal(a: list[dict[str, Any]], b: list[dict[str, Any]], n: int) -> bool:
    """比较两个时间线前 n 拍的占用类型与占用帧是否逐拍一致。"""
    if len(a) < n or len(b) < n:
        return False
    for i in range(n):
        if a[i]["kind"] != b[i]["kind"] or a[i]["frame_id"] != b[i]["frame_id"]:
            return False
    return True
