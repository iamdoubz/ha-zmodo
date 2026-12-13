"""Local HTTP relays for Zmodo media.

The platform API authenticates with a Bearer header, which neither ffmpeg
(via a camera's stream_source) nor the HA frontend can send. These views sit
in between:

* ``/api/zmodo/live/<entry_id>/<serial>`` — live stream, decrypted to MPEG-TS.
* ``/api/zmodo/alert/<entry_id>/<alert_id>/<image|clip>`` — alert still
  (proxied), or the clip converted to a cached, seekable MP4.

Access is allowed for authenticated HA requests (e.g. a companion-app
notification using the relative path) or with the per-run secret key used
by loopback consumers such as ffmpeg.
"""
from __future__ import annotations

import asyncio
import contextlib
import hmac
import logging
import secrets
import tempfile
from pathlib import Path
from urllib.parse import quote

from aiohttp import web
from homeassistant.components.ffmpeg import get_ffmpeg_manager
from homeassistant.components.http import KEY_AUTHENTICATED, HomeAssistantView
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util import dt as dt_util

from .const import CONF_LOCAL_STREAMS, DOMAIN, OPT_LOCAL_HOST
from .local_stream import OP_START_HD, OP_START_SD_SUB
from .platform_api import ZmodoPlatformError, alert_media_path
from .stream import LiveHub, clip_to_ts

QUALITIES = ("sd", "hd")

_LOGGER = logging.getLogger(__name__)

RELAY_KEY = f"{DOMAIN}_relay_key"
RELAY_REGISTERED = f"{DOMAIN}_relay_registered"
HUBS = f"{DOMAIN}_live_hubs"
CLIP_MAX_BYTES = 24 * 1024 * 1024  # the web client's limit
CLIP_CACHE_KEEP = 20               # converted clips kept on disk
# ponytail: one clip conversion at a time; clips are ~0.5 MB and rare.
_CLIP_LOCK = asyncio.Lock()
_PASS_HEADERS = ("Content-Type", "Content-Length", "Content-Range", "Accept-Ranges",
                 "Last-Modified", "ETag")


def _relay_key(hass: HomeAssistant) -> str:
    """Per-run secret that authorises loopback relay URLs."""
    if RELAY_KEY not in hass.data:
        hass.data[RELAY_KEY] = secrets.token_urlsafe(32)
    return hass.data[RELAY_KEY]


def async_register_relay(hass: HomeAssistant) -> None:
    """Register the relay views once per HA run."""
    if hass.data.get(RELAY_REGISTERED):
        return
    hass.http.register_view(ZmodoLiveRelayView(hass))
    hass.http.register_view(ZmodoAlertMediaView(hass))
    hass.data[RELAY_REGISTERED] = True


def get_live_hub(
    hass: HomeAssistant, coordinator, serial: str, aes_key: str, quality: str = "sd",
    channel: int = 0,
) -> LiveHub:
    """Return the shared live hub for one camera+quality (one session per viewer set).

    SD streams the 480p substream, HD the 1080p mainstream: over the LAN when a
    local host is set (cloud fallback), else from the cloud. Both can run at once.
    """
    hubs: dict[tuple[str, str, str, int], LiveHub] = hass.data.setdefault(HUBS, {})
    key = (coordinator.entry_id, serial, quality, channel)
    hub = hubs.get(key)
    if hub is None:
        local_host = local_host_for(hass, coordinator.entry_id, serial)
        hd = quality == "hd"
        hub = LiveHub(
            async_get_clientsession(hass),
            coordinator.platform,
            serial,
            aes_key,
            create_task=lambda coro: hass.async_create_background_task(
                coro, f"zmodo live {serial} {quality}"
            ),
            local_clock=_local_seconds,
            local_host=local_host,
            local_op=OP_START_HD if hd else OP_START_SD_SUB,
            quality=quality,
            channel=channel,
        )
        hubs[key] = hub
    return hub


def local_host_for(hass: HomeAssistant, entry_id: str, serial: str) -> str | None:
    """Return the configured direct-LAN host for a camera, or None."""
    entry = hass.config_entries.async_get_entry(entry_id)
    cfg = (entry.options.get(CONF_LOCAL_STREAMS, {}) if entry else {}).get(serial) or {}
    return (cfg.get(OPT_LOCAL_HOST) or "").strip() or None


def _local_seconds() -> float:
    now = dt_util.now()
    return now.hour * 3600 + now.minute * 60 + now.second + now.microsecond / 1e6


def find_live_hub(
    hass: HomeAssistant, entry_id: str, serial: str, quality: str = "sd",
    channel: int = 0,
) -> LiveHub | None:
    """Return the camera's hub for a quality if one exists (no side effects)."""
    return hass.data.get(HUBS, {}).get((entry_id, serial, quality, channel))


async def async_stop_live_hubs(hass: HomeAssistant, entry_id: str) -> None:
    """Stop every live hub of a config entry (ends their Zmodo sessions)."""
    hubs: dict[tuple[str, str, str], LiveHub] = hass.data.get(HUBS, {})
    for key in [k for k in hubs if k[0] == entry_id]:
        await hubs.pop(key).async_stop()


def _loopback_base(hass: HomeAssistant) -> str:
    api = hass.config.api
    scheme = "https" if api and api.use_ssl else "http"
    port = api.port if api else 8123
    return f"{scheme}://127.0.0.1:{port}"


def relay_url(
    hass: HomeAssistant, entry_id: str, serial: str, quality: str = "sd",
    channel: int = 0,
) -> str:
    """Loopback URL of a camera's live relay (for ffmpeg/PyAV)."""
    return (
        f"{_loopback_base(hass)}/api/zmodo/live/{entry_id}/"
        f"{quote(serial, safe='')}/{quality}/{channel}?key={_relay_key(hass)}"
    )


def alert_media_relay_path(entry_id: str, alert_id: str, kind: str) -> str:
    """Relative, HA-authenticated path to an alert's image or clip."""
    return f"/api/zmodo/alert/{entry_id}/{quote(alert_id, safe='')}/{kind}"


def alert_media_loopback_url(
    hass: HomeAssistant, entry_id: str, alert_id: str, kind: str
) -> str:
    """Loopback URL of an alert's image or clip (for ffmpeg/PyAV)."""
    return (
        f"{_loopback_base(hass)}{alert_media_relay_path(entry_id, alert_id, kind)}"
        f"?key={_relay_key(hass)}"
    )


def _allowed(hass: HomeAssistant, request: web.Request) -> bool:
    if request.get(KEY_AUTHENTICATED):
        return True
    return hmac.compare_digest(request.query.get("key", ""), _relay_key(hass))


class ZmodoLiveRelayView(HomeAssistantView):
    """Serve a camera's live stream as MPEG-TS over HTTP."""

    url = "/api/zmodo/live/{entry_id}/{serial}/{quality}/{channel}"
    name = "api:zmodo:live"
    requires_auth = False  # checked in _allowed()

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass

    async def get(
        self, request: web.Request, entry_id: str, serial: str, quality: str,
        channel: str = "0",
    ) -> web.StreamResponse:
        if not _allowed(self.hass, request):
            return web.Response(status=401)
        if quality not in QUALITIES:
            return web.Response(status=404)

        coordinator = self.hass.data.get(DOMAIN, {}).get(entry_id)
        if coordinator is None or not coordinator.data:
            return web.Response(status=404)
        device = coordinator.data["devices"].get(serial)
        if device is None:
            return web.Response(status=404)

        hub = get_live_hub(
            self.hass, coordinator, serial, device.get("aes_key", ""), quality,
            int(channel) if channel.isdigit() else 0,
        )
        stream = hub.stream()
        async with contextlib.aclosing(stream):
            # Wait for real video before answering, so a failed camera
            # session is a clean 503 rather than an empty/invalid stream.
            try:
                first = await anext(stream)
            except (StopAsyncIteration, asyncio.TimeoutError):
                return web.Response(status=503, text="Camera stream unavailable")

            response = web.StreamResponse(
                headers={"Content-Type": "video/mp2t", "Cache-Control": "no-store"}
            )
            await response.prepare(request)
            try:
                await response.write(first)
                async for chunk in stream:
                    await response.write(chunk)
            except (ConnectionResetError, asyncio.CancelledError):
                _LOGGER.debug("Relay client for %s disconnected", serial)
            except asyncio.TimeoutError:
                _LOGGER.debug("Zmodo live stream for %s stalled", serial)
            except Exception as err:  # noqa: BLE001
                _LOGGER.warning("Zmodo live relay for %s failed: %s", serial, err)
            return response


def _clip_keys(coordinator, alert_id: str) -> list[str]:
    """AES keys to try for a clip: the alerting camera's first, then the rest."""
    data = coordinator.data or {}
    devices = data.get("devices", {})
    owner = next(
        (serial for serial, alerts in data.get("platform_alerts", {}).items()
         if any(a.get("id") == alert_id for a in alerts)),
        None,
    )
    order = [owner] + [s for s in devices if s != owner]
    return [k for k in (devices.get(s, {}).get("aes_key") for s in order if s) if k]


def _prepare_clip_dir(path: Path) -> None:
    path.mkdir(exist_ok=True)
    clips = sorted(path.glob("*.mp4"), key=lambda f: f.stat().st_mtime, reverse=True)
    for old in clips[CLIP_CACHE_KEEP:]:
        old.unlink(missing_ok=True)


async def _clip_mp4(hass: HomeAssistant, coordinator, alert_id: str) -> Path:
    """Return a cached, playable MP4 of an alert clip (converting native clips)."""
    out = Path(tempfile.gettempdir()) / "zmodo_clips" / f"{alert_id}.mp4"
    async with _CLIP_LOCK:
        if await hass.async_add_executor_job(out.exists):
            return out
        chunks: list[bytes] = []
        size = 0
        async with coordinator.platform.open_media(alert_media_path(alert_id, "clip")) as resp:
            if resp.status >= 300:
                raise ZmodoPlatformError(f"download failed ({resp.status})")
            async for chunk in resp.content.iter_chunked(64 * 1024):
                size += len(chunk)
                if size > CLIP_MAX_BYTES:
                    raise ValueError("clip too large")
                chunks.append(chunk)
        data = b"".join(chunks)
        await hass.async_add_executor_job(_prepare_clip_dir, out.parent)

        if data[4:8] == b"ftyp":  # already a real MP4
            await hass.async_add_executor_job(out.write_bytes, data)
            return out

        ts = b""
        for key in _clip_keys(coordinator, alert_id):
            try:
                ts = await hass.async_add_executor_job(clip_to_ts, data, key)
            except ValueError:  # malformed key
                continue
            if ts:
                break
        if not ts:
            raise ValueError("no decodable keyframe (unknown camera key?)")

        part = out.with_suffix(".part")
        proc = await asyncio.create_subprocess_exec(
            get_ffmpeg_manager(hass).binary,
            "-y", "-loglevel", "error", "-f", "mpegts", "-i", "pipe:0",
            "-c", "copy", "-movflags", "+faststart", "-f", "mp4", str(part),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        _, err = await proc.communicate(ts)
        if proc.returncode:
            raise RuntimeError(f"ffmpeg remux failed: {err.decode(errors='replace')[-300:]}")
        await hass.async_add_executor_job(part.replace, out)
        return out


class ZmodoAlertMediaView(HomeAssistantView):
    """Proxy an alert's image or MP4 clip from the platform API."""

    url = "/api/zmodo/alert/{entry_id}/{alert_id}/{kind}"
    name = "api:zmodo:alert"
    requires_auth = False  # checked in _allowed()

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass

    async def head(self, request: web.Request, entry_id: str, alert_id: str, kind: str):
        return await self.get(request, entry_id, alert_id, kind)

    async def get(
        self, request: web.Request, entry_id: str, alert_id: str, kind: str
    ) -> web.StreamResponse:
        if not _allowed(self.hass, request):
            return web.Response(status=401)
        coordinator = self.hass.data.get(DOMAIN, {}).get(entry_id)
        if coordinator is None:
            return web.Response(status=404)
        try:
            path = alert_media_path(alert_id, kind)
        except ValueError:
            return web.Response(status=404)

        if kind == "clip":
            try:
                mp4 = await _clip_mp4(self.hass, coordinator, alert_id)
            except Exception as err:  # noqa: BLE001
                _LOGGER.warning("Zmodo alert %s clip failed: %s", alert_id, err)
                return web.Response(status=502)
            # FileResponse handles Range (seeking) and HEAD itself.
            return web.FileResponse(mp4, headers={"Cache-Control": "private, max-age=3600"})

        upstream_headers = {}
        if "Range" in request.headers:
            upstream_headers["Range"] = request.headers["Range"]

        response: web.StreamResponse | None = None
        try:
            async with coordinator.platform.open_media(path, upstream_headers) as upstream:
                if upstream.status >= 400:
                    return web.Response(status=upstream.status)
                response = web.StreamResponse(status=upstream.status)
                for name in _PASS_HEADERS:
                    if name in upstream.headers:
                        response.headers[name] = upstream.headers[name]
                response.headers["Cache-Control"] = "private, max-age=3600"
                await response.prepare(request)
                if request.method != "HEAD":
                    async for chunk in upstream.content.iter_chunked(64 * 1024):
                        await response.write(chunk)
        except (ConnectionResetError, asyncio.CancelledError):
            _LOGGER.debug("Alert media client for %s disconnected", alert_id)
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Zmodo alert %s %s failed: %s", alert_id, kind, err)
            if response is None:
                return web.Response(status=502)
        return response if response is not None else web.Response(status=502)
