"use strict";
// The Bot team page: specialist bots and the Master bot that combines them
// The Master's PnL at the live price: saved PnL plus the move since its last decision
function teamLive() {
  const now = teamState(), box = $("team-pnl"); if (!now || !box) return;
  const cap = state.cfg.team.capital_usd, coins = state.cfg.team.symbols;
  if (!coins.every(c => isNum(sc.quotes[c]?.last))) return;
  const v = now.pnl_usd.master + coins.reduce((a, c, i) => a + now.weights.master[i] * cap * (sc.quotes[c].last / now.prices[c] - 1), 0);
  box.textContent = usd(v); box.className = tone(v);
}
const teamState = () => state.positions.find(p => p.market === "team");
const direction = v => v > 0.02 ? "Long" : v < -0.02 ? "Short" : "Out";
const perYear = s => s ? signed(s.per_year_pct) : "–";
const inTest = s => !s ? "–" : s.low > 0 ? "Profitable in test" : s.high < 0 ? "Losing" : "Not proven";

function until(t) {
  const h = Math.max(0, Math.round((t - Date.now()) / 36e5));
  return h < 48 ? `in ${h} hours` : `in ${Math.round(h / 24)} days`;
}

function renderTeam() {
  const cfg = state.cfg.team, now = teamState(), tests = state.tests.team?.bots || {};
  if (!cfg || !now) { $("team-now").replaceChildren(el("p", { class: "empty" }, "The bot team starts with the next run of the bot.")); return; }
  const cap = cfg.capital_usd, master = now.weights.master, long = master.filter(w => w > 0).reduce((a, b) => a + b, 0), short = -master.filter(w => w < 0).reduce((a, b) => a + b, 0);
  const net = long - short, next = [...cfg.events, ...(now.week || [])].map(e => ({ ...e, t: Date.parse(e.at_utc) })).filter(e => e.t > Date.now()).sort((a, b) => a.t - b.t)[0];
  const mood = Object.entries(now.fear || {}).at(-1)?.[1], moodName = mood <= 25 ? "extreme fear" : mood < 45 ? "fear" : mood <= 55 ? "neutral" : mood < 75 ? "greed" : "extreme greed";
  const muted = Object.entries(now.trust).filter(([, v]) => !v).map(([k]) => cfg.bots[k]);
  $("team-now").replaceChildren(el("div", {}, el("p", { class: "sub" }, "Master bot, decision of " + time(now.at_utc) + ". It decides again every 4 hours."),
    el("p", { class: "verdict" }, long + short < 0.01 ? "Staying out" : `${net > 0.2 * (long + short) ? "Leaning long" : net < -0.2 * (long + short) ? "Leaning short" : "Balanced"}: $${num(long * cap, 0)} long, $${num(short * cap, 0)} short`),
    el("p", { class: "sub" }, `On $${num(cap, 0)} of paper capital.` + (isNum(mood) ? ` Fear & Greed index: ${mood} of 100, ${moodName}.` : "") + (muted.length ? " Muted for losing: " + muted.join(", ") + "." : ""))));
  const tile = (l, v, s) => el("div", {}, el("span", { class: "sub" }, l), el("b", {}, v), el("span", { class: "sub" }, s));
  const t = tests.master, best = Object.entries(now.trust).sort((a, b) => b[1] - a[1])[0];
  $("team-tiles").replaceChildren(
    tile("Master PnL, live", el("span", { id: "team-pnl" }, usd(now.pnl_usd.master)), "paper, since " + time(now.started_utc)),
    tile("Test, 2026", perYear(t?.unseen), t ? "per year; 2024–25: " + perYear(t.design) : "no test yet"),
    tile("Most trusted bot", cfg.bots[best[0]], "trust " + pct(best[1] * 100, 0)),
    tile("Next big event", next ? until(next.t) : "–", next ? next.name + ", " + time(next.t) : "none scheduled"));
  const rows = Object.keys(cfg.bots).map(k => ({ k, w: now.weights[k] || [], test: tests[k] }));
  const lean = w => { const l = w.filter(x => x > 0).length, s = w.filter(x => x < 0).length; return l + s ? `${l} long, ${s} short` : "Out"; };
  $("team-bots").replaceChildren(table([["Bot", r => cfg.bots[r.k]], ["Trust", r => r.k === "random" ? "Not used" : now.trust[r.k] ? pct(now.trust[r.k] * 100, 0) : "Muted", 1], ["Coins now", r => lean(r.w), 1],
    ["Paper PnL", r => usd(now.pnl_usd[r.k]), 1], ["Test 2024–25, per year", r => r.k === "news" ? "No past data" : perYear(r.test?.design), 1], ["Test 2026, per year", r => r.k === "news" ? "No past data" : perYear(r.test?.unseen), 1],
    ["Likely range, 2026", r => r.test && r.k !== "news" ? signed(r.test.unseen.low) + " to " + signed(r.test.unseen.high) : "–", 1], ["Worst drop, 2026", r => r.test && r.k !== "news" ? pct(r.test.unseen.worst_drop_pct, 0) : "–", 1], ["Test verdict, 2026", r => r.k === "news" ? "Untested" : inTest(r.test?.unseen)]], rows, "No bots configured"));
  $("team-note").textContent = "Position sizes are smaller for coins that move more. The last column shows the bots that agree with the Master on that coin.";
  const held = cfg.symbols.map((s, i) => ({ s, i, w: master[i] })).filter(r => Math.abs(r.w) * cap >= 1).sort((a, b) => Math.abs(b.w) - Math.abs(a.w));
  const agree = r => Object.keys(now.trust).filter(k => now.trust[k] && Math.sign(now.views[k]?.[r.i] || 0) === Math.sign(r.w) && Math.abs(now.views[k][r.i]) > 0.02).map(k => cfg.bots[k]).join(", ") || "–";
  $("team-open").replaceChildren(table([["Coin", r => r.s], ["Side", r => direction(Math.sign(r.w))], ["Size (USD)", r => "$" + num(Math.abs(r.w) * cap, 0), 1], ["Price at decision", r => num(now.prices[r.s], now.prices[r.s] < 10 ? 4 : 2), 1], ["Bots that agree", agree]], held, "The Master holds nothing right now."));
  const live = state.rows.filter(r => r.market === "team" && isNum(r.pnl_usd?.master) && r.t >= Date.parse(now.started_utc)).map(r => ({ x: r.t, y: r.pnl_usd.master }));
  const curve = (state.tests.team?.master_curve_pct || []).map(([d, y]) => ({ x: d * 1000, y, l: new Date(d * 1000).toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" }) }));
  const cards = [lineChart("Master paper PnL", "US dollars since the start, after fees and funding", live, usd), lineChart("Master in the backtest", "Percent of capital. The bots were designed on 2024–25; 2026 is new to them", curve, signed)];
  $("team-charts").replaceChildren(...cards); cards.forEach(c => c.draw && c.draw()); teamLive();
}
