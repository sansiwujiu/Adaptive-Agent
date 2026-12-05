
import socket

from concurrent.futures import ThreadPoolExecutor

from rpc_runtime.server import (
    RPCServer,
    add,
    multiply,
    simulate_inference
)


class ThreadedRPCServer(RPCServer):

    def __init__(
        self,
        host="127.0.0.1",
        port=9001,
        max_workers=4
    ):
        super().__init__(host, port)

        self.max_workers = max_workers

    def serve_forever(self):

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
                f"[ThreadedServer] Listening on "
                f"{self.host}:{self.port}"
            )

            print(
                f"[ThreadedServer] Workers: "
                f"{self.max_workers}"
            )

            with ThreadPoolExecutor(
                max_workers=self.max_workers
            ) as executor:

                while True:

                    conn, addr = server.accept()

                    executor.submit(
                        self.handle_client,
                        conn,
                        addr
                    )


if __name__ == "__main__":

    server = ThreadedRPCServer(
        max_workers=4
    )

    server.register("add", add)
    server.register("multiply", multiply)
    server.register(
        "simulate_inference",
        simulate_inference
    )

    server.serve_forever()
