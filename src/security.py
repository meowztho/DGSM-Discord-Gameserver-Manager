import logging
import os
import re
import tempfile
from cryptography.fernet import Fernet

from app_paths import runtime_base_dir

BASE_DIR = runtime_base_dir()
ENV_PATH = os.path.join(BASE_DIR, ".env")

logger = logging.getLogger(__name__)

SENSITIVE_KEYS = [
    "DISCORD_TOKEN",
    "DISCORD_CHANNEL",
    "DISCORD_GUILD",
    "DISCORD_FREE_CHANNEL",
    "DOMAIN",
    "ADMIN_CHANNEL",
]

def _split_env_line(line: str) -> tuple[str, str] | None:
    stripped = line.strip()
    if not stripped or stripped.startswith("#") or "=" not in stripped:
        return None
    stripped = re.sub(r"^export[ \t]+", "", stripped)
    key, value = stripped.split("=", 1)
    return key.strip(), value.strip()

def _read_key_from_envfile() -> str | None:
    """Liest ENCRYPTION_KEY direkt aus .env, falls nicht in os.environ gesetzt."""
    if not os.path.exists(ENV_PATH):
        return None
    try:
        with open(ENV_PATH, "r", encoding="utf-8-sig") as f:
            for line in f:
                pair = _split_env_line(line)
                if pair is not None and pair[0] == "ENCRYPTION_KEY":
                    return pair[1]
    except Exception as e:
        logger.warning("ENCRYPTION_KEY konnte nicht aus %s gelesen werden (%s).", ENV_PATH, type(e).__name__)
        return None
    return None

def _get_or_create_key() -> bytes:
    # 1) Umgebung (wird in context.py per load_dotenv geladen)
    key = os.getenv("ENCRYPTION_KEY")
    if not key:
        # 2) Fallback: direkt aus .env lesen
        key = _read_key_from_envfile()
    if not key:
        # 3) Erstinstallation ohne Prompt: zufaelligen Fernet-Key erzeugen
        key_bytes = Fernet.generate_key()
        try:
            with open(ENV_PATH, "a", encoding="utf-8") as f:
                f.write(f"\nENCRYPTION_KEY={key_bytes.decode()}\n")
        except Exception:
            pass
        return key_bytes
    return key.encode()

_ENCRYPTION_KEY = _get_or_create_key()
fernet = Fernet(_ENCRYPTION_KEY)

def encrypt_value(value: str) -> str:
    return fernet.encrypt(value.encode()).decode()

def decrypt_value(value: str) -> str:
    return fernet.decrypt(value.encode()).decode()

def _rewrite_env_file(values: dict[str, str]) -> None:
    """Persist each managed key exactly once, replacing duplicated plaintext lines."""
    lines = []
    if os.path.exists(ENV_PATH):
        with open(ENV_PATH, "r", encoding="utf-8-sig") as handle:
            lines = handle.read().splitlines()
    managed = set(values)
    kept = [line for line in lines if (_split_env_line(line) or ("", ""))[0] not in managed]
    kept.extend(f"{key}={values[key]}" for key in SENSITIVE_KEYS if key in values)
    directory = os.path.dirname(ENV_PATH) or "."
    fd, temporary = tempfile.mkstemp(prefix=".env-", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write("\n".join(kept) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, ENV_PATH)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def ensure_env_values(prompt_missing: bool = False):
    """
    Stellt sicher, dass alle sensiblen Keys verfügbar sind.
    - Klartext wird verschlüsselt und ersetzt die Klartext-Zeile in .env.
    - Bereits verschlüsselt (gAAAA...) wird entschlüsselt.
    - Jeder Key steht in .env genau einmal; wiederholte Aufrufe ändern nichts.
    """
    existing: dict[str, str] = {}
    duplicates: set[str] = set()
    if os.path.exists(ENV_PATH):
        try:
            with open(ENV_PATH, "r", encoding="utf-8-sig") as handle:
                for line in handle:
                    pair = _split_env_line(line)
                    if pair is None:
                        continue
                    key, value = pair
                    if key in existing:
                        duplicates.add(key)
                    existing[key] = value
        except Exception as e:
            logger.warning(
                ".env unter %s konnte nicht gelesen werden (%s); vorhandene Werte werden ignoriert.",
                ENV_PATH, type(e).__name__,
            )

    env_data: dict[str, str] = {}
    # desired[key] is the value that must be stored in .env (always encrypted).
    desired: dict[str, str] = {}
    for key in SENSITIVE_KEYS:
        val = os.getenv(key) or existing.get(key)
        if not val:
            if prompt_missing:
                new_val = input(f"[SETUP] {key}: ").strip()
                env_data[key] = new_val
                desired[key] = encrypt_value(new_val)
            else:
                env_data[key] = ""
            continue

        val = str(val)
        stored = str(existing.get(key, ""))
        if val.startswith("gAAAA"):
            try:
                env_data[key] = decrypt_value(val)
            except Exception as e:
                logger.warning(
                    "%s: gespeicherter Wert ist nicht entschluesselbar (%s); Wert bleibt leer.",
                    key, type(e).__name__,
                )
                env_data[key] = ""
            desired[key] = val
        else:
            env_data[key] = val
            already_persisted = False
            if stored.startswith("gAAAA"):
                try:
                    already_persisted = decrypt_value(stored) == val
                except Exception:
                    already_persisted = False
            desired[key] = stored if already_persisted else encrypt_value(val)

    if any(existing.get(key) != value or key in duplicates for key, value in desired.items()):
        try:
            _rewrite_env_file(desired)
        except Exception:
            pass

    # Fehlende Keys immer bereitstellen, damit der Aufrufer robust bleibt.
    for key in SENSITIVE_KEYS:
        env_data.setdefault(key, "")

    return env_data
