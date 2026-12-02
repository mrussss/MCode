"""参考 My-Pi-Agent 实现的 Steering 与 Follow-up 先进先出队列。"""

from collections import deque
from copy import deepcopy
from threading import Event
from typing import Literal

from my_agent_llm.models import MessageContent

type QueueMode = Literal["all", "one-at-a-time"]


class MessageQueue:
    def __init__(
        self, steering_mode: QueueMode = "all", followup_mode: QueueMode = "one-at-a-time"
    ) -> None:
        if steering_mode not in ("all", "one-at-a-time") or followup_mode not in ("all", "one-at-a-time"):
            raise ValueError("Unknown message queue mode")
        self.steering_mode = steering_mode
        self.followup_mode = followup_mode
        self._steering: deque[MessageContent] = deque()
        self._followups: deque[MessageContent] = deque()
        self._closed = Event()

    @property
    def is_closed(self) -> bool:
        """返回入口是否已关闭，允许跨线程读取此信号。"""
        return self._closed.is_set()

    def add_steering(self, content: MessageContent) -> bool:
        if self.is_closed:
            return False
        self._steering.append(deepcopy(content))
        return True

    def add_followup(self, content: MessageContent) -> bool:
        if self.is_closed:
            return False
        self._followups.append(deepcopy(content))
        return True

    def close(self) -> None:
        """关闭本次运行的入队入口。"""
        self._closed.set()

    @staticmethod
    def _consume(queue: deque[MessageContent], mode: QueueMode) -> list[MessageContent]:
        count = len(queue) if mode == "all" else min(1, len(queue))
        return [queue.popleft() for _ in range(count)]

    def get_steering_messages(self) -> list[MessageContent]:
        return self._consume(self._steering, self.steering_mode)

    def get_followup_messages(self) -> list[MessageContent]:
        return self._consume(self._followups, self.followup_mode)

    def take_followups(self) -> list[MessageContent]:
        return self._consume(self._followups, "all")

    def clear(self) -> None:
        self._steering.clear()
        self._followups.clear()
