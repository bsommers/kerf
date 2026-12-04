"""SEC-01: the suite cannot reach the network; loopback stays usable (plan §5.9)."""

import socket

import pytest

from tests.support.netguard import NetworkBlockedError


@pytest.mark.case("SEC-01")
@pytest.mark.parametrize(
    "addr",
    [("203.0.113.1", 80), ("2001:db8::1", 443), ("example.invalid", 80)],
)
def test_non_loopback_connect_blocked(addr: tuple[str, int]) -> None:
    with pytest.raises(NetworkBlockedError):
        socket.create_connection(addr, timeout=1)


@pytest.mark.case("SEC-01")
def test_connect_ex_also_blocked() -> None:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        with pytest.raises(NetworkBlockedError):
            s.connect_ex(("198.51.100.7", 80))
    finally:
        s.close()


@pytest.mark.case("SEC-01")
def test_loopback_allowed() -> None:
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    try:
        cli = socket.create_connection(srv.getsockname(), timeout=2)
        cli.close()
    finally:
        srv.close()
