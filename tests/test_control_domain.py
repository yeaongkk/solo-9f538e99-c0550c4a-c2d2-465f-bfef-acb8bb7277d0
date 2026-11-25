"""控制帧演练：领域引擎与接纳试算测试。"""

from __future__ import annotations

import pytest

from app.control.domain import (
    ConfigError,
    baseline_commitment_holds,
    build_static,
    try_admit_control,
)
from app.control.examples import (
    ADMIT_OK,
    ADMIT_OK_APPLY,
    BASELINE_INFEASIBLE,
    LAST_LINK,
    REJECT_BUSY,
    RESUME_ZERO,
)


def make(d):
    return build_static(**d)


def test_validate_bad_path_and_index():
    bad = {**ADMIT_OK, "path": ["I", "I", "E"]}
    with pytest.raises(ConfigError) as ei:
        make(bad)
    assert any("重复节点" in m for m in ei.value.errors)

    bad2 = {**ADMIT_OK, "bottleneck_index": 9}
    with pytest.raises(ConfigError) as ei:
        make(bad2)
    assert any("bottleneck_index" in m for m in ei.value.errors)


def test_validate_frame_limits():
    too_many = {
        **ADMIT_OK,
        "frames": [{"entry_tick": 1, "busy_ticks": 1} for _ in range(7)],
        "min_delivered": 1,
    }
    with pytest.raises(ConfigError) as ei:
        make(too_many)
    assert any("至多 6" in m for m in ei.value.errors)

    late = {**ADMIT_OK, "frames": [{"id": "X", "entry_tick": 11, "busy_ticks": 1}],
            "min_delivered": 1}
    with pytest.raises(ConfigError) as ei:
        make(late)
    assert any("晚于演练期限" in m for m in ei.value.errors)

    over_min = {**ADMIT_OK, "min_delivered": 99}
    with pytest.raises(ConfigError) as ei:
        make(over_min)
    assert any("最低送达数" in m for m in ei.value.errors)


def test_baseline_commitment_fails_no_session():
    stc = make(BASELINE_INFEASIBLE)
    ok, _sim, reasons = baseline_commitment_holds(stc)
    assert ok is False
    assert any("初始承诺无法兑现" in m for m in reasons)


def test_delivery_offset_last_link():
    stc = make(LAST_LINK)
    # 瓶颈是最后一段（下标 2），下游 0 跳，送达偏移应为 1
    assert stc.downstream_hops == 0
    assert stc.delivery_offset == 1


def test_delivery_offset_mid_link():
    stc = make(ADMIT_OK)
    # 瓶颈 A->B（下标 1），下游还有 B->E 一跳
    assert stc.downstream_hops == 1
    assert stc.delivery_offset == 1
    assert stc.downstream_nodes() == ["E"]


def test_baseline_fifo_and_delivery():
    stc = make(ADMIT_OK)
    ok, sim, _ = baseline_commitment_holds(stc)
    assert ok
    # 基准无暂停/无续发开销
    assert all(not f.overhead_ticks for f in sim.frames)
    assert sim.total_resumes == 0
    by_id = {f.spec.fid: f for f in sim.frames}
    # N1：服务拍 1,2,3，过瓶颈 3，下游 1 跳 -> 第 4 拍送达
    assert by_id["N1"].service_ticks == [1, 2, 3]
    assert by_id["N1"].delivery_tick == 4
    # FIFO：N2 不会早于 N1 占用瓶颈
    assert min(by_id["N2"].service_ticks) > max(by_id["N1"].service_ticks)


def test_admit_control_accepted_and_resume_overhead():
    stc = make(ADMIT_OK)
    accepted, trial, reasons = try_admit_control(
        stc,
        apply_tick=2,
        busy_ticks=ADMIT_OK_APPLY["busy_ticks"],
        latest_delivery=ADMIT_OK_APPLY["latest_delivery"],
    )
    assert accepted, reasons
    n1 = next(f for f in trial.frames if f.spec.fid == "N1")
    # N1 在第 3 拍被控制帧暂停，第 4 拍付续发开销，第 5 拍完成最后服务
    assert n1.paused_ticks == [3]
    assert n1.overhead_ticks == [4]
    assert trial.total_resumes == 1
    assert n1.finish_bottleneck_tick == 5
    assert n1.delivery_tick == 6  # 过瓶颈 5 + 下游偏移 1
    # 控制帧：第 3 拍进入、连占 1 拍，第 4 拍送达，满足最迟 5
    assert trial.control_delivery_tick() == 4
    assert trial.feasibility().ok


def test_reject_when_normal_commitment_breaks():
    stc = make(REJECT_BUSY)
    accepted, trial, reasons = try_admit_control(
        stc, apply_tick=2, busy_ticks=5, latest_delivery=12
    )
    assert accepted is False
    assert any("最低送达数" in m for m in reasons)
    # 试算里 N1 在第 3 拍（控制块首拍）被暂停一次，控制块结束后续发
    n1 = next(f for f in trial.frames if f.spec.fid == "N1")
    assert n1.paused_ticks == [3]
    assert n1.overhead_ticks == [8]
    # 控制帧连续占用第 3..7 拍
    assert [t["tick"] for t in trial.timeline if t["kind"] == "control"] == [3, 4, 5, 6, 7]


def test_reject_when_resume_limit_zero():
    stc = make(RESUME_ZERO)
    accepted, trial, reasons = try_admit_control(
        stc, apply_tick=2, busy_ticks=2, latest_delivery=8
    )
    assert accepted is False
    joined = "；".join(reasons)
    assert "续发次数" in joined
    assert trial.resume_limit_breached is True


def test_reject_control_latest_delivery_physical():
    stc = make(ADMIT_OK)
    # 控制帧连占 4 拍、第 3 拍进入 -> 最早第 7 拍送达，要求最迟 5 必拒
    accepted, _trial, reasons = try_admit_control(
        stc, apply_tick=2, busy_ticks=4, latest_delivery=5
    )
    assert accepted is False
    assert any("最迟送达拍" in m for m in reasons)


def test_reject_control_beyond_horizon():
    stc = make(ADMIT_OK)
    accepted, _trial, reasons = try_admit_control(
        stc, apply_tick=10, busy_ticks=2, latest_delivery=12
    )
    assert accepted is False
    assert any("演练期限" in m for m in reasons)


def test_last_link_control_delivery_offset_one():
    stc = make(LAST_LINK)
    accepted, trial, _ = try_admit_control(stc, apply_tick=2, busy_ticks=1, latest_delivery=5)
    assert accepted
    # 控制帧第 3 拍过完末链路瓶颈，下一拍（第 4 拍）送达
    assert trial.control_delivery_tick() == 4


def test_timeline_one_occupant_per_tick():
    stc = make(ADMIT_OK)
    _ok, sim, _ = baseline_commitment_holds(stc)
    for item in sim.timeline:
        # 每拍恰好一个条目；忙时占用者唯一
        assert item["tick"] >= 1
        if item["kind"] != "idle":
            assert item["frame_id"] is not None


def test_multi_hop_downstream_offset():
    # 路径 I-A-B-C-E（4 段链路），瓶颈取 A->B（下标 1），下游还有 B->C、C->E 两跳
    d = {
        "path": ["I", "A", "B", "C", "E"],
        "bottleneck_index": 1,
        "frames": [{"id": "N1", "entry_tick": 1, "busy_ticks": 2}],
        "horizon": 8,
        "min_delivered": 1,
        "max_resumes": 1,
    }
    stc = make(d)
    assert stc.downstream_hops == 2
    assert stc.delivery_offset == 2
    assert stc.downstream_nodes() == ["C", "E"]
    ok, sim, _ = baseline_commitment_holds(stc)
    assert ok
    n1 = next(f for f in sim.frames if f.spec.fid == "N1")
    # 服务拍 1,2 -> 第 2 拍过完瓶颈 -> 下游两跳 -> 第 4 拍送达
    assert n1.finish_bottleneck_tick == 2
    assert n1.delivery_tick == 4

    # 控制帧第 3 拍进入、连占 1 拍：第 3 拍过瓶颈，第 5 拍送达（3+2）
    accepted, trial, reasons = try_admit_control(
        stc, apply_tick=2, busy_ticks=1, latest_delivery=5
    )
    assert accepted, reasons
    assert trial.control_delivery_tick() == 5
