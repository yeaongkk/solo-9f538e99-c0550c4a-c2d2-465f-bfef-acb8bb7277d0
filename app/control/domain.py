"""控制帧接纳演练的领域模型、校验与逐拍模拟引擎（纯 Python）。

口径（与 /docs、README 一致，建模假设见 README“建模假设”一节）：

* 一条有向路径上选定**一段有向链路**作瓶颈，每拍最多供一帧占用；
  瓶颈以外的链路不排队、不拥塞，只贡献固定的逐跳转发延迟。
* 普通帧给“入口拍 entry_tick”和“占线拍数 busy_ticks”。入口拍表示该帧最早
  可以在**瓶颈入口队列**被调度的拍（上游不拥塞，按拍到达）。
* 普通帧严格按到达顺序（同拍按输入顺序）接受调度，即队列 FIFO；只有 FIFO 队首
  帧可以占用瓶颈。普通帧可被暂停；**续发前多占一拍**作为续发开销
  （这一拍仍占瓶颈但不推进剩余占线拍数）。
* 控制帧一旦进入必须**连续发完**（不可暂停）；一场演练最多接纳一个控制帧。
* 整帧过完瓶颈的下一拍才进入下游；下游按原规则每拍逐跳转发或送达。
  设 d = 瓶颈之后剩余的链路数：
    - 瓶颈是最后一段（d=0）：最后占线拍的下一拍送达，送达拍 = 最后占线拍 + 1；
    - 否则再过 d 跳：送达拍 = 最后占线拍 + d（等价于“下一拍起每拍一跳”）。
"""

from __future__ import annotations

from dataclasses import dataclass, field

MAX_TICKS = 12
MAX_FRAMES = 6

KIND_NORMAL = "normal"
KIND_CONTROL = "control"

# 帧运行状态
ST_WAITING = "waiting"        # 尚未到入口拍
ST_QUEUED = "queued"          # 已在瓶颈入口队列，等待调度
ST_RUNNING = "running"        # 正在占用瓶颈
ST_PAUSED = "paused"          # 被控制帧暂停（占用被回收）
ST_RESUME_OVERHEAD = "overhead"  # 续发开销拍：占瓶颈但不推进
ST_DONE_BOTTLENECK = "crossed"   # 已过完瓶颈，下游转发中
ST_DELIVERED = "delivered"

# 每拍瓶颈占用条目的占用类型
OCC_NORMAL = "normal"
OCC_CONTROL = "control"
OCC_RESUME = "resume_overhead"
OCC_IDLE = "idle"


class ConfigError(ValueError):
    """输入配置违反题面硬约束。errors 为全部可读原因。"""

    def __init__(self, errors: list[str]):
        self.errors = errors
        super().__init__("; ".join(errors))


# ---------------------------------------------------------------------------
# 静态配置
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class NormalFrameSpec:
    index: int
    fid: str
    entry_tick: int
    busy_ticks: int


@dataclass(frozen=True)
class DrillStatic:
    """一次演练中不变的部分：路径、瓶颈、普通帧清单、承诺参数。"""

    path: tuple[str, ...]
    bottleneck_index: int           # 瓶颈链路下标（path[i] -> path[i+1]）
    frames: tuple[NormalFrameSpec, ...]
    horizon: int                    # 演练期限（拍）
    min_delivered: int              # 期限内普通帧最低送达数
    max_resumes: int                # 续发次数上限（全场普通帧累计）

    @property
    def bottleneck_link(self) -> tuple[str, str]:
        return self.path[self.bottleneck_index], self.path[self.bottleneck_index + 1]

    @property
    def links(self) -> list[tuple[str, str]]:
        return [(self.path[i], self.path[i + 1]) for i in range(len(self.path) - 1)]

    @property
    def downstream_hops(self) -> int:
        """瓶颈链路之后还剩多少条链路（d）。"""
        return len(self.path) - 1 - (self.bottleneck_index + 1)

    @property
    def delivery_offset(self) -> int:
        """最后占线拍 -> 送达拍 的拍数偏移：max(1, d)。"""
        return max(1, self.downstream_hops)

    def downstream_nodes(self) -> list[str]:
        """帧过完瓶颈后依次经过的节点（含最终出口节点）。"""
        return list(self.path[self.bottleneck_index + 2:])


def _is_int(v: object) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def validate_raw(
    *,
    path: list[str],
    bottleneck_index: int,
    frames: list[dict],
    horizon: int,
    min_delivered: int,
    max_resumes: int,
) -> list[str]:
    """返回中文错误列表；空列表表示通过。"""
    errors: list[str] = []

    # ---- 路径 ----
    if not isinstance(path, list) or len(path) < 2:
        errors.append("path 至少要包含两个节点（一段有向链路）")
    else:
        if any(not isinstance(s, str) or not s.strip() for s in path):
            errors.append("path 中的节点名必须是非空字符串")
        if len(set(path)) != len(path):
            errors.append("path 存在重复节点，不是无环有向路径")
        n_links = len(path) - 1
        if not _is_int(bottleneck_index) or not (0 <= bottleneck_index < n_links):
            errors.append(
                f"bottleneck_index 必须是 0..{n_links - 1} 之间的链路下标"
                f"（路径共 {n_links} 段链路）"
            )

    # ---- 期限 / 承诺 ----
    if not _is_int(horizon) or not (1 <= horizon <= MAX_TICKS):
        errors.append(f"演练期限 horizon 必须是 1..{MAX_TICKS} 的整数拍")
    if not _is_int(min_delivered) or min_delivered < 0:
        errors.append("普通帧最低送达数 min_delivered 必须是非负整数")
    if not _is_int(max_resumes) or max_resumes < 0:
        errors.append("续发次数上限 max_resumes 必须是非负整数")

    # ---- 普通帧 ----
    if not isinstance(frames, list) or len(frames) == 0:
        errors.append("至少要配置 1 个普通帧")
    elif len(frames) > MAX_FRAMES:
        errors.append(f"普通帧至多 {MAX_FRAMES} 个，当前给了 {len(frames)} 个")
    else:
        used_ids: set[str] = set()
        for i, f in enumerate(frames):
            if not isinstance(f, dict):
                errors.append(f"第 {i + 1} 个普通帧必须是对象")
                continue
            fid = f.get("id") or f"N{i + 1}"
            if not isinstance(fid, str) or not fid.strip():
                errors.append(f"第 {i + 1} 个普通帧的 id 必须是非空字符串")
            elif fid in used_ids:
                errors.append(f"普通帧 id {fid!r} 重复")
            else:
                used_ids.add(fid)
            entry = f.get("entry_tick")
            busy = f.get("busy_ticks")
            if not _is_int(entry) or entry < 1:
                errors.append(f"普通帧 {fid} 的 entry_tick 必须是 ≥1 的整数拍")
            elif _is_int(horizon) and entry > horizon:
                errors.append(
                    f"普通帧 {fid} 的入口拍 {entry} 晚于演练期限 {horizon}，期限内不可能送达"
                )
            if not _is_int(busy) or busy < 1:
                errors.append(f"普通帧 {fid} 的 busy_ticks 必须是 ≥1 的整数拍")

    if isinstance(min_delivered, int) and isinstance(frames, list) and not errors:
        if min_delivered > len(frames):
            errors.append(
                f"最低送达数 {min_delivered} 大于普通帧总数 {len(frames)}，承诺无法兑现"
            )
    return errors


def build_static(
    *,
    path: list[str],
    bottleneck_index: int,
    frames: list[dict],
    horizon: int,
    min_delivered: int,
    max_resumes: int,
) -> DrillStatic:
    errors = validate_raw(
        path=path,
        bottleneck_index=bottleneck_index,
        frames=frames,
        horizon=horizon,
        min_delivered=min_delivered,
        max_resumes=max_resumes,
    )
    if errors:
        raise ConfigError(errors)

    specs: list[NormalFrameSpec] = []
    for i, f in enumerate(frames):
        fid = str(f.get("id") or f"N{i + 1}")
        specs.append(
            NormalFrameSpec(
                index=i,
                fid=fid,
                entry_tick=int(f["entry_tick"]),
                busy_ticks=int(f["busy_ticks"]),
            )
        )
    return DrillStatic(
        path=tuple(path),
        bottleneck_index=int(bottleneck_index),
        frames=tuple(specs),
        horizon=int(horizon),
        min_delivered=int(min_delivered),
        max_resumes=int(max_resumes),
    )


# ---------------------------------------------------------------------------
# 运行时帧状态
# ---------------------------------------------------------------------------


@dataclass
class FrameRuntime:
    spec: NormalFrameSpec
    state: str = ST_WAITING
    remaining: int = 0                 # 还需占用瓶颈的服务拍数（不含续发开销）
    resumes_used: int = 0              # 该帧已发生的续发次数
    last_busy_tick: int | None = None  # 最后一次占用瓶颈（服务/开销）的拍
    finish_bottleneck_tick: int | None = None  # 整帧过完瓶颈的拍
    delivery_tick: int | None = None   # 实际送达拍（可能超过期限，None=期限内未送达）
    busy_ticks_used: int = 0           # 实际服务拍数（应等于 busy_ticks，校验用）
    overhead_ticks: list[int] = field(default_factory=list)  # 续发开销发生拍
    service_ticks: list[int] = field(default_factory=list)   # 实际服务占用拍
    paused_ticks: list[int] = field(default_factory=list)    # 被暂停的拍（控制块占用）


# ---------------------------------------------------------------------------
# 模拟引擎
# ---------------------------------------------------------------------------


@dataclass
class ControlRequest:
    """控制帧进入申请：在申请拍的下一拍进入，连续占 c 拍，要求最迟 L 拍送达。"""

    enter_tick: int        # 进入路径（首个占线拍）的拍，= 申请拍 + 1
    busy_ticks: int
    latest_delivery: int


@dataclass
class TickReport:
    tick: int
    occupant: str | None           # 帧 id；idle 时为 None
    occupant_kind: str             # normal | control | resume_overhead | idle
    detail_zh: str
    arrivals: list[str]            # 本拍进入瓶颈队列的普通帧
    control_active: bool
    deliveries: list[dict]         # 本拍送达事件
    bottleneck_busy: bool
    frame_states_after: list[dict]


class Simulator:
    """按固定策略逐拍模拟。

    控制块由调用方通过 ``control`` 指定（None = 无控制帧的基准排程）。
    普通帧采用 FIFO + 工作保持：每拍若瓶颈空闲且 FIFO 队首可调度就服务，
    被控制块暂停的普通帧在控制块结束后先付 1 拍续发开销再继续。
    """

    def __init__(self, stc: DrillStatic, control: ControlRequest | None = None):
        self.stc = stc
        self.control = control
        self.frames = [FrameRuntime(spec=s) for s in stc.frames]
        self.by_id = {fr.spec.fid: fr for fr in self.frames}
        self.queue: list[int] = []          # 按 FIFO 存放帧下标
        self.total_resumes = 0
        self.tick_reports: list[TickReport] = []
        # 每拍瓶颈占用（Gantt），元素 (kind, frame_id|None)
        self.timeline: list[dict] = []
        self.delivery_events: list[dict] = []
        self.resume_limit_breached = False
        self._control_finish = (
            control.enter_tick + control.busy_ticks - 1 if control else None
        )
        # 控制帧过完瓶颈拍与送达拍（送达可能在期限之后）
        self._control_cross_tick: int | None = None
        self._control_delivery_tick: int | None = None

    # -- 控制块判定 --------------------------------------------------------

    def _control_span(self) -> tuple[int, int] | None:
        if self.control is None:
            return None
        return self.control.enter_tick, self._control_finish  # type: ignore[return-value]

    def _in_control_block(self, tick: int) -> bool:
        if self.control is None:
            return False
        return self.control.enter_tick <= tick <= self._control_finish  # type: ignore[operator]

    # -- FIFO 队首 ---------------------------------------------------------

    def _head_index(self) -> int | None:
        while self.queue:
            idx = self.queue[0]
            if self.frames[idx].state in (ST_QUEUED, ST_PAUSED, ST_RUNNING):
                return idx
            # 已过完瓶颈等不在途状态：防御性弹出
            self.queue.pop(0)
        return None

    # -- 主循环 ------------------------------------------------------------

    def run(self) -> list[TickReport]:
        for tick in range(1, self.stc.horizon + 1):
            self._tick(tick)
        return self.tick_reports

    def _tick(self, tick: int) -> None:
        arrivals: list[str] = []
        deliveries_this_tick: list[dict] = []

        # 1) 到包：入口拍 == 当前拍的普通帧进入瓶颈队列（保持输入顺序）
        for fr in self.frames:
            if fr.state == ST_WAITING and fr.spec.entry_tick == tick:
                fr.state = ST_QUEUED
                self.queue.append(fr.spec.index)
                arrivals.append(fr.spec.fid)

        # 2) 下游送达检查：过完瓶颈的帧按固定偏移在本拍送达
        for fr in self.frames:
            if fr.state == ST_DONE_BOTTLENECK and fr.finish_bottleneck_tick is not None:
                expect = fr.finish_bottleneck_tick + self.stc.delivery_offset
                if expect == tick:
                    fr.state = ST_DELIVERED
                    fr.delivery_tick = tick
                    ev = {
                        "frame_id": fr.spec.fid,
                        "kind": KIND_NORMAL,
                        "delivery_tick": tick,
                        "path_after_bottleneck": self.stc.downstream_nodes(),
                    }
                    deliveries_this_tick.append(ev)
                    self.delivery_events.append(ev)

        # 2b) 控制帧下游送达检查（送达拍 == 当前拍）
        if (
            self.control is not None
            and self._control_delivery_tick is not None
            and self._control_delivery_tick == tick
        ):
            ev = {
                "frame_id": CONTROL_ID,
                "kind": KIND_CONTROL,
                "finish_bottleneck_tick": self._control_cross_tick,
                "delivery_tick": self._control_delivery_tick,
                "latest_delivery": self.control.latest_delivery,
                "path_after_bottleneck": self.stc.downstream_nodes(),
            }
            deliveries_this_tick.append(ev)
            self.delivery_events.append(ev)

        # 3) 瓶颈本拍占用
        occupant_kind = OCC_IDLE
        occupant_id: str | None = None
        detail = ""

        if self._in_control_block(tick):
            # 控制帧连续占用；若当前 FIFO 队首普通帧在跑，本拍起被暂停
            head = self._head_index()
            if head is not None and self.frames[head].state == ST_RUNNING:
                fr = self.frames[head]
                fr.state = ST_PAUSED
                fr.paused_ticks.append(tick)
            occupant_kind = OCC_CONTROL
            occupant_id = CONTROL_ID
            detail = (
                f"控制帧连续占用瓶颈（第 {tick - self.control.enter_tick + 1}"
                f"/{self.control.busy_ticks} 拍）"
            )
            # 控制帧最后占线拍 = 整帧过完瓶颈拍，并据此排定送达拍
            if tick == self._control_finish:
                self._control_cross_tick = tick
                self._control_delivery_tick = tick + self.stc.delivery_offset
        else:
            head = self._head_index()
            if head is not None:
                fr = self.frames[head]
                if fr.state == ST_PAUSED:
                    # 续发前多占一拍：开销拍，占瓶颈但不推进剩余服务拍数
                    if self.total_resumes + 1 > self.stc.max_resumes:
                        self.resume_limit_breached = True
                        detail = (
                            f"{fr.spec.fid} 待续发，但续发次数已达上限 "
                            f"{self.stc.max_resumes}，本拍瓶颈空转"
                        )
                    else:
                        fr.state = ST_RESUME_OVERHEAD
                        fr.resumes_used += 1
                        self.total_resumes += 1
                        fr.overhead_ticks.append(tick)
                        fr.last_busy_tick = tick
                        occupant_kind = OCC_RESUME
                        occupant_id = fr.spec.fid
                        detail = (
                            f"{fr.spec.fid} 续发开销拍（占瓶颈但不推进，"
                            f"全场续发 {self.total_resumes}/{self.stc.max_resumes}）"
                        )
                else:
                    # ST_QUEUED（首次启动）或 ST_RUNNING（暂停付过开销后续发）正常服务
                    if fr.remaining == 0:
                        fr.remaining = fr.spec.busy_ticks
                    fr.state = ST_RUNNING
                    self._serve(fr, tick)
                    occupant_kind = OCC_NORMAL
                    occupant_id = fr.spec.fid
                    detail = (
                        f"{fr.spec.fid} 占用瓶颈（剩余服务 {fr.remaining} 拍）"
                    )
            if occupant_kind == OCC_IDLE and not detail:
                detail = "瓶颈空转（FIFO 队首暂无可调度普通帧）"

        # 开销拍在拍末转回 RUNNING，下一拍按普通服务继续
        for fr in self.frames:
            if fr.state == ST_RESUME_OVERHEAD:
                fr.state = ST_RUNNING

        self.timeline.append(
            {
                "tick": tick,
                "kind": occupant_kind,
                "frame_id": occupant_id,
                "detail_zh": detail,
            }
        )

        report = TickReport(
            tick=tick,
            occupant=occupant_id,
            occupant_kind=occupant_kind,
            detail_zh=detail,
            arrivals=arrivals,
            control_active=self._in_control_block(tick),
            deliveries=deliveries_this_tick,
            bottleneck_busy=occupant_kind != OCC_IDLE,
            frame_states_after=[self._frame_view(fr) for fr in self.frames],
        )
        self.tick_reports.append(report)

    def _serve(self, fr: FrameRuntime, tick: int) -> None:
        fr.service_ticks.append(tick)
        fr.last_busy_tick = tick
        fr.busy_ticks_used += 1
        fr.remaining -= 1
        if fr.remaining <= 0:
            # 整帧过完瓶颈
            fr.state = ST_DONE_BOTTLENECK
            fr.finish_bottleneck_tick = tick
            # 从 FIFO 队列移除
            if self.queue and self.queue[0] == fr.spec.index:
                self.queue.pop(0)
            else:
                try:
                    self.queue.remove(fr.spec.index)
                except ValueError:
                    pass

    # -- 结果视图 ----------------------------------------------------------

    def _frame_view(self, fr: FrameRuntime) -> dict:
        return {
            "frame_id": fr.spec.fid,
            "state": fr.state,
            "state_zh": STATE_ZH.get(fr.state, fr.state),
            "entry_tick": fr.spec.entry_tick,
            "busy_ticks": fr.spec.busy_ticks,
            "remaining": fr.remaining,
            "resumes_used": fr.resumes_used,
            "service_ticks": list(fr.service_ticks),
            "overhead_ticks": list(fr.overhead_ticks),
            "paused_ticks": list(fr.paused_ticks),
            "finish_bottleneck_tick": fr.finish_bottleneck_tick,
            "delivery_tick": fr.delivery_tick,
            "delivered_in_horizon": (
                fr.delivery_tick is not None and fr.delivery_tick <= self.stc.horizon
            ),
        }

    def normal_delivered_count(self) -> int:
        return sum(
            1
            for fr in self.frames
            if fr.delivery_tick is not None and fr.delivery_tick <= self.stc.horizon
        )

    def control_delivery_tick(self) -> int | None:
        return self._control_delivery_tick

    def feasibility(self) -> "FeasibilityResult":
        """汇总当前排程是否同时守住两类帧的送达要求与续发上限。"""
        reasons: list[str] = []
        n_deliv = self.normal_delivered_count()
        if n_deliv < self.stc.min_delivered:
            reasons.append(
                f"期限 {self.stc.horizon} 拍内仅 {n_deliv} 个普通帧送达，"
                f"低于最低送达数 {self.stc.min_delivered}"
            )
        if self.resume_limit_breached or self.total_resumes > self.stc.max_resumes:
            reasons.append(
                f"续发次数 {self.total_resumes} 超过上限 {self.stc.max_resumes}"
            )
        if self.control is not None:
            cd = self.control_delivery_tick()
            if cd is None or cd > self.control.latest_delivery:
                got = cd if cd is not None else f"晚于期限 {self.stc.horizon}"
                reasons.append(
                    f"控制帧送达拍 {got} 晚于最迟送达拍 {self.control.latest_delivery}"
                )
            if self.control.enter_tick + self.control.busy_ticks - 1 > self.stc.horizon:
                reasons.append("控制帧连续占线区间超出演练期限")
        return FeasibilityResult(ok=not reasons, reasons=reasons,
                                 normal_delivered=n_deliv,
                                 total_resumes=self.total_resumes,
                                 control_delivery_tick=self.control_delivery_tick())


@dataclass
class FeasibilityResult:
    ok: bool
    reasons: list[str]
    normal_delivered: int
    total_resumes: int
    control_delivery_tick: int | None


CONTROL_ID = "C0"

STATE_ZH = {
    ST_WAITING: "未到入口",
    ST_QUEUED: "瓶颈队列等待",
    ST_RUNNING: "占用瓶颈中",
    ST_PAUSED: "已暂停（等待续发）",
    ST_RESUME_OVERHEAD: "续发开销拍",
    ST_DONE_BOTTLENECK: "已过瓶颈·下游转发中",
    ST_DELIVERED: "已送达",
}


# ---------------------------------------------------------------------------
# 基准排程与控制帧接纳试算
# ---------------------------------------------------------------------------


def baseline_simulation(stc: DrillStatic) -> Simulator:
    """无控制帧的基准排程（FIFO、工作保持、无暂停、无续发开销）。"""
    sim = Simulator(stc, control=None)
    sim.run()
    return sim


def baseline_commitment_holds(stc: DrillStatic) -> tuple[bool, Simulator, list[str]]:
    """建场前检查：初始承诺（最低送达数）在基准排程下能否兑现。"""
    sim = baseline_simulation(stc)
    reasons: list[str] = []
    n = sim.normal_delivered_count()
    if n < stc.min_delivered:
        reasons.append(
            f"基准排程在 {stc.horizon} 拍内只能送达 {n}/{len(stc.frames)} 个普通帧，"
            f"达不到最低送达数 {stc.min_delivered}，初始承诺无法兑现，不建场"
        )
    return (not reasons), sim, reasons


def try_admit_control(
    stc: DrillStatic,
    *,
    apply_tick: int,
    busy_ticks: int,
    latest_delivery: int,
) -> tuple[bool, Simulator, list[str]]:
    """以当前进度语义试算：控制帧在下一拍（apply_tick+1）进入是否可接纳。

    返回 (是否接纳, 试算模拟器, 不可接纳原因)。接纳时调用方采用该模拟器的排程；
    拒绝时调用方保留原安排与当前拍。
    """
    reasons: list[str] = []
    enter = apply_tick + 1

    if not _is_int(busy_ticks) or busy_ticks < 1:
        reasons.append("控制帧占线拍数必须是 ≥1 的整数")
    if not _is_int(latest_delivery) or latest_delivery < 1:
        reasons.append("控制帧最迟送达拍必须是 ≥1 的整数")
    if enter < 1:
        reasons.append("控制帧进入拍异常")
    if enter > stc.horizon:
        reasons.append(
            f"控制帧最早第 {enter} 拍才能进入，已超出演练期限 {stc.horizon}"
        )
    if enter + busy_ticks - 1 > stc.horizon:
        reasons.append(
            f"控制帧需连续占用第 {enter}..{enter + busy_ticks - 1} 拍，"
            f"超出演练期限 {stc.horizon}，无法连续发完"
        )
    # 控制帧自身最迟送达拍的物理下界
    earliest_delivery = enter + busy_ticks - 1 + stc.delivery_offset
    if earliest_delivery > latest_delivery:
        reasons.append(
            f"控制帧最早也要第 {earliest_delivery} 拍才能送达"
            f"（过完瓶颈 {enter + busy_ticks - 1} + 下游偏移 {stc.delivery_offset}），"
            f"晚于最迟送达拍 {latest_delivery}"
        )
    if reasons:
        # 仍然构造一个模拟器供调用方查看，但标记不可接纳
        ctrl = ControlRequest(enter, busy_ticks, latest_delivery)
        sim = Simulator(stc, ctrl)
        sim.run()
        return False, sim, reasons

    ctrl = ControlRequest(enter, busy_ticks, latest_delivery)
    sim = Simulator(stc, ctrl)
    sim.run()
    feas = sim.feasibility()
    if not feas.ok:
        return False, sim, feas.reasons
    return True, sim, []
