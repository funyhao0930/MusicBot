#!/usr/bin/env node
/*
 * 糖音機 Web UI check in a real browser: phone and desktop, night and day.
 *
 *   node tests/e2e/webui_ui_check.cjs            # everything
 *   node tests/e2e/webui_ui_check.cjs phone      # one viewport (phone | desktop)
 *   node tests/e2e/webui_ui_check.cjs --webkit   # WebKit, the engine under iPhone Safari (npx playwright install webkit)
 *
 * It starts its own preview server (preview_webui.py, fake data, no Discord), then for every viewport and theme:
 *   - visits every page and looks for what a person would notice: a control or text covered by another layer
 *     (the phone nav once sat on top of the clock), something pushed off screen, the page scrolling sideways, text cut
 *     off without an ellipsis, console errors and failed requests;
 *   - drives the interactions a person uses (menu drawer, queue drawer, playlist tabs scrolled then tapped, Escape and
 *     the back gesture) and checks the state they leave behind;
 *   - saves a screenshot of every page to artifacts/ui-check/ for a look by eye: the script cannot judge whether a
 *     page looks right, only whether it is broken in a way it can measure.
 * Exit code 0 when nothing was found, 1 otherwise. Playwright comes from the project, the global install, or the
 * global Playwright CLI; without it the check says so and exits 2.
 */
"use strict";

const { spawn, execSync } = require("node:child_process");
const fs = require("node:fs");
const net = require("node:net");
const path = require("node:path");

// UI_CHECK_ROOT points the check at another checkout of the project, such as an older commit to compare with
const ROOT = path.resolve(process.env.UI_CHECK_ROOT || path.join(__dirname, "..", ".."));
const SHOTS = path.join(ROOT, "artifacts", "ui-check");
const PAGES = [
  { name: "dashboard", label: "控制台" },
  { name: "playlists", label: "播放清單" },
  { name: "settings", label: "設定" },
  { name: "permissions", label: "權限" },
  { name: "logs", label: "日誌" },
];
const VIEWPORTS = {
  phone: { viewport: { width: 390, height: 650 }, deviceScaleFactor: 2, isMobile: true, hasTouch: true },
  desktop: { viewport: { width: 1280, height: 800 }, deviceScaleFactor: 1 },
};
const THEMES = ["dark", "light"];

function loadPlaywright() {
  const candidates = ["playwright"];
  try {
    const globalRoot = execSync("npm root -g", { encoding: "utf8", stdio: ["ignore", "pipe", "ignore"] }).trim();
    candidates.push(path.join(globalRoot, "playwright"), path.join(globalRoot, "@playwright", "cli", "node_modules", "playwright"));
  } catch { /* no npm on PATH */ }
  for (const candidate of candidates) {
    try { return require(candidate); } catch { /* next */ }
  }
  return null;
}

function freePort() {
  return new Promise((resolve, reject) => {
    const server = net.createServer();
    server.unref();
    server.on("error", reject);
    server.listen(0, "127.0.0.1", () => {
      const { port } = server.address();
      server.close(() => resolve(port));
    });
  });
}

async function startPreview() {
  const port = await freePort();
  const python = process.env.PYTHON || "python";
  const child = spawn(python, ["preview_webui.py", "--port", String(port), "--no-open"], {
    cwd: ROOT, stdio: ["ignore", "pipe", "pipe"], env: { ...process.env, PYTHONIOENCODING: "utf-8" },
  });
  let output = "";
  child.stdout.on("data", chunk => { output += chunk; });
  child.stderr.on("data", chunk => { output += chunk; });
  const base = `http://127.0.0.1:${port}`;
  for (let i = 0; i < 100; i += 1) {
    if (child.exitCode !== null) throw new Error(`預覽伺服器沒有啟動：\n${output}`);
    try {
      const response = await fetch(`${base}/api/status`);
      if (response.ok) return { base, child };
    } catch { /* not up yet */ }
    await new Promise(resolve => setTimeout(resolve, 200));
  }
  child.kill();
  throw new Error(`預覽伺服器 20 秒內沒有回應：\n${output}`);
}

/* ---------- what the page is checked for, run inside the browser ---------- */
function inspectInPage() {
  const problems = [];
  const vw = window.innerWidth;
  const vh = window.innerHeight;
  const root = document.documentElement;
  const describe = el => {
    const id = el.id ? `#${el.id}` : "";
    const cls = typeof el.className === "string" && el.className.trim() ? `.${el.className.trim().split(/\s+/).slice(0, 2).join(".")}` : "";
    const text = (el.getAttribute("aria-label") || el.textContent || el.getAttribute("alt") || "").replace(/\s+/g, " ").trim().slice(0, 24);
    return `<${el.tagName.toLowerCase()}${id}${cls}>${text ? ` 「${text}」` : ""}`;
  };
  // fixed or sticky boxes are layers of their own; everything else scrolls with the page
  const layerOf = el => {
    for (let node = el; node && node !== document.body; node = node.parentElement) {
      const position = getComputedStyle(node).position;
      if (position === "fixed" || position === "sticky") return node;
    }
    return null;
  };
  const isShown = el => {
    if (el.closest("[inert], [hidden], .lumen-twin, #ui-upgrade")) return false;
    const rect = el.getBoundingClientRect();
    if (rect.width < 2 || rect.height < 2) return false;
    const style = getComputedStyle(el);
    if (style.visibility !== "visible" || style.display === "none") return false;
    let opacity = 1;
    for (let node = el; node; node = node.parentElement) opacity *= Number(getComputedStyle(node).opacity);
    return opacity > 0.05;
  };
  // a page that only spills a little past the screen is meant to fit on one: something covered there is covered for
  // good in practice (the phone's nav strip sat on the clock of a home page 45px taller than the screen). Only a real
  // scroller, longer than the screen by a fifth or more, lets content pass under a docked bar and come back out.
  const scrollsAway = el => {
    if (root.scrollHeight - vh > vh * 0.2) return true;
    for (let node = el.parentElement; node; node = node.parentElement) {
      const overflowY = getComputedStyle(node).overflowY;
      if ((overflowY === "auto" || overflowY === "scroll") && node.scrollHeight - node.clientHeight > node.clientHeight * 0.2) return true;
    }
    return false;
  };
  const inSideScroller = el => {
    for (let node = el.parentElement; node && node !== document.body; node = node.parentElement) {
      const overflowX = getComputedStyle(node).overflowX;
      if (overflowX !== "visible" && node.scrollWidth > node.clientWidth + 1) return true;
    }
    return false;
  };
  // rows of a list keep going under a docked bar at the bottom of the screen: that is how a list reads, not a fault
  const LIST_ROWS = "li, [role=listitem], .playlist-track, .queue-item, .setting-row, .log-line";
  const transient = node => Boolean(node && node.closest(".lumen-toaster, #toast-region, .toast"));

  if (root.scrollWidth > vw + 1) problems.push(`頁面可以左右捲動（超出 ${root.scrollWidth - vw}px）`);

  // the end of the page has to come out from under the docked bars: scroll to the bottom and look at the lowest
  // content of the page against the top of whatever is fixed along the bottom (the mini player on a phone). The phone's
  // log page once had its box end stuck behind the mini player with nowhere left to scroll.
  const page = document.querySelector(".page.is-active");
  if (page && document.getElementById("app-shell")?.dataset.page !== "dashboard") {
    const startY = window.scrollY;
    window.scrollTo(0, root.scrollHeight);
    const pageY = window.scrollY;
    let lowest = null;
    for (const node of page.querySelectorAll("*")) {
      if (!isShown(node) || layerOf(node)) continue;
      // inside an inner scroller only the scroller's own box counts: its content scrolls within it
      let clipped = false;
      for (let up = node.parentElement; up && up !== page; up = up.parentElement) {
        if (getComputedStyle(up).overflowY !== "visible") { clipped = true; break; }
      }
      if (clipped) continue;
      const bottom = node.getBoundingClientRect().bottom;
      if (!lowest || bottom > lowest.bottom) lowest = { node, bottom };
    }
    let dock = null;
    for (const node of document.querySelectorAll("body *")) {
      if (!isShown(node) || getComputedStyle(node).position !== "fixed") continue;
      const box = node.getBoundingClientRect();
      if (box.top < vh * 0.6 || box.bottom < vh - 80 || box.width < vw * 0.5) continue;   // bars along the bottom only
      if (node.closest("#sidebar, .nav-scrim, .lumen-toaster, #toast-region, .toast")) continue;
      if (getComputedStyle(node).pointerEvents === "none") continue;                       // the fade under the dock
      if (!dock || box.top < dock.top) dock = { node, top: box.top };
    }
    if (lowest && dock && lowest.bottom > dock.top + 2) {
      problems.push(`捲到最底時，${describe(lowest.node)} 的下緣仍被 ${describe(dock.node)} 擋住 ${Math.round(lowest.bottom - dock.top)}px`);
    }
    window.scrollTo(0, startY);
    void pageY;
  }

  const selector = [
    "button", "input:not([type=hidden])", "select", "textarea", "a[href]", "[role=radio]", "[role=switch]",
    "img", "h1", "h2", "h3", ".lumen-host-clock", ".time", ".np-state", "#track-meta", ".queue-count", ".playlist-tab-name", ".setting-copy strong",
  ].join(",");
  const seen = new Set();
  for (const el of document.querySelectorAll(selector)) {
    if (!isShown(el)) continue;
    const rect = el.getBoundingClientRect();
    if (rect.bottom <= 0 || rect.top >= vh || rect.right <= 0 || rect.left >= vw) continue;
    const name = describe(el);
    const layer = layerOf(el);

    // pushed off the side of the screen (a sideways scroller is allowed to hold more than it shows)
    if ((rect.left < -1 || rect.right > vw + 1) && !inSideScroller(el)) problems.push(`${name} 超出畫面邊緣`);
    // a fixed layer cannot be scrolled to: whatever of it falls below the screen is out of reach
    if (layer && rect.bottom > vh + 1 && el.matches("button, input, select, [role=radio]")) problems.push(`${name} 在固定區塊裡卻落到畫面外`);

    // covered by another layer: sample five points; two or more taken by a different layer is a real overlap
    const sample = () => {
      const box = el.getBoundingClientRect();
      let count = 0;
      let by = null;
      for (const [fx, fy] of [[0.5, 0.5], [0.2, 0.25], [0.8, 0.25], [0.2, 0.75], [0.8, 0.75]]) {
        const x = box.left + box.width * fx;
        const y = box.top + box.height * fy;
        if (x < 0 || y < 0 || x >= vw || y >= vh) continue;
        const hit = document.elementFromPoint(x, y);
        if (!hit || hit === el || el.contains(hit) || hit.contains(el) || transient(hit)) continue;
        const hitLayer = layerOf(hit);
        if (hitLayer === layer) continue;            // overlap inside one layer is the design (the meme on the cover)
        if (hitLayer && hitLayer.contains(el)) continue;
        count += 1;
        by = by || hit;
      }
      return { count, by };
    };
    let { count: covered, by: coverer } = sample();
    if (covered >= 2 && !layer && layerOf(coverer) && (scrollsAway(el) || el.closest(LIST_ROWS))) {
      // page content passing under a docked bar is fine only if scrolling brings it clear: centre it and look again
      const scrollers = [];
      for (let node = el.parentElement; node; node = node.parentElement) scrollers.push([node, node.scrollTop, node.scrollLeft]);
      const pageY = window.scrollY;
      el.scrollIntoView({ block: "center", inline: "nearest", behavior: "instant" });
      ({ count: covered, by: coverer } = sample());
      for (const [node, top, left] of scrollers) { node.scrollTop = top; node.scrollLeft = left; }
      window.scrollTo(0, pageY);
    }
    if (covered >= 2) {
      const key = `${name}|${describe(coverer)}`;
      if (!seen.has(key)) { seen.add(key); problems.push(`${name} 被 ${describe(coverer)} 蓋住`); }
    }

    // text cut off with no ellipsis to say so (the title marquee scrolls on purpose)
    if (!el.children.length && el.matches("h1, h2, h3, .playlist-tab-name, .setting-copy strong, .time, button")
        && !el.closest(".track-title-viewport")) {
      const style = getComputedStyle(el);
      if (el.scrollWidth > el.clientWidth + 2 && style.overflowX !== "visible" && style.textOverflow !== "ellipsis") {
        problems.push(`${name} 的文字被截斷，沒有刪節號`);
      }
    }
  }
  return problems;
}

/* ---------- driving the app ---------- */
const settle = (page, ms = 900) => page.waitForTimeout(ms);

async function gotoPage(page, kind, target) {
  if (await page.locator("#app-shell").getAttribute("data-page") === target.name) return;
  if (kind === "phone" && await page.locator("#nav-toggle").count()) {
    await page.locator("#nav-toggle + .lumen-host button").click();
    await page.locator("#app-shell.is-nav-open").waitFor();
    await settle(page, 600);
  }
  await page.locator(`.lumen-host-nav [role="radio"][aria-label="${target.label}"]`).click();
  await page.locator(`#app-shell[data-page="${target.name}"]`).waitFor();
  await settle(page);
}

async function run() {
  const playwright = loadPlaywright();
  if (!playwright) {
    console.error("找不到 Playwright：在專案裝 playwright，或全域安裝 @playwright/cli 後再執行。");
    process.exit(2);
  }
  const args = process.argv.slice(2);
  const engine = args.includes("--webkit") ? "webkit" : "chromium";
  const only = args.find(arg => !arg.startsWith("--"));
  const kinds = only ? [only] : Object.keys(VIEWPORTS);
  for (const kind of kinds) if (!VIEWPORTS[kind]) throw new Error(`不認得的檢視尺寸：${kind}（可用：phone、desktop）`);

  fs.mkdirSync(SHOTS, { recursive: true });
  for (const file of fs.readdirSync(SHOTS)) if (file.endsWith(".png")) fs.rmSync(path.join(SHOTS, file));

  const { base, child } = await startPreview();
  const browser = await playwright[engine].launch();
  console.log(`瀏覽器：${engine}`);
  const failures = [];
  const fail = (where, message) => failures.push(`[${where}] ${message}`);
  try {
    // enough playlists that the phone's sideways playlist row has to scroll
    for (const name of ["週五夜晚", "通勤路上", "讀書專用", "健身房"]) {
      await fetch(`${base}/api/playlists`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ action: "create", name }) });
    }

    for (const kind of kinds) {
      for (const theme of THEMES) {
        const where = `${kind}/${theme}`;
        const context = await browser.newContext(VIEWPORTS[kind]);
        await context.addInitScript(chosen => {
          localStorage.setItem("musicbot.uiIntroSeen.v31", "1");
          localStorage.setItem("musicbot.uiTheme", chosen);
        }, theme);
        const page = await context.newPage();
        const origin = new URL(base).origin;
        page.on("pageerror", error => fail(where, `頁面錯誤：${error.message}`));
        page.on("console", message => { if (message.type() === "error") fail(where, `主控台錯誤：${message.text()}`); });
        page.on("response", response => {
          if (response.status() >= 400 && response.url().startsWith(origin)) fail(where, `請求失敗 ${response.status()}：${response.url().slice(origin.length)}`);
        });

        await page.goto(base, { waitUntil: "networkidle" });
        await page.locator("html.lumen-bridge").waitFor({ timeout: 20000 });
        await page.locator(".lumen-host-nav [role=radio]").first().waitFor({ state: "attached" });
        await settle(page, 1500);

        for (const target of PAGES) {
          await gotoPage(page, kind, target);
          if (kind === "phone" && await page.locator("#app-shell.is-nav-open").count()) fail(where, `選了「${target.label}」之後選單沒有收起來`);
          for (const problem of await page.evaluate(inspectInPage)) fail(`${where}/${target.name}`, problem);
          await page.screenshot({ path: path.join(SHOTS, `${kind}-${theme}-${target.name}.png`) });
        }

        // the interactions are the same in both themes: drive them once
        if (theme === THEMES[0]) {
          try {
            await interactions(page, kind, where, fail);
          } catch (error) {
            fail(where, `操作中斷：${error.message.split("\n")[0]}`);
            await page.screenshot({ path: path.join(SHOTS, `FAIL-${kind}-interrupted.png`) }).catch(() => {});
          }
        }
        await context.close();
      }
    }
  } finally {
    await browser.close();
    child.kill();
  }

  console.log(`截圖：${path.relative(ROOT, SHOTS)}${path.sep}（${fs.readdirSync(SHOTS).filter(f => f.endsWith(".png")).length} 張，請逐張看過）`);
  if (failures.length) {
    console.log(`\n發現 ${failures.length} 個問題：`);
    for (const failure of failures) console.log(`  ✗ ${failure}`);
    process.exit(1);
  }
  console.log("沒有發現問題。");
}

async function interactions(page, kind, where, fail) {
  const shell = page.locator("#app-shell");
  // wait for a state to arrive instead of sleeping a fixed time; on a miss, keep a screenshot of what the page showed
  const expectState = async (test, arg, message, shot) => {
    try {
      await page.waitForFunction(test, arg, { timeout: 4000 });
      return true;
    } catch {
      fail(where, message);
      await page.screenshot({ path: path.join(SHOTS, `FAIL-${kind}-${shot}.png`) });
      return false;
    }
  };
  const shellHas = (name, wanted) => expectState(
    ([cls, on]) => document.getElementById("app-shell").classList.contains(cls) === on, [name, wanted],
    `${wanted ? "沒有出現" : "沒有消失"}：${name}`, `${name}-${wanted ? "on" : "off"}`,
  );

  // playlist tabs: scrolled away from the start, a tap on a later playlist must keep that very button (not a rebuilt
  // copy: rebuilding the row under the finger is what sent an iPhone back to the first playlist), keep the row where it
  // was, and show that playlist. Checking the button survives catches the rebuild in every engine; the scroll position
  // alone does not, because desktop Chromium and WebKit keep it through a rebuild and iOS Safari does not.
  await gotoPage(page, kind, PAGES[1]);
  const tabs = page.locator("#playlist-tabs");
  // the row scrolls sideways or down depending on the layout: test along whichever way it overflows
  const { axis, room } = await tabs.evaluate(node => {
    const across = node.scrollWidth - node.clientWidth;
    const down = node.scrollHeight - node.clientHeight;
    return across >= down ? { axis: "scrollLeft", room: across } : { axis: "scrollTop", room: down };
  });
  if (room < 40) fail(where, `播放清單列沒有可以捲動的空間（${room}px），測不到捲動後點選`);
  await tabs.evaluate((node, key) => { node[key] = 1e6; }, axis);
  await settle(page, 300);
  const before = await tabs.evaluate((node, key) => node[key], axis);
  const last = tabs.locator(".playlist-tab").last();
  const lastName = (await last.locator(".playlist-tab-name").textContent()).trim();
  await last.evaluate(node => { node.dataset.probe = "tapped"; });
  await last.click();
  if (await expectState(name => document.getElementById("playlist-title")?.textContent.trim() === name, lastName,
    `點了「${lastName}」，清單標題沒有換成它`, "playlist-title")) {
    const probe = await tabs.evaluate(node => {
      const tapped = node.querySelector('[data-probe="tapped"]');
      return { kept: Boolean(tapped), active: Boolean(tapped && tapped.classList.contains("is-active")), activeCount: node.querySelectorAll(".is-active").length };
    });
    if (!probe.kept) fail(where, "點選歌單時整排按鈕被重建（iPhone 上會跳回第一個歌單）");
    else if (!probe.active) fail(where, `點了「${lastName}」，它卻沒有變成選取狀態`);
    if (probe.activeCount !== 1) fail(where, `同時有 ${probe.activeCount} 個歌單是選取狀態`);
    const after = await tabs.evaluate((node, key) => node[key], axis);
    if (Math.abs(after - before) > 2) fail(where, `點選後面的歌單後，歌單列從 ${Math.round(before)} 跳到 ${Math.round(after)}`);
  }

  if (kind !== "phone") return;
  if (await page.locator("#nav-toggle").count()) await menuDrawer(page, kind, where, fail, shellHas);
  else fail(where, "找不到手機版的選單按鈕（#nav-toggle）");

  // queue drawer on home: pulls up over the transport, closes with Escape

  await gotoPage(page, kind, PAGES[0]);
  await page.locator("#queue-grabber").click({ force: true });
  if (await shellHas("is-queue-open", true)) {
    await settle(page, 700);
    for (const problem of await page.evaluate(inspectInPage)) fail(`${where}/佇列`, problem);
    await page.screenshot({ path: path.join(SHOTS, `${kind}-queue-open.png`) });
    await page.keyboard.press("Escape");
    await shellHas("is-queue-open", false);
  }
}

async function menuDrawer(page, kind, where, fail, shellHas) {
  const toggle = page.locator("#nav-toggle + .lumen-host button");
  // menu drawer: opens on screen with the rest of the page out of reach; Escape, the dimmed page and back close it
  await toggle.click();
  if (await shellHas("is-nav-open", true)) {
    await settle(page, 500);
    const drawer = await page.locator("#sidebar").boundingBox();
    if (!drawer || drawer.x < -1) fail(where, `側邊欄打開後沒有完整進入畫面（x = ${drawer && Math.round(drawer.x)}）`);
    if (!await page.locator("#main").evaluate(node => node.inert)) fail(where, "側邊欄打開時，後面的頁面仍然可以操作");
    for (const problem of await page.evaluate(inspectInPage)) fail(`${where}/選單`, problem);
    await page.screenshot({ path: path.join(SHOTS, `${kind}-menu-open.png`) });
  }
  await page.keyboard.press("Escape");
  await shellHas("is-nav-open", false);

  await toggle.click();
  await shellHas("is-nav-open", true);
  await settle(page, 500);
  await page.mouse.click(370, 320);
  await shellHas("is-nav-open", false);

  await toggle.click();
  await shellHas("is-nav-open", true);
  await settle(page, 300);
  const url = page.url();
  await page.goBack();
  await shellHas("is-nav-open", false);
  if (page.url() !== url) fail(where, `返回手勢離開了頁面（${page.url()}）`);
}

run().catch(error => {
  console.error(error);
  process.exit(1);
});
