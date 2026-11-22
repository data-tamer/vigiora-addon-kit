# Changelog

## 0.1.0 (2026-11-22)

First version.

- `Client`: enrol with an enrolment key, token kept in the data folder, `whoami`, assignments, settings, per-camera settings, stream config, events, metrics, heartbeat, retries with backoff, clean stop. Standard library only. Works with Vigiora Server 1.7.0 as it is.
- `Client.events()`: `addon.assignment_changed` and `addon.config_updated` by polling. The server-sent stream is planned and not available.
- `vigiora_addon.testing`: `FakeVigiora` and pytest fixtures.
- `vigiora-addon` command: `validate`, `run-fake`, `new`.
- `vigiora_addon.validate`: a port of the cloud's add-on checks, mirroring `vigiora-cloud` at `baff61c0`, with a parity test over 384 recorded cases.
