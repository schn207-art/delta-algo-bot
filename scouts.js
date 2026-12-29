"use strict";
// The Live trades page: every open and closed paper trade of the high-risk scouts, with live PnL and analysis
const sc = { quotes: {}, closed: [], idea: "all", coin: "all", side: "all", sort: "new", group: "s", days: 3, picked: null, loaded: "", token: 0, last: 0 };
const SCOUT_ROWS = 100, SCOUT_POLL_MS = 15000, MIN_HOURS = 30;
const scoutState = () => state.positions.find(p => p.market === "scout");
const scoutOpen = () => JSON.parse(scoutState()?.open || "[]");
const scoutIdea = k => state.cfg.scout.strategies[k] || k;
const scoutExit = k => state.cfg.scout.exit_rules[k]?.name.split(":")[0] || k;
const scoutId = t => [t.s, t.x, t.c, t.t].join("|");
const scoutPrice = v => !isNum(v) ? "–" : num(v, v >= 1000 ? 1 : v >= 100 ? 2 : v >= 1 ? 4 : 6);
const heldFor = min => min < 60 ? Math.round(min) + " min" : min < 2880 ? num(min / 60, 1) + " h" : num(min / 1440, 1) + " days";
const wanted = t => (sc.idea === "all" || t.s === sc.idea) && (sc.coin === "all" || t.c === sc.coin) && (sc.side === "all" || String(t.d) === sc.side);

// What an open trade would make if closed now, before funding
function scoutNow(t) {
  const q = sc.quotes[t.c], out = t.d > 0 ? q?.bid : q?.ask;
  if (!isNum(out)) return {};
  const move = t.d * (out / t.e - 1) * 100, pnl = move - futuresFee() * (1 + out / t.e), margin = Math.max(pnl * t.l, -100 - futuresFee() * t.l);
  const due = move >= t.tp ? "Target reached" : t.d * (out - t.q) <= 0 ? "Liquidation reached" : move <= t.sl ? "Stop reached" : "";
  return { price: q.mark, margin, usd: margin / 100 * state.cfg.scout.margin_usd, due };
}

async function loadScoutQuotes(force) {
  if (!force && Date.now() - sc.last < SCOUT_POLL_MS) return;
  sc.last = Date.now();
  const all = await delta("tickers?contract_types=perpetual_futures");
  for (const t of all) if (state.cfg?.scout?.symbols[t.symbol]) sc.quotes[t.symbol] = { mark: val(t.mark_price), bid: val(t.quotes?.best_bid), ask: val(t.quotes?.best_ask) };
  if (state.cfg && scoutState()) { scoutTiles(); scoutOpenTable(); }
}

// Finished trades are saved in one file per UTC day
async function loadScoutClosed() {
  const now = scoutState(); if (!now) return;
  const key = now.at_utc + sc.days; if (key === sc.loaded) return;
  const names = [];
  for (let d = Date.parse(now.at_utc.slice(0, 10)), n = 0; n < sc.days && d >= Date.parse(now.started_utc.slice(0, 10)); n++, d -= 864e5) names.push(new Date(d).toISOString().slice(0, 10));
  const files = await Promise.all(names.map(n => get("scout_trades/" + n + ".jsonl").catch(() => "")));
  sc.closed = files.join("\n").split("\n").flatMap(l => { try { return l.trim() ? [JSON.parse(l)] : []; } catch { return []; } }).sort((a, b) => a.ts_utc < b.ts_utc ? 1 : -1);
  sc.loaded = key;
}

const scTile = (l, v, s, c = "") => el("div", {}, el("span", { class: "sub" }, l), el("b", { class: c }, v), el("span", { class: "sub" }, s));
const tone = v => !isNum(v) || !v ? "" : v > 0 ? "ok" : "no";
const coloured = (v, text) => el("span", { class: tone(v) }, text);

function scoutTiles() {
  const now = scoutState(), open = scoutOpen(), live_ = open.map(t => scoutNow(t).usd).filter(isNum), float = live_.reduce((a, b) => a + b, 0);
  const cells = Object.values(now.totals).flatMap(x => Object.values(x)), add = f => cells.reduce((a, r) => a + r[f], 0), n = add("n"), won = add("won"), money = add("usd");
  const hours = (Date.parse(now.at_utc) - Date.parse(now.started_utc)) / 36e5;
  $("scout-tiles").replaceChildren(
    scTile("Open now", num(open.length, 0), live_.length ? usd(float) + " if closed now" : "loading live prices", ""),
    scTile("Closed trades", num(n, 0), hours >= 1 ? "about " + num(n / hours * 24, 0) + " a day" : "started " + time(now.started_utc)),
    scTile("Win rate", n ? pct(won / n * 100, 0) : "–", num(won, 0) + " won, " + num(n - won, 0) + " lost"),
    scTile("Closed PnL", n ? usd(money) : "–", "paper dollars, after all costs", tone(money)));
}

function scoutOpenTable() {
  const rows = scoutOpen().filter(wanted).map(t => ({ ...t, ...scoutNow(t) }));
  const by = { new: (a, b) => b.t - a.t, best: (a, b) => (b.margin ?? -1e9) - (a.margin ?? -1e9), worst: (a, b) => (a.margin ?? 1e9) - (b.margin ?? 1e9) };
  rows.sort(by[sc.sort]);
  const box = $("scout-open"), left = box.querySelector(".scroll")?.scrollLeft || 0;
  box.replaceChildren(table([["Opened", t => time(t.t * 1000)], ["Idea", t => scoutIdea(t.s)], ["Exit rule", t => scoutExit(t.x)], ["Coin", t => t.c], ["Side", t => t.d > 0 ? "Long" : "Short"],
    ["Entry", t => scoutPrice(t.e), 1], ["Price now", t => scoutPrice(t.price), 1], ["PnL on margin", t => coloured(t.margin, signed(t.margin)), 1], ["PnL (USD)", t => coloured(t.usd, usd(t.usd)), 1],
    ["Target", t => scoutPrice(t.e * (1 + t.d * t.tp / 100)), 1], ["Stop", t => scoutPrice(t.e * (1 + t.d * t.sl / 100)), 1], ["Held", t => heldFor(Date.now() / 60000 - t.t / 60), 1], ["Status", t => t.due || "Running"], ["", scoutButton]],
    rows.slice(0, SCOUT_ROWS), "No open trades match these filters."));
  const s = box.querySelector(".scroll"); if (s) s.scrollLeft = left;
  $("scout-open-note").textContent = `${rows.length > SCOUT_ROWS ? "Showing " + SCOUT_ROWS + " of " : ""}${num(rows.length, 0)} open trades. Prices refresh every 15 seconds. When a target or stop is reached, the trade is recorded as closed at the bot's next run.`;
}

function scoutButton(t) {
  const b = el("button", { type: "button", class: "small", "aria-label": `Show ${scoutIdea(t.s)} on ${t.c} on the chart` }, "Chart");
  b.onclick = () => { sc.picked = t; scoutChart().catch(() => {}); $("scout-chart-card").scrollIntoView({ block: "start" }); };
  return b;
}

/* ---- Chart of one trade ---- */
let scChart = null, scSeries = null, scMarks = null, scLines = [];
function themeScoutChart() {
  if (!scChart) return;
  const grid = { color: css("--grid") };
  scChart.applyOptions({ layout: { background: { color: css("--surface") }, textColor: css("--ink2") }, grid: { vertLines: grid, horzLines: grid } });
  scSeries.applyOptions({ upColor: css("--good"), downColor: css("--bad"), wickUpColor: css("--good"), wickDownColor: css("--bad"), borderVisible: false });
}
async function scoutChart() {
  const t = sc.picked, token = ++sc.token; if (!t) return;
  $("scout-chart-card").hidden = false;
  if (!scChart) {
    scChart = LC.createChart($("scout-chart"), { autoSize: true, localization: { locale: "en-IN", timeFormatter: CHART_TIME }, timeScale: { timeVisible: true, rightOffset: 4, tickMarkFormatter: CHART_TICK } });
    scSeries = scChart.addSeries(LC.CandlestickSeries, { autoscaleInfoProvider: base => {
      const r = base(), v = sc.levels || []; if (!r) return r;
      return { ...r, priceRange: { minValue: Math.min(r.priceRange.minValue, ...v), maxValue: Math.max(r.priceRange.maxValue, ...v) } }; } });
    scMarks = LC.createSeriesMarkers(scSeries, []);
    // The chart gets its real width only after its card becomes visible
    scChart.timeScale().subscribeSizeChange(() => scChart.timeScale().fitContent());
    themeScoutChart();
  }
  const ended = t.ts_utc ? Date.parse(t.ts_utc) / 1000 : null, step = ((ended || Date.now() / 1000) - t.t) > 36 * 3600 ? 3600 : 300, name = step === 300 ? "5m" : "1h";
  const from = t.t - 36 * step, to = Math.min(ended ? ended + 24 * step : Infinity, Math.floor(Date.now() / 1000));
  $("scout-chart-title").textContent = `${t.c} ${t.d > 0 ? "long" : "short"}: ${scoutIdea(t.s)}, ${scoutExit(t.x).toLowerCase()} exit`;
  const rule = state.cfg.scout.exit_rules[t.x] || {}, tp = t.tp ?? rule.tp_pct, sl = t.sl ?? rule.sl_pct, f = t.f || {};
  const target = t.e * (1 + t.d * tp / 100), stop = t.e * (1 + t.d * sl / 100), now = ended ? {} : scoutNow(t);
  const tile = (l, v, s) => el("div", { class: "gate" }, el("span", { class: "sub" }, l), el("b", {}, v), el("span", { class: "sub" }, s));
  $("scout-chart-stats").replaceChildren(
    ended ? tile("Result", signed(t.g) + " of margin", `${EXITS[t.r] || t.r}, ${usd(t.u)}`) : tile("PnL now", signed(now.margin) + " of margin", usd(now.usd)),
    tile("Entry", scoutPrice(t.e), time(t.t * 1000)), tile("Target", scoutPrice(target), signed(tp) + " of price"), tile("Stop", scoutPrice(stop), signed(sl) + " of price"),
    tile("At entry", `RSI ${f.rsi ?? "–"}, ${f.trend > 0 ? "up" : "down"} trend`, `volatility ${pct(f.atr)}, volume ${num(f.vol, 1)}x normal`));
  const bars = (await delta(`history/candles?resolution=${name}&symbol=${t.c}&start=${from}&end=${to}`)).map(b => ({ time: b.time, open: +b.open, high: +b.high, low: +b.low, close: +b.close })).sort((a, b) => a.time - b.time);
  if (token !== sc.token) return;
  const digits = t.e >= 1000 ? 1 : t.e >= 100 ? 2 : t.e >= 1 ? 4 : 6;
  sc.levels = [target, stop, t.e];
  scSeries.applyOptions({ priceFormat: { type: "price", precision: digits, minMove: 10 ** -digits } });
  scSeries.setData(bars);
  scLines.forEach(l => scSeries.removePriceLine(l));
  scLines = [[t.e, "Entry", "--series"], [target, "Target", "--good"], [stop, "Stop", "--bad"]].map(([price, title, c]) => scSeries.createPriceLine({ price, title, color: css(c), lineWidth: 2, lineStyle: title === "Entry" ? LC.LineStyle.Solid : LC.LineStyle.Dashed }));
  // A trade opens at a candle's close, so its mark belongs on the candle that ended then
  const at = x => bars.filter(b => b.time < x).at(-1)?.time, marks = [];
  if (at(t.t)) marks.push({ time: at(t.t), position: t.d > 0 ? "belowBar" : "aboveBar", shape: t.d > 0 ? "arrowUp" : "arrowDown", color: css("--series"), text: t.d > 0 ? "Long" : "Short" });
  if (ended && at(ended)) marks.push({ time: at(ended), position: t.d > 0 ? "aboveBar" : "belowBar", shape: t.d > 0 ? "arrowDown" : "arrowUp", color: css("--ink2"), text: EXITS[t.r] || t.r });
  scMarks.setMarkers(marks);
  scChart.timeScale().fitContent();
}

/* ---- Analysis ---- */
const band = (v, cuts, names) => !isNum(v) ? "Unknown" : names[cuts.filter(c => v >= c).length];
const GROUPS = {
  s: ["Idea", t => scoutIdea(t.s)], x: ["Exit rule", t => scoutExit(t.x)], c: ["Coin", t => t.c], d: ["Side", t => t.d > 0 ? "Long" : "Short"],
  trend: ["With or against the trend", t => t.d === t.f?.trend ? "With the trend" : "Against the trend"],
  atr: ["Volatility at entry", t => band(t.f?.atrx, [0.8, 1.2, 2], ["Quiet (under 0.8x normal)", "Normal (0.8x to 1.2x)", "Busy (1.2x to 2x)", "Wild (over 2x)"])],
  vol: ["Volume at entry", t => band(t.f?.vol, [0.5, 1.5, 4], ["Low (under 0.5x normal)", "Normal (0.5x to 1.5x)", "High (1.5x to 4x)", "Burst (over 4x)"])],
  hour: ["Time of day (IST)", t => { const h = Math.floor(((t.t / 3600 + 5.5) % 24) / 4) * 4, p = x => String(x).padStart(2, "0") + ":00"; return p(h) + " to " + p(h + 4); }],
  btc: ["Bitcoin's last hour", t => band(t.f?.btc1, [-0.3, 0.3], ["Falling", "Flat", "Rising"])],
  news: ["News at entry", t => band(t.f?.news, [-0.15, 0.15], ["Bad", "Neutral", "Good"])],
  held: ["Time held", t => band(t.m, [15, 60, 240, 1440], ["Under 15 min", "15 to 60 min", "1 to 4 h", "4 to 24 h", "Over a day"])],
};
// Trades opened in the same hour mostly ride the same market move, so the range counts hours, not trades
function scoutStats(rows) {
  const n = rows.length, avg = mean(rows.map(r => r.g)), hours = new Map();
  for (const r of rows) { const h = Math.floor(r.t / 3600); hours.set(h, (hours.get(h) || 0) + r.g - avg); }
  const k = hours.size, se = k > 1 ? Math.sqrt([...hours.values()].reduce((a, v) => a + v * v, 0) * k / (k - 1)) / n : null;
  return { n, hours: k, win: n ? rows.filter(r => r.g > 0).length / n * 100 : null, avg, low: se == null ? null : avg - 1.96 * se, high: se == null ? null : avg + 1.96 * se, usd: rows.reduce((a, r) => a + r.u, 0) };
}
const scoutVerdict = s => s.hours < MIN_HOURS ? "Too early" : s.low > 0 ? "Promising, retest" : s.high < 0 ? "Losing" : "Not proven";

function scoutAnalysis() {
  const rows = sc.closed.filter(wanted), [label_, of] = GROUPS[sc.group], groups = new Map(), dice = mean(sc.closed.filter(t => t.s === "random").map(t => t.g));
  for (const t of rows) { const k = of(t); groups.has(k) ? groups.get(k).push(t) : groups.set(k, [t]); }
  const list = [...groups].map(([k, r]) => ({ k, ...scoutStats(r) })).sort((a, b) => ["atr", "vol", "hour", "btc", "news", "held"].includes(sc.group) ? 0 : b.avg - a.avg);
  if (sc.group === "hour") list.sort((a, b) => a.k < b.k ? -1 : 1);
  else if (["atr", "vol", "btc", "news", "held"].includes(sc.group)) { const order = { atr: ["Quiet", "Normal", "Busy", "Wild"], vol: ["Low", "Normal", "High", "Burst"], btc: ["Falling", "Flat", "Rising"], news: ["Bad", "Neutral", "Good"], held: ["Under", "15", "1 to", "4 to", "Over"] }[sc.group], at = k => { const i = order.findIndex(o => k.startsWith(o)); return i < 0 ? 99 : i; }; list.sort((a, b) => at(a.k) - at(b.k)); }
  $("scout-analysis").replaceChildren(table([[label_, r => r.k], ["Trades", r => num(r.n, 0), 1], ["Separate hours", r => num(r.hours, 0), 1], ["Win rate", r => pct(r.win, 0), 1], ["Average on margin", r => coloured(r.avg, signed(r.avg)), 1],
    ["Compared with Random", r => isNum(dice) ? signed(r.avg - dice) : "–", 1], ["Likely range", r => isNum(r.low) ? signed(r.low) + " to " + signed(r.high) : "–", 1], ["Total (USD)", r => usd(r.usd), 1], ["Verdict", scoutVerdict]], list, "No closed trades yet. They appear after the bot's next run."));
}

function scoutClosedTable() {
  const rows = sc.closed.filter(wanted);
  $("scout-trades").replaceChildren(table([["Closed", t => time(t.ts_utc)], ["Idea", t => scoutIdea(t.s)], ["Exit rule", t => scoutExit(t.x)], ["Coin", t => t.c], ["Side", t => t.d > 0 ? "Long" : "Short"], ["Entry", t => scoutPrice(t.e), 1], ["Held", t => heldFor(t.m), 1],
    ["Reason", t => EXITS[t.r] || t.r], ["PnL on margin", t => coloured(t.g, signed(t.g)), 1], ["PnL (USD)", t => coloured(t.u, usd(t.u)), 1], ["", scoutButton]], rows.slice(0, SCOUT_ROWS), "No closed trades yet. They appear after the bot's next run."));
  $("scout-closed-note").textContent = rows.length ? `${rows.length > SCOUT_ROWS ? "Showing the latest " + SCOUT_ROWS + " of " : ""}${num(rows.length, 0)} closed trades from the last ${sc.days} days.` : "";
  let total = 0; const points = [];
  for (const t of [...rows].reverse()) { total += t.u; const x = Date.parse(t.ts_utc); points.at(-1)?.x === x ? points.at(-1).y = total : points.push({ x, y: total }); }
  const card = lineChart("Closed PnL over time", "Paper dollars, after fees, GST, spread and funding", points, usd);
  $("scout-curve").replaceChildren(card); card.draw?.();
}

function scoutCsv() {
  const keys = ["atr", "atrx", "vol", "trend", "rsi", "z", "h1", "d1", "btc1", "hour", "fear", "news"];
  const lines = [["closed_utc", "opened_utc", "idea", "exit_rule", "coin", "side", "entry", "minutes_held", "reason", "pnl_pct", "margin_pnl_pct", "pnl_usd", ...keys.map(k => "entry_" + k)].join(",")];
  for (const t of sc.closed.filter(wanted)) lines.push([t.ts_utc, new Date(t.t * 1000).toISOString(), t.s, t.x, t.c, t.d > 0 ? "long" : "short", t.e, t.m, t.r, t.p, t.g, t.u, ...keys.map(k => t.f?.[k] ?? "")].join(","));
  const a = el("a", { href: URL.createObjectURL(new Blob([lines.join("\n")], { type: "text/csv" })), download: "scout-trades.csv" });
  document.body.append(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(a.href), 5000);
}

function scoutFill(id, options, value, set) {
  const box = $(id);
  box.replaceChildren(...options.map(([v, t]) => el("option", { value: v }, t))); box.value = value;
  box.onchange = e => { set(e.target.value); scoutOpenTable(); scoutAnalysis(); scoutClosedTable(); };
}

async function renderScouts() {
  const cfg = state.cfg.scout, now = scoutState();
  if (!cfg || !now) { $("scout-now").replaceChildren(el("p", { class: "empty" }, "The scouts start with the next run of the bot.")); return; }
  $("scout-now").replaceChildren(el("div", {}, el("p", { class: "verdict" }, `${num(now.open_count, 0)} trades running on ${Object.keys(cfg.symbols).length} coins`),
    el("p", { class: "sub" }, `Bot last ran for the candle of ${time(now.at_utc)}. GitHub starts it about once an hour; it then adds every trade it missed since, at the prices of that moment.${now.paused ? " New trades are paused: the data folder is full." : ""}`),
    el("p", { class: "sub" }, `Each trade puts up $${cfg.margin_usd} of paper margin at up to 50x. The aim is data, not profit: fees alone cost about 6% of margin per trade.`)));
  scoutFill("scout-idea", [["all", "All ideas"], ...Object.entries(cfg.strategies)], sc.idea, v => sc.idea = v);
  scoutFill("scout-coin", [["all", "All coins"], ...Object.keys(cfg.symbols).map(c => [c, c])], sc.coin, v => sc.coin = v);
  scoutFill("scout-side", [["all", "Long and short"], ["1", "Long"], ["-1", "Short"]], sc.side, v => sc.side = v);
  scoutFill("scout-sort", [["new", "Newest first"], ["best", "Best PnL first"], ["worst", "Worst PnL first"]], sc.sort, v => sc.sort = v);
  scoutFill("scout-group", Object.entries(GROUPS).map(([k, g]) => [k, g[0]]), sc.group, v => sc.group = v);
  $("scout-csv").onclick = scoutCsv;
  $("scout-news").replaceChildren(table([["Published", h => time(h.at * 1000)], ["Score", h => h.score > 0 ? "Good" : h.score < 0 ? "Bad" : "Neutral"], ["Headline", h => h.title]], (now.headlines || []).slice(0, 12), "No headlines loaded"));
  scoutTiles(); scoutOpenTable();
  loadScoutQuotes(true).catch(() => {});
  await loadScoutClosed();
  scoutAnalysis(); scoutClosedTable();
  if (!sc.picked) { sc.picked = scoutOpen().sort((a, b) => b.t - a.t)[0] || sc.closed[0] || null; if (live.view === "scouts") scoutChart().catch(() => {}); }
}
matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => { themeScoutChart(); if (live.view === "scouts") scoutChart().catch(() => {}); });
