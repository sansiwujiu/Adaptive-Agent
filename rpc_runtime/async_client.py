
import asyncio
import json
import struct
import uuid
from contextlib import suppress

from rpc_runtime.protocol import (
    HEADER_SIZE,
    MAX_MESSAGE_SIZE,
    RPCMethodError,
    encode_message
)


class AsyncRPCClient:

    def __init__(
        self,
        host="127.0.0.1",
        port=9003,
        timeout=30
    ):
        self.host = host
        self.port = port
        self.timeout = timeout

    async def call(
        self,
        method,
        params=None,
        *,
        request_id=None,
        server_budget=None
    ):
        if request_id is None:
            request_id = str(uuid.uuid4())
        request = {
            "request_id": request_id,
            "method": method,
            "params": params if params is not None else {},
            "budget_s": (
                self.timeout
                if server_budget is None
                else server_budget
            )
        }
        writer = None

        try:
            # 2. 为整个网络调用设置超时
            async with asyncio.timeout(self.timeout):

                # 3. 异步建立连接
                reader, writer = await asyncio.open_connection(
                    self.host,
                    self.port
                )

                # 4. 异步发送请求
                writer.write(encode_message(request))
                await writer.drain()

                # 5. 接收响应头
                header = await reader.readexactly(
                    HEADER_SIZE
                )

                length = struct.unpack("!I", header)[0]

                if not 0 < length <= MAX_MESSAGE_SIZE:
                    raise ValueError("Invalid message length")

                # 6. 接收响应体
                payload = await reader.readexactly(length)

                response = json.loads(
                    payload.decode("utf-8")
                )

                # 7. 验证响应
                if not isinstance(response, dict):
                    raise ValueError("Invalid RPC response")

                if response.get("request_id") != request_id:
                    raise RuntimeError("Request ID mismatch")

                if response.get("status") != "success":
                    error_code = response.get("error_code")
                    if isinstance(error_code, str):
                        raise RPCMethodError(error_code, str(response.get("error", "RPC error")))
                    raise RuntimeError(
                        response.get(
                            "error",
                            "Unknown RPC error"
                        )
                    )

                return response["result"]

        finally:
            # 8. 释放连接
            if writer is not None:
                writer.close()
                with suppress(OSError):
                    await writer.wait_closed()
