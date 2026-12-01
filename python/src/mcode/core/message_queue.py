"""FIFO steering and follow-up queues, adapted from My-Pi-Agent."""

from collections import deque
from copy import deepcopy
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

    def add_steering(self, content: MessageContent) -> None:
        self._steering.append(deepcopy(content))

    def add_followup(self, content: MessageContent) -> None:
        self._followups.append(deepcopy(content))

    @staticmethod
    def _consume(queue: deque[MessageContent], mode: QueueMode) -> list[MessageContent]:
        count = len(queue) if mode == "all" else min(1, len(queue))
        return [queue.popleft() for _ in range(count)]

    def get_steering_messages(self) -> list[MessageContent]:
        return self._consume(self._steering, self.steering_mode)

    def get_followup_messages(self) -> list[MessageContent]:
        return self._consume(self._followups, self.followup_mode)

    def clear(self) -> None:
        self._steering.clear()
        self._followups.clear()
