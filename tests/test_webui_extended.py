import re
import tempfile
import subprocess
import unittest
from collections import deque
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace

from aiohttp.test_utils import TestClient, TestServer


class _Option:
    def __init__(
        self,
        section,
        option,
        dest,
        default,
        getter="get",
        editable=True,
        comment="",
        invisible=False,
    ):
        self.section = section
        self.option = option
        self.dest = dest
        self.default = default
        self.getter = getter
        self.editable = editable
        self.comment = comment
        self.invisible = invisible


class _Config:
    def __init__(self):
        self.default_volume = 0.25
        self._login_token = "never-return-this"
        self.register = SimpleNamespace(
            option_list=[
                _Option(
                    "MusicBot",
                    "DefaultVolume",
                    "default_volume",
                    0.15,
                    getter="getfloat",
                    comment="Default player volume",
                ),
                _Option(
                    "Credentials",
                    "Token",
                    "_login_token",
                    "",
                    editable=False,
                    comment="Discord token",
                ),
            ],
            get_config_option=lambda section, option: next(
                (
                    item
                    for item in self.register.option_list
                    if item.section == section and item.option == option
                ),
                None,
            ),
        )
        self.saved = []

    def update_option(self, option, value):
        if option.option == "DefaultVolume":
            try:
                parsed = float(value)
            except ValueError:
                return False
            setattr(self, option.dest, parsed)
            return True
        return False

    def save_option(self, option):
        self.saved.append(option.option)
        return True


class _Playlist:
    def __init__(self, entries):
        self.entries = deque(entries)

    def delete_entry_at_index(self, index):
        self.entries.rotate(-index)
        item = self.entries.popleft()
        self.entries.rotate(index)
        return item

    def insert_entry_at_index(self, index, entry):
        self.entries.rotate(-index)
        self.entries.appendleft(entry)
        self.entries.rotate(index)

    async def add_entry_from_info(self, info, **_kwargs):
        entry = SimpleNamespace(
            title=info.title,
            url=info.url,
            thumbnail_url=info.thumbnail_url,
            duration=info.duration,
            author=None,
        )
        self.entries.append(entry)
        return entry, len(self.entries)


class _Player:
    def __init__(self, guild, entries):
        self.voice_client = SimpleNamespace(
            guild=guild,
            channel=SimpleNamespace(id=7, name="深夜電台"),
            is_connected=lambda: True,
        )
        self.playlist = _Playlist(entries)
        self.current_entry = None
        self.progress = 0
        self.volume = 0.25
        self.is_playing = False
        self.is_paused = False
        self.is_stopped = True
        self.is_dead = False

    def play(self):
        self.is_stopped = False
        self.is_playing = True


class _Downloader:
    def __init__(self):
        self.calls = []
        self.fail_queries = set()

    async def extract_info(self, query, **_kwargs):
        self.calls.append(query)
        if query in self.fail_queries:
            raise RuntimeError("metadata lookup failed")
        return SimpleNamespace(
            title=f"Result for {query}",
            url="https://example.test/result",
            thumbnail_url="https://example.test/result.jpg",
            duration=120,
            has_entries=False,
        )


class _AutoPlaylist:
    def __init__(self, name, tracks=None):
        self.filename = f"{name}.txt"
        self.data = list(tracks or [])
        self.loaded = False

    def __iter__(self):
        return iter(self.data)

    def create_file(self):
        return None

    async def load(self, force=False):
        self.loaded = True

    async def add_track(self, track):
        if track not in self.data:
            self.data.append(track)

    async def remove_track(self, track, **_kwargs):
        self.data.remove(track)


class _AutoPlaylistManager:
    def __init__(self):
        self.playlists = {"default": _AutoPlaylist("default", ["track one"])}

    @property
    def playlist_names(self):
        return list(self.playlists)

    def discover_playlists(self):
        return None

    def get_playlist(self, filename):
        name = Path(filename).stem
        if name not in self.playlists:
            self.playlists[name] = _AutoPlaylist(name)
        return self.playlists[name]

    def playlist_exists(self, filename):
        return Path(filename).stem in self.playlists

    def is_protected_playlist(self, filename):
        return Path(filename).stem in {"default", "history", "autoplaylist"}

    def delete_playlist(self, filename):
        name = Path(filename).stem
        if name in {"default", "history", "autoplaylist"}:
            raise PermissionError("System playlists are protected")
        if name not in self.playlists:
            raise LookupError("Playlist does not exist")
        del self.playlists[name]


class _Permissions:
    def __init__(self):
        option = _Option(
            "Default",
            "MaxSongs",
            "max_songs",
            8,
            getter="getint",
            comment="Maximum queued songs",
        )
        self.groups = {"Default": SimpleNamespace(name="Default", max_songs=8)}
        self.register = SimpleNamespace(
            option_list=[option],
            get_config_option=lambda section, name: next(
                (
                    item
                    for item in self.register.option_list
                    if item.section == section and item.option == name
                ),
                None,
            ),
            get_option_dict=lambda group: {
                item.option: item
                for item in self.register.option_list
                if item.section == group
            },
        )
        self.saved = []

    def update_option(self, option, value):
        try:
            parsed = int(value)
        except ValueError:
            return False
        self.groups[option.section].max_songs = parsed
        return True

    def save_group(self, group):
        self.saved.append(group)
        return True

    def add_group(self, name):
        self.groups[name] = SimpleNamespace(name=name, max_songs=8)
        self.register.option_list.append(
            _Option(
                name,
                "MaxSongs",
                "max_songs",
                8,
                getter="getint",
                comment="Maximum queued songs",
            )
        )

    def remove_group(self, name):
        del self.groups[name]
        self.register.option_list = [
            option
            for option in self.register.option_list
            if option.section != name
        ]


class WebUIExtendedAPITests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from musicbot.webui import MusicBotWebUI

        self.temp = tempfile.TemporaryDirectory()
        self.log_file = Path(self.temp.name) / "musicbot.log"
        self.log_file.write_text(
            "INFO ready\nToken = super-secret\nERROR playback failed\n",
            encoding="utf-8",
        )
        self.guild = SimpleNamespace(id=1, name="測試伺服器", unavailable=False)
        self.entry = SimpleNamespace(
            title="Night Drive",
            url="https://example.test/1",
            thumbnail_url="",
            duration=183,
            author=None,
        )
        self.config = _Config()
        self.player = _Player(self.guild, [self.entry])
        self.bot = SimpleNamespace(
            guilds=[self.guild],
            players={1: self.player},
            config=self.config,
            permissions=_Permissions(),
            downloader=_Downloader(),
            playlist_mgr=_AutoPlaylistManager(),
            user=SimpleNamespace(id=9, name="MusicBot"),
            _init_time=100.0,
            init_ok=True,
            network_outage=False,
            latency=0.01,
            exit_signal=None,
            logout_called_by_test=False,
            server_data={},
        )

        async def logout():
            self.bot.logout_called_by_test = True

        self.bot.logout = logout
        self.webui = MusicBotWebUI(
            self.bot,
            host="127.0.0.1",
            port=8765,
            log_file=self.log_file,
        )
        self.client = TestClient(TestServer(self.webui.create_app()))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        self.temp.cleanup()

    def _headers(self):
        return {
            "Origin": str(self.client.make_url("/"))[:-1],
            "X-MusicBot-CSRF": self.webui.csrf_token,
        }

    async def test_root_and_assets_expose_the_animated_player_ui(self):
        response = await self.client.get("/")
        self.assertEqual(response.status, 200)
        html = await response.text()
        self.assertIn("糖音機 控制中心", html)
        self.assertIn("<strong>糖音機</strong>", html)
        self.assertIn("糖音機 會依序播放", html)
        self.assertIn('aria-label="糖音機 日誌"', html)
        self.assertIn("控制台暫時失去 糖音機 回應", html)
        self.assertIn("正在播放", html)
        self.assertIn('id="new-playlist"', html)
        self.assertIn('id="permission-add-group"', html)
        self.assertIn('id="restart-soft"', html)
        self.assertIn('id="restart-full"', html)
        self.assertIn('id="transport-shuffle"', html)
        self.assertIn('id="transport-previous"', html)
        self.assertIn('id="transport-next"', html)
        self.assertIn('id="transport-repeat"', html)
        self.assertIn('id="transport-stop"', html)
        self.assertIn('id="queue-clear"', html)
        self.assertIn('id="queue-select-all"', html)
        self.assertIn('id="queue-add-to-playlist"', html)
        self.assertIn('id="queue-playlist-dialog"', html)
        self.assertIn('data-action="previous"', html)
        self.assertIn('aria-label="上一首"', html)
        self.assertIn('id="playlist-delete"', html)
        # transport glyphs are inline SVG so their arrowheads, bars and halves can animate
        self.assertIn('class="transport-glyph"', html)
        self.assertIn('class="pp-l"', html)
        self.assertIn('id="repeat-one-badge"', html)
        self.assertIn('id="progress-track"', html)
        self.assertIn('id="volume-icon"', html)
        self.assertIn('aria-pressed="false"', html)
        self.assertIn('/assets/styles.css?v=28', html)
        self.assertIn('/assets/app.js?v=49', html)
        # phones open the sidebar as a drawer from the top bar's menu button
        self.assertIn('id="nav-toggle" type="button" aria-controls="sidebar" aria-expanded="false"', html)
        self.assertIn('id="nav-scrim"', html)

        response = await self.client.get("/assets/styles.css")
        self.assertEqual(response.status, 200)
        css = await response.text()
        self.assertIn("--motion-page", css)
        self.assertIn("prefers-reduced-motion", css)
        self.assertIn("@keyframes page-in", css)
        self.assertIn("@keyframes page-out", css)
        self.assertIn("@keyframes queue-in", css)
        self.assertIn("@keyframes control-pop", css)
        self.assertIn("@keyframes saved-flash", css)
        self.assertIn("@keyframes toast-in", css)
        self.assertIn("@keyframes title-loading-pulse", css)
        self.assertIn(".transport-icon", css)
        self.assertIn(".transport-main", css)
        self.assertIn(".transport-state-dot", css)
        self.assertIn("@keyframes kick-ne", css)
        self.assertIn("@keyframes skip-fwd", css)
        self.assertIn(".progress-track.is-scrubbing", css)

        self.assertIn('src="/assets/meme-dance.webp"', html)
        self.assertIn('id="log-empty"', html)
        response = await self.client.get("/assets/meme-hey.webp")
        self.assertEqual(response.status, 200)
        self.assertEqual(response.content_type, "image/webp")
        self.assertTrue((await response.read()).startswith(b"RIFF"))

        # the self-hosted UI face must be served as bytes, not decoded as text
        self.assertIn('/assets/instrument-sans-latin-wght.woff2', html)
        # Figtree, 2.0's face, stays served for the one-time upgrade overlay that still shows the 2.0 look
        for font in ("instrument-sans-latin-wght.woff2", "figtree-latin-wght.woff2"):
            response = await self.client.get(f"/assets/{font}")
            self.assertEqual(response.status, 200, font)
            self.assertEqual(response.content_type, "font/woff2")
            self.assertTrue((await response.read()).startswith(b"wOF2"), font)

        response = await self.client.get("/assets/app.js")
        self.assertEqual(response.status, 200)
        javascript = await response.text()
        # the phone queue drawer's closed line comes from the CSS lengths, not the hidden #main-nav (which read 0 and
        # made the drawer jump), and a tap on the captured grabber is decided on pointerup
        self.assertIn("width:var(--bottom-ui,0px)", javascript)
        self.assertNotIn('$("#main-nav")?.getBoundingClientRect', javascript)
        self.assertIn('event.type === "pointerup" && (onGrabber || !open)', javascript)
        self.assertIn("/api/playlists", javascript)
        self.assertIn("/api/permissions/group", javascript)
        self.assertIn("/api/restart", javascript)
        self.assertIn("image.onload = () =>", javascript)
        self.assertIn("image.onerror = () =>", javascript)
        self.assertIn('image.removeAttribute("src")', javascript)
        self.assertIn("fallback.hidden = false", javascript)
        self.assertIn('const shuffle = $("#transport-shuffle")', javascript)
        self.assertIn('const previous = $("#transport-previous")', javascript)
        self.assertIn('const repeat = $("#transport-repeat")', javascript)
        self.assertIn('repeat.dataset.action = nextAction', javascript)
        self.assertIn('previous.disabled = state.mutationBusy || !player?.can_previous', javascript)
        self.assertIn('class="playlist-queue icon-button"', javascript)
        self.assertIn('/api/playlists/${encodeURIComponent(name)}/tracks', javascript)
        self.assertIn('queue-playlist-dialog', javascript)
        self.assertIn("歌名載入中…", javascript)
        self.assertIn("playlist-track-title-loading", javascript)
        self.assertIn('DELETE', javascript)

        response = await self.client.get("/assets/icon-shuffle.svg")
        self.assertEqual(response.status, 200)
        self.assertEqual(response.content_type, "image/svg+xml")
        self.assertIn("<svg", await response.text())

    async def test_volume_control_is_grouped_with_transport_controls(self):
        class _TransportVolumeParser(HTMLParser):
            def __init__(self):
                super().__init__()
                self.stack = []
                self.volume_is_in_transport = False

            def handle_starttag(self, tag, attrs):
                attributes = dict(attrs)
                is_transport = (
                    tag == "div"
                    and "transport" in attributes.get("class", "").split()
                )
                parent_is_transport = self.stack[-1][1] if self.stack else False
                is_in_transport = parent_is_transport or is_transport
                if attributes.get("id") == "volume-range":
                    self.volume_is_in_transport = is_in_transport
                if tag not in {"input", "img", "meta", "link", "br", "hr"}:
                    self.stack.append((tag, is_in_transport))

            def handle_endtag(self, _tag):
                if self.stack:
                    self.stack.pop()

        response = await self.client.get("/")
        self.assertEqual(response.status, 200)
        parser = _TransportVolumeParser()
        parser.feed(await response.text())

        self.assertTrue(parser.volume_is_in_transport)

    async def test_long_track_titles_scroll_only_when_they_overflow(self):
        response = await self.client.get("/")
        self.assertEqual(response.status, 200)
        html = await response.text()
        self.assertIn('id="track-title-viewport"', html)

        response = await self.client.get("/assets/styles.css")
        self.assertEqual(response.status, 200)
        css = await response.text()
        self.assertIn("@keyframes title-marquee", css)
        self.assertIn("mask-image", css)
        self.assertIn("-webkit-mask-image", css)

        app_js = Path(__file__).parents[1] / "musicbot" / "webui_assets" / "app.js"
        harness = r"""
const fs = require("fs");
const vm = require("vm");
const source = fs.readFileSync(process.argv[1], "utf8");

function createClassList() {
  const values = new Set();
  return {
    add(name) { values.add(name); },
    remove(name) { values.delete(name); },
    toggle(name, force) {
      if (force === undefined) {
        if (values.has(name)) values.delete(name);
        else values.add(name);
      } else if (force) values.add(name);
      else values.delete(name);
    },
    contains(name) { return values.has(name); },
  };
}

const properties = new Map();
const viewport = {
  clientWidth: 420,
  classList: createClassList(),
  style: {
    setProperty(name, value) { properties.set(name, value); },
    removeProperty(name) { properties.delete(name); },
  },
};
const title = { scrollWidth: 680, textContent: "A very long track title" };
const document = {
  addEventListener() {},
  querySelector(selector) {
    if (selector === "#track-title-viewport") return viewport;
    if (selector === "#track-title") return title;
    return null;
  },
  querySelectorAll() { return []; },
};
const context = {
  document,
  window: { addEventListener() {}, confirm() { return false; }, prompt() { return null; } },
  console,
  fetch: async () => { throw new Error("unexpected fetch"); },
  performance: { now: () => 0 },
  requestAnimationFrame() {},
  setInterval() {},
  setTimeout() {},
  URLSearchParams,
  encodeURIComponent,
};
vm.createContext(context);
vm.runInContext(source, context);

vm.runInContext("updateTrackTitleOverflow()", context);
if (!viewport.classList.contains("is-overflowing")) {
  throw new Error("overflowing title did not enable marquee mode");
}
if (properties.get("--title-overflow") !== "260px") {
  throw new Error(`wrong marquee distance: ${properties.get("--title-overflow")}`);
}

title.scrollWidth = 300;
vm.runInContext("updateTrackTitleOverflow()", context);
if (viewport.classList.contains("is-overflowing")) {
  throw new Error("short title incorrectly kept marquee mode enabled");
}
if (properties.has("--title-overflow")) {
  throw new Error("short title kept the previous marquee distance");
}
"""
        result = subprocess.run(
            ["node", "-e", harness, str(app_js)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    async def test_queue_does_not_rebuild_when_snapshot_is_unchanged(self):
        response = await self.client.get("/assets/styles.css")
        self.assertEqual(response.status, 200)
        css = await response.text()
        self.assertIn("overflow-x: hidden", css)
        self.assertIn("overflow-y: auto", css)

        app_js = Path(__file__).parents[1] / "musicbot" / "webui_assets" / "app.js"
        harness = r"""
const fs = require("fs");
const vm = require("vm");
const source = fs.readFileSync(process.argv[1], "utf8");

function createElement() {
  const parts = {};
  return {
    children: [],
    hidden: false,
    textContent: "",
    className: "",
    draggable: false,
    dataset: {},
    listeners: {},
    classList: { add() {}, remove() {}, toggle() {} },
    addEventListener(name, callback) { this.listeners[name] = callback; },
    replaceChildren(...nodes) {
      this.replaceCount = (this.replaceCount || 0) + 1;
      this.children = nodes;
    },
    querySelector(selector) {
      if (!parts[selector]) parts[selector] = createElement();
      return parts[selector];
    },
    set innerHTML(value) {},
  };
}

const list = createElement();
const count = createElement();
const empty = createElement();
const document = {
  addEventListener() {},
  createElement,
  querySelector(selector) {
    if (selector === "#queue-list") return list;
    if (selector === "#queue-count") return count;
    if (selector === "#queue-empty") return empty;
    return createElement();
  },
  querySelectorAll() { return []; },
};
const context = {
  document,
  window: { addEventListener() {}, confirm() { return false; }, prompt() { return null; } },
  console,
  fetch: async () => { throw new Error("unexpected fetch"); },
  performance: { now: () => 0 },
  requestAnimationFrame() {},
  setInterval() {},
  setTimeout() {},
  URLSearchParams,
  encodeURIComponent,
};
vm.createContext(context);
vm.runInContext(source, context);

const firstSnapshot = [{
  title: "Night Drive",
  url: "https://example.test/night-drive",
  duration: 180,
  requested_by: "tester",
}];
vm.runInContext(`renderQueue(${JSON.stringify(firstSnapshot)})`, context);
vm.runInContext(`renderQueue(${JSON.stringify(firstSnapshot)})`, context);
if (list.replaceCount !== 1) {
  throw new Error(`unchanged queue rebuilt ${list.replaceCount} times`);
}

const changedSnapshot = [{ ...firstSnapshot[0], duration: 181 }];
vm.runInContext(`renderQueue(${JSON.stringify(changedSnapshot)})`, context);
if (list.replaceCount !== 2) {
  throw new Error("changed queue did not rebuild");
}
"""
        result = subprocess.run(
            ["node", "-e", harness, str(app_js)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    async def test_frontend_reorder_keeps_the_previous_queue_when_the_api_rejects(self):
        app_js = Path(__file__).parents[1] / "musicbot" / "webui_assets" / "app.js"
        harness = r"""
const fs = require("fs");
const vm = require("vm");
const source = fs.readFileSync(process.argv[1], "utf8");
const calls = [];
const responses = [];
const document = {
  body: { classList: { toggle() {} } },
  addEventListener() {},
  querySelector() { return { disabled: false, textContent: "", classList: { toggle() {} } }; },
  querySelectorAll() { return []; },
};
const context = {
  document,
  window: { addEventListener() {}, confirm() { return false; }, prompt() { return null; } },
  console,
  fetch: async (path, options) => {
    calls.push({ path, options });
    return responses.shift();
  },
  performance: { now: () => 0 },
  requestAnimationFrame() {},
  setInterval() {},
  setTimeout() {},
  URLSearchParams,
  encodeURIComponent,
};
vm.createContext(context);
vm.runInContext(source, context);
vm.runInContext(`
  setMutationBusy = busy => { state.mutationBusy = busy; };
  renderQueue = queue => { globalThis.renderedQueue = queue.map(item => item.title); };
  toast = message => { globalThis.lastToast = message; };
  state.guildId = "guild-1";
  state.player = { queue: [{ title: "First" }, { title: "Second" }] };
`, context);

const response = (ok, payload) => ({
  ok,
  status: ok ? 200 : 500,
  text: async () => JSON.stringify(payload),
});
(async () => {
  responses.push(response(true, { queue: [{ title: "Second" }, { title: "First" }] }));
  await vm.runInContext("reorderQueue(1, 0)", context);
  if (calls.length !== 1 || calls[0].path !== "/api/queue/reorder") throw new Error("reorder endpoint was not called");
  const payload = JSON.parse(calls[0].options.body);
  if (payload.source_index !== 1 || payload.target_index !== 0) throw new Error("reorder indexes are wrong");
  if (context.renderedQueue.join(",") !== "Second,First") throw new Error("successful reorder did not render the response queue");
  // later re-renders read the snapshot, so it has to carry the new order too
  if (vm.runInContext("state.player.queue.map(item => item.title).join(',')", context) !== "Second,First") {
    throw new Error("successful reorder left the player snapshot on the old order");
  }

  responses.push(response(false, { error: "reorder failed" }));
  await vm.runInContext("reorderQueue(0, 1)", context);
  if (context.renderedQueue.join(",") !== "Second,First") throw new Error("failed reorder did not restore the previous queue");

  vm.runInContext("state.mutationBusy = true", context);
  await vm.runInContext("reorderQueue(0, 1)", context);
  if (calls.length !== 2) throw new Error("busy gate submitted a duplicate reorder");
})().catch(error => { console.error(error.stack); process.exit(1); });
"""
        result = subprocess.run(
            ["node", "-e", harness, str(app_js)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    async def test_interface_31_is_the_only_interface(self):
        response = await self.client.get("/")
        html = await response.text()
        # 3.1 retired 2.0 and the version switch: one interface, a night / day theme applied before the first paint
        for gone in ('data-ui-version=', 'id="ui-intro"', "musicbot.uiWelcome", "musicbot.uiOldie", 'media="not all"', "不再顯示"):
            self.assertNotIn(gone, html)
        self.assertIn('root.dataset.ui = "3"', html)
        self.assertIn('localStorage.getItem("musicbot.uiTheme")', html)
        self.assertIn('<meta name="color-scheme" content="dark light">', html)
        self.assertIn('class="ui-version-tag"', html)
        self.assertIn('id="ui-theme-toggle"', html)
        self.assertIn('id="queue-grabber"', html)
        self.assertIn('data-px="play"', html)
        # the theme switch sits in the sidebar, outside the local-only pages, so public viewers get it too
        self.assertLess(html.index('id="sidebar-prefs"'), html.index('<main class="main panel"'))
        # a browser that has not seen 3.1 upgrades from the look it had; storage-blocked or old browsers skip it
        self.assertIn('localStorage.getItem("musicbot.uiIntroSeen.v31")', html)
        self.assertIn('"attachShadow" in Element.prototype', html)
        # the upgrade overlay is up before the design system and app.js run; the bridge needs the bundle
        order = ["lumen-upgrade.js", "lumen.js", "lumen-bundle.js", "lumen-bridge.js", "app.js"]
        positions = [html.index(f"/assets/{name}?v=") for name in order]
        self.assertEqual(positions, sorted(positions))

        response = await self.client.get("/assets/styles-v3.css")
        self.assertEqual(response.status, 200)
        self.assertEqual(response.content_type, "text/css")
        css = await response.text()
        self.assertIn('[data-ui="3"]', css)
        self.assertIn('[data-theme="light"]', css)
        self.assertIn("prefers-reduced-motion", css)
        self.assertNotIn("v3-welcome", css)
        # night ⇄ day crossfades the whole page on easeOutExpo through a view transition
        self.assertIn("html.is-theme-fading::view-transition-old(root)", css)
        self.assertIn("cubic-bezier(.16, 1, .3, 1)", css)
        response = await self.client.get("/assets/styles.css")
        skeleton_css = await response.text()
        for gone in ("oldie", ".ui-intro", ".ui-version-option", "is-ui-leaving"):
            self.assertNotIn(gone, skeleton_css)

        for font in (
            "instrument-sans-latin-wght.woff2",
            "instrument-sans-latin-ext-wght.woff2",
            "doto-latin-wght.woff2",
            "geist-mono-latin-wght.woff2",
        ):
            self.assertIn(f"/assets/{font}", css)
            response = await self.client.get(f"/assets/{font}")
            self.assertEqual(response.status, 200, font)
            self.assertEqual(response.content_type, "font/woff2")
            self.assertTrue((await response.read()).startswith(b"wOF2"), font)

        # the rest of the page keeps the React-free port of the design system's styles
        response = await self.client.get("/assets/lumen.css")
        self.assertEqual(response.status, 200)
        self.assertEqual(response.content_type, "text/css")
        lumen_css = await response.text()
        for rule in (".lg-glass", ".lg-rim-outer", ".lg-btn-lit", ".lg-switch", ".lg-toast"):
            self.assertIn(rule, lumen_css)
        self.assertNotIn("fonts.googleapis.com", lumen_css)
        response = await self.client.get("/assets/lumen.js")
        self.assertEqual(response.status, 200)
        self.assertIn("window.LumenLite", await response.text())

    async def test_lumen_31_assets_are_served(self):
        # the design system's real bundle (React + WebGL glass), self-hosted fonts instead of Google Fonts
        response = await self.client.get("/assets/lumen-bundle.js")
        self.assertEqual(response.status, 200)
        self.assertIn("javascript", response.content_type)
        bundle = await response.text()
        self.assertIn("Defines window.Lumen", bundle[:600])
        self.assertIn("var Lumen=", bundle[:1000])

        response = await self.client.get("/assets/lumen-bridge.js")
        self.assertEqual(response.status, 200)
        self.assertIn("javascript", response.content_type)
        bridge = await response.text()
        self.assertIn("window.LumenBridge", bridge)
        for component in ("GlassButton", "RangeSlider", "ThemeToggle", "PixelDisplay", "GlassSelect",
                          "GlassTabs", "GlassCard", "GlassToaster", "Switch", "Checkbox"):
            self.assertIn(component, bridge)
        # every control wears real glass, including the ones app.js builds later (settings rows, permission groups)
        self.assertIn("function scan(node)", bridge)
        self.assertIn("function watchPage()", bridge)
        self.assertIn("function sweep()", bridge)
        # the page nav: a column in the sidebar, which a phone opens as the menu drawer (no tab bar docked at the bottom)
        self.assertIn('orientation: "vertical"', bridge)
        self.assertNotIn('backdrop(host, "tabbar"', bridge)
        # a new toast replaces the one before; the glass looks again after a page switch
        self.assertIn("L.toast.dismiss(lastToast)", bridge)
        self.assertIn("function refreshGlassOnPageSwitch()", bridge)

        response = await self.client.get("/assets/styles-lumen.css")
        self.assertEqual(response.status, 200)
        self.assertEqual(response.content_type, "text/css")
        lumen_css = await response.text()
        # native twins leave the layout (the glass engine skips display: none) and 3.0's faux-glass variables stay out
        self.assertIn("html.lumen-bridge .lumen-twin { display: none !important; }", lumen_css)
        self.assertIn("[data-glass-host] { --glass-tint: initial;", lumen_css)
        # glass behind boxes (fields, dialogs, the mini player) and the surfaces 3.0 glazed with CSS now flat
        self.assertIn(".lumen-host.lumen-backdrop { position: absolute; inset: 0;", lumen_css)
        self.assertIn("-webkit-backdrop-filter: none !important; backdrop-filter: none !important;", lumen_css)
        self.assertIn('[data-ui="3"] .player-bar { background: var(--surface); box-shadow: none;', lumen_css)
        # pages switch with a direction; a phone clips the side slide so the browser never zooms out
        self.assertIn('.app-shell[data-page-dir="back"]', lumen_css)
        self.assertIn("@keyframes pg-in", lumen_css)
        self.assertIn(".main { overflow-x: clip; }", lumen_css)
        # the bundle's Tailwind preflight zeroes margins: modal dialogs get their centring back
        self.assertIn("html.lumen-bridge dialog:modal { margin: auto; }", lumen_css)
        # a twin the page hides takes its glass with it
        self.assertIn('html[data-mode="public"] [data-local-only] + .lumen-host', lumen_css)
        # the upgrade hides the app until its overlay is up; a failsafe brings it back even if no script runs
        self.assertIn("html[data-upgrade-from]:not(.is-upgrading) .app-shell", lumen_css)
        self.assertIn("upgrade-failsafe", lumen_css)
        # transport presses move the dots themselves; the glass engine keeps the scale, so CSS never transitions it
        self.assertIn("var GLYPH_MOTION = {", bridge)
        self.assertIn("playGlyph(host, name)", bridge)
        self.assertIn('h("span", { key: icon, className: "lumen-pp" }', bridge)
        self.assertIn("@keyframes lumen-dot-in", lumen_css)
        self.assertNotIn("transition: scale", lumen_css)
        # the phone dock: the queue drawer on the bottom edge and the transport above it; the page nav is not docked
        # there any more but lives in the sidebar, which slides in from the left behind the top bar's menu button
        self.assertIn('[data-ui="3"] .queue-scrim { animation: none; }', lumen_css)
        self.assertIn("--bottom-ui: env(safe-area-inset-bottom);", lumen_css)
        self.assertNotIn("--nav-lift", lumen_css)
        self.assertIn('[data-ui="3"] .app-shell.is-nav-open .sidebar {', lumen_css)
        self.assertIn(".app-shell.is-nav-open .nav-scrim { pointer-events: auto; opacity: 1; }", lumen_css)
        self.assertIn("@media (min-width: 861px) { .nav-toggle, .nav-toggle + .lumen-host, .nav-scrim { display: none; } }", lumen_css)
        self.assertIn(".lumen-host-theme .lumen-toggle-sm { --w: 64px;", lumen_css)

        response = await self.client.get("/assets/lumen-upgrade.js")
        self.assertEqual(response.status, 200)
        self.assertIn("javascript", response.content_type)
        upgrade = await response.text()
        self.assertIn('"musicbot.uiIntroSeen.v31"', upgrade)
        self.assertIn("糖音機 3.1 更新了", upgrade)

        # the old looks live on only inside the upgrade overlay's shadow root, scoped to :host
        for name in ("legacy-2.css", "legacy-3.css", "legacy-3-glass.css"):
            response = await self.client.get(f"/assets/{name}")
            self.assertEqual(response.status, 200, name)
            self.assertEqual(response.content_type, "text/css", name)
            legacy = re.sub(r"/\*.*?\*/", "", await response.text(), flags=re.S)
            self.assertIn(":host", legacy, name)
            self.assertNotIn('[data-ui="3"]', legacy, name)
            self.assertNotIn(":root", legacy, name)

    async def test_upgrade_runs_only_for_browsers_that_have_not_seen_31(self):
        upgrade_js = Path(__file__).parents[1] / "musicbot" / "webui_assets" / "lumen-upgrade.js"
        harness = r"""
const fs = require("fs");
const vm = require("vm");
const source = fs.readFileSync(process.argv[1], "utf8");
for (const from of [undefined, "", "4"]) {
  let touched = false;
  const poke = () => { touched = true; return null; };
  const context = {
    window: { addEventListener: poke },
    document: { documentElement: { dataset: from === undefined ? {} : { upgradeFrom: from } }, createElement: poke,
                addEventListener: poke, readyState: "complete", querySelector: poke, getElementById: poke },
    localStorage: { getItem() { return null; }, setItem: poke, removeItem: poke },
    matchMedia() { return { matches: false }; },
    setTimeout: poke, setInterval: poke,
    console,
  };
  vm.createContext(context);
  vm.runInContext(source, context);
  if (touched) throw new Error(`data-upgrade-from=${from} must leave the page alone`);
}
"""
        result = subprocess.run(
            ["node", "-e", harness, str(upgrade_js)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    async def test_lumen_port_stays_out_of_v2(self):
        lumen_js = Path(__file__).parents[1] / "musicbot" / "webui_assets" / "lumen.js"
        harness = r"""
const fs = require("fs");
const vm = require("vm");
const source = fs.readFileSync(process.argv[1], "utf8");
const root = { dataset: { ui: "2" } };
const touched = [];
const element = {
  dataset: {},
  classList: { add(...names) { touched.push(names.join(" ")); }, contains() { return false; } },
  appendChild() { touched.push("append"); },
  insertBefore() { touched.push("insert"); },
  addEventListener() {},
};
const context = {
  window: {},
  document: { documentElement: root, createElement() { throw new Error("2.0 must not build glass"); } },
  navigator: {},
  CSS: { supports() { return false; } },
  getComputedStyle() { return { getPropertyValue() { return ""; } }; },
  console,
};
vm.createContext(context);
vm.runInContext(source, context);
const L = context.window.LumenLite;
if (!L) throw new Error("LumenLite was not exposed");
if (L.active()) throw new Error("data-ui=2 must read as inactive");
L.button(element);
L.field(element);
if (L.range(element) !== null || L.switchify(element) !== null || L.pill(element, { items: "x", active: "x" }) !== null) {
  throw new Error("enhancers must do nothing in 2.0");
}
if (touched.length) throw new Error(`2.0 element was changed: ${touched.join(", ")}`);
root.dataset.ui = "3";
if (!L.active()) throw new Error("data-ui=3 should read as active");
"""
        result = subprocess.run(
            ["node", "-e", harness, str(lumen_js)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    async def test_frontend_ui_theme_preferences(self):
        app_js = Path(__file__).parents[1] / "musicbot" / "webui_assets" / "app.js"
        harness = r"""
const fs = require("fs");
const vm = require("vm");
const source = fs.readFileSync(process.argv[1], "utf8");
const store = new Map();
let blocked = false;
const rootClasses = new Set();
const root = { dataset: { ui: "3" }, classList: { add(name) { rootClasses.add(name); }, remove(name) { rootClasses.delete(name); } }, style: { setProperty() {} } };
const meta = { content: "", setAttribute(key, value) { this[key] = value; } };
const toggle = { checked: false, attrs: {}, setAttribute(key, value) { this.attrs[key] = value; } };
const bridged = [];
const document = {
  documentElement: root,
  addEventListener() {},
  querySelector(selector) { return selector === "#ui-theme-toggle" ? toggle : selector.startsWith("meta") ? meta : null; },
  querySelectorAll() { return []; },
};
const context = {
  document,
  window: { addEventListener() {} },
  location: { reload() { throw new Error("3.1 has no version to reload into"); } },
  localStorage: {
    getItem(key) { if (blocked) throw new Error("blocked"); return store.has(key) ? store.get(key) : null; },
    setItem(key, value) { if (blocked) throw new Error("blocked"); store.set(key, String(value)); },
  },
  matchMedia() { return { matches: false }; },
  console,
  performance: { now: () => 0 },
  requestAnimationFrame() {},
  setInterval() {},
  setTimeout() {},
  LumenBridge: { syncTheme(light) { bridged.push(light); } },
};
context.globalThis = context;
vm.createContext(context);
vm.runInContext(source, context);
const run = code => vm.runInContext(code, context);

for (const gone of ["uiVersion", "setUiVersion", "shouldShowUiIntro", "playUiWelcome", "playUiOldie", "welcomeMarkMarkup", "enhanceLumen", "BRIDGED_CONTROLS"]) {
  if (run(`typeof ${gone}`) !== "undefined") throw new Error(`${gone} should be gone with the version switch`);
}

if (run("uiTheme()") !== "dark") throw new Error("night should be the default");
run('setUiTheme("light")');
if (root.dataset.theme !== "light" || store.get("musicbot.uiTheme") !== "light") throw new Error("day theme was not applied");
if (!toggle.checked || toggle.attrs["aria-label"] !== "晝主題：開") throw new Error("the native switch should follow the theme");
if (bridged.at(-1) !== true) throw new Error("the design system's glass should turn to the day light");
if (meta.content !== "#e8e6e1") throw new Error("the browser chrome should take the day surface");
run('setUiTheme("sepia")');
if (root.dataset.theme !== "dark" || bridged.at(-1) !== false || meta.content !== "#08090b") throw new Error("anything but light should be night");

blocked = true;
if (run('readPreference("musicbot.uiTheme")') !== null) throw new Error("blocked storage should read as unset");
run('setUiTheme("light")');
if (root.dataset.theme !== "light") throw new Error("blocked storage must not stop the theme switch");

const markup = run('pixelIconMarkup("play")');
if (!markup.includes("<rect") || !markup.includes('class="px-on"')) throw new Error("pixel glyphs did not render");
if (run('pixelIconMarkup("missing")') !== "") throw new Error("unknown glyphs should be left alone");
if (!run("globalThis.MusicBotPixelSources")) throw new Error("the upgrade needs the original icons to restore 2.0's look");
"""
        result = subprocess.run(
            ["node", "-e", harness, str(app_js)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    async def test_frontend_submits_selected_queue_sources_and_clears_selection(self):
        app_js = Path(__file__).parents[1] / "musicbot" / "webui_assets" / "app.js"
        harness = r"""
const fs = require("fs");
const vm = require("vm");
const source = fs.readFileSync(process.argv[1], "utf8");
const calls = [];
const document = {
  addEventListener() {},
  querySelector() { return { hidden: false, disabled: false, textContent: "", classList: { toggle() {} } }; },
  querySelectorAll() { return []; },
};
const context = {
  document,
  window: { addEventListener() {}, confirm() { return false; }, prompt() { return null; } },
  console,
  fetch: async () => { throw new Error("unexpected fetch"); },
  performance: { now: () => 0 },
  requestAnimationFrame() {},
  setInterval() {},
  setTimeout() {},
  URLSearchParams,
  encodeURIComponent,
};
vm.createContext(context);
vm.runInContext(source, context);
vm.runInContext(`
  state.player = { queue: [
    { url: "https://example.test/one" },
    { url: "https://example.test/two" },
  ] };
  state.selectedQueueIndexes = new Set([1, 0]);
  api = async (path, options) => { calls.push({ path, body: options.body }); return { ok: true }; };
`, context);
Object.defineProperty(context, "calls", { get() { return calls; } });

(async () => {
  await vm.runInContext("submitQueuePlaylistBatch('晚安歌單')", context);
  if (calls.length !== 1) throw new Error(`expected one API call, got ${calls.length}`);
  if (calls[0].path !== "/api/playlists/%E6%99%9A%E5%AE%89%E6%AD%8C%E5%96%AE/tracks") {
    throw new Error("selected queue request used the wrong endpoint");
  }
  if (JSON.stringify(calls[0].body.tracks) !== JSON.stringify([
    "https://example.test/one", "https://example.test/two"
  ])) throw new Error("selected queue sources lost queue order");
  if (vm.runInContext("state.selectedQueueIndexes.size", context) !== 0) {
    throw new Error("successful batch did not clear selected queue items");
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
        result = subprocess.run(
            ["node", "-e", harness, str(app_js)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    async def test_frontend_preserves_large_discord_guild_ids(self):
        app_js = Path(__file__).parents[1] / "musicbot" / "webui_assets" / "app.js"
        harness = r"""
const fs = require("fs");
const vm = require("vm");
const source = fs.readFileSync(process.argv[1], "utf8");
const domListeners = {};

function createElement() {
  return {
    value: "",
    hidden: false,
    dataset: {},
    style: {},
    classList: { add() {}, remove() {}, toggle() {} },
    listeners: {},
    addEventListener(name, callback) { this.listeners[name] = callback; },
    append() {},
    replaceChildren(...children) { this.children = children; },
    querySelectorAll() { return []; },
  };
}

const guildSelect = createElement();
const genericElement = createElement();
const document = {
  addEventListener(name, callback) { domListeners[name] = callback; },
  createElement,
  querySelector(selector) {
    return selector === "#guild-select" ? guildSelect : genericElement;
  },
  querySelectorAll() { return []; },
};
const context = {
  document,
  window: { confirm() { return false; } },
  console,
  fetch: async () => ({ ok: true, json: async () => ({}) }),
  performance: { now: () => 0 },
  requestAnimationFrame() {},
  setInterval() {},
  setTimeout(callback) { callback(); },
  URLSearchParams,
  encodeURIComponent,
};

vm.createContext(context);
vm.runInContext(source, context);
const guildId = "1363416878059487264";
const legacyPayload = `{"ok":true,"guilds":[{"id":${guildId},"name":"DT's house"}]}`;
const parsedLegacyPayload = vm.runInContext(
  `parseApiPayload("/api/guilds", ${JSON.stringify(legacyPayload)})`,
  context,
);
if (parsedLegacyPayload.guilds[0].id !== guildId) {
  throw new Error("legacy numeric guild ID lost precision while parsing");
}

vm.runInContext(
  `renderGuilds([{ id: "${guildId}", name: "DT's house" }])`,
  context,
);
if (vm.runInContext("state.guildId", context) !== guildId) {
  throw new Error("renderGuilds changed the Discord guild ID precision");
}

vm.runInContext("refreshSnapshot = () => {}; animateProgress = () => {};", context);
domListeners.DOMContentLoaded();
guildSelect.listeners.change({ target: { value: guildId } });
if (vm.runInContext("state.guildId", context) !== guildId) {
  throw new Error("guild selection changed the Discord guild ID precision");
}
"""
        result = subprocess.run(
            ["node", "-e", harness, str(app_js)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    async def test_playlist_page_batches_large_lists_and_reuses_cached_data(self):
        app_js = Path(__file__).parents[1] / "musicbot" / "webui_assets" / "app.js"
        harness = r"""
const fs = require("fs");
const vm = require("vm");
const source = fs.readFileSync(process.argv[1], "utf8");

function createElement(tag = "div") {
  const children = [];
  const element = {
    tagName: tag.toUpperCase(),
    children,
    value: "",
    hidden: false,
    disabled: false,
    dataset: {},
    style: {},
    textContent: "",
    className: "",
    classList: { add() {}, remove() {}, toggle() {} },
    listeners: {},
    addEventListener(name, callback) { this.listeners[name] = callback; },
    append(...nodes) { children.push(...nodes); },
    replaceChildren(...nodes) { children.splice(0, children.length, ...nodes); },
    querySelectorAll() { return []; },
    querySelector(selector) {
      if (!this._parts) this._parts = {};
      if (!this._parts[selector]) this._parts[selector] = createElement();
      return this._parts[selector];
    },
  };
  Object.defineProperty(element, "innerHTML", {
    set() {},
    get() { return ""; },
  });
  return element;
}

const elements = new Map();
for (const id of [
  "#playlist-title", "#playlist-count", "#playlist-empty",
  "#playlist-add-form", "#playlist-tracks", "#playlist-tabs",
]) elements.set(id, createElement());
elements.get("#playlist-add-form").querySelectorAll = () => [];
let trackRenderCalls = 0;
const originalTrackReplaceChildren = elements.get("#playlist-tracks").replaceChildren;
elements.get("#playlist-tracks").replaceChildren = (...nodes) => {
  trackRenderCalls += 1;
  originalTrackReplaceChildren.call(elements.get("#playlist-tracks"), ...nodes);
};
elements.get("#playlist-tracks").querySelectorAll = selector => (
  selector === ".playlist-track"
    ? elements.get("#playlist-tracks").children.filter(node => node.className === "playlist-track")
    : []
);

const document = {
  addEventListener() {},
  createElement,
  querySelector(selector) { return elements.get(selector) || createElement(); },
  querySelectorAll() { return []; },
};
let playlistCalls = 0;
let titleCalls = 0;
const context = {
  document,
  window: { confirm() { return false; }, prompt() { return null; } },
  console,
  fetch: async () => { throw new Error("unexpected fetch"); },
  performance: { now: () => 0 },
  requestAnimationFrame() {},
  setInterval() {},
  setTimeout(callback) { callback(); },
  URLSearchParams,
  encodeURIComponent,
};
vm.createContext(context);
vm.runInContext(source, context);
vm.runInContext(`
  api = async path => {
    if (path === "/api/playlists") {
      playlistCalls += 1;
      return {
        playlists: [{
          name: "default",
          tracks: Array.from({ length: 2530 }, (_, index) => "track-" + index),
        }],
      };
    }
    if (path.startsWith("/api/playlists/default/titles/")) {
      titleCalls += 1;
      const index = Number(path.split("/").at(-1));
      return {
        track: {
          source: "track-" + index,
          title: "Title " + index,
        },
      };
    }
    throw new Error("unexpected API path: " + path);
  };
`, context);
Object.defineProperty(context, "playlistCalls", {
  get() { return playlistCalls; },
  set(value) { playlistCalls = value; },
});
Object.defineProperty(context, "titleCalls", {
  get() { return titleCalls; },
  set(value) { titleCalls = value; },
});

(async () => {
  await vm.runInContext("loadPlaylists()", context);
  const firstCount = elements.get("#playlist-tracks").children.length;
  if (firstCount > 101) {
    throw new Error(`initial render created ${firstCount} nodes instead of one batch`);
  }
  if (playlistCalls !== 1) {
    throw new Error(`expected one playlist API call, got ${playlistCalls}`);
  }
  if (titleCalls !== 100) {
    throw new Error(`expected one title API call per visible track, got ${titleCalls}`);
  }
  await Promise.resolve();
  await Promise.resolve();
  if (elements.get("#playlist-tracks").children[0].querySelector("strong").textContent !== "Title 0") {
    throw new Error("completed title did not update its playlist row");
  }
  if (trackRenderCalls > 2) {
    throw new Error(`title loading rerendered the entire track list ${trackRenderCalls} times`);
  }

  await vm.runInContext("loadPlaylists()", context);
  if (playlistCalls !== 1) throw new Error("cached playlist data was fetched again");
  if (titleCalls !== 100) throw new Error("cached playlist titles were fetched again");

  const loadMore = elements.get("#playlist-tracks").children.at(-1);
  if (!loadMore || !loadMore.listeners.click) {
    throw new Error("large playlist did not expose a load-more control");
  }
  loadMore.listeners.click();
  const secondCount = elements.get("#playlist-tracks").children.length;
  if (secondCount <= firstCount || secondCount > 201) {
    throw new Error(`load-more rendered an unexpected node count: ${secondCount}`);
  }
  if (titleCalls !== 200) {
    throw new Error(`load-more did not start title loading, got ${titleCalls} calls`);
  }
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
"""
        result = subprocess.run(
            ["node", "-e", harness, str(app_js)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    async def test_playlist_page_selects_a_non_empty_list_before_titles_finish(self):
        app_js = Path(__file__).parents[1] / "musicbot" / "webui_assets" / "app.js"
        harness = r"""
const fs = require("fs");
const vm = require("vm");
const source = fs.readFileSync(process.argv[1], "utf8");

function createElement(tag = "div") {
  const children = [];
  const element = {
    tagName: tag.toUpperCase(),
    children,
    hidden: false,
    disabled: false,
    dataset: {},
    style: {},
    textContent: "",
    className: "",
    classList: { add() {}, remove() {}, toggle() {} },
    listeners: {},
    addEventListener(name, callback) { this.listeners[name] = callback; },
    append(...nodes) { children.push(...nodes); },
    replaceChildren(...nodes) { children.splice(0, children.length, ...nodes); },
    querySelectorAll() { return []; },
    querySelector(selector) {
      if (!this._parts) this._parts = {};
      if (!this._parts[selector]) this._parts[selector] = createElement();
      return this._parts[selector];
    },
  };
  Object.defineProperty(element, "innerHTML", {
    set() {},
    get() { return ""; },
  });
  return element;
}

const elements = new Map();
for (const id of [
  "#playlist-title", "#playlist-count", "#playlist-empty",
  "#playlist-add-form", "#playlist-tracks", "#playlist-tabs",
]) elements.set(id, createElement());
elements.get("#playlist-add-form").querySelectorAll = () => [];

const document = {
  addEventListener() {},
  createElement,
  querySelector(selector) { return elements.get(selector) || createElement(); },
  querySelectorAll() { return []; },
};
const calls = [];
const context = {
  document,
  window: { confirm() { return false; }, prompt() { return null; } },
  console,
  fetch: async () => { throw new Error("unexpected fetch"); },
  performance: { now: () => 0 },
  requestAnimationFrame() {},
  setInterval() {},
  setTimeout(callback) { callback(); },
  URLSearchParams,
  encodeURIComponent,
};
vm.createContext(context);
vm.runInContext(source, context);
vm.runInContext(`
  api = async path => {
    calls.push(path);
    if (path === "/api/playlists") {
      return {
        playlists: [
          { name: "default", tracks: [] },
          {
            name: "西呱歌單",
            tracks: [{
              source: "https://example.test/night-drive",
              title: "https://example.test/night-drive",
            }],
          },
        ],
      };
    }
    if (path === "/api/playlists/%E8%A5%BF%E5%91%B1%E6%AD%8C%E5%96%AE/titles/0") {
      return new Promise(() => {});
    }
    throw new Error("unexpected API path: " + path);
  };
`, context);
Object.defineProperty(context, "calls", { get() { return calls; } });

(async () => {
  await vm.runInContext("loadPlaylists()", context);
  if (vm.runInContext("state.currentPlaylist", context) !== "西呱歌單") {
    throw new Error("the first non-empty playlist was not selected");
  }
  if (elements.get("#playlist-title").textContent !== "西呱歌單") {
    throw new Error("playlist title was not rendered before metadata completed");
  }
  if (elements.get("#playlist-tracks").children.length !== 1) {
    throw new Error("playlist source was not rendered immediately");
  }
  if (elements.get("#playlist-tracks").children[0].querySelector("strong").textContent !== "歌名載入中…") {
    throw new Error("playlist row did not show the title loading state");
  }
  if (!calls.includes("/api/playlists/%E8%A5%BF%E5%91%B1%E6%AD%8C%E5%96%AE/titles/0")) {
    throw new Error("background title loading did not start");
  }
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
"""
        result = subprocess.run(
            ["node", "-e", harness, str(app_js)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    async def test_playlist_track_button_adds_source_to_current_guild_queue(self):
        app_js = Path(__file__).parents[1] / "musicbot" / "webui_assets" / "app.js"
        harness = r"""
const fs = require("fs");
const vm = require("vm");
const source = fs.readFileSync(process.argv[1], "utf8");

function createElement(tag = "div") {
  const children = [];
  const element = {
    tagName: tag.toUpperCase(),
    children,
    hidden: false,
    disabled: false,
    dataset: {},
    style: {},
    textContent: "",
    className: "",
    classList: { add() {}, remove() {}, toggle() {} },
    listeners: {},
    addEventListener(name, callback) { this.listeners[name] = callback; },
    append(...nodes) { children.push(...nodes); },
    replaceChildren(...nodes) { children.splice(0, children.length, ...nodes); },
    querySelectorAll() { return []; },
    querySelector(selector) {
      if (!this._parts) this._parts = {};
      if (!this._parts[selector]) this._parts[selector] = createElement();
      return this._parts[selector];
    },
  };
  Object.defineProperty(element, "innerHTML", {
    set() {},
    get() { return ""; },
  });
  return element;
}

const elements = new Map();
for (const id of [
  "#playlist-title", "#playlist-count", "#playlist-empty",
  "#playlist-add-form", "#playlist-tracks", "#playlist-tabs",
  "#queue-list", "#queue-count", "#queue-empty", "#toast-region",
]) elements.set(id, createElement());
elements.get("#playlist-add-form").querySelectorAll = () => [];

const document = {
  addEventListener() {},
  createElement,
  querySelector(selector) { return elements.get(selector) || createElement(); },
  querySelectorAll() { return []; },
};
const calls = [];
const context = {
  document,
  window: { confirm() { return false; }, prompt() { return null; } },
  console,
  fetch: async () => { throw new Error("unexpected fetch"); },
  performance: { now: () => 0 },
  requestAnimationFrame() {},
  setInterval() {},
  setTimeout(callback) { callback(); },
  URLSearchParams,
  encodeURIComponent,
};
vm.createContext(context);
vm.runInContext(source, context);
vm.runInContext(`
  state.guildId = "1363416878059487264";
  state.currentPlaylist = "default";
  state.playlists = [{
    name: "default",
    tracks: [{ title: "Night Drive", source: "https://example.test/night-drive" }],
  }];
  api = async (path, options) => {
    calls.push({ path, body: options.body });
    return {
      entry: { title: "Night Drive" },
      queue: [{
        title: "Night Drive",
        url: "https://example.test/night-drive",
        duration: 180,
        requested_by: "Auto playlist",
      }],
    };
  };
  renderPlaylistEditor();
`, context);
Object.defineProperty(context, "calls", { get() { return calls; } });

(async () => {
  const row = elements.get("#playlist-tracks").children[0];
  if (!row) throw new Error("playlist row was not rendered");
  const queueButton = row.querySelector(".playlist-queue");
  if (!queueButton.listeners.click) throw new Error("queue button has no click handler");
  await queueButton.listeners.click();
  if (calls.length !== 1) throw new Error(`expected one API call, got ${calls.length}`);
  if (calls[0].path !== "/api/queue/add") throw new Error("wrong queue endpoint");
  if (calls[0].body.guild_id !== "1363416878059487264") {
    throw new Error("queue request used the wrong guild");
  }
  if (calls[0].body.query !== "https://example.test/night-drive") {
    throw new Error("queue request did not use the playlist source");
  }
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
"""
        result = subprocess.run(
            ["node", "-e", harness, str(app_js)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    async def test_playlist_delete_button_confirms_and_removes_selected_playlist(self):
        app_js = Path(__file__).parents[1] / "musicbot" / "webui_assets" / "app.js"
        harness = r"""
const fs = require("fs");
const vm = require("vm");
const source = fs.readFileSync(process.argv[1], "utf8");

function createElement(tag = "div") {
  const children = [];
  const element = {
    tagName: tag.toUpperCase(), children, hidden: false, disabled: false,
    dataset: {}, style: {}, textContent: "", className: "", listeners: {},
    classList: { add() {}, remove() {}, toggle() {} },
    addEventListener(name, callback) { this.listeners[name] = callback; },
    append(...nodes) { children.push(...nodes); },
    replaceChildren(...nodes) { children.splice(0, children.length, ...nodes); },
    querySelectorAll() { return []; },
    querySelector(selector) {
      if (!this._parts) this._parts = {};
      if (!this._parts[selector]) this._parts[selector] = createElement();
      return this._parts[selector];
    },
  };
  Object.defineProperty(element, "innerHTML", { set() {}, get() { return ""; } });
  return element;
}

const elements = new Map();
for (const id of [
  "#playlist-title", "#playlist-count", "#playlist-empty", "#playlist-add-form",
  "#playlist-tracks", "#playlist-tabs", "#playlist-delete", "#toast-region",
]) elements.set(id, createElement());
elements.get("#playlist-add-form").querySelectorAll = () => [];
const context = {
  document: {
    addEventListener() {},
    createElement,
    querySelector(selector) { return elements.get(selector) || createElement(); },
  },
  window: { confirm() { return true; } },
  console, fetch: async () => { throw new Error("unexpected fetch"); },
  performance: { now: () => 0 }, requestAnimationFrame() {}, setTimeout(callback) { callback(); },
  encodeURIComponent,
};
vm.createContext(context);
vm.runInContext(source, context);
vm.runInContext(`
  state.currentPlaylist = "晚安歌單";
  state.playlists = [
    { name: "晚安歌單", deletable: true, tracks: [{ source: "track one", title: "Track One" }] },
    { name: "default", deletable: false, tracks: [] },
  ];
  const calls = [];
  api = async (path, options) => { calls.push({ path, method: options.method }); return { ok: true }; };
  renderPlaylistEditor();
  deletePlaylist();
`, context);

(async () => {
  await new Promise(resolve => setTimeout(resolve, 0));
  const calls = vm.runInContext("calls", context);
  if (calls.length !== 1 || calls[0].method !== "DELETE") throw new Error("delete request was not sent");
  if (calls[0].path !== "/api/playlists/%E6%99%9A%E5%AE%89%E6%AD%8C%E5%96%AE") throw new Error("wrong delete endpoint");
  if (vm.runInContext("state.playlists.some(item => item.name === '晚安歌單')", context)) {
    throw new Error("deleted playlist remained in UI state");
  }
  if (vm.runInContext("state.currentPlaylist", context) !== "default") {
    throw new Error("UI did not select the next available playlist");
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
        result = subprocess.run(
            ["node", "-e", harness, str(app_js)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    async def test_playlist_all_queue_button_imports_selected_playlist(self):
        app_js = Path(__file__).parents[1] / "musicbot" / "webui_assets" / "app.js"
        harness = r"""
const fs = require("fs");
const vm = require("vm");
const source = fs.readFileSync(process.argv[1], "utf8");

function createElement(tag = "div") {
  const children = [];
  const element = {
    tagName: tag.toUpperCase(), children, hidden: false, disabled: false,
    dataset: {}, style: {}, textContent: "", className: "", listeners: {},
    classList: { add() {}, remove() {}, toggle() {} },
    addEventListener(name, callback) { this.listeners[name] = callback; },
    append(...nodes) { children.push(...nodes); },
    replaceChildren(...nodes) { children.splice(0, children.length, ...nodes); },
    querySelectorAll() { return []; },
    querySelector(selector) {
      if (!this._parts) this._parts = {};
      if (!this._parts[selector]) this._parts[selector] = createElement();
      return this._parts[selector];
    },
  };
  Object.defineProperty(element, "innerHTML", { set() {}, get() { return ""; } });
  return element;
}

const elements = new Map();
for (const id of [
  "#playlist-title", "#playlist-count", "#playlist-empty", "#playlist-add-form",
  "#playlist-tracks", "#playlist-tabs", "#playlist-queue-all", "#queue-list",
  "#queue-count", "#queue-empty", "#toast-region",
]) elements.set(id, createElement());
elements.get("#playlist-add-form").querySelectorAll = () => [];
const domListeners = {};
const document = {
  addEventListener(name, callback) { domListeners[name] = callback; },
  createElement,
  querySelector(selector) { return elements.get(selector) || createElement(); },
  querySelectorAll() { return []; },
};
const calls = [];
const context = {
  document,
  window: { confirm() { return false; }, prompt() { return null; } },
  console, fetch: async () => { throw new Error("unexpected fetch"); },
  performance: { now: () => 0 }, requestAnimationFrame() {}, setInterval() {},
  setTimeout(callback) { callback(); }, URLSearchParams, encodeURIComponent,
};
vm.createContext(context);
vm.runInContext(source, context);
vm.runInContext(`
  refreshSnapshot = () => {};
  state.guildId = "1363416878059487264";
  state.currentPlaylist = "晚安歌單";
  state.playlists = [{ name: "晚安歌單", tracks: [
    { title: "Night Drive", source: "https://example.test/night-drive" },
    { title: "Moonlight", source: "https://example.test/moonlight" },
  ] }];
  api = async (path, options) => {
    calls.push({ path, body: options.body });
    return { added_count: 2, queue: [] };
  };
`, context);
Object.defineProperty(context, "calls", { get() { return calls; } });
domListeners.DOMContentLoaded();

(async () => {
  const button = elements.get("#playlist-queue-all");
  if (!button.listeners.click) throw new Error("all queue button has no click handler");
  await button.listeners.click({ currentTarget: button });
  if (calls.length !== 1) throw new Error(`expected one API call, got ${calls.length}`);
  if (calls[0].path !== "/api/playlists/%E6%99%9A%E5%AE%89%E6%AD%8C%E5%96%AE/queue") {
    throw new Error("all queue button used the wrong endpoint");
  }
  if (calls[0].body.guild_id !== "1363416878059487264") {
    throw new Error("all queue request used the wrong guild");
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
        result = subprocess.run(
            ["node", "-e", harness, str(app_js)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    async def test_playlist_cover_mosaic_uses_distinct_youtube_videos(self):
        app_js = Path(__file__).parents[1] / "musicbot" / "webui_assets" / "app.js"
        harness = r"""
const fs = require("fs");
const vm = require("vm");
const source = fs.readFileSync(process.argv[1], "utf8");
const context = {
  document: { addEventListener() {}, querySelector() { return null; }, querySelectorAll() { return []; } },
  window: {},
  console,
  performance: { now: () => 0 },
  requestAnimationFrame() {},
  setInterval() {},
  setTimeout() {},
};
vm.createContext(context);
vm.runInContext(source, context);
const ids = tracks => vm.runInContext(`playlistCoverIds(${JSON.stringify({ tracks })}).join(",")`, context);

const four = ids([
  "https://www.youtube.com/watch?v=aaaaaaaaaaa",
  { source: "https://youtu.be/aaaaaaaaaaa", title: "duplicate" },
  "ytsearch:not a video",
  { source: "https://music.youtube.com/watch?v=bbbbbbbbbbb&list=x", title: "B" },
  "https://www.youtube.com/shorts/ccccccccccc",
  "https://www.youtube.com/watch?list=PL1&v=ddddddddddd",
  "https://www.youtube.com/watch?v=eeeeeeeeeee",
]);
if (four !== "aaaaaaaaaaa,bbbbbbbbbbb,ccccccccccc,ddddddddddd") throw new Error(`mosaic ids: ${four}`);

const single = ids(["https://youtu.be/aaaaaaaaaaa", "https://youtu.be/bbbbbbbbbbb", "preview://x"]);
if (single !== "aaaaaaaaaaa") throw new Error(`fewer than four should use the first cover: ${single}`);

if (ids(["preview://x", "https://open.spotify.com/track/1"]) !== "") throw new Error("non-video sources must keep the monogram");
"""
        result = subprocess.run(
            ["node", "-e", harness, str(app_js)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    async def test_progress_slider_previews_then_seeks_once(self):
        app_js = Path(__file__).parents[1] / "musicbot" / "webui_assets" / "app.js"
        harness = r"""
const fs = require("fs");
const vm = require("vm");
const source = fs.readFileSync(process.argv[1], "utf8");
const domListeners = {};

function createElement() {
  return {
    value: "",
    max: 100,
    disabled: false,
    hidden: false,
    textContent: "",
    dataset: {},
    style: {},
    listeners: {},
    classList: { add() {}, remove() {}, toggle() {} },
    setAttribute() {},
    removeAttribute() {},
    addEventListener(name, callback) { this.listeners[name] = callback; },
    append() {},
    replaceChildren() {},
    querySelector() { return createElement(); },
    querySelectorAll() { return []; },
  };
}

const elements = new Map();
for (const id of [
  "#progress-range", "#time-current", "#time-total", "#guild-select",
  "#volume-range", "#volume-output", "#add-track-form", "#new-playlist",
  "#playlist-add-form", "#settings-search", "#reload-config", "#restart-soft",
  "#restart-full", "#permission-add-group", "#refresh-logs", "#log-level",
  "#log-search", "#art-stage", "#track-title", "#track-meta", "#album-art",
  "#album-image", "#album-fallback", "#play-toggle", "#repeat-song",
  "#queue-list", "#queue-count", "#queue-empty",
]) elements.set(id, createElement());

const document = {
  addEventListener(name, callback) { domListeners[name] = callback; },
  createElement,
  querySelector(selector) { return elements.get(selector) || createElement(); },
  querySelectorAll() { return []; },
};
let now = 5000;
const calls = [];
const context = {
  document,
  window: { confirm() { return false; }, prompt() { return null; } },
  console,
  fetch: async () => { throw new Error("unexpected fetch"); },
  performance: { now: () => now },
  requestAnimationFrame() {},
  setInterval() {},
  setTimeout(callback) { callback(); },
  URLSearchParams,
  encodeURIComponent,
};
vm.createContext(context);
vm.runInContext(source, context);
vm.runInContext(`
  refreshSnapshot = () => {};
  api = async (path, options) => {
    calls.push({ path, body: options.body });
    return {
      position: options.body.position,
      player: {
        state: "playing",
        current: { title: "Night Drive", url: "track", duration: 180, requested_by: "tester" },
        voice_channel: { name: "radio" },
        progress: options.body.position,
        volume: .25,
        queue: [],
      },
    };
  };
`, context);
Object.defineProperty(context, "calls", { get() { return calls; } });
domListeners.DOMContentLoaded();
vm.runInContext(`
  state.guildId = "1363416878059487264";
  renderPlayer({
    state: "playing",
    current: { title: "Night Drive", url: "track", duration: 180, requested_by: "tester" },
    voice_channel: { name: "radio" },
    progress: 10,
    volume: .25,
    queue: [],
  });
`, context);

const range = elements.get("#progress-range");
range.value = "90";
range.listeners.input({ target: range });
if (elements.get("#time-current").textContent !== "1:30") {
  throw new Error("drag preview did not update the displayed time");
}
if (calls.length !== 0) throw new Error("input sent seek before the slider was released");

vm.runInContext("animateProgress()", context);
if (range.value !== "90") throw new Error("background progress overwrote the dragged value");

(async () => {
  await range.listeners.change({ target: range });
  if (calls.length !== 1) throw new Error(`expected one seek request, got ${calls.length}`);
  if (calls[0].path !== "/api/player/seek" || calls[0].body.position !== 90) {
    throw new Error("seek request used the wrong endpoint or position");
  }
  if (vm.runInContext("state.scrubbing", context) !== false) {
    throw new Error("scrubbing state was not cleared after seek");
  }
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
"""
        result = subprocess.run(
            ["node", "-e", harness, str(app_js)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    async def test_frontend_snapshot_and_transport_follow_the_player(self):
        app_js = Path(__file__).parents[1] / "musicbot" / "webui_assets" / "app.js"
        harness = r"""
const fs = require("fs");
const vm = require("vm");
const source = fs.readFileSync(process.argv[1], "utf8");

function createElement() {
  return {
    value: "",
    max: 100,
    disabled: false,
    hidden: false,
    textContent: "",
    dataset: {},
    style: {},
    listeners: {},
    classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } },
    setAttribute() {},
    removeAttribute() {},
    addEventListener(name, callback) { this.listeners[name] = callback; },
    append() {},
    prepend() {},
    replaceChildren() {},
    querySelector() { return createElement(); },
    querySelectorAll() { return []; },
  };
}

const elements = new Map();
const element = selector => {
  if (!elements.has(selector)) elements.set(selector, createElement());
  return elements.get(selector);
};
const document = {
  addEventListener() {},
  createElement,
  querySelector: element,
  querySelectorAll() { return []; },
};
const context = {
  document,
  window: { confirm() { return false; }, prompt() { return null; } },
  console,
  fetch: async () => { throw new Error("unexpected fetch"); },
  performance: { now: () => 0 },
  requestAnimationFrame() {},
  setInterval() {},
  setTimeout(callback) { callback(); },
  URLSearchParams,
  encodeURIComponent,
};
vm.createContext(context);
vm.runInContext(source, context);

const player = (overrides = {}) => ({
  state: "playing",
  current: { title: "Night Drive", url: "night", duration: 180, requested_by: "tester" },
  voice_channel: { name: "radio" },
  progress: 10,
  volume: .25,
  queue: [{ title: "Moonlight", url: "moon", duration: 200, requested_by: "tester" }],
  ...overrides,
});
const run = code => vm.runInContext(code, context);

(async () => {
  // the public proxy rewrites "No active player" into Chinese; the 404 status is what counts
  run(`
    globalThis.originals = { renderPlayer, setConnected, renderGuilds };
    globalThis.connections = [];
    globalThis.rendered = [];
    setConnected = connected => connections.push(connected);
    renderPlayer = player => rendered.push(player);
    renderGuilds = guilds => { state.guildId = guilds[0].id; };
    api = async path => {
      if (path === "/api/status") return { ready: true, network_outage: false, latency_ms: 3, csrf_token: "t" };
      if (path === "/api/guilds") return { guilds: [{ id: "1", name: "server" }] };
      const error = new Error("找不到此功能。");
      error.status = 404;
      throw error;
    };
  `);
  await run("refreshSnapshot()");
  if (run("connections.join(',')") !== "true") throw new Error("a server without a player was reported offline");
  if (run("rendered.length") !== 1 || run("rendered[0]") !== null) throw new Error("a missing player did not render as idle");

  // a mutation that lands while the snapshot is in flight wins over the older snapshot
  run(`
    rendered.length = 0;
    api = async path => {
      if (path === "/api/status") return { ready: true, network_outage: false, latency_ms: 3, csrf_token: "t" };
      if (path === "/api/guilds") return { guilds: [{ id: "1", name: "server" }] };
      state.playerVersion += 1;
      return { state: "playing", queue: [] };
    };
  `);
  await run("refreshSnapshot()");
  if (run("rendered.length") !== 0) throw new Error("a snapshot older than the last mutation was rendered");

  // after a stop the play button starts the queue from its first song
  run(`
    ({ renderPlayer, setConnected, renderGuilds } = originals);
    globalThis.calls = [];
    state.guildId = "1";
  `);
  run(`renderPlayer(${JSON.stringify(player({ state: "stopped", current: null }))})`);
  const toggle = element("#play-toggle");
  if (toggle.dataset.action !== "play" || toggle.disabled) throw new Error("a stopped queue cannot be started");
  run(`renderPlayer(${JSON.stringify(player({ state: "stopped", current: null, queue: [] }))})`);
  if (!toggle.disabled) throw new Error("play stayed enabled with nothing to play");
  run(`
    api = async (path, options) => {
      calls.push({ path, body: options.body });
      return { selected: { title: "Night Drive" }, player: ${JSON.stringify(player())} };
    };
  `);
  await run("playerAction('play')");
  if (run("calls.length") !== 1 || run("calls[0].path") !== "/api/queue/play" || run("calls[0].body.index") !== 0) {
    throw new Error("play did not start the first queued song");
  }

  // the busy re-render must not snap the volume slider back to the old level
  run(`
    calls.length = 0;
    renderPlayer(${JSON.stringify(player({ volume: .25 }))});
    api = async (path, options) => { calls.push({ path, body: options.body }); return { ok: true, volume: options.body.volume }; };
  `);
  await run("setPlayerVolume(.8)");
  if (element("#volume-range").value !== 80) throw new Error(`volume snapped back to ${element("#volume-range").value}`);
  if (run("state.player.volume") !== .8) throw new Error("the player snapshot kept the old volume");
})().catch(error => { console.error(error.stack || error); process.exitCode = 1; });
"""
        result = subprocess.run(
            ["node", "-e", harness, str(app_js)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    async def test_config_api_redacts_secret_and_persists_editable_value(self):
        response = await self.client.get("/api/config")
        self.assertEqual(response.status, 200)
        payload = await response.json()
        serialized = repr(payload)
        self.assertNotIn("never-return-this", serialized)
        token = next(item for item in payload["options"] if item["option"] == "Token")
        self.assertTrue(token["sensitive"])
        self.assertIsNone(token["value"])

        response = await self.client.patch(
            "/api/config",
            json={
                "section": "MusicBot",
                "option": "DefaultVolume",
                "value": "0.55",
            },
            headers=self._headers(),
        )
        self.assertEqual(response.status, 200)
        self.assertEqual(self.config.default_volume, 0.55)
        self.assertEqual(self.config.saved, ["DefaultVolume"])

    async def test_log_api_redacts_credentials(self):
        response = await self.client.get("/api/logs?limit=20")
        self.assertEqual(response.status, 200)
        payload = await response.json()
        text = "\n".join(payload["lines"])
        self.assertIn("INFO ready", text)
        self.assertIn("[REDACTED]", text)
        self.assertNotIn("super-secret", text)

    async def test_queue_add_and_delete(self):
        response = await self.client.post(
            "/api/queue/add",
            json={"guild_id": 1, "query": "city pop"},
            headers=self._headers(),
        )
        self.assertEqual(response.status, 200)
        payload = await response.json()
        self.assertEqual(payload["entry"]["title"], "Result for city pop")
        self.assertTrue(self.player.is_playing)

        response = await self.client.delete(
            "/api/queue/0?guild_id=1",
            headers=self._headers(),
        )
        self.assertEqual(response.status, 200)
        self.assertEqual(len(self.player.playlist.entries), 1)

    async def test_queue_add_failure_logs_the_reason(self):
        # the public site only shows visitors a generic error, so the log has to keep why yt-dlp refused
        self.bot.downloader.fail_queries.add("blocked song")
        with self.assertLogs("musicbot.webui", level="WARNING") as captured:
            response = await self.client.post(
                "/api/queue/add",
                json={"guild_id": 1, "query": "blocked song"},
                headers=self._headers(),
            )
        self.assertEqual(response.status, 502)
        self.assertIn("metadata lookup failed", "\n".join(captured.output))

    async def test_playlist_queue_add_imports_every_track_in_playlist_order(self):
        self.bot.playlist_mgr.playlists["default"].data = [
            "first track",
            "second track",
        ]

        response = await self.client.post(
            "/api/playlists/default/queue",
            json={"guild_id": 1},
            headers=self._headers(),
        )

        self.assertEqual(response.status, 200)
        payload = await response.json()
        self.assertEqual(payload["added_count"], 2)
        self.assertEqual(self.bot.downloader.calls, ["first track", "second track"])
        self.assertEqual(
            [entry["title"] for entry in payload["queue"][-2:]],
            ["Result for first track", "Result for second track"],
        )

    async def test_playlist_queue_add_rejects_empty_playlist(self):
        self.bot.playlist_mgr.playlists["default"].data = []

        response = await self.client.post(
            "/api/playlists/default/queue",
            json={"guild_id": 1},
            headers=self._headers(),
        )

        self.assertEqual(response.status, 400)
        self.assertEqual(self.bot.downloader.calls, [])

    async def test_selected_queue_tracks_append_to_existing_playlist_in_order(self):
        response = await self.client.post(
            "/api/playlists/default/tracks",
            json={"tracks": ["https://example.test/2", "https://example.test/3"]},
            headers=self._headers(),
        )

        self.assertEqual(response.status, 200)
        payload = await response.json()
        self.assertEqual(payload["added_count"], 2)
        self.assertEqual(payload["skipped_count"], 0)
        self.assertEqual(
            self.bot.playlist_mgr.playlists["default"].data,
            [
                "track one",
                "https://example.test/2",
                "https://example.test/3",
            ],
        )

    async def test_selected_queue_tracks_can_create_new_playlist_and_append(self):
        response = await self.client.post(
            "/api/playlists/new-mix/tracks",
            json={"tracks": ["first track", "second track"]},
            headers=self._headers(),
        )

        self.assertEqual(response.status, 200)
        payload = await response.json()
        self.assertEqual(payload["playlist"]["name"], "new-mix")
        self.assertEqual(payload["added_count"], 2)
        self.assertEqual(self.bot.playlist_mgr.playlists["new-mix"].data, [
            "first track",
            "second track",
        ])

    async def test_selected_queue_tracks_skip_existing_and_batch_duplicates(self):
        response = await self.client.post(
            "/api/playlists/default/tracks",
            json={
                "tracks": [
                    "track one",
                    "track two",
                    "track two",
                    "track three",
                ]
            },
            headers=self._headers(),
        )

        self.assertEqual(response.status, 200)
        payload = await response.json()
        self.assertEqual(payload["added_count"], 2)
        self.assertEqual(payload["skipped_count"], 2)
        self.assertEqual(
            self.bot.playlist_mgr.playlists["default"].data,
            ["track one", "track two", "track three"],
        )

    async def test_selected_queue_tracks_reject_invalid_batches(self):
        cases = [
            {},
            {"tracks": []},
            {"tracks": "not-a-list"},
            {"tracks": [""]},
            {"tracks": ["x" * 2049]},
        ]
        for body in cases:
            with self.subTest(body=body):
                response = await self.client.post(
                    "/api/playlists/default/tracks",
                    json=body,
                    headers=self._headers(),
                )
                self.assertEqual(response.status, 400)

    async def test_permission_option_can_be_read_and_saved(self):
        response = await self.client.get("/api/permissions")
        self.assertEqual(response.status, 200)
        payload = await response.json()
        self.assertEqual(payload["groups"][0]["name"], "Default")
        self.assertEqual(payload["groups"][0]["options"][0]["value"], 8)

        response = await self.client.patch(
            "/api/permissions",
            json={"group": "Default", "option": "MaxSongs", "value": 12},
            headers=self._headers(),
        )
        self.assertEqual(response.status, 200)
        self.assertEqual(self.bot.permissions.groups["Default"].max_songs, 12)
        self.assertEqual(self.bot.permissions.saved, ["Default"])

    async def test_restart_accepts_only_soft_or_full_and_logs_out(self):
        from musicbot import exceptions

        response = await self.client.post(
            "/api/restart",
            json={"mode": "soft"},
            headers=self._headers(),
        )
        self.assertEqual(response.status, 202)
        self.assertIsInstance(self.bot.exit_signal, exceptions.RestartSignal)
        self.assertEqual(
            self.bot.exit_signal.restart_code,
            exceptions.RestartCode.RESTART_SOFT,
        )
        await __import__("asyncio").sleep(0)
        self.assertTrue(self.bot.logout_called_by_test)

        response = await self.client.post(
            "/api/restart",
            json={"mode": "upgrade"},
            headers=self._headers(),
        )
        self.assertEqual(response.status, 400)

    async def test_permission_group_create_clone_rename_and_delete(self):
        response = await self.client.post(
            "/api/permissions/group",
            json={"action": "create", "name": "DJ"},
            headers=self._headers(),
        )
        self.assertEqual(response.status, 200)
        self.assertIn("DJ", self.bot.permissions.groups)

        self.bot.permissions.groups["DJ"].max_songs = 22
        response = await self.client.post(
            "/api/permissions/group",
            json={"action": "clone", "source": "DJ", "name": "Guests"},
            headers=self._headers(),
        )
        self.assertEqual(response.status, 200)
        self.assertEqual(self.bot.permissions.groups["Guests"].max_songs, 22)

        response = await self.client.post(
            "/api/permissions/group",
            json={"action": "rename", "source": "Guests", "name": "Listeners"},
            headers=self._headers(),
        )
        self.assertEqual(response.status, 200)
        self.assertNotIn("Guests", self.bot.permissions.groups)
        self.assertEqual(self.bot.permissions.groups["Listeners"].max_songs, 22)

        response = await self.client.post(
            "/api/permissions/group",
            json={"action": "delete", "name": "Listeners"},
            headers=self._headers(),
        )
        self.assertEqual(response.status, 200)
        self.assertNotIn("Listeners", self.bot.permissions.groups)

    async def test_permission_group_protects_default_and_rejects_bad_names(self):
        response = await self.client.post(
            "/api/permissions/group",
            json={"action": "delete", "name": "Default"},
            headers=self._headers(),
        )
        self.assertEqual(response.status, 403)

        response = await self.client.post(
            "/api/permissions/group",
            json={"action": "create", "name": "[broken]\nname"},
            headers=self._headers(),
        )
        self.assertEqual(response.status, 400)

    async def test_playlist_create_add_and_remove_track(self):
        response = await self.client.get("/api/playlists")
        self.assertEqual(response.status, 200)
        payload = await response.json()
        self.assertEqual(payload["playlists"][0]["name"], "default")
        self.assertEqual(
            payload["playlists"][0]["tracks"],
            [{"source": "track one", "title": "track one"}],
        )
        self.assertFalse(payload["playlists"][0]["deletable"])
        self.assertEqual(self.bot.downloader.calls, [])

        response = await self.client.get("/api/playlists/default/titles")
        self.assertEqual(response.status, 200)
        payload = await response.json()
        self.assertEqual(
            payload["tracks"],
            [{"source": "track one", "title": "Result for track one"}],
        )
        self.assertEqual(self.bot.downloader.calls, ["track one"])

        response = await self.client.get("/api/playlists/default/titles")
        self.assertEqual(response.status, 200)
        self.assertEqual(self.bot.downloader.calls, ["track one"])

        response = await self.client.post(
            "/api/playlists",
            json={"action": "create", "name": "late-night"},
            headers=self._headers(),
        )
        self.assertEqual(response.status, 200)
        self.assertIn("late-night", self.bot.playlist_mgr.playlists)
        payload = await response.json()
        self.assertTrue(payload["playlist"]["deletable"])

        response = await self.client.post(
            "/api/playlists",
            json={
                "action": "add",
                "name": "late-night",
                "track": "https://example.test/song",
            },
            headers=self._headers(),
        )
        self.assertEqual(response.status, 200)
        self.assertEqual(
            self.bot.playlist_mgr.playlists["late-night"].data,
            ["https://example.test/song"],
        )

        response = await self.client.delete(
            "/api/playlists/late-night/0",
            headers=self._headers(),
        )
        self.assertEqual(response.status, 200)
        self.assertEqual(self.bot.playlist_mgr.playlists["late-night"].data, [])

        response = await self.client.delete(
            "/api/playlists/late-night",
            headers=self._headers(),
        )
        self.assertEqual(response.status, 200)
        self.assertNotIn("late-night", self.bot.playlist_mgr.playlists)

    async def test_playlist_delete_protects_system_and_active_playlists(self):
        response = await self.client.delete(
            "/api/playlists/default",
            headers=self._headers(),
        )
        self.assertEqual(response.status, 403)

        await self.client.post(
            "/api/playlists",
            json={"action": "create", "name": "active"},
            headers=self._headers(),
        )
        self.bot.server_data[1] = SimpleNamespace(
            autoplaylist=self.bot.playlist_mgr.playlists["active"]
        )
        response = await self.client.delete(
            "/api/playlists/active",
            headers=self._headers(),
        )
        self.assertEqual(response.status, 409)
        self.assertIn("active", self.bot.playlist_mgr.playlists)

    async def test_playlist_title_falls_back_to_source_when_lookup_fails(self):
        source = "https://example.test/unavailable"
        self.bot.playlist_mgr.playlists["default"].data = [source]
        self.bot.downloader.fail_queries.add(source)

        response = await self.client.get("/api/playlists/default/titles")
        self.assertEqual(response.status, 200)
        payload = await response.json()
        self.assertEqual(
            payload["tracks"],
            [{"source": source, "title": source}],
        )

    async def test_single_playlist_title_resolves_and_uses_cache(self):
        response = await self.client.get("/api/playlists/default/titles/0")
        self.assertEqual(response.status, 200)
        payload = await response.json()
        self.assertEqual(
            payload["track"],
            {"source": "track one", "title": "Result for track one"},
        )
        self.assertEqual(self.bot.downloader.calls, ["track one"])

        response = await self.client.get("/api/playlists/default/titles/0")
        self.assertEqual(response.status, 200)
        self.assertEqual(self.bot.downloader.calls, ["track one"])

    async def test_single_playlist_title_rejects_invalid_index(self):
        response = await self.client.get("/api/playlists/default/titles/1")
        self.assertEqual(response.status, 400)

    async def test_single_playlist_title_falls_back_to_source_when_lookup_fails(self):
        source = "https://example.test/unavailable-single"
        self.bot.playlist_mgr.playlists["default"].data = [source]
        self.bot.downloader.fail_queries.add(source)

        response = await self.client.get("/api/playlists/default/titles/0")
        self.assertEqual(response.status, 200)
        payload = await response.json()
        self.assertEqual(payload["track"], {"source": source, "title": source})

    async def test_playlist_name_rejects_path_traversal(self):
        response = await self.client.post(
            "/api/playlists",
            json={"action": "create", "name": "../outside"},
            headers=self._headers(),
        )
        self.assertEqual(response.status, 400)

    async def test_playlist_name_rejects_names_windows_would_reinterpret(self):
        # "C:default" would open default.txt on Windows and dodge the in-use check
        for name in ("C:default", "a*b", 'say "hi"', "pipe|name", "CON", "nul.backup"):
            with self.subTest(name=name):
                response = await self.client.post(
                    "/api/playlists",
                    json={"action": "create", "name": name},
                    headers=self._headers(),
                )
                self.assertEqual(response.status, 400)
        self.assertEqual(list(self.bot.playlist_mgr.playlists), ["default"])

    async def test_playlist_reads_do_not_create_missing_playlists(self):
        requests = (
            ("GET", "/api/playlists/ghost/titles"),
            ("GET", "/api/playlists/ghost/titles/0"),
            ("POST", "/api/playlists/ghost/queue"),
            ("DELETE", "/api/playlists/ghost/0"),
        )
        for method, path in requests:
            with self.subTest(method=method, path=path):
                response = await self.client.request(
                    method,
                    path,
                    json={"guild_id": 1} if method == "POST" else None,
                    headers=self._headers(),
                )
                self.assertEqual(response.status, 404)
        self.assertNotIn("ghost", self.bot.playlist_mgr.playlists)

    async def test_playlist_list_skips_cached_names_without_a_file(self):
        manager = self.bot.playlist_mgr
        manager.get_playlist("ghost.txt")
        manager.playlist_exists = lambda filename: Path(filename).stem != "ghost"

        response = await self.client.get("/api/playlists")

        self.assertEqual(response.status, 200)
        names = [item["name"] for item in (await response.json())["playlists"]]
        self.assertEqual(names, ["default"])

    async def test_playlist_queue_add_skips_tracks_that_cannot_be_played(self):
        self.bot.playlist_mgr.playlists["default"].data = [
            "first track",
            "deleted video",
            "third track",
        ]
        self.bot.downloader.fail_queries.add("deleted video")

        response = await self.client.post(
            "/api/playlists/default/queue",
            json={"guild_id": 1},
            headers=self._headers(),
        )

        self.assertEqual(response.status, 200)
        payload = await response.json()
        self.assertEqual(payload["added_count"], 2)
        self.assertEqual(payload["skipped_count"], 1)
        self.assertEqual(
            [entry["title"] for entry in payload["queue"][-2:]],
            ["Result for first track", "Result for third track"],
        )

    async def test_playlist_queue_add_fails_when_no_track_can_be_played(self):
        self.bot.playlist_mgr.playlists["default"].data = ["deleted video"]
        self.bot.downloader.fail_queries.add("deleted video")

        response = await self.client.post(
            "/api/playlists/default/queue",
            json={"guild_id": 1},
            headers=self._headers(),
        )

        self.assertEqual(response.status, 400)


if __name__ == "__main__":
    unittest.main()
