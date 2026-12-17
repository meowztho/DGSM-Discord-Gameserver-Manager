# AGENTS.md

DGSM (Discord Gameserver Manager) manages dedicated game servers primarily from
Discord on Windows and Linux. Discord is the main control plane; the desktop UI,
web UI, REST bridge and `/cli` are optional adapters over the same backend.
`README.md` is the user-facing source of truth (sections: Installation, Build
Windows EXE, Project Scope & Design Philosophy); deep dives live in `docs/`.

## Layout
- `src/` – flat module set, imported by bare module name with `src/` on `sys.path`.
- `src/Main.py` – entry point. Runs the Discord bot when `DISCORD_TOKEN` and
  `DISCORD_CHANNEL` are set, otherwise the UI-only mode.
- `src/version.py` – single source of truth for the release version
  (`__version__`, alias `VERSION`); no imports, no file reads.
- `tests/` – `unittest` modules (`test_*.py`); `tests/run_isolated.py` is the only
  supported test entry point.
- `build.bat` – local PyInstaller build to `dist/DGSM/DGSM.exe` (`--onedir`,
  `--paths src`, icon `src/Logo.ico`, DLL cleanup); prints `[BUILD] Version: <x>`
  from `src/version.py` and fails when that value is missing or unreadable.
- `.github/workflows/build.yml` – Windows release workflow: `push` on `v*.*.*`
  tags and `workflow_dispatch`; Python 3.12; release gate on tag pushes (tag ==
  `v` + `src/version.py`, `docs/releases/RELEASE_NOTES_v<version>.md` present);
  `tests/run_isolated.py`; `build.bat`; uploads `dist/DGSM/` as artifact `DGSM`.
- `docs/` – `REST_API_BRIDGE.md`, `WINDOWSGSM_IMPORT.md`, `releases/`.
- `requirements.txt` – runtime/build dependencies; `.env.example` – env template.
- Python 3.12 (README Installation, `build.bat`, release workflow).
- No linter, formatter or type-checker is configured (no `pyproject.toml`,
  `setup.cfg`, `.flake8`, `ruff.toml`, `mypy.ini` or pre-commit config);
  `requirements.txt` lists py-cord, python-dotenv, cryptography, psutil, pydantic,
  certifi, pre-commit and PySide6.

## Commands
- Install: `pip install -r requirements.txt`
- Run: `python src/Main.py` from the repository root
- Tests (all): `py -3 tests/run_isolated.py`
- Tests (one module): `py -3 tests/run_isolated.py test_rest_bridge.py`
- Build: `build.bat` (Windows) → `dist/DGSM/DGSM.exe`
- Release: tag `v<version>` matching `src/version.py` and add
  `docs/releases/RELEASE_NOTES_v<version>.md`; CI enforces both on tag pushes.

## Ownership (put a change in the module that owns the behavior)
| Module | Owns |
| --- | --- |
| `server_manager.py` | Process lifecycle and recovery: start/stop/restart, monitor loop, auto-start, PID recovery, graceful shutdown, process matching. |
| `runtime_status.py` | Operation gate `server_operation()` (one owning task per server and overlapping filesystem root, same-task nesting allowed) and operation status. |
| `server_service.py` | Administrative workflows used by all adapters: add/remove server, templates, backup/restore, config and settings updates. |
| `steam_integration.py` | SteamCMD resolution/download and update orchestration (`run_update`). |
| `paths.py` | Server filesystem layout (`app_id`, `instance_id`, `install_dir`) and the `SERVER_PATHS`/`SERVER_CONFIGS` maps. |
| `config_store.py` | `src/server_config.json` load/save (atomic replace + write-only `.bak`), config cache, DB and template paths. Schema error logs contain loc/msg/type only, never `input_value`. |
| `security.py` | Fernet encryption/decryption of sensitive `.env` values and stored passwords (`ENCRYPTION_KEY`). `ensure_env_values` manages `DISCORD_TOKEN`, `DISCORD_CHANNEL`, `DISCORD_GUILD`, `DISCORD_FREE_CHANNEL`, `DOMAIN`, `ADMIN_CHANNEL`: encrypts plaintext, keeps exactly one `KEY=gAAAA...` line per key (last duplicate wins, comments and foreign keys kept, idempotent), reads `.env` as `utf-8-sig`, accepts an optional `export` prefix, and logs read/decrypt failures as warnings without values (values stay empty, file untouched). |
| `context.py` | `.env` loading, logging setup (`bot.log`), Discord `bot` object, role check (`Admin`, `Player`). |
| `app_paths.py` | `runtime_base_dir()` – the single owner of the runtime data root. |
| `version.py` | Release version string (`__version__`, alias `VERSION`); must match the Git tag and release notes file. |
| `ui_runtime.py` | Shared local-UI runtime for desktop and web UI: live log buffer (`live_log_lines`) and handler, `bot.log` bootstrap (last 260 lines), logo lookup, Discord refresh callback/scheduling, CLI bridge (`run_cli_user_command`). |
| `db.py` | SQLite action log (`server_logs.db`). |
| `template_utils.py` | Template/settings schema normalization and parameter parsing. |
| `pidcache.py` | PID cache with process identity (pid, create time, executable). |
| `platform_utils.py` | OS detection and path normalization. |
| `custom_install.py` | Non-Steam installers (Minecraft providers, `custom_url`, `install.py` plugins). |
| `wgsm_import.py` | Static WindowsGSM C# plugin import (never compiles or runs foreign code). |

Adapters translate a surface and call the owners; lifecycle, update, backup or
gate logic does not belong here:
- `commands.py` – Discord slash commands; `ui.py` – Discord status panel and
  button views (per-channel serialized purge → post).
- `desktop_ui.py` – optional PySide6 desktop UI (`DGSM_DESKTOP_UI_ENABLED`); keeps
  its private internals and exposes public adapter aliases for `web_ui.py`, and
  reuses `ui_runtime` (its `_bootstrap_log_lines` reads `bot.log` from
  `runtime_base_dir()`).
- `web_ui.py` – optional local HTTP UI (`DGSM_WEB_UI_ENABLED`, off by default,
  local-network client filter, token auth for `/api/*` GETs and all POSTs). Token
  comes from `DGSM_WEB_UI_TOKEN`, otherwise generated per process into
  `web_ui_token.txt` under `runtime_base_dir()`. Uses only public `desktop_ui`
  adapters plus `ui_runtime`, never private `desktop_ui._*` attributes.
- `rest_bridge.py` – optional REST polling and allowlisted API actions.
- `cli_commands.py` – shared `/cli` dispatcher used by Discord, desktop and web.

## Constraints
- Secrets: `src/.env` stores sensitive values encrypted (`gAAAA...`,
  `ENCRYPTION_KEY`); passwords in `server_config.json` are encrypted too, and the
  Web UI access token is a secret. Never print, log, commit or quote them, and do
  not copy `.env` content into reports.
- Runtime data stays under `src/` (`.env`, `server_config.json`, `server_pids.json`,
  `plugin_templates/`, `steam/`, `server_logs.db`, `bot.log`, `web_ui_token.txt`)
  resolved via `app_paths.runtime_base_dir()`. Keep the source tree next to `dist/`.
- Web UI request gates: local-network guard (403) first; `/api/*` GETs and all
  POSTs then require the token (`Authorization: Bearer <token>` or
  `X-DGSM-Token: <token>`, compared with `hmac.compare_digest`) and fail with 401
  JSON `{"ok": false, "message": "Unauthorized"}` plus `WWW-Authenticate: Bearer`.
  POSTs additionally require `Content-Type: application/json` (415) and a
  same-origin or absent `Origin` (403) before the JSON body is parsed. Only `/`,
  `/index.html` and `/logo.png` are public, and the token value is never logged.
- Logging uses the `RotatingFileHandler` configured in `context.py` (`bot.log`,
  10 MB × 5).
- Never touch a live or installed DGSM instance. On this machine the productive
  instance is at `C:\Users\sebif\DGSM` (operator-provided path, outside this
  checkout). Tests run only through `tests/run_isolated.py`: it copies `src/*.py`
  and `tests/*.py` (no `.env`, configs, PID caches or game data) into a temp
  workspace, strips `DGSM_*`/Discord/secret env vars (including
  `DISCORD_FREE_CHANNEL`), and blocks network, process control and writes outside it.
- Discord behavior and UI acceptance surfaces are product behavior: do not change
  them without an explicit task.
- Known legacy behavior (unchanged): a schema error in one `server_config.json`
  entry resets the in-memory config to defaults, the `.bak` is written but never
  read, and `config_store.get_config_value` lets `InvalidToken` from a corrupt
  stored password propagate.
- Ignored local artifacts (never add to diffs): `dist/`, `build/`, `*.spec`, `lib/`,
  `bandit_report.json`, `.env`, `src/steam/`, `src/server_config.json`,
  `src/server_pids.json`, `src/web_ui_token.txt`, `*.db`.

## Conventions and done
- Make the smallest change in the owning module; match the wording around you
  (messages and UI text are mixed German/English; localization cleanup is planned).
- Add or adapt a `tests/test_*.py` module for behavior you change.
- Done: `py -3 tests/run_isolated.py` passes, no secrets or ignored artifacts in
  the diff, product behavior documented in `README.md`/`docs/` where it changed.
- Version bumps update `src/version.py` and add
  `docs/releases/RELEASE_NOTES_v<version>.md`; the release tag must be
  `v<version>`.
