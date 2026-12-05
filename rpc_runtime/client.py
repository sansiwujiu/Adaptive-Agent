
import socket
import uuid

from rpc_runtime.protocol import (
    send_message,
    recv_message
)


class RPCClient:

    def __init__(
        self,
        host="127.0.0.1",
        port=9000,
        timeout=30
    ):
        self.host = host
        self.port = port
        self.timeout = timeout

    def call(self, method, params=None):
        """执行一次远程过程调用。"""

        # 1. 生成唯一请求 ID
        request_id = str(uuid.uuid4())

        # 2. 构造 RPC 请求
        request = {
            "request_id": request_id,
            "method": method,
            "params": params if params is not None else {}
        }

        # 3. 创建 TCP 连接
        with socket.create_connection(
            (self.host, self.port),
            timeout=self.timeout
        ) as sock:

            # 4. 发送 RPC 请求
            send_message(sock, request)

            # 5. 等待服务端响应
            response = recv_message(sock)

        # 6. 检查响应是否对应当前请求
        if response.get("request_id") != request_id:
            raise RuntimeError("Request ID mismatch")

        # 7. 检查远程调用是否成功
        if response.get("status") != "success":
            raise RuntimeError(
                response.get("error", "Unknown RPC error")
            )

        # 8. 返回远程函数执行结果
        return response["result"]


if __name__ == "__main__":

    client = RPCClient()

    result = client.call(
        "add",
        {"a": 10, "b": 20}
    )

    print("add result:", result)

    result = client.call(
        "multiply",
        {"a": 6, "b": 7}
    )

    print("multiply result:", result)
