"use strict";
// The Learner page: the bot that scores every scout signal and learns from the results once a day
const learnerState = () => scoutState()?.learner;
const BAND_NAMES = ["Below −0.3%", "−0.3% to −0.2%", "−0.2% to −0.1%", "−0.1% to 0%", "Above 0% (taken)"];
const small = v => isNum(v) ? (v > 0 ? "+" : v < 0 ? "−" : "") + num(Math.abs(v), 3) + "%" : "–";
const goodSmall = v => coloured(v, small(v));
// The page scores trades it opened itself; the bot's own trades already carry a score
function scoreOf(t) {
  const w = learnerState()?.w; if (isNum(t.k)) return t.k;
  return w && t.t >= Date.parse(learnerState().started_utc) / 1000 ? LiveEngine.score(scoutCfg(), w, t) : null;
}
function renderLearner() {
  const me = learnerState(), cfg = scoutCfg()?.learner, test = state.tests.learner;
  $("learner-body").hidden = !me; $("learner-wait").hidden = !!me; if (!me || !cfg) return;
  const open = sc.open.map(t => ({ ...t, k: scoreOf(t) })).filter(t => isNum(t.k)).sort((a, b) => b.k - a.k), held = open.filter(t => t.k > cfg.min_score_pct);
  $("learner-kpis").replaceChildren(
    kpi("Signals scored", num(me.bands.reduce((a, b) => a + b[0], 0) + open.length, 0), "since " + time(me.started_utc)),
    kpi("Trades taken", num(me.n + held.length, 0), `${num(held.length, 0)} open now`),
    kpi("Closed PnL", me.n ? usd(me.usd) : "–", "paper, $20 margin per trade", tone(me.usd)),
    kpi("Win rate", me.n ? pct(me.won / me.n * 100, 0) : "–", me.n ? `${num(me.n, 0)} closed trades` : "none closed yet"),
    kpi("Learned up to", new Date(me.through).toLocaleDateString("en-IN", { day: "numeric", month: "short", timeZone: "UTC" }), "learns again after 05:30 IST"));
  $("learner-bands").replaceChildren(table([["Expected result", r => r.name], ["Live trades", r => num(r.live[0], 0), 1], ["Live average", r => r.live[0] ? goodSmall(r.live[1] / r.live[0]) : "–", 1], ["2026 test trades", r => num(r.test?.trades, 0), 1], ["2026 test average", r => goodSmall(r.test?.avg), 1]],
    BAND_NAMES.map((name, i) => ({ name, live: me.bands[i], test: test?.unseen.bands[i] })), ""));
  $("learner-open").replaceChildren(table([["Coin", t => short(t.c)], ["Side", sideTag], ["Idea", t => scoutIdea(t.s)], ["Exit rule", t => scoutExit(t.x)], ["Opened", t => time(t.t * 1000)], ["Expected result", t => goodSmall(t.k), 1], ["Decision", t => t.k > cfg.min_score_pct ? el("b", {}, "Taken") : "Skipped"]], open.slice(0, 15), "The next signals will be scored here."));
  const day = me.days[0], rows = o => Object.entries(o || {}).map(([k, [n, guess, real]]) => ({ k, n, guess, real })).sort((a, b) => b.guess - a.guess);
  $("learner-day-note").textContent = day ? `Learned from ${num(day.trades, 0)} trades on ${day.day}. Expected is what it predicted before each trade; real is what happened.` : "The first live lesson comes after 05:30 IST, once a full day of scout trades has closed.";
  const cols = (name, label) => [[name, r => label(r.k)], ["Trades", r => num(r.n, 0), 1], ["Expected", r => goodSmall(r.guess), 1], ["Real", r => goodSmall(r.real), 1]];
  $("learner-ideas").replaceChildren(...(day ? [table(cols("Idea", scoutIdea), rows(day.ideas), "")] : []));
  $("learner-coins").replaceChildren(...(day ? [table(cols("Coin", short), rows(day.coins), "")] : []));
  if (test) {
    const range = r => small(r.low) + " to " + small(r.high), line = (l, r) => ({ l, ...r });
    $("learner-test").replaceChildren(table([["Period and trades", r => r.l], ["Trades", r => num(r.trades, 0), 1], ["Won", r => pct(r.win_rate, 0), 1], ["Average result", r => goodSmall(r.avg), 1], ["Likely range", range, 1]],
      [line("2024–25, all scouts", test.design.all), line("2024–25, taken by the Learner", test.design.taken), line("2026, all scouts", test.unseen.all), line("2026, taken by the Learner", test.unseen.taken)], ""));
  }
  $("learner-closed").replaceChildren(table([["Closed", t => time(t.ts_utc)], ["Coin", t => short(t.c)], ["Side", sideTag], ["Idea", t => scoutIdea(t.s)], ["Exit rule", t => scoutExit(t.x)], ["Held", t => heldFor(t.m), 1], ["Closed by", t => EXITS[t.r] || t.r], ["Expected", t => goodSmall(t.k), 1], ["Real", t => goodSmall(t.p), 1], ["PnL (USD)", t => coloured(t.u, usd(t.u)), 1]], me.recent, "No closed trades yet. It takes a trade only when it expects a profit after costs, which is rare."));
}
