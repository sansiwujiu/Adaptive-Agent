
import socket
import select
import struct
import json

from rpc_runtime.protocol import (
    HEADER_SIZE,
    MAX_MESSAGE_SIZE,
    encode_message
)

from rpc_runtime.server import (
    RPCServer,
    add,
    multiply
)


class EpollRPCServer(RPCServer):

    def __init__(
        self,
        host="127.0.0.1",
        port=9002
    ):
        super().__init__(host, port)

        # fd -> Socket
        self.connections = {}

        # fd -> 接收缓冲区
        self.recv_buffers = {}

        # fd -> 发送缓冲区
        self.send_buffers = {}

    def close_client(self, fd):

        conn = self.connections.pop(fd, None)

        if conn is None:
            return

        self.epoll.unregister(fd)

        self.recv_buffers.pop(fd, None)
        self.send_buffers.pop(fd, None)

        conn.close()

    def accept_client(self, server):

        try:
            conn, addr = server.accept()
        except BlockingIOError:
            return

        # 设置为非阻塞模式
        conn.setblocking(False)

        fd = conn.fileno()

        self.connections[fd] = conn
        self.recv_buffers[fd] = bytearray()

        # 注册可读事件
        self.epoll.register(
            fd,
            select.EPOLLIN
        )

        print(f"[Epoll] Connected: {addr}")

    def handle_read(self, fd):

        conn = self.connections[fd]

        try:
            data = conn.recv(65536)
        except BlockingIOError:
            return

        if not data:
            self.close_client(fd)
            return

        buffer = self.recv_buffers[fd]

        buffer.extend(data)

        # 消息头尚未接收完整
        if len(buffer) < HEADER_SIZE:
            return

        length = struct.unpack(
            "!I",
            buffer[:HEADER_SIZE]
        )[0]

        if not 0 < length <= MAX_MESSAGE_SIZE:
            raise ValueError("Invalid message length")

        frame_size = HEADER_SIZE + length

        # 消息体尚未接收完整
        if len(buffer) < frame_size:
            return

        # 第一版每个连接只处理一次请求
        if len(buffer) > frame_size:
            raise ValueError("Unexpected extra data")

        payload = bytes(
            buffer[HEADER_SIZE:frame_size]
        )

        request = json.loads(
            payload.decode("utf-8")
        )

        if not isinstance(request, dict):
            raise ValueError("Invalid request")

        buffer.clear()

        # 执行远程方法
        self.process_request(fd, request)

    def handle_write(self, fd):

        conn = self.connections[fd]
        buffer = self.send_buffers[fd]

        try:
            sent = conn.send(buffer)
        except BlockingIOError:
            return

        if sent == 0:
            self.close_client(fd)
            return

        # 删除已成功发送的部分
        del buffer[:sent]

        # 响应全部发送完成
        if not buffer:
            self.close_client(fd)

    def serve_forever(self):

        with socket.socket(
            socket.AF_INET,
            socket.SOCK_STREAM
        ) as server, select.epoll() as epoll:

            self.epoll = epoll

            server.setsockopt(
                socket.SOL_SOCKET,
                socket.SO_REUSEADDR,
                1
            )

            server.bind((self.host, self.port))
            server.listen(128)

            server.setblocking(False)

            server_fd = server.fileno()

            epoll.register(
                server_fd,
                select.EPOLLIN
            )

            self.register_extra_events()

            print(
                f"[EpollServer] Listening on "
                f"{self.host}:{server.getsockname()[1]}"
            )

            try:
                while True:

                    events = epoll.poll()

                    for fd, event in events:
                        if self.handle_extra_event(fd, event):
                          continue

                        if fd == server_fd:
                            self.accept_client(server)
                            continue

                        if fd not in self.connections:
                            continue

                        try:
                            if event & (
                                select.EPOLLERR |
                                select.EPOLLHUP |
                                select.EPOLLRDHUP
                            ):
                                self.close_client(fd)

                            elif event & select.EPOLLIN:
                                self.handle_read(fd)

                            elif event & select.EPOLLOUT:
                                self.handle_write(fd)

                        except (OSError, ValueError, TypeError) as e:
                            print(f"[Epoll] Error: {e}")
                            self.close_client(fd)

            except KeyboardInterrupt:
                print("\n[EpollServer] Stopped")

            finally:
                for fd in list(self.connections):
                    self.close_client(fd)
    def process_request(self, fd, request):

        response = self.dispatch(request)

        self.send_buffers[fd] = bytearray(
            encode_message(response)
        )

        self.epoll.modify(
            fd,
            select.EPOLLOUT
        )

    def register_extra_events(self):
        pass


    def handle_extra_event(self, fd, event):
        return False

if __name__ == "__main__":

    server = EpollRPCServer()

    server.register("add", add)
    server.register("multiply", multiply)

    server.serve_forever()
