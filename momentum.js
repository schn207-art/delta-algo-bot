"use strict";
// The Momentum page: one weekly decision per coin, from its 28-day change
const momState = () => state.positions.find(p => p.market === "momentum");
const MOM_EXITS = { SL: "Emergency stop", TURNED: "28-day trend turned" };
let momRows = [];

// Value now: what the position made since the bot last saved, and in total after closing costs
function momNow(t) {
  const q = sc.quotes[t.s], out = t.d > 0 ? q?.bid : q?.ask; if (!isNum(out)) return {};
  const move = t.q * (out - t.p);
  return { price: q.last, move, made: t.made + move - futuresFee() / 100 * Math.abs(t.q) * out };
}
function momLive() {
  const now = momState(), cfg = state.cfg?.momentum; if (!now || !cfg || !$("mom-kpis")) return;
  const marks = now.open.map(momNow), ready = marks.every(m => isNum(m.move)), worth = now.worth + (ready ? marks.reduce((a, m) => a + m.move, 0) : 0);
  const longs = now.open.filter(t => t.d > 0).length;
  $("mom-kpis").replaceChildren(
    kpi("Account value", "$" + num(worth, 0), "started with $" + num(cfg.capital_usd, 0)),
    kpi("Total PnL", usd(worth - cfg.capital_usd), signed((worth / cfg.capital_usd - 1) * 100), tone(worth - cfg.capital_usd)),
    kpi("Open trades", num(now.open.length, 0), now.open.length ? `${longs} long, ${now.open.length - longs} short` : "waiting for Monday"),
    kpi("Closed trades", num(now.trades, 0), now.trades ? pct(now.wins / now.trades * 100, 0) + " won" : "none yet"),
    kpi("Next weekly change", time(now.next_change * 1000), "every Monday, 05:30 IST"));
  for (const r of momRows) {
    const n = momNow(r.t); r.price.textContent = scoutPrice(n.price); r.made.textContent = usd(n.made); r.made.className = tone(n.made);
    r.room.textContent = isNum(n.price) ? pct(r.t.d * (1 - r.t.sl / n.price) * 100, 0) : "–";
  }
}
function renderMomentum() {
  const cfg = state.cfg.momentum, now = momState(), test = state.tests.momentum;
  $("mom-body").hidden = !now; $("mom-wait").hidden = !!now; if (!cfg || !now) return;
  $("mom-rule").textContent = `Every Monday it checks each coin's price against ${cfg.lookback_days} days earlier. Higher: it holds a long. Lower: it holds a short. Coins that swing more get a smaller size, and all trades together are never larger than the account when they are set.`;
  $("mom-risk").textContent = `If a coin moves ${cfg.stop_pct}% against the bot after the weekly change, it is closed and waits for the next Monday. This stop is for emergencies only: tighter stops earned less in the tests. There is no profit target.`;
  momRows = [];
  const cell = (t, k) => { const n = el("span"); (momRows.find(r => r.t === t) || momRows[momRows.push({ t }) - 1])[k] = n; return n; };
  $("mom-open").replaceChildren(table([["Coin", t => short(t.s)], ["Side", sideTag], ["28-day change", t => signed(t.change), 1], ["Opened", t => time(t.t * 1000)], ["Size (USD)", t => "$" + num(Math.abs(t.q) * t.p, 0), 1], ["Average entry", t => scoutPrice(t.e), 1], ["Price", t => cell(t, "price"), 1],
    ["Stop", t => scoutPrice(t.sl), 1], ["Room to stop", t => cell(t, "room"), 1], ["Funding", t => usd(-t.fund), 1], ["PnL (USD)", t => cell(t, "made"), 1]], now.open, `No open trades. The first ones open at the weekly change, ${time(now.next_change * 1000)}.`));
  $("mom-stopped").textContent = now.stopped.length ? "Stopped out, waiting for Monday: " + now.stopped.map(short).join(", ") + "." : "";
  const view = Object.entries(now.view).map(([s, v]) => ({ s, ...v })).sort((a, b) => b.change - a.change);
  $("mom-view").replaceChildren(table([["Coin", v => short(v.s)], ["28-day change", v => coloured(v.change, signed(v.change)), 1], ["Would hold", v => v.d ? sideTag(v) : "–"], ["Share of account", v => pct(v.share, 1), 1]], view, "No prices yet."));
  const closed = state.rows.filter(r => r.market === "momentum" && r.t >= Date.parse(now.started_utc)).reverse();
  $("mom-closed").replaceChildren(table([["Closed", r => time(r.t)], ["Coin", r => short(r.symbol)], ["Side", r => sideTag({ d: r.side === "LONG" ? 1 : -1 })], ["Entry", r => scoutPrice(r.entry_price), 1], ["Exit", r => scoutPrice(r.exit_price), 1], ["Held", r => heldFor((r.t - Date.parse(r.entry_ts_utc)) / 60000), 1],
    ["Closed by", r => MOM_EXITS[r.exit_reason] || r.exit_reason], ["Costs", r => usd(-r.costs_usd - r.funding_usd), 1], ["PnL (USD)", r => coloured(r.pnl_usd, usd(r.pnl_usd)), 1]], closed.slice(0, 200), "No closed trades yet."));
  const cards = [lineChart("Account value", "Paper dollars, once a day", now.curve.map(([d, y]) => ({ x: d * 1000, y })), v => "$" + num(v, 0))];
  if (test?.binance) {
    const day = d => new Date(d * 1000).toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" });
    $("mom-test").replaceChildren(table([["Period", r => r.l], ["Trades", r => num(r.trades, 0), 1], ["Won", r => pct(r.win_rate, 0), 1], ["Stops hit", r => num(r.stops, 0), 1], ["Per year", r => coloured(r.per_year_pct, signed(r.per_year_pct)), 1], ["Likely range", r => `${signed(r.low)} to ${signed(r.high)}`, 1], ["Worst day", r => signed(r.worst_day_pct), 1], ["Worst fall", r => pct(r.worst_drop_pct, 0), 1]],
      [{ l: "2020–23, Binance prices", ...test.binance.early }, { l: "2024–26, Binance prices", ...test.binance.late }, { l: "May 2024 to Dec 2026, Delta prices", ...test.delta }], ""));
    cards.push(lineChart("Backtest, 2020 to 2026", "Percent of the account, Binance prices", test.binance.curve.map(([d, y]) => ({ x: d * 1000, y, l: day(d) })), signed));
  }
  $("mom-charts").replaceChildren(...cards); cards.forEach(c => c.draw && c.draw()); momLive();
}
