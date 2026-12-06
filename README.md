# go_rsp

Watch the same video with friends, remotely. A small Go websocket server relays
playback events between clients, and a macOS Python client plays the video in
[IINA](https://iina.io/) (or `mpv`) while keeping play/pause and position in sync.

```
go_rsp/
├── server/    Go relay server (single package)
├── client/    macOS desktop client (PySide6)
└── .github/   CI: multi-arch Docker image + macOS app
```

## Server

The server needs a basic-auth username/password and listens on `/server`.
Everything is in memory; there is no database.

```bash
cd server
cp .env.example .env      # edit ADDR, USER, PASS
go run .
```

Without a `.env` it reads the real environment (production):

```bash
ADDR=:8080 USER=alice PASS=secret go run .
```

`go test ./...` (or `go test -race ./...`) runs the websocket tests.

Docker:

```bash
docker build -t go_rsp server
docker run --rm -p 8080:8080 -e ADDR=:8080 -e USER=alice -e PASS=secret go_rsp
```

Docker Compose (example in `docker-compose.yml`):

```bash
cp .env.example .env     # set RSP_USER / RSP_PASS
docker compose up -d     # builds ./server
```

The compose file can also pull the published image
`ghcr.io/<owner>/<repo>/go_rsp:latest` instead of building.

CI (`.github/workflows/docker-image.yml`) runs vet/tests, then builds a
multi-arch image (`linux/amd64` + `linux/arm64`) with buildx and pushes it to
GitHub Container Registry on pushes to `main`, `v*` tags, and manual dispatch.
Tags include `latest` (default branch), the branch name, `v*` semver versions,
the short commit SHA, and a `YYYYMMDD-HHmmss` build timestamp. Pull requests
build the image without pushing.

### Protocol

All frames are JSON 2-element arrays `[type, value]`.

| Message | Direction | Meaning |
| --- | --- | --- |
| `["cred_ok", true]` | server → client | Basic auth succeeded. |
| `["group_name", "<name>"]` | client → server | Join a group (must be the next frame). |
| `["time_pos", t]` | both | Playback position in seconds. Sent to a joiner as a snapshot; otherwise stored and relayed to every other member. Clients report it every 5 s and on seeks. |
| `["pause", bool]` | both | Playback paused state. Relayed to others; stored so late joiners match. |
| `["ping", t]` | client → server | Legacy alias for `time_pos`; accepted and relayed for older clients. |

A new member receives `time_pos` then `pause` as a snapshot and syncs itself;
existing members are not disturbed by a join. While the group is playing the
server extrapolates the stored position to the join moment, so a newcomer does
not start up to 5 s behind. Every position report is pushed to the other
members as it arrives, so the group follows even when playback is changed
inside the player window rather than through the client's controls. Any other
message type is relayed verbatim to the rest of the group.

## Client (macOS)

Requirements: macOS, Python 3.11+, and **IINA** (recommended) or `mpv`
(`brew install mpv`). The client launches the video in IINA and controls it via
mpv's JSON IPC socket; if IINA can't be controlled it falls back to `mpv`.

```bash
./client/run.sh
```

`run.sh` creates `client/.venv`, installs `requirements.txt` there, and starts
the app — no system-wide packages. To do it by hand:

```bash
cd client
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python main.py
```

### Standalone app (Apple Silicon)

Build a double-clickable `go_rsp.app` locally:

```bash
./client/build_app.sh       # -> client/dist/go_rsp.app
```

It uses PyInstaller inside `client/.venv`; the app still launches IINA or mpv
for playback. CI (`.github/workflows/macos-app.yml`) builds the same bundle on a
`macos-15` (Apple Silicon) runner, uploads `go_rsp-macos-arm64.zip` as a build
artifact, and attaches it to the GitHub release for `v*` tags. The bundle is
unsigned — a downloaded copy may need right-click → Open (or
`xattr -dr com.apple.quarantine go_rsp.app`) the first time.

### Using it

1. Enter the server address (`ws://host:8080/server`, `wss://…`, or just
   `host:8080` — `/server` is appended when the path is empty), user, password,
   and a group name.
2. Pick a video: a local file (Browse…) or an `http(s)` URL.
3. Click **Connect**. The video opens in IINA, seeks to the group's current
   position, and matches its paused/playing state.
4. Play, pause, skip ±10 s, or drag the progress bar — the group follows. IINA's
   own play/pause and seeks are relayed too.

All fields are saved between launches with `QSettings`
(`~/Library/Preferences`), including the password in plain text.

Playback state comes from the player (polled twice a second). The client
reports its position to the server every five seconds and the server pushes
each report to every other member. A position jump noticed between polls is
also reported immediately, so a seek made inside the IINA/mpv window — or the
player's own skip keys — propagates just like the client's buttons. While
playing, a received position is applied only when it drifts more than 3 s
(enough to absorb network transit and polling jitter without seeking back and
forth); while paused, positions are aligned within 0.1 s. Pausing is a sync
point: every peer lands exactly on the pauser's position.

## Troubleshooting

- **Authentication failed (401)** — check `USER`/`PASS` on the server.
- **Cannot reach server** — check the address/port and that you use `ws://` for
  plain HTTP (`wss://` for TLS).
- **No video player found** — install IINA, or `brew install mpv`.
- **IINA opens but the client can't control it** — IINA may have handed the file
  to an already-running instance that has no IPC socket. Quit IINA and reconnect;
  the client automatically falls back to `mpv`.
- **Video won't open** — verify the path/URL plays in IINA directly.
