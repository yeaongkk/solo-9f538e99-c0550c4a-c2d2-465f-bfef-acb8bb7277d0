"""控制帧演练预置场景：/docs 一键填充与测试共用。"""

from __future__ import annotations

from typing import Any

# 路径 I-A-B-E，瓶颈取链路 1（A->B），瓶颈后还有 B->E 一跳（delivery_offset=1）。
PATH_4 = ["I", "A", "B", "E"]

# 1) 基准可承诺 + 控制帧可接纳：
#    4 个普通帧；第 2 拍申请的控制帧（下一拍进入、连占 1 拍）只暂停 N1 一次，
#    续发 1 次、多占 1 拍开销后，前 3 个普通帧仍能在期限内送达，控制帧也满足最迟送达。
ADMIT_OK: dict[str, Any] = {
    "path": PATH_4,
    "bottleneck_index": 1,
    "frames": [
        {"id": "N1", "entry_tick": 1, "busy_ticks": 3},
        {"id": "N2", "entry_tick": 2, "busy_ticks": 2},
        {"id": "N3", "entry_tick": 4, "busy_ticks": 1},
        {"id": "N4", "entry_tick": 6, "busy_ticks": 1},
    ],
    "horizon": 10,
    "min_delivered": 3,
    "max_resumes": 2,
}

# 与上面同一场景配套的控制帧申请（在第 2 拍末申请 -> 第 3 拍进入）。
ADMIT_OK_APPLY: dict[str, Any] = {"busy_ticks": 1, "latest_delivery": 5}

# 2) 控制帧被拒绝：占线 5 拍把普通帧挤压到期限后，最低送达数守不住。
#    拒绝时保留原安排与当前拍（基准排程不受影响）。
REJECT_BUSY: dict[str, Any] = {
    "path": PATH_4,
    "bottleneck_index": 1,
    "frames": [
        {"id": "N1", "entry_tick": 1, "busy_ticks": 3},
        {"id": "N2", "entry_tick": 2, "busy_ticks": 2},
        {"id": "N3", "entry_tick": 4, "busy_ticks": 2},
    ],
    "horizon": 10,
    "min_delivered": 3,
    "max_resumes": 2,
}
REJECT_BUSY_APPLY: dict[str, Any] = {"busy_ticks": 5, "latest_delivery": 12}

# 3) 续发上限为 0：任何暂停都无法续发，控制帧会让被打断的普通帧卡住，故拒绝。
RESUME_ZERO: dict[str, Any] = {
    "path": PATH_4,
    "bottleneck_index": 1,
    "frames": [
        {"id": "N1", "entry_tick": 1, "busy_ticks": 4},
        {"id": "N2", "entry_tick": 2, "busy_ticks": 2},
    ],
    "horizon": 9,
    "min_delivered": 2,
    "max_resumes": 0,
}
RESUME_ZERO_APPLY: dict[str, Any] = {"busy_ticks": 2, "latest_delivery": 8}

# 4) 瓶颈是最后一段链路（B->E，下标 2）：送达拍 = 最后占线拍 + 1。
LAST_LINK: dict[str, Any] = {
    "path": PATH_4,
    "bottleneck_index": 2,
    "frames": [
        {"id": "N1", "entry_tick": 1, "busy_ticks": 2},
        {"id": "N2", "entry_tick": 3, "busy_ticks": 2},
    ],
    "horizon": 8,
    "min_delivered": 2,
    "max_resumes": 1,
}
LAST_LINK_APPLY: dict[str, Any] = {"busy_ticks": 1, "latest_delivery": 5}

# 5) 初始承诺无法兑现：基准排程在期限内送不满最低数量 -> 不建场（422）。
BASELINE_INFEASIBLE: dict[str, Any] = {
    "path": PATH_4,
    "bottleneck_index": 1,
    "frames": [
        {"id": "N1", "entry_tick": 1, "busy_ticks": 6},
        {"id": "N2", "entry_tick": 2, "busy_ticks": 5},
        {"id": "N3", "entry_tick": 3, "busy_ticks": 4},
    ],
    "horizon": 8,
    "min_delivered": 3,
    "max_resumes": 2,
}

DRILL_EXAMPLES: dict[str, dict[str, Any]] = {
    "可接纳_控制帧打断后续发": {
        "summary": "建场成功·控制帧可接纳（推荐先试）",
        "description": "瓶颈 A->B；第 2 拍用配套申请试算，控制帧连占 1 拍、N1 续发 1 次，两类送达都守住。",
        "value": ADMIT_OK,
    },
    "拒绝_占线过长挤掉普通帧": {
        "summary": "建场成功·控制帧被拒绝（保留原安排）",
        "description": "控制帧连占 5 拍后期限内普通帧送达数不足，拒绝且基准排程不变。",
        "value": REJECT_BUSY,
    },
    "拒绝_续发上限为0": {
        "summary": "建场成功·续发上限 0，控制帧不可接纳",
        "value": RESUME_ZERO,
    },
    "瓶颈为最后一段链路": {
        "summary": "建场成功·送达偏移为 1 拍的边界场景",
        "value": LAST_LINK,
    },
    "初始承诺失败_不建场": {
        "summary": "不建场·基准排程送不满最低送达数（422）",
        "value": BASELINE_INFEASIBLE,
    },
}

APPLY_EXAMPLES: dict[str, dict[str, Any]] = {
    "可接纳申请_连占1拍_最迟5": {"summary": "配套 ADMIT_OK：连占 1 拍、最迟第 5 拍送达",
                              "value": ADMIT_OK_APPLY},
    "拒绝申请_连占5拍": {"summary": "配套 REJECT_BUSY：连占 5 拍", "value": REJECT_BUSY_APPLY},
    "续发0场景申请": {"summary": "配套 RESUME_ZERO", "value": RESUME_ZERO_APPLY},
    "末链路场景申请": {"summary": "配套 LAST_LINK", "value": LAST_LINK_APPLY},
}

ALL_FIXTURES: dict[str, Any] = {
    "admit_ok": ADMIT_OK,
    "admit_ok_apply": ADMIT_OK_APPLY,
    "reject_busy": REJECT_BUSY,
    "reject_busy_apply": REJECT_BUSY_APPLY,
    "resume_zero": RESUME_ZERO,
    "resume_zero_apply": RESUME_ZERO_APPLY,
    "last_link": LAST_LINK,
    "last_link_apply": LAST_LINK_APPLY,
    "baseline_infeasible": BASELINE_INFEASIBLE,
}
