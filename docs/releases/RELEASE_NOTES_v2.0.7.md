# DGSM v2.0.7 Release Notes

Release date: 2026-12-17

## Highlights

- Release-readiness hardening across credentials, Web UI, process lifecycle,
  configuration storage, CI and documentation.
- Discord command/status-panel behavior and UI acceptance surfaces are unchanged.
- Includes the REST API bridge, Palworld REST template and static WindowsGSM plugin
  import from the v2.0.4 feature set.

## Security and Credentials

- `.env` values for `DISCORD_TOKEN`, `DISCORD_CHANNEL`, `DISCORD_GUILD`,
  `DISCORD_FREE_CHANNEL`, `DOMAIN` and `ADMIN_CHANNEL` are stored encrypted with
  Fernet (`gAAAA...`) and migrated from plaintext on first write; the separate
  `ENCRYPTION_KEY` is generated or loaded from the environment/`.env` file.
- Encrypted `.env` persistence is idempotent: one canonical `KEY=gAAAA...` line per
  key, duplicate collapse, optional `export` prefix accepted, comments and foreign
  keys preserved, UTF-8 BOM-safe reads, and atomic fsync-backed replacement.
- `.env` read/decrypt failures and configuration schema errors are logged without
  secret values or `input_value`.
- Web UI request gates: local-network check first; `/api/*` GETs and all POSTs require
  the per-process token (`Authorization: Bearer` or `X-DGSM-Token`, compared with
  `hmac.compare_digest`); POSTs require `application/json` and a same-origin or
  absent `Origin`. Only `/`, `/index.html` and `/logo.png` are public.
- Web UI token comes from `DGSM_WEB_UI_TOKEN` or is generated per process into the
  ignored `web_ui_token.txt`; it is never logged.
- Removed the unused `fritzconnection` dependency and `FRITZBOX_*` environment
  template entries.

## Process Lifecycle and Recovery

- Unified lifecycle admission (`server_operation`) prevents overlapping
  start/stop/restart/update/backup/restore operations for the same server or
  filesystem root.
- PID cache entries store process identity (PID, creation time, executable).
  Recovery validates identity and server path before adopting a process; dead or
  reused PIDs are logged and ignored. Recovery covers both a still-running server
  and a server that exited while DGSM was stopped.
- `auto_start` runs only for configured servers that were not recovered as already
  running.
- Stopping a single game server sends a graceful `CTRL_BREAK_EVENT` to that server,
  waits with a bounded timeout, then falls back to terminate/kill for that server
  process tree only. DGSM Main and other game servers keep running.
- DGSM Main shutdown behavior is unchanged: a hard exit of Main does not kill
  managed game servers, and they are reattached or auto-started on the next start.
- Restore validates backup content before replacing data and keeps the recovery
  copy. SteamCMD updates report their actual state, including real parallel-job
  errors.

## UI and Runtime

- Desktop UI and Web UI share `ui_runtime` for live log lines, `bot.log` bootstrap,
  logo lookup, Discord refresh scheduling and the shared `/cli` bridge.
- Web UI uses only public Desktop UI adapters instead of private `desktop_ui._*`
  attributes.
- Runtime data root is owned by `app_paths.runtime_base_dir()`; `bot.log` rotates
  at 10 MB with 5 backups.
- Desktop and Web UI remain optional local addons and do not change Discord post
  or purge behavior.

## WindowsGSM Plugin Import

- The importer remains a one-way onboarding step: it reads WindowsGSM C# as text
  and creates native DGSM templates. C# is never compiled, loaded, copied into the
  template or executed.
- SteamCMD plugins with a numeric App ID, start path and no custom
  `Install()`/`Update()` are converted to normal DGSM Steam templates.
- Custom/non-Steam installers become blocked review templates until a reviewed
  native DGSM `install.py` adapter is supplied. The original WindowsGSM plugin is
  not required for operation.
- `windowsgsm_import.json` records source hash, extracted fields, compatibility and
  warnings as audit metadata only. Remote imports use public HTTPS, bounded
  downloads and bounded archive/source sizes.

## REST API Bridge and Templates

- The generic REST bridge keeps GET polling and disabled-by-default command
  allowlists; API lifecycle endpoints such as stop and shutdown remain rejected.
- Palworld REST template settings remain disabled until explicitly configured;
  Discord status output is unchanged.
- REST summary formatting preserves numeric zero values and documented player
  aliases.
- Preserved and normalized the existing templates for 7 Days to Die, Rust and
  Valheim.

## Build, CI and Tests

- `src/version.py` is the single source of truth for the release version.
- `.github/workflows/build.yml` runs on `v*.*.*` tag pushes and manual dispatch;
  tag pushes are gated on tag == `v<version>` and the matching
  `docs/releases/RELEASE_NOTES_v<version>.md`, then run the isolated suite, build
  with `build.bat` and upload `dist/DGSM/` as artifact `DGSM`.
- `build.bat` prints the version from `src/version.py`, fails when it is missing or
  unreadable, and cleans incompatible DLLs that can shadow the Qt runtime.
- `tests/run_isolated.py` is the single supported test entry point; it copies only
  source/test modules into a temporary workspace, strips DGSM/Discord/secret
  environment variables and blocks network, process control and writes outside it.
- Regression coverage includes Discord compatibility flows, Web UI guards, env
  security, lifecycle/restore safety, PID recovery, fault injection, bounded
  logging, performance and release metadata (244 tests; one host-dependent skip).

## Upgrade Notes

- Back up `src/.env`, `src/server_config.json` and `src/server_logs.db` before the
  first start with this version.
- The first start migrates and canonicalizes sensitive `.env` values. Keep existing
  `.env`, server configuration, PID cache and `src/steam/` data when updating.
- Keep the `src/` directory next to `dist/`; runtime data stays under `src/`.
- Discord post/purge and UI acceptance behavior are intentionally unchanged.
