"use strict";
// The Bot team page: specialist bots and the Master bot that combines them
const TEAM_STEP = 4 * 3600;
const teamCells = { bots: [], coins: [] };
let teamCurve = { key: "", points: [] };

// A bot's PnL now: saved PnL, the move since its last decision, and that decision's trading cost
function teamPnl(k) {
  const now = teamState(), { symbols, capital_usd: cap } = state.cfg.team, w = now.weights[k] || [];
  let sum = now.pnl_usd[k] - (now.due_cost?.[k] || 0) * cap;
  for (let i = 0; i < symbols.length; i++) if (w[i]) { const p = sc.quotes[symbols[i]]?.last; if (!isNum(p)) return null; sum += w[i] * cap * (p / now.prices[symbols[i]] - 1); }
  return sum;
}
// A bot's trades: how many it took and closed, and how many of the open ones are in profit at the live price
function teamTrades(k) {
  const now = teamState(), book = now.trades?.[k], { symbols, capital_usd: cap } = state.cfg.team; if (!book) return null;
  const open = Object.entries(book.open), up = open.filter(([s, usd]) => { const w = now.weights[k][symbols.indexOf(s)], p = sc.quotes[s]?.last; return usd + (isNum(p) ? w * cap * (p / now.prices[s] - 1) : 0) > 0; }).length;
  return { taken: book.closed + open.length, closed: book.closed, won: book.won, open: open.length, up };
}
const winRate = t => t?.closed ? pct(t.won / t.closed * 100, 0) : "–";
const inProfit = t => t?.open ? `${t.up} of ${t.open} (${pct(t.up / t.open * 100, 0)})` : "–";
function teamLive() {
  const now = teamState(); if (!now || !$("team-tiles").children.length) return;
  const cap = state.cfg.team.capital_usd, master = teamPnl("master"), saved = Date.parse(now.at_utc) / 1000, left = saved + TEAM_STEP - nowSec();
  const put = (node, v, text = usd(v)) => { node.textContent = isNum(v) ? text : "–"; node.className = tone(v); };
  put($("team-worth"), 0, isNum(master) ? "$" + num(cap + master) : "–"); put($("team-pnl"), master);
  const since = isNum(master) ? master - now.pnl_usd.master : null; put($("team-since"), since);
  $("team-sum").textContent = isNum(master) ? `Master PnL ${usd(master)} = ${usd(now.pnl_usd.master)} before the last decision, and ${usd(since)} from these positions since then. Fees are included.` : "";
  $("team-next").textContent = left > 0 ? `${Math.floor(left / 3600)}:${String(Math.floor(left / 60) % 60).padStart(2, "0")}:${String(Math.floor(left % 60)).padStart(2, "0")}` : "Due now";
  $("team-next-note").textContent = left > 0 ? "at " + hhmm(saved + TEAM_STEP) + ", shown after the bot's next run" : "arrives with the bot's next run, usually within an hour";
  for (const r of teamCells.bots) { put(r.pnl, teamPnl(r.k)); r.up.textContent = inProfit(teamTrades(r.k)); }
  $("team-up").textContent = inProfit(teamTrades("master"));
  for (const r of teamCells.coins) {
    const p = sc.quotes[r.s]?.last; if (!isNum(p)) continue;
    const move = p / now.prices[r.s] - 1; r.price.textContent = scoutPrice(p); put(r.move, Math.sign(r.w) * move * 100, signed(move * 100)); put(r.pnl, r.w * cap * move);
  }
}
// The Master's PnL between decisions, rebuilt from its saved positions and price candles
async function loadTeamCurve() {
  const now = teamState(); if (!now || live.view !== "team") return;
  const start = Date.parse(now.started_utc), byStep = new Map(state.rows.filter(r => r.market === "team" && r.t >= start && r.holdings).map(r => [r.t / 1000, r])), steps = [...byStep.values()].sort((a, b) => a.t - b.t);
  if (!steps.length) return;
  const age = (Date.now() - start) / 864e5, [name, size] = age < 4 ? ["5m", 300] : age < 14 ? ["15m", 900] : ["1h", 3600], from = Math.max(start / 1000, nowSec() - 1800 * size), coins = [...new Set(steps.flatMap(r => Object.keys(r.holdings)))], closes = {};
  await pool(coins, 6, async c => { closes[c] = new Map((await delta(`history/candles?resolution=${name}&symbol=${c}&start=${Math.floor(from - 2 * TEAM_STEP)}&end=${Math.floor(nowSec())}`)).map(b => [b.time + size, +b.close])); });
  // The last known price at a time, for hours without trades
  const at = (c, t) => { for (let k = 0; k < 48; k++) { const p = closes[c].get(t - k * size); if (p) return p; } return null; }, points = [], cap = state.cfg.team.capital_usd;
  steps.forEach((r, i) => {
    const t0 = r.t / 1000, end = Math.min(steps[i + 1] ? steps[i + 1].t / 1000 : Infinity, nowSec() - 1), held = Object.entries(r.holdings).map(([c, w]) => [c, w, at(c, t0)]);
    if (end < from) return;
    const worth = t => r.pnl_usd.master + held.reduce((a, [c, w, p]) => { const q = at(c, t); return p && q ? a + w * cap * (q / p - 1) : a; }, 0);
    // Costs of a finished step: the part of its saved result that prices do not explain. The current step's cost is known
    const cost = steps[i + 1] ? worth(steps[i + 1].t / 1000) - steps[i + 1].pnl_usd.master : now.due_cost.master * cap;
    for (let t = t0; t < end; t += size) points.push({ x: t * 1000, y: worth(t) - (t > t0 ? cost : 0) });
  });
  teamCurve = { key: now.at_utc, points }; drawTeamCurve();
}
function drawTeamCurve() {
  const now = teamPnl("master"), points = [...teamCurve.points]; if (isNum(now) && points.length) points.push({ x: Date.now(), y: now });
  const card = lineChart("Master paper PnL", "US dollars since the start, up to now", points, usd), old = $("team-charts").firstElementChild;
  if (old) old.replaceWith(card); else $("team-charts").append(card);
  card.draw?.();
}
const teamState = () => state.positions.find(p => p.market === "team");
const perYear = s => s ? signed(s.per_year_pct) : "–";
const inTest = s => !s ? "–" : s.low > 0 ? "Profitable in test" : s.high < 0 ? "Losing" : "Not proven";

function until(t) {
  const h = Math.max(0, Math.round((t - Date.now()) / 36e5));
  return h < 48 ? `in ${h} hours` : `in ${Math.round(h / 24)} days`;
}

function renderTeam() {
  const cfg = state.cfg.team, now = teamState(), tests = state.tests.team?.bots || {};
  if (!cfg || !now) { $("team-now").replaceChildren(el("p", { class: "empty" }, "The bot team starts with the next run of the bot.")); return; }
  const cap = cfg.capital_usd, master = now.weights.master, long = master.filter(w => w > 0).reduce((a, b) => a + b, 0), shorts = -master.filter(w => w < 0).reduce((a, b) => a + b, 0);
  const net = long - shorts, next = [...cfg.events, ...(now.week || [])].map(e => ({ ...e, t: Date.parse(e.at_utc) })).filter(e => e.t > Date.now()).sort((a, b) => a.t - b.t)[0];
  const mood = Object.entries(now.fear || {}).at(-1)?.[1], moodName = mood <= 25 ? "extreme fear" : mood < 45 ? "fear" : mood <= 55 ? "neutral" : mood < 75 ? "greed" : "extreme greed";
  const muted = Object.entries(now.trust).filter(([, v]) => !v).map(([k]) => cfg.bots[k]);
  $("team-now").replaceChildren(el("div", {}, el("p", { class: "sub" }, "Master bot, decision of " + time(now.at_utc) + ". It decides again every 4 hours."),
    el("p", { class: "verdict" }, long + shorts < 0.01 ? "Staying out" : `${net > 0.2 * (long + shorts) ? "Leaning long" : net < -0.2 * (long + shorts) ? "Leaning short" : "Balanced"}: $${num(long * cap, 0)} long, $${num(shorts * cap, 0)} short`),
    el("p", { class: "sub" }, `On $${num(cap, 0)} of paper capital.` + (isNum(mood) ? ` Fear & Greed index: ${mood} of 100, ${moodName}.` : "") + (muted.length ? " Muted for losing: " + muted.join(", ") + "." : ""))));
  const mine = teamTrades("master");
  $("team-tiles").replaceChildren(
    kpi("Account value", el("span", { id: "team-worth" }, "–"), "started with $" + num(cap, 0)),
    kpi("Master PnL", el("span", { id: "team-pnl" }, "–"), "after fees, since " + time(now.started_utc)),
    kpi("Since last decision", el("span", { id: "team-since" }, "–"), "made at " + hhmm(Date.parse(now.at_utc) / 1000)),
    kpi("Trades taken", mine ? String(mine.taken) : "–", mine ? `${mine.closed} closed, ${mine.open} open` : ""),
    kpi("Win rate", winRate(mine), mine?.closed ? `${mine.won} of ${mine.closed} closed trades won` : "no trade has closed yet"),
    kpi("Open in profit", el("span", { id: "team-up" }, "–"), "at the live price, after fees"),
    kpi("Next decision", el("span", { id: "team-next" }, "–"), el("span", { id: "team-next-note" }, "")),
    kpi("Next big event", next ? until(next.t) : "–", next ? next.name + ", " + time(next.t) : "none scheduled"));
  teamCells.bots = []; teamCells.coins = [];
  const slot = (list, base, k) => { let r = list.find(x => x.key === base.key); if (!r) list.push(r = { ...base }); return r[k] = el("span", {}, "–"); };
  const rows = Object.keys(cfg.bots).map(k => ({ k, w: now.weights[k] || [], test: tests[k] }));
  const lean = w => { const l = w.filter(x => x > 0).length, s = w.filter(x => x < 0).length; return l + s ? `${l} long, ${s} short` : "Out"; };
  const all = [{ k: "master", w: master, test: tests.master }, ...rows], name = ["Bot", r => r.k === "master" ? el("b", {}, "Master (all together)") : cfg.bots[r.k]], live = k => r => slot(teamCells.bots, { key: r.k, k: r.k }, k);
  $("team-bots").replaceChildren(table([name, ["PnL now", live("pnl"), 1], ["Trades taken", r => teamTrades(r.k)?.taken ?? "–", 1], ["Closed", r => teamTrades(r.k)?.closed ?? "–", 1], ["Win rate", r => winRate(teamTrades(r.k)), 1], ["Open in profit", live("up"), 1],
    ["Coins now", r => lean(r.w), 1], ["Trust", r => r.k === "master" ? "–" : r.k === "random" ? "Not used" : now.trust[r.k] ? pct(now.trust[r.k] * 100, 0) : "Muted", 1]], all, "No bots configured"));
  const past = f => r => r.k === "news" ? "No past data" : r.test ? f(r.test) : "–";
  $("team-tests").replaceChildren(table([name, ["2024–25, per year", past(t => perYear(t.design)), 1], ["2026, per year", past(t => perYear(t.unseen)), 1], ["Likely range, 2026", past(t => signed(t.unseen.low) + " to " + signed(t.unseen.high)), 1], ["Worst drop, 2026", past(t => pct(t.unseen.worst_drop_pct, 0)), 1], ["Verdict, 2026", r => r.k === "news" ? "Untested" : inTest(r.test?.unseen)]], all, "No backtest yet"));
  $("team-note").textContent = "Position sizes are smaller for coins that move more. The last column shows the bots that agree with the Master on that coin.";
  const held = cfg.symbols.map((s, i) => ({ s, i, w: master[i] })).filter(r => Math.abs(r.w) * cap >= 1).sort((a, b) => Math.abs(b.w) - Math.abs(a.w));
  const agree = r => Object.keys(now.trust).filter(k => now.trust[k] && Math.sign(now.views[k]?.[r.i] || 0) === Math.sign(r.w) && Math.abs(now.views[k][r.i]) > 0.02).map(k => cfg.bots[k]).join(", ") || "–";
  $("team-open").replaceChildren(table([["Coin", r => short(r.s)], ["Side", r => sideTag({ d: r.w })], ["Size (USD)", r => "$" + num(Math.abs(r.w) * cap, 0), 1], ["Price at decision", r => scoutPrice(now.prices[r.s]), 1], ...[["Price now", "price"], ["Move", "move"], ["PnL (USD)", "pnl"]].map(([name, k]) => [name, r => slot(teamCells.coins, { key: r.s, s: r.s, w: r.w }, k), 1]), ["Bots that agree", agree]], held, "The Master holds nothing right now."));
  const curve = (state.tests.team?.master_curve_pct || []).map(([d, y]) => ({ x: d * 1000, y, l: new Date(d * 1000).toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" }) }));
  const test = lineChart("Master in the backtest", "Percent of capital. The bots were designed on 2024–25; 2026 is new to them", curve, signed);
  $("team-charts").replaceChildren(el("div"), test); drawTeamCurve(); test.draw?.(); teamLive();
  loadTeamCurve().catch(e => console.warn(e));
}
