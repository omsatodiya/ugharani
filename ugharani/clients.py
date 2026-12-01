"""One HTTP client per service, kept open, so a call's turns reuse its connections.

A new client per request pays DNS, TCP and a TLS handshake every turn (~0.1-0.3 s to Gemini or
Timbre); a kept-alive connection doesn't. One set per event loop (tests run many loops).
"""

import asyncio

import httpx

_clients: dict[tuple[asyncio.AbstractEventLoop, str], httpx.AsyncClient] = {}


def shared(name: str) -> httpx.AsyncClient:
    """The kept-open client for `name` ("gemini", "timbre"). Each request sets its own timeout."""
    loop = asyncio.get_running_loop()
    if (loop, name) not in _clients:
        for key in [k for k in _clients if k[0] is not loop and k[0].is_closed()]:
            del _clients[key]  # (an old test loop is gone)
        _clients[(loop, name)] = httpx.AsyncClient(timeout=30)
    return _clients[(loop, name)]


async def close_all() -> None:
    """Close this loop's clients (the app shutting down)."""
    loop = asyncio.get_running_loop()
    for key in [k for k in _clients if k[0] is loop]:
        await _clients.pop(key).aclose()
