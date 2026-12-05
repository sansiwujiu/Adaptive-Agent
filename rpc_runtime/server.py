import time
import socket

from rpc_runtime.protocol import (
    recv_message,
    send_message
)


class RPCServer:

    def __init__(self, host="127.0.0.1", port=9000):
        self.host = host
        self.port = port
        self.methods = {}

    def register(self, name, func):
        """注册可供远程调用的方法。"""
        self.methods[name] = func

    def dispatch(self, request):
        """解析请求并执行对应的远程方法。"""

        request_id = request.get("request_id")
        method = request.get("method")
        params = request.get("params", {})

        try:
            if method not in self.methods:
                raise ValueError(f"Unknown method: {method}")

            if not isinstance(params, dict):
                raise ValueError("Invalid params")

            func = self.methods[method]
            result = func(**params)

            return {
                "request_id": request_id,
                "status": "success",
                "result": result
            }

        except Exception as e:
            return {
                "request_id": request_id,
                "status": "error",
                "error": str(e)
            }

    def handle_client(self, conn, addr):
        """处理客户端连接。"""

        print(f"[Server] Client connected: {addr}")

        with conn:
            conn.settimeout(30)

            try:
                request = recv_message(conn)

                print(f"[Server] Request: {request}")

                response = self.dispatch(request)

                send_message(conn, response)

                print(f"[Server] Response: {response}")

            except (OSError, ValueError) as e:
                print(f"[Server] Error: {e}")

        print("[Server] Client disconnected")

    def serve_forever(self):
        """启动 RPC 服务端。"""

        with socket.socket(
            socket.AF_INET,
            socket.SOCK_STREAM
        ) as server:

            server.setsockopt(
                socket.SOL_SOCKET,
                socket.SO_REUSEADDR,
                1
            )

            server.bind((self.host, self.port))
            server.listen(128)

            print(
                f"[Server] Listening on "
                f"{self.host}:{self.port}"
            )

            while True:
                conn, addr = server.accept()
                self.handle_client(conn, addr)


# 测试用远程函数
def add(a, b):
    return a + b


def multiply(a, b):
    return a * b

def simulate_inference(task_id, delay=2):
    """模拟具有等待时间的远程推理服务。"""

    time.sleep(delay)

    return {
        "task_id": task_id,
        "status": "completed",
        "delay": delay
    }

if __name__ == "__main__":

    server = RPCServer()

    server.register("add", add)
    server.register("multiply", multiply)

    # 新增模拟推理服务
    server.register(
        "simulate_inference",
        simulate_inference
    )

    server.serve_forever()