"""Access control for the Streamlit interface (no external identity provider).

Two modes, chosen by SUS_ACCESS_MODE:

* ``local`` (default): one person on this machine. Refused unless the published
  address (SUS_BIND_ADDRESS, the same variable Compose uses for the port) is loopback.
* ``network``: every session must log in with a user from SUS_AUTH_USERS_FILE, a
  read-only file of ``user:role:scrypt$...`` lines made with
  ``python -m sus_explorer.auth hash-password``. Roles: ``admin`` (may trigger
  outbound catalogue refreshes) and ``viewer``. Failed logins lock the user name.
"""
from __future__ import annotations

import getpass
import hashlib
import hmac
import ipaddress
import os
import re
import secrets
import sys
import threading
import time
from pathlib import Path

ROLES = ("admin", "viewer")
_USER = re.compile(r"^[a-z0-9_.-]{1,64}$")
MAX_FAILURES = 5
LOCK_SECONDS = 15 * 60
def _bounded_setting(name: str, default: int, minimum: int, maximum: int) -> int:
    """An integer setting within bounds; an invalid value stops the start, never weakens sessions."""
    raw = os.getenv(name, "")
    try:
        value = int(raw) if raw.strip() else default
    except ValueError:
        raise ValueError(f"{name} deve ser um número inteiro") from None
    if not minimum <= value <= maximum:
        raise ValueError(f"{name} deve ficar entre {minimum} e {maximum}")
    return value


IDLE_SECONDS = _bounded_setting("SUS_SESSION_IDLE_MINUTES", 30, 1, 1440) * 60
ABSOLUTE_SECONDS = _bounded_setting("SUS_SESSION_MAX_HOURS", 8, 1, 72) * 3600


class AccessError(RuntimeError):
    """The configuration does not allow serving the interface."""


class LockedOut(RuntimeError):
    pass


def hash_password(password: str, *, n: int = 2 ** 15, r: int = 8, p: int = 1) -> str:
    if len(password) < 12:
        raise ValueError("A senha precisa de pelo menos 12 caracteres")
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, maxmem=128 * 1024 * 1024, dklen=32)
    return f"scrypt${n}${r}${p}${salt.hex()}${digest.hex()}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        scheme, n, r, p, salt, expected = encoded.split("$")
        if scheme != "scrypt":
            return False
        digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p),
                                maxmem=128 * 1024 * 1024, dklen=32)
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(digest.hex(), expected)


def load_users(path: str | os.PathLike | None) -> dict[str, tuple[str, str]]:
    if not path:
        raise AccessError("Modo de rede exige SUS_AUTH_USERS_FILE")
    users = {}
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except OSError:
        raise AccessError("Arquivo de usuários ilegível") from None
    for line in lines:
        if not line.strip() or line.startswith("#"):
            continue
        name, role, encoded = line.strip().split(":", 2)
        if not _USER.fullmatch(name) or role not in ROLES or not encoded.startswith("scrypt$"):
            raise AccessError("Linha inválida no arquivo de usuários")
        users[name] = (role, encoded)
    if not users:
        raise AccessError("Arquivo de usuários vazio")
    return users


def is_loopback(address: str) -> bool:
    if address in ("localhost",):
        return True
    try:
        return ipaddress.ip_address(address).is_loopback
    except ValueError:
        return False


def access_mode() -> str:
    mode = os.getenv("SUS_ACCESS_MODE", "local")
    if mode not in ("local", "network"):
        raise AccessError("SUS_ACCESS_MODE deve ser local ou network")
    if mode == "local" and not is_loopback(os.getenv("SUS_BIND_ADDRESS", "127.0.0.1")):
        raise AccessError("O modo local só aceita SUS_BIND_ADDRESS de loopback; use o modo network")
    return mode


class Throttle:
    """Per-user lockout after repeated failures, plus a global failure budget."""

    def __init__(self):
        self._failures: dict[str, list[float]] = {}
        self._global: list[float] = []
        self._lock = threading.Lock()

    def check(self, user: str, now: float) -> None:
        with self._lock:
            recent = [t for t in self._failures.get(user, []) if now - t < LOCK_SECONDS]
            self._failures[user] = recent
            self._global = [t for t in self._global if now - t < 60]
            if len(recent) >= MAX_FAILURES or len(self._global) >= 30:
                raise LockedOut("Muitas tentativas; aguarde alguns minutos")

    def failed(self, user: str, now: float) -> None:
        with self._lock:
            self._failures.setdefault(user, []).append(now)
            self._global.append(now)

    def succeeded(self, user: str) -> None:
        with self._lock:
            self._failures.pop(user, None)


THROTTLE = Throttle()
# Burns about the same time as a real check, so unknown users are not distinguishable.
_DUMMY = hash_password(secrets.token_hex(16))


def authenticate(name: str, password: str, users: dict, *, throttle: Throttle = THROTTLE,
                 now: float | None = None) -> str | None:
    """Role of the user, or None. Raises LockedOut while locked."""
    moment = time.monotonic() if now is None else now
    name = (name or "").strip().casefold()
    throttle.check(name, moment)
    role, encoded = users.get(name, ("", _DUMMY))
    if role and verify_password(password or "", encoded):
        throttle.succeeded(name)
        return role
    verify_password(password or "", _DUMMY) if not role else None
    throttle.failed(name, moment)
    return None


def session_valid(session: dict, now: float) -> bool:
    return (now - session["last_seen"] < IDLE_SECONDS and now - session["started"] < ABSOLUTE_SECONDS)


def main(argv=None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args != ["hash-password"]:
        print("uso: python -m sus_explorer.auth hash-password", file=sys.stderr)
        return 2
    password = getpass.getpass("Senha (mín. 12 caracteres): ")
    if password != getpass.getpass("Repita: "):
        print("As senhas diferem", file=sys.stderr)
        return 1
    print(hash_password(password))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
