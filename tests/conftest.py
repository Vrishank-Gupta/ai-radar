"""Guarantee tests never touch the network (loopback is allowed: asyncio uses it internally on Windows)."""

import socket

import pytest

_real_connect = socket.socket.connect


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def guarded_connect(self, address):
        host = address[0] if isinstance(address, tuple) else address
        if host in ("127.0.0.1", "::1", "localhost"):
            return _real_connect(self, address)
        raise RuntimeError(f"tests must not open network connections (tried {address})")

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
