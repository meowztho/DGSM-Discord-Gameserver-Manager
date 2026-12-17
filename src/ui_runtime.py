"""Shared local-UI runtime: live log buffer, logo lookup, CLI bridge and refresh hook.

Used by desktop_ui and web_ui so both adapters share one implementation without
importing each other's private attributes.
"""
from __future__ import annotations

import asyncio
import logging
import os
from collections import deque
from typing import Awaitable, Callable, Optional, Tuple

from app_paths import runtime_base_dir
from cli_commands import execute_cli_command


live_log_lines: deque[str] = deque(maxlen=1200)

_REFRESH_CALLBACK: Optional[Callable[[], Awaitable[None]]] = None
_LOG_HANDLER_INSTALLED = False


class _UiLogHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        try:
            line = self.format(record)
        except Exception:
            line = str(record.getMessage())
        live_log_lines.append(line)


def find_logo_file() -> Optional[str]:
    base = os.path.dirname(os.path.abspath(__file__))
    candidates = [
        os.path.join(base, "Logo.png"),
        os.path.join(base, "logo.png"),
        os.path.join(base, "..", "docs", "Logo.png"),
        os.path.join(base, "..", "docs", "logo.png"),
        os.path.join(base, "docs", "images", "Logo.png"),
        os.path.join(base, "docs", "images", "logo.png"),
    ]
    for path in candidates:
        if os.path.isfile(path):
            return path
    return None


def bootstrap_log_lines(base_dir: Optional[str] = None) -> None:
    if live_log_lines:
        return
    path = os.path.join(base_dir or runtime_base_dir(), "bot.log")
    if not os.path.isfile(path):
        return
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as handle:
            lines = handle.readlines()[-260:]
        for line in lines:
            live_log_lines.append(line.rstrip("\r\n"))
    except Exception:
        logging.exception("UI runtime: could not bootstrap bot.log history")


def install_live_log_handler() -> None:
    global _LOG_HANDLER_INSTALLED
    if _LOG_HANDLER_INSTALLED:
        return
    handler = _UiLogHandler(level=logging.INFO)
    handler.setFormatter(logging.Formatter("[%(asctime)s] %(levelname)s: %(message)s"))
    logging.getLogger().addHandler(handler)
    _LOG_HANDLER_INSTALLED = True


def set_refresh_callback(callback: Optional[Callable[[], Awaitable[None]]]) -> None:
    global _REFRESH_CALLBACK
    _REFRESH_CALLBACK = callback


def get_refresh_callback() -> Optional[Callable[[], Awaitable[None]]]:
    return _REFRESH_CALLBACK


async def refresh_discord_panel() -> None:
    callback = _REFRESH_CALLBACK
    if callback is None:
        return
    try:
        await callback()
    except Exception:
        logging.exception("UI runtime: Discord refresh callback failed")


async def safe_refresh_discord_panel(timeout: float = 8.0) -> None:
    try:
        await asyncio.wait_for(refresh_discord_panel(), timeout=timeout)
    except asyncio.TimeoutError:
        logging.warning("UI runtime: Discord refresh timeout after %.1fs", timeout)
    except Exception:
        logging.exception("UI runtime: Discord refresh failed")


def schedule_discord_refresh() -> None:
    try:
        loop = asyncio.get_running_loop()
        loop.create_task(safe_refresh_discord_panel())
    except Exception:
        pass


async def run_cli_user_command(command_line: str, source: str = "desktop-ui") -> Tuple[bool, str]:
    result = await execute_cli_command(command_line, source=source)
    if result.refresh:
        await safe_refresh_discord_panel()
    return result.ok, result.message
