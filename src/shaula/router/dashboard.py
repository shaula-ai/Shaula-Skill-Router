"""The page at /dashboard. It holds no data: it asks for an admin key, keeps it in this browser
tab only (sessionStorage), and reads /v1/stats with it. Every value is put in the page as text,
never as HTML, because skill names come from the catalog and from clients."""

PAGE = """<!DOCTYPE html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<title>Shaula usage</title>
<style>
  :root { color-scheme: light dark; --line: #8884; --muted: #888; }
  body { font: 14px/1.5 system-ui, sans-serif; margin: 0 auto; max-width: 1100px; padding: 16px; }
  h1 { font-size: 20px; margin: 0 0 12px; } h2 { font-size: 16px; margin: 24px 0 8px; }
  form, .row { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
  input, select, button { font: inherit; padding: 4px 8px; }
  input[type=password] { min-width: 320px; }
  .tiles { display: grid; grid-template-columns: repeat(auto-fill, minmax(170px, 1fr)); gap: 8px; }
  .tile { border: 1px solid var(--line); border-radius: 8px; padding: 8px 12px; }
  .tile b { display: block; font-size: 22px; } .tile span { color: var(--muted); font-size: 12px; }
  table { border-collapse: collapse; width: 100%; } td, th { border-bottom: 1px solid var(--line);
  padding: 3px 6px; text-align: left; } td.n, th.n { text-align: right; font-variant-numeric: tabular-nums; }
  .cols { display: grid; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); gap: 16px; }
  .bar { height: 10px; background: #4a7bd0; border-radius: 2px; }
  #error { color: #c33; } .muted { color: var(--muted); }
</style>
</head>
<body>
<h1>Shaula 使用狀況</h1>
<form id="login">
  <input id="key" type="password" placeholder="admin key" autocomplete="off">
  <select id="days"><option>7</option><option selected>30</option><option>90</option><option>180</option></select>
  <button>讀取</button> <button type="button" id="forget">清除金鑰</button>
  <span id="error"></span>
</form>
<div id="out"></div>
<script>
const $ = id => document.getElementById(id);
function el(tag, text, cls) { const e = document.createElement(tag); if (text !== undefined) e.textContent = text;
  if (cls) e.className = cls; return e; }
function fmt(v) { return v === null || v === undefined ? "-" : String(v); }
function pct(a, b) { return b ? (100 * a / b).toFixed(1) + "%" : "-"; }
function tile(label, value, note) { const t = el("div", undefined, "tile"); t.append(el("span", label), el("b", fmt(value)));
  if (note) t.append(el("span", note)); return t; }
function table(heads, rows) { const t = el("table"), h = el("tr");
  heads.forEach((x, i) => h.append(el("th", x, i ? "n" : ""))); t.append(h);
  if (!rows.length) { const r = el("tr"), c = el("td", "沒有資料", "muted"); c.colSpan = heads.length; r.append(c); t.append(r); }
  rows.forEach(row => { const r = el("tr"); row.forEach((x, i) => r.append(el("td", fmt(x), i ? "n" : ""))); t.append(r); });
  return t; }
function section(title, ...nodes) { const s = el("section"); s.append(el("h2", title), ...nodes); return s; }
function bars(entries) { const max = Math.max(1, ...entries.map(e => e[1])), t = el("table");
  entries.forEach(([label, n]) => { const r = el("tr"), b = el("div", undefined, "bar");
    b.style.width = (100 * n / max) + "%"; const c = el("td"); c.style.width = "60%"; c.append(b);
    r.append(el("td", label), el("td", fmt(n), "n"), c); t.append(r); }); return t; }
function sum(o) { return Object.values(o || {}).reduce((a, b) => a + b, 0); }

function render(s) {
  const out = $("out"); out.replaceChildren();
  const h = s.hosted || {}, r = s.reports || {}, searches = s.searches || {};
  const hostedSearches = sum(searches), noResult = searches["no result"] || 0;
  const rDays = r.daily || {}, rSearch = Object.values(rDays).reduce((a, d) => a + (d.search || 0), 0);
  const rEmpty = Object.values(rDays).reduce((a, d) => a + (d["no result"] || 0), 0);
  const rGet = Object.values(rDays).reduce((a, d) => a + (d.get || 0), 0);
  out.append(el("p", "自 " + s.since + " 起（UTC）", "muted"));
  const tiles = el("div", undefined, "tiles");
  tiles.append(tile("線上搜尋", hostedSearches, "無結果 " + pct(noResult, hostedSearches)),
    tile("線上呼叫", s.calls, "使用中的金鑰 " + fmt(s.active_keys)),
    tile("線上搜尋 中位數 ms", (h.search_ms || {}).median, "p95 " + fmt((h.search_ms || {}).p95)),
    tile("本機回報：搜尋", rSearch, "無結果 " + pct(rEmpty, rSearch)),
    tile("本機回報：開啟", rGet, "開啟率 " + pct(rGet, rSearch)),
    tile("本機搜尋 中位數 ms", ((r.ms || {}).search || {}).median, "p95 " + fmt(((r.ms || {}).search || {}).p95)));
  out.append(tiles);

  const days = [...new Set([...Object.keys(h.daily || {}), ...Object.keys(rDays)])].sort();
  out.append(section("每天", table(["日期", "線上有結果", "線上無結果", "本機搜尋", "本機無結果", "本機開啟"],
    days.map(d => { const a = (h.daily || {})[d] || {}, b = rDays[d] || {};
      return [d, a["with results"] || 0, a["no result"] || 0, b.search || 0, b["no result"] || 0, b.get || 0]; }))));

  const cols = el("div", undefined, "cols");
  cols.append(section("本機回報：最常出現在結果的 skill", table(["skill", "次數"], r.shown || [])),
    section("本機回報：最常被開啟的 skill", table(["skill", "次數", "平均名次"], r.opened || [])),
    section("線上：最常被開啟的 skill", table(["skill", "次數", "平均名次"], h.opened || [])),
    section("本機回報：開啟的 skill 在第幾名", bars(Object.entries(r.rank || {}))),
    section("線上：回應時間", bars(Object.entries(s.search_ms || {}))),
    section("線上：結果的類別", bars(Object.entries(s.shown || {}).slice(0, 20))),
    section("線上：語言", bars(Object.entries(s.language || {}))),
    section("本機回報：版本", bars(Object.entries(r.versions || {}))),
    section("A/B 分組（offered：被告知有線上搜尋；control：沒被告知）",
      table(["組別", "搜尋", "無結果", "開啟", "開啟率"], Object.entries(r.groups || {}).map(([g, v]) =>
        [g, v.search || 0, pct(v["no result"] || 0, v.search || 0), v.get || 0, pct(v.get || 0, v.search || 0)]))),
    section("本機回報：開啟耗時 ms", table(["", "值"], [["次數", ((r.ms || {}).get || {}).n],
      ["中位數", ((r.ms || {}).get || {}).median], ["p95", ((r.ms || {}).get || {}).p95]])));
  out.append(cols);
}

async function load() {
  const key = sessionStorage.getItem("shaula-admin-key");
  if (!key) return;
  $("error").textContent = "";
  try {
    const reply = await fetch("/v1/stats?days=" + encodeURIComponent($("days").value),
                              {headers: {Authorization: "Bearer " + key}, cache: "no-store"});
    const body = await reply.json();
    if (!reply.ok) throw new Error(body.error || reply.status);
    render(body);
  } catch (e) { $("error").textContent = "讀不到：" + e.message; }
}
$("login").addEventListener("submit", e => { e.preventDefault();
  if ($("key").value.trim()) sessionStorage.setItem("shaula-admin-key", $("key").value.trim());
  $("key").value = ""; load(); });
$("forget").addEventListener("click", () => { sessionStorage.removeItem("shaula-admin-key"); $("out").replaceChildren(); });
load();
</script>
</body>
</html>
"""
