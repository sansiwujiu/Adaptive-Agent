import json
import struct
import socket

# 消息头长度：4 字节
HEADER_SIZE = 4

# 限制单条消息大小：16 MiB
MAX_MESSAGE_SIZE = 16 * 1024 * 1024
MAX_REQUEST_BUDGET = 120


class RPCMethodError(RuntimeError):
    """A structured error returned by a registered RPC method."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def encode_message(message: dict) -> bytes:
    """将字典编码为完整的 RPC 消息帧。"""

    payload = json.dumps(
        message,
        ensure_ascii=False
    ).encode("utf-8")

    if len(payload) > MAX_MESSAGE_SIZE:
        raise ValueError("Message too large")

    header = struct.pack("!I", len(payload))

    return header + payload


def recv_exact(sock: socket.socket, size: int) -> bytes:
    """从 TCP Socket 中读取指定长度的数据。"""

    buffer = bytearray()

    while len(buffer) < size:
        chunk = sock.recv(size - len(buffer))

        if not chunk:
            raise ConnectionError("Connection closed")

        buffer.extend(chunk)

    return bytes(buffer)


def recv_message(sock: socket.socket) -> dict:
    """接收并解析一条完整的 RPC 消息。"""

    header = recv_exact(sock, HEADER_SIZE)

    length = struct.unpack("!I", header)[0]

    if length == 0 or length > MAX_MESSAGE_SIZE:
        raise ValueError("Invalid message length")

    payload = recv_exact(sock, length)

    message = json.loads(payload.decode("utf-8"))

    if not isinstance(message, dict):
        raise ValueError("Invalid RPC message")

    return message


def send_message(sock: socket.socket, message: dict):
    """向 Socket 发送一条完整的 RPC 消息。"""

    sock.sendall(encode_message(message))
