import configparser
import logging
import pathlib
import tempfile
import unittest
from types import SimpleNamespace

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from tests.test_webui import _FakePlayer


def _no_password_auth(case):
    """An AdminAuth pointed at an empty temporary folder: no management password set."""
    from musicbot.webui_admin import AdminAuth

    folder = tempfile.TemporaryDirectory()
    case.addCleanup(folder.cleanup)
    return AdminAuth(pathlib.Path(folder.name) / "webui-admin.password")


class PublicRouteDefinitionTests(unittest.TestCase):
    def test_webui_exports_the_public_route_contract(self) -> None:
        from musicbot import webui

        self.assertTrue(
            hasattr(webui, "public_api_routes"),
            "musicbot.webui must expose reusable public API routes",
        )

    def test_public_media_input_allows_search_and_youtube_only(self) -> None:
        from musicbot.webui_public import validate_public_media_input

        self.assertEqual(validate_public_media_input("lofi hip hop"), "lofi hip hop")
        self.assertEqual(
            validate_public_media_input("https://youtu.be/dQw4w9WgXcQ"),
            "https://youtu.be/dQw4w9WgXcQ",
        )
        for unsafe in (
            "http://127.0.0.1:8080/private",
            "http://192.168.1.2/admin",
            "http://169.254.169.254/latest/meta-data",
            "//127.0.0.1/private",
            "file:///C:/Windows/win.ini",
            "https://example.com/audio.mp3",
            "https://youtube.com/redirect?q=http://127.0.0.1",
            "https://youtu.be/redirect?target=http://127.0.0.1",
        ):
            with self.subTest(unsafe=unsafe):
                with self.assertRaises(ValueError):
                    validate_public_media_input(unsafe)

    def test_public_media_input_rejects_text_that_yt_dlp_turns_into_urls(self) -> None:
        from musicbot.webui_public import validate_public_media_input

        for unsafe in (
            # urllib drops tabs and newlines, so these become http://127.0.0.1:1/x
            "http:\t//127.0.0.1:1/x",
            "http\n://127.0.0.1:1/x",
            "lofi\x00hip hop",
            # yt-dlp prefixes https:// to "host.tld/path", spaces or not
            "evil.com/a b",
            "192.168.1.1.nip.io:8080/admin x",
            "localtest.me/ x",
        ):
            with self.subTest(unsafe=unsafe):
                with self.assertRaises(ValueError):
                    validate_public_media_input(unsafe)

        for search in ("Mr. Brightside", "AC/DC Back in Black", "Artist: Song title"):
            with self.subTest(search=search):
                self.assertEqual(validate_public_media_input(search), search)


class PublicPlaylistAPITests(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self) -> None:
        from musicbot.webui_public import MusicBotPublicWebUI
        from tests.test_webui_extended import _AutoPlaylistManager, _Downloader

        guild = SimpleNamespace(id=1, name="測試伺服器", unavailable=False)
        self.manager = _AutoPlaylistManager()
        self.manager.get_playlist("mix.txt").data = [
            "https://soundcloud.com/artist/hidden-from-public",
            "https://youtu.be/AAAAAAAAAAA",
            "https://youtu.be/BBBBBBBBBBB",
        ]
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
        self.ui = MusicBotPublicWebUI(bot, port=8766, admin_auth=_no_password_auth(self))
        self.client = TestClient(TestServer(self.ui.create_app()))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    def _headers(self):
        return {"X-MusicBot-CSRF": self.ui.csrf_token}

    async def test_track_delete_uses_the_index_the_public_page_showed(self) -> None:
        listing = await (
            await self.client.get("/api/playlists", headers=self._headers())
        ).json()
        mix = next(item for item in listing["playlists"] if item["name"] == "mix")
        self.assertEqual(
            [track["source"] for track in mix["tracks"]],
            ["https://youtu.be/AAAAAAAAAAA", "https://youtu.be/BBBBBBBBBBB"],
        )

        response = await self.client.delete(
            "/api/playlists/mix/0", headers=self._headers()
        )

        self.assertEqual(response.status, 200)
        self.assertEqual(
            self.manager.playlists["mix"].data,
            [
                "https://soundcloud.com/artist/hidden-from-public",
                "https://youtu.be/BBBBBBBBBBB",
            ],
        )

    async def test_selected_tracks_must_pass_public_validation(self) -> None:
        response = await self.client.post(
            "/api/playlists/mix/tracks",
            json={"tracks": ["https://youtu.be/CCCCCCCCCCC", "evil.com/a b"]},
            headers=self._headers(),
        )

        self.assertEqual(response.status, 400)
        self.assertNotIn("evil.com/a b", self.manager.playlists["mix"].data)
        self.assertNotIn(
            "https://youtu.be/CCCCCCCCCCC", self.manager.playlists["mix"].data
        )

    async def test_playlists_are_never_deletable_publicly(self) -> None:
        listing = await (
            await self.client.get("/api/playlists", headers=self._headers())
        ).json()
        self.assertTrue(all(not item["deletable"] for item in listing["playlists"]))

        response = await self.client.delete(
            "/api/playlists/mix", headers=self._headers()
        )

        self.assertEqual(response.status, 403)
        self.assertIn("mix", self.manager.playlists)


class PublicWebUIAPITests(unittest.IsolatedAsyncioTestCase):

    def _bot(self):
        guild = SimpleNamespace(id=1, name="測試伺服器", unavailable=False)
        entry = SimpleNamespace(
            title="Night Drive",
            url="https://example.test/1",
            thumbnail_url="",
            duration=183,
            author=None,
        )
        player = _FakePlayer(guild, [entry])
        bot = SimpleNamespace(
            guilds=[guild],
            players={1: player},
            config=SimpleNamespace(register=SimpleNamespace(option_list=[])),
            permissions=SimpleNamespace(groups={}),
            user=SimpleNamespace(id=9, name="MusicBot"),
            _init_time=100.0,
            init_ok=True,
            network_outage=False,
            latency=0.01,
        )
        return bot, player

    def _public_class(self):
        try:
            from musicbot.webui_public import MusicBotPublicWebUI
        except ImportError as exc:
            self.fail(f"public Web UI module is missing: {exc}")
        return MusicBotPublicWebUI

    async def _start_client(self, ui_class=None, admin_auth=None):
        bot, player = self._bot()
        cls = ui_class or self._public_class()
        ui = cls(bot, port=8766, admin_auth=admin_auth or _no_password_auth(self))
        client = TestClient(TestServer(ui.create_app()))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        return ui, client, player

    async def test_public_server_is_fixed_to_loopback_and_default_port(self) -> None:
        bot, _player = self._bot()
        ui = self._public_class()(bot, admin_auth=_no_password_auth(self))

        self.assertEqual(ui.host, "127.0.0.1")
        self.assertEqual(ui.port, 8766)

    async def test_public_reads_need_no_token(self) -> None:
        _ui, client, _player = await self._start_client()

        response = await client.get("/api/status")
        payload = await response.json()

        self.assertEqual(response.status, 200)
        # visitors are not even told that a management sign-in exists
        self.assertNotIn("admin", payload)
        self.assertNotIn("admin_available", payload)

    async def test_public_write_requires_the_csrf_token(self) -> None:
        ui, client, player = await self._start_client()
        body = {"guild_id": 1, "action": "pause"}

        no_csrf = await client.post("/api/player/action", json=body)
        wrong = await client.post(
            "/api/player/action", json=body, headers={"X-MusicBot-CSRF": "wrong"}
        )
        accepted = await client.post(
            "/api/player/action", json=body, headers={"X-MusicBot-CSRF": ui.csrf_token}
        )

        self.assertEqual(no_csrf.status, 403)
        self.assertEqual(wrong.status, 403)
        self.assertEqual(accepted.status, 200)
        self.assertEqual(player.calls, ["pause"])

    async def test_public_queue_rejects_internal_and_unapproved_urls(self) -> None:
        ui, client, _player = await self._start_client()
        headers = {"X-MusicBot-CSRF": ui.csrf_token}

        for query in (
            "http://127.0.0.1:8765/api/config",
            "http://10.0.0.1/private",
            "file:///C:/Windows/win.ini",
            "https://example.com/media.mp3",
        ):
            with self.subTest(query=query):
                response = await client.post(
                    "/api/queue/add",
                    json={"guild_id": 1, "query": query},
                    headers=headers,
                )
                self.assertEqual(response.status, 400)
                self.assertEqual(
                    await response.json(),
                    {"ok": False, "error": "請求內容不正確。"},
                )

    async def test_public_app_registers_only_the_approved_routes(self) -> None:
        ui, _client, _player = await self._start_client()
        routes = {
            (route.method, route.resource.canonical)
            for route in ui.create_app().router.routes()
            if route.method != "HEAD"
        }

        self.assertEqual(
            routes,
            {
                ("GET", "/"),
                ("GET", "/assets/{name}"),
                ("GET", "/favicon.ico"),
                ("GET", "/api/status"),
                ("GET", "/api/guilds"),
                ("GET", "/api/player"),
                ("POST", "/api/player/action"),
                ("POST", "/api/player/volume"),
                ("POST", "/api/player/seek"),
                ("POST", "/api/queue/add"),
                ("POST", "/api/queue/play"),
                ("POST", "/api/queue/reorder"),
                ("DELETE", "/api/queue/{index}"),
                ("GET", "/api/playlists"),
                ("GET", "/api/playlists/{name}/titles"),
                ("GET", "/api/playlists/{name}/titles/{index}"),
                ("POST", "/api/playlists"),
                ("DELETE", "/api/playlists/{name}"),
                ("DELETE", "/api/playlists/{name}/{index}"),
                ("POST", "/api/playlists/{name}/queue"),
                ("POST", "/api/playlists/{name}/tracks"),
                # the secret sign-in entry; every other single-segment path is a 404
                ("*", "/{entry}"),
                ("POST", "/api/admin/logout"),
                # management: answers only to a signed-in browser
                ("GET", "/api/config"),
                ("PATCH", "/api/config"),
                ("POST", "/api/config/reload"),
                ("GET", "/api/logs"),
                ("GET", "/api/permissions"),
                ("PATCH", "/api/permissions"),
                ("POST", "/api/permissions/group"),
                ("POST", "/api/restart"),
            },
        )

    async def test_management_endpoints_look_missing_to_visitors(self) -> None:
        ui, client, _player = await self._start_client()
        headers = {"X-MusicBot-CSRF": ui.csrf_token}
        missing = await client.get("/api/no-such-thing")
        missing_body = await missing.json()

        for path in ("/api/config", "/api/permissions", "/api/logs"):
            response = await client.get(path)
            self.assertEqual(response.status, 404, path)
            self.assertEqual(await response.json(), missing_body, path)

        for path in (
            "/api/restart", "/api/config/reload", "/api/permissions/group", "/api/admin/logout"
        ):
            for with_csrf in (headers, {}):
                response = await client.post(path, json={"mode": "soft"}, headers=with_csrf)
                self.assertEqual(response.status, 404, path)
                self.assertEqual(await response.json(), missing_body, path)

        response = await client.patch("/api/config", json={})
        self.assertEqual(response.status, 404)

    async def test_public_page_is_the_local_page_in_public_mode(self) -> None:
        _ui, client, _player = await self._start_client()

        response = await client.get("/")
        page = await response.text()

        self.assertEqual(response.status, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertIn('<html lang="zh-Hant" data-mode="public">', page)
        # no trace of the management sign-in on the page anyone can open
        for hint in ("admin-login", "admin-logout", "管理登入", "管理密碼", "data-admin-entry"):
            self.assertNotIn(hint, page)
        self.assertIn("<title>糖音機網頁控制中心</title>", page)
        self.assertIn("<small>公開控制中心</small>", page)
        self.assertNotIn("data-public-text", page)
        self.assertIn('property="og:image"', page)
        self.assertIn('src="/assets/app.js', page)

    async def test_link_preview_assets_are_served(self) -> None:
        _ui, client, _player = await self._start_client()

        for name, kind in (("favicon.svg", "image/svg+xml"), ("og-image.webp", "image/webp")):
            response = await client.get(f"/assets/{name}")
            self.assertEqual(response.status, 200, name)
            self.assertEqual(response.content_type, kind)

    async def test_public_unhandled_exception_returns_safe_chinese_error(self) -> None:
        base = self._public_class()

        class ExplodingPublicWebUI(base):
            async def _handle_status(self, _request):
                raise RuntimeError("database password=super-secret")

        _ui, client, _player = await self._start_client(ExplodingPublicWebUI)
        response = await client.get("/api/status")
        payload = await response.json()

        self.assertEqual(response.status, 500)
        self.assertEqual(payload["error"], "伺服器暫時無法處理請求，請稍後再試。")
        self.assertNotIn("super-secret", repr(payload))
        self.assertNotIn("password", repr(payload))

    async def test_public_handler_5xx_body_is_replaced_with_safe_error(self) -> None:
        base = self._public_class()

        class LeakingPublicWebUI(base):
            async def _handle_status(self, _request):
                return web.json_response(
                    {"error": "filesystem secret path"}, status=500
                )

        _ui, client, _player = await self._start_client(LeakingPublicWebUI)
        response = await client.get("/api/status")
        payload = await response.json()

        self.assertEqual(response.status, 500)
        self.assertEqual(payload["error"], "伺服器暫時無法處理請求，請稍後再試。")
        self.assertNotIn("filesystem secret path", repr(payload))

    async def test_public_handler_4xx_body_is_replaced_with_safe_chinese_error(self) -> None:
        base = self._public_class()

        class UnsafeClientErrorWebUI(base):
            async def _handle_status(self, _request):
                return web.json_response(
                    {"error": "C:\\private\\playlist.txt token=secret"}, status=400
                )

        _ui, client, _player = await self._start_client(UnsafeClientErrorWebUI)
        response = await client.get("/api/status")

        self.assertEqual(response.status, 400)
        payload = await response.json()
        self.assertEqual(payload, {"ok": False, "error": "請求內容不正確。"})
        self.assertNotIn("private", repr(payload))
        self.assertNotIn("token", repr(payload))

    async def test_scanner_probes_stay_out_of_the_warning_log(self) -> None:
        base = self._public_class()

        class RefusingWebUI(base):
            async def _handle_status(self, _request):
                return web.json_response({"error": "bad"}, status=400)

        ui, client, _player = await self._start_client(RefusingWebUI)

        with self.assertLogs("musicbot.webui_public", level="DEBUG") as logs:
            for path in ("/.env", "/info.php", "/wp-admin/setup.php", "/actuator/env"):
                self.assertEqual((await client.get(path)).status, 404)
            self.assertEqual((await client.options("/")).status, 405)
            self.assertEqual((await client.get("/api/config")).status, 404)
            # a real feature refusing a request is still worth a warning
            self.assertEqual((await client.get("/api/status")).status, 400)

        warnings = [record.getMessage() for record in logs.records if record.levelno >= logging.WARNING]
        self.assertEqual(warnings, ["Public Web UI handler returned HTTP 400 for GET /api/status"])
        # the probes are still there for anyone who turns on DEBUG
        self.assertTrue(any("GET /.env" in line for line in logs.output))


class PublicWebUIOptionsFileTests(unittest.TestCase):
    def test_example_disables_public_api_by_default(self) -> None:
        example = configparser.ConfigParser(interpolation=None)
        example.read("config/example_options.ini", encoding="utf-8")

        self.assertFalse(example.getboolean("WebUI", "WebUIPublicEnabled"))
        self.assertEqual(example.getint("WebUI", "WebUIPublicPort"), 8766)


if __name__ == "__main__":
    unittest.main()
