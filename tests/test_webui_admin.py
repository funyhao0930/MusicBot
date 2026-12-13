import pathlib
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from aiohttp.test_utils import TestClient, TestServer

from musicbot.webui_admin import (
    FREE_ATTEMPTS,
    LOCK_BASE_SECONDS,
    LOCK_MAX_SECONDS,
    SESSION_COOKIE,
    AdminAuth,
    AdminLocked,
    AdminNotConfigured,
    AdminWrongPassword,
    hash_password,
    main,
    verify_password,
    write_password_file,
)
from tests.test_webui import _FakePlayer

PASSWORD = "correct horse battery"


class _Clock:
    def __init__(self, now: float = 1_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


class PasswordHashTests(unittest.TestCase):
    def test_hash_is_salted_and_verifies(self) -> None:
        first = hash_password(PASSWORD)
        second = hash_password(PASSWORD)

        self.assertNotEqual(first, second)
        self.assertNotIn(PASSWORD, first)
        self.assertTrue(verify_password(PASSWORD, first))
        self.assertFalse(verify_password("wrong password!", first))

    def test_malformed_hash_never_verifies(self) -> None:
        for stored in ("", "plain-text", "scrypt$1$2$3", "bcrypt$a$b$c$d$e"):
            with self.subTest(stored=stored):
                self.assertFalse(verify_password(PASSWORD, stored))

    def test_short_passwords_are_refused(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            target = pathlib.Path(folder) / "admin.password"
            with self.assertRaises(ValueError):
                write_password_file(target, "short")
            self.assertFalse(target.exists())


class AdminAuthTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = pathlib.Path(folder.name) / "data" / "webui-admin.password"
        self.clock = _Clock()
        self.auth = AdminAuth(self.path, session_ttl=3600, clock=self.clock)

    def test_login_is_off_until_a_password_is_set(self) -> None:
        self.assertFalse(self.auth.configured)
        with self.assertRaises(AdminNotConfigured):
            self.auth.login(PASSWORD)

        write_password_file(self.path, PASSWORD)

        self.assertTrue(self.auth.configured)
        self.assertTrue(self.auth.session_valid(self.auth.login(PASSWORD)))

    def test_sessions_expire(self) -> None:
        write_password_file(self.path, PASSWORD)
        token = self.auth.login(PASSWORD)

        self.clock.now += 3599
        self.assertTrue(self.auth.session_valid(token))
        self.clock.now += 2
        self.assertFalse(self.auth.session_valid(token))

    def test_tampered_or_foreign_tokens_are_rejected(self) -> None:
        write_password_file(self.path, PASSWORD)
        token = self.auth.login(PASSWORD)
        expires, nonce, signature = token.split(".")

        for forged in (
            f"{int(expires) + 99999}.{nonce}.{signature}",
            f"{expires}.other.{signature}",
            f"{expires}.{nonce}.{'A' * len(signature)}",
            "",
            "not-a-token",
            "x" * 500,
        ):
            with self.subTest(forged=forged[:40]):
                self.assertFalse(self.auth.session_valid(forged))

    def test_changing_or_removing_the_password_signs_everyone_out(self) -> None:
        write_password_file(self.path, PASSWORD)
        token = self.auth.login(PASSWORD)

        write_password_file(self.path, "a brand new password")
        self.assertFalse(self.auth.session_valid(token))

        token = self.auth.login("a brand new password")
        self.path.unlink()
        self.assertFalse(self.auth.session_valid(token))

    def test_sessions_survive_a_restart(self) -> None:
        write_password_file(self.path, PASSWORD)
        token = self.auth.login(PASSWORD)

        restarted = AdminAuth(self.path, session_ttl=3600, clock=self.clock)

        self.assertTrue(restarted.session_valid(token))

    def test_wrong_passwords_lock_the_login_with_a_growing_wait(self) -> None:
        write_password_file(self.path, PASSWORD)

        for _attempt in range(FREE_ATTEMPTS - 1):
            with self.assertRaises(AdminWrongPassword):
                self.auth.login("wrong password!")
        self.assertEqual(self.auth.retry_after(), 0)

        with self.assertRaises(AdminWrongPassword):
            self.auth.login("wrong password!")
        self.assertEqual(self.auth.retry_after(), LOCK_BASE_SECONDS)

        # even the right password waits out the lock
        with self.assertRaises(AdminLocked):
            self.auth.login(PASSWORD)

        self.clock.now += LOCK_BASE_SECONDS
        with self.assertRaises(AdminWrongPassword):
            self.auth.login("wrong password!")
        self.assertEqual(self.auth.retry_after(), LOCK_BASE_SECONDS * 2)

        for _attempt in range(20):
            self.clock.now += LOCK_MAX_SECONDS
            with self.assertRaises(AdminWrongPassword):
                self.auth.login("wrong password!")
        self.assertEqual(self.auth.retry_after(), LOCK_MAX_SECONDS)

        self.clock.now += LOCK_MAX_SECONDS
        self.assertTrue(self.auth.session_valid(self.auth.login(PASSWORD)))
        self.assertEqual(self.auth.retry_after(), 0)


class PasswordCommandTests(unittest.TestCase):
    def test_set_and_remove_the_password(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            target = pathlib.Path(folder) / "admin.password"

            with patch("musicbot.webui_admin.getpass.getpass", side_effect=[PASSWORD, PASSWORD]):
                self.assertEqual(main(["--path", str(target)]), 0)
            self.assertTrue(verify_password(PASSWORD, target.read_text(encoding="utf-8")))

            with patch("musicbot.webui_admin.getpass.getpass", side_effect=[PASSWORD, "different one"]):
                self.assertEqual(main(["--path", str(target)]), 1)
            self.assertTrue(verify_password(PASSWORD, target.read_text(encoding="utf-8")))

            self.assertEqual(main(["--path", str(target), "--remove"]), 0)
            self.assertFalse(target.exists())


class PublicAdminFlowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        from musicbot.webui_public import MusicBotPublicWebUI

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.password_path = pathlib.Path(folder.name) / "webui-admin.password"
        self.log_file = pathlib.Path(folder.name) / "musicbot.log"
        self.log_file.write_text("INFO: ready\nINFO: token=abc123\n", encoding="utf-8")

        guild = SimpleNamespace(id=1, name="測試伺服器", unavailable=False)
        entry = SimpleNamespace(
            title="Night Drive", url="https://example.test/1", thumbnail_url="", duration=183, author=None
        )
        self.restarts = []

        async def logout():
            self.restarts.append(True)

        bot = SimpleNamespace(
            guilds=[guild],
            players={1: _FakePlayer(guild, [entry])},
            config=SimpleNamespace(register=SimpleNamespace(option_list=[])),
            permissions=SimpleNamespace(groups={}),
            user=SimpleNamespace(id=9, name="MusicBot"),
            _init_time=100.0,
            init_ok=True,
            network_outage=False,
            latency=0.01,
            logout=logout,
        )
        self.bot = bot
        # aiohttp's test client talks plain HTTP and would hold back a Secure cookie
        self.ui = MusicBotPublicWebUI(
            bot, port=8766, admin_password_path=self.password_path, secure_cookies=False
        )
        self.ui.log_file = self.log_file
        self.client = TestClient(TestServer(self.ui.create_app()))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    def _csrf(self):
        return {"X-MusicBot-CSRF": self.ui.csrf_token}

    async def _login(self, password=PASSWORD):
        return await self.client.post(
            "/api/admin/login", json={"password": password}, headers=self._csrf()
        )

    async def test_login_says_when_no_password_is_set(self) -> None:
        response = await self._login()
        payload = await response.json()

        self.assertEqual(response.status, 403)
        self.assertEqual(payload["code"], "not_configured")
        self.assertEqual(payload["error"], "管理登入尚未啟用")

    async def test_login_needs_the_csrf_token(self) -> None:
        write_password_file(self.password_path, PASSWORD)

        response = await self.client.post("/api/admin/login", json={"password": PASSWORD})

        self.assertEqual(response.status, 403)
        self.assertNotIn(SESSION_COOKIE, response.cookies)

    async def test_wrong_password_is_refused_and_eventually_locked(self) -> None:
        write_password_file(self.password_path, PASSWORD)

        for _attempt in range(FREE_ATTEMPTS):
            response = await self._login("wrong password!")
            self.assertEqual(response.status, 401)
            self.assertEqual((await response.json())["code"], "wrong_password")
            self.assertNotIn(SESSION_COOKIE, response.cookies)

        locked = await self._login()
        payload = await locked.json()
        self.assertEqual(locked.status, 429)
        self.assertEqual(payload["code"], "locked")
        self.assertEqual(locked.headers["Retry-After"], str(payload["retry_after"]))

    async def test_signed_in_browser_unlocks_management_until_it_signs_out(self) -> None:
        write_password_file(self.password_path, PASSWORD)

        response = await self._login()
        self.assertEqual(response.status, 200)
        cookie = response.cookies[SESSION_COOKIE]
        self.assertTrue(cookie["httponly"])
        self.assertFalse(cookie["secure"])
        self.assertEqual(cookie["samesite"], "Strict")
        self.assertEqual(cookie["path"], "/")

        status = await (await self.client.get("/api/status")).json()
        self.assertTrue(status["admin"])
        self.assertTrue(status["admin_available"])

        page = await (await self.client.get("/")).text()
        self.assertIn('<html lang="zh-Hant" data-mode="admin">', page)

        self.assertEqual((await self.client.get("/api/config")).status, 200)
        self.assertEqual((await self.client.get("/api/permissions")).status, 200)
        logs = await self.client.get("/api/logs")
        self.assertEqual(logs.status, 200)
        self.assertNotIn("abc123", await logs.text())

        restart = await self.client.post(
            "/api/restart", json={"mode": "soft"}, headers=self._csrf()
        )
        self.assertEqual(restart.status, 202)

        bad_restart = await self.client.post(
            "/api/restart", json={"mode": "sideways"}, headers=self._csrf()
        )
        self.assertEqual(bad_restart.status, 400)
        # a signed-in owner sees the real reason, not the visitor's generic text
        self.assertEqual((await bad_restart.json())["error"], "Restart mode must be soft or full")

        logout = await self.client.post("/api/admin/logout", headers=self._csrf())
        self.assertEqual(logout.status, 200)
        self.assertEqual(logout.cookies[SESSION_COOKIE].value, "")

        self.assertEqual((await self.client.get("/api/config")).status, 401)
        page = await (await self.client.get("/")).text()
        self.assertIn('<html lang="zh-Hant" data-mode="public">', page)

    async def test_forged_cookie_does_not_unlock_management(self) -> None:
        write_password_file(self.password_path, PASSWORD)
        self.client.session.cookie_jar.update_cookies({SESSION_COOKIE: "9999999999.abc.forged"})

        self.assertEqual((await self.client.get("/api/config")).status, 401)
        status = await (await self.client.get("/api/status")).json()
        self.assertFalse(status["admin"])


class PublicAdminCookieTests(unittest.IsolatedAsyncioTestCase):
    async def test_session_cookie_is_secure_by_default(self) -> None:
        from musicbot.webui_public import MusicBotPublicWebUI

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        password_path = pathlib.Path(folder.name) / "webui-admin.password"
        write_password_file(password_path, PASSWORD)
        bot = SimpleNamespace(
            guilds=[], players={}, _init_time=100.0, init_ok=True, network_outage=False, latency=0.01
        )
        ui = MusicBotPublicWebUI(bot, port=8766, admin_password_path=password_path)
        client = TestClient(TestServer(ui.create_app()))
        await client.start_server()
        self.addAsyncCleanup(client.close)

        response = await client.post(
            "/api/admin/login",
            json={"password": PASSWORD},
            headers={"X-MusicBot-CSRF": ui.csrf_token},
        )

        self.assertEqual(response.status, 200)
        self.assertTrue(response.cookies[SESSION_COOKIE]["secure"])


class PublicAdminFullAccessTests(unittest.IsolatedAsyncioTestCase):
    """Signed in, the public site lifts the visitor limits, as the local Web UI would."""

    async def asyncSetUp(self) -> None:
        from musicbot.webui_public import MusicBotPublicWebUI
        from tests.test_webui_extended import _AutoPlaylistManager, _Downloader

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        password_path = pathlib.Path(folder.name) / "webui-admin.password"
        write_password_file(password_path, PASSWORD)

        self.manager = _AutoPlaylistManager()
        self.manager.get_playlist("mix.txt").data = [
            "https://soundcloud.com/artist/hidden-from-public",
            "https://youtu.be/AAAAAAAAAAA",
        ]
        guild = SimpleNamespace(id=1, name="測試伺服器", unavailable=False)
        bot = SimpleNamespace(
            guilds=[guild],
            players={},
            config=SimpleNamespace(register=SimpleNamespace(option_list=[])),
            permissions=SimpleNamespace(groups={}),
            downloader=_Downloader(),
            playlist_mgr=self.manager,
            server_data={},
            _init_time=100.0,
            init_ok=True,
            network_outage=False,
            latency=0.01,
        )
        self.ui = MusicBotPublicWebUI(
            bot, port=8766, admin_password_path=password_path, secure_cookies=False
        )
        self.client = TestClient(TestServer(self.ui.create_app()))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    def _csrf(self):
        return {"X-MusicBot-CSRF": self.ui.csrf_token}

    async def _mix(self):
        listing = await (await self.client.get("/api/playlists")).json()
        return next(item for item in listing["playlists"] if item["name"] == "mix")

    async def test_visitor_limits_hold_until_the_owner_signs_in(self) -> None:
        mix = await self._mix()
        self.assertEqual([track["source"] for track in mix["tracks"]], ["https://youtu.be/AAAAAAAAAAA"])
        self.assertFalse(mix["deletable"])
        self.assertEqual(
            (await self.client.delete("/api/playlists/mix", headers=self._csrf())).status, 403
        )
        refused = await self.client.post(
            "/api/playlists/mix/tracks",
            json={"tracks": ["https://soundcloud.com/artist/another"]},
            headers=self._csrf(),
        )
        self.assertEqual(refused.status, 400)

        login = await self.client.post(
            "/api/admin/login", json={"password": PASSWORD}, headers=self._csrf()
        )
        self.assertEqual(login.status, 200)

        mix = await self._mix()
        self.assertEqual(
            [track["source"] for track in mix["tracks"]],
            ["https://soundcloud.com/artist/hidden-from-public", "https://youtu.be/AAAAAAAAAAA"],
        )
        self.assertTrue(mix["deletable"])

        added = await self.client.post(
            "/api/playlists/mix/tracks",
            json={"tracks": ["https://soundcloud.com/artist/another"]},
            headers=self._csrf(),
        )
        self.assertEqual(added.status, 200)
        self.assertIn("https://soundcloud.com/artist/another", self.manager.playlists["mix"].data)

        deleted = await self.client.delete("/api/playlists/mix", headers=self._csrf())
        self.assertEqual(deleted.status, 200)
        self.assertNotIn("mix", self.manager.playlists)

    def test_signed_in_requests_are_credited_to_the_owner(self) -> None:
        from musicbot.webui_public import _ADMIN_REQUEST

        owner = SimpleNamespace(id=42, display_name="西呱呱", name="xiguagua")
        self.ui.bot.config.owner_id = 42
        self.ui.bot.get_guild = lambda guild_id: SimpleNamespace(get_member=lambda user_id: owner)

        self.assertIsNone(self.ui._web_requester(1))
        token = _ADMIN_REQUEST.set(True)
        try:
            self.assertEqual(self.ui._web_requester(1), {"id": 42, "name": "西呱呱"})
        finally:
            _ADMIN_REQUEST.reset(token)


if __name__ == "__main__":
    unittest.main()
