"""SSE 线协议编码：第 9 类封闭帧 → ``text/event-stream`` 文本块。

帧格式（浏览器 EventSource / fetch-reader 通用）::

    event: <event-name>
    data: <单行 JSON>

    <空行>

``trace_step`` 的步骤状态与 ``done`` 的终态一一对应 FSM；任何异常都必须以
``error`` 帧收口，绝不让连接静默中断。
"""

from __future__ import annotations

from collections.abc import AsyncIterator

from contracts.events_and_sse import SseFrame


def encode_frame(frame: SseFrame) -> str:
    return f"event: {frame.event}\ndata: {frame.model_dump_json()}\n\n"


async def sse_stream(frames: AsyncIterator[SseFrame]) -> AsyncIterator[str]:
    async for frame in frames:
        yield encode_frame(frame)


__all__ = ["encode_frame", "sse_stream"]
