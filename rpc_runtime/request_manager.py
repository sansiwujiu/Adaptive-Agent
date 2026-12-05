
import asyncio
import time
import uuid

from enum import StrEnum
from dataclasses import dataclass

from rpc_runtime.async_client import AsyncRPCClient


class RequestStatus(StrEnum):

    IN_FLIGHT = "IN_FLIGHT"
    SUCCEEDED = "SUCCEEDED"
    TIMED_OUT = "TIMED_OUT"
    CANCELLED = "CANCELLED"
    FAILED = "FAILED"
    STALE = "STALE"


@dataclass(frozen=True)
class RequestContext:
    """请求发出时的任务上下文快照。"""

    task_id: str
    controller_epoch: int
    state_version: int


@dataclass
class RequestRecord:
    """记录单次远程请求的生命周期。"""

    request_id: str
    method: str
    context: RequestContext
    status: RequestStatus
    created_at: float

    finished_at: float | None = None
    error: str | None = None

    @property
    def elapsed(self):

        end = self.finished_at

        if end is None:
            end = time.monotonic()

        return end - self.created_at


class StaleResponseError(RuntimeError):
    """远程响应所依据的上下文已经失效。"""
    pass


class RequestManager:

    def __init__(
        self,
        client: AsyncRPCClient,
        get_context
    ):

        self.client = client

        # 获取当前任务上下文的函数
        self.get_context = get_context

        # request_id -> RequestRecord
        self.records = {}

    async def call(self, method, params=None, *, request_id=None, server_budget=None):
        if request_id is None:
            request_id = str(uuid.uuid4())

        # 保存请求发出时的上下文
        context = self.get_context()

        record = RequestRecord(
            request_id=request_id,
            method=method,
            context=context,
            status=RequestStatus.IN_FLIGHT,
            created_at=time.monotonic()
        )

        self.records[request_id] = record

        try:

            result = await self.client.call(
                method,
                params,
                request_id=request_id,
                server_budget=server_budget,
            )

        except TimeoutError:

            record.status = RequestStatus.TIMED_OUT
            record.error = "RPC deadline exceeded"
            raise

        except asyncio.CancelledError:

            record.status = RequestStatus.CANCELLED
            record.error = "Request cancelled"
            raise

        except Exception as e:

            record.status = RequestStatus.FAILED
            record.error = str(e)
            raise

        else:

            # 检查请求上下文是否仍然有效
            current_context = self.get_context()

            if current_context != context:

                record.status = RequestStatus.STALE

                record.error = (
                    "Request context has changed"
                )

                raise StaleResponseError(
                    record.error
                )

            record.status = RequestStatus.SUCCEEDED

            return result

        finally:

            record.finished_at = time.monotonic()

    def print_records(self):

        print("\n===== Request Records =====")

        for record in self.records.values():

            print(
                f"[{record.request_id[:8]}] "
                f"method={record.method}, "
                f"status={record.status.value}, "
                f"epoch={record.context.controller_epoch}, "
                f"version={record.context.state_version}, "
                f"elapsed={record.elapsed:.3f}s"
            )
