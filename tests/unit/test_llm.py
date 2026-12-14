"""直接验证实际限流器，用模拟时钟代替一分钟的真实等待。"""

from unittest.mock import AsyncMock, Mock

import pytest

from kb_curator.services import llm


@pytest.mark.parametrize("limit", [0, 10])
async def test_within_limit(monkeypatch, limit):
    sleep = AsyncMock()
    monkeypatch.setattr(llm, "asyncio", Mock(sleep=sleep))
    limiter = llm.RateLimiter(rpm_limit=limit)
    for _ in range(5):
        await limiter.acquire()
    sleep.assert_not_awaited()


async def test_blocks_over_limit(monkeypatch):
    sleep = AsyncMock()
    monkeypatch.setattr(llm, "asyncio", Mock(sleep=sleep))
    monkeypatch.setattr(llm, "time", Mock(monotonic=Mock(side_effect=[0, 0, 10, 10, 20, 60.01])))
    limiter = llm.RateLimiter(rpm_limit=2)
    for _ in range(3):
        await limiter.acquire()
    sleep.assert_awaited_once_with(pytest.approx(40.01))
