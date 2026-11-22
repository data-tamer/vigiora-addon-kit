# Changelog

## 0.2.0 (2026-11-22)

The compose checks are now an allow-list, the same as the server's and the cloud's. An add-on that passed 0.1.0 may now be refused.

- `vigiora_addon.validate`: a service key, value form or mount source that is not allowed is refused. Allowed for everyone: `image`, `build`, `command`, `entrypoint`, `environment`, `restart`, `depends_on`, `healthcheck`, `volumes`, `tmpfs`, `ports`, `expose`, `networks`, `network_mode`, `user`, `working_dir`, `labels`, `stop_grace_period`, `stop_signal`, `init`, `read_only`, `mem_limit`, `mem_reservation`, `cpus`, `pids_limit`, `shm_size`, `ulimits`, `logging`, `platform`, `hostname`, `deploy` (with limits on their values). `gpus` and `runtime` need `hardware.gpu`. `privileged`, `cap_add`, `devices`, `security_opt`, `volumes_from`, `device_cgroup_rules` and absolute host paths need `run.privileged: true`. Never allowed: `env_file`, `extends`, `label_file`, `provider`, `post_start`, `pre_stop`, `develop`, `pid`, `ipc`, `userns_mode`, `cgroup`, `uts`, `cgroup_parent`, and every other key.
- Mounts: a folder of the repository is mounted read-only (`:ro`) unless it is `./data`; named volumes must be declared and may not set a driver; `/home`, `/root` and `/Users` and the sensitive system paths (and their parents) are refused, whatever the capitals; every Windows form is refused. Networks may only set `internal`; ports need a host port listed in `run.ports`; `logging.driver` is `json-file` or `local`; `network_mode` may only be `none`, `bridge`, `host` (with `run.network: host`) or a service of the file; top-level keys other than `services`, `volumes`, `networks` and `x-` are refused.
- A service with `build:` may not set `image:`: the server names the image it builds.
- `check_compose` takes an optional list of host paths that only a server knows. `sensitive_source` takes it too. `ComposeFacts` also reports `absolute_mounts` and `gpu`; `vigiora-addon validate` flags both to the reviewer.
- 155 shared cases (`tests/compose-cases.json`) pass in Go, TypeScript and Python. The parity corpus is recorded again against the cloud commit in `MIRRORS.md` (898 cases, all agree).
- The bundled template: state goes in `./data`, and the server address, the enrolment key mount and the service name are left to the server. The template pins this kit at `v0.2.0`.

## 0.1.0 (2026-11-22)

First version.

- `Client`: enrol with an enrolment key, token kept in the data folder, `whoami`, assignments, settings, per-camera settings, stream config, events, metrics, heartbeat, retries with backoff, clean stop. Standard library only. Works with Vigiora Server 1.7.0 as it is.
- `Client.events()`: `addon.assignment_changed` and `addon.config_updated` by polling. The server-sent stream is planned and not available.
- `vigiora_addon.testing`: `FakeVigiora` and pytest fixtures.
- `vigiora-addon` command: `validate`, `run-fake`, `new`.
- `vigiora_addon.validate`: a port of the cloud's add-on checks, mirroring `vigiora-cloud` at `baff61c0`, with a parity test over 384 recorded cases.
