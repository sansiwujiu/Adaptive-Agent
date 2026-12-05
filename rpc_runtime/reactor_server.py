
import socket
import select
import queue

from concurrent.futures import ThreadPoolExecutor

from rpc_runtime.epoll_server import EpollRPCServer

from rpc_runtime.protocol import encode_message

from rpc_runtime.server import (
    add,
    multiply,
    simulate_inference
)


class ReactorRPCServer(EpollRPCServer):

    def __init__(
        self,
        host="127.0.0.1",
        port=9003,
        max_workers=4,
        max_pending=16
    ):
        super().__init__(host, port)

        self.max_workers = max_workers

        # 最大未完成任务数量
        # 包括正在执行和排队等待的任务
        self.max_pending = max_pending

        self.inflight = 0

        # 工作线程向 Reactor 传递结果
        self.completed_queue = queue.SimpleQueue()

    def register_extra_events(self):

        # 将唤醒 Socket 注册到 epoll
        self.epoll.register(
            self.wakeup_read.fileno(),
            select.EPOLLIN
        )

    def execute_request(self, request):
        """在工作线程中执行远程方法。"""

        response = self.dispatch(request)

        return encode_message(response)

    def process_request(self, fd, request):
        """由 Reactor 提交任务，不等待执行结果。"""

        conn = self.connections[fd]

        # 限制待处理任务数量
        if self.inflight >= self.max_pending:

            response = {
                "request_id": request.get("request_id"),
                "status": "error",
                "error": "Server overloaded"
            }

            self.send_buffers[fd] = bytearray(
                encode_message(response)
            )

            self.epoll.modify(
                fd,
                select.EPOLLOUT
            )

            return

        self.inflight += 1

        # 等待计算期间只关注对端关闭事件
        self.epoll.modify(
            fd,
            select.EPOLLRDHUP
        )

        # 将任务提交至工作线程池
        future = self.executor.submit(
            self.execute_request,
            request
        )

        # 任务完成后触发回调
        future.add_done_callback(
            lambda f: self.on_task_done(
                fd, conn, request, f
            )
        )

    def on_task_done(self, fd, conn, request, future):
        """将计算结果放入队列，并唤醒 Reactor。"""

        try:
            frame = future.result()

        except Exception as e:

            frame = encode_message({
                "request_id": request.get("request_id"),
                "status": "error",
                "error": str(e)
            })

        self.completed_queue.put(
            (fd, conn, frame)
        )

        # 发送一个字节，通知 epoll 有结果到达
        try:
            self.wakeup_write.send(b"\x01")

        except BlockingIOError:
            # 缓冲区已有待处理的唤醒信号
            pass

    def handle_extra_event(self, fd, event):

        if fd != self.wakeup_read.fileno():
            return False

        # 清空唤醒信号
        while True:
            try:
                data = self.wakeup_read.recv(4096)

                if not data:
                    break

            except BlockingIOError:
                break

        # 处理所有已完成的任务
        while True:

            try:
                client_fd, conn, frame = (
                    self.completed_queue.get_nowait()
                )

            except queue.Empty:
                break

            self.inflight -= 1

            # 连接可能已经关闭，fd 也可能被复用
            if self.connections.get(client_fd) is not conn:
                continue

            self.send_buffers[client_fd] = bytearray(frame)

            try:
                self.epoll.modify(
                    client_fd,
                    select.EPOLLOUT
                )

            except OSError:
                self.close_client(client_fd)

        return True

    def serve_forever(self):

        # 建立用于线程间通知的 Socket 对
        self.wakeup_read, self.wakeup_write = (
            socket.socketpair()
        )

        with self.wakeup_read, self.wakeup_write:

            self.wakeup_read.setblocking(False)
            self.wakeup_write.setblocking(False)

            with ThreadPoolExecutor(
                max_workers=self.max_workers
            ) as executor:

                self.executor = executor

                print("[Reactor] Workers:",
                      self.max_workers)

                print("[Reactor] Max pending:",
                      self.max_pending)

                super().serve_forever()


if __name__ == "__main__":

    server = ReactorRPCServer(
        max_workers=4,
        max_pending=16
    )

    server.register("add", add)
    server.register("multiply", multiply)

    server.register(
        "simulate_inference",
        simulate_inference
    )

    server.serve_forever()
