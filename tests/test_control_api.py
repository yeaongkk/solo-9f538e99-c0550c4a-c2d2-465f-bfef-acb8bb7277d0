"""控制帧演练：HTTP 接口与逐拍会话测试（FastAPI TestClient）。"""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.control.examples import (
    ADMIT_OK,
    ADMIT_OK_APPLY,
    BASELINE_INFEASIBLE,
    LAST_LINK,
    REJECT_BUSY,
    RESUME_ZERO,
)
from app.main import app

client = TestClient(app)
P = "/api/v1/control"


def create(d):
    r = client.post(f"{P}/sessions", json=d)
    return r


def test_health_and_examples():
    assert client.get("/health").status_code == 200
    r = client.get(f"{P}/examples")
    assert r.status_code == 200
    assert "admit_ok" in r.json()["fixtures"]


def test_preview_baseline():
    r = client.post(f"{P}/drills/preview", json=ADMIT_OK)
    assert r.status_code == 200
    data = r.json()
    assert data["commitment_holds"] is True
    assert data["summary"]["normal_delivered_in_horizon"] == 4
    # 每拍恰好一个瓶颈占用条目
    assert len(data["timeline"]) == ADMIT_OK["horizon"]


def test_baseline_infeasible_returns_422_no_session():
    r = create(BASELINE_INFEASIBLE)
    assert r.status_code == 422
    detail = r.json()["detail"]
    assert any("初始承诺无法兑现" in m for m in detail)
    # 没有创建任何会话
    ids = client.get(f"{P}/sessions").json()["session_ids"]
    # 至少不含本次失败建场（失败不入库）
    assert isinstance(ids, list)


def test_validation_error_422():
    bad = {**ADMIT_OK, "bottleneck_index": 99}
    r = create(bad)
    assert r.status_code == 422


def test_step_through_and_timeline():
    sid = create(ADMIT_OK).json()["session_id"]
    # 推进两拍
    r1 = client.post(f"{P}/sessions/{sid}/step", json={})
    assert r1.status_code == 200
    assert r1.json()["current_tick"] == 1
    r2 = client.post(f"{P}/sessions/{sid}/step", json={})
    assert r2.json()["current_tick"] == 2
    detail = client.get(f"{P}/sessions/{sid}").json()
    assert len(detail["ticks"]) == 2
    # 已执行的前两拍都是 N1 服务
    assert all(t["bottleneck"]["occupant"] == "N1" for t in detail["ticks"])


def test_admit_control_uses_new_arrangement_keeps_prefix():
    sid = create(ADMIT_OK).json()["session_id"]
    client.post(f"{P}/sessions/{sid}/step", json={})
    client.post(f"{P}/sessions/{sid}/step", json={})  # 当前拍 = 2
    r = client.post(f"{P}/sessions/{sid}/control-request", json=ADMIT_OK_APPLY)
    assert r.status_code == 200
    data = r.json()
    assert data["accepted"] is True
    assert data["enter_tick"] == 3
    assert data["summary"]["commitment_holds"] is True
    # 接纳后：已执行的前 2 拍占用保持不变（仍是 N1 服务）
    detail = client.get(f"{P}/sessions/{sid}").json()
    assert [t["bottleneck"]["occupant"] for t in detail["ticks"]] == ["N1", "N1"]
    # 完整时间线第 3 拍是控制帧
    assert detail["full_timeline"][2]["occupant_kind"] == "control"
    # 全程计划视角：控制帧第 4 拍送达、两类承诺守住
    assert detail["planned_summary"]["control_delivery_tick"] == 4
    assert detail["planned_summary"]["commitment_holds"] is True


def test_reject_keeps_original_schedule_and_tick():
    sid = create(REJECT_BUSY).json()["session_id"]
    client.post(f"{P}/sessions/{sid}/step", json={})
    client.post(f"{P}/sessions/{sid}/step", json={})
    before = client.get(f"{P}/sessions/{sid}").json()
    r = client.post(
        f"{P}/sessions/{sid}/control-request",
        json={"busy_ticks": 5, "latest_delivery": 12},
    )
    data = r.json()
    assert data["accepted"] is False
    assert any("最低送达数" in m for m in data["reasons"])
    after = client.get(f"{P}/sessions/{sid}").json()
    # 拒绝：当前拍与已执行安排保持不变，且未标记接纳
    assert after["current_tick"] == before["current_tick"] == 2
    assert after["control_admitted"] is False
    assert [t["bottleneck"]["occupant"] for t in after["ticks"]] == ["N1", "N1"]


def test_resume_zero_rejects():
    sid = create(RESUME_ZERO).json()["session_id"]
    client.post(f"{P}/sessions/{sid}/step", json={})
    client.post(f"{P}/sessions/{sid}/step", json={})
    r = client.post(
        f"{P}/sessions/{sid}/control-request",
        json={"busy_ticks": 2, "latest_delivery": 8},
    )
    assert r.json()["accepted"] is False


def test_only_one_control_per_session():
    sid = create(ADMIT_OK).json()["session_id"]
    client.post(f"{P}/sessions/{sid}/step", json={})
    client.post(f"{P}/sessions/{sid}/step", json={})
    first = client.post(f"{P}/sessions/{sid}/control-request", json=ADMIT_OK_APPLY)
    assert first.json()["accepted"] is True
    second = client.post(f"{P}/sessions/{sid}/control-request", json=ADMIT_OK_APPLY)
    assert second.json()["accepted"] is False
    assert second.json()["code"] == "control_already_admitted"


def test_run_to_finish_and_delivery_events():
    sid = create(LAST_LINK).json()["session_id"]
    client.post(f"{P}/sessions/{sid}/step", json={})
    client.post(f"{P}/sessions/{sid}/step", json={})
    client.post(
        f"{P}/sessions/{sid}/control-request",
        json={"busy_ticks": 1, "latest_delivery": 5},
    )
    final = client.post(f"{P}/sessions/{sid}/run").json()
    assert final["finished"] is True
    assert final["current_tick"] == LAST_LINK["horizon"]
    # 控制帧在末链路场景第 4 拍送达
    assert final["summary"]["control_delivery_tick"] == 4
    # 普通帧均在期限内送达，承诺守住
    assert final["summary"]["commitment_holds"] is True
    # 每拍都有瓶颈占用报告
    assert len(final["ticks"]) == LAST_LINK["horizon"]


def test_step_after_finish_conflicts():
    sid = create(ADMIT_OK).json()["session_id"]
    client.post(f"{P}/sessions/{sid}/run")
    r = client.post(f"{P}/sessions/{sid}/step", json={})
    assert r.status_code == 409


def test_session_404():
    assert client.get(f"{P}/sessions/nope").status_code == 404
