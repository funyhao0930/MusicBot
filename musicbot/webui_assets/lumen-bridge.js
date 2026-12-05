/* 糖音機 3.1: Lumen bridge.
   Mounts the design system's real glass components (lumen-bundle.js, window.Lumen) beside this page's own controls.
   app.js keeps driving the native elements: their ids, values, disabled state and events stay as they were. Each one
   gets a Lumen component in a host right after it; the native "twin" is hidden (display: none, so the glass engine
   never paints it into its refraction) and leaves the tab order, so focus and the accessible name live in one place.

   Values app.js writes as properties (range.value) are invisible to a MutationObserver, so app.js calls
   LumenBridge.sync(element) after writing them; attributes (disabled, aria-pressed, aria-label, data-action) and the
   clock's text are observed. Updates are batched per task. */
(function () {
  "use strict";
  var L = window.Lumen;
  if (!L || typeof L.render !== "function" || !L.React) return;
  var R = L.React, h = R.createElement;
  var root = document.documentElement;
  var reduceMotion = !!(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);

  /* ---------- a tiny store: one entry per native twin ---------- */
  var entries = [];
  var dirty = new Set();
  var frame = 0;

  function flush() {
    frame = 0;
    var due = Array.from(dirty);
    dirty.clear();
    due.forEach(function (entry) {
      if (entry.changed && !entry.changed()) return;
      entry.subs.forEach(function (fn) { fn(); });
    });
  }

  // batched per task: app.js already writes at most once a frame, and a microtask still runs in a throttled tab
  function notify(entry) {
    if (!entry) return;
    dirty.add(entry);
    if (!frame) { frame = 1; Promise.resolve().then(flush); }
  }

  function entryFor(el) {
    for (var i = 0; i < entries.length; i++) if (entries[i].el === el) return entries[i];
    return null;
  }

  // re-renders its view whenever the twin it watches changes
  function Live(props) {
    var tick = R.useState(0);
    R.useEffect(function () {
      var fn = function () { tick[1](function (n) { return n + 1; }); };
      props.entry.subs.add(fn);
      return function () { props.entry.subs.delete(fn); };
    }, [props.entry]);
    return props.view();
  }

  function twin(el, host, view, options) {
    options = options || {};
    var entry = { el: el, host: host, subs: new Set(), changed: options.changed || null };
    entries.push(entry);
    el.classList.add("lumen-twin");
    el.setAttribute("tabindex", "-1");
    (options.alsoHide || []).forEach(function (node) { if (node) node.classList.add("lumen-twin"); });
    if (typeof MutationObserver === "function") {
      entry.observer = new MutationObserver(function () { notify(entry); });
      entry.observer.observe(options.watch || el, options.observe || {
        attributes: true, subtree: true, attributeFilter: ["disabled", "aria-pressed", "aria-label", "data-action", "class", "hidden"],
      });
    }
    // checked is a property: a label click or app.js setting it fires no mutation, so follow the events too
    if (el.type === "checkbox") {
      el.addEventListener("change", function () { notify(entry); });
      el.addEventListener("input", function () { notify(entry); });
    }
    forwardFocus(el, host);
    entry.root = L.render(host, h(Live, { entry: entry, view: view }));
    return entry;
  }

  // app.js focuses native controls (a dialog's first button, a field after an error); focus belongs to the glass now
  function forwardFocus(el, host) {
    el.focus = function (focusOptions) {
      var target = host.querySelector("button, input, select, textarea, [role=switch], [role=checkbox], [role=slider], [tabindex]:not([tabindex='-1'])");
      if (target) target.focus(focusOptions);
    };
  }

  // controls app.js builds and throws away (settings rows, permission groups, playlist pages): unmount the glass of the gone
  var sweepTimer = 0;
  function sweep() {
    sweepTimer = 0;
    entries = entries.filter(function (entry) {
      if (entry.el.isConnected) return true;
      if (entry.observer) entry.observer.disconnect();
      if (entry.root) try { entry.root.unmount(); } catch (error) { /* already gone */ }
      if (entry.host && entry.host.isConnected) entry.host.remove();
      return false;
    });
  }
  function scheduleSweep() { if (!sweepTimer) sweepTimer = setTimeout(sweep, 400); }

  function hostAfter(node, name) {
    var host = document.createElement("span");
    host.className = "lumen-host lumen-host-" + name;
    node.parentNode.insertBefore(host, node.nextSibling);
    return host;
  }

  function fire(el, type) { el.dispatchEvent(new Event(type, { bubbles: true })); }

  /* ---------- dot glyphs the 26 PixelIcons do not cover (drawn on the same dot rules: 78% dots, small radius) ---------- */
  var GLYPHS = {
    shuffle: ["......#..", "##...####", "..#.#..#.", "...#.....", "..#.#..#.", "##...####", "......#..", ".........", "........."],
    repeat: [".....#...", ".#######.", "#....#...", "#.......#", "...#....#", "...#####.", "...#.....", ".........", "........."],
    prev: ["#.....#..", "#....##..", "#...###..", "#..####..", "#...###..", "#....##..", "#.....#..", ".........", "........."],
    next: ["..#.....#", "..##....#", "..###...#", "..####..#", "..###...#", "..##....#", "..#.....#", ".........", "........."],
    stop: [".........", ".#######.", ".#######.", ".#######.", ".#######.", ".#######.", ".#######.", ".........", "........."],
  };
  var glyphCache = {};
  function glyph(name, size) {
    var key = name + size;
    if (glyphCache[key]) return glyphCache[key];
    var rows = GLYPHS[name], cells = [];
    for (var y = 0; y < 9; y++) for (var x = 0; x < 9; x++) {
      var on = rows[y] && rows[y][x] === "#";
      cells.push(h("rect", {
        key: y * 9 + x, x: x + 0.11, y: y + 0.11, width: 0.78, height: 0.78, rx: 0.22,
        fill: on ? "currentColor" : "var(--lumen-pixel-off, rgba(255, 255, 255, .13))",
      }));
    }
    glyphCache[key] = h("svg", { width: size, height: size, viewBox: "0 0 9 9", "aria-hidden": true, className: "lumen-glyph" }, cells);
    return glyphCache[key];
  }

  /* ---------- dot glyphs that move when pressed ----------
     A press plays a few frames on the glyph's own 9x9 dots, the way a dot-matrix display would: shuffle's two arrows
     run off to the right and come back round, repeat's arrows travel the loop (top row right, bottom row left), the skip
     triangles step up against their bar and back, stop folds in to its middle and opens again. Every run ends on the
     glyph as drawn, so React's copy and the painted dots agree again. */
  var OFF_FILL = "var(--lumen-pixel-off, rgba(255, 255, 255, .13))";
  var WRAP = [1, 2, 3, 4, 5, 6, 7, 8, 0];
  var GLYPH_MOTION = {
    shuffle: { seq: WRAP, step: 30, at: function (x, y, f, on) { return on((x - f + 9) % 9, y); } },
    repeat: { seq: WRAP, step: 34, at: function (x, y, f, on) { return y <= 2 ? on((x - f + 9) % 9, y) : on((x + f) % 9, y); } },
    next: { seq: [1, 2, 2, 1, 0], step: 42, at: function (x, y, d, on) { return x === 8 ? on(x, y) : on(x - d, y); } },
    prev: { seq: [1, 2, 2, 1, 0], step: 42, at: function (x, y, d, on) { return x === 0 ? on(x, y) : x + d <= 8 && on(x + d, y); } },
    stop: { seq: [1, 2, 1, 0], step: 48, at: function (x, y, d, on) { return on(x, y) && x >= 1 + d && x <= 7 - d && y >= 1 + d && y <= 6 - d; } },
  };
  function playGlyph(host, name) {
    var motion = GLYPH_MOTION[name], rows = GLYPHS[name];
    var svg = host.querySelector("svg.lumen-glyph");
    if (!motion || !svg || reduceMotion) return;
    var rects = svg.querySelectorAll("rect");
    if (rects.length !== 81) return;
    var on = function (x, y) { return x >= 0 && x < 9 && !!rows[y] && rows[y][x] === "#"; };
    clearTimeout(host._glyphTimer);
    var i = 0;
    (function frame() {
      var f = motion.seq[i++];
      for (var y = 0; y < 9; y++) for (var x = 0; x < 9; x++) {
        rects[y * 9 + x].setAttribute("fill", motion.at(x, y, f, on) ? "currentColor" : OFF_FILL);
      }
      if (i < motion.seq.length) host._glyphTimer = setTimeout(frame, motion.step);
    })();
  }

  /* ---------- transport: five buttons plus stop, each its own glass ---------- */
  function bridgeButton(btn, name, render) {
    if (!btn) return;
    var host = hostAfter(btn, name);
    twin(btn, host, function () {
      var p = render(btn);
      return h(L.GlassButton, Object.assign({
        size: "md",
        disabled: btn.disabled,
        "aria-label": btn.getAttribute("aria-label") || btn.title || "",
        title: btn.title || undefined,
        onClick: function () { btn.click(); playGlyph(host, name); },
      }, p.props), p.children);
    });
  }

  function toggleProps(btn, name) {
    var on = btn.getAttribute("aria-pressed") === "true";
    var badge = btn.querySelector(".repeat-one-badge");
    var one = badge && !badge.hidden;
    return {
      props: { icon: glyph(name, 16), "aria-pressed": on ? "true" : "false", className: "lumen-toggle-btn" + (on ? " is-on" : "") + (one ? " is-one" : "") },
      children: one ? h("span", { className: "lumen-badge", "aria-hidden": true }, "1") : null,
    };
  }

  function bridgeTransport() {
    bridgeButton(document.getElementById("transport-shuffle"), "shuffle", function (b) { return toggleProps(b, "shuffle"); });
    bridgeButton(document.getElementById("transport-previous"), "prev", function () { return { props: { icon: glyph("prev", 16) } }; });
    bridgeButton(document.getElementById("play-toggle"), "play", function (b) {
      var showPlay = b.classList.contains("is-paused");
      // keyed by the icon, so play and pause trade places by lighting up dot by dot (styles-lumen.css .lumen-pp)
      var icon = showPlay ? "play" : "pause";
      return { props: { size: "lg", material: "tinted", className: "ink", icon: h("span", { key: icon, className: "lumen-pp" }, h(L.PixelIcon, { name: icon, size: 24 })) } };
    });
    bridgeButton(document.getElementById("transport-next"), "next", function () { return { props: { icon: glyph("next", 16) } }; });
    bridgeButton(document.getElementById("transport-repeat"), "repeat", function (b) { return toggleProps(b, "repeat"); });
    bridgeButton(document.getElementById("transport-stop"), "stop", function () { return { props: { icon: glyph("stop", 16) } }; });
  }

  /* ---------- progress and volume: RangeSlider ---------- */
  var RIM = { dark: "#8f8cff", light: "#ffa50f" };
  function rimColor() { return root.dataset.theme === "light" ? RIM.light : RIM.dark; }

  function bridgeRange(input, name, options) {
    if (!input) return;
    var anchor = options.anchor || input;
    var host = hostAfter(anchor, name);
    var dragging = false;
    var shown = null;
    // the slider only changes on purpose: when a commit (pointer up, key up) ends a drag, app.js gets its change event
    function commit() {
      if (!dragging) return;
      dragging = false;
      fire(input, "change");
    }
    host.addEventListener("pointerdown", function () {
      if (input.disabled) return;
      dragging = true;
      window.addEventListener("pointerup", commit, { once: true });
      window.addEventListener("pointercancel", function () { if (dragging) { dragging = false; fire(input, "pointercancel"); } }, { once: true });
    });
    host.addEventListener("keydown", function (event) { if (/^(Arrow|Page|Home|End)/.test(event.key) && !input.disabled) dragging = true; });
    host.addEventListener("keyup", commit);
    twin(input, host, function () {
      var min = Number(input.min) || 0, max = Number(input.max) || 100;
      var value = Number(input.value) || 0;
      shown = options.bucket ? options.bucket(value, min, max) : value;
      host.classList.toggle("is-disabled", !!input.disabled);
      return h(L.RangeSlider, Object.assign({
        value: value, min: min, max: max, step: Number(input.step) || 1,
        size: "sm", color: rimColor(),
        onChange: function (next) {
          if (input.disabled) return;
          dragging = true;
          input.value = String(next);
          fire(input, "input");
        },
      }, options.props));
    }, {
      alsoHide: options.alsoHide,
      // the progress range moves every frame while a song plays; redraw the glass only when the thumb moves visibly
      changed: options.bucket ? function () {
        var min = Number(input.min) || 0, max = Number(input.max) || 100;
        return options.bucket(Number(input.value) || 0, min, max) !== shown || host.classList.contains("is-disabled") !== !!input.disabled;
      } : null,
    });
  }

  function bridgeRanges() {
    var progress = document.getElementById("progress-range");
    bridgeRange(progress, "progress", {
      anchor: document.getElementById("progress-track"),
      alsoHide: [document.getElementById("progress-track")],
      props: { label: "播放進度", showValue: false, startIcon: "none", endIcon: "none" },
      bucket: function (v, min, max) { return max > min ? Math.round((v - min) / (max - min) * 500) : 0; },
    });
    var volume = document.getElementById("volume-range");
    bridgeRange(volume, "volume", {
      alsoHide: [document.querySelector(".volume-label"), document.getElementById("volume-output")],
      props: { label: "音量", showValue: true, startIcon: "volume", endIcon: "none" },
    });
  }

  /* ---------- night / day: ThemeToggle ---------- */
  var themeEntry = null;
  function bridgeTheme() {
    var input = document.getElementById("ui-theme-toggle");
    if (!input) return;
    var host = hostAfter(input, "theme");
    host.classList.add("lumen-theme-host");
    themeEntry = twin(input, host, function () {
      return h(L.ThemeToggle, {
        size: "sm",
        checked: !!input.checked,
        label: "晝主題",
        onChange: function (day) {
          if (!!input.checked === !!day) return;
          input.checked = !!day;
          fire(input, "change");
        },
      });
    });
  }

  /* ---------- the stage clock: PixelDisplay, the one big dot-matrix number on screen ---------- */
  function bridgeClock() {
    var clock = document.getElementById("np-clock");
    if (!clock) return;
    var host = hostAfter(clock, "clock");
    host.setAttribute("aria-hidden", "true");
    var text = clock.textContent;
    twin(clock, host, function () {
      text = clock.textContent;
      return h(L.PixelDisplay, { value: text, size: 56, lit: true });
    }, {
      watch: clock,
      observe: { childList: true, characterData: true, subtree: true },
      changed: function () { return clock.textContent !== text; },
    });
  }

  /* ---------- the guild picker: GlassSelect over the native select app.js fills ---------- */
  function bridgeGuild() {
    var select = document.getElementById("guild-select");
    if (!select) return;
    var label = select.closest(".server-select");
    var host = hostAfter(label || select, "guild");
    twin(select, host, function () {
      var options = Array.prototype.map.call(select.options, function (o) { return { value: o.value, label: o.textContent }; });
      return h(L.GlassSelect, {
        label: select.getAttribute("aria-label") || "Discord 伺服器",
        options: options,
        value: select.value || (options[0] && options[0].value) || undefined,
        disabled: select.disabled || options.length < 2,
        placeholder: "選擇伺服器",
        onValueChange: function (value) {
          if (value == null || value === select.value) return;
          select.value = value;
          fire(select, "change");
        },
      });
    }, {
      alsoHide: [label],
      watch: select,
      observe: { childList: true, subtree: true, attributes: true, attributeFilter: ["disabled"] },
    });
  }

  /* ---------- every other button: GlassButton ----------
     .button is a labelled action: primary is the tinted (solid ink) capsule, the rest clear glass; danger keeps its
     red text. .icon-button is a round glass button around its dot glyph. The label is the native button's own markup
     (dot glyph + text), re-read whenever app.js changes it ("儲存" → "儲存中" → "已儲存"). */
  var SKIP_SCOPE = ".lumen-host, #ui-upgrade, .queue-item, .playlist-track";
  function bridgeAction(btn) {
    if (!btn || btn.classList.contains("lumen-twin") || btn.closest(SKIP_SCOPE)) return;
    var icon = btn.classList.contains("icon-button");
    var host = hostAfter(btn, icon ? "icon" : "button");
    twin(btn, host, function () {
      var cls = btn.classList;
      var primary = cls.contains("primary"), danger = cls.contains("danger");
      return h(L.GlassButton, {
        size: icon || cls.contains("small") ? "sm" : "md",
        material: primary ? "tinted" : "clear",
        className: (primary ? "ink" : "") + (danger ? " lumen-danger" : "") + (icon ? " lumen-icon-btn" : ""),
        disabled: btn.disabled,
        "aria-label": btn.getAttribute("aria-label") || undefined,
        "aria-expanded": btn.getAttribute("aria-expanded") || undefined,
        "aria-controls": btn.getAttribute("aria-controls") || undefined,
        "aria-keyshortcuts": btn.getAttribute("aria-keyshortcuts") || undefined,
        title: btn.title || undefined,
        onClick: function () { btn.click(); },
      }, h("span", { className: "lumen-btn-label", dangerouslySetInnerHTML: { __html: btn.innerHTML } }));
    }, { observe: { attributes: true, childList: true, characterData: true, subtree: true } });
  }

  /* ---------- switches and the select-all box: Switch and Checkbox (the three.js renderer) ---------- */
  function labelFor(input) {
    var row = input.closest(".setting-row");
    var text = row && row.querySelector(".setting-copy strong");
    if (text) return text.textContent.trim();
    var wrap = input.closest("label");
    var span = wrap && wrap.querySelector("span");
    return (span && span.textContent.trim()) || input.getAttribute("aria-label") || "";
  }
  function bridgeCheck(input, kind) {
    if (!input || input.classList.contains("lumen-twin") || input.closest(SKIP_SCOPE)) return;
    var host = hostAfter(input, kind);
    var label = labelFor(input);
    twin(input, host, function () {
      var Component = kind === "check" ? L.Checkbox : L.Switch;
      return h(Component, {
        checked: !!input.checked,
        size: "sm",
        label: label,
        disabled: !!input.disabled,
        onChange: function (next) {
          if (input.disabled || !!input.checked === !!next) return;
          input.checked = !!next;
          fire(input, "input");
          fire(input, "change");
        },
      });
    }, { observe: { attributes: true, attributeFilter: ["disabled", "hidden"] } });
  }

  /* ---------- fields, dialogs and floating cards: a GlassCard behind the content ----------
     The design system has no text field; a field is its native input on a GlassCard (composition, not imitation).
     The card sits behind the content as the container's first child. The content is marked data-glass-skip so the
     card refracts the page under it, not its own text. */
  function markSkip(container, host) {
    Array.prototype.forEach.call(container.children, function (child) {
      if (child !== host && !child.hasAttribute("data-glass-skip")) child.setAttribute("data-glass-skip", "");
    });
  }
  function backdrop(container, name, cardProps, manual) {
    if (!container || container.classList.contains("lumen-backdropped") || container.closest("#ui-upgrade")) return null;
    container.classList.add("lumen-backdropped", "lumen-backdropped-" + name);
    var host = document.createElement("span");
    host.className = "lumen-host lumen-backdrop";
    host.setAttribute("aria-hidden", "true");
    container.insertBefore(host, container.firstChild);
    var entry = { el: container, host: host, subs: new Set(), changed: null };
    if (!manual) markSkip(container, host);
    if (!manual && typeof MutationObserver === "function") {
      entry.observer = new MutationObserver(function () { markSkip(container, host); });
      entry.observer.observe(container, { childList: true });
    }
    entry.root = L.render(host, h(L.GlassCard, Object.assign({ className: "lumen-backdrop-card" }, cardProps)));
    entries.push(entry);
    return entry;
  }
  // a bare input gets a wrapper to hold its card
  function fieldAround(input) {
    if (!input || input.closest(".lumen-field, .search-field, " + SKIP_SCOPE)) return;
    var wrap = document.createElement("span");
    wrap.className = "lumen-field";
    input.parentNode.insertBefore(wrap, input);
    wrap.appendChild(input);
    backdrop(wrap, "field", { className: "lumen-backdrop-card rounded-full" });
  }

  /* ---------- the other selects ---------- */
  function bridgeSelect(select, name, label) {
    if (!select || select.classList.contains("lumen-twin")) return;
    var wrapper = select.closest(".select-field, .server-select");
    var host = hostAfter(wrapper || select, name);
    twin(select, host, function () {
      var options = Array.prototype.map.call(select.options, function (o) { return { value: o.value, label: o.textContent }; });
      return h(L.GlassSelect, {
        label: label,
        options: options,
        value: select.value,
        disabled: select.disabled,
        placeholder: options[0] ? options[0].label : "",
        onValueChange: function (value) {
          if (value == null || value === select.value) return;
          select.value = value;
          fire(select, "change");
        },
      });
    }, { alsoHide: [wrapper], watch: select, observe: { childList: true, subtree: true, attributes: true, attributeFilter: ["disabled"] } });
  }

  /* ---------- the page nav: GlassTabs (a column in the sidebar, the floating tab bar on phones) ---------- */
  function bridgeNav() {
    var nav = document.getElementById("main-nav");
    if (!nav) return;
    var host = hostAfter(nav, "nav");
    var phone = window.matchMedia ? window.matchMedia("(max-width: 860px)") : { matches: false };
    // the tabs render into their own span so the phone tab bar can lay a GlassCard under them in the same host
    var tabs = document.createElement("span");
    tabs.className = "lumen-nav-tabs";
    // the card refracts the page behind the bar, not the tabs on top of it (the tabs' own lens skips them too)
    tabs.setAttribute("data-glass-skip", "");
    host.appendChild(tabs);
    var entry = twin(nav, tabs, function () {
      var items = Array.prototype.filter.call(nav.querySelectorAll(".nav-item"), function (item) {
        return !item.hidden && !item.matches('html[data-mode="public"] [data-local-only]');
      });
      var active = nav.querySelector(".nav-item.is-active");
      return h(L.GlassTabs, {
        "aria-label": nav.closest("[aria-label]") ? nav.closest("[aria-label]").getAttribute("aria-label") : "主要導覽",
        value: active ? active.dataset.page : null,
        size: "md",
        // a column in the sidebar; the phone tab bar runs across (arrow keys follow the direction)
        orientation: phone.matches ? "horizontal" : "vertical",
        className: "lumen-nav",
        onValueChange: function (page) {
          var item = nav.querySelector('.nav-item[data-page="' + page + '"]');
          if (item && !item.classList.contains("is-active")) item.click();
        },
        options: items.map(function (item) {
          return {
            value: item.dataset.page,
            "aria-label": item.title || item.textContent.trim(),
            label: h("span", { className: "lumen-nav-item", dangerouslySetInnerHTML: { __html: item.innerHTML } }),
          };
        }),
      });
    }, { observe: { attributes: true, subtree: true, attributeFilter: ["class", "hidden"] } });
    if (phone.addEventListener) phone.addEventListener("change", function () { notify(entry); });
    // the floating tab bar sits on real glass over the page; in the sidebar the tabs need none (CSS hides the card)
    backdrop(host, "tabbar", { className: "lumen-backdrop-card rounded-full" }, true);
  }

  /* the glass caches what it saw behind itself and paints it again only when something scrolls; after a page switch
     the old page stays in that picture, so once the new page has faded in, report a scroll from it: every glass inside
     it or over it (the phone tab bar and mini player) looks again */
  function refreshGlassOnPageSwitch() {
    var shell = document.getElementById("app-shell");
    if (!shell || typeof MutationObserver !== "function") return;
    var timers = [];
    function remeasure() {
      shell.querySelectorAll(".page.is-active").forEach(function (page) { page.dispatchEvent(new Event("scroll")); });
    }
    new MutationObserver(function () {
      timers.forEach(clearTimeout);
      timers = [120, 420, 900].map(function (delay) { return setTimeout(remeasure, delay); });
    }).observe(shell, { attributes: true, attributeFilter: ["data-page"] });
  }

  /* ---------- toasts: the design system's GlassToaster ---------- */
  var toasterReady = false, lastToast = null;
  function mountToaster() {
    if (toasterReady || !L.GlassToaster) return;
    var host = document.createElement("div");
    host.className = "lumen-host lumen-toaster";
    document.body.appendChild(host);
    L.render(host, h(L.GlassToaster, { side: "top", align: "center" }));
    toasterReady = true;
  }
  function toastTitle(message, meme) {
    if (!meme) return message;
    return h("span", { className: "lumen-toast-row" },
      h("img", { className: "lumen-toast-meme", src: "/assets/meme-" + meme + ".webp", alt: "", width: 28, height: 28 }), message);
  }

  /* ---------- the phone mini player: a GlassCard only while the bar floats over another page ----------
     On the desktop and the phone's home screen the bar is a plain panel; its content stays visible to the glass in it
     (the transport refracts the bar's ambient light), so the skip marks come and go with the layout. */
  function bridgeMiniPlayer() {
    var bar = document.getElementById("player-bar"), shell = document.getElementById("app-shell");
    if (!bar || !shell) return;
    var entry = backdrop(bar, "bar", { className: "lumen-backdrop-card rounded-[20px]" }, true);
    if (!entry) return;
    var phone = window.matchMedia ? window.matchMedia("(max-width: 860px)") : { matches: false };
    function apply() {
      var floating = phone.matches && shell.dataset.page !== "dashboard";
      bar.classList.toggle("is-floating-glass", floating);
      Array.prototype.forEach.call(bar.children, function (child) {
        if (child === entry.host) return;
        if (floating) child.setAttribute("data-glass-skip", ""); else child.removeAttribute("data-glass-skip");
      });
    }
    apply();
    if (phone.addEventListener) phone.addEventListener("change", apply);
    if (typeof MutationObserver === "function") new MutationObserver(apply).observe(shell, { attributes: true, attributeFilter: ["data-page"] });
  }

  /* ---------- scanning: the page now, and whatever app.js builds later ---------- */
  function scan(node) {
    if (!node || node.nodeType !== 1 || node.closest(".lumen-host, #ui-upgrade")) return;
    var all = function (selector) {
      var found = Array.prototype.slice.call(node.querySelectorAll(selector));
      if (node.matches(selector)) found.unshift(node);
      return found;
    };
    all(".button, .icon-button").forEach(function (btn) {
      if (btn.matches(BRIDGED_ELSEWHERE)) return;
      bridgeAction(btn);
    });
    all("input.switch").forEach(function (input) { bridgeCheck(input, "switch"); });
    all("#queue-select-all").forEach(function (input) { bridgeCheck(input, "check"); });
    all(".search-field").forEach(function (box) {
      if (!box.closest(SKIP_SCOPE)) backdrop(box, "field", { className: "lumen-backdrop-card rounded-full" });
    });
    all(".setting-control input[type='text'], .setting-control input[type='number'], #playlist-create-name, #queue-new-playlist-name").forEach(fieldAround);
    all(".dialog-field .select-field").forEach(function (box) { backdrop(box, "field", { className: "lumen-backdrop-card rounded-full" }); });
  }
  var BRIDGED_ELSEWHERE = "#transport-stop, #play-toggle, .transport-icon, .queue-grabber, .bar-track, .nav-item";

  function watchPage() {
    if (typeof MutationObserver !== "function") return;
    new MutationObserver(function (records) {
      var removed = false;
      records.forEach(function (record) {
        record.addedNodes.forEach(function (node) { if (node.nodeType === 1) scan(node); });
        if (record.removedNodes.length) removed = true;
      });
      if (removed) scheduleSweep();
    }).observe(document.body, { childList: true, subtree: true });
  }

  /* ---------- public API for app.js ---------- */
  window.LumenBridge = {
    sync: function (el) { notify(entryFor(el)); },
    syncTheme: function (light) {
      L.setTheme(light ? "day" : "night");
      // the sliders carry the theme's light colour
      entries.forEach(function (entry) { if (entry.el.type === "range") entry.subs.forEach(function (fn) { fn(); }); });
      notify(themeEntry);
    },
    reduceMotion: reduceMotion,
    // toast(message, { type: "info" | "error", meme }) and pending(message) → dismiss()
    // one message at a time: stacked in one spot, clear glass shows the older line through the newer one
    toast: function (message, options) {
      options = options || {};
      mountToaster();
      var kind = options.type === "error" ? "error" : "info";
      if (lastToast != null) L.toast.dismiss(lastToast);
      lastToast = L.toast[kind](toastTitle(message, options.meme), { duration: options.duration || 3600 });
      return lastToast;
    },
    pending: function (message) {
      mountToaster();
      var id = L.toast.loading(message);
      return function () { L.toast.dismiss(id); };
    },
  };

  function start() {
    if (start.done) return;
    start.done = true;
    L.enable();
    root.classList.add("lumen-bridge");
    try {
      bridgeTransport();
      bridgeRanges();
      bridgeTheme();
      bridgeClock();
      bridgeGuild();
      bridgeNav();
      bridgeSelect(document.getElementById("log-level"), "log-level", "日誌等級");
      document.querySelectorAll(".playlist-dialog, .reconnect-card, .offline-banner").forEach(function (box) { backdrop(box, "card"); });
      bridgeMiniPlayer();
      refreshGlassOnPageSwitch();
      scan(document.body);
      watchPage();
      mountToaster();
    } catch (error) {
      // a broken mount must never take the controls away: show the native twins again
      root.classList.remove("lumen-bridge");
      console.error("Lumen bridge failed", error);
    }
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
