"use strict";
// The High-risk scouts page: many small trades that collect data
function renderScouts() {
  const cfg = state.cfg.scout, now = state.positions.find(p => p.market === "scout"), test = state.tests.scout;
  if (!cfg || !now) { $("scout-now").replaceChildren(el("p", { class: "empty" }, "The scouts start with the next run of the bot.")); return; }
  const cells = Object.entries(now.totals).flatMap(([s, x]) => Object.entries(x).map(([k, v]) => ({ s, k, ...v })));
  const add = (rows, f) => rows.reduce((a, r) => a + r[f], 0), n = add(cells, "n"), won = add(cells, "won"), money = add(cells, "usd"), liq = add(cells, "liq");
  const hours = (Date.parse(now.at_utc) - Date.parse(now.started_utc)) / 36e5;
  $("scout-now").replaceChildren(el("div", {}, el("p", { class: "sub" }, "Last candle checked " + time(now.at_utc) + (now.paused ? ". New trades are paused: the data folder is full" : "")),
    el("p", { class: "verdict" }, `${num(n, 0)} trades collected, ${num(now.open_count, 0)} open`),
    el("p", { class: "sub" }, `Each trade puts up $${cfg.margin_usd} of paper margin at up to 50x. The aim is data, not profit: fees alone cost about 6% of margin per trade, so expect the total to fall.`)));
  const tile = (l, v, s) => el("div", {}, el("span", { class: "sub" }, l), el("b", {}, v), el("span", { class: "sub" }, s));
  $("scout-tiles").replaceChildren(
    tile("Trades per day", hours >= 1 ? num(n / hours * 24, 0) : "–", test ? "backtest: about " + num(test.trades_per_day, 0) : ""),
    tile("Win rate", n ? pct(won / n * 100, 0) : "–", num(won, 0) + " won, " + num(n - won, 0) + " lost"),
    tile("Total PnL", n ? usd(money) : "–", "paper dollars, since " + time(now.started_utc)),
    tile("Liquidated", n ? pct(liq / n * 100, 1) : "–", num(liq, 0) + " trades"));
  const rows = Object.keys(cfg.strategies), rules = Object.keys(cfg.exit_rules), short = k => cfg.exit_rules[k].name.split(":")[0];
  const got = (s, k) => now.totals[s]?.[k], avg = (s, k) => { const v = got(s, k); return v ? signed(v.margin_pct / v.n) : "–"; };
  $("scout-ideas").replaceChildren(table([["Idea", s => cfg.strategies[s]], ["Paper trades", s => num(add(rules.map(k => got(s, k)).filter(Boolean), "n"), 0), 1],
    ...rules.map(k => [short(k) + ", paper", s => avg(s, k), 1]), ...rules.map(k => [short(k) + ", backtest", s => s === "news" ? "No past data" : signed(test?.strategies?.[s]?.[k]?.avg_margin_pct), 1])], rows, "No ideas configured"),
    el("p", { class: "sub" }, Object.values(cfg.exit_rules).map(r => r.name).join(". ") + "."));
  $("scout-news").replaceChildren(table([["Published", h => time(h.at * 1000)], ["Score", h => h.score > 0 ? "Good" : h.score < 0 ? "Bad" : "Neutral"], ["Headline", h => h.title]], (now.headlines || []).slice(0, 12), "No headlines loaded"));
  $("scout-trades").replaceChildren(table([["Closed", r => time(r.ts_utc)], ["Idea", r => cfg.strategies[r.s] || r.s], ["Exit rule", r => cfg.exit_rules[r.x] ? short(r.x) : r.x], ["Coin", r => r.c], ["Side", r => r.d > 0 ? "Long" : "Short"], ["Held", r => r.m < 60 ? r.m + " min" : num(r.m / 60, 1) + " h", 1],
    ["Reason", r => EXITS[r.r] || r.r], ["PnL on margin", r => signed(r.g), 1], ["PnL (USD)", r => usd(r.u), 1]], JSON.parse(now.recent || "[]"), "No closed trades yet"));
}
