"""Standalone test for the user.zmodo.com client (zmodo.platform_api).

Runnable without Home Assistant:  ``python -I tests/test_platform_api.py``

A fake platform server checks: token refresh is tried before a new login (and
login is the fallback when refresh is rejected), live sessions send the relay
token and quality, and alert filters/pagination map to query params.
"""
from __future__ import annotations

import asyncio
import base64
import importlib.util
import json
import os
import time

import aiohttp
from aiohttp import web

SPEC = importlib.util.spec_from_file_location(
    "platform_api",
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                 "custom_components", "zmodo", "platform_api.py"),
)
platform_api = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(platform_api)


def _jwt(exp: float) -> str:
    body = base64.urlsafe_b64encode(json.dumps({"exp": exp}).encode()).decode().rstrip("=")
    return f"h.{body}.s"


async def main() -> None:
    calls: list[tuple[str, object]] = []
    refresh_ok = True

    async def login(req):
        calls.append(("login", await req.json()))
        # Already-expired token so the next ensure_token() must renew it.
        return web.json_response({"access_token": _jwt(time.time() - 1),
                                  "refresh_token": "r1",
                                  "access_server": {"token_id": "relay1", "client_id": "u1"}})

    async def refresh(req):
        calls.append(("refresh", await req.json()))
        if not refresh_ok:
            return web.json_response({"message": "expired"}, status=401)
        # No access_server: the client must keep the login's relay token.
        return web.json_response({"access_token": _jwt(time.time() + 3600)})

    async def live(req):
        calls.append(("live", await req.json()))
        return web.json_response({"session": "s", "playlist": "wss://x", "quality": "hd"}, status=201)

    async def alerts(req):
        calls.append(("alerts", dict(req.query)))
        return web.json_response([])

    app = web.Application()
    app.router.add_post("/api/platform/v1/auth/login", login)
    app.router.add_post("/api/platform/v1/auth/refresh", refresh)
    app.router.add_post("/api/gateway/sessions/live", live)
    app.router.add_get("/api/platform/v1/alerts", alerts)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]

    async with aiohttp.ClientSession() as s:
        api = platform_api.ZmodoPlatformApi(s, "a@b.c", "pw", f"http://127.0.0.1:{port}")
        await api.start_live_session("SER1", "hd")
        assert [c[0] for c in calls] == ["login", "refresh", "live"], calls
        assert calls[1][1] == {"refresh_token": "r1"}
        assert calls[2][1] == {"serial": "SER1", "relayToken": "relay1", "quality": "hd"}

        try:
            await api.start_live_session("SER1", "sd")
            raise AssertionError("bad quality accepted")
        except ValueError:
            pass

        await api.get_alerts(5, serial="SER1", before={"ts": "2026-12-01T00:00:00Z", "id": "a1"})
        assert calls[-1] == ("alerts", {"limit": "5", "serial": "SER1",
                                        "before": "2026-12-01T00:00:00Z", "before_id": "a1"})

        # Rejected refresh falls back to a full login.
        calls.clear()
        refresh_ok = False
        api._expires_at = 0
        await api.ensure_token()
        assert [c[0] for c in calls] == ["refresh", "login"], calls

    await runner.cleanup()
    print("ok")


if __name__ == "__main__":
    asyncio.run(main())
