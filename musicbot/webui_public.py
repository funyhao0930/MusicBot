"""The public Web UI: the player for anyone with the link, management behind a password.

It binds to loopback only and is published by Tailscale Funnel, which terminates
HTTPS. Visitors get the same page as the local Web UI in public mode, with media
input limited to searches and YouTube links. Settings, permissions, logs and
restarts answer only to a browser signed in with the management password
(see musicbot/webui_admin.py).
"""

from __future__ import annotations

import asyncio
import contextvars
import html
import ipaddress
import logging
import pathlib
import re
import secrets
from typing import Any, Dict
from urllib.parse import parse_qs, urlsplit

from aiohttp import web

from .webui import MusicBotWebUI, is_loopback_host, public_api_routes
from .webui_admin import (
    DEFAULT_PASSWORD_PATH,
    SESSION_COOKIE,
    AdminAuth,
    AdminLocked,
    AdminNotConfigured,
    AdminWrongPassword,
)


log = logging.getLogger(__name__)

DEFAULT_PUBLIC_PORT = 8766
SITE_TITLE = "糖音機網頁控制中心"
SITE_DESCRIPTION = "手指輕點，免指令。無限暢享無廣告音樂!"
# True while the request being handled comes from a browser signed in with the
# management password. The playlist and requester helpers the base class calls
# take no request, so they read it from here.
_ADMIN_REQUEST: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "musicbot_public_admin_request", default=False
)
_PUBLIC_TEXT = re.compile(
    r'<(?P<tag>[a-z0-9]+)(?P<before>[^>]*?) data-public-text="(?P<text>[^"]*)"'
    r"(?P<after>[^>]*)>[^<]*</(?P=tag)>"
)
_SAFE_SERVER_ERROR = "伺服器暫時無法處理請求，請稍後再試。"
_SAFE_CLIENT_ERRORS = {
    400: "請求內容不正確。",
    401: "禁止存取。",
    403: "禁止存取。",
    404: "找不到此功能。",
    405: "不支援此操作。",
    409: "目前狀態無法完成此操作。",
}
_WRITE_METHODS = {"POST", "PATCH", "PUT", "DELETE"}
# urllib (and so yt-dlp) silently drops tabs and newlines, which turns
# "http\n://127.0.0.1/" back into a working URL after validation.
_CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f]")
# yt-dlp's generic extractor turns schemeless "host.tld/path" input into a URL.
_SCHEMELESS_URL = re.compile(r"[^\s/]+\.[^\s/]+/")
_URL_SCHEME = re.compile(r"^([a-z][a-z0-9+.-]*):(.*)$", re.IGNORECASE)
_YOUTUBE_VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
_YOUTUBE_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "music.youtube.com",
}


def validate_public_media_input(raw_value: Any) -> str:
    """Allow public searches and narrowly-scoped YouTube content URLs only."""
    value = str(raw_value or "").strip()
    if not value:
        raise ValueError("A search phrase or YouTube URL is required")
    if _CONTROL_CHARACTERS.search(value):
        raise ValueError("Public input cannot contain control characters")
    if value.startswith(("//", "\\\\")):
        raise ValueError("Scheme-relative URLs are not allowed")

    scheme_match = _URL_SCHEME.match(value)
    if scheme_match and scheme_match.group(2).startswith(" "):
        return value

    if not scheme_match:
        if _SCHEMELESS_URL.match(value):
            raise ValueError("Public URLs must be approved YouTube URLs")
        authority = value.split("/", 1)[0]
        host_candidate = authority.rsplit(":", 1)[0].strip("[]").lower()
        try:
            address = ipaddress.ip_address(host_candidate)
        except ValueError:
            address = None
        if (
            address is not None
            or host_candidate == "localhost"
            or host_candidate.endswith((".local", ".internal"))
            or (" " not in value and "." in host_candidate)
        ):
            raise ValueError("Public URLs must be approved YouTube URLs")
        return value

    scheme = scheme_match.group(1).lower()
    if scheme not in {"http", "https"} or not scheme_match.group(2).startswith("//"):
        raise ValueError("Public URLs must use HTTP or HTTPS")

    parsed = urlsplit(value)
    host = (parsed.hostname or "").lower().rstrip(".")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("Public URL has an invalid port") from exc
    if parsed.username or parsed.password or port not in {None, 80, 443}:
        raise ValueError("Public URL credentials and custom ports are not allowed")

    if host == "youtu.be":
        if not _YOUTUBE_VIDEO_ID.fullmatch(parsed.path.strip("/")):
            raise ValueError("YouTube short URL has an invalid video ID")
        return value

    if host not in _YOUTUBE_HOSTS:
        raise ValueError("Public URLs must point to YouTube")

    query = parse_qs(parsed.query)
    path = parsed.path.rstrip("/") or "/"
    if path == "/watch" and query.get("v"):
        return value
    if path == "/playlist" and query.get("list"):
        return value
    if any(path.startswith(prefix) and len(path) > len(prefix) for prefix in (
        "/shorts/", "/live/", "/embed/"
    )):
        return value
    raise ValueError("Only direct YouTube video and playlist URLs are allowed")


def build_public_html(local_html: str, *, origin: str = "", admin: bool = False) -> str:
    """Turn the local index.html into the public page without forking its markup.

    `admin` marks a browser signed in with the management password: the page then
    shows the management pages the public mode hides.
    """
    mode = "admin" if admin else "public"
    page = local_html.replace("\r\n", "\n")
    marker = '<html lang="zh-Hant">'
    if page.count(marker) != 1:
        raise ValueError("index.html must contain exactly one <html lang=\"zh-Hant\">")
    page = page.replace(marker, f'<html lang="zh-Hant" data-mode="{mode}">')
    page = re.sub(r"<title>[^<]*</title>", f"<title>{SITE_TITLE}</title>", page, count=1)
    page = _PUBLIC_TEXT.sub(
        lambda m: f"<{m['tag']}{m['before']}{m['after']}>{m['text']}</{m['tag']}>", page
    )

    title = html.escape(SITE_TITLE)
    description = html.escape(SITE_DESCRIPTION)
    image = html.escape(f"{origin}/assets/og-image.webp")
    meta = "\n".join(
        f"  {tag}"
        for tag in (
            f'<meta name="description" content="{description}">',
            f'<meta property="og:title" content="{title}">',
            f'<meta property="og:description" content="{description}">',
            '<meta property="og:type" content="website">',
            f'<meta property="og:image" content="{image}">',
            '<meta property="og:image:width" content="405">',
            '<meta property="og:image:height" content="451">',
            '<meta property="og:image:alt" content="糖音機 公開控制中心預覽圖片">',
            '<meta name="twitter:card" content="summary_large_image">',
            f'<meta name="twitter:title" content="{title}">',
            f'<meta name="twitter:description" content="{description}">',
            f'<meta name="twitter:image" content="{image}">',
            '<meta name="referrer" content="same-origin">',
            '<link rel="icon" href="/assets/favicon.svg" type="image/svg+xml">',
        )
    )
    return page.replace("</head>", f"{meta}\n</head>", 1)


class MusicBotPublicWebUI(MusicBotWebUI):
    """The internet-facing Web UI, bound to IPv4 loopback and published by Funnel."""

    def __init__(
        self,
        bot: Any,
        *,
        port: int = DEFAULT_PUBLIC_PORT,
        admin_password_path: pathlib.Path | str = DEFAULT_PASSWORD_PATH,
        admin_auth: AdminAuth | None = None,
        secure_cookies: bool = True,
    ) -> None:
        super().__init__(bot, host="127.0.0.1", port=port, auto_open=False)
        self.admin_auth = admin_auth or AdminAuth(admin_password_path)
        # Funnel serves the site over HTTPS. Browsers accept Secure cookies on
        # http://localhost too, so only tests that run without a browser turn this off.
        self.secure_cookies = secure_cookies
        # one password check at a time: scrypt is slow on purpose, and the lock counts in order
        self._login_lock = asyncio.Lock()

    def _web_requester(self, guild_id: int) -> Dict[str, Any] | None:
        # visitors are anonymous; a browser signed in with the management password is the owner
        if _ADMIN_REQUEST.get():
            return super()._web_requester(guild_id)
        return None

    @staticmethod
    def _is_admin(request: web.Request) -> bool:
        return bool(request.get("musicbot_admin"))

    def _status_extra(self, request: web.Request) -> Dict[str, Any]:
        return {
            "admin": self._is_admin(request),
            "admin_available": self.admin_auth.configured,
        }

    def _require_admin(self, handler: Any) -> Any:
        async def admin_only(request: web.Request) -> web.StreamResponse:
            if not self._is_admin(request):
                return self._error("請先登入管理模式", status=401)
            return await handler(request)

        return admin_only

    @web.middleware
    async def _public_security_middleware(
        self, request: web.Request, handler: Any
    ) -> web.StreamResponse:
        admin = self.admin_auth.session_valid(request.cookies.get(SESSION_COOKIE))
        request["musicbot_admin"] = admin
        admin_token = _ADMIN_REQUEST.set(admin)
        try:
            return await self._guarded(request, handler)
        finally:
            _ADMIN_REQUEST.reset(admin_token)

    async def _guarded(self, request: web.Request, handler: Any) -> web.StreamResponse:

        route_status = getattr(request.match_info.route, "status", None)
        if request.method in _WRITE_METHODS and route_status != 404:
            supplied_csrf = request.headers.get("X-MusicBot-CSRF", "")
            if not supplied_csrf or not secrets.compare_digest(
                supplied_csrf, self.csrf_token
            ):
                return self._error("禁止存取", status=403)

        try:
            response = await handler(request)
        except web.HTTPException as exc:
            log.warning(
                "Public Web UI returned HTTP %s for %s %s",
                exc.status,
                request.method,
                request.path,
            )
            return self._safe_error(exc.status)
        except Exception as exc:
            log.error(
                "Public Web UI request failed (%s) for %s %s",
                type(exc).__name__,
                request.method,
                request.path,
            )
            return self._safe_server_error()

        if response.status >= 400:
            # GET 404 is the normal "bot has no player in this guild yet" state
            # that the site polls every few seconds; it is not worth a warning.
            level = (
                logging.DEBUG
                if request.method == "GET" and response.status == 404
                else logging.WARNING
            )
            log.log(
                level,
                "Public Web UI handler returned HTTP %s for %s %s",
                response.status,
                request.method,
                request.path,
            )
            # the sign-in answers are written for visitors already, and a signed-in
            # owner needs the real reason a setting or permission was refused
            if (
                response.status < 500
                and (request.path.startswith("/api/admin/") or self._is_admin(request))
            ):
                return response
            return self._safe_error(response.status)
        return response

    @staticmethod
    def _safe_error(status: int) -> web.Response:
        if status >= 500:
            return MusicBotPublicWebUI._safe_server_error()
        message = _SAFE_CLIENT_ERRORS.get(status, "無法完成此請求。")
        return web.json_response({"ok": False, "error": message}, status=status)

    @staticmethod
    def _safe_server_error() -> web.Response:
        return web.json_response(
            {"ok": False, "error": _SAFE_SERVER_ERROR}, status=500
        )

    def create_app(self) -> web.Application:
        app = web.Application(middlewares=[self._public_security_middleware])
        admin = self._require_admin
        app.add_routes(
            [
                web.get("/", self._handle_index),
                web.get("/assets/{name}", self._handle_asset),
                # browsers ask for this on their own; answer with the site icon instead of a 404
                web.get("/favicon.ico", self._handle_favicon),
                *public_api_routes(self),
                web.post("/api/admin/login", self._handle_admin_login),
                web.post("/api/admin/logout", self._handle_admin_logout),
                web.get("/api/config", admin(self._handle_config)),
                web.patch("/api/config", admin(self._handle_config_patch)),
                web.post("/api/config/reload", admin(self._handle_config_reload)),
                web.get("/api/logs", admin(self._handle_logs)),
                web.get("/api/permissions", admin(self._handle_permissions)),
                web.patch("/api/permissions", admin(self._handle_permissions_patch)),
                web.post("/api/permissions/group", admin(self._handle_permission_group)),
                web.post("/api/restart", admin(self._handle_restart)),
            ]
        )
        return app

    @staticmethod
    def _request_origin(request: web.Request) -> str:
        """The address visitors used, for link previews (Funnel may forward it in headers)."""
        host = request.headers.get("X-Forwarded-Host", "").split(",", 1)[0].strip() or request.host
        scheme = request.headers.get("X-Forwarded-Proto", "").split(",", 1)[0].strip().lower()
        if scheme not in {"http", "https"}:
            scheme = "http" if is_loopback_host(host) else "https"
        if not re.fullmatch(r"[A-Za-z0-9.\-]+(:\d{1,5})?", host):
            return ""
        return f"{scheme}://{host}"

    async def _handle_index(self, request: web.Request) -> web.StreamResponse:
        index_file = self.asset_dir / "index.html"
        if not index_file.is_file():
            return self._error("Web UI assets are missing", status=500)
        page = build_public_html(
            index_file.read_text(encoding="utf-8"),
            origin=self._request_origin(request),
            admin=self._is_admin(request),
        )
        return web.Response(
            text=page,
            content_type="text/html",
            charset="utf-8",
            headers={"Cache-Control": "no-store"},
        )

    async def _handle_favicon(self, _request: web.Request) -> web.StreamResponse:
        return web.Response(status=302, headers={"Location": "/assets/favicon.svg"})

    async def _handle_admin_login(self, request: web.Request) -> web.Response:
        try:
            body = await self._json_body(request)
        except ValueError:
            return self._error("請求內容不正確。")
        password = body.get("password")
        if not isinstance(password, str) or not password:
            return self._error("請輸入管理密碼")

        async with self._login_lock:
            try:
                self.admin_auth.check_login_allowed()
                token = await asyncio.get_running_loop().run_in_executor(
                    None, self.admin_auth.login, password
                )
            except AdminNotConfigured:
                return web.json_response(
                    {"ok": False, "error": "管理登入尚未啟用", "code": "not_configured"},
                    status=403,
                )
            except AdminLocked as exc:
                return web.json_response(
                    {
                        "ok": False,
                        "error": f"密碼錯太多次，請 {exc.retry_after} 秒後再試",
                        "code": "locked",
                        "retry_after": exc.retry_after,
                    },
                    status=429,
                    headers={"Retry-After": str(exc.retry_after)},
                )
            except AdminWrongPassword:
                log.warning("Public Web UI management sign-in failed")
                return web.json_response(
                    {"ok": False, "error": "密碼不正確", "code": "wrong_password"},
                    status=401,
                )

        log.info("Public Web UI management sign-in succeeded")
        response = web.json_response({"ok": True, "admin": True})
        response.set_cookie(
            SESSION_COOKIE,
            token,
            max_age=self.admin_auth.session_ttl,
            path="/",
            httponly=True,
            samesite="Strict",
            secure=self.secure_cookies,
        )
        return response

    async def _handle_admin_logout(self, request: web.Request) -> web.Response:
        response = web.json_response({"ok": True, "admin": False})
        response.del_cookie(SESSION_COOKIE, path="/")
        return response

    def _playlist_sources(self, playlist: Any) -> list[str]:
        if _ADMIN_REQUEST.get():
            return super()._playlist_sources(playlist)
        safe_sources = []
        for source in playlist:
            try:
                validate_public_media_input(source)
            except ValueError:
                log.warning("Public Web UI omitted an unsupported playlist source")
                continue
            # keep the stored text so removing a track finds the exact line
            safe_sources.append(source)
        return safe_sources

    def _playlist_can_delete(self, name: str) -> bool:
        # Visitors never delete a whole playlist; the signed-in owner can, as on the local UI.
        if _ADMIN_REQUEST.get():
            return super()._playlist_can_delete(name)
        return False

    async def _handle_playlist_delete(self, request: web.Request) -> web.Response:
        if self._is_admin(request):
            return await super()._handle_playlist_delete(request)
        return self._error("Playlists cannot be deleted publicly", status=403)

    # The signed-in owner may add any source the local UI accepts; visitors are
    # limited to searches and YouTube links.
    async def _handle_queue_add(self, request: web.Request) -> web.Response:
        if self._is_admin(request):
            return await super()._handle_queue_add(request)
        try:
            body = await self._json_body(request)
            validate_public_media_input(body.get("query"))
        except ValueError as exc:
            return self._error(str(exc))
        return await super()._handle_queue_add(request)

    async def _handle_playlists_post(self, request: web.Request) -> web.Response:
        if self._is_admin(request):
            return await super()._handle_playlists_post(request)
        try:
            body = await self._json_body(request)
            if str(body.get("action", "")).strip().lower() == "add":
                validate_public_media_input(body.get("track"))
        except ValueError as exc:
            return self._error(str(exc))
        return await super()._handle_playlists_post(request)

    async def _handle_playlist_tracks_add(
        self, request: web.Request
    ) -> web.Response:
        if self._is_admin(request):
            return await super()._handle_playlist_tracks_add(request)
        try:
            body = await self._json_body(request)
            tracks = body.get("tracks")
            if isinstance(tracks, list):
                for track in tracks:
                    if isinstance(track, str):
                        validate_public_media_input(track)
        except ValueError as exc:
            return self._error(str(exc))
        return await super()._handle_playlist_tracks_add(request)
