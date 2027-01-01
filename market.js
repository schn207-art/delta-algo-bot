"use strict";
// Live market view. Uses only Delta Exchange India's public, read-only endpoints; no API key.
const API = "https://api.india.delta.exchange/v2/";
const POLL_MS = 5000, CHAIN_MS = 10000, PAGE = 500, STRIKES = 10;
const FRAMES = { "1m": 60, "5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1d": 86400 };
const live = { tf: "5m", rule: "all", bars: [], spot: null, held: {}, options: [], expiry: null, view: "scouts", token: 0, more: true, loadingOld: false };
const css = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
const big = v => { v = Number(v); return !isFinite(v) ? "–" : v >= 1e6 ? num(v / 1e6, 1) + "M" : v >= 1e4 ? num(v / 1e3, 1) + "K" : num(v, 0); };
const val = v => v == null || v === "" ? NaN : Number(v);
const clock = (t, o) => new Date(t * 1000).toLocaleString("en-IN", { timeZone: "Asia/Kolkata", hour12: false, ...o });

async function delta(path) {
  const r = await fetch(API + path, { signal: AbortSignal.timeout(12000) });
  if (!r.ok) throw new Error("Delta returned " + r.status);
  const j = await r.json();
  if (!j.success) throw new Error("Delta returned an error");
  return j.result;
}

/* ---- Chart ---- */
const CHART_TIME = t => clock(t, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
const CHART_TICK = (t, k) => k < 3 ? clock(t, k === 0 ? { year: "numeric" } : k === 1 ? { month: "short" } : { day: "numeric", month: "short" }) : clock(t, { hour: "2-digit", minute: "2-digit" });
const LC = LightweightCharts;
const chart = LC.createChart($("chart"), {
  autoSize: true,
  localization: { locale: "en-IN", timeFormatter: CHART_TIME },
  timeScale: { timeVisible: true, rightOffset: 4, tickMarkFormatter: CHART_TICK },
  crosshair: { mode: LC.CrosshairMode.Normal },
});
const candles = chart.addSeries(LC.CandlestickSeries, { priceFormat: { type: "price", precision: 1, minMove: 0.5 } });
const volume = chart.addSeries(LC.HistogramSeries, { priceScaleId: "", priceFormat: { type: "volume" }, lastValueVisible: false, priceLineVisible: false });
volume.priceScale().applyOptions({ scaleMargins: { top: 0.84, bottom: 0 } });
candles.priceScale().applyOptions({ scaleMargins: { top: 0.08, bottom: 0.2 } });
const markers = LC.createSeriesMarkers(candles, []);

const volBar = b => ({ time: b.time, value: b.volume, color: css(b.close >= b.open ? "--good" : "--bad") + "55" });

/* Indicator lines, matching the rules in strategies.py */
const ind = {
  sma: (b, n) => b.map((_, i) => i < n - 1 ? null : mean(b.slice(i - n + 1, i + 1).map(x => x.close))),
  ema: (b, n) => { let v = null; return b.map(x => v = v == null ? x.close : v + 2 / (n + 1) * (x.close - v)); },
  // Range of the 20 candles before this one
  high: (b, n) => b.map((_, i) => i < n ? null : Math.max(...b.slice(i - n, i).map(x => x.high))),
  low: (b, n) => b.map((_, i) => i < n ? null : Math.min(...b.slice(i - n, i).map(x => x.low))),
  rsi: (b, n) => {
    let g = 0, l = 0;
    return b.map((x, i) => {
      if (!i) return null;
      const m = x.close - b[i - 1].close, up = Math.max(m, 0), dn = Math.max(-m, 0);
      if (i <= n) { g += up / n; l += dn / n; if (i < n) return null; } else { g = (g * (n - 1) + up) / n; l = (l * (n - 1) + dn) / n; }
      return g + l ? 100 * g / (g + l) : 50;
    });
  },
};
const RULES = {
  all: { text: "Trades from every strategy. The line is the 20-candle average.", lines: [["20-candle average", "--series", b => ind.sma(b, 20)]] },
  trend_vol: { text: "When volatility rises, the bot {up} above the line and {down} below it.", lines: [["20-candle average", "--series", b => ind.sma(b, 20)]] },
  ema_cross: { text: "The bot {up} when the fast line crosses above the slow line and {down} when it crosses below.", lines: [["Fast EMA (9)", "--series", b => ind.ema(b, 9)], ["Slow EMA (21)", "--s2", b => ind.ema(b, 21)]] },
  breakout: { text: "The bot {up} when a candle closes above the upper line and {down} when it closes below the lower line.", lines: [["20-candle high", "--series", b => ind.high(b, 20)], ["20-candle low", "--s2", b => ind.low(b, 20)]] },
  rsi_reversal: { text: "The bot {up} when RSI climbs back above 30 and {down} when it falls back below 70.", lines: [["RSI (14)", "--series", b => ind.rsi(b, 14), 1]] },
  ema_trend: { text: "The bot {up} when the fast line crosses above the slow line and {down} when it crosses below. The stop then follows the price.", lines: [["Fast EMA (24)", "--series", b => ind.ema(b, 24)], ["Slow EMA (96)", "--s2", b => ind.ema(b, 96)]] },
  random: { text: "The bot {up} or {down} by coin flip. It has no indicator; real strategies must beat it.", lines: [] },
};
let overlays = [];
function buildOverlays() {
  const fut = isFut(state.market);
  overlays.forEach(o => chart.removeSeries(o.series));
  overlays = (RULES[live.rule] || RULES.random).lines.map(([name, color, calc, pane]) => {
    const series = chart.addSeries(LC.LineSeries, { color: css(color), lineWidth: 2, lastValueVisible: !!pane, priceLineVisible: false, crosshairMarkerVisible: false,
      ...(pane && { priceFormat: { type: "price", precision: 0, minMove: 1 }, autoscaleInfoProvider: () => ({ priceRange: { minValue: 0, maxValue: 100 } }) }) }, pane || 0);
    if (pane) {
      for (const price of [30, 70]) series.createPriceLine({ price, color: css("--ink2"), lineWidth: 1, lineStyle: LC.LineStyle.Dashed, axisLabelVisible: true, title: "" });
      chart.panes()[pane].setHeight(110);
    }
    return { name, color, calc, series };
  });
  $("rule-note").replaceChildren(...overlays.map(o => { const k = el("span", { class: "key" }); k.style.borderTopColor = `var(${o.color})`; return el("span", { class: "keyname" }, k, o.name); }),
    (RULES[live.rule]?.text || "").replace("{up}", fut ? "goes long" : "buys a call").replace("{down}", fut ? "goes short" : "buys a put") + (live.tf === tfOf(state.market) || live.rule === "random" ? "" : ` The bot itself uses ${tfOf(state.market)} candles here, so lines on this chart differ from what it sees.`), fut ? " Blue arrows open a paper trade (L long, S short), grey arrows close it." : " Up arrows are paper buys (C call, P put), down arrows are sells.");
  fillOverlays();
}
function fillOverlays() {
  for (const o of overlays) { const v = o.calc(live.bars); o.series.setData(live.bars.flatMap((b, i) => v[i] == null ? [] : [{ time: b.time, value: v[i] }])); }
}
function applyChartTheme(target, series) {
  const up = css("--good"), down = css("--bad");
  target.applyOptions({ layout: { background: { color: css("--surface") }, textColor: css("--ink2"), fontFamily: 'system-ui,-apple-system,"Segoe UI",sans-serif' },
    grid: { vertLines: { color: css("--grid") }, horzLines: { color: css("--grid") } }, timeScale: { borderColor: css("--axis") }, rightPriceScale: { borderColor: css("--axis") } });
  series.applyOptions({ upColor: up, downColor: down, wickUpColor: up, wickDownColor: down, borderVisible: false });
}
function theme() {
  applyChartTheme(chart, candles);
  buildOverlays(); setBars(); drawMarkers();
}
function setBars() {
  candles.setData(live.bars); volume.setData(live.bars.map(volBar));
  fillOverlays();
}
function legend(b) {
  if (!b) { $("ohlc").textContent = ""; return; }
  const ch = (b.close - b.open) / b.open * 100;
  $("ohlc").replaceChildren(`${clock(b.time, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" })}  Open ${num(b.open, places())}  High ${num(b.high, places())}  Low ${num(b.low, places())}  Close ${num(b.close, places())}  `,
    el("span", { class: ch < 0 ? "no" : "ok" }, signed(ch)), `  Volume ${big(b.volume)}`);
}
let hovering = false;
chart.subscribeCrosshairMove(p => { const b = p.time && p.seriesData.get(candles), i = b ? live.bars.find(x => x.time === p.time) : null; hovering = !!i; legend(i || live.bars.at(-1)); });

async function getBars(start, end) {
  const r = await delta(`history/candles?resolution=${live.tf}&symbol=${state.coin}&start=${Math.floor(start)}&end=${Math.floor(end)}`);
  return r.filter(b => [b.time, b.open, b.high, b.low, b.close].every(isNum)).sort((a, b) => a.time - b.time);
}
async function loadChart() {
  const token = ++live.token, step = FRAMES[live.tf], now = Date.now() / 1000;
  const bars = await getBars(now - PAGE * step, now);
  if (token !== live.token) return;
  live.bars = bars; live.more = true; setBars(); drawMarkers(); legend(bars.at(-1));
  chart.timeScale().setVisibleLogicalRange({ from: bars.length - ($("chart").clientWidth < 600 ? 50 : 110), to: bars.length + 4 });
}
async function tickChart() {
  if (!live.bars.length) return loadChart();
  const token = live.token, fresh = await getBars(live.bars.at(-1).time, Date.now() / 1000);
  if (token !== live.token) return;
  for (const b of fresh) {
    const last = live.bars.at(-1);
    if (b.time < last.time) continue;
    if (b.time === last.time) live.bars[live.bars.length - 1] = b; else live.bars.push(b);
    candles.update(b); volume.update(volBar(b));
  }
  if (fresh.length) fillOverlays();
  if (!hovering) legend(live.bars.at(-1));
}
chart.timeScale().subscribeVisibleLogicalRangeChange(async r => {
  if (!r || r.from > 10 || !live.more || live.loadingOld || !live.bars.length) return;
  live.loadingOld = true;
  const token = live.token, first = live.bars[0].time;
  try {
    const old = (await getBars(first - PAGE * FRAMES[live.tf], first - 1)).filter(b => b.time < first);
    if (token === live.token) { if (old.length) { live.bars = old.concat(live.bars); setBars(); drawMarkers(); } else live.more = false; }
  } catch { /* the next scroll retries */ }
  live.loadingOld = false;
});
function drawMarkers() {
  if (!live.bars.length) return;
  const step = FRAMES[live.tf], first = live.bars[0].time, out = [], seen = new Set();
  const add = (t, m) => { const at = Math.floor(t / 1000 / step) * step; if (at >= first) out.push({ time: at, ...m }); };
  for (const r of state.rows) {
    if (!inMarket(r) || !["OPEN", "CLOSED"].includes(r.status)) continue;
    if (live.rule !== "all" && stratOf(r) !== live.rule) continue;
    // One signal is traded once per exit rule; draw a single arrow for it
    const id = [r.status, stratOf(r), r.t, r.side].join();
    if (seen.has(id)) continue;
    seen.add(id);
    if (isFut(marketOf(r))) {
      const open = r.status === "OPEN", up = open === (r.side === "LONG"); // opening a long and closing a short are both buys
      add(r.t, { position: up ? "belowBar" : "aboveBar", shape: up ? "arrowUp" : "arrowDown", color: css(open ? "--series" : "--ink2"), text: open ? r.side[0] : "" });
      continue;
    }
    if (r.status === "OPEN") add(r.t, { position: "belowBar", shape: "arrowUp", color: css("--series"), text: optType(r.symbol || r.best_option?.symbol)[0] });
    if (r.status === "CLOSED") add(r.t, { position: "aboveBar", shape: "arrowDown", color: css("--ink2") });
  }
  markers.setMarkers(out.sort((a, b) => a.time - b.time));
}

/* ---- Price strip and order book ---- */
function renderQuote(q) {
  if (q.symbol !== state.coin) return; // the coin changed while this was loading
  const ch = val(q.ltp_change_24h), item = (l, v, c) => el("div", {}, el("span", { class: "sub" }, l), el("b", { class: c || "" }, v));
  const price = item(state.coin + " last price", num(val(q.close), places())); price.className = "price";
  $("quote").replaceChildren(price, item("24h change", signed(ch), ch < 0 ? "no" : "ok"), item("Mark price", num(val(q.mark_price), places())), item("24h high", num(val(q.high), places())), item("24h low", num(val(q.low), places())),
    item("24h volume", "$" + big(q.turnover_usd)), item("Open interest", "$" + big(q.oi_value_usd)), item("Funding rate", isFinite(val(q.funding_rate)) ? num(val(q.funding_rate), 4) + "%" : "–"),
    el("span", { class: "sub live", id: "live" }));
  live.spot = state.coin === "BTCUSD" ? val(q.spot_price) : null; // the option chain is Bitcoin only
}
function renderBook(b) {
  const side = list => { let sum = 0; return list.slice(0, 10).map(l => ({ p: val(l.price), s: val(l.size), t: sum += val(l.size) })); };
  const asks = side(b.sell), bids = side(b.buy), max = Math.max(asks.at(-1)?.t || 0, bids.at(-1)?.t || 0) || 1;
  const row = (l, c) => { const i = el("i"); i.style.width = l.t / max * 100 + "%"; return el("div", { class: "lvl " + c }, el("span", { class: c === "ask" ? "no" : "ok" }, num(l.p, places())), el("span", {}, num(l.s, 0)), el("span", {}, num(l.t, 0)), i); };
  $("book").replaceChildren(el("div", { class: "lvl sub" }, el("span", {}, "Price"), el("span", {}, "Size"), el("span", {}, "Total")),
    ...asks.slice().reverse().map(l => row(l, "ask")), el("div", { class: "mid sub" }, asks.length && bids.length ? "Spread " + num(asks[0].p - bids[0].p, places()) : "No quotes"), ...bids.map(l => row(l, "bid")));
}

/* ---- Option chain ---- */
const parse = s => { const m = /^([CP])-BTC-(\d+)-(\d\d)(\d\d)(\d\d)$/.exec(s); return m && { side: m[1], strike: +m[2], code: m[3] + m[4] + m[5], at: Date.UTC(2000 + +m[5], m[4] - 1, +m[3], 12) }; };
const optionPath = "tickers?contract_types=call_options,put_options&underlying_asset_symbols=BTC";
async function loadChain() {
  const e = live.expiry && live.options.find(x => x.code === live.expiry && x.at > Date.now());
  const c = live.expiry, date = e && `${c.slice(0, 2)}-${c.slice(2, 4)}-20${c.slice(4)}`;
  const got = (await delta(optionPath + (date ? "&expiry_date=" + date : ""))).flatMap(o => { const p = parse(o.symbol); return p ? [{ ...o, ...p }] : []; });
  if (c !== live.expiry) return loadChain();
  live.options = e ? live.options.filter(x => x.code !== c).concat(got) : got;
  const dates = [...new Map(live.options.filter(x => x.at > Date.now()).map(x => [x.code, x.at]))].sort((a, b) => a[1] - b[1]);
  if (!dates.some(d => d[0] === live.expiry)) live.expiry = (dates.find(d => d[1] - Date.now() >= 864e5) || dates[0] || [null])[0];
  const names = dates.map(([k, at]) => [k, clock(at / 1000, { day: "numeric", month: "short", year: "numeric" })]);
  if ([...$("expiry").options].map(o => o.value).join() !== names.map(n => n[0]).join()) $("expiry").replaceChildren(...names.map(([k, n]) => el("option", { value: k }, n)));
  $("expiry").value = live.expiry; renderChain();
}
function renderChain() {
  const list = live.options.filter(o => o.code === live.expiry), spot = live.spot || val(list[0]?.spot_price);
  if (!list.length || !spot) return;
  const sel = state.cfg?.option_selection, days = (list[0].at - Date.now()) / 864e5;
  const okDate = sel && days >= sel.min_days_to_expiry && days <= sel.max_days_to_expiry;
  const strikes = [...new Set(list.map(o => o.strike))].sort((a, b) => a - b), mid = strikes.findIndex(k => k >= spot), m = mid < 0 ? strikes.length : mid;
  const shown = strikes.slice(Math.max(0, m - STRIKES), m + STRIKES), old = $("chain").querySelector(".scroll"), left = old?.scrollLeft;
  const cols = [["OI (BTC)", o => num(val(o.oi), 2)], ["IV", o => isFinite(val(o.mark_vol)) ? num(val(o.mark_vol) * 100, 1) + "%" : "–"], ["Delta", o => num(val(o.greeks?.delta), 2)], ["Mark", o => num(val(o.mark_price), 1)], ["Bid", o => num(val(o.quotes?.best_bid), 1)], ["Ask", o => num(val(o.quotes?.best_ask), 1)]];
  const right = [cols[4], cols[5], cols[3], cols[2], cols[1], cols[0]];
  const cells = (o, cs, ok) => cs.map(c => el("td", { class: ok ? "elig" : "" }, o ? c[1](o) : "–"));
  const body = [];
  shown.forEach((k, i) => {
    if (k >= spot && (i === 0 || shown[i - 1] < spot)) body.push(el("tr", { class: "spot" }, el("td", { colspan: 13 }, "Bitcoin index " + num(spot, 1))));
    const ok = okDate && Math.abs(k - spot) / spot * 100 <= sel.max_moneyness_pct, f = s => list.find(o => o.side === s && o.strike === k);
    body.push(el("tr", {}, ...cells(f("C"), cols, ok), el("th", { class: "strike", scope: "row" }, num(k, 0)), ...cells(f("P"), right, ok)));
  });
  const th = c => el("th", { scope: "col" }, c[0]);
  const box = el("div", { class: "scroll", tabindex: "0" }, el("table", {}, el("thead", {}, el("tr", {}, el("th", { colspan: 6, class: "head" }, "Calls"), el("th"), el("th", { colspan: 6, class: "head puts" }, "Puts")),
    el("tr", {}, ...cols.map(th), el("th", { class: "strike", scope: "col" }, "Strike"), ...right.map(th))), el("tbody", {}, ...body)));
  $("chain").replaceChildren(box);
  box.scrollLeft = left ?? (box.scrollWidth - box.clientWidth) / 2;
  $("chain-note").replaceChildren(el("span", { class: "swatch" }), !sel ? "Bot settings not loaded yet." : okDate ? `Shaded strikes are the ones the bot may buy (within ${sel.max_moneyness_pct}% of the Bitcoin price).` : `The bot does not buy this expiry. It buys ${sel.min_days_to_expiry} to ${sel.max_days_to_expiry} days before expiry.`, ` Expires in ${num(days, 1)} days. Showing the ${shown.length} nearest strikes.`);
}

/* ---- Polling ---- */
async function loadHeld() {
  const names = [...new Set(state.positions.filter(inMarket).map(p => p.symbol).filter(Boolean))];
  const got = await Promise.all(names.map(n => delta("tickers/" + encodeURIComponent(n)).then(t => [n, val(t.mark_price)]).catch(() => [n, NaN])));
  live.held = Object.fromEntries(got.filter(g => g[1] > 0));
  if (names.length) renderOpen();
}
let busy = false, lastGood = null, lastChain = 0;
async function pollMarket(force) {
  if (busy || !["market", "options", "bot"].includes(live.view)) return; busy = true;
  const coin = state.coin, jobs = [delta("tickers/" + coin).then(renderQuote)];
  if (live.view === "market") jobs.push(tickChart(), delta(`l2orderbook/${coin}?depth=10`).then(b => { if (coin === state.coin) renderBook(b); }), loadHeld(), loadTrade());
  if (live.view === "options" && (force === true || Date.now() - lastChain >= CHAIN_MS)) jobs.push(loadChain().then(() => { lastChain = Date.now(); }));
  const bad = (await Promise.allSettled(jobs)).find(r => r.status === "rejected");
  if (!bad) lastGood = Date.now(); else console.warn(bad.reason);
  if (!$("live")) $("quote").replaceChildren(el("span", { class: "sub live", id: "live" }));
  const at = lastGood && clock(lastGood / 1000, { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  $("live").textContent = bad ? "Live data interrupted, retrying." + (at ? " Last full update " + at : "") : "● Live, updated " + at;
  $("live").classList.toggle("no", !!bad);
  busy = false;
}
$("tf").replaceChildren(...Object.keys(FRAMES).filter(k => k !== "1m").map(k => {
  const b = el("button", { type: "button", "aria-pressed": String(k === live.tf) }, k);
  b.onclick = () => setFrame(k);
  return b;
}));
function setCoin(k) {
  if (k === state.coin) return;
  state.coin = k; tc.picked = null;
  nameCoin();
  live.bars = []; live.token++; setBars(); markers.setMarkers([]);
  loadChart().catch(() => {}); pollMarket(true);
}
function nameCoin() {
  const c = state.coin, format = { type: "price", precision: places(), minMove: c === "ETHUSD" ? 0.05 : 0.5 };
  $("chart-title").textContent = c + " perpetual";
  $("book-note").textContent = `${c}, size in contracts of ${c === "ETHUSD" ? "0.01 ETH" : "0.001 BTC"}`;
  candles.applyOptions({ priceFormat: format });
}
nameCoin();
function setFrame(k) {
  if (k === live.tf) return;
  live.tf = k;
  for (const x of $("tf").children) x.setAttribute("aria-pressed", String(x.textContent === k));
  live.bars = []; live.token++; buildOverlays(); loadChart().catch(() => {});
}
function fillRules() {
  if (live.rule !== "all" && !stratKeys().includes(live.rule)) { live.rule = "all"; buildOverlays(); }
  const keys = ["all", ...stratKeys()];
  if ([...$("rule").options].map(o => o.value).join() !== keys.join()) $("rule").replaceChildren(...keys.map(k => el("option", { value: k }, k === "all" ? "All strategies" : stratName(k))));
  $("rule").value = live.rule;
}
$("rule").onchange = e => { live.rule = e.target.value; buildOverlays(); drawMarkers(); };
$("expiry").onchange = e => { live.expiry = e.target.value; renderChain(); loadChain().catch(() => {}); };
for (const b of $("tabs").children) b.onclick = () => {
  live.view = b.dataset.view;
  for (const x of $("tabs").children) { x.setAttribute("aria-pressed", String(x === b)); $("view-" + x.dataset.view).hidden = x !== b; }
  $("quote").hidden = !["market", "options"].includes(live.view); scrollTo(0, 0);
  if (live.view === "scouts") drawChart(!sc.shown).catch(() => {});
  if (live.view === "analysis") renderAnalysis();
  if (live.view === "team") { teamLive(); loadTeamCurve().catch(e => console.warn(e)); }
  if (["bot", "team", "pro", "momentum"].includes(live.view)) document.querySelectorAll("#charts > .card, #team-charts > .card, #pro-charts > .card, #mom-charts > .card").forEach(c => c.draw && c.draw());
  else pollMarket(true);
};
function setTheme(name) { document.documentElement.dataset.theme = name; theme(); themeTrade(); themeScoutChart(); if (sc.shown) drawChart(false).catch(() => {}); }
$("theme").onclick = () => { const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark"; try { localStorage.setItem("theme", next); } catch { /* storage blocked */ } setTheme(next); };
document.addEventListener("visibilitychange", () => { if (!document.hidden) pollMarket(true); });
setInterval(() => { if (!document.hidden) pollMarket(); }, POLL_MS);
theme();
