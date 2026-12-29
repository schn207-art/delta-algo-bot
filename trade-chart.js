"use strict";
// Price chart for one paper trade, with entry, target and stop levels.
// Seconds of history shown before entry and after exit
const holdView = () => state.market === "hourly" ? 48 * 3600 : 2 * 3600;
const span = min => min >= 48 * 60 ? num(min / 1440, 1) + " days" : min >= 180 ? num(min / 60, 1) + " hours" : min + " min";
const tc = { tf: "5m", picked: null, trade: null, token: 0, done: null, levels: [] };
const optionName = s => { const p = parse(s); return p ? `${p.side === "C" ? "Call" : "Put"} ${num(p.strike, 0)}, ${clock(p.at / 1000, { day: "numeric", month: "short" })}` : s; };

const tradeChart = LC.createChart($("trade-chart"), {
  autoSize: true,
  localization: { locale: "en-IN", timeFormatter: CHART_TIME },
  timeScale: { timeVisible: true, rightOffset: 6, tickMarkFormatter: CHART_TICK },
  crosshair: { mode: LC.CrosshairMode.Normal },
});
const tradeSeries = tradeChart.addSeries(LC.CandlestickSeries, {
  priceFormat: { type: "price", precision: 1, minMove: 0.1 },
  // Keep target and stop on screen even when price is far from them
  autoscaleInfoProvider: base => {
    const r = base(); if (!r || !tc.trade) return r;
    const near = Math.abs(tc.trade.liq / tc.trade.entry - 1) < 0.03 ? tc.trade.liq : null; // a far liquidation price would squash the chart
    const v = [tc.trade.target, tc.trade.stop, tc.trade.entry, near].filter(isNum);
    return { ...r, priceRange: { minValue: Math.min(r.priceRange.minValue, ...v), maxValue: Math.max(r.priceRange.maxValue, ...v) } };
  },
});
tradeSeries.priceScale().applyOptions({ scaleMargins: { top: 0.08, bottom: 0.08 } });
const tradeMarks = LC.createSeriesMarkers(tradeSeries, []);

// The chart gets its real width only after its card becomes visible
tradeChart.timeScale().subscribeSizeChange(() => tradeChart.timeScale().fitContent());

// Levered futures show target and stop as a percentage of margin
const pctOf = (t, v) => t.fut && t.row.leverage ? signed(v * t.row.leverage) + " of margin" : signed(v);

function allTrades() {
  if (!state.cfg) return [];
  const opened = new Map(state.rows.filter(r => r.status === "OPEN").map(r => [r.trade_id, r]));
  const build = (r, exit) => {
    const spread = r.spread_pct ?? opened.get(r.trade_id)?.best_option?.spread_pct ?? 0, entry = r.entry_price;
    // The bot sells at mark price minus half the spread, so these are the mark prices that trigger an exit
    const fut = isFut(marketOf(r)), side = r.side === "SHORT" ? -1 : 1;
    const level = p => !isNum(p) ? null : fut ? entry * (1 + side * p / 100) : entry * (1 + p / 100) / (1 - spread / 200);
    const rule = rulesOf(marketOf(r))[exitOf(r)] || {}, tp = r.tp_pct ?? rule.tp_pct, sl = r.sl_pct ?? rule.sl_pct;
    return { id: r.trade_id, fut, side, row: r, name: fut ? sideOf(r) + " " + r.symbol : optionName(r.symbol), strategy: `${stratName(stratOf(r))}, ${exitShort(exitOf(r)).toLowerCase()}`, symbol: r.symbol, entry, spread, tp, sl, target: level(tp), stop: r.stop_price ?? level(sl), trailing: isNum(r.stop_price), liq: r.liq_price, start: Date.parse(r.entry_ts_utc) / 1000,
      held: r.bars_held ?? 0, max: "max_hold_bars" in r ? r.max_hold_bars : rule.max_hold_bars, pnl: exit ? r.pnl_pct : r.last_pnl_pct, exit };
  };
  const good = t => t.symbol && isNum(t.entry) && isNum(t.start);
  const open = state.positions.filter(inMarket).map(p => build(p, null)).filter(good);
  const closed = state.rows.filter(r => inMarket(r) && r.status === "CLOSED" && r.timeframe === tfOf(state.market))
    .map(r => build(r, { at: r.t / 1000, price: r.exit_price, reason: EXITS[r.exit_reason] || r.exit_reason || "Closed" })).filter(good);
  return [...open.sort((a, b) => b.start - a.start), ...closed.sort((a, b) => b.exit.at - a.exit.at).slice(0, 100)];
}

function syncTrades() {
  const list = allTrades(), box = $("trade-pick");
  const now = list.find(t => t.id === tc.picked) || list[0] || null;
  $("trade-body").hidden = !now; $("trade-empty").hidden = !!now; box.parentElement.hidden = !now;
  box.replaceChildren(...[["Open", list.filter(t => !t.exit)], ["Closed", list.filter(t => t.exit)]].filter(g => g[1].length).map(([name, ts]) =>
    el("optgroup", { label: name }, ...ts.map(t => el("option", { value: t.id }, `${t.strategy}: ${t.name}, opened ${clock(t.start, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" })}${t.exit && isNum(t.pnl) ? " (" + signed(t.pnl) + ")" : ""}`)))));
  $("trade-title").textContent = isFut(state.market) ? "Futures trade chart" : "Option trade chart";
  $("trade-note").textContent = state.market === "hourly"
    ? state.coin + " price. There is no target: the stop starts 4 ATR away and follows the best price 8 ATR behind, once an hour. For a closed trade the line shows the final stop. Final PnL includes fees, GST and funding."
    : state.market === "futures"
    ? state.coin + " price. Target and stop trigger as soon as a candle touches them. If one candle touches both, the bot counts the stop, the worse result. Final PnL includes fees, GST and funding."
    : "Mark price of the option. The bot checks target and stop only when a 5-minute candle closes, so a quick touch in between does not close the trade, and the final PnL can be past the line.";
  if (!now) { tc.trade = null; tc.token++; return; } // the new token drops any load still running
  box.value = now.id;
  const changed = tc.trade?.id !== now.id, closedNow = !changed && !tc.trade.exit && now.exit;
  tc.trade = now;
  if (changed || closedNow) { tc.token++; tc.done = null; if (changed) tradeSeries.setData([]); drawLevels(); loadTrade(true).catch(e => console.warn(e)); }
}

function drawLevels() {
  tc.levels.forEach(l => tradeSeries.removePriceLine(l)); tc.levels = [];
  const t = tc.trade; if (!t) return;
  const line = (price, title, color, style) => tc.levels.push(tradeSeries.createPriceLine({ price, title, color: css(color), lineWidth: 2, lineStyle: style, axisLabelVisible: true }));
  tradeSeries.applyOptions({ priceFormat: { type: "price", precision: places(), minMove: places() === 2 ? 0.05 : 0.1 } });
  if (isNum(t.liq)) line(t.liq, "Liquidation", "--ink2", LC.LineStyle.Dotted);
  if (isNum(t.target)) line(t.target, "TP " + pctOf(t, t.tp), "--good", LC.LineStyle.Dashed);
  line(t.entry, "Entry", "--series", LC.LineStyle.Solid);
  if (isNum(t.stop)) line(t.stop, t.trailing ? "Stop" : "SL " + pctOf(t, t.sl), "--bad", LC.LineStyle.Dashed);
}

async function loadTrade(reset) {
  const t = tc.trade; if (!t || tc.done === t.id + tc.tf) return;
  const token = tc.token, step = FRAMES[tc.tf], now = Date.now() / 1000, end = t.exit ? Math.min(now, t.exit.at + holdView() / 2) : now;
  const raw = await delta(`history/candles?resolution=${tc.tf}&symbol=${encodeURIComponent((t.fut ? "" : "MARK:") + t.symbol)}&start=${Math.floor(t.start - holdView())}&end=${Math.floor(end)}`);
  if (token !== tc.token) return;
  const bars = raw.filter(b => [b.time, b.open, b.high, b.low, b.close].every(isNum)).sort((a, b) => a.time - b.time);
  tradeSeries.setData(bars);
  if (t.exit && now > t.exit.at + holdView() / 2) tc.done = t.id + tc.tf; // finished trades stop refreshing
  // A trade happens at a candle's close, so mark the candle that ends at that moment
  const at = s => Math.floor((s - 1) / step) * step, buy = { position: "belowBar", shape: "arrowUp" }, sell = { position: "aboveBar", shape: "arrowDown" };
  const marks = [{ time: at(t.start), ...(t.side < 0 ? sell : buy), color: css("--series"), text: (t.fut ? sideOf(t.row) : "Buy") + " " + num(t.entry, places()) }];
  if (t.exit) marks.push({ time: at(t.exit.at), ...(t.side < 0 ? buy : sell), color: css("--ink2"), text: (t.fut ? "Close " : "Sell ") + num(t.exit.price, places()) });
  tradeMarks.setMarkers(bars.length ? marks : []);
  if (reset) tradeChart.timeScale().fitContent();
  renderTradeStats(t.exit ? null : live.held[t.symbol] ?? bars.at(-1)?.close);
}

function renderTradeStats(mark) {
  const t = tc.trade, item = (l, v, c, s) => el("div", { class: "gate" }, el("span", { class: "sub" }, l), el("b", { class: c || "" }, v), el("span", { class: "sub" }, s || ""));
  const pnl = t.exit ? t.pnl : isNum(mark) ? gainAt(t.row, mark) : t.pnl;
  const left = Math.round((t.start + t.max * FRAMES[tfOf(state.market)] - Date.now() / 1000) / 60);
  const gap = v => isNum(mark) ? num(Math.abs(v / mark - 1) * 100, t.fut ? 2 : 1) + "% away" : "";
  $("trade-stats").replaceChildren(
    item(t.exit ? "Final PnL" : "PnL now", signed(pnl), pnl < 0 ? "no" : "ok", t.exit ? t.exit.reason : t.fut ? "after fees, if closed now" : "if sold now"),
    item("Entry price", num(t.entry, places()), "", clock(t.start, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" })),
    t.exit ? item("Exit price", num(t.exit.price, places()), "", clock(t.exit.at, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" })) : item("Mark price", num(mark, places()), "", "live"),
    item("Target (TP)", isNum(t.target) ? num(t.target, places()) : "None", "", !isNum(t.target) ? (t.trailing ? "the trailing stop closes it" : "closes at the time limit") : t.exit ? pctOf(t, t.tp) : pctOf(t, t.tp) + ", " + gap(t.target)),
    item("Stop loss (SL)", isNum(t.stop) ? num(t.stop, places()) : "None", "", !isNum(t.stop) ? "can lose more" : t.trailing ? (t.exit ? "final stop" : "follows the price, " + gap(t.stop)) : t.exit ? pctOf(t, t.sl) : pctOf(t, t.sl) + ", " + gap(t.stop)),
    ...(isNum(t.liq) ? [item("Margin", "$" + num(t.row.margin_usd), "", `${t.row.contracts} contracts at ${t.row.leverage}x`),
      item(t.exit ? "PnL (USD)" : "PnL now (USD)", usd(pnl / 100 * t.row.notional_usd), pnl < 0 ? "no" : "ok", signed(pnl * t.row.leverage) + " on margin"),
      item("Liquidation price", num(t.liq, places()), "", t.exit ? "" : gap(t.liq))] : []),
    !t.exit && !t.max ? item("Time limit", "None", "", "only target or stop closes it") : t.exit ? item("Held for", span(t.held * FRAMES[tfOf(state.market)] / 60)) : item("Time limit", left > 0 ? span(left) + " left" : "Reached", "", left > 0 ? "then the bot closes it" : "closes at the bot's next run"));
}

function showTrade(id) {
  tc.picked = id;
  if (live.view !== "market") $("tabs").querySelector("[data-view=market]").click();
  syncTrades();
  $("trade-card").scrollIntoView({ behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth", block: "start" });
}
const chartButton = r => { const b = el("button", { type: "button", class: "small", "aria-label": "Show chart for " + sideOf(r) + " " + (r.symbol || "") }, "Chart"); b.onclick = () => showTrade(r.trade_id); return b; };

function themeTrade() { applyChartTheme(tradeChart, tradeSeries); drawLevels(); tc.done = null; loadTrade().catch(() => {}); }
$("trade-pick").onchange = e => { tc.picked = e.target.value; syncTrades(); };
function setTradeFrame(k) {
  if (k === tc.tf) return;
  tc.tf = k; tc.token++; tc.done = null;
  for (const x of $("trade-tf").children) x.setAttribute("aria-pressed", String(x.textContent === k));
  loadTrade(true).catch(e => console.warn(e));
}
$("trade-tf").replaceChildren(...["1m", "5m", "15m", "1h"].map(k => {
  const b = el("button", { type: "button", "aria-pressed": String(k === tc.tf) }, k);
  b.onclick = () => setTradeFrame(k);
  return b;
}));
themeTrade();
