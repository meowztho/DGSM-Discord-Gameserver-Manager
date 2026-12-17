# Changelog

All notable changes to DGSM are documented in this file. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and releases follow
[Semantic Versioning](https://semver.org/).

Detailed per-release notes live in [`docs/releases/`](docs/releases/). The release
version is defined in [`src/version.py`](src/version.py); a release tag must be
`v<version>` and match `docs/releases/RELEASE_NOTES_v<version>.md`.

## [2.0.7] - 2026-12-17

### Highlights

- Release-readiness hardening across credentials, Web UI, process lifecycle,
  configuration storage, CI and documentation.
- Discord command/status-panel behavior and UI acceptance surfaces are unchanged.
- Includes the REST API bridge, Palworld REST template and static WindowsGSM plugin
  import from the v2.0.4 feature set.

### Added

- Central version metadata in `src/version.py` and a Windows release workflow
  (`.github/workflows/build.yml`) that gates tag pushes on tag/version/release-notes
  consistency, runs the isolated suite, builds `dist/DGSM/` and uploads the
  artifact.
- Web UI token authentication for `/api/*` GETs and all POSTs, with
  `Authorization: Bearer` or `X-DGSM-Token`, constant-time comparison, a
  per-process token file and a local-network guard.
- Shared `ui_runtime` for live log lines, `bot.log` bootstrap, logo lookup,
  Discord refresh scheduling and the `/cli` bridge used by the Desktop and Web UI.
- Unified lifecycle admission (`server_operation`) for start, stop, restart,
  update, backup and restore, including per-server and overlapping-root locking.
- PID cache entries store process identity (PID, creation time, executable), and
  recovery validates identity and server path before adopting a process.
- Regression coverage for Discord compatibility flows, Web UI guards, encrypted
  env persistence, lifecycle/restore safety, PID recovery, fault injection,
  bounded logging, performance and release metadata.
- Test hardening against false greens: the isolated runner fails when zero tests
  are collected, Admin role checks and bot event/task-loop registrations are
  asserted after import, and the real stop path, WindowsGSM review guard, REST
  snapshots, cache expiry and Web UI payload forwarding are exercised.

### Changed

- Desktop and Web UI share `ui_runtime`; the Web UI uses only public
  `desktop_ui` adapters instead of private `desktop_ui._*` attributes.
- Runtime data root is owned by `app_paths.runtime_base_dir()`; `bot.log` rotates
  at 10 MB with five backups.
- Restore validates backup content before replacing data and keeps the recovery
  copy.
- SteamCMD updates report their actual state, including real parallel-job errors.
- `build.bat` prints the version from `src/version.py`, fails when it is missing
  or unreadable, and removes incompatible DLLs that can shadow the Qt runtime.

### Fixed

- SteamCMD update no longer claims a parallel job when none is running.
- REST summary formatting preserves numeric zero values and documented player
  aliases.
- Web clients disconnecting during a response no longer produce repeated
  exception traces.
- Desktop settings fields are no longer reloaded by every status refresh.
- Deferred Discord button responses are completed through their original
  interaction.
- A server that died while DGSM was stopped is not adopted on recovery; it is
  started fresh when `auto_start` is enabled.

### Security

- Sensitive `.env` values (`DISCORD_TOKEN`, `DISCORD_CHANNEL`, `DISCORD_GUILD`,
  `DISCORD_FREE_CHANNEL`, `DOMAIN`, `ADMIN_CHANNEL`) are stored encrypted with
  Fernet (`gAAAA...`) and migrated from plaintext; `ENCRYPTION_KEY` is generated
  or loaded from the environment/`.env`.
- Encrypted `.env` persistence is idempotent: one canonical line per key,
  duplicate collapse, optional `export` prefix, preserved comments and foreign
  keys, UTF-8 BOM-safe reads and atomic fsync-backed replacement.
- `.env` read/decrypt failures and configuration schema errors are logged without
  secret values or `input_value`.
- The Web UI token is never logged; only `/`, `/index.html` and `/logo.png` are
  public. POSTs require `application/json` and a same-origin or absent `Origin`.
- WindowsGSM C# is parsed as text and never compiled, loaded, copied into a
  template or executed. Remote imports require public HTTPS, bounded downloads
  and bounded archive/source sizes.

### Removed

- Unused `fritzconnection` dependency and `FRITZBOX_*` environment template
  entries.
- Unused operation status and metrics helpers.
- Stdlib-only performance tests that could not detect a DGSM regression.

### Upgrade Notes

- Back up `src/.env`, `src/server_config.json` and `src/server_logs.db` before the
  first start with this version.
- The first start migrates and canonicalizes sensitive `.env` values. Keep the
  existing `.env`, server configuration, PID cache and `src/steam/` data when
  updating.
- Keep the `src/` directory next to `dist/`; runtime data stays under `src/`.
- Discord post/purge and UI acceptance behavior are intentionally unchanged.

## [2.0.4] - 2026-07-10

### Added

- Generic REST API bridge with read polling, short caching and disabled-by-default
  command allowlists.
- Palworld REST template configuration with disabled dummy endpoints for `info`,
  `metrics`, `players` and `settings`.
- Static WindowsGSM plugin importer that converts SteamCMD plugins into native
  DGSM templates and blocks custom installers for review.
- Resource metrics for DGSM, aggregated game servers and per-server CPU, RAM and
  disk I/O, plus API player counts.
- Shared `/cli` API dispatch for Discord, Desktop UI and Web UI.

### Changed

- Desktop and Web UI server cards can show REST summary data when available.
- Discord lists start/stop buttons first and groups update buttons afterwards.
- Desktop layout uses a compact two-row header and preserves unsaved settings
  fields across status refreshes.
- Web UI mirrors the Desktop UI REST summary behavior.

### Security

- REST lifecycle endpoints such as stop and shutdown are always rejected.
- WindowsGSM C# is never compiled or executed; remote imports require HTTPS,
  public hosts and bounded downloads.
- REST actions stay disabled until explicitly configured.

### Build and Robustness

- `build.bat` includes the PyInstaller hidden import for `pkg_resources.extern`.
- Server settings readers tolerate UTF-8 files with or without BOM.
- REST summary formatting preserves numeric zero values.
- REST polling uses conservative caching and error backoff.
- Web clients disconnecting during a response no longer produce repeated
  exception traces.

## [2.0.3] - 2026-02-24

### Added

- Optional CLI layer with Discord slash command `/cli` and a CLI input bar in the
  Desktop UI Live Log panel.
- Commands: `help`, `list`, `status [server]`, `start <server>`, `stop <server>`,
  `restart <server>`, `update <server>` and `refresh`.
- Shared command dispatcher so Discord and the Desktop UI use the same backend
  logic.

## [2.0.2] - 2026-02-17

### Added

- Linux runtime support across server management logic while preserving Windows
  behavior.
- OS-aware executable resolution with `executable`, `executable_windows` and
  `executable_linux` fields.
- Automatic start-file detection with a configuration hint when no executable is
  configured.

### Changed

- The Desktop UI can run on Linux graphical sessions with PySide6 installed.
- Discord remains the primary control path; the Desktop UI mirrors the backend.

## [2.0.1] - 2026-02-13

### Added

- Windows desktop dashboard based on PySide6 (Qt) with a dark Soft-UI style.
- UI-only startup mode when Discord environment values are not configured yet.
- Desktop/Discord state synchronization so UI actions and Discord commands stay
  aligned.
- Additional management tools and command coverage in the desktop layer.

### Changed

- Improved backup and restore flow handling and status transitions.
- Hardened long-running desktop UI behavior and resize handling.
- Improved runtime feedback and operation states for start, stop, update, backup
  and restore.
- Safer SteamCMD handling with automatic download support when SteamCMD is
  missing.

## Release history note

Tags `v2.0.5` and `v2.0.6` are GitHub upload snapshots without separate release
notes. The documented release line continues with `v2.0.7`.

[2.0.7]: https://github.com/meowztho/DGSM-Discord-Gameserver-Manager/releases/tag/v2.0.7
[2.0.4]: https://github.com/meowztho/DGSM-Discord-Gameserver-Manager/releases/tag/v2.0.4
[2.0.3]: https://github.com/meowztho/DGSM-Discord-Gameserver-Manager/releases/tag/v2.0.3
[2.0.2]: https://github.com/meowztho/DGSM-Discord-Gameserver-Manager/releases/tag/v2.0.2
[2.0.1]: https://github.com/meowztho/DGSM-Discord-Gameserver-Manager/releases/tag/v2.0.1
