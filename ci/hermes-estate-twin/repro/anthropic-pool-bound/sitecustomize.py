"""Redirect api.anthropic.com etc to twin mock via getaddrinfo."""
import socket, os
_orig = socket.getaddrinfo
TARGETS = {"api.anthropic.com","platform.claude.com","console.anthropic.com"}
MOCK_HOST = os.environ.get("MOCK_HOST","127.0.0.1")
MOCK_PORT = int(os.environ.get("MOCK_PORT","8443"))
def _shim(host, port, family=0, type=0, proto=0, flags=0):
    if host in TARGETS:
        return _orig(MOCK_HOST, MOCK_PORT, family, type, proto, flags)
    return _orig(host, port, family, type, proto, flags)
socket.getaddrinfo = _shim
