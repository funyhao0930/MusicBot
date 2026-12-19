"""Password unlock for the management pages of the public Web UI.

The public Web UI (served straight to the internet through Tailscale Funnel) shows
the player to anyone with the link. Settings, permissions, logs and restarts stay
locked until the owner signs in with a password that only exists on the server:

* the password is stored as a salted scrypt hash in ``data/webui-admin.password``
  and is never sent back to a browser;
* a sign-in issues a signed, expiring session token kept in an HttpOnly cookie.
  The signing key is derived from the stored hash, so changing or removing the
  password signs every browser out at once, and sessions survive bot restarts;
* the sign-in has no button or link on the site. It lives at a secret entry path
  (``/<entry>``, kept in ``data/webui-admin.entry``) that only the owner knows; any
  other path, and every sign-in attempt without the entry, answers exactly like a
  page that does not exist, so strangers cannot find the login, let alone lock it;
* failed sign-ins through the entry lock the login, doubling the wait each time, so
  the password cannot be guessed at speed.

Set or remove the password on the server:

    python -m musicbot.webui_admin               # set (asks twice, not echoed) and print the entry
    python -m musicbot.webui_admin --show-entry  # print the secret entry path again
    python -m musicbot.webui_admin --new-entry   # replace the entry path (the old one stops working)
    python -m musicbot.webui_admin --remove      # turn the management login off
"""

from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import hmac
import os
import pathlib
import re
import secrets
import sys
import time
from typing import Callable

DEFAULT_PASSWORD_PATH = pathlib.Path("data/webui-admin.password")
ENTRY_SUFFIX = ".entry"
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
# the entry is one URL path segment; long enough that it cannot be guessed
_ENTRY_PATTERN = re.compile(r"[A-Za-z0-9_-]{16,64}")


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
    _write_private(pathlib.Path(path), hash_password(password))


def entry_path_for(password_path: pathlib.Path | str) -> pathlib.Path:
    """The secret entry path is kept next to the password hash."""
    return pathlib.Path(password_path).with_suffix(ENTRY_SUFFIX)


def _write_private(target: pathlib.Path, text: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + ".tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as handle:
        handle.write(text)
    os.replace(temporary, target)


def write_entry_file(path: pathlib.Path | str) -> str:
    """Store a new random entry path segment and return it."""
    entry = secrets.token_urlsafe(16)
    _write_private(pathlib.Path(path), entry)
    return entry


def read_entry_file(path: pathlib.Path | str) -> str:
    try:
        entry = pathlib.Path(path).read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    return entry if _ENTRY_PATTERN.fullmatch(entry) else ""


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
        self.entry_path = entry_path_for(self.password_path)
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
        return bool(self._stored_hash()) and bool(self.entry())

    def entry(self) -> str:
        return read_entry_file(self.entry_path)

    def entry_matches(self, candidate: str) -> bool:
        """True only for the secret entry of a login that is switched on."""
        entry = self.entry()
        if not entry or not self._stored_hash():
            return False
        return hmac.compare_digest(candidate.encode("utf-8"), entry.encode("utf-8"))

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
    parser.add_argument("--remove", action="store_true", help="移除密碼與入口，關閉管理登入")
    parser.add_argument("--show-entry", action="store_true", help="再顯示一次秘密入口")
    parser.add_argument(
        "--new-entry", action="store_true", help="換一個秘密入口（舊的入口立刻失效）"
    )
    parser.add_argument(
        "--path",
        default=str(DEFAULT_PASSWORD_PATH),
        help="密碼檔位置（預設 data/webui-admin.password）",
    )
    args = parser.parse_args(argv)
    path = pathlib.Path(args.path)
    entry_path = entry_path_for(path)

    if args.remove:
        removed = False
        for target in (path, entry_path):
            if target.exists():
                target.unlink()
                removed = True
        print("已移除管理密碼，公開網站的管理登入已關閉。" if removed else "目前沒有設定管理密碼。")
        return 0

    if args.show_entry or args.new_entry:
        if not path.exists():
            print("還沒設定管理密碼，先執行 python -m musicbot.webui_admin。", file=sys.stderr)
            return 1
        old_entry = read_entry_file(entry_path)
        entry = old_entry
        if args.new_entry or not old_entry:
            entry = write_entry_file(entry_path)
            print("已換成新的秘密入口，舊的入口已失效。" if old_entry else "已建立秘密入口。")
        _print_entry(entry)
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
    entry = read_entry_file(entry_path) or write_entry_file(entry_path)
    _print_entry(entry)
    return 0


def _print_entry(entry: str) -> None:
    print()
    print(f"管理登入的秘密入口：/{entry}")
    print("在公開網址後面加上這段就是登入頁，例如 https://你的機器.你的tailnet.ts.net/" + entry)
    print("網站上沒有任何登入按鈕，請把這個網址存成書籤，不要分享給別人。")


if __name__ == "__main__":
    sys.exit(main())
