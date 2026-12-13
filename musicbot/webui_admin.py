"""Password unlock for the management pages of the public Web UI.

The public Web UI (served straight to the internet through Tailscale Funnel) shows
the player to anyone with the link. Settings, permissions, logs and restarts stay
locked until the owner signs in with a password that only exists on the server:

* the password is stored as a salted scrypt hash in ``data/webui-admin.password``
  and is never sent back to a browser;
* a sign-in issues a signed, expiring session token kept in an HttpOnly cookie.
  The signing key is derived from the stored hash, so changing or removing the
  password signs every browser out at once, and sessions survive bot restarts;
* failed sign-ins lock the login for everyone, doubling the wait each time, so the
  password cannot be guessed at speed.

Set or remove the password on the server:

    python -m musicbot.webui_admin            # set (asks twice, not echoed)
    python -m musicbot.webui_admin --remove   # turn the management login off
"""

from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import hmac
import os
import pathlib
import secrets
import sys
import time
from typing import Callable

DEFAULT_PASSWORD_PATH = pathlib.Path("data/webui-admin.password")
SESSION_COOKIE = "musicbot_admin"
SESSION_TTL_SECONDS = 12 * 60 * 60
MIN_PASSWORD_LENGTH = 10
MAX_PASSWORD_LENGTH = 256

# Free attempts before the lock starts, then 60 s, 120 s, ... up to an hour.
FREE_ATTEMPTS = 5
LOCK_BASE_SECONDS = 60
LOCK_MAX_SECONDS = 60 * 60

_SCRYPT_N = 2**14
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCHEME = "scrypt"


class AdminNotConfigured(Exception):
    """No management password has been set on the server."""


class AdminLocked(Exception):
    """Too many wrong passwords; sign-in is paused."""

    def __init__(self, retry_after: int) -> None:
        super().__init__(f"Locked for {retry_after} seconds")
        self.retry_after = retry_after


class AdminWrongPassword(Exception):
    """The password did not match."""


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(
        password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=32, maxmem=64 * 1024 * 1024
    )


def hash_password(password: str) -> str:
    """Return the stored form of a password: scheme$n$r$p$salt$hash."""
    salt = secrets.token_bytes(16)
    digest = _scrypt(password, salt, _SCRYPT_N, _SCRYPT_R, _SCRYPT_P)
    return f"{_SCHEME}${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${_b64(salt)}${_b64(digest)}"


def verify_password(password: str, stored: str) -> bool:
    """Check a password against its stored hash in constant time."""
    try:
        scheme, n, r, p, salt, digest = stored.strip().split("$")
        if scheme != _SCHEME:
            return False
        expected = _unb64(digest)
        actual = _scrypt(password, _unb64(salt), int(n), int(r), int(p))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, expected)


def validate_new_password(password: str) -> None:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"密碼至少要 {MIN_PASSWORD_LENGTH} 個字元")
    if len(password) > MAX_PASSWORD_LENGTH:
        raise ValueError(f"密碼最多 {MAX_PASSWORD_LENGTH} 個字元")


def write_password_file(path: pathlib.Path | str, password: str) -> None:
    """Hash and store a password, readable only by the bot's own account."""
    validate_new_password(password)
    target = pathlib.Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + ".tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as handle:
        handle.write(hash_password(password))
    os.replace(temporary, target)


class AdminAuth:
    """Checks the management password and the session tokens it hands out."""

    def __init__(
        self,
        password_path: pathlib.Path | str = DEFAULT_PASSWORD_PATH,
        *,
        session_ttl: int = SESSION_TTL_SECONDS,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.password_path = pathlib.Path(password_path)
        self.session_ttl = int(session_ttl)
        self._clock = clock
        self._failures = 0
        self._locked_until = 0.0

    # The file is re-read on every check, so setting or removing the password on
    # the server takes effect without restarting the bot.
    def _stored_hash(self) -> str:
        try:
            stored = self.password_path.read_text(encoding="utf-8").strip()
        except OSError:
            return ""
        return stored if stored.startswith(f"{_SCHEME}$") else ""

    @property
    def configured(self) -> bool:
        return bool(self._stored_hash())

    def _session_key(self, stored: str) -> bytes:
        return hashlib.sha256(b"musicbot-admin-session\0" + stored.encode("utf-8")).digest()

    def _sign(self, key: bytes, payload: str) -> str:
        return _b64(hmac.new(key, payload.encode("ascii"), hashlib.sha256).digest())

    def retry_after(self) -> int:
        remaining = self._locked_until - self._clock()
        return max(0, int(remaining + 0.999))

    def check_login_allowed(self) -> None:
        """Raise before the (slow) password check when sign-in is not possible."""
        if not self.configured:
            raise AdminNotConfigured()
        wait = self.retry_after()
        if wait > 0:
            raise AdminLocked(wait)

    def login(self, password: str) -> str:
        """Return a new session token, or raise why the sign-in failed."""
        self.check_login_allowed()
        stored = self._stored_hash()
        if len(password) > MAX_PASSWORD_LENGTH or not verify_password(password, stored):
            self._failures += 1
            if self._failures >= FREE_ATTEMPTS:
                steps = self._failures - FREE_ATTEMPTS
                lock = min(LOCK_BASE_SECONDS * (2**steps), LOCK_MAX_SECONDS)
                self._locked_until = self._clock() + lock
            raise AdminWrongPassword()
        self._failures = 0
        self._locked_until = 0.0
        return self.issue_session(stored)

    def issue_session(self, stored: str | None = None) -> str:
        stored = stored if stored is not None else self._stored_hash()
        if not stored:
            raise AdminNotConfigured()
        expires = int(self._clock()) + self.session_ttl
        payload = f"{expires}.{secrets.token_urlsafe(12)}"
        return f"{payload}.{self._sign(self._session_key(stored), payload)}"

    def session_valid(self, token: str | None) -> bool:
        if not token or len(token) > 256:
            return False
        stored = self._stored_hash()
        if not stored:
            return False
        try:
            expires_text, nonce, signature = token.split(".")
            expires = int(expires_text)
        except ValueError:
            return False
        if expires < self._clock():
            return False
        expected = self._sign(self._session_key(stored), f"{expires_text}.{nonce}")
        return hmac.compare_digest(signature, expected)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="設定公開 Web UI 的管理密碼")
    parser.add_argument("--remove", action="store_true", help="移除密碼，關閉管理登入")
    parser.add_argument(
        "--path",
        default=str(DEFAULT_PASSWORD_PATH),
        help="密碼檔位置（預設 data/webui-admin.password）",
    )
    args = parser.parse_args(argv)
    path = pathlib.Path(args.path)

    if args.remove:
        if path.exists():
            path.unlink()
            print("已移除管理密碼，公開網站的管理登入已關閉。")
        else:
            print("目前沒有設定管理密碼。")
        return 0

    first = getpass.getpass("新的管理密碼：")
    second = getpass.getpass("再輸入一次：")
    if first != second:
        print("兩次輸入不一樣，沒有變更。", file=sys.stderr)
        return 1
    try:
        write_password_file(path, first)
    except ValueError as exc:
        print(f"{exc}，沒有變更。", file=sys.stderr)
        return 1
    print(f"已設定管理密碼（{path}）。所有已登入的瀏覽器都需要重新登入。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
