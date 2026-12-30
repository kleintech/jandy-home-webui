/* Temperature history: recorded pool, hot tub and air temperatures behind a disclosure,
   closed by default. app.js shows or hides the whole thing (state.history and Settings →
   Main page); nothing is fetched until it is opened. Times are in the viewer's time zone. */
(function () {
  "use strict";

  var root = document.getElementById("history");
  if (!root) return;
  var host = document.getElementById("hist-chart");
  var legend = document.getElementById("hist-legend");
  var tableBox = document.getElementById("hist-table");
  var msg = document.getElementById("hist-msg");
  var buttons = Array.prototype.slice.call(root.querySelectorAll("[data-range]"));

  var SVGNS = "http://www.w3.org/2000/svg";
  var REFRESH_MS = 5 * 60 * 1000;
  var RETRY_MS = 25 * 1000;   // after a failure (checked every 30 s)
  var KINDS = ["pool", "spa", "air"];
  function note() {
    return "Water temperatures are recorded only while water is moving past the sensor. " +
      "Each point is the average of the " + (range === "day" ? "10 minutes" : "hour") + " before it.";
  }

  var range = "day";
  var data = null;       // last good answer for `range`
  var nextFetch = 0;
  var cursorT = null;    // the time the crosshair is on, kept across a redraw
  var seq = 0;           // drops an answer that a later request has overtaken
  var lastWidth = 0;

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }
  function svg(tag, attrs, text) {
    var n = document.createElementNS(SVGNS, tag);
    for (var k in attrs) n.setAttribute(k, attrs[k]);
    if (text != null) n.textContent = text;
    return n;
  }
  function deg(v) { return Math.round(v) + "°"; }
  function name(kind) {
    return kind === "pool" ? "Pool" : kind === "air" ? "Air" : (window.PoolApp ? window.PoolApp.spaName() : "Hot Tub");
  }
  function when(t, opts) { return new Date(t * 1000).toLocaleString([], opts); }
  function stamp(t) { return when(t, { weekday: "short", hour: "numeric", minute: "2-digit" }); }

  // ------------------------------------------------------------------ data

  // One row per step, so the crosshair, the table and the gaps all use the same grid.
  function toRows(d) {
    var by = {};
    KINDS.forEach(function (k) {
      by[k] = {};
      (d.series[k] || []).forEach(function (p) { by[k][p[0]] = p[1]; });
    });
    var rows = [];
    for (var t = d.start; t <= d.end; t += d.step) {
      var r = { t: t };
      KINDS.forEach(function (k) { r[k] = by[k][t] == null ? null : by[k][t]; });
      rows.push(r);
    }
    return rows;
  }

  function load() {
    var mine = ++seq;
    nextFetch = Date.now() + REFRESH_MS;
    host.classList.add("loading");
    if (!data && !msg.textContent) msg.textContent = "Loading…";   // not over an error, on every retry
    fetch("/api/history?range=" + range, { cache: "no-store" })
      .then(function (r) {
        if (!r.ok) throw new Error("HTTP " + r.status);
        return r.json();
      })
      .then(function (d) {
        if (mine !== seq) return;
        data = { rows: toRows(d), start: d.start, end: d.end, step: d.step };
        data.kinds = KINDS.filter(function (k) { return data.rows.some(function (r) { return r[k] != null; }); });
        render();
      })
      .catch(function () {
        if (mine !== seq) return;
        nextFetch = Date.now() + RETRY_MS;
        // Keep an older graph (its time axis shows how old), but say so.
        msg.textContent = data ? "Couldn't update the history." : "The history isn't available right now.";
      })
      .then(function () { if (mine === seq) host.classList.remove("loading"); });
  }

  // ------------------------------------------------------------------ render

  function clear() {
    cursorT = null;
    host.onpointermove = host.onpointerdown = host.onpointerleave = host.onblur = host.onkeydown = null;
    host.textContent = legend.textContent = tableBox.textContent = "";
    host.removeAttribute("tabindex");
    host.removeAttribute("role");
    host.removeAttribute("aria-label");
  }

  function render() {
    if (!data.kinds.length) {
      clear();
      msg.textContent = "No temperatures were recorded in this time.";
      return;
    }
    // A refresh leaves the chart's own attributes alone, so it keeps the keyboard focus.
    legend.textContent = tableBox.textContent = "";
    msg.textContent = note();
    data.kinds.forEach(function (k) {
      var li = el("li");
      li.appendChild(el("span", "hist-key " + k));
      li.appendChild(document.createTextNode(name(k)));
      legend.appendChild(li);
    });
    table();
    draw();
  }

  function summary() {
    return data.kinds.map(function (k) {
      var rs = data.rows.filter(function (r) { return r[k] != null; });
      var vs = rs.map(function (r) { return r[k]; });
      return name(k) + " from " + deg(Math.min.apply(null, vs)) + " to " + deg(Math.max.apply(null, vs)) +
        ", latest reading " + deg(vs[vs.length - 1]) + " at " + stamp(rs[rs.length - 1].t) + ".";
    }).join(" ");
  }

  // For screen readers: every sixth point (hourly, or every six hours).
  function table() {
    var t = el("table");
    t.appendChild(el("caption", null, (range === "day" ? "Last 24 hours. " : "Last 7 days. ") + summary()));
    var head = el("tr");
    ["Time"].concat(data.kinds.map(name)).forEach(function (h) { head.appendChild(el("th", null, h)); });
    t.appendChild(head);
    data.rows.forEach(function (r, i) {
      if (i % 6) return;
      var tr = el("tr");
      tr.appendChild(el("td", null, stamp(r.t)));
      data.kinds.forEach(function (k) { tr.appendChild(el("td", null, r[k] == null ? "no reading" : deg(r[k]))); });
      t.appendChild(tr);
    });
    tableBox.appendChild(t);
  }

  // Up to six gridlines a round step apart, never less than 2 degrees.
  function scale(lo, hi) {
    var steps = [2, 5, 10, 20, 50, 100], s, a, b;
    for (var i = 0; i < steps.length; i++) {
      s = steps[i];
      a = Math.floor((lo - 0.5) / s) * s;
      b = Math.ceil((hi + 0.5) / s) * s;
      if ((b - a) / s <= 5) break;
    }
    return { lo: a, hi: b, step: s };
  }

  // Local 6-hour marks for a day, midnights for a week.
  function ticks() {
    var d = new Date(data.start * 1000), out = [];
    d.setMinutes(0, 0, 0);
    if (range === "week") d.setHours(0); else d.setHours(Math.floor(d.getHours() / 6) * 6);
    for (; d.getTime() / 1000 <= data.end; ) {
      var t = d.getTime() / 1000;
      if (t >= data.start) out.push(t);
      if (range === "week") d.setDate(d.getDate() + 1); else d.setHours(d.getHours() + 6);
    }
    return out;
  }

  function draw() {
    host.textContent = "";
    var W = Math.max(240, Math.round(host.clientWidth || 320));
    lastWidth = W;
    var rows = data.rows;
    var x0 = 34, x1 = W - 10, top = 12, base = 162, H = base + 22;
    var vals = [];
    rows.forEach(function (r) { data.kinds.forEach(function (k) { if (r[k] != null) vals.push(r[k]); }); });
    var sc = scale(Math.min.apply(null, vals), Math.max.apply(null, vals));
    function X(t) { return x0 + (t - data.start) / (data.end - data.start) * (x1 - x0); }
    function Y(v) { return base - (v - sc.lo) / (sc.hi - sc.lo) * (base - top); }

    var s = svg("svg", { viewBox: "0 0 " + W + " " + H, width: W, height: H, "aria-hidden": "true" });
    for (var v = sc.lo; v <= sc.hi; v += sc.step) {
      var y = Math.round(Y(v)) + .5;
      s.appendChild(svg("line", { "class": v === sc.lo ? "base" : "grid", x1: x0, x2: x1, y1: y, y2: y }));
      s.appendChild(svg("text", { "class": "axis", x: x0 - 5, y: y + 4, "text-anchor": "end" }, v + "°"));
    }
    ticks().forEach(function (t) {
      var x = X(t);
      s.appendChild(svg("line", { "class": "base", x1: Math.round(x) + .5, x2: Math.round(x) + .5, y1: base, y2: base + 4 }));
      // A day's name goes under its middle, not under its midnight.
      var lx = range === "week" ? X(t + 43200) : x;
      if (lx < x0 + 12 || lx > x1 - 12) return;
      s.appendChild(svg("text", { "class": "axis", x: lx, y: base + 17, "text-anchor": "middle" },
        when(t, range === "week" ? { weekday: "short" } : { hour: "numeric" })));
    });

    // Air first, so the water lines sit on top. A missing reading breaks the line, and one
    // with no neighbours gets a dot, or it wouldn't show at all.
    data.kinds.slice().reverse().forEach(function (k) {
      var path = "";
      rows.forEach(function (r, i) {
        if (r[k] == null) return;
        var before = i > 0 && rows[i - 1][k] != null, after = i < rows.length - 1 && rows[i + 1][k] != null;
        path += (before ? "L" : "M") + X(r.t).toFixed(1) + " " + Y(r[k]).toFixed(1);
        if (!before && !after) s.appendChild(svg("circle", { "class": "dot solo " + k, cx: X(r.t), cy: Y(r[k]), r: 2 }));
      });
      s.appendChild(svg("path", { "class": "line " + k, d: path }));
    });

    // Crosshair: the values at one time, by pointer or arrow keys.
    var cross = svg("g", { visibility: "hidden" });
    var vline = svg("line", { "class": "cross", y1: top, y2: base });
    cross.appendChild(vline);
    var dots = {};
    data.kinds.forEach(function (k) { cross.appendChild(dots[k] = svg("circle", { "class": "dot " + k, r: 4 })); });
    s.appendChild(cross);
    host.appendChild(s);
    var tip = el("div", "hist-tip");
    tip.hidden = true;
    host.appendChild(tip);
    tip.setAttribute("role", "status");

    var cur = -1;
    function show(i) {
      if (i === cur) return;
      cur = i;
      var r = rows[i], x = X(r.t);
      cursorT = r.t;
      vline.setAttribute("x1", Math.round(x) + .5); vline.setAttribute("x2", Math.round(x) + .5);
      tip.textContent = "";
      tip.appendChild(el("div", "t", stamp(r.t)));
      data.kinds.forEach(function (k) {
        dots[k].setAttribute("visibility", r[k] == null ? "hidden" : "inherit");
        if (r[k] != null) { dots[k].setAttribute("cx", x); dots[k].setAttribute("cy", Y(r[k])); }
        var row = el("div", "row");
        row.appendChild(el("span", "hist-key " + k));
        row.appendChild(el("b", null, r[k] == null ? "–" : deg(r[k])));
        row.appendChild(el("span", null, name(k)));
        tip.appendChild(row);
      });
      cross.setAttribute("visibility", "visible");
      tip.hidden = false;
      var left = x + 12;
      if (left + tip.offsetWidth > W) left = x - 12 - tip.offsetWidth;
      tip.style.left = Math.max(0, left) + "px";
    }
    function hide() { cur = -1; cursorT = null; cross.setAttribute("visibility", "hidden"); tip.hidden = true; }
    function at(e) {
      var rect = s.getBoundingClientRect();
      var f = ((e.clientX - rect.left) * (W / rect.width) - x0) / (x1 - x0);
      show(Math.max(0, Math.min(rows.length - 1, Math.round(f * (rows.length - 1)))));
    }
    host.onpointermove = host.onpointerdown = at;
    host.onpointerleave = host.onblur = hide;
    host.tabIndex = 0;
    host.setAttribute("role", "group");
    host.setAttribute("aria-label", "Temperature graph. Use left and right arrow keys to read values.");
    host.onkeydown = function (e) {
      if (e.key === "ArrowRight" || e.key === "ArrowLeft") {
        e.preventDefault();
        var from = cur < 0 ? rows.length : cur;     // starts at the latest
        show(Math.max(0, Math.min(rows.length - 1, from + (e.key === "ArrowRight" ? 1 : -1))));
      } else if (e.key === "Escape") hide();
    };
    if (cursorT != null) show(Math.max(0, Math.min(rows.length - 1, Math.round((cursorT - data.start) / data.step))));
  }

  // ------------------------------------------------------------------ events

  buttons.forEach(function (b) {
    b.addEventListener("click", function () {
      if (b.dataset.range === range) return;
      range = b.dataset.range;
      buttons.forEach(function (o) { o.setAttribute("aria-pressed", String(o === b)); });
      data = null;
      clear();
      msg.textContent = "";
      load();
    });
  });

  function showing() { return root.open && !root.hidden && document.visibilityState === "visible"; }
  function refresh() { if (showing() && Date.now() >= nextFetch) load(); }

  root.addEventListener("toggle", function () {
    if (!root.open) { cursorT = null; return; }
    if (data && Date.now() < nextFetch) redraw(); else load();
  });
  // The page may have been resized while this was closed.
  function redraw() { if (data.kinds.length) draw(); }

  setInterval(refresh, 30 * 1000);
  document.addEventListener("visibilitychange", refresh);

  var resizeTimer = null;
  window.addEventListener("resize", function () {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(function () {
      if (showing() && data && data.kinds.length && Math.abs(host.clientWidth - lastWidth) > 2) draw();
    }, 150);
  });
})();
