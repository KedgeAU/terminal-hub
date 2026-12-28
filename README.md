# Terminal Hub

A zero-build-step cross-device Progressive Web App (PWA) designed to run on a **macOS** (or Linux) host and install cleanly across **Android**, **Windows**, and **macOS** devices over **Tailscale** or LAN.

## Features

- **Fleet Telemetry (`/api/fleet`)**: Server-side proxy polling configured macOS and Windows stats agents in parallel with a strict `2.5s` timeout. Never crashes if a host is offline or unconfigured.
- **Command Drops (`/api/drops`)**: SQLite-backed cross-device scratchpad for commands, snippets, and notes with tagging, search, pinning, inline editing, and one-tap copy.
- **Quick Launch (`/api/links`)**: SQLite-backed customizable bookmarks (seeded with GitHub and Tailscale Admin on first run only).
- **Tokyo Storm UI**: Crisp dark theme with strict 4px spacing scale, 1px borders, tabular monospace metrics, responsive 4/8/12-column grid, and `44×44px` touch targets. Full tokens live in [`DESIGN.md`](DESIGN.md).

## Project Structure

```text
terminal-hub/
├── app.py              # FastAPI backend + SQLite persistence + static PWA server
├── requirements.txt    # Python dependencies
├── .env.example        # Environment variable template (safe to commit)
├── .gitignore          # Excludes .env, .venv/, data/*.db, *.log
├── DESIGN.md           # Tokyo Storm UI design system tokens & rules
├── README.md           # Setup & usage guide
└── static/             # Zero-build frontend PWA assets
    ├── index.html
    ├── styles.css
    ├── app.js
    ├── manifest.json
    ├── sw.js
    └── icon.svg
```

## Quick Start (macOS / Linux)

### 1. Create and activate a Python virtual environment

```bash
cd terminal-hub
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt
```

### 2. Configure `.env`

Copy `.env.example` to `.env` (`.env` is gitignored):

```bash
cp .env.example .env
```

Edit `.env` with your local/Tailscale agent URLs:

```dotenv
PORT=8080
MAC_AGENT_URL=http://127.0.0.1:8765/stats
SURFACE_AGENT_URL=http://<surface-tailscale-ip>:8765/stats
DB_PATH=data/terminal_hub.db
```

### 3. Run the server

```bash
source .venv/bin/activate
python app.py
```

Or run Uvicorn directly:

```bash
uvicorn app:app --host 0.0.0.0 --port 8080
```

Open `http://127.0.0.1:8080` locally.

## Installing as a PWA over Tailscale

Browsers require **HTTPS** (or `localhost`) to install a PWA and enable the Clipboard API across devices. The cleanest approach on the host machine is **Tailscale Serve**, which provides automatic TLS certificates for your tailnet:

```bash
tailscale serve --bg 8080
```

Then visit `https://<host>.<tailnet>.ts.net` from each device:

- **Android (Chrome)**: Menu → **Add to Home screen** / **Install app** (or tap the **Install** button in the top bar).
- **Windows (Edge / Chrome)**: Address bar install icon → **Install Terminal Hub**.
- **macOS (Safari / Chrome)**: File → **Add to Dock** (Safari) or address bar install icon (Chrome).

## Expected Stats Agent Response (`GET /stats`)

`/api/fleet` gracefully parses flat or nested JSON payloads. Example minimal JSON returned by an agent on port `8765`:

```json
{
  "hostname": "workstation",
  "os": "macOS 15.3 (arm64)",
  "uptime": "4d 11h 22m",
  "cpu_percent": 12.4,
  "ram_used_gb": 9.2,
  "ram_total_gb": 16.0
}
```

Numeric `uptime_seconds` and byte-based RAM fields (`ram_used_bytes` / `ram_total_bytes` or nested `ram` / `memory` objects) are also normalized automatically.

## API Reference

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/api/health` | Health check |
| `GET` | `/api/fleet` | Proxy configured host telemetry agents (`2.5s` timeout) |
| `GET` | `/api/drops` | List drops (`?tag=`, `?q=`) |
| `POST` | `/api/drops` | Create drop (`text`, `tag`, `pinned`) |
| `PATCH` | `/api/drops/{id}` | Update drop (`text`, `tag`, `pinned`) |
| `DELETE` | `/api/drops/{id}` | Delete drop |
| `GET` | `/api/links` | List bookmarks ordered by `sort_order` |
| `POST` | `/api/links` | Create bookmark (`title`, `url`, `category`, `sort_order`) |
| `DELETE` | `/api/links/{id}` | Delete bookmark |
