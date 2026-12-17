# DGSM – Discord Gameserver Manager
## for Windows and Linux(untested).

![Python](https://img.shields.io/badge/Python-blue?logo=python&logoColor=white)


Manage and automate your game servers directly from Discord – no remote desktop required.\
Designed as a lightweight alternative to WindowsGSM, DGSM runs entirely through Discord commands and buttons on Windows and new on Linux(untested).

## Table of Contents

---

- [DGSM – Discord Gameserver Manager](#dgsm--discord-gameserver-manager)
  - [Features](#-features)
  - [Project Scope & Design Philosophy](#project-scope--design-philosophy)
  - [Installation](#-installation)
  - [Release Package (Code + Dist)](#-release-package-code--dist)
  - [Discord Bot Setup](#️-discord-bot-setup)
  - [Optional CLI Commands](#️-optional-cli-commands)
  - [Local Desktop UI (Addon)](#️-local-desktop-ui-addon)
  - [Resource Metrics & REST API Bridge](#-resource-metrics--rest-api-bridge)
  - [Build Windows EXE](#️-build-windows-exe)
  - [Screenshots](#-screenshots)
  - [SteamCMD Setup](#-steamcmd-setup)
  - [Backup & Restore](#-backup--restore)
  - [Configuration File Reference](#configuration-file-reference)
    - [`server_config.json`](#1-srcserver_configjson)
    - [`plugin_templates`](#2-srcplugin_templates)
    - [`server_settings.json`](#3-server_settingsjson-per-server-instance)
  - [FAQ](#faq)
  - [Support this Project](#-support-this-project)
  - [License](#-license)

---

![Main Bot UI](docs/bot_ui.png)

<img src="docs/GUI..png" alt="Main Bot UI" width="75%">
---

## ✨ Features

- Start / Stop / Restart / Status via buttons and slash commands
- Optionaler `/cli` Slash-Command für Kommando-Workflow (Discord bleibt Hauptsteuerung)
- Optional local **Desktop UI** and token-protected **Web UI** (Windows/Linux)
- UI-only startup mode if Discord env values are missing
- Create ZIP backups via `/createbackup`
- Restore server data from ZIP backups via `/restorebackup`
- Live operation states in UI (start/stop/update/backup/restore)
- Process-based DGSM and game-server CPU, RAM and disk-I/O metrics
- Optional active-player totals and server details from enabled game REST APIs
- Config-driven REST command allowlists shared by Discord, Desktop UI and Web UI
- Optional auto-start on boot, auto-update and scheduled restart
- Non-Steam installs via templates: Minecraft **Vanilla**, **Fabric** and **Bedrock** (bundled Java, no host setup)
- Manage multiple servers (Palworld, Core Keeper, Satisfactory, Unturned…)
- Role & permission checks for admin actions
- SQLite logging, JSON configuration
- Automatic SteamCMD download (if missing) into `src/steam/`
- Automatic runtime detection for Windows/Linux behavior
- Runs on Windows and Linux servers
- Keeps existing templates usable with OS-specific executable fallback
- Normalized template JSON schema across all `plugin_templates`
- Static WindowsGSM plugin import for creating reviewed DGSM templates without executing foreign C# code

---

## 📦 Installation

1. **Install Python 3.12**\
   [https://www.python.org/downloads/](https://www.python.org/downloads/)\
   On Windows, check **"Add Python to PATH"**. On Linux, install `python3` and `pip` via your distro package manager if needed.

2. **Download DGSM**

   - Click the green **Code** button → **Download ZIP**
   - Or clone:
     ```bash
     git clone https://github.com/meowztho/DGSM-Discord-Gameserver-Manager.git
     cd DGSM-Discord-Gameserver-Manager
     ```

3. **Install dependencies**

   ```bash
   pip install -r requirements.txt
   ```

4. **First run**\
   Simply start the bot:

   ```bash
   # from repository root
   python src/Main.py

   # or from inside src/
   python Main.py
   ```

   On first run, DGSM will:

   - Load values from `src/.env` (if present)
   - Auto-create `ENCRYPTION_KEY` in `src/.env` if missing
   - Start in UI-only mode if Discord env is incomplete
   - Load server entries from `src/server_config.json` (if present)

   After setup:

   - Manage templates in `src/plugin_templates/`
   - Add servers via `/addserver` (recommended) or directly in `src/server_config.json`
   - For a second server with the same template/app, set `instance_id` in `/addserver` (optional)
   - Backups are stored in `src/steam/backup`

---

## 🚀 Release Package (Code + Dist)

From `v2.0.1`, releases can include both:

- full source code (as before)
- prebuilt Windows package in `dist/DGSM/`

Version-specific changelogs are stored in [`docs/releases/`](docs/releases/); a
consolidated overview is in [`CHANGELOG.md`](CHANGELOG.md).
The release version lives in `src/version.py` (`__version__`). A release tag must
be `v<version>` (for example `v2.0.7`) and
`docs/releases/RELEASE_NOTES_v<version>.md` must exist; the Windows release
workflow checks both before it builds.

Start prebuilt version with:

```powershell
dist\DGSM\DGSM.exe
```

Important: keep the source tree next to `dist`, because runtime data stays in `src/`.

Runtime paths used by DGSM:

- `src/.env`
- `src/server_config.json`
- `src/server_pids.json`
- `src/web_ui_token.txt` (generated Web UI access token)
- `src/plugin_templates/`
- `src/steam/`
- `src/steam/steamcmd.exe` (Windows) or `src/steam/steamcmd.sh` (Linux)
- `src/steam/GSM/servers/`

---

## ⚙️ Discord Bot Setup

Before running DGSM with a real token, you must create a bot account in the Discord Developer Portal.

1. **Go to the Developer Portal**\
   [https://discord.com/developers/applications](https://discord.com/developers/applications)

2. **Create a new application**

   - Click **New Application**
   - Name it (e.g., `DGSM Server Manager`)

3. **Add a Bot User**

   - Go to **Bot** in the left menu
   - Click **Add Bot** → **Yes, do it!**
   - Enable these intents:
     - `PRESENCE INTENT`
     - `SERVER MEMBERS INTENT`
     - `MESSAGE CONTENT INTENT`
   - Reset token and copy it for `.env`

4. **Set Admin Channel ID**

   - In Discord, enable **Developer Mode** (Settings → Advanced)
   - Right-click your admin channel → **Copy Channel ID**
   - Add to `.env`

5. **Invite the bot to your server**

   - Go to **OAuth2 → URL Generator**
   - Under **SCOPES**, check:
     - `bot`
     - `applications.commands`
   - Under **BOT PERMISSIONS**, check:
     - `Send Messages`
     - `Embed Links`
     - `Read Message History`
     - `Use Slash Commands`
   - Copy the generated URL → open in browser → Authorize bot for your server.

6. **Create required roles**

   - In your Discord server settings, go to **Roles** and create:
     - **Admin** – for full bot control and all admin commands
     - **Player** – for basic usage such as viewing status, starting servers (if allowed)
   - Assign these roles to users accordingly. The bot checks these roles to determine command permissions.

---

## ⌨️ Optional CLI Commands

DGSM includes an optional command-style control layer that uses the same backend logic as Discord/UI actions.

- Discord remains the primary control path.
- CLI commands are available via Discord slash command `/cli`.
- The desktop UI exposes the same CLI commands inside the **Live Log** panel.
- No arbitrary shell execution is supported; only DGSM management commands are accepted.

Supported commands:

- `help`
- `list`
- `status [server]`
- `start <server>`
- `stop <server>`
- `restart <server>`
- `update <server>`
- `api <server> list`
- `api <server> <command> [arguments]`
- `refresh`

Examples:

```text
/cli command:"list"
/cli command:"status Palworld-main"
/cli command:"restart Palworld-main"
/cli command:"api Palworld-main save"
```

In desktop UI Live Log CLI bar:

```text
list
status Palworld-main
update Palworld-main
api Palworld-main list
api Palworld-main announce "Restart in 10 minutes"
```

API commands are read from the selected server's `rest_api.actions.commands`
allowlist. Discord `/cli`, Desktop UI and Web UI all use the same dispatcher.
Lifecycle operations such as start, stop, restart and update always remain DGSM
commands and cannot be redirected to a game REST API.

---

## 🖥️ Local Desktop UI (Addon)

DGSM includes a local desktop control window for Windows and Linux (PySide6 required) and an optional local browser UI.

- Starts automatically together with the bot
- Uses **PySide6 (Qt for Python)** with a modern dark Soft-UI style
- Uses the same backend logic as Discord commands
- Discord stays the main control path
- Includes card-based server controls and live console output
- Includes a compact CLI command bar inside the Live Log panel
- Reflects Discord-side command state changes in the desktop dashboard
- Settings changed in desktop UI are pushed to Discord status panel refresh
- Unsaved setting edits stay in the form until you press `SAVE CFG`
- Linux note: a graphical display/session is required for the UI window (headless servers can use Discord-only mode).
- Browser UI note: the web server is disabled by default, rejects non-local-network clients, and requires an access token.

Dependency note:

```bash
pip install -r requirements.txt
```

This installs `PySide6` for the desktop UI.

Environment toggle:

```env
DGSM_DESKTOP_UI_ENABLED=true
DGSM_WEB_UI_ENABLED=false
DGSM_WEB_UI_HOST=127.0.0.1
DGSM_WEB_UI_PORT=8765
DGSM_WEB_UI_LOCAL_NETWORK_ONLY=true
DGSM_WEB_UI_TOKEN=
```

Set it to `false` to disable the desktop window.

Set `DGSM_WEB_UI_ENABLED=true` to enable browser access. With the default host it is reachable only on the same machine:

```text
http://127.0.0.1:8765
```

For LAN access, bind it to the server's LAN IP or `0.0.0.0`:

```env
DGSM_WEB_UI_HOST=0.0.0.0
```

The request filter still allows only loopback, private LAN, and link-local client IPs by default.
Set `DGSM_WEB_UI_LOCAL_NETWORK_ONLY=false` to disable that client-IP filter.

The browser UI requires an access token for every `/api/*` request and every POST.
DGSM uses `DGSM_WEB_UI_TOKEN` when it is set and non-empty; otherwise it generates
a per-process token and writes it to `web_ui_token.txt` in the runtime directory
(`src/` in a source checkout). If that file cannot be written, the generated token
is valid for the current process only. The page asks for the token on first use,
keeps it in `sessionStorage`, and retries once after an HTTP 401. Scripts send
`Authorization: Bearer <token>` or `X-DGSM-Token: <token>`; missing or wrong
tokens get HTTP 401 with `WWW-Authenticate: Bearer`. Only `/`, `/index.html` and
`/logo.png` are public. Keep the token file out of version control and never paste
the token into logs or issues.

Optional: hide the separate console window while desktop UI is open:

```env
DGSM_HIDE_CONSOLE_WHEN_UI=true
```

Note: `DGSM_HIDE_CONSOLE_WHEN_UI` applies to Windows console behavior.

---

## 📊 Resource Metrics & REST API Bridge

The Desktop UI and Web UI show resources caused by DGSM and its managed game
servers instead of general host utilization:

- **DGSM**: CPU usage and resident memory of the bot process
- **Game Servers**: combined CPU usage and resident memory of managed server processes
- **Server I/O**: combined process disk read/write throughput
- **Players**: active/max players reported by enabled and currently available REST APIs
- **Running**: running server instances compared with configured instances
- **DGSM Uptime**: runtime of the current DGSM process

Running server cards additionally show their own CPU, RAM and disk-I/O values.
One bounded process scan is shared and briefly cached, so opening Desktop and Web
views does not continuously rescan processes. REST polling also uses caching and
error backoff to avoid overloading game APIs.

REST integration is optional per server. A missing configuration, or
`rest_api.enabled: false`, leaves normal installation, startup, monitoring and
Discord operation unchanged. When enabled, clicking a server card can reveal
configured API values such as players, FPS, uptime or version.

REST commands require the additional `rest_api.actions.enabled: true` switch and
an explicit command allowlist. They can then be called through the same dispatcher
from Discord `/cli`, the Desktop Live Log, or the Web UI:

```text
api Palworld-main list
api Palworld-main announce "Restart in 10 minutes"
api Palworld-main save
```

DGSM does not provide arbitrary HTTP or shell execution. API commands are limited
to configured relative POST paths, bounded typed arguments and the server's
existing authentication. Lifecycle operations such as start, stop, restart,
update, install and delete remain DGSM commands and continue through the existing
Discord-aware server manager, PID tracking and logging paths.

Templates may contain disabled example REST values. They are inert until both the
server API and, separately, its action allowlist are enabled. Keep game REST APIs
on localhost or a trusted LAN. See
[`docs/REST_API_BRIDGE.md`](docs/REST_API_BRIDGE.md) for the configuration schema,
Palworld examples and safety rules.

---

## 🛠️ Build Windows EXE

Use the included build script:

```powershell
build.bat
```

The script:

- checks the Python interpreter, reads the release version from `src/version.py`
  and prints `[BUILD] Version: <x>`; it stops with an error when the version is
  missing or unreadable
- builds `dist/DGSM/DGSM.exe` with PyInstaller
- embeds `src/Logo.ico` as executable icon
- keeps runtime path logic aligned with `src/`
- ensures required runtime folders exist (`src/steam/GSM/servers`, `src/plugin_templates`)

The Windows release workflow (`.github/workflows/build.yml`) runs on `v*.*.*` tag
pushes and manual dispatch. On a tag push it checks that the tag equals `v` +
`src/version.py` and that `docs/releases/RELEASE_NOTES_v<version>.md` exists,
then runs `tests/run_isolated.py` on Python 3.12, builds with `build.bat`, and
uploads `dist/DGSM/` as the `DGSM` artifact.

---

## 📷 Screenshots

| Main Menu | Server Status |
| --------- | ------------- |
|![Main Menu](docs/bot_ui.png)|![Server Status](docs/bot_status.png)|
|![Server Status](docs/slashcommand.png)|![Server Status](docs/full.png)|
<img src="docs/GUI..png" alt="Main Bot UI" width="75%">

---

## 📥 SteamCMD Setup

Some servers require SteamCMD to install or update.

1. DGSM supports these SteamCMD locations:

   - `steam/steamcmd.exe` (Windows) or `steam/steamcmd.sh` (Linux) relative to `Main.py`
   - Path from env variable `STEAMCMD_PATH`
   - Any SteamCMD available in your system `PATH`

2. If SteamCMD is not found, DGSM can auto-download it to `src/steam/` using:

   - `STEAMCMD_DOWNLOAD_URL` from `src/.env`
   - default (Windows): `https://steamcdn-a.akamaihd.net/client/installer/steamcmd.zip`
   - default (Linux): `https://steamcdn-a.akamaihd.net/client/installer/steamcmd_linux.tar.gz`

3. Optional: set `STEAMCMD_PATH` in `src/.env`, for example:

   ```env
   STEAMCMD_PATH=C:\\Tools\\SteamCMD\\steamcmd.exe
   ```

   Linux example:

   ```env
   STEAMCMD_PATH=/opt/steamcmd/steamcmd.sh
   ```

4. If `STEAMCMD_DOWNLOAD_URL` is empty, DGSM chooses the correct default automatically based on OS.

---

## 💾 Backup & Restore

DGSM supports Discord-driven backups and restores.

- Default backup folder: `src/steam/backup`
- Create backup: `/createbackup name:<server>`
- Restore backup: `/restorebackup name:<server> backup_file:<file.zip> overwrite:<true|false>`
- Backup selection supports files from `src/steam/backup` (and legacy `src/backups` if present)
- Bot responses show short backup paths like `/steam/backup/<file>.zip` (no full absolute path)
- UI updates automatically after backup/restore and does not stay stuck on "Backup running"
- Restore validates and fully extracts the archive in a separate staging directory
  before replacing the target. Invalid archives leave the existing server data intact.
- With `overwrite=true`, the previous directory is retained as a sibling recovery
  folder; the result reports its path. Keep enough free disk space for both copies.
- Restore requires a stopped server. Removal aborts if stopping or the requested
  pre-removal backup fails. Incompatible operations on the same server are rejected
  in the backend, including requests from CLI and Web.

---

## Configuration File Reference

DGSM reads and writes its runtime config in `src/server_config.json`.

### 1. `src/server_config.json`

```json
{
  "log_retention_days": 7,
  "server_paths": {
    "Palworld-main": {
      "app_id": "2394010",
      "executable": "PalServer.exe",
      "instance_id": "Palworld-main",
      "username": "steam_user_optional",
      "password": "gAAAA...encrypted..."
    }
  }
}
```

Fields used by the bot:

- `log_retention_days`: retention for action logs in SQLite.
- `server_paths.<name>.app_id`: required Steam AppID.
- `server_paths.<name>.executable`: optional executable file name.
  DGSM resolves this OS-aware (for example Linux can auto-try alternatives if template still contains `.exe`).
- `server_paths.<name>.instance_id`: optional instance folder key. `/addserver` can set this explicitly, otherwise it is generated automatically.
- `server_paths.<name>.install_dir`: optional custom serverfiles path (absolute or relative to `src/`).
- `server_paths.<name>.username` / `password`: optional Steam login. Password is encrypted in config.

### 2. `src/plugin_templates/<TemplateName>/`

Each template folder normally contains:

- `config.json`: install/update metadata like `app_id`, update flags and optional Steam credentials.
  `executable` is optional.
  Optional OS overrides: `executable_windows` and `executable_linux`.
- `server_settings.json`: copied into the server instance and used for runtime options.
  If no executable is configured, DGSM auto-detects a start file after install/start and writes hints back.

Behavior summary:

- If a template comes without `executable`, it is accepted.
- DGSM automatically detects a suitable start file on Windows/Linux and writes it back as a hint.
- You can still set `executable_windows` / `executable_linux` explicitly for exact control.

#### WindowsGSM plugin import

DGSM can statically inspect a WindowsGSM `.cs` file, ZIP archive, GitHub repository,
or local plugin folder and create a normalized template. Use **Import WindowsGSM Plugin**
in the Desktop/Web tools or the admin-only Discord command `/importwgsm`.

- SteamCMD plugins with an App ID and start path become normal DGSM templates.
- C# code is never compiled or executed. DGSM keeps its own install/update/start/stop logic.
- Custom installers become blocked review templates and require a reviewed native `install.py`.
- `windowsgsm_import.json` records the source hash, extracted fields, compatibility, and warnings.
- Discord and Web imports accept public HTTPS URLs only; local paths are Desktop UI only.

See [`docs/WINDOWSGSM_IMPORT.md`](docs/WINDOWSGSM_IMPORT.md) for the compatibility rules and workflow.

The optional REST bridge, resource metrics and API command allowlist are documented
in [`docs/REST_API_BRIDGE.md`](docs/REST_API_BRIDGE.md).

Template schema (normalized):

```json
{
  "app_id": "2394010",
  "executable": "PalServer.exe",
  "executable_windows": "",
  "executable_linux": "",
  "auto_start": false,
  "auto_update": true,
  "auto_restart": true,
  "stop_time": "05:00",
  "restart_after_stop": false,
  "parameters": []
}
```

Runtime option fields (also written into each instance's `server_settings.json`):

- `auto_start`: start this server automatically when DGSM boots (default `false`).
- `auto_update`: run an update before every start (Steam apps only).
- `auto_restart`: restart automatically if the process crashes.
- `stop_time`: daily stop time `HH:MM` (empty disables the scheduled stop).
- `restart_after_stop`: restart again after the scheduled daily stop.

Older templates/instances without `auto_start` keep working — the field defaults to `false` and is added automatically the next time the file is written.

#### Non-Steam templates (Minecraft)

`app_id` doubles as the install provider. A purely numeric `app_id` uses SteamCMD;
a letter-based `app_id` selects a built-in non-Steam installer instead:

| `app_id` | Installs |
| --- | --- |
| `minecraft_vanilla` | Official Minecraft Java server + matching Temurin JRE |
| `minecraft_fabric` | Fabric server launcher + server jar + matching Temurin JRE |
| `minecraft_bedrock` | Official Bedrock dedicated server (no Java needed) |
| `custom_url` | Generic: download any server from a direct URL (zip/tar.gz/.exe/.jar) |

For anything with custom install logic, a template can also ship an `install.py`
(see *Custom plugins* below) — that is how the bundled **Hytale** template works.

The Minecraft templates set `auto_update: false` and bundle their own Java runtime into
`serverfiles/jre`, so nothing has to be installed on the host. The required Java
version is read from Mojang's version manifest, so new Minecraft releases get a
matching JRE automatically. Add one with `/addserver template:MinecraftFabric` (or `MinecraftVanilla` / `MinecraftBedrock`).

##### Generic download installer (`custom_url`)

For any non-Steam server that is published as a direct download (for example a
future **Hytale** server build, or any game that ships a `.exe`/`.jar`/archive),
use the `custom_url` provider. The download details live in a `dgsm_install.json`
inside the template folder; `/addserver` copies it verbatim into the instance.

```json
{
  "download_url": "https://example.com/server-win.zip",
  "archive": "auto",
  "strip_top_level": false,
  "filename": "",
  "java": false,
  "java_major": "",
  "eula": false
}
```

- `archive`: `auto` (detect by URL extension) / `zip` / `targz` / `none` (single file).
- `strip_top_level`: drop a single wrapping folder inside the archive.
- `filename`: target name for a single-file download (defaults to the URL's name).
- `java` / `java_major`: provision a Temurin JRE into `serverfiles/jre` (for `.jar` servers).
- `eula`: also write a Minecraft-style `eula.txt`.

##### Custom plugins (`install.py`)

For non-Steam servers with their own install logic, a template can include an
`install.py` next to its `config.json`. If present, DGSM runs its
`install(serverfiles, ctx)` on install/update instead of the built-in providers —
a universal, self-contained plugin model (similar to WindowsGSM, but a short
Python function instead of a C# class, and no core changes required).

`ctx` provides stable helpers: `log`, `is_windows()`, `download(url, dest)`,
`http_get_bytes/json(url)`, `extract_zip_file/bytes(...)`, `ensure_jre(dir, major)`,
`write_eula(dir)`, and `run_logged(cmd, cwd, timeout, prefix) -> (rc, lines)`
(streams a tool's output to the log — handy for device-login flows).

```python
# plugin_templates/MyGame/install.py
def install(serverfiles, ctx):
    ctx.download("https://example.com/server.zip", serverfiles + "/server.zip")
    ctx.extract_zip_file(serverfiles + "/server.zip", serverfiles)
    return "MyGame installed"
```

A fully commented starter template lives in `plugin_templates/ExampleCustomGame/`
(copy it, adjust `install.py` + `config.json`, remove the placeholder guard).

##### Hytale (bundled `install.py` plugin)

The bundled `Hytale` template is an `install.py` plugin (logic ported from
[WindowsGSM.Hytale](https://github.com/Raziel7893/WindowsGSM.Hytale)). On
`/addserver template:Hytale` or **Update**, DGSM provisions Java 25, fetches the
official downloader and runs it, **streaming the device-login URL to the log**.

1. `/addserver template:Hytale` → DGSM sets up Java + downloader and starts it.
2. Open the printed login URL (also in `HYTALE_SETUP.txt`), log in with your
   Hytale account. The downloader then fetches `Hytale.zip` and caches credentials.
3. Press **Update** → DGSM extracts `Server/` + `Assets.zip`. Future updates run
   headless (no login).

Start command: `java -jar Server/HytaleServer.jar --assets Assets.zip --bind <IP>:5520`
(port **5520/UDP**). Adjust the jar name in the template if the official build differs.

### 3. `server_settings.json` per server instance

Typical locations:

- Legacy layout: `src/steam/GSM/servers/<app_id>/serverfiles/server_settings.json`
- Instance layout: `src/steam/GSM/servers/<app_id>/instances/<instance_id>/serverfiles/server_settings.json`

It holds the same runtime option fields as the template (`auto_start`, `auto_update`,
`auto_restart`, `stop_time`, `restart_after_stop`) plus `executable` and `parameters`.
These are editable from Discord (`/cli`, settings), the desktop UI and the web UI.

Notes:

- Keep backups before manual edits.
- JSON must be valid.
- `auto_start` takes effect on the next DGSM start; check the log for `[AUTO-START]` lines.

---

## Project Scope & Design Philosophy

DGSM is **not a web-based game server panel**.

Tools like PufferPanel or Pterodactyl focus on managing servers through a web UI
and assume that administrators are available and have panel access.

DGSM solves a different problem:

In many guilds or communities, the server owner is often offline.
When a server crashes or is stopped, players usually cannot restart it
without waiting for an admin or requesting RDP / panel access.

DGSM treats **Discord as the primary control plane**:

- Discord is the main interface, not an add-on
- Role-based access is handled through Discord roles
- Trusted players can start stopped servers without web panel access
- No exposed web UI is required
- Headless operation is fully supported

A local desktop UI exists, but it is optional and uses the same backend logic.
Discord remains the authoritative control interface by design.

Shared behavior belongs to the backend: `server_manager.py` owns process lifecycle
and recovery, `steam_integration.py` owns update orchestration, and
`server_service.py` provides the administrative workflows consumed by Discord,
Desktop and Web. `runtime_status.py` provides shared task ownership and operation
status. Nested calls in the same task (such as install → update → start) retain
ownership; another task cannot start a competing operation. This exclusion also
covers legacy server names that resolve to the same or overlapping
storage directories. Independent instance directories can operate separately.
Long-running workers are drained before ownership is released on cancellation.
A custom installer that
exceeds its deadline may therefore keep the server busy until its worker exits.

Discord acknowledgements and panel presentation remain adapter responsibilities.
Every panel replacement uses the same per-channel, serialized **purge → post**
sequence, including startup, reconnect, scheduled refreshes and local UI requests.
Both Discord and UI-only startup compose the same server monitor. PID recovery
validates the process instance and configured server path; legacy PID-only records
are accepted only when the process can independently be matched to that server.

Run regression tests without touching an installed DGSM instance:

```powershell
py -3 tests/run_isolated.py
```

The runner copies source and tests into a temporary workspace, without runtime
configuration, credentials or game data. It blocks live network/process actions
and writes outside that workspace, and retains its test log there. These tests do
not establish live Discord or WindowsGSM compatibility.

---

## FAQ

### Why not use an existing panel like PufferPanel or Pterodactyl?
Those panels are web-UI–centric and designed for administrators.
DGSM focuses on Discord-first workflows where trusted players
can start or manage servers without panel access.

### Is DGSM a replacement for web-based panels?
No. DGSM targets a different use case.
It complements environments where Discord is already the main coordination tool.

### Why Discord instead of a web UI?
Because players are already on Discord.
DGSM removes the need for RDP sessions, panel logins, or exposing web interfaces.

### Is a local UI required?
No. The desktop UI is optional.
DGSM can run fully headless with Discord as the only interface.

### Is Linux supported?
Linux support has been added recently and works in current tests,
but it is not yet widely battle-tested.
Feedback from Linux users is welcome.

### Why are some messages mixed German and English?
Localization cleanup is planned.
Functionality currently has priority over full translation consistency.


---


## 💖 Support this project

If DGSM saves you time or helps you run your servers, please consider supporting development:

- [**GitHub Sponsors**](https://github.com/sponsors/meowztho)
- [**Paypal**](paypal.me/farrnbacher)

---

## 📜 License

MIT – see [LICENSE](LICENSE) for details.

