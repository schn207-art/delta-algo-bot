"use strict";
// The Live and Analysis pages. Prices stream from Delta. Trades come from two places: the bot's record on
// GitHub, and, for candles closed since its last run, the same rules run here (live-engine.js).
const sc = {
  quotes: {}, bars: {}, record: [], open: [], fresh: [], next: 0, base: "", files: "", busy: null, failed: false,
  idea: "all", coin: "all", side: "all", sort: "new", group: "s", tab: "open", days: 3,
  chartCoin: "BTCUSD", tf: "5m", picked: null, token: 0, levels: [], rows: [], seen: new Set(), heard: 0,
};
const LIMIT = 100, FEED = 40, MIN_HOURS = 30, SOCKET = "wss://socket.india.delta.exchange";
const scoutState = () => state.positions.find(p => p.market === "scout");
const scoutCfg = () => state.cfg?.scout;
const coinsOf = () => Object.keys(scoutCfg()?.symbols || {});
const scoutIdea = k => scoutCfg().strategies[k] || k;
const scoutExit = k => scoutCfg().exit_rules[k]?.name.split(":")[0] || k;
const short = c => c.replace(/USD$/, "");
const tradeId = t => [t.s, t.x, t.c, t.t].join("|");
const digitsOf = v => v >= 1000 ? 1 : v >= 100 ? 2 : v >= 1 ? 4 : 6;
const scoutPrice = v => !isNum(v) ? "–" : num(v, digitsOf(v));
const heldFor = min => min < 60 ? Math.max(0, Math.round(min)) + " min" : min < 2880 ? num(min / 60, 1) + " h" : num(min / 1440, 1) + " days";
const wanted = t => (sc.idea === "all" || t.s === sc.idea) && (sc.coin === "all" || t.c === sc.coin) && (sc.side === "all" || String(t.d) === sc.side);
const tone = v => !isNum(v) || !v ? "" : v > 0 ? "ok" : "no";
const coloured = (v, text) => el("span", { class: tone(v) }, text);
const hhmm = t => clock(t, { hour: "2-digit", minute: "2-digit" });
const nowSec = () => Date.now() / 1000;

/* ---- Live prices ---- */
function takeQuote(t) {
  if (!scoutCfg()?.symbols[t.symbol]) return;
  const mark = val(t.mark_price), last = val(t.close), old = sc.quotes[t.symbol];
  sc.quotes[t.symbol] = { mark, last, bid: val(t.quotes?.best_bid), ask: val(t.quotes?.best_ask), day: t.open ? (last / val(t.open) - 1) * 100 : NaN, was: old?.last };
  sc.heard = Date.now();
}
let socket = null, socketWait = 1000;
function connect() {
  if (socket || document.hidden || !coinsOf().length) return;
  const ws = socket = new WebSocket(SOCKET);
  ws.onopen = () => { socketWait = 1000; ws.send(JSON.stringify({ type: "subscribe", payload: { channels: [{ name: "v2/ticker", symbols: coinsOf() }] } })); };
  ws.onmessage = e => { try { const m = JSON.parse(e.data); if (m.type === "v2/ticker") takeQuote(m); } catch { /* not a price message */ } };
  ws.onclose = () => { if (socket === ws) socket = null; setTimeout(connect, socketWait); socketWait = Math.min(socketWait * 2, 60000); };
}
async function loadScoutQuotes() {
  for (const t of await delta("tickers?contract_types=perpetual_futures")) takeQuote(t);
}

// What an open trade would make if closed now, before funding
function scoutNow(t) {
  const q = sc.quotes[t.c], out = t.d > 0 ? q?.bid : q?.ask; if (!isNum(out)) return {};
  const move = t.d * (out / t.e - 1) * 100, fee = futuresFee(), margin = Math.max((move - fee * (1 + out / t.e)) * t.l, -100 - fee * t.l);
  const due = move >= t.tp ? "Target reached" : t.d * (out - t.q) <= 0 ? "Liquidation reached" : move <= t.sl ? "Stop reached" : "";
  // 0 at the stop, 100 at the target
  return { price: q.last, margin, usd: margin / 100 * scoutCfg().margin_usd, due, way: Math.max(0, Math.min(100, (move - t.sl) / (t.tp - t.sl) * 100)) };
}

/* ---- Trades: the record, plus candles closed since the bot's last run ---- */
const clean = b => ({ time: b.time, open: +b.open, high: +b.high, low: +b.low, close: +b.close, volume: +(b.volume || 0) });
async function fetchBars(coin, from) {
  const got = (await delta(`history/candles?resolution=5m&symbol=${coin}&start=${from}&end=${Math.floor(nowSec())}`)).map(clean), all = new Map((sc.bars[coin] || []).map(b => [b.time, b]));
  for (const b of got) all.set(b.time, b);
  sc.bars[coin] = [...all.values()].sort((a, b) => a.time - b.time).slice(-700);
}
async function pool(items, size, work) {
  const todo = [...items]; await Promise.all(Array.from({ length: size }, async () => { while (todo.length) await work(todo.shift()); }));
}
function advance() { return sc.busy ||= step().then(() => { sc.failed = false; }, e => { sc.failed = true; console.warn(e); }).finally(() => { sc.busy = null; renderLive(); }); }
async function step() {
  const E = LiveEngine, cfg = scoutCfg(), base = scoutState(); if (!cfg || !base) return;
  if (sc.base !== base.at_utc) { sc.base = base.at_utc; sc.open = JSON.parse(base.open); sc.fresh = []; sc.next = base.next_bar; }
  const last = Math.floor((nowSec() - 8) / E.STEP) * E.STEP - E.STEP;
  if (sc.next > last) return;
  if (!coinsOf().every(c => isNum(sc.quotes[c]?.bid))) await loadScoutQuotes();
  const need = Math.max(sc.next, last - 86400) - (E.LOOKBACK + 2) * E.STEP;
  await pool(coinsOf(), 6, c => { const have = sc.bars[c]; return fetchBars(c, have?.length && have[0].time <= need ? have.at(-2).time : need); });
  // Delta can take a moment to publish the newest candle
  if (sc.bars.BTCUSD.every(b => b.time !== last)) { await new Promise(r => setTimeout(r, 4000)); await pool(coinsOf(), 6, c => fetchBars(c, last - 600)); }
  // Like the bot, open nothing on candles older than six hours
  const opensFrom = base.paused ? Infinity : last - cfg.max_entry_lag_seconds, heads = base.headlines || [], open = [], done = [], start = sc.base;
  const cut = c => sc.bars[c].filter(b => b.time <= last), btc = cut("BTCUSD");
  for (const c of coinsOf()) {
    const q = sc.quotes[c], half = (q.ask - q.bid) / q.ask / 2;
    const r = await LiveEngine.replay(cfg, futuresFee(), c, cut(c), btc, sc.next, sc.open.filter(t => t.c === c), half, heads, opensFrom);
    open.push(...r.open); done.push(...r.done);
  }
  if (start !== sc.base) return;
  sc.open = open; sc.fresh.push(...done); sc.next = last + E.STEP;
}
async function loadRecord() {
  const now = scoutState(); if (!now) return;
  const key = now.at_utc + sc.days; if (key === sc.files && sc.settled) return;
  // GitHub can serve the trade file a little late, so a new save is read twice
  sc.settled = key === sc.files;
  const names = [];
  for (let d = Date.parse(now.at_utc.slice(0, 10)), n = 0; n < sc.days && d >= Date.parse(now.started_utc.slice(0, 10)); n++, d -= 864e5) names.push(new Date(d).toISOString().slice(0, 10));
  const files = await Promise.all(names.map(n => get("scout_trades/" + n + ".jsonl").catch(() => "")));
  sc.record = files.join("\n").split("\n").flatMap(l => { try { return l.trim() ? [JSON.parse(l)] : []; } catch { return []; } });
  sc.files = key;
}
// The record up to the bot's last run, then what this page worked out itself; newest first
function closedTrades() {
  const until = Date.parse(sc.base);
  return [...sc.record.filter(t => Date.parse(t.ts_utc) <= until), ...sc.fresh].sort((a, b) => Date.parse(b.ts_utc) - Date.parse(a.ts_utc));
}

/* ---- Top of the page ---- */
function buildStrip() {
  $("strip").replaceChildren(...coinsOf().map(c => {
    const b = el("button", { type: "button", "data-coin": c, "aria-pressed": String(c === sc.chartCoin) }, el("b", {}, short(c)), el("span", { class: "px" }, "–"), el("span", { class: "chg" }, ""));
    b.onclick = () => { sc.picked = null; showCoin(c); }; return b;
  }));
}
function tickStrip() {
  for (const b of $("strip").children) {
    const q = sc.quotes[b.dataset.coin]; if (!q) continue;
    const [, px, chg] = b.children, text = scoutPrice(q.last);
    if (px.textContent !== text) { px.textContent = text; if (isNum(q.was) && q.was !== q.last) { px.classList.remove("up", "down"); void px.offsetWidth; px.classList.add(q.last > q.was ? "up" : "down"); } }
    chg.textContent = signed(q.day); chg.className = "chg " + tone(q.day);
  }
}
const kpi = (l, v, s, c = "") => el("div", { class: "kpi" }, el("span", { class: "sub" }, l), el("b", { class: c }, v), el("span", { class: "sub" }, s));
function renderKpis() {
  const base = scoutState(); if (!base) return;
  const marks = sc.open.map(t => scoutNow(t).usd).filter(isNum), float = marks.reduce((a, b) => a + b, 0), up = marks.filter(v => v > 0).length;
  const cells = Object.values(base.totals).flatMap(x => Object.values(x)), add = f => cells.reduce((a, r) => a + r[f], 0);
  const n = add("n") + sc.fresh.length, won = add("won") + sc.fresh.filter(t => t.p > 0).length, money = add("usd") + sc.fresh.reduce((a, t) => a + t.u, 0);
  const left = LiveEngine.STEP - Math.floor(nowSec() % LiveEngine.STEP);
  $("kpis").replaceChildren(
    kpi("Open trades", num(sc.open.length, 0), marks.length ? `${num(up, 0)} in profit` : ""),
    kpi("Open PnL", marks.length ? usd(float) : "–", "if closed now", tone(float)),
    kpi("Closed PnL", n ? usd(money) : "–", "since " + time(base.started_utc), tone(money)),
    kpi("Closed trades", num(n, 0), n ? pct(won / n * 100, 0) + " won" : "none yet"),
    kpi("Next check", `${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}`, "when the 5-minute candle closes"));
}
function renderStatus() {
  const late = Date.now() - sc.heard > 20000, box = $("status");
  box.className = "status " + (late || sc.failed ? "bad" : "good");
  box.lastChild.textContent = late ? "Prices delayed, reconnecting" : sc.failed ? "Live trades delayed, retrying" : "Live";
}

/* ---- Activity feed ---- */
function renderFeed() {
  // One signal opens a trade under each exit rule; show those as one line
  const opened = new Map(); for (const t of sc.open.filter(wanted)) { const k = [t.s, t.c, t.d, t.t].join(); opened.has(k) ? opened.get(k).n++ : opened.set(k, { t, at: t.t, open: true, n: 1 }); }
  const events = [...opened.values(), ...closedTrades().filter(wanted).slice(0, FEED).map(t => ({ t, at: Date.parse(t.ts_utc) / 1000 }))].sort((a, b) => b.at - a.at).slice(0, FEED), first = !sc.seen.size;
  $("feed").replaceChildren(...events.map(({ t, at, open, n }) => {
    const id = tradeId(t) + (open ? "" : "x"), isNew = !first && !sc.seen.has(id); sc.seen.add(id);
    const b = el("button", { type: "button", class: "event" + (isNew ? " new" : "") }, el("span", { class: "sub" }, hhmm(at)),
      el("span", {}, el("b", {}, `${short(t.c)} ${t.d > 0 ? "long" : "short"}`), " ", el("span", { class: "sub" }, open ? "opened" : (EXITS[t.r] || t.r).toLowerCase()), el("span", { class: "sub line2" }, n > 1 ? `${scoutIdea(t.s)}, ${n} exit rules` : `${scoutIdea(t.s)}, ${scoutExit(t.x).toLowerCase()} exit`)),
      open ? el("span", { class: "sub" }, scoutPrice(t.e)) : coloured(t.u, usd(t.u)));
    b.onclick = () => pickTrade(t); return b;
  }));
  if (!events.length) $("feed").replaceChildren(el("p", { class: "empty" }, "No trades yet."));
}

/* ---- Tables ---- */
function pickButton(t) {
  const b = el("button", { type: "button", class: "link", "aria-label": `Show ${scoutIdea(t.s)} on ${t.c} on the chart` }, short(t.c)); b.onclick = () => pickTrade(t); return b;
}
const sideTag = t => el("span", { class: "tag " + (t.d > 0 ? "long" : "short") }, t.d > 0 ? "Long" : "Short");
function renderOpenTrades() {
  const list = sc.open.filter(wanted).map(t => ({ t, m: scoutNow(t).margin }));
  list.sort({ new: (a, b) => b.t.t - a.t.t, best: (a, b) => (b.m ?? -1e9) - (a.m ?? -1e9), worst: (a, b) => (a.m ?? 1e9) - (b.m ?? 1e9) }[sc.sort]);
  const shown = list.slice(0, LIMIT).map(x => x.t), box = $("trades"), old = box.querySelector(".scroll"), at = old && [old.scrollLeft, old.scrollTop];
  sc.rows = [];
  const cell = (t, k) => { const n = el("span"); (sc.rows.find(r => r.t === t) || sc.rows[sc.rows.push({ t }) - 1])[k] = n; return n; };
  box.replaceChildren(table([["Coin", pickButton], ["Side", sideTag], ["Idea", t => scoutIdea(t.s)], ["Exit rule", t => scoutExit(t.x)], ["Opened", t => time(t.t * 1000)], ["Entry", t => scoutPrice(t.e), 1], ["Price", t => cell(t, "price"), 1],
    ["PnL (USD)", t => cell(t, "usd"), 1], ["On margin", t => cell(t, "margin"), 1], ["Stop", t => scoutPrice(t.e * (1 + t.d * t.sl / 100)), 1], ["Stop to target", t => { const i = el("i"), w = el("span", { class: "way", "aria-hidden": "true" }, i); cell(t, "way"); sc.rows.find(r => r.t === t).way = i; return w; }], ["Target", t => scoutPrice(t.e * (1 + t.d * t.tp / 100))],
    ["Status", t => cell(t, "status")]], shown, "No open trades match these filters."));
  const s = box.querySelector(".scroll"); if (s && at) [s.scrollLeft, s.scrollTop] = at;
  $("trades-note").textContent = `${list.length > LIMIT ? `Showing ${LIMIT} of ` : ""}${num(list.length, 0)} open trades`;
  tickRows();
}
function tickRows() {
  if (sc.tab !== "open") return;
  for (const r of sc.rows) {
    const n = scoutNow(r.t);
    r.price.textContent = scoutPrice(n.price); r.usd.textContent = usd(n.usd); r.margin.textContent = signed(n.margin); r.usd.className = r.margin.className = tone(n.margin);
    r.way.style.left = (n.way ?? 50) + "%"; r.way.className = tone(n.margin); r.status.textContent = n.due ? n.due + ", closes with the candle" : r.t.fresh ? "New" : "Running";
  }
}
function renderClosedTrades() {
  const rows = closedTrades().filter(wanted);
  $("trades").replaceChildren(table([["Coin", pickButton], ["Side", sideTag], ["Idea", t => scoutIdea(t.s)], ["Exit rule", t => scoutExit(t.x)], ["Closed", t => time(t.ts_utc)], ["Entry", t => scoutPrice(t.e), 1], ["Held", t => heldFor(t.m), 1], ["Reason", t => EXITS[t.r] || t.r],
    ["PnL (USD)", t => coloured(t.u, usd(t.u)), 1], ["On margin", t => coloured(t.g, signed(t.g)), 1], ["Record", t => t.fresh ? "Live, not saved yet" : "Saved"]], rows.slice(0, LIMIT), "No closed trades yet."));
  $("trades-note").textContent = `${rows.length > LIMIT ? `Latest ${LIMIT} of ` : ""}${num(rows.length, 0)} closed trades, last ${sc.days} days`;
}
function renderNews() {
  const heads = scoutState()?.headlines || [];
  $("trades").replaceChildren(table([["Published", h => time(h.at * 1000)], ["Score", h => h.score > 0 ? el("span", { class: "ok" }, "Good") : h.score < 0 ? el("span", { class: "no" }, "Bad") : "Neutral"], ["Headline", h => h.title]], heads.slice(0, 40), "No headlines loaded"));
  $("trades-note").textContent = "Scored by counting good and bad words, so some scores will be wrong. Updates when the bot runs.";
}
const drawTab = () => ({ open: renderOpenTrades, closed: renderClosedTrades, news: renderNews })[sc.tab]();

/* ---- Chart ---- */
let scChart = null, scSeries = null, scVolume = null, scMarks = null, scLines = [];
function themeScoutChart() { if (scChart) applyChartTheme(scChart, scSeries); }
function makeChart() {
  scChart = LC.createChart($("scout-chart"), { autoSize: true, localization: { locale: "en-IN", timeFormatter: CHART_TIME }, crosshair: { mode: LC.CrosshairMode.Normal }, timeScale: { timeVisible: true, rightOffset: 6, tickMarkFormatter: CHART_TICK } });
  scSeries = scChart.addSeries(LC.CandlestickSeries, { autoscaleInfoProvider: base => { const r = base(), v = sc.levels; return !r ? r : { ...r, priceRange: { minValue: Math.min(r.priceRange.minValue, ...v), maxValue: Math.max(r.priceRange.maxValue, ...v) } }; } });
  scVolume = scChart.addSeries(LC.HistogramSeries, { priceScaleId: "", priceFormat: { type: "volume" }, lastValueVisible: false, priceLineVisible: false });
  scVolume.priceScale().applyOptions({ scaleMargins: { top: 0.86, bottom: 0 } }); scSeries.priceScale().applyOptions({ scaleMargins: { top: 0.08, bottom: 0.18 } });
  scMarks = LC.createSeriesMarkers(scSeries, []);
  // The chart gets its real width only after its page becomes visible
  scChart.timeScale().subscribeSizeChange(() => frameChart());
  themeScoutChart();
}
function frameChart() {
  const n = sc.shown?.length; if (!n) return;
  const t = sc.picked, from = t ? sc.shown.findIndex(b => b.time >= t.t - 40 * FRAMES[sc.tf]) : -1, end = t?.ts_utc ? sc.shown.findLastIndex(b => b.time <= Date.parse(t.ts_utc) / 1000) + 25 : n;
  scChart.timeScale().setVisibleLogicalRange({ from: from >= 0 ? from : Math.max(0, n - 110), to: Math.min(n + 6, end + 6) });
}
async function chartData() {
  const coin = sc.chartCoin, step = FRAMES[sc.tf], t = sc.picked, from = Math.min(nowSec() - 500 * step, t ? t.t - 60 * step : Infinity);
  if (sc.tf === "5m" && sc.bars[coin]?.[0]?.time <= (t ? t.t - 12000 : Infinity)) { if (sc.bars[coin].at(-1).time < Math.floor(nowSec() / step) * step) await fetchBars(coin, sc.bars[coin].at(-1).time); return sc.bars[coin]; }
  return (await delta(`history/candles?resolution=${sc.tf}&symbol=${coin}&start=${Math.floor(from)}&end=${Math.floor(nowSec())}`)).map(clean).sort((a, b) => a.time - b.time);
}
async function drawChart(frame) {
  if (live.view !== "scouts" || !scoutCfg()) return;
  if (!scChart) makeChart();
  const token = ++sc.token, bars = await chartData(); if (token !== sc.token || !bars.length) return;
  sc.shown = bars.map(b => ({ ...b }));
  const t = sc.picked, d = digitsOf(bars.at(-1).close), step = FRAMES[sc.tf];
  sc.levels = t ? [t.e, levelOf(t, "tp"), levelOf(t, "sl")] : [];
  scSeries.applyOptions({ priceFormat: { type: "price", precision: d, minMove: 10 ** -d } });
  scSeries.setData(sc.shown); scVolume.setData(sc.shown.map(volBar));
  scLines.forEach(l => scSeries.removePriceLine(l));
  scLines = t ? [[t.e, "Entry", "--series"], [sc.levels[1], "Target", "--good"], [sc.levels[2], "Stop", "--bad"]].map(([price, title, c]) => scSeries.createPriceLine({ price, title, color: css(c), lineWidth: 2, lineStyle: title === "Entry" ? LC.LineStyle.Solid : LC.LineStyle.Dashed })) : [];
  // A trade opens at a candle's close, so its mark belongs on the candle that ended then
  const slot = at => { const x = Math.floor((at - 1) / step) * step; return x >= bars[0].time && x <= bars.at(-1).time ? x : null; }, marks = [];
  if (t) {
    if (slot(t.t)) marks.push({ time: slot(t.t), position: t.d > 0 ? "belowBar" : "aboveBar", shape: t.d > 0 ? "arrowUp" : "arrowDown", color: css("--series"), text: t.d > 0 ? "Long" : "Short" });
    if (t.ts_utc && slot(Date.parse(t.ts_utc) / 1000)) marks.push({ time: slot(Date.parse(t.ts_utc) / 1000), position: t.d > 0 ? "aboveBar" : "belowBar", shape: t.d > 0 ? "arrowDown" : "arrowUp", color: css("--ink2"), text: EXITS[t.r] || t.r });
  } else {
    // No trade chosen: one arrow per candle and side, with the number of trades opened there
    const count = new Map();
    for (const x of [...sc.open, ...closedTrades()]) if (x.c === sc.chartCoin && (sc.idea === "all" || x.s === sc.idea) && (sc.side === "all" || String(x.d) === sc.side) && slot(x.t)) { const k = slot(x.t) + "|" + x.d; count.set(k, (count.get(k) || 0) + 1); }
    for (const [k, n] of count) { const [at, side] = k.split("|").map(Number); marks.push({ time: at, position: side > 0 ? "belowBar" : "aboveBar", shape: side > 0 ? "arrowUp" : "arrowDown", color: css(side > 0 ? "--good" : "--bad"), text: String(n) }); }
  }
  scMarks.setMarkers(marks.sort((a, b) => a.time - b.time));
  if (frame) frameChart();
  renderChartHead();
}
const levelOf = (t, k) => { const rule = scoutCfg().exit_rules[t.x] || {}; return t.e * (1 + t.d * (t[k] ?? rule[k + "_pct"]) / 100); };
// Keep the running candle moving with the live price
function tickChart2() {
  const q = sc.quotes[sc.chartCoin], b = sc.shown?.at(-1), step = FRAMES[sc.tf]; if (!scChart || !b || !isNum(q?.last)) return;
  const slot = Math.floor(nowSec() / step) * step;
  if (slot > b.time) { sc.shown.push({ time: slot, open: b.close, high: Math.max(b.close, q.last), low: Math.min(b.close, q.last), close: q.last, volume: 0 }); }
  else { b.close = q.last; b.high = Math.max(b.high, q.last); b.low = Math.min(b.low, q.last); }
  scSeries.update(sc.shown.at(-1));
}
function renderChartHead() {
  const c = sc.chartCoin, q = sc.quotes[c], t = sc.picked, n = sc.open.filter(x => x.c === c).length;
  $("scout-chart-title").textContent = t ? `${c} ${t.d > 0 ? "long" : "short"}` : c;
  $("chart-price").textContent = scoutPrice(q?.last); $("chart-change").textContent = signed(q?.day); $("chart-change").className = tone(q?.day);
  $("chart-clear").hidden = !t;
  const f = t?.f || {}, now = t && !t.ts_utc ? scoutNow(t) : null, item = (l, v, k = "") => el("span", {}, el("span", { class: "sub" }, l + " "), el("b", { class: k }, v));
  $("scout-chart-stats").replaceChildren(...(t ? [el("span", {}, `${scoutIdea(t.s)}, ${scoutExit(t.x).toLowerCase()} exit`), now ? item("PnL now", `${usd(now.usd)} (${signed(now.margin)})`, tone(now.margin)) : item(EXITS[t.r] || t.r, `${usd(t.u)} (${signed(t.g)})`, tone(t.g)),
    item("Entry", scoutPrice(t.e)), item("Target", scoutPrice(levelOf(t, "tp"))), item("Stop", scoutPrice(levelOf(t, "sl"))), item("RSI at entry", f.rsi ?? "–"), item("Volume at entry", num(f.vol, 1) + "x normal")]
    : [el("span", { class: "sub" }, `${num(n, 0)} open trades on this coin. Arrows show how many trades opened at each candle: up is long, down is short.`)]));
}
function showCoin(c, frame = true) {
  sc.chartCoin = c; sc.shown = null;
  for (const b of $("strip").children) b.setAttribute("aria-pressed", String(b.dataset.coin === c));
  renderChartHead(); drawChart(frame).catch(e => console.warn(e));
}
function pickTrade(t) {
  sc.picked = t; if (nowSec() - t.t > 30 * 3600) setTf("1h", false); else setTf("5m", false);
  showCoin(t.c); if (innerWidth < 1000) $("chart-card").scrollIntoView({ block: "start" });
}
function setTf(k, draw = true) {
  sc.tf = k; for (const b of $("scout-tf").children) b.setAttribute("aria-pressed", String(b.textContent === k));
  if (draw) drawChart(true).catch(e => console.warn(e));
}
$("scout-tf").replaceChildren(...["5m", "15m", "1h", "4h"].map(k => { const b = el("button", { type: "button", "aria-pressed": String(k === "5m") }, k); b.onclick = () => setTf(k); return b; }));
$("chart-clear").onclick = () => { sc.picked = null; drawChart(true).catch(() => {}); };

/* ---- Analysis ---- */
const band = (v, cuts, names) => !isNum(v) ? "Unknown" : names[cuts.filter(c => v >= c).length];
const GROUPS = {
  s: ["Idea", t => scoutIdea(t.s)], x: ["Exit rule", t => scoutExit(t.x)], c: ["Coin", t => t.c], d: ["Side", t => t.d > 0 ? "Long" : "Short"],
  trend: ["With or against the trend", t => t.d === t.f?.trend ? "With the trend" : "Against the trend"],
  atr: ["Volatility at entry", t => band(t.f?.atrx, [0.8, 1.2, 2], GROUPS.atr[2]), ["Quiet (under 0.8x normal)", "Normal (0.8x to 1.2x)", "Busy (1.2x to 2x)", "Wild (over 2x)"]],
  vol: ["Volume at entry", t => band(t.f?.vol, [0.5, 1.5, 4], GROUPS.vol[2]), ["Low (under 0.5x normal)", "Normal (0.5x to 1.5x)", "High (1.5x to 4x)", "Burst (over 4x)"]],
  hour: ["Time of day (IST)", t => GROUPS.hour[2][Math.floor(((t.t / 3600 + 5.5) % 24) / 4)], [0, 4, 8, 12, 16, 20].map(h => `${String(h).padStart(2, "0")}:00 to ${String(h + 4).padStart(2, "0")}:00`)],
  btc: ["Bitcoin's last hour", t => band(t.f?.btc1, [-0.3, 0.3], GROUPS.btc[2]), ["Falling", "Flat", "Rising"]],
  news: ["News at entry", t => band(t.f?.news, [-0.15, 0.15], GROUPS.news[2]), ["Bad", "Neutral", "Good"]],
  held: ["Time held", t => band(t.m, [15, 60, 240, 1440], GROUPS.held[2]), ["Under 15 min", "15 to 60 min", "1 to 4 h", "4 to 24 h", "Over a day"]],
};
// Trades opened in the same hour mostly ride the same market move, so the range counts hours, not trades
function scoutStats(rows) {
  const n = rows.length, avg = mean(rows.map(r => r.g)), hours = new Map();
  for (const r of rows) { const h = Math.floor(r.t / 3600); hours.set(h, (hours.get(h) || 0) + r.g - avg); }
  const k = hours.size, se = k > 1 ? Math.sqrt([...hours.values()].reduce((a, v) => a + v * v, 0) * k / (k - 1)) / n : null;
  return { n, hours: k, win: n ? rows.filter(r => r.g > 0).length / n * 100 : null, avg, low: se == null ? null : avg - 1.96 * se, high: se == null ? null : avg + 1.96 * se, usd: rows.reduce((a, r) => a + r.u, 0) };
}
const scoutVerdict = s => s.hours < MIN_HOURS ? "Too early" : s.low > 0 ? "Promising, retest" : s.high < 0 ? "Losing" : "Not proven";
function renderAnalysis() {
  if (!scoutState()) return;
  const all = closedTrades(), rows = all.filter(wanted), [name, of, order] = GROUPS[sc.group], groups = new Map(), dice = mean(all.filter(t => t.s === "random").map(t => t.g));
  for (const t of rows) { const k = of(t); groups.has(k) ? groups.get(k).push(t) : groups.set(k, [t]); }
  const list = [...groups].map(([k, r]) => ({ k, ...scoutStats(r) })).sort((a, b) => order ? order.indexOf(a.k) - order.indexOf(b.k) : b.avg - a.avg);
  const top = Math.max(...list.map(r => Math.abs(r.avg)), 1), bar = r => { const i = el("i", { class: r.avg > 0 ? "plus" : "minus" }); i.style.width = Math.abs(r.avg) / top * 50 + "%"; return el("span", { class: "diverge", "aria-hidden": "true" }, i); };
  $("scout-analysis").replaceChildren(table([[name, r => r.k], ["Trades", r => num(r.n, 0), 1], ["Separate hours", r => num(r.hours, 0), 1], ["Win rate", r => pct(r.win, 0), 1], ["Average on margin", r => coloured(r.avg, signed(r.avg)), 1], ["", bar],
    ["Compared with Random", r => isNum(dice) ? signed(r.avg - dice) : "–", 1], ["Likely range", r => isNum(r.low) ? signed(r.low) + " to " + signed(r.high) : "–", 1], ["Total (USD)", r => usd(r.usd), 1], ["Verdict", scoutVerdict]], list, "No closed trades yet."));
  let total = 0; const points = [];
  for (const t of [...rows].reverse()) { total += t.u; const x = Date.parse(t.ts_utc); points.at(-1)?.x === x ? points.at(-1).y = total : points.push({ x, y: total }); }
  const card = lineChart("Closed PnL over time", `Paper dollars, after costs, last ${sc.days} days`, points, usd);
  $("scout-curve").replaceChildren(card); card.draw?.();
}
function scoutCsv() {
  const keys = ["atr", "atrx", "vol", "trend", "rsi", "z", "h1", "d1", "btc1", "hour", "fear", "news"];
  const lines = [["closed_utc", "opened_utc", "idea", "exit_rule", "coin", "side", "entry", "minutes_held", "reason", "pnl_pct", "margin_pnl_pct", "pnl_usd", ...keys.map(k => "entry_" + k)].join(",")];
  // Only saved trades: live ones still lack funding
  for (const t of closedTrades().filter(t => !t.fresh && wanted(t))) lines.push([t.ts_utc, new Date(t.t * 1000).toISOString(), t.s, t.x, t.c, t.d > 0 ? "long" : "short", t.e, t.m, t.r, t.p, t.g, t.u, ...keys.map(k => t.f?.[k] ?? "")].join(","));
  const a = el("a", { href: URL.createObjectURL(new Blob([lines.join("\n")], { type: "text/csv" })), download: "scout-trades.csv" });
  document.body.append(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(a.href), 5000);
}

/* ---- Filters, shared by the Live and Analysis pages ---- */
function fillFilters() {
  const cfg = scoutCfg(), sets = { idea: [["all", "All ideas"], ...Object.entries(cfg.strategies)], coin: [["all", "All coins"], ...coinsOf().map(c => [c, short(c)])], side: [["all", "Long and short"], ["1", "Long"], ["-1", "Short"]] };
  for (const box of document.querySelectorAll("select[data-filter]")) {
    const k = box.dataset.filter; if (box.options.length !== sets[k].length) box.replaceChildren(...sets[k].map(([v, t]) => el("option", { value: v }, t)));
    box.value = sc[k]; box.onchange = () => { sc[k] = box.value; fillFilters(); renderFeed(); drawTab(); renderAnalysis(); drawChart(false).catch(() => {}); };
  }
}
$("scout-sort").onchange = e => { sc.sort = e.target.value; renderOpenTrades(); };
$("scout-group").replaceChildren(...Object.entries(GROUPS).map(([k, g]) => el("option", { value: k }, g[0])));
$("scout-group").onchange = e => { sc.group = e.target.value; renderAnalysis(); };
$("scout-csv").onclick = scoutCsv;
for (const b of $("trade-tabs").children) b.onclick = () => {
  sc.tab = b.dataset.tab; for (const x of $("trade-tabs").children) x.setAttribute("aria-pressed", String(x === b));
  $("scout-sort").parentElement.hidden = sc.tab !== "open"; drawTab();
};

/* ---- Keeping it all current ---- */
function renderLive() {
  const cfg = scoutCfg(), base = scoutState(); if (!cfg || !base) return;
  fillFilters(); renderKpis(); renderFeed(); drawTab(); renderAnalysis(); renderLearner(); drawChart(false).catch(() => {});
  const pending = sc.fresh.length + sc.open.filter(t => t.fresh).length;
  $("live-note").textContent = `Trades appear here seconds after each 5-minute candle closes. The bot on GitHub saves them about once an hour; last save ${time(base.at_utc)}, ${num(pending, 0)} live changes since. Until then small differences are possible, and funding is not yet counted.${base.paused ? " New trades are paused: the data folder is full." : ""}`;
}
async function renderScouts() {
  if (!scoutCfg() || !scoutState()) return;
  if (!$("strip").children.length) { buildStrip(); connect(); }
  if (!coinsOf().every(c => sc.quotes[c])) await loadScoutQuotes().catch(() => {});
  if (!sc.base) { sc.open = JSON.parse(scoutState().open); sc.base = ""; }
  await loadRecord().catch(e => console.warn(e)); await advance();
  if (!sc.shown) showCoin(sc.chartCoin);
}
let beat = 0;
setInterval(() => {
  if (document.hidden || !scoutState()) return;
  beat++; tickStrip(); renderStatus();
  if (live.view === "scouts") { renderKpis(); tickRows(); tickChart2(); if (sc.shown) renderChartHead(); }
  if (live.view === "team") { teamLive(); if (beat % 300 === 0) loadTeamCurve().catch(e => console.warn(e)); }
  if (live.view === "pro") proLive();
  if (live.view === "momentum") momLive();
  if (Date.now() - sc.heard > 15000 && beat % 10 === 0) { connect(); loadScoutQuotes().catch(() => {}); }
  if (sc.base && nowSec() - 8 > sc.next + LiveEngine.STEP && (!sc.failed || beat % 15 === 0)) advance();
}, 1000);
document.addEventListener("visibilitychange", () => { if (!document.hidden) connect(); });
