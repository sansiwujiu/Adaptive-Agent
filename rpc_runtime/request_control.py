
import time
import threading

from dataclasses import dataclass, field


class RequestCancelledError(RuntimeError):
    pass


class DeadlineExceededError(RuntimeError):
    pass


@dataclass
class RequestControl:

    deadline: float

    cancel_event: threading.Event = field(
        default_factory=threading.Event
    )

    @classmethod
    def from_budget(cls, budget_s):

        return cls(
            deadline=time.monotonic() + budget_s
        )

    def remaining(self):
        """返回剩余时间预算。"""

        return max(
            0.0,
            self.deadline - time.monotonic()
        )

    def cancel(self):
        """设置取消信号。"""

        self.cancel_event.set()

    def check(self):
        """检查请求是否仍然允许执行。"""

        if self.cancel_event.is_set():
            raise RequestCancelledError(
                "REQUEST_CANCELLED"
            )

        if self.remaining() <= 0:
            raise DeadlineExceededError(
                "DEADLINE_EXCEEDED"
            )

    def sleep(self, seconds):
        """支持取消和超时的模拟等待。"""

        self.check()

        wait_time = min(
            seconds,
            self.remaining()
        )

        self.cancel_event.wait(wait_time)

        self.check()
