"""Client of the job server: used by ``kerf server ...`` and by tests."""

from __future__ import annotations

import json
import os
import socket
from pathlib import Path
from types import TracebackType
from typing import Any, Final

from kerf.app.context import AppContext
from kerf.core.errors import KerfError
from kerf.server import protocol
from kerf.server.protocol import LineReader, encode, exception_for
from kerf.server.server import SOCKET_NAME, TOKEN_NAME, runtime_dir

ENV_TOKEN: Final = "KERF_SERVER_TOKEN"  # noqa: S105 - an env var name, not a secret
DEFAULT_TIMEOUT_S: Final = 150.0


class ServerClient:
    """One connection; ``call`` returns the result of a request or raises the mapped error."""

    def __init__(self, sock: socket.socket, timeout: float = DEFAULT_TIMEOUT_S) -> None:
        self.sock = sock
        self.sock.settimeout(timeout)
        self._reader = LineReader(sock, protocol.MAX_LINE)
        self._next = 0

    @classmethod
    def unix(cls, path: Path, timeout: float = DEFAULT_TIMEOUT_S) -> ServerClient:
        if not hasattr(socket, "AF_UNIX"):
            raise KerfError("Unix sockets are not available on this platform; use --tcp")
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)  # type: ignore[attr-defined,unused-ignore]
        try:
            s.settimeout(5.0)
            s.connect(str(path))
        except (FileNotFoundError, ConnectionRefusedError) as exc:
            s.close()
            raise KerfError("the kerf server is not running (no server socket)") from exc
        except OSError:
            s.close()
            raise
        return cls(s, timeout)

    @classmethod
    def tcp(
        cls, host: str, port: int, token: str | None, timeout: float = DEFAULT_TIMEOUT_S
    ) -> ServerClient:
        try:
            s = socket.create_connection((host, port), timeout=5.0)
        except ConnectionRefusedError as exc:
            raise KerfError(f"the kerf server is not listening on port {port}") from exc
        client = cls(s, timeout)
        if token is not None:
            try:
                client.call("auth", token=token)
            except BaseException:
                client.close()
                raise
        return client

    def send_raw(self, data: bytes) -> None:
        self.sock.sendall(data)

    def read_reply(self) -> dict[str, Any]:
        line = self._reader.readline()
        if line is None:
            raise KerfError("the server closed the connection")
        reply = json.loads(line)
        if not isinstance(reply, dict):
            raise KerfError("malformed reply from the server")
        return reply

    def request(self, method: str, **params: Any) -> dict[str, Any]:
        """Send one request and return the raw reply object."""
        self._next += 1
        self.send_raw(encode({"id": self._next, "method": method, "params": params}))
        return self.read_reply()

    def call(self, method: str, **params: Any) -> Any:
        reply = self.request(method, **params)
        if reply.get("ok") is True:
            return reply.get("result")
        err = reply.get("error")
        err = err if isinstance(err, dict) else {}
        raise exception_for(err.get("code"), str(err.get("message", "request failed")))

    def close(self) -> None:
        self.sock.close()

    def __enter__(self) -> ServerClient:
        return self

    def __exit__(
        self,
        et: type[BaseException] | None,
        ev: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()


def read_token(path: Path) -> str:
    try:
        return path.read_text(encoding="ascii").strip()
    except OSError as exc:
        raise KerfError(f"cannot read the server token ({path.name}): {exc.strerror}") from exc


def connect(
    ctx: AppContext,
    *,
    tcp: bool = False,
    host: str = "127.0.0.1",
    port: int = protocol.DEFAULT_TCP_PORT,
    token_file: Path | None = None,
    timeout: float = DEFAULT_TIMEOUT_S,
) -> ServerClient:
    """The Unix socket by default; TCP (with the token) when asked or without AF_UNIX."""
    rt = runtime_dir(ctx)
    if not tcp and hasattr(socket, "AF_UNIX"):
        return ServerClient.unix(rt / SOCKET_NAME, timeout)
    token = os.environ.get(ENV_TOKEN) or read_token(token_file or rt / TOKEN_NAME)
    return ServerClient.tcp(host, port, token, timeout)
