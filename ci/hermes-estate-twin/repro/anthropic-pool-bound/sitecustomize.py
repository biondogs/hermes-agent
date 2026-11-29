"""Network-layer shim: redirect api.anthropic.com / platform.claude.com to mock via getaddrinfo.

Loaded automatically when PYTHONPATH includes the harness dir and --ct-dir is set.
Only socket.getaddrinfo is patched; no Hermes module is touched.
The receipt proves the shim loaded by checking socket.getaddrinfo.__module__.
"""
import os
import socket as _socket

_orig_getaddrinfo = _socket.getaddrinfo
TARGETS = {"api.anthropic.com", "platform.claude.com", "console.anthropic.com"}
MOCK_HOST = os.environ.get("MOCK_HOST", "127.0.0.1")
MOCK_PORT = int(os.environ.get("MOCK_PORT", "8443"))
_SHIM_MARKER = "anthropic-pool-bound-shim-v1"


def _shim_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
    if host in TARGETS:
        return _orig_getaddrinfo(MOCK_HOST, MOCK_PORT, family, type, proto, flags)
    return _orig_getaddrinfo(host, port, family, type, proto, flags)


_socket.getaddrinfo = _shim_getaddrinfo
# Marker so the receipt can prove the shim is active without importing this file
_socket._pool_bound_shim_loaded = _SHIM_MARKER  # type: ignore[attr-defined]
_socket._pool_bound_shim_targets = TARGETS  # type: ignore[attr-defined]
