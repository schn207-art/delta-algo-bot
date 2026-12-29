"use strict";
// The Pro trader page: one careful bot that needs several reasons to agree and limits its loss per day
const proState = () => state.positions.find(p => p.market === "pro");
const PRO_SETUPS = { break: "Broke yesterday's range", hold: "Held a key level" };
const PRO_WHY = { TREND: "Against the big trend", NO_CONFIRM: "No new money coming in", CROWDED: "Funding too extreme", STOP_SIZE: "Stop would be too close or too far", EVENT: "Big event coming", POSITION_OPEN: "Already in this coin", FULL: "Enough trades open", RISK_ROOM: "Would risk more than the daily limit", DAY_LIMIT: "Daily loss limit reached", LONG: "Opened a long", SHORT: "Opened a short" };
const PRO_EXITS = { ...EXITS, TIME_STOP: "Time limit (3 days)", DAY_LIMIT: "Daily loss limit" };
const PRO_TEXT = { break: "price breaks above yesterday's high", hold: "price tests a key level and holds" };
const PRO_CONFIRM = { none: "", volume: "volume is high", oi: "new money is coming in (open interest is growing)", either: "volume is high or open interest is growing", both: "volume is high and open interest is growing" };

// Value now: price move at the live price, less the cost of closing
function proNow(t) {
  const q = sc.quotes[t.s], out = t.d > 0 ? q?.bid : q?.ask; if (!isNum(out)) return {};
  const move = t.d * (out / t.e - 1) * t.usd;
  return { price: q.last, made: move - futuresFee() / 100 * t.usd * out / t.e - t.fee - t.fund, value: move };
}
function proLive() {
  const now = proState(), cfg = state.cfg?.pro; if (!now || !cfg || !$("pro-kpis")) return;
  const marks = now.open.map(proNow), ready = marks.every(m => isNum(m.value)), worth = ready ? now.equity + marks.reduce((a, m) => a + m.value, 0) : now.worth;
  const day = (worth / now.day_start - 1) * 100, fresh = Math.floor(nowSec() / 86400) === now.day;
  $("pro-kpis").replaceChildren(
    kpi("Account value", "$" + num(worth, 0), "started with $" + num(cfg.capital_usd, 0)),
    kpi("Total PnL", usd(worth - cfg.capital_usd), signed((worth / cfg.capital_usd - 1) * 100), tone(worth - cfg.capital_usd)),
    kpi(fresh ? "Today" : "Last saved day", signed(day), now.halt ? "Loss limit reached" : `limit: −${cfg.day_stop_pct}% pause, −${cfg.day_close_pct}% close all`, tone(day)),
    kpi("Open trades", `${now.open.length} of ${cfg.max_open}`, ready ? usd(marks.reduce((a, m) => a + m.made, 0)) + " if closed now" : ""),
    kpi("Closed trades", num(now.trades, 0), now.trades ? pct(now.wins / now.trades * 100, 0) + " won" : "none yet"));
  for (const r of proRows) { const n = proNow(r.t); r.price.textContent = scoutPrice(n.price); r.made.textContent = usd(n.made); r.made.className = tone(n.made); r.risk.textContent = isNum(n.made) ? `${n.made > 0 ? "+" : n.made < 0 ? "−" : ""}${num(Math.abs(n.made / r.t.risk))}x` : "–"; }
}
let proRows = [];
function renderPro() {
  const cfg = state.cfg.pro, now = proState(), test = state.tests.pro;
  $("pro-body").hidden = !now; $("pro-wait").hidden = !!now; if (!cfg || !now) return;
  const confirm = PRO_CONFIRM[cfg.confirm];
  $("pro-rule").textContent = `Buys when a coin is in an up trend, Bitcoin is not falling, ${cfg.setups.map(k => PRO_TEXT[k]).join(" or ")}${confirm ? ", and " + confirm : ""}. Sells short on the mirror image. It checks every hour.`;
  $("pro-risk").textContent = `Each trade risks ${cfg.risk_pct}% of the account. The stop follows the coin's own volatility, the target is ${cfg.exit} times the risk, and a trade lasts 3 days at most. Days start at 05:30 IST.`;
  proRows = [];
  const cell = (t, k) => { const n = el("span"); (proRows.find(r => r.t === t) || proRows[proRows.push({ t }) - 1])[k] = n; return n; };
  $("pro-open").replaceChildren(table([["Coin", t => short(t.s)], ["Side", sideTag], ["Reason", t => PRO_SETUPS[t.setup]], ["Opened", t => time(t.t * 1000)], ["Size (USD)", t => "$" + num(t.usd, 0), 1], ["Entry", t => scoutPrice(t.e), 1], ["Price", t => cell(t, "price"), 1], ["Stop", t => scoutPrice(t.sl), 1], ["Target", t => scoutPrice(t.tp), 1],
    ["Open interest, 24 h", t => signed(t.f.oi24), 1], ["PnL (USD)", t => cell(t, "made"), 1], ["PnL vs risk", t => cell(t, "risk"), 1]], now.open, "No open trades. The bot is waiting until every reason agrees."));
  const up = Object.entries(now.trends), names = v => up.filter(([, x]) => x === v).map(([s]) => short(s)).join(", ") || "none";
  $("pro-trends").replaceChildren(el("p", {}, el("b", { class: "ok" }, "Up: "), names(1)), el("p", {}, el("b", { class: "no" }, "Down: "), names(-1)), el("p", {}, el("b", {}, "Unclear: "), names(0)));
  $("pro-checks").replaceChildren(table([["Time", c => time(c.at * 1000)], ["Coin", c => short(c.s)], ["Decision", c => PRO_WHY[c.why] || c.why]], now.checks, "No coin has reached a key level yet."));
  const closed = state.rows.filter(r => r.market === "pro" && r.t >= Date.parse(now.started_utc)).reverse();
  $("pro-closed").replaceChildren(table([["Closed", r => time(r.t)], ["Coin", r => short(r.symbol)], ["Side", r => sideTag({ d: r.side === "LONG" ? 1 : -1 })], ["Reason", r => PRO_SETUPS[r.setup]], ["Entry", r => scoutPrice(r.entry_price), 1], ["Exit", r => scoutPrice(r.exit_price), 1], ["Held", r => heldFor((r.t - Date.parse(r.entry_ts_utc)) / 60000), 1], ["Closed by", r => PRO_EXITS[r.exit_reason] || r.exit_reason],
    ["Costs", r => usd(-r.costs_usd - r.funding_usd), 1], ["PnL (USD)", r => coloured(r.pnl_usd, usd(r.pnl_usd)), 1], ["PnL vs risk", r => (r.r_multiple > 0 ? "+" : r.r_multiple < 0 ? "−" : "") + num(Math.abs(r.r_multiple)) + "x", 1]], closed.slice(0, 100), "No closed trades yet."));
  const cards = [lineChart("Account value", "Paper dollars, once a day", now.curve.map(([d, y]) => ({ x: d * 1000, y })), v => "$" + num(v, 0))];
  if (test) {
    const line = (l, r) => ({ l, ...r }), day = d => new Date(d * 1000).toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" });
    $("pro-test").replaceChildren(table([["Period", r => r.l], ["Trades", r => num(r.trades, 0), 1], ["Won", r => pct(r.win_rate, 0), 1], ["Total", r => coloured(r.total_pct, signed(r.total_pct)), 1], ["Average trade vs risk", r => (r.avg_r > 0 ? "+" : "−") + num(Math.abs(r.avg_r), 3) + "x", 1], ["Random entries", r => (r.random_avg_r > 0 ? "+" : "−") + num(Math.abs(r.random_avg_r), 3) + "x", 1], ["Worst day", r => signed(r.worst_day_pct), 1], ["Worst fall", r => pct(r.worst_drop_pct, 0), 1]],
      [line("2024–25, used to choose the rules", test.design), line("2026, new to the bot", test.unseen)], ""));
    cards.push(lineChart("Backtest, 2026", "Percent of the account. The rules were fixed before this period was looked at", test.unseen.curve.map(([d, y]) => ({ x: d * 1000, y, l: day(d) })), signed));
  }
  $("pro-charts").replaceChildren(...cards); cards.forEach(c => c.draw && c.draw()); proLive();
}
