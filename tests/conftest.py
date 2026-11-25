"""测试隔离：每个用例前清空内存会话存储，避免全局单例串扰。"""

from __future__ import annotations

import pytest

from app.control.sessions import store as control_store
from app.sessions import store as prefix_store


@pytest.fixture(autouse=True)
def _clear_stores():
    control_store._sessions.clear()
    prefix_store._sessions.clear()
    yield
    control_store._sessions.clear()
    prefix_store._sessions.clear()
