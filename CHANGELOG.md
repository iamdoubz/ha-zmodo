# Changelog

All notable changes to this integration are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions are
`vYEAR.MONTH.PATCH`.

## [2026.12.1] - 2026-12-14

### Added

- **NVR multi-channel support.** Recorders now get one SD and one HD camera
  entity per channel, named `CH1 SD`, `CH1 HD` … `CHn HD`, over both the LAN
  and the cloud. The channel count comes from Zmodo's channels endpoint, then
  the device's `device_channel` field, then defaults to 1. Tested on an
  8-channel Zmodo NVR kit. Thanks @sapagurbanov-ops (#30).

### Upgrade notes

- Single-channel cameras are unchanged.
- On a recorder, the existing SD/HD entities become channel 1 (same unique ID,
  so history carries over) and are renamed `CH1 SD`/`CH1 HD`. Entities for
  channels 2 and up are new.

### Developer notes

- `channel` (0-based) is passed through `ZmodoCamera`, `relay.get_live_hub`/
  `find_live_hub`/`relay_url`, `LiveHub`, `local_stream.stream_local`, and
  `platform_api.start_live_session` (sent as `channel` only when non-zero).
  Live hubs are keyed by `(entry_id, serial, quality, channel)`.
- The relay URL is now `/api/zmodo/live/{entry_id}/{serial}/{quality}/{channel}`.

## [2026.12.0] - 2026-12-01

Changes since [2026.10.7](https://github.com/iamdoubz/ha-zmodo/releases/tag/v2026.10.7).

### Added

- **Sound in live view and alert clips.** The camera's microphone now plays in
  live view (cloud and direct-LAN) and in the Last Alert Clip camera, and the
  clip MP4s behind the video URL sensor include audio. The camera's G.711 audio is
  re-encoded to AAC, which plays over HLS and which go2rtc converts to Opus for
  WebRTC.
- **HD live view over the cloud.** Zmodo's cloud now serves HD, so every camera
  gets a `camera.<name>_hd` entity. Previously it appeared only when a LAN
  address was configured. Cameras with a LAN address still stream locally first
  and fall back to the cloud.
- **Cloud Plan and Channels sensors** (diagnostic, disabled by default). Cloud
  Plan shows the camera's cloud-recording plan status, with plan details as
  attributes. Channels shows the channel count, with each channel's name, online
  state and live-view access as attributes (useful for NVRs). Once enabled, each
  polls hourly. Disabled sensors make no API calls.
- **Direct-LAN audio (best-effort).** LAN streams now ask the camera to turn its
  microphone on. If a camera doesn't answer, the LAN stream stays video-only with
  no other effect.

### Fixed

- **Last Alert Clip would not play.** Zmodo serves alert clips labelled as MP4,
  but they are actually its own encrypted frame format, which Home Assistant
  could not open. Clips are now decrypted and converted to a real, seekable MP4.
  This also fixes the video URL used in notifications.
- Session tokens are now renewed with Zmodo's refresh endpoint instead of a full
  login each time, with a full login as the fallback.

### Changed

- The integration now identifies itself to Zmodo as app version 8.2.10 (was
  8.0.6 for login and 8.1.0 for PTZ) and device OS 27.2.1.
- `camera.<name>_sd` keeps its entity ID even though Zmodo now calls this stream
  "LD".
- The manifest declares the `security_safety.cameras` category.

### Upgrade notes

- After updating, you'll see a new `camera.<name>_hd` entity for each camera that
  didn't already have one. Existing entity IDs don't change.
- Audio needs PyAV, which Home Assistant ships with its `stream` integration. If
  PyAV can't be loaded, streams stay video-only instead of failing.
- Converted alert clips are cached as files in the system temp folder (newest 20
  kept).

### Developer notes

- New platform API calls in `platform_api.py`: `refresh()`,
  `get_device_plan()`, `get_device_channels()`, `get_alerts(serial=, before=)`,
  and `start_live_session(serial, quality="ld"|"hd")`. Live sessions now send
  `relayToken` from `access_server.token_id`. The module docstring documents the
  captured endpoints, including recordings/playback.
- `stream.py`: `parse_audio`/`parse_message`, an `AacEncoder` (PyAV), an
  optional AAC track in `TSMuxer` (audio is sent with the next video chunk, so
  the hub's buffers are unchanged), and `clip_to_ts` for alert clips. Audio
  frames are no longer misread as video, and the lag watchdog now uses only
  video timestamps.
- `relay.py`: the clip endpoint converts and caches MP4s and serves them with
  `FileResponse` (Range/HEAD).
- `local_stream.py`: `build_cmd_frame()` for the port-8000 command channel
  (magic `0x9F55FFFF`), `stream_local(request_audio=)`, and `01wb` audio frames
  in the LAN reader. The mic protocol was recovered from the camera firmware and
  hasn't been confirmed against hardware yet. See
  [`docs/PORTING_LOCAL_STREAM.md`](docs/PORTING_LOCAL_STREAM.md) for the protocol
  and two ways to confirm it.
- `tools/probe_local_stream.py` now counts audio frames per stream.
- Tests: new `tests/test_platform_api.py`; `test_ts_muxer.py` covers the clip
  round trip with an encrypted A-law tone; `test_local_stream.py` covers the
  mic-on frame and LAN audio. Audio checks run when PyAV is importable.
- CI: `actions/checkout` v4 → v7 (Node 24).

## [2026.10.7] - 2026-10-14

- Changed: the live stream relay now serves MPEG-TS instead of FLV, so go2rtc
  can play it over WebRTC (low-latency on the LAN) as well as HLS.

## [2026.10.6] - 2026-10-14

- Added: pan/tilt for PTZ-capable cameras, as up/down/left/right buttons over
  Zmodo's cloud command channel, with a configurable step (nudge) duration.
- Added: documentation for local streaming and a guide for porting it to other
  camera models.

## [2026.10.5] - 2026-10-14

- Added: separate HD and SD entities for cameras streamed over the LAN. LAN SD
  falls back to the cloud when the camera can't be reached locally.

## [2026.10.4] - 2026-10-13

- Added: optional direct-LAN streaming straight from the camera (port 8000),
  about 1 s of latency instead of about 30 s through the cloud. Set a camera's
  LAN address in the integration options.

## [2026.10.3beta] - 2026-10-13 (pre-release)

- Added: `viewers` and `zmodo_delay_seconds` camera attributes, for diagnosing
  how far the cloud stream lags the camera's own clock.

## [2026.10.2] - 2026-10-13

- Fixed: ending a live view now closes the session on Zmodo's server, so
  sessions no longer leak.
- Added: retries with backoff when Zmodo's backend is failing.

## [2026.10.1] - 2026-10-12

- Changed: reworked onto Zmodo's new user.zmodo.com platform (Oct 2026). The
  camera list, motion alerts and live video now come from the new API. Live
  video arrives over a WebSocket and is relayed locally by Home Assistant.

## [2026.10.0] - 2026-10-08

- Fixed: log in again automatically when Zmodo rejects the session token.

## [2026.8.0] - 2026-08-05

- Changed: updated the app client version, OS version and Zmodo app server
  hosts.
- Docs: "add to Home Assistant" and status badges in the README.

## [2026.5.0] - 2026-05-18

- Changed: identify as the newest official iOS client version; updated the OS
  version sent at login.

## [2026.4.22] - 2026-04-28

- Docs: README updates.

## [2026.4.21] - 2026-04-28

- Added: night vision mode and night vision sensitivity select entities (#9).

## [2026.4.20] - 2026-04-28

- Fixed: the microphone switch was inverted.

## [2026.4.19] - 2026-04-28

- Added: microphone on/off switch (#8).

## [2026.4.18] - 2026-04-28

- Added: volume slider and video frame rate select (10, 20 or 25 fps).

## [2026.4.16] - 2026-04-27

- Fixed: notification status is read correctly (#2).

## [2026.4.15] - 2026-04-27

- Docs: README lists the device image entity.

## [2026.4.14] - 2026-04-27

- Added: device image entity showing the camera's physical picture.

## [2026.4.13] - 2026-04-27

- Fixed: the alert video now has its own URL (#1).
- Changed: polling interval reduced from 60 to 5 seconds.

## [2026.4.12] - 2026-04-13

- Fixed: the notifications switch works without first reading the current
  notification state.

[2026.12.1]: https://github.com/iamdoubz/ha-zmodo/compare/v2026.12.0...v2026.12.1
[2026.12.0]: https://github.com/iamdoubz/ha-zmodo/compare/v2026.10.7...v2026.12.0
[2026.10.7]: https://github.com/iamdoubz/ha-zmodo/compare/v2026.10.6...v2026.10.7
[2026.10.6]: https://github.com/iamdoubz/ha-zmodo/compare/v2026.10.5...v2026.10.6
[2026.10.5]: https://github.com/iamdoubz/ha-zmodo/compare/v2026.10.4...v2026.10.5
[2026.10.4]: https://github.com/iamdoubz/ha-zmodo/compare/v2026.10.3beta...v2026.10.4
[2026.10.3beta]: https://github.com/iamdoubz/ha-zmodo/compare/v2026.10.2...v2026.10.3beta
[2026.10.2]: https://github.com/iamdoubz/ha-zmodo/compare/v2026.10.1...v2026.10.2
[2026.10.1]: https://github.com/iamdoubz/ha-zmodo/compare/v2026.10.0...v2026.10.1
[2026.10.0]: https://github.com/iamdoubz/ha-zmodo/compare/v2026.8.0...v2026.10.0
[2026.8.0]: https://github.com/iamdoubz/ha-zmodo/compare/v2026.5.0...v2026.8.0
[2026.5.0]: https://github.com/iamdoubz/ha-zmodo/compare/v2026.4.22...v2026.5.0
[2026.4.22]: https://github.com/iamdoubz/ha-zmodo/compare/v2026.4.21...v2026.4.22
[2026.4.21]: https://github.com/iamdoubz/ha-zmodo/compare/v2026.4.20...v2026.4.21
[2026.4.20]: https://github.com/iamdoubz/ha-zmodo/compare/v2026.4.19...v2026.4.20
[2026.4.19]: https://github.com/iamdoubz/ha-zmodo/compare/v2026.4.18...v2026.4.19
[2026.4.18]: https://github.com/iamdoubz/ha-zmodo/compare/v2026.4.16...v2026.4.18
[2026.4.16]: https://github.com/iamdoubz/ha-zmodo/compare/v2026.4.15...v2026.4.16
[2026.4.15]: https://github.com/iamdoubz/ha-zmodo/compare/v2026.4.14...v2026.4.15
[2026.4.14]: https://github.com/iamdoubz/ha-zmodo/compare/v2026.4.13...v2026.4.14
[2026.4.13]: https://github.com/iamdoubz/ha-zmodo/compare/v2026.4.12...v2026.4.13
[2026.4.12]: https://github.com/iamdoubz/ha-zmodo/compare/v2026.4.11...v2026.4.12
