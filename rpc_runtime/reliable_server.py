
import math
import select

from rpc_runtime.reactor_server import ReactorRPCServer
from rpc_runtime.protocol import MAX_REQUEST_BUDGET, RPCMethodError, encode_message
from rpc_runtime.server import add, multiply

from rpc_runtime.request_control import (
    RequestControl,
    RequestCancelledError,
    DeadlineExceededError
)


class ReliableRPCServer(ReactorRPCServer):

    def __init__(
        self,
        host="127.0.0.1",
        port=9004,
        max_workers=1,
        max_pending=16
    ):

        super().__init__(
            host=host,
            port=port,
            max_workers=max_workers,
            max_pending=max_pending
        )

        # fd -> (control, future)
        self.active_jobs = {}
        self.managed_methods = {}
        self.inline_methods = {}

    def register_managed(self, name, handler):
        """Register a worker handler accepting the request and its control."""
        self.managed_methods[name] = handler

    def register_inline(self, name, handler):
        """Register a nonblocking handler that can run with all workers busy."""
        self.inline_methods[name] = handler

    def send_error(self, fd, request, error, *, code=None):

        response = {
            "request_id": request.get("request_id"),
            "status": "error",
            "error": error
        }
        if code is not None:
            response["error_code"] = code
        self.send_response(fd, response)

    def send_response(self, fd, response):
        self.send_buffers[fd] = bytearray(
            encode_message(response)
        )

        self.epoll.modify(
            fd,
            select.EPOLLOUT
        )

    def process_request(self, fd, request):
        # 获取并验证服务端时间预算
        budget = request.get("budget_s", 30)

        if (
            isinstance(budget, bool)
            or not isinstance(budget, (int, float))
            or not 0 < budget <= MAX_REQUEST_BUDGET
        ):
            self.send_error(
                fd, request, "Invalid budget_s"
            )
            return

        method = request.get("method")
        if isinstance(method, str) and method in self.inline_methods:
            try:
                result = self.inline_methods[method](request)
            except RPCMethodError as exc:
                self.send_error(fd, request, str(exc), code=exc.code)
            else:
                self.send_response(fd, {
                    "request_id": request.get("request_id"),
                    "status": "success",
                    "result": result,
                })
            return
        if self.inflight >= self.max_pending:
            self.send_error(fd, request, "Server overloaded", code="SERVER_OVERLOADED")
            return

        conn = self.connections[fd]

        # 在进入线程池之前创建 Deadline
        # 排队时间也计入预算
        control = RequestControl.from_budget(budget)

        self.epoll.modify(
            fd,
            select.EPOLLRDHUP
        )

        future = self.executor.submit(
            self.execute_managed_request,
            request,
            control
        )

        self.inflight += 1

        self.active_jobs[fd] = (control, future)

        future.add_done_callback(
            lambda f: self.on_task_done(
                fd, conn, request, f
            )
        )

    def execute_managed_request(self, request, control):

        request_id = request.get("request_id")
        method = request.get("method")

        print(
            f"[Worker] START {request_id[:8] if isinstance(request_id, str) else request_id}",
            method,
            flush=True
        )

        try:

            # 防止排队期间已经过期的任务开始执行
            control.check()

            if isinstance(method, str) and method in self.managed_methods:
                result = self.managed_methods[method](request, control)
                response = {"request_id": request_id, "status": "success", "result": result}
            elif method == "simulate_inference":

                params = request.get("params", {})

                if not isinstance(params, dict):
                    raise ValueError("Invalid params")

                task_id = params.get("task_id")
                delay = float(params.get("delay", 2))

                if not math.isfinite(delay) or delay < 0:
                    raise ValueError("Invalid delay")

                # 支持协作式取消的模拟推理
                control.sleep(delay)

                result = {
                    "task_id": task_id,
                    "status": "completed",
                    "delay": delay
                }

                response = {
                    "request_id": request_id,
                    "status": "success",
                    "result": result
                }

            else:

                # 复用普通 RPC 方法
                response = self.dispatch(request)

            control.check()

            print(
                f"[Worker] FINISHED {method}",
                flush=True
            )

        except RequestCancelledError:

            print(
                f"[Worker] CANCELLED {method}",
                flush=True
            )

            response = {
                "request_id": request_id,
                "status": "error",
                "error": "REQUEST_CANCELLED"
            }

        except DeadlineExceededError:

            print(
                f"[Worker] DEADLINE_EXCEEDED {method}",
                flush=True
            )

            response = {
                "request_id": request_id,
                "status": "error",
                "error": "DEADLINE_EXCEEDED",
                "error_code": "DEADLINE_EXCEEDED",
            }

        except RPCMethodError as exc:
            response = {
                "request_id": request_id,
                "status": "error",
                "error": str(exc),
                "error_code": exc.code,
            }
        except Exception as e:

            response = {
                "request_id": request_id,
                "status": "error",
                "error": str(e)
            }

        return encode_message(response)

    def close_client(self, fd):

        job = self.active_jobs.pop(fd, None)

        if job is not None:

            control, future = job

            if not future.done():

                # 通知正在运行的任务退出
                control.cancel()

                # 尝试取消尚未开始执行的任务
                future.cancel()

        super().close_client(fd)


if __name__ == "__main__":

    server = ReliableRPCServer(
        max_workers=1,
        max_pending=16
    )

    server.register("add", add)
    server.register("multiply", multiply)

    server.serve_forever()
