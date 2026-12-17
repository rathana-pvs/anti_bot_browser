# Anti-Bot Browser: Zero-CDP Multi-Profile Automation Framework

[![Docker](https://img.shields.io/badge/Docker-Containerized-blue.svg)](https://www.docker.com/)
[![Python](https://img.shields.io/badge/Python-3.12-yellow.svg)](https://www.python.org/)
[![React](https://img.shields.io/badge/React-18-61dafb.svg)](https://reactjs.org/)
[![Vite](https://img.shields.io/badge/Vite-6.x-646cff.svg)](https://vitejs.dev/)
[![OpenCV](https://img.shields.io/badge/OpenCV-Computer%20Vision-red.svg)](https://opencv.org/)
[![EasyOCR](https://img.shields.io/badge/EasyOCR-Deep%20Learning-green.svg)](https://github.com/JaidedAI/EasyOCR)
[![License](https://img.shields.io/badge/License-MIT-lightgrey.svg)](#)

A production-grade, anti-detection browser automation system engineered for scale. Built specifically to bypass modern anti-bot systems (such as Meta's Integrity heuristics) by eliminating Chrome DevTools Protocol (`CDP`) entirely in favor of **pure OS-level input dispatch, containerized profile isolation, and computer vision state verification**.

---

## 🚀 Key Architectural Pillars

### 1. Zero-CDP Input Dispatch
Traditional frameworks (Puppeteer, Playwright, Selenium) hook into the browser using Chrome DevTools Protocol (`Runtime.enable`, synthetic JavaScript DOM events, injected scripts). Modern anti-bot systems detect these hooks instantly.
* **Pure X11 Events:** Inputs are dispatched via `xdotool` and native X11 kernel/server events.
* **Interaction pacing:** Mouse movement uses curved paths with acceleration/deceleration. Caption entry chooses whole-caption typing or whole-caption paste with bounded session pacing; interaction style does not guarantee platform acceptance.
* **Native OS File Chooser Attachment:** Bypasses DOM `input[type="file"]` entirely. Interacts directly with Linux's GTK file chooser via keyboard navigation (`/` path shortcut).

### 2. Guarded Visual State Machine
Instead of relying on fragile, obfuscated CSS class names (`x1i10hfl xjbqb8w`) or blind `sleep()` timeouts:
* **Hybrid 3-Tier Localization:** Uses coordinate caching, OpenCV template matching, and signature HSV color masking (e.g. Facebook `#45BD62` green camera icon and `#0866FF` primary blue action buttons).
* **Selectable offline OCR:** PaddleOCR v5 + Tesseract by default, v6 + Tesseract for speed, or EasyOCR + Tesseract for legacy/generic use.
* **Pre/Post Structural Similarity (`SSIM`):** Compares screenshots before and after clicking publish to confirm modal closure and feed return.
* **Strict "Uncertain" Contract:** If a publish button was clicked once but confirmation is ambiguous, the task exits with code `2` (`uncertain`) and **never auto-retries blindly**, preventing accidental duplicate posts.

### 3. Containerized Profile Isolation
* Each profile runs in its own dedicated Docker container with an independent Xvfb display, x11vnc server, and noVNC web viewer.
* Viewer ports are published on host loopback only; they are not exposed to the LAN.
* **100% Proxy Tunneling:** All network traffic routes through dedicated residential SOCKS5 proxies per container.
* **Verified Browser Environment:** Profiles store requested settings separately from the effective container launch and observed runtime values. The UI does not claim that hardware or WebGL values are changed unless they are measured.

### 4. Evidence-Backed Execution Telemetry
* Photo/Reel executions write `telemetry.json` beside their screenshots under `profiles/<id>/automation_evidence/<run_id>/`.
* Measurements include total and stage duration, navigation/upload/readiness/verification timing, OCR latency and candidate counts, locator tiers and fallback reasons, semantic-provider latency, and available screen/locale/theme context.
* The queue dashboard calculates observed outcome rates plus median and p95 execution/OCR latency. It shows an empty baseline until measured executions exist; no performance target is presented as achieved without local runs.

For a backend stall, start dev with `MANAGER_DEBUG_LOOP_WATCHDOG=1 npm run tauri:dev`
from `manager-app`. If the event loop stops progressing for ten seconds, the
backend log records thread stack locations without local variable values.

---

## 📊 System Architecture

```mermaid
flowchart TD
    subgraph Host["Host Machine"]
        ManagerApp["Manager Dashboard<br/>(React + Vite / Tauri)"]
        Backend["FastAPI Backend<br/>(random loopback port)"]
        QueueWorker["Background Queue Worker & Scheduler"]
    end

    subgraph Automation["Python Visual Engine"]
        Runner["runner.py"]
        Vision["VisionEngine (OpenCV + selectable OCR)"]
        Recognizer["FacebookStateRecognizer"]
        Evidence["EvidenceRecorder (Profiles/Evidence)"]
        Tasks["FacebookPostTask / FacebookReelTask"]
    end

    subgraph Containers["Isolated Profile Containers (Docker)"]
        Profile1["Profile 001 Container<br/>(Xvfb + Chrome + noVNC :6081)"]
        Profile2["Profile 002 Container<br/>(Xvfb + Chrome + noVNC :6082)"]
        ProfileN["Profile N Container<br/>(Xvfb + Chrome + noVNC :608N)"]
    end

    ManagerApp <--> Backend
    Backend --> QueueWorker
    QueueWorker --> Runner
    Runner --> Tasks
    Tasks --> Vision
    Tasks --> Recognizer
    Tasks --> Evidence
    Tasks -- "X11 & xdotool" --> Containers
```

---

Account **Needs attention** is reserved for detected login/verification and
Page identity problems. Routine job failures, uncertain publication outcomes,
proxy errors and required browser restarts keep their own queue or browser
indicators; they do not change the account's health stage.

## Caption entry and optional hooks

Photo/text posts, Reels, and automated Live title/caption entry share one policy: captions below 100
whitespace-separated words randomly use full typing or full paste (50/50).
Captions of 100 words or more, captions containing links, link comments, Unicode,
and multiline text use full paste. Typing and pasting are never mixed. Clipboard
failures stop entry rather than falling back to typing. Entry checks existing
drafts, reads back content through the clipboard, and stops on window focus
loss or uncertainty. Pointer movement alone does not interrupt entry. X11 cannot reliably detect all manual keyboard
intervention; avoid concurrent manual input while an attempt owns the profile. Live comments are always pasted after Live confirmation.
Live uses a separate adapter without field-content logs. Failed browser checks save
full browser screenshots, plus control positions, confidence scores and form-check
results. Screenshots are neither masked nor cropped, including when the layout
cannot be recognized. They may include visible stream credentials, incoming video,
titles and captions. Arbitrary OCR text and clipboard payloads are not copied to JSON.
Different title/caption drafts or unconfirmed fields stop preparation for review.
Live preparation no longer edits preset pinned comments. With a supplied comment,
the flow is: confirm Live, End Live, post the comment on the ended video, confirm
the visible comment, stop the container, then mark success. The browser stays
open for comment entry after the sender stops. A matching comment already visible
is accepted without reposting. Unconfirmed comments or failed container cleanup
remain for review. Pinning is manual; existing Facebook presets are unchanged.
Jobs without a comment retain their normal playback duration. End and comment
checks never automatically start another broadcast or repeat a submission.

In the batch creator, enable **Generate opening hook** on a Photo or Reel row.
Supply a caption or description, optional audience/language/tone, and words to
avoid. Generation uses the Gemini key/model saved in Settings and sends only the
supplied text context and recent hook examples; it does not upload media. Choose
one of up to three options, edit it if needed, preview the full caption, and click
**Approve this caption** before scheduling. Source changes require another preview.
The original body and links are preserved, and approved captions bypass legacy
caption variations. Execution retries reuse the saved final caption without calling
an AI provider. Hook generation is off by default; legacy variations remain a
separate opt-in setting for captions without approved hooks.

Provider failures and missing context are explicit. Generated factual claims still
need operator review. Image/video analysis is a later enhancement. See
[the implementation plan](docs/HUMAN_MODE_PLAN.md) for module boundaries and limits.

## 🛠️ Supported Automation Workflows

**Studio Center → Reel Creator** makes a vertical news reel for Facebook from an article.
Paste a link or the article text and press **Create reel**: the AI writes a hook headline
(with alternatives) and the scene text, using only facts from the article, written for your goal:
**Engage** (people share a view) or **Read more** (people open the article from a link in the first
comment). The post caption is generated only when you ask for it.
One scene is written per photo. Pick one of six looks with their own layouts (Breaking, Hot,
Politics, Clean, Wire, Editorial), 9:16 or 4:5, and music, then preview any scene, then create the MP4 and hand it to the Reel posting draft in either ratio, or save it.
Headlines slide in, a progress line tracks the reel, and your logo animates in.
Music is built in and works offline. Rendering never publishes. See
[Reel Creator setup and limits](docs/REEL_CREATOR.md).

The **Studio Center → Facebook Live** tab broadcasts uploaded videos without a camera. Save streaming
settings in Edit profile, select videos and profiles, use Automatic playback or choose Manual loop/duration
settings, enter each video’s title, caption and optional comment during Live, and start now or schedule. Track progress and stop streams in Live queue.
This local feature uses a template-driven Live Producer task and a separate FFmpeg
streaming service. Choose the broadcast destination in Facebook; the app fills and saves the supplied
title and caption before streaming. See [Live setup and limits](docs/live-video.md) for pilot results and limits.

| Task | Description | Verification Method |
| :--- | :--- | :--- |
| **Feed Image / Photo Post** | Automates single/multi-image feed posts with custom caption and emojis. Supports 2-step Facebook modals (`Next` ➔ `Post review` ➔ `Publish`). | Visual state machine (`POST_ENABLED` ➔ `FEED_READY` via SSIM). |
| **9:16 Vertical Reel** | Desktop Reel Studio creation (`/reel/create/`), video dropzone attachment, and video transcode readiness polling. | Polling enabled blue `Next`/`Publish` actions + toast detection. |
| **Organic 1st Comment Link** | Navigates to user profile (`/me`), identifies top post card, and submits destination link as comment. | OCR `"Comment as"` field detection + single-submission lock. |
| **Feed Warming** | Simulates natural human browsing, feed reading, and randomized scrolling. | Randomized Bézier cursor movement and scroll deltas. |

All Reel templates hand off their final Post click to the shared
`automation/modules/reel_post_click_verifier.py` module. It handles optional
“Not now” dismissal with its own 60-second budget, starts a fresh 90-second
composer/upload wait after dismissal, and waits up to 30 seconds for a success
popup after confirmed composer closure. Without the prompt, the upload wait
starts after Post. Unconfirmed closure stops as uncertain without refreshing;
every profile verification navigation rechecks closure. The module never
clicks Post again.

---

## 📁 Repository Structure

```
├── automation/                 # Python Zero-CDP Visual Automation Engine
│   ├── engine/
│   │   ├── container_client.py # Docker X11 / xdotool / scrot bridge
│   │   ├── evidence.py         # Screenshot & diagnostic JSON recorder
│   │   ├── human_input.py      # Bézier curves, natural typing, xclip
│   │   ├── screen_state.py     # Facebook visual state machine & OCR signals
│   │   ├── telemetry.py        # Bounded timing, OCR, locator & environment metrics
│   │   └── vision.py           # Multi-tier CV (Cache, Template, HSV, OCR)
│   ├── models/easyocr/         # Legacy/generic OCR weights (CRAFT + CRNN)
│   ├── models/paddleocr/       # Pinned v5 and v6 detection/recognition weights
│   ├── tasks/                  # Task definitions (Post, Reel, Warming, Comment)
│   ├── templates/              # OpenCV visual templates (icons, buttons)
│   ├── tests/                  # Offline reliability and safety test suite
│   ├── requirements.txt        # Python dependencies
│   └── runner.py               # CLI task dispatcher
├── container/                  # Docker container definitions
│   ├── Dockerfile              # Ubuntu 22.04 + Chrome + Xvfb + TigerVNC + tun2socks
│   ├── entrypoint.sh           # Container init script
│   └── fonts.conf              # Font rendering optimizations
├── manager-app/                # Management Dashboard
│   ├── src/                    # React frontend (VNC viewer, queue, profiles)
│   ├── src-tauri/              # Optional desktop shell
│   └── package.json            # Frontend scripts and dependencies
├── backend/                    # FastAPI API, scheduler, and profile lifecycle
│   ├── routers/                # Validated REST endpoints
│   ├── services/               # Containers, proxies, queues, and profiles
│   └── main.py                 # FastAPI application entry point
├── profiles/                   # Profile definitions & evidence storage
│   ├── config.example.json     # Sample profile configuration
│   └── <profile_id>/           # Profile-specific data (ignored by git)
├── proxies/                    # Proxy pool configuration
│   └── proxy_pool.example.json # Sample proxy pool definition
└── scripts/                    # Helper shell scripts (build, run)
```

---

## ⚡ Getting Started

Whole-app releases and Settings > App updates are described in
[App releases and updates](docs/APP_RELEASES.md). Ordinary pushes are development;
version tags build drafts, and a human publishes a tested release. VERSION is
the release source of truth (`node scripts/release-version.mjs set VERSION`).

### 1. Prerequisites
* **Docker Engine** with Docker Compose
* **Node.js** (v18+) & `npm`
* **Python** (3.10+ / 3.12 recommended)
* Host OS: Linux only (Ubuntu, Debian, or a system based on them; x86_64). Windows is not supported.

See `BETA_README.md` for everything a new PC needs.

Open **Settings → Setup and repair → Install / update runtime** after installing a newer desktop release.
This runs the complete installer from that release, rather than only starting services.
It updates bundled backend/automation code and dependencies, preserves profiles and
Brain activation choices, and starts the updated desktop-managed backend. Running
jobs must finish first. An independently managed worker service must be stopped
by its service manager, then reopen the app before repairing its runtime; this button does not replace
or stop that background service automatically.

Setup uses Python 3.12 for the pinned OCR dependencies. If a compatible local
interpreter is unavailable, it downloads a private copy under the application
runtime. It preserves an incompatible virtual environment as a backup before
replacing it, without changing the system Python or browser profile data.

The desktop Install/Repair action also installs the Mesa diagnostics and
drivers used by browser acceleration. Profile startup passes the Linux
`/dev/dri` devices. `host_gpu` is the default;
if the requested device or libraries are unavailable, the container starts
with software rendering and records the fallback reason instead of claiming
hardware acceleration. Native Linux uses ANGLE's Vulkan backend so Chrome can
render through the DRM device even though the private Xvfb display has a
software-only GLX renderer.

Each Chrome start first visits a loopback-only diagnostic page. It records the
browser-visible user agent, Client Hints, language, timezone, screen values,
CPU and memory values, automation flag, and WebGL renderer without CDP or
external requests, then continues to the requested start URL. The Profile
Inspector shows these observed values and uses Chrome's WebGL result—not the
container's GLX result—to determine the effective rendering mode.

The manager starts one loopback-only OCR worker and keeps the selected
OCR model warm for all automation processes. Requests are serialized
through that worker so concurrent profiles share one CUDA model allocation
instead of loading a separate copy per process. Each automation process keeps
its existing local OCR fallback if the shared worker is unavailable.

The desktop manager also starts its API on a fresh random `127.0.0.1` port
for every app launch. A fresh session token is delivered to the embedded
frontend through Tauri IPC and is required by every API and shared-media
request. The service is therefore unreachable from the LAN and unusable by
ordinary local HTTP clients that do not belong to the running app session.

### 2. Container Image Build
Build the isolated Chrome container base image:
```bash
bash scripts/build_container.sh
```
*(Creates the `isolated-chrome:latest` local image)*

### 3. Setup Python Automation Engine
Create a virtual environment and install dependencies:
```bash
cd automation
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
python bootstrap_paddle_runtime.py
# Restore the common OpenCV module after EasyOCR installs its headless dependency.
pip install --force-reinstall --no-deps opencv-contrib-python==4.10.0.84
python bootstrap_ocr_models.py --engine all
```
Paddle GPU setup uses a separate environment under `data/python-runtime` so its
CUDA 12 cuDNN libraries do not overwrite PyTorch/EasyOCR's CUDA 13 libraries.
Setup selects the Paddle CUDA 12.9 build for Blackwell GPUs (compute capability
10.0 or newer, including RTX 50 series), and CUDA 12.6 for older NVIDIA GPUs.
It verifies a real CUDA/cuDNN convolution before enabling the isolated runtime;
CPU fallback keeps the verification error in `data/paddle_runtime.json`.
The backend probes and starts the shared Paddle OCR worker with that interpreter;
automation processes retain their normal environment and local CPU fallback.
Setup downloads pinned Paddle models and EasyOCR weights once; normal inference
uses local assets. `install.sh` performs these steps automatically.

Run the offline visual verification test suite:
```bash
python3 -m unittest discover -s tests
```

### 4. Setup Manager Application
```bash
cd manager-app
npm install
npm run build
```

For **browser development without rebuilding the desktop app**, close the
installed desktop first, then run this from the source checkout:

```bash
cd manager-app
npm run dev:web
```

Open **http://127.0.0.1:5173**. React/CSS changes reload automatically. Stop with
Ctrl+C and rerun the command after Python changes; no desktop build or install
is needed. `npm start` runs the same development launcher.

This uses the existing desktop profiles, queues, media and settings under
`~/.local/share/com.isolatedbrowser.manager/runtime`. Set `AUTOMAT_FB_ROOT` to use
a different initialized data root. The launcher respects the same backend lock
as the desktop and refuses to start a second scheduler against that data.

Both servers listen on loopback only. Vite proxies the API and media to a
random-port authenticated source backend; its session token stays in the
server process and is not included in browser JavaScript. This is a local
development workflow. Browser mode uses normal file pickers/downloads; native
setup, update and desktop integration actions require the desktop app.

**Web access from Settings.** In the desktop app, open **Settings > Web access**
and press **Turn on web access**. The app starts its password-protected gateway
on loopback (port 5176) and shares it privately with Tailscale Serve at
`https://<this-pc>.<tailnet>.ts.net:8443`, reachable only from devices signed in
to the same Tailscale network. Settings shows the address, username and
password. It stays on across app and PC restarts (retrying until Tailscale is
ready) until you turn it off. The username and password stay the same, even
when you turn it off and on, until you press **Make a new password**. It never enables Funnel and leaves other Serve/Funnel
rules alone. The first time on a PC, **Turn on web access** does the Tailscale
setup itself: it installs Tailscale if it is missing (Tailscale's official
installer) and runs `tailscale set --operator=$USER`, asking for the PC's
password in Ubuntu's password window, then opens the Tailscale pages to sign in
to allow sharing (Serve/HTTPS) and, if this PC has no `*.ts.net` name yet, to
turn on MagicDNS and HTTPS Certificates, and continues once they are done. Settings
shows each step and the page address. Turning back on after a restart never
asks for a password or opens pages; it only retries. Web
visitors cannot turn it on or off or see the password.

To open the running web app from another device on the same trusted Wi-Fi,
leave `npm run dev:web` running and start the password-protected LAN gateway
from the repository root:

```bash
automation/venv/bin/python scripts/lan_web.py --host 192.168.1.20
```

Replace the address with this PC's Wi-Fi/LAN IPv4 address. Open the printed
`http://<address>:5173/` URL on the other device and sign in with username
`manager` and the random password printed by the gateway. The login also
protects API, media, and WebSocket traffic. The backend and Vite remain on
loopback; the gateway binds only the specified private IPv4 address. Local
`http://127.0.0.1:5173/` access continues to work without this extra login.
Stop the gateway to close LAN access; restarting it invalidates old login
sessions and generates a new password. `MANAGER_LAN_PASSWORD` can supply an
explicit password of at least 16 characters. This is HTTP on a trusted LAN,
not an encrypted internet service; use the SSH tunnel for encrypted access
and do not forward this port through the router.
Running PC accounts' container screens also pass through this authenticated
gateway. Open an account and start it to view and control its browser; no VNC
or container display ports need to be exposed on the LAN.

Phone screen decoding uses WebCodecs, which needs a browser that supports it and
a trusted HTTPS origin (or localhost). For private internet access, use
Tailscale Serve and sign the viewing device into the same Tailscale network.
Sign this host into Tailscale, then run the gateway on loopback
using this device's exact Tailscale HTTPS name:

```bash
automation/venv/bin/python scripts/lan_web.py --host 127.0.0.1 --port 5175 --https-origin https://device.tailnet.ts.net
tailscale serve --bg http://127.0.0.1:5175
```

Use the real name reported by Tailscale, not the example above. Serve keeps
the URL private to authorized Tailscale devices; the gateway login also protects every
application, API, media and screen request. HTTPS session cookies are Secure,
HttpOnly and SameSite=Strict. Keep the authenticated gateway in front of Vite;
never forward the development UI or backend directly. Stop the gateway
and run `tailscale serve --https=443 off` when finished. HTTPS certificate permissions may
require approval in the Tailscale admin console. This does not enable Funnel
or public internet access. Keep exit nodes, subnet routes, and Tailscale DNS changes
off when preserving the host's existing network route and container proxy setup.
For LAN-only HTTPS with an
existing trusted certificate, the gateway also accepts `--tls-cert` and
`--tls-key`. Private keys belong outside the source checkout.

To open the native desktop app during development:
```bash
cd manager-app
npm run tauri:dev
```
Tauri starts Vite at `http://127.0.0.1:1420` and owns one authenticated Python
backend on an available loopback port. Native development uses the source
checkout and its `automation/venv`, while profiles, queues, and settings use the
same persistent runtime as the installed desktop app. It does not require
rebuilding the frozen backend executable. If an independent worker service is running, the desktop
attaches to it instead.

---

## ⚙️ Configuration

### Profile lifecycle

Create profiles through the dashboard or `POST /api/profiles`. The backend owns
profile IDs, display ports, proxy reservations, and atomic configuration writes.
Network intent is explicit, so a direct profile can never silently acquire a
pool proxy:

```json
{
  "name": "Primary Account",
  "network": {
    "mode": "direct"
  },
  "requested_environment": {
    "screen_resolution": "1920x1080",
    "timezone_policy": "host",
    "timezone": "America/Guatemala",
    "language": "en-US",
    "user_agent_policy": "browser_default",
    "user_agent": null,
    "rendering_mode": "host_gpu"
  },
  "resources": {
    "cpu_limit": 4,
    "memory_mb": 4096
  }
}
```

Resource limits default to 4 vCPU and 4 GiB per profile. They are ceilings, not
reservations, and can be changed when creating or editing a profile. At startup
the manager records the Docker-applied limits alongside an
`effective_environment` snapshot and bounded
container observations. Runtime-sensitive edits set `restart_required` until
the profile is stopped and started again. Legacy profiles are migrated to
the current schema with a versioned `config.json.v*.bak` backup; browser data is untouched.

### Configuring Proxies
Copy `proxies/proxy_pool.example.json` to `proxies/proxy_pool.json` to manage rotating SOCKS5 residential proxies.

#### Proxies from the central server
This PC can lease proxies from your central server (Gemini Key Router) instead of holding provider logins itself.

1. On the server's admin page, open **Users & devices**, pick the user and create an **Enrollment code** (one PC, valid for 24 hours).
2. In the app, open **Settings → Central server**, enter the server address and the code, and choose **Connect**. The device token is saved in `data/central_server.json`, readable only by this user.
3. On **Proxies**, add a source with the provider **Central server**, then use **Get proxies**: pick a city and take any free names there (**Any free**, with how many), or **Pick names** such as NY-2. Only that city is used, never another one. (An older server without names asks how many, and optionally a country.)

Each proxy is leased to your user only and reached through the server's SOCKS5 relay; the real proxy login stays on the server. The app shows it by its server name (NY-2), not its IP. When the proxy behind a name dies, the server puts a new one behind the same name while it is idle, so the login stays the same here. A name the server reports **Down** takes no new account until it is back; its accounts keep it. Accounts get these proxies like any other pool proxy. **Sync** marks proxies whose lease the server ended (they move to Poor proxy), and deleting a proxy gives its lease back. **Use the server for Gemini** on the same settings page sends Gemini calls through the server with this PC's token.

### Guarded Semantic Fallback

Semantic candidate ranking is in shadow mode by default. It receives only local
OCR labels and candidate IDs, then records its proposal without clicking. A
proposal must be found again on a fresh screenshot, remain in the expected
region, match the expected screen state, and have an enabled visual action.
Final Post/Publish actions always remain behind the manual review gate.

Runtime controls:

```bash
SEMANTIC_FALLBACK_PROVIDER=heuristic       # heuristic, gemini, or openai
SEMANTIC_FALLBACK_SHADOW_MODE=true         # keep true during evaluation
SEMANTIC_FALLBACK_MIN_CONFIDENCE=0.80
SEMANTIC_FALLBACK_MODEL=<provider-model>   # only for an external provider
```

The queue dashboard reports shadow proposals, deterministic validation rate,
fresh-label confirmations, blocked clicks, and provider latency. These are
evaluation metrics, not permission to enable automatic publishing.

Replay saved evidence without opening or controlling a browser:

```bash
python3 automation/evaluate_semantic_shadow.py --max-per-scenario 3
```

The latest balanced report is written to
`automation/reports/semantic_shadow_latest.json`. Offline replay measures
ranking against recorded targets; temporal freshness still requires passive or
normal-run shadow observations.

### Bounded Scheduler

Local Reel timeouts support [24-hour proxy recovery](docs/NETWORK_RECOVERY.md):
two passing checks above 1 Mbps can queue a safe retry through normal scheduler
admission. Uncertain post-click outcomes still require publication review.

Scheduled automation uses persisted, heartbeat-backed leases. Defaults permit
one publisher, one optional passive preparer, and two total automation workers.
Only one task may hold a lease for a profile. Lease IDs are fencing tokens, so a
stale process cannot overwrite the outcome of a newer claim. Expired work is
recovered using the persisted execution stage: pre-publish interruptions fail
before publish, while post-click interruptions become `uncertain`.

Passive preparation saves a separate result tied to its execution, scheduler
lease and container owner. A successful result commits Ready and releases the
preparer lease in one queue write, before waiting for subprocess exit. Workers
that hang after reporting completion are stopped after a five-second exit budget.
If neither the requested profile/feed surface nor its fallback becomes ready,
preparation repeats that pair once with fresh navigation (up to four page checks,
each with a 15-second readiness budget). Each unsuccessful pair saves a screenshot.
Login/checkpoint requirements stop preparation without this retry.
Recovery reuses preparation only with a matching result and a live container
handoff; otherwise it queues preparation again. A preparer's `completed` stage
alone is not publication evidence. Actual publication evidence still requires
uncertain-outcome review.

Resource Mode is configured from the Posting Queue dashboard and persisted in
`data/manager_settings.json`:

- **Auto** starts conservatively and grows after 120 seconds of comfortable CPU,
  memory and pressure readings while its account or publisher capacity is in use.
  It leaves desktop headroom and backs off new claims under pressure.
- **Extreme** grows after 10 comfortable seconds and allows all admitted accounts
  to publish or stream. It targets higher utilization while retaining CPU, memory,
  GPU-memory, disk-space, profile-lock and publication-verification guards.
- **Custom** sets maximum active accounts, parallel posts (Reels, images, etc.),
  parallel Live broadcasts, and an additional resource reserve. Post and Live caps
  share the total account cap; preparation also consumes that total. For example,
  six accounts can accommodate three posts, two Lives and one preparation job.

Every mode has a hard ceiling of 16 accounts and a memory-based forecast that can
lower the effective limit. Profile container starts are always at least 10 seconds
apart; busy or pressured machines can delay them further. These are concurrency
ceilings, not throughput guarantees. Lowering a limit does not cancel active jobs
or end Live broadcasts; new work waits. Legacy Low/Medium/High selections migrate
to Custom with their previous account caps (2/4/6) and publisher caps (1/2/3) for
both posts and Live. Explicit custom settings persist across mode changes.

Accounts publishing the same batch post may run concurrently within the selected
limits. Each account holds at most one automation lease and advances through its
iterations independently. After its current task finishes, its container closes
and its iteration delay must finish before its next job. Other accounts can
continue while it waits; uncertain outcomes hold that account's later posts for
review. The local cloud worker and desktop use the same scheduler and locks;
these settings do not change the cloud protocol.

Lease timing remains configurable when needed:

```bash
AUTOMATION_LEASE_TTL_MS=60000
AUTOMATION_HEARTBEAT_INTERVAL_MS=15000
```

Feed Warming settings are available in Campaign → Instant Multi-Runner and in
single-profile automation. Choose fixed depth or a random cycle range (1–30),
reading pace, and news feed, own profile, or a random surface. Optional rereading,
longer pauses, cursor movement, and a final upward scroll vary passive browsing.
New sessions default to 3–8 cycles with a 180-second browsing limit; existing
queued sessions keep their fixed depth. The limit excludes authentication and
page loading, and an input action already in progress can finish after it.
Sessions report actual scroll actions and browsing duration. Warming does not
like, comment, or send messages.

Batch session preparation uses a rolling resource-mode pipeline. Brief mode
browses for 40–55 seconds and Extended mode for 55–70 seconds. Preparation
starts the next profile only when capacity is available, verifies authentication
and theme, scrolls without likes/reactions/comments, scrolls back up, and
keeps that profile ready while the current profile publishes. Profile order is
shuffled once per batch and persisted across restarts. Passive preparation uses
1–4 wheel-notch bursts, bounded reading pauses, and occasional small mouse
repositioning within the content area. The pointer normally rests, but moves off
Chrome's toolbar before scrolling. Short upward rereads occur only after downward
movement. Repeated unchanged views get one bounded direction check before browsing
ends early. The return scroll uses short bursts with an eight-second handoff budget;
it does not claim that the page reached the top. Logs report remaining time and
results distinguish requested scrolls from observed visual changes. After every terminal
publish outcome, the report is saved before the profile container is stopped.
The queue exposes the persisted flow
`pending → preparing → ready → running → verifying → published`, with at most
one publisher, one preparer, and two active profile containers by default.

---

## 🔒 Security & Anti-Leak Safeguards

The project is pre-configured with a strict [`.gitignore`](.gitignore) to ensure sensitive operational data is never committed to source control:
* **Browser Cookies & Storage:** Excludes all `profiles/*/chrome_data/` directories.
* **Credentials:** Excludes active `proxy_pool.json` and profile `config.json` files.
* **Evidence:** Diagnostic screenshots and JSON metadata under `automation_evidence/` remain local.

---

## 📜 License

This project is licensed under the MIT License.

## Cloud worker service

The optional Python worker agent runs with the existing backend independently of
the desktop window. It uses secure WebSocket (`wss://`) for cloud coordination
and HTTPS for media/evidence transfers. See [worker setup and scope](docs/worker/README.md)
and [protocol v1](docs/worker/protocol-v1.md). The cloud gateway offers the matching `/ws/workers` adapter;
local protocol and recovery behavior are verified with simulated-server tests.

### Reel profile timestamp confirmation

Before the Reel comment step, only the first post header under the profile's
Posts/List view toolbar is checked. The parser accepts now/seconds or a numeric
age strictly below ten minutes; 10m, hours and days are rejected. Small known OCR
word substitutions and scored unit matches are supported, while ambiguous numeric
text or unknown units remain unconfirmed. The first post's timestamp is read on
the first card's header, with or without an author, including separate Published
by attribution. Standalone ages such as `1m`, `30s`, and `30 seconds ago` are
supported; timestamp-only rows must remain near the top of that header.
Unreadable headers get one enlarged OCR read of the same region. Recognized old
timestamps report `old_top_post`; a separated trailing privacy-icon OCR suffix
such as `2h . 0` is ignored without guessing numeric ages.
Caption text, comment timestamps and second posts cannot supply confirmation.
If the profile feed or first post shows an avatar-and-two-bars loading placeholder,
verification rechecks that position every two seconds for up to 15 seconds to
allow the post to render, without refreshing or scrolling away. An unreadable
header alone does not trigger this loading wait.
Each profile navigation first waits up to 20 seconds for Chrome's reload control
and two seconds of stable profile content. A visible Stop control or unrecognized
browser toolbar cannot authorize a timestamp read. A readable old first post is
polled in place for up to 15 seconds before refreshing. The profile is refreshed
up to twice, with fresh readiness and loading budgets (three checks total).
The task never searches later feed posts for a newer timestamp.
After inconclusive profile checks, a passive Reels-tab fallback may open a tile
only when its thumbnail matches the source video and remains in the same position
on a fresh screenshot. Confirmation also requires a valid Reel URL, the same
page author, a recent header timestamp, and matching caption or video in the
viewer. Missing or conflicting proof remains uncertain; Post is never clicked
again automatically. A fallback-confirmed first comment uses that exact Reel URL.
The fallback uses the source video's four-second cover (or first frame when
unavailable); other covers/layouts can remain unconfirmed. Unknown browser toolbar
layouts also stop verification conservatively.
A Facebook success popup may still establish publication, but commenting requires
the top-post check or the matching-Reel fallback. Timestamp checks alone do not
prove media identity.

`about a minute ago` is parsed as a one-minute age, including attributed
header rows. Conflicting timestamps still fail the recency check.

### OCR engine selection and recovery

Use the **OCR engine** dropdown beside the global resource controls:

- **v5 + Tesseract (Default):** PaddleOCR v5 for accuracy.
- **v6 + Tesseract (Speed):** PaddleOCR v6 for lower latency.
- **EasyOCR + Tesseract (Legacy / Generic):** the existing EasyOCR reader.

The choice is saved in `data/manager_settings.json`. Restart the app or backend
service to apply it; active jobs keep their startup engine. The shared worker and
local fallback use that same engine, with separate caches for each model.
`AUTOMATION_OCR_ENGINE=paddleocr-v5`, `paddleocr-v6`, or `easyocr` overrides the
saved choice and locks the dropdown while that launch configuration is active.
Paddle runs on CPU with the pinned package supplied by setup; GPU availability
is checked against the selected framework.

Bounded expected-label searches (buttons and
input labels) may retry a miss with Tesseract. Timestamp checks may retry an
unreadable short header candidate after the existing enlarged primary OCR read.
Secondary text must agree at 3x and 4x with confidence at least 0.60; successful
primary reads, recognized old timestamps, and conflicting ages skip recovery.
All action/geometry checks still apply. Full-screen secondary OCR is disabled.

Setup installs `tesseract-ocr` and `tesseract-ocr-eng` on
the host where Python automation runs. Existing installs can add these packages
separately. Missing Tesseract fails closed to the existing OCR outcome. Set
`AUTOMATION_TESSERACT_ENABLED=0` to disable, `AUTOMATION_TESSERACT_BIN` to select
an executable, or `TESSDATA_PREFIX` to select its model directory. Secondary OCR
uses stdin, a subprocess timeout, a bounded cache, and records engine provenance
plus OCR telemetry. No browser evidence is sent to an external OCR service.

For offline EasyOCR/PaddleOCR evaluation against saved profile screenshots, see
[the comparison guide](docs/OCR_ENGINE_COMPARISON.md) and
[measured results](docs/OCR_ENGINE_COMPARISON_RESULTS.md). The evaluation uses
separate environments and local evidence snapshots without browser actions.
These crop measurements informed the default; they are not full publication tests.

## Website publishing from Studio

Photo, Reel, and Live drafts support **Read more** with a saved website connection,
automatically published articles, optional unique 10–30 word hooks, and one saved
comment link per account. Upload the website JSON once in **Settings → Websites**,
then select the saved website in the composer. Review the article and captions,
then post or schedule. See [Website connections](docs/WEBSITE_CONNECTIONS.md).

## Pixel boot image library

**Phone Manager → Pixel images** lists original and Magisk-patched image pairs
stored privately under the runtime's `data/phone_manager/pixel_images/` directory.
The library supports Pixel 6 (`oriole`), 6 Pro (`raven`), 7 (`panther`), 7 Pro
(`cheetah`) and 8 Pro (`husky`). Each pair records its exact build ID, partition,
image sizes and SHA-256 checksums. Identical imports are deduplicated; copies in
the library do not depend on the original download files remaining in place.

Choose a connected phone and **Check model and build** to read its live Google
firmware fingerprint and build ID. A matching pair must have intact checksums
and match both the device codename and exact build. Changing the phone or
refreshing clears the previous check. Matching uses the shared phone reservation
and waits for existing maintenance or automation to finish before a new check.
Imported patches retain an unverified device-of-origin status.

**Root** writes the matching pair's Magisk patch to the phone's active slot. When
the phone has no Magisk app, Root first installs the Magisk APK saved in the
library (the app grants root requests such as Shell, which Read and Backup need).
The library keeps the newest Magisk APK it has seen: one placed in a folder given
to **Import folder**, or the app installed on a connected phone, saved when that
phone is checked or rooted. Nothing is downloaded. Without a saved APK, Root is
refused on a phone that lacks the app, before anything is written. **Unroot**
writes the original back and leaves the Magisk app installed.

To import additional pairs, make a JSON array containing records such as:

```json
[
  {
    "product": "cheetah",
    "build_id": "CP4A.261205.008.B2",
    "partition": "init_boot",
    "original": "/absolute/path/to/original.img",
    "patched": "/absolute/path/to/magisk-patched.img"
  }
]
```

Run `automation/venv/bin/python scripts/import_pixel_images.py /path/to/pairs.json`
from the source checkout. Set `AUTOMAT_FB_ROOT` to the desktop runtime directory
when importing for the native app. Pixel 6/6 Pro imports accept `boot` or
`vendor_boot`; the other supported models accept `init_boot`. The importer
checks image headers against the selected partition. Model and build labels
still need trustworthy source evidence; headers alone cannot establish them.
