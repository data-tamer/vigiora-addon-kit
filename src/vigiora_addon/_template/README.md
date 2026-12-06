# Hello Add-on

A small, complete Vigiora add-on. Copy it, rename it, and put your own logic in `src/`.

It enrols with a Vigiora server, logs the cameras an admin assigned to it, and posts one harmless `hello` result per camera every 30 seconds. It reacts at once when the assigned cameras or its settings change. It is about 80 lines (`src/hello_addon/__main__.py`) and is built on the [Vigiora Add-on Kit](https://github.com/data-tamer/vigiora-addon-kit).

The text you are reading is the long description the Vigiora Community shows on your add-on's page. Replace it with yours. `docs/how-to.md` is the set-up guide.

![Placeholder screenshot](images/screenshot-1.png)

## What is in this repository

| Path | What it is |
|---|---|
| `vigiora-addon.yaml` | The manifest: name, version, hardware, permissions, how it runs. Commented. |
| `compose.yaml` | How Vigiora runs it. Checked against the manifest and the compose rules. |
| `Dockerfile` | Built on the server from this repository (`run.source: build`). |
| `src/hello_addon/__main__.py` | The add-on. |
| `tests/` | Tests that run the add-on against the kit's fake Vigiora server. |
| `docs/how-to.md` | Set-up and use guide (required). |
| `images/icon.png` | 256 x 256 icon (required). Drawn by `tools/make_images.py`. |
| `images/screenshot-1.png` | A placeholder screenshot. Replace it. |
| `compose.local.yaml` | For trying it with Docker on your own machine: it adds by hand what the server adds. The server and the cloud do not read it. |
| `LICENSE` | Apache-2.0. Pick your own licence and change `licence:` in the manifest to match. |

## Make it yours

1. Pick an id. Run `vigiora-addon new my-addon` to get a copy with the names changed, or change them by hand: `id` and `name` in the manifest, `ADDON_ID` in `__main__.py` (the name the add-on uses when the server has not set one, for example in a local run), the service name in `compose.yaml` and `compose.local.yaml`, the package folder under `src/`.
2. Write your logic in `Hello.handle` and `Hello.say_hello`.
3. Ask only for the permissions you use (`permissions.scopes`).
4. Replace the icon, the screenshot, this README and the how-to.

## Say what it is doing

Vigiora measures what your add-on uses (processor, memory, graphics memory, disk) and shows it on its card. Your
add-on says what it is doing: `Hello.status()` in `src/hello_addon/__main__.py` goes with every heartbeat as
`extra.status` (state, cameras, things a second, per camera; also `queue` and `model` if you have them). Keep the
fields and limits of the kit's docs/protocol.md, "The status report" (at most 4 KB); with kit versions that have it,
`client.status(...)` and `vigiora_addon.status.RateMeter` do it for you. Never put resource numbers there.

## Test it locally

You need Python 3.10 or newer. The kit is not on a package index yet, so install it from a checkout first.

```sh
git clone https://github.com/data-tamer/vigiora-addon-kit ../vigiora-addon-kit   # or use your own checkout
python3 -m venv .venv && . .venv/bin/activate
pip install -e ../vigiora-addon-kit
pip install -e '.[dev]'

pytest                          # runs the add-on against the kit's fake Vigiora server
vigiora-addon validate .        # the same checks the Vigiora cloud runs when you submit
```

To watch it work by hand, use two terminals:

```sh
# terminal 1: a fake server. It prints the environment to use.
vigiora-addon run-fake --cameras 2 --service hello-addon

# terminal 2: paste the export lines it printed, then
HELLO_INTERVAL_SEC=3 hello-addon
```

Terminal 1 prints each result the add-on posts.

To try it in Docker against a real Vigiora server:

```sh
mkdir -p secrets && printf '<enrolment key>' > secrets/enroll_key
# edit VIGIORA_ADDON_URL in compose.local.yaml, and set KIT_SOURCE in the Dockerfile if you use your own copy of the kit
docker compose -f compose.yaml -f compose.local.yaml up --build
```

Then assign cameras to it on the server (it shows as `addon-hello-addon`). To build before the kit has a public address, pass a place to get it from: `docker compose build --build-arg KIT_SOURCE=<url of a kit tarball or wheel>` (or `docker build --build-arg KIT_SOURCE=...`).

## How the server starts it

For now, community add-ons install only on **Linux servers with native Docker** (the rootful Docker Engine). Docker Desktop, macOS, Windows and rootless Docker are refused before anything is installed. You can still build and try your add-on anywhere with the Docker commands above.

You do not write the server's address, the enrolment key or the service name in `compose.yaml`: you could not know them, and a `$` variable is refused. The server adds them when it installs the add-on.

1. It checks `compose.yaml` against the compose rules (the same ones as `vigiora-addon validate .`), with one more check that only a server can make: a privileged add-on's mounts may not touch the server's own folders. A build add-on's Dockerfile is checked too.
2. It builds the image from this commit (`run.source: build`, always with `--pull`, which resolves your pinned digests) or pulls the pinned images (`run.source: image`).
3. It runs `docker compose` on **its own copy** of your file, never on yours, together with a generated override file and an empty environment file (a `.env` in the repository is ignored).

The names it gives are built from the add-on's id with `__` between the parts (an id or a service name never contains `__`, so no two add-ons' names meet): the compose project is `vigiora-addon__<id>`, the container `vigiora-addon__<id>__<service>` and a built image `vigiora-addon__<id>__<service>:<first 12 characters of the commit>`. A named volume is created inside that project, for this add-on alone.

The override sets, on every service of your file:

| What | Value |
|---|---|
| Server address | `VIGIORA_ADDON_URL` and `VIGIORA_URL`: an address the container can reach on its network |
| Enrolment key | the key file mounted read-only at `/run/secrets/enroll_key` (replacing any mount of yours at that path), and `VIGIORA_ADDON_ENROLL_KEY_FILE` and `HAL_ENROLL_KEY_FILE` set to that path |
| Service name | `VIGIORA_ADDON_SERVICE_NAME` and `HAL_SERVICE_NAME`: `addon-` and the add-on's id, so `addon-hello-addon` here |
| Who it is | `VIGIORA_ADDON_ID` and `VIGIORA_ADDON_VERSION` |
| Container | the name above, `no-new-privileges`, `cap_drop: [ALL]` (every Linux capability dropped, unless the add-on is privileged; this template runs as a plain user and works with it), and labels `ai.vigiora.addon`, `ai.vigiora.addon.version`, `ai.vigiora.addon.service` |
| Image | for a service with `build:`, the name of the image the server built (above). That is why a service with `build:` may not set `image:`. |
| Network | from `run.network`: `none` gives no network, `host` the host network, `outbound` the add-on's own bridge network (when the add-on runs on the same machine as the server, `host.docker.internal` reaches the server's machine) |
| CPU | `cpus`: half the machine's cores, at most 2, or your own value (`cpus` or `deploy.resources.limits.cpus`) capped at the machine's cores |
| Stop | `stop_grace_period: 30s` when you set none (you may set up to 30 s; the server stops a container after 10 s whatever you ask) |
| Logs | the `local` logging driver, 10 MB in 3 files, whatever you wrote |
| Processes | `pids_limit` 512, or your value (`pids_limit` or `deploy.resources.limits.pids`) up to 4096 |
| Shared memory | `shm_size` at most 2 GB |
| Memory | your `mem_limit` (or `deploy.resources.limits.memory`), else twice `hardware.ram_min_gb` of the manifest; never below 256 MB and never above half the machine's memory. A `mem_reservation` above that limit is lowered to it |

These are set after your file, so they win over a variable of the same name in `environment:` (and the rules refuse the names the server sets, such as `VIGIORA_` and `HAL_` ones). The kit reads these names, so `Client.from_env` needs nothing else.

Your add-on's state goes in the named volume `addon-state`, which `compose.yaml` declares under `volumes:` and mounts at `/data`. **No bind mounts are allowed**: not `./data`, not any other folder of the repository, not a path of the machine (that needs `run.privileged: true`, which the reviewer and the administrator are shown). Docker creates the volume the first time the add-on starts, filled from `/data` of the image, so the folder the `Dockerfile` creates for the `addon` user (`mkdir /data && chown addon /data`) is writable. The server does not create, read or keep any folder your container writes. The volume survives updates and is removed, with the add-on's containers and network, when the add-on is removed. Code and files you ship go in the image.

`compose.local.yaml` adds the same things by hand for a run on your own machine.

## Before you submit

The cloud runs the same checks as `vigiora-addon validate .`. These are the rules that command cannot check, or that people forget.

- [ ] `vigiora-addon validate .` says OK, and `pytest` passes.
- [ ] **The id is yours to use.** It is 3 to 40 characters and never changes. These are reserved for Vigiora and refused: `objects`, `plates`, `faces`, `vision`, `core-ai`, `guardian`, `vigiora`, and anything starting with `vigiora-`, `hal-` or `official-`. An id belongs to the account that registers it first.
- [ ] **The version is higher** than your last approved version (semantic version, for example `0.1.0` then `0.1.1`). A rejected version number may be submitted again.
- [ ] **Images are pinned or built.** With `run.source: image`, every image in the compose file is listed in `run.images` and pinned by digest (`@sha256:` and 64 hex characters). With `run.source: build`, the compose file has a `build:` section, any other image is pinned, and the Dockerfile stays inside the plain subset the server reads: it is plain printable ASCII (letters, digits, punctuation, spaces and tabs; no accents or special spaces, not even in comments), every `FROM` is written out and pinned by digest (`FROM name@sha256:...`, an earlier stage, or `scratch`; no variable), `RUN` takes no flags, there are no `# syntax=` lines or other parser directives and no here-documents (`<<` appears nowhere), `ADD` and `COPY` take files of the repository only, flag values are plain (`--chown=1000:1000`, `--chmod=0755`, `COPY --from=` names an earlier stage), `COPY` and `ADD` sources are relative paths of the repository (no `..`, no `:`, no `@`, no URL, no `.git`), and `ARG` names do not start with `BUILDKIT_`. The base image must have no `ONBUILD` instructions (the review and the server both read the image's config). A build is limited to 20 minutes and the server needs free disk space to start it. The reviewer reads the whole Dockerfile, so pin what `RUN` downloads too.
- [ ] **The compose file is plain.** The rules are an allow-list, so a key that is not allowed is refused. `stop_grace_period` is at most 30 s, healthcheck times at least 5 s, tmpfs sizes at most 256 MB, one key per limit (not `mem_limit` and `deploy.resources.limits.memory` together), and without `run.privileged` a published port is 1024 or above and not one of Vigiora Server's own. No `$` anywhere (write `$$` for a real dollar sign), no `env_file`, no Docker socket, no `pid`, `ipc` or `userns_mode`. No mount of `/`, `/var/run`, `/run`, `/var/lib/docker`, `/proc`, `/sys`, `/etc`, `/dev`, `/home`, `/root` or `/Users`. **No bind mounts** without `run.privileged: true`; files your add-on writes go in a named volume declared under `volumes:`, and names (services, volumes, networks) are lower case letters, digits and `-`. Labels start with `vigiora.addon.`, and every `environment:` entry has a value. A service with `build:` has no `image:`. `network_mode: host` only with `run.network: host`. `privileged`, `cap_add`, `devices`, `security_opt`, `volumes_from` and absolute host paths only with `run.privileged: true`, and the reviewer looks at those closely.
- [ ] **Permissions are the least you need.** The administrator sees them before turning the add-on on.
- [ ] **How the commit is resolved.** You give the cloud a repository address (a public github.com or gitlab.com address over HTTPS) and, if you like, a branch or tag. The cloud resolves it to a commit itself, at preview and again at submit, and reviews that snapshot. A full 40-character commit hash is accepted only when it is on the default branch. Push your final changes first, then submit.
- [ ] README and how-to are written for the people who will install it. Images in them come only from your `images/` folder.
- [ ] The icon is a square PNG, 128 to 512 pixels, at most 200 KB. Screenshots (up to 6) are PNG, JPEG or WebP, at most 500 KB and 2000 pixels on the longest side.
- [ ] `LICENSE` matches `licence:` in the manifest.
