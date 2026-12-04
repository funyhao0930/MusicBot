/* 糖音機 3.1: the one-time upgrade.
   A browser that has not seen 3.1 yet (the head script in index.html sets <html data-upgrade-from="2|3">) first sees
   the look it had: a frozen copy of the page, styled by the frozen 2.0 or 3.0 stylesheets inside a shadow root, on
   top of the live 3.1 page (kept hidden for now). The notice 「糖音機 3.1 更新了」 opens over it. When it closes:
     - the old panel frames dissolve into dots along an arc spreading from the bottom-left corner, uncovering 3.1's;
     - block by block (brand → nav → top bar → stage → queue → transport → sliders → theme) the old look breaks into
       dots while the 3.1 block gathers out of dots behind it, and every real glass component arrives as liquid
       droplets that fly in from the lower left, melt together and become the glass;
     - last, the big dot-matrix time lights up dot by dot and the ambient light swells once.
   About six seconds. A click or Esc skips to the end; with reduced motion it is a short fade.
   Glass caveat: the WebGL glass paints the DOM behind it into its refraction and ignores CSS masks, so the overlay and
   the droplet canvas carry data-glass-skip, and anything waiting to appear uses visibility: hidden, which it skips. */
(function () {
  "use strict";
  var root = document.documentElement;
  var from = root.dataset.upgradeFrom;
  if (from !== "2" && from !== "3") return;

  var SEEN_KEY = "musicbot.uiIntroSeen.v31";
  var SPAN = 3000, DUR = 1700;
  var reduce = !!(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
  var SHEETS = from === "3"
    ? ["/assets/legacy-2.css?v=1", "/assets/legacy-3.css?v=1", "/assets/legacy-3-glass.css?v=1"]
    : ["/assets/legacy-2.css?v=1"];
  // the same selectors find a block in the live page and in the frozen copy
  var UNITS = [
    { key: "brand", sel: ".brand" },
    { key: "nav", sel: "#main-nav, .lumen-host-nav" },
    { key: "head", sel: ".topbar" },
    { key: "art", sel: "#np-backdrop, #now-playing" },
    { key: "queue", sel: ".queue-panel .panel-heading, #add-track-form, #queue-now, .queue-next-head, #queue-bulk-actions, #queue-list, #queue-empty" },
    { key: "transport", sel: "#bar-track, .transport-actions" },
    { key: "sliders", sel: "#bar-ambient, .progress-row, .bar-extras" },
    { key: "theme", sel: ".sidebar-prefs, .sidebar-footer" },
  ];
  var FRAMES = ".sidebar, .main, .queue-panel, .player-bar";

  function forget() {
    try { localStorage.setItem(SEEN_KEY, "1"); localStorage.removeItem("musicbot.uiVersion"); } catch (error) { /* nothing to keep */ }
  }

  /* ---------- the frozen old look ---------- */
  var host = document.createElement("div");
  host.id = "ui-upgrade";
  host.setAttribute("data-glass-skip", "");
  host.setAttribute("aria-hidden", "true");
  host.inert = true;
  if (root.dataset.theme) host.dataset.theme = root.dataset.theme;
  if (root.dataset.mode) host.dataset.mode = root.dataset.mode;
  var shadow = host.attachShadow({ mode: "open" });
  var DOT = "radial-gradient(circle, #000 2.3px, transparent 2.9px)";
  var WAVE_OUT = "radial-gradient(circle farthest-corner at 0% 100%, transparent var(--upg-p), #000 calc(var(--upg-p) + 1%)), " + DOT +
    ", radial-gradient(circle farthest-corner at 0% 100%, transparent calc(var(--upg-p) - 20%), #000 calc(var(--upg-p) - 20%), #000 var(--upg-p), transparent var(--upg-p))";
  var OVERLAY_CSS = [
    ":host { position: fixed !important; inset: 0 !important; z-index: 35 !important; overflow: hidden !important; background: transparent !important; contain: strict; }",
    ".upg-layer { position: absolute; inset: 0; overflow: hidden; }",
    ".upg-frames { background: var(--upg-bg, #050506); }",
    // the frame layer shows only the panels; the content layer only what is inside them
    ".upg-frames :is(" + FRAMES + ") > * { visibility: hidden !important; }",
    // the shell paints its own background on a phone: in the content layer it would cover the live page for the whole run
    ".upg-content .app-shell { background: transparent !important; }",
    ".upg-content :is(" + FRAMES + ") { background: transparent !important; border-color: transparent !important; box-shadow: none !important; -webkit-backdrop-filter: none !important; backdrop-filter: none !important; }",
    ".upg-content :is(" + FRAMES + ")::before, .upg-content :is(" + FRAMES + ")::after { display: none !important; }",
    ".upg-layer .panel-resizer, .upg-layer .lumen-host { display: none !important; }",
    ".upg-out { animation: upg-wave var(--upg-dur, 1.7s) cubic-bezier(.4, 0, .3, 1) both, upg-sink var(--upg-dur, 1.7s) cubic-bezier(.55, 0, .75, .2) both;",
    "  transform-origin: 0% 100%; filter: saturate(.4);",
    "  -webkit-mask-image: " + WAVE_OUT + "; mask-image: " + WAVE_OUT + ";",
    "  -webkit-mask-size: 100% 100%, 7px 7px, 100% 100%; mask-size: 100% 100%, 7px 7px, 100% 100%;",
    "  -webkit-mask-repeat: no-repeat, repeat, no-repeat; mask-repeat: no-repeat, repeat, no-repeat;",
    "  -webkit-mask-composite: source-over, source-in; mask-composite: add, intersect; }",
    ".upg-frames.upg-out { filter: none; animation-name: upg-wave; }",
    ".upg-gone { visibility: hidden !important; }",
    ":host(.is-fading) { transition: opacity .2s ease-out; opacity: 0; }",
    "@keyframes upg-wave { from { --upg-p: 0%; } to { --upg-p: 150%; } }",
    "@keyframes upg-sink { to { scale: .985; opacity: .55; } }",
  ].join("\n");

  var frames = document.createElement("div"), content = document.createElement("div");
  frames.className = "upg-layer upg-frames";
  content.className = "upg-layer upg-content";
  var style = document.createElement("style");
  style.textContent = OVERLAY_CSS;
  var loaded = SHEETS.map(function (href) {
    var link = document.createElement("link");
    link.rel = "stylesheet";
    link.href = href;
    shadow.appendChild(link);
    return new Promise(function (resolve) { link.onload = link.onerror = resolve; });
  });
  shadow.appendChild(style);
  shadow.appendChild(frames);
  shadow.appendChild(content);

  function remove(node) { if (node && node.parentNode) node.parentNode.removeChild(node); }
  function unwrap(node) {
    var parent = node.parentNode;
    if (!parent) return;
    while (node.firstChild) parent.insertBefore(node.firstChild, node);
    parent.removeChild(node);
  }

  function versionPill() {
    var wrap = document.createElement("div");
    wrap.className = "ui-version";
    wrap.setAttribute("role", "group");
    wrap.innerHTML = '<span class="ui-version-label">介面</span><span class="ui-version-options">' +
      ["2", "3"].map(function (v) {
        return '<button class="ui-version-option' + (v === from ? " is-active" : "") + '" type="button" tabindex="-1">' + v + ".0</button>";
      }).join("") + "</span>";
    return wrap;
  }

  // the 3.0 skin dressed these controls with LumenLite; in 3.1 the real glass took them over, so the copy gets it back
  function dress3(shell) {
    var L = window.LumenLite;
    if (!L || !L.active || !L.active()) return;
    try {
      var play = shell.querySelector("#play-toggle");
      if (play) L.button(play, { lit: true });
      var progress = shell.querySelector("#progress-range");
      if (progress) L.range(progress, { host: shell.querySelector("#progress-track"), className: "lg-range-progress" });
      var volume = shell.querySelector("#volume-range");
      if (volume) {
        var wrap = document.createElement("span");
        wrap.className = "lg-volume-host";
        volume.parentNode.insertBefore(wrap, volume);
        wrap.appendChild(volume);
        L.range(volume, { host: wrap, className: "lg-range-volume" });
      }
      var theme = shell.querySelector("#ui-theme-toggle");
      if (theme) {
        var icon = document.createElement("span");
        icon.className = "lg-theme-icon";
        icon.innerHTML = '<svg class="ui-theme-moon" data-px="moon" viewBox="0 0 24 24" aria-hidden="true"></svg><svg class="ui-theme-sun" data-px="sun" viewBox="0 0 24 24" aria-hidden="true"></svg>';
        if (typeof window.applyPixelIcons === "function") window.applyPixelIcons(icon);
        L.switchify(theme, { icon: icon, className: "lg-theme-switch" });
      }
      var options = shell.querySelector(".ui-version-options");
      if (options) L.pill(options, { items: ".ui-version-option", active: ".ui-version-option.is-active", className: "lg-version-pill" });
    } catch (error) { /* the copy just looks a little plainer */ }
  }

  // 2.0 never had the glass layers or the dot icons: take them back out of the copy
  function undress2(shell) {
    shell.querySelectorAll('[aria-hidden="true"][class*="lg-"], .lg-touch, .lg-pill, .lg-seg-bar, .lg-range-visual').forEach(remove);
    shell.querySelectorAll(".lg-btn-label, .lg-field-wrap, .lg-switch-host, .lg-volume-host").forEach(unwrap);
    var sources = window.MusicBotPixelSources || [];
    shell.querySelectorAll("svg[data-px-src]").forEach(function (svg) {
      var src = sources[Number(svg.getAttribute("data-px-src"))];
      if (!src) return;
      svg.innerHTML = src.html;
      svg.setAttribute("viewBox", src.viewBox);
      svg.classList.remove("px");
    });
  }

  function copyShell() {
    var live = document.getElementById("app-shell");
    if (!live) return null;
    var shell = live.cloneNode(true);
    shell.querySelectorAll(".lumen-host, #ui-upgrade").forEach(remove);
    shell.querySelectorAll(".lumen-twin").forEach(function (node) { node.classList.remove("lumen-twin"); });
    var tag = shell.querySelector(".ui-version-tag");
    if (tag) tag.parentNode.replaceChild(versionPill(), tag);
    if (from === "2") undress2(shell);
    else {
      if (typeof window.applyPixelIcons === "function") window.applyPixelIcons(shell);
      dress3(shell);
    }
    return shell;
  }

  var copy = null, lastSignature = "";
  function text(sel) { var node = document.querySelector(sel); return node ? node.textContent : ""; }
  function signature() {
    var shell = document.getElementById("app-shell"), play = document.getElementById("play-toggle"), list = document.getElementById("queue-list");
    return [text("#track-title"), text("#queue-count"), text("#connection-text"), text("#page-title"), text("#bar-title"),
      play ? play.className + play.disabled : "", list ? list.children.length : 0, shell ? shell.className + shell.dataset.page : "",
      typeof window.applyPixelIcons, typeof window.LumenLite].join("|");
  }
  function rebuild(force) {
    var sig = signature();
    if (!force && sig === lastSignature) return;
    lastSignature = sig;
    var a = copyShell(), b = copyShell();
    if (!a || !b) return;
    frames.replaceChildren(a);
    content.replaceChildren(b);
    copy = b;
  }
  // between rebuilds only the clock moves
  function tick() {
    if (!copy) return;
    ["#time-current", "#time-total", "#np-clock", "#np-clock-total"].forEach(function (sel) {
      var a = document.querySelector(sel), b = copy.querySelector(sel);
      if (a && b && b.textContent !== a.textContent) b.textContent = a.textContent;
    });
    var track = document.getElementById("progress-track"), copyTrack = copy.querySelector("#progress-track");
    if (track && copyTrack) copyTrack.style.setProperty("--progress-fill", track.style.getPropertyValue("--progress-fill"));
    var range = document.getElementById("progress-range"), copyRange = copy.querySelector("#progress-range");
    if (range && copyRange && copyRange.value !== range.value) {
      copyRange.max = range.max;
      copyRange.value = range.value;
      if (window.LumenLite && window.LumenLite.syncRange) window.LumenLite.syncRange(copyRange);
    }
  }

  root.classList.add("upg-hold");
  document.body.appendChild(host);
  rebuild(true);
  var watch = 0;
  Promise.race([Promise.all(loaded), new Promise(function (resolve) { setTimeout(resolve, 3000); })]).then(function () {
    // the old page background moves from the host onto the frame layer, so it can dissolve with the frames
    var bg = getComputedStyle(host).getPropertyValue(from === "3" ? "--surface-sunken" : "--shell").trim();
    host.style.setProperty("--upg-bg", bg || "#050506");
    if (ended) return;
    root.classList.add("is-upgrading");
    watch = setInterval(function () { rebuild(false); tick(); }, 500);
  });

  /* ---------- liquid-glass droplets (WebGL2, own canvas, never painted into the glass) ---------- */
  function makeDrops() {
    var cv = document.createElement("canvas");
    cv.id = "upg-drops";
    cv.setAttribute("aria-hidden", "true");
    cv.setAttribute("data-glass-skip", "");
    document.body.appendChild(cv);
    var gl = cv.getContext("webgl2", { premultipliedAlpha: true, alpha: true, antialias: false });
    if (!gl) { remove(cv); return null; }
    var VS = "#version 300 es\nin vec2 a; void main(){ gl_Position = vec4(a, 0.0, 1.0); }";
    var FS = [
      "#version 300 es",
      "precision highp float;",
      "uniform vec2 uRes; uniform float uDpr; uniform vec2 uL; uniform vec3 uInk; uniform vec3 uTint;",
      "uniform vec4 uD[48]; uniform int uNd;",
      "uniform vec4 uR[12]; uniform vec2 uRk[12]; uniform int uNr;",
      "out vec4 o;",
      "float sdBox(vec2 p, vec2 b, float r){ vec2 q = abs(p) - b + r; return length(max(q, 0.0)) + min(max(q.x, q.y), 0.0) - r; }",
      "float smin(float a, float b, float k){ float h = clamp(0.5 + 0.5 * (b - a) / k, 0.0, 1.0); return mix(b, a, h) - k * h * (1.0 - h); }",
      "void main(){",
      "  vec2 p = vec2(gl_FragCoord.x, uRes.y - gl_FragCoord.y) / uDpr;",
      "  float d = 1e4, wa = 0.0, ws = 0.0;",
      "  for (int i = 0; i < 48; i++) { if (i >= uNd) break; vec4 c = uD[i]; float di = length(p - c.xy) - c.z; d = smin(d, di, 18.0); float w = exp(-max(di, 0.0) / 10.0); wa += w * c.w; ws += w; }",
      "  for (int i = 0; i < 12; i++) { if (i >= uNr) break; vec4 c = uR[i]; float r = min(uRk[i].x, min(c.z, c.w)); float di = sdBox(p - c.xy, c.zw, r); d = smin(d, di, 18.0); float w = exp(-max(di, 0.0) / 10.0); wa += w * uRk[i].y; ws += w; }",
      "  float a = ws > 0.0 ? wa / ws : 0.0;",
      "  float inside = 1.0 - smoothstep(-0.7, 0.7, d);",
      "  if (inside <= 0.001 || a <= 0.001) { o = vec4(0.0); return; }",
      "  vec2 n = normalize(vec2(dFdx(d), -dFdy(d)) + 1e-6);",
      "  float e = -d;",
      "  float lit = max(dot(n, uL), 0.0), back = max(dot(n, -uL), 0.0);",
      "  float rim = 1.0 - smoothstep(0.0, 2.0, e);",
      "  float band = smoothstep(0.5, 4.0, e) * (1.0 - smoothstep(4.0, 12.0, e));",
      "  float body = 0.035 + 0.05 * (1.0 - smoothstep(0.0, 18.0, e));",
      "  float spec = pow(lit, 10.0) * (1.0 - smoothstep(1.5, 8.0, e));",
      "  float rl = rim * (0.4 + 1.1 * lit + 0.3 * back);",
      "  vec3 c = uInk * body + uInk * rl + uTint * band * back * 0.45 + vec3(1.0) * spec * 0.7;",
      "  float al = body + band * 0.22 + rl + band * back * 0.3 + spec * 0.7;",
      "  o = vec4(c, min(al, 1.0)) * inside * a;",
      "}",
    ].join("\n");
    function shader(type, source) {
      var s = gl.createShader(type);
      gl.shaderSource(s, source);
      gl.compileShader(s);
      if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s));
      return s;
    }
    var program;
    try {
      program = gl.createProgram();
      gl.attachShader(program, shader(gl.VERTEX_SHADER, VS));
      gl.attachShader(program, shader(gl.FRAGMENT_SHADER, FS));
      gl.linkProgram(program);
      gl.useProgram(program);
    } catch (error) { remove(cv); return null; }
    gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
    var loc = gl.getAttribLocation(program, "a");
    gl.enableVertexAttribArray(loc);
    gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);
    var U = {};
    ["uRes", "uDpr", "uL", "uInk", "uTint", "uD", "uNd", "uR", "uRk", "uNr"].forEach(function (n) { U[n] = gl.getUniformLocation(program, n); });
    gl.enable(gl.BLEND);
    gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
    // night: blue-violet moonlight from the lower left; day: amber sunlight from the upper right
    var day = root.dataset.theme === "light";
    gl.uniform2f(U.uL, day ? 0.6 : -0.6, day ? -0.8 : 0.8);
    if (day) { gl.uniform3f(U.uInk, 0.3, 0.27, 0.22); gl.uniform3f(U.uTint, 1.0, 0.65, 0.06); }
    else { gl.uniform3f(U.uInk, 0.925, 0.92, 0.95); gl.uniform3f(U.uTint, 0.56, 0.55, 1.0); }
    var tasks = [], raf = 0, dpr = 1;
    function size() {
      dpr = Math.min(window.devicePixelRatio || 1, 1.5);
      cv.width = Math.round(innerWidth * dpr);
      cv.height = Math.round(innerHeight * dpr);
      gl.viewport(0, 0, cv.width, cv.height);
    }
    size();
    window.addEventListener("resize", size);
    function clamp(x) { return x < 0 ? 0 : x > 1 ? 1 : x; }
    function smooth(a, b, x) { var t = clamp((x - a) / (b - a)); return t * t * (3 - 2 * t); }
    function inout(t) { return t < .5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2; }
    function spring(t) { return t <= 0 ? 0 : 1 - Math.exp(-5.5 * t) * Math.cos(7 * t); }
    function frame(now) {
      var D = [], R = [], RK = [], live = false;
      tasks.forEach(function (k) {
        var t = (now - k.t0) / k.dur;
        if (t < 0) { live = true; return; }
        if (t >= 1) { if (!k.landed) { k.landed = true; k.land(); } return; }
        live = true;
        // the real glass takes over under the droplets while they thin out
        if (!k.landed && t >= 0.74) { k.landed = true; k.land(); }
        var fade = 1 - smooth(0.74, 1, t);
        k.drops.forEach(function (q) {
          var s = clamp((t - q.d0) / 0.56);
          if (s <= 0 || D.length >= 192) return;
          var e = inout(s), u = 1 - e;
          var x = u * u * q.sx + 2 * u * e * q.cx + e * e * q.ex, y = u * u * q.sy + 2 * u * e * q.cy + e * e * q.ey;
          var r = q.r * smooth(0, 0.22, s) * (1 - smooth(0.82, 1, s) * 0.85);
          if (r > 0.3) D.push(x, y, r, fade);
        });
        var g = spring(clamp((t - 0.4) / 0.48));
        if (g > 0 && R.length < 48) {
          R.push(k.x, k.y, Math.max(3, k.hw * g), Math.max(3, k.hh * Math.min(1.12, g)));
          RK.push(k.r, fade);
        }
      });
      gl.clearColor(0, 0, 0, 0);
      gl.clear(gl.COLOR_BUFFER_BIT);
      if (D.length || R.length) {
        gl.uniform2f(U.uRes, cv.width, cv.height);
        gl.uniform1f(U.uDpr, dpr);
        gl.uniform1i(U.uNd, D.length / 4);
        gl.uniform1i(U.uNr, R.length / 4);
        if (D.length) gl.uniform4fv(U.uD, new Float32Array(D));
        if (R.length) { gl.uniform4fv(U.uR, new Float32Array(R)); gl.uniform2fv(U.uRk, new Float32Array(RK)); }
        gl.drawArrays(gl.TRIANGLES, 0, 3);
      }
      tasks = tasks.filter(function (k) { return now - k.t0 < k.dur; });
      raf = live ? requestAnimationFrame(frame) : 0;
    }
    return {
      add: function (rect, radius, delay, dur, land) {
        var cx = rect.left + rect.width / 2, cy = rect.top + rect.height / 2, hw = rect.width / 2, hh = rect.height / 2;
        var n = Math.max(3, Math.min(6, Math.round(rect.width / 28))), drops = [];
        var sweep = day ? -0.25 : 0.75; // droplets fly in from where the light comes from
        for (var i = 0; i < n; i++) {
          var ang = Math.PI * sweep + (Math.random() - 0.5) * Math.PI * 1.15, dist = 55 + Math.random() * 70;
          var sx = cx + Math.cos(ang) * dist, sy = cy + Math.sin(ang) * dist;
          var ex = cx + (i / (n - 1) - 0.5) * hw * 1.1, ey = cy + (Math.random() - 0.5) * hh * 0.4;
          var mx = (sx + ex) / 2, my = (sy + ey) / 2, nx = -(ey - sy), ny = ex - sx, len = Math.hypot(nx, ny) || 1, bend = (Math.random() - 0.5) * 70;
          drops.push({ sx: sx, sy: sy, cx: mx + nx / len * bend, cy: my + ny / len * bend, ex: ex, ey: ey, r: Math.min(hh, 14) * 0.78 + Math.random() * 3, d0: 0.02 + i * 0.05 + Math.random() * 0.06 });
        }
        tasks.push({ t0: performance.now() + delay, dur: dur, x: cx, y: cy, hw: hw, hh: hh, r: Math.min(radius, hh), drops: drops, land: land, landed: false });
        if (!raf) raf = requestAnimationFrame(frame);
      },
      destroy: function () {
        tasks.forEach(function (k) { if (!k.landed) { k.landed = true; k.land(); } });
        tasks = [];
        cancelAnimationFrame(raf);
        window.removeEventListener("resize", size);
        var lose = gl.getExtension("WEBGL_lose_context");
        if (lose) lose.loseContext();
        remove(cv);
      },
    };
  }

  /* ---------- the run ---------- */
  var timers = [], running = false, ended = false, drops = null;
  function later(fn, ms) { timers.push(setTimeout(fn, ms)); }
  function liveUnits(unit) { return Array.prototype.slice.call(document.querySelectorAll(unit.sel)).filter(function (el) { return !host.contains(el); }); }
  function oldUnits(unit) { return copy ? Array.prototype.slice.call(copy.querySelectorAll(unit.sel)) : []; }

  // the real glass in a block: buttons and selects by their glass host, sliders by their thin track, the theme toggle whole
  function glassTargets(el) {
    var out = [], hosts = Array.prototype.slice.call(el.querySelectorAll(".lumen-host"));
    if (el.matches(".lumen-host")) hosts.unshift(el);
    hosts.forEach(function (lh) {
      if (lh.classList.contains("lumen-host-theme")) { out.push({ el: lh.querySelector(".lumen-toggle") || lh }); return; }
      if (lh.classList.contains("lumen-host-progress") || lh.classList.contains("lumen-host-volume")) { out.push({ el: lh.querySelector(".cursor-grab") || lh, capH: 7 }); return; }
      if (lh.classList.contains("lumen-host-clock")) return;
      lh.querySelectorAll("[data-glass-host]").forEach(function (gh) {
        if (gh.offsetParent === null && getComputedStyle(gh).position !== "fixed") return;
        if (!out.some(function (o) { return o.el === gh; })) out.push({ el: gh });
      });
    });
    return out;
  }
  function pour(el, base) {
    if (!drops) return;
    glassTargets(el).forEach(function (tg, j) {
      var node = tg.el, r = node.getBoundingClientRect();
      if (!r.width) return;
      if (tg.capH && r.height > tg.capH * 2) r = { left: r.left, top: r.top + r.height / 2 - tg.capH, width: r.width, height: tg.capH * 2 };
      var br = tg.capH ? tg.capH : (parseFloat(getComputedStyle(node).borderTopLeftRadius) || 0);
      node.setAttribute("data-upg-glass", "");
      drops.add(r, br > 1e4 ? r.height / 2 : br, base + j * 110, DUR * 0.95, function () {
        node.removeAttribute("data-upg-glass");
        if (node.animate) node.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 360, easing: "cubic-bezier(.22, 1, .36, 1)" });
      });
    });
  }

  // finale: the big clock lights up dot by dot, left to right with a little scatter
  function clockOn(instant) {
    if (root.classList.contains("upg-finale")) return;
    var dots = document.querySelectorAll(".lumen-host-clock rect.lumen-pd-dot"), maxX = 1, maxY = 1;
    dots.forEach(function (r) { maxX = Math.max(maxX, +r.getAttribute("x")); maxY = Math.max(maxY, +r.getAttribute("y")); });
    dots.forEach(function (r) {
      var x = +r.getAttribute("x") / maxX, y = +r.getAttribute("y") / maxY;
      r.style.setProperty("--dd", Math.round(x * 1000 + y * 140 + Math.random() * 110) + "ms");
    });
    if (instant) root.classList.add("upg-instant");
    root.classList.add("upg-finale");
  }

  // the wave spreads from the screen's bottom-left corner at an even pace: a block starts when the front reaches its
  // own bottom-left corner, so neighbours start together (on a phone the layout differs, so this is measured, not fixed)
  function waveOrder() {
    var h = window.innerHeight;
    var list = UNITS.map(function (unit, k) {
      var left = Infinity, bottom = -Infinity;
      liveUnits(unit).forEach(function (el) {
        var r = el.getBoundingClientRect();
        if (!r.width && !r.height) return;
        left = Math.min(left, r.left); bottom = Math.max(bottom, Math.min(r.bottom, h));
      });
      return { unit: unit, d: left === Infinity ? -1 : Math.hypot(left, h - bottom), k: k };
    });
    var far = 1;
    list.forEach(function (o) { far = Math.max(far, o.d); });
    list.forEach(function (o) { o.d = o.d < 0 ? far : o.d; o.at = Math.round(SPAN * Math.pow(o.d / far, 0.9)); });
    return list.sort(function (a, b) { return a.at - b.at || a.k - b.k; });
  }

  function startUnit(unit, i) {
    var dur = reduce ? 220 : DUR;
    oldUnits(unit).forEach(function (el) {
      el.style.setProperty("--upg-dur", dur + "ms");
      el.classList.add(reduce ? "upg-gone" : "upg-out");
    });
    liveUnits(unit).forEach(function (el) {
      el.removeAttribute("data-upg-wait");
      if (reduce) { el.classList.add("upg-fade"); return; }
      el.style.setProperty("--upg-dur", dur + "ms");
      el.classList.add("upg-in");
      pour(el, Math.round(DUR * 0.12));
    });
    later(function () {
      oldUnits(unit).forEach(function (el) { el.classList.add("upg-gone"); });
      liveUnits(unit).forEach(function (el) { el.classList.remove("upg-in", "upg-fade"); el.style.removeProperty("--upg-dur"); });
    }, dur);
    if (i === UNITS.length - 1) later(function () { remove(frames); }, dur);
  }

  function run() {
    if (running || ended) return;
    running = true;
    clearInterval(watch);
    rebuild(false);
    tick();
    UNITS.forEach(function (unit) { liveUnits(unit).forEach(function (el) { el.setAttribute("data-upg-wait", ""); }); });
    root.classList.remove("upg-hold");
    root.classList.add("upg-run");
    if (!reduce) drops = makeDrops();
    frames.style.setProperty("--upg-dur", Math.round(DUR * 1.2) + "ms");
    frames.classList.add(reduce ? "upg-gone" : "upg-out");
    if (!reduce) later(function () { frames.classList.add("upg-gone"); }, Math.round(DUR * 1.2));
    waveOrder().forEach(function (o, i) { later(function () { startUnit(o.unit, i); }, reduce ? i * 60 : o.at); });
    later(clockOn, reduce ? (UNITS.length - 1) * 60 + 220 : SPAN + DUR - 250);
    later(end, reduce ? (UNITS.length - 1) * 60 + 320 : SPAN + DUR + 1600);
    window.addEventListener("keydown", onKey, true);
    window.addEventListener("pointerdown", skip, true);
  }

  function onKey(event) { if (event.key === "Escape") skip(event); }
  function skip(event) {
    if (event && event.preventDefault) event.preventDefault();
    end();
  }

  function end() {
    if (ended) return;
    ended = true;
    timers.forEach(clearTimeout);
    timers = [];
    clearInterval(watch);
    window.removeEventListener("keydown", onKey, true);
    window.removeEventListener("pointerdown", skip, true);
    if (drops) { drops.destroy(); drops = null; }
    clockOn(true);
    document.querySelectorAll("[data-upg-wait], [data-upg-glass]").forEach(function (el) {
      el.removeAttribute("data-upg-wait");
      el.removeAttribute("data-upg-glass");
    });
    document.querySelectorAll(".upg-in, .upg-fade").forEach(function (el) {
      el.classList.remove("upg-in", "upg-fade");
      el.style.removeProperty("--upg-dur");
    });
    remove(host);
    forget();
    // a moment with the finale's lit dots in place, then hand the page back to 3.1
    setTimeout(function () {
      root.classList.remove("upg-hold", "upg-run", "upg-finale", "upg-instant", "is-upgrading");
      delete root.dataset.upgradeFrom;
      document.querySelectorAll(".lumen-host-clock rect.lumen-pd-dot").forEach(function (r) { r.style.removeProperty("--dd"); });
    }, 60);
  }

  // without the design system (it failed to load) there is no 3.1 glass to upgrade to: just show the page
  function abandon() {
    ended = true;
    clearInterval(watch);
    remove(host);
    forget();
    root.classList.remove("upg-hold", "is-upgrading");
    delete root.dataset.upgradeFrom;
  }

  /* ---------- the notice ---------- */
  function notice() {
    var L = window.Lumen;
    if (!L || !L.GlassDialog || !window.LumenBridge) { abandon(); return; }
    rebuild(true);
    var h = L.React.createElement;
    function Intro() {
      var open = L.React.useState(true);
      return h(L.GlassDialog, {
        open: open[0],
        onOpenChange: function (next) {
          open[1](next);
          if (!next) setTimeout(run, reduce ? 0 : 160);
        },
      }, h(L.GlassDialogContent, { dim: 0.4, className: "upg-notice" },
        h("img", { src: "/assets/meme-dance.webp", alt: "跳舞的燈企鵝", width: 88, height: 88, className: "upg-notice-meme" }),
        h(L.GlassDialogTitle, null, "糖音機 3.1 更新了"),
        h(L.GlassDialogDescription, null, "舊介面退休了，大家現在都用同一個新介面：真的會折射的玻璃、跟著夜晝轉向的光、點陣圖示。夜晝開關在側欄下方。"),
        h(L.GlassDialogFooter, null, h(L.GlassDialogClose, { variant: "solid" }, "開始使用"))));
    }
    var mount = document.createElement("div");
    mount.id = "upg-notice-root";
    document.body.appendChild(mount);
    setTimeout(function () { L.render(mount, h(Intro)); }, 500);
  }
  // this script runs first among the deferred ones; DOMContentLoaded waits for the rest (the design system included)
  if (document.readyState === "complete") notice();
  else document.addEventListener("DOMContentLoaded", notice);
})();
