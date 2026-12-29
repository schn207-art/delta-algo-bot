"use strict";
// The scouts' rules from scout_lab.py, so an open page can show new trades as each candle closes.
// The bot on GitHub stays the record: it replays the same candles later. Keep both files in step.
const LiveEngine = (() => {
  const STEP = 300, LOOKBACK = 300;
  const avg = x => { let s = 0; for (const v of x) s += v; return s / x.length; };
  const dev = x => { const m = avg(x); let s = 0; for (const v of x) s += (v - m) ** 2; return Math.sqrt(s / x.length) || 1e-9; };
  const ema = (x, n) => { const k = 2 / (n + 1), out = [x[0]]; for (let i = 1; i < x.length; i++) out.push(out[i - 1] + k * (x[i] - out[i - 1])); return out; };
  function rsi(v, n) {
    const out = Array(v.length).fill(null); if (v.length <= n) return out;
    let g = 0, l = 0;
    for (let i = 1; i <= n; i++) { const m = v[i] - v[i - 1]; g += Math.max(m, 0); l += Math.max(-m, 0); }
    g /= n; l /= n;
    for (let i = n; i < v.length; i++) {
      if (i > n) { const m = v[i] - v[i - 1]; g = (g * (n - 1) + Math.max(m, 0)) / n; l = (l * (n - 1) + Math.max(-m, 0)) / n; }
      out[i] = g === 0 && l === 0 ? 50 : 100 * g / (g + l);
    }
    return out;
  }

  // Python's random.Random(text), so the coin-flip baseline makes the same choices as the bot
  async function pythonRandom(text) {
    const raw = new TextEncoder().encode(text), hash = new Uint8Array(await crypto.subtle.digest("SHA-512", raw)), all = new Uint8Array(raw.length + 64);
    all.set(raw); all.set(hash, raw.length);
    const key = [];
    for (let end = all.length; end > 0; end -= 4) { let w = 0; for (let i = Math.max(0, end - 4); i < end; i++) w = w * 256 + all[i]; key.push(w >>> 0); }
    while (key.length > 1 && key.at(-1) === 0) key.pop();
    const mt = new Uint32Array(624); mt[0] = 19650218;
    for (let i = 1; i < 624; i++) mt[i] = Math.imul(1812433253, mt[i - 1] ^ (mt[i - 1] >>> 30)) + i;
    let i = 1, j = 0;
    for (let k = Math.max(624, key.length); k; k--) { mt[i] = (mt[i] ^ Math.imul(mt[i - 1] ^ (mt[i - 1] >>> 30), 1664525)) + key[j] + j; if (++i >= 624) { mt[0] = mt[623]; i = 1; } if (++j >= key.length) j = 0; }
    for (let k = 623; k; k--) { mt[i] = (mt[i] ^ Math.imul(mt[i - 1] ^ (mt[i - 1] >>> 30), 1566083941)) - i; if (++i >= 624) { mt[0] = mt[623]; i = 1; } }
    mt[0] = 0x80000000;
    // Only the first few numbers are needed, so one refill is enough
    for (let q = 0; q < 624; q++) { const y = (mt[q] & 0x80000000) | (mt[(q + 1) % 624] & 0x7fffffff); mt[q] = mt[(q + 397) % 624] ^ (y >>> 1) ^ (y & 1 ? 0x9908b0df : 0); }
    let at = 0;
    const next = () => { let y = mt[at++]; y ^= y >>> 11; y ^= (y << 7) & 0x9d2c5680; y ^= (y << 15) & 0xefc60000; y ^= y >>> 18; return y >>> 0; };
    return { random: () => ((next() >>> 5) * 67108864 + (next() >>> 6)) / 9007199254740992, below: n => { const bits = 32 - Math.clz32(n); let r; do r = next() >>> (32 - bits); while (r >= n); return r; } };
  }

  // news.py scores(): the average of the last day's headlines, newer ones counting more
  function newsScore(items, at, coin) {
    const recent = items.filter(i => at - i.at >= 0 && at - i.at <= 86400); if (!recent.length) return null;
    const own = recent.filter(i => i.coins?.includes(coin)), use = own.length ? own : recent;
    let sum = 0, weight = 0;
    for (const i of use) { const w = 0.5 ** ((at - i.at) / 21600); sum += w * i.score; weight += w; }
    return Math.round(sum / (weight + 0.5) * 1000) / 1000;
  }

  async function signals(h, btc, coin, news, newsMin) {
    const c = h.map(b => b.close), n = c.length, last = h[n - 1], close = c[n - 1], tail = (x, a, b = 0) => x.slice(x.length - a, b ? x.length - b : undefined);
    const ranges = h.slice(1).map((b, i) => Math.max(b.high, c[i]) - Math.min(b.low, c[i]));
    const atr = avg(tail(ranges, 24)) || 1e-9, before = avg(tail(ranges, 25, 1)) || 1e-9, prior = tail(h, 21, 1);
    const top = Math.max(...prior.map(b => b.high)), low = Math.min(...prior.map(b => b.low));
    const fast = ema(c, 9), slow = ema(c, 21), r14 = rsi(tail(c, 120), 14), r2 = rsi(tail(c, 60), 2), slope = ema(c, 48)[n - 1] > ema(c, 192)[n - 1] ? 1 : -1;
    const z = (close - avg(tail(c, 20))) / dev(tail(c, 20)), z0 = (c[n - 2] - avg(tail(c, 21, 1))) / dev(tail(c, 21, 1));
    const body = close - last.open, span = Math.max(last.high - last.low, 1e-12), volume = last.volume || 0, usual = avg(tail(h, 61, 1).map(b => b.volume || 0)) || 1e-9;
    const b = btc.map(x => x.close), m = b.length, lead = b[m - 1] / b[m - 2] - 1, moves = []; for (let i = m - 288; i < m; i++) moves.push(b[i] / b[i - 1] - 1);
    const normal = dev(moves), sign = body > 0 ? 1 : -1, out = {};
    out.breakout = close > top ? 1 : close < low ? -1 : 0; out.breakout_fade = -out.breakout;
    const gap = fast[n - 1] - slow[n - 1], gap0 = fast[n - 2] - slow[n - 2];
    out.ema_cross = gap0 <= 0 && gap > 0 ? 1 : gap0 >= 0 && gap < 0 ? -1 : 0;
    const a = r14.at(-2), a1 = r14.at(-1), d = r2.at(-2), d1 = r2.at(-1);
    out.rsi_reversal = a < 30 && a1 >= 30 ? 1 : a > 70 && a1 <= 70 ? -1 : 0;
    out.dip_trend = slope > 0 && d1 < 5 && d >= 5 ? 1 : slope < 0 && d1 > 95 && d <= 95 ? -1 : 0;
    out.band_fade = z < -2.5 && z0 >= -2.5 ? 1 : z > 2.5 && z0 <= 2.5 ? -1 : 0;
    out.big_candle = Math.abs(body) > 2.5 * before ? sign : 0;
    out.volume_burst = volume > 4 * usual && Math.abs(body) > atr ? sign : 0;
    const under = Math.min(last.open, close) - last.low, over = last.high - Math.max(last.open, close);
    out.wick = last.low < low && under / span > 0.6 ? 1 : last.high > top && over / span > 0.6 ? -1 : 0;
    const end = last.time + STEP, hour = end % 3600 === 0;
    out.momentum = hour && Math.abs(close - c[n - 13]) > 2 * atr ? (close > c[n - 13] ? 1 : -1) : 0;
    out.btc_lead = coin === "BTCUSD" || Math.abs(lead) < 2.5 * normal ? 0 : lead > 0 ? 1 : -1;
    const score = newsScore(news, end, coin);
    out.news = hour && score != null && Math.abs(score) >= newsMin ? (score > 0 ? 1 : -1) : 0;
    const dice = await pythonRandom(`${coin}:${last.time}`);
    out.random = dice.random() < 1 / 12 ? [-1, 1][dice.below(2)] : 0;
    return { out, seen: { atr: atr / close * 100, atrx: atr / avg(tail(ranges, 288)), vol: volume / usual, trend: slope, rsi: Math.round(a1), z, h1: (close / c[n - 13] - 1) * 100, d1: (close / c[n - 289] - 1) * 100, btc1: (b[m - 1] / b[m - 13] - 1) * 100, hour: Math.floor(end / 3600) % 24, news: score } };
  }

  // futures_lab.py find_exit() and settle(); funding is left out, the bot adds it
  function exitOf(t, b) {
    const side = t.d, stop = t.e * (1 + side * t.sl / 100), worst = side > 0 ? b.low : b.high;
    if (side * (b.open - t.q) <= 0 || (side * (t.q - stop) >= 0 && side * (worst - t.q) <= 0)) return ["LIQ", t.q];
    if (side * (worst - stop) <= 0) return ["SL", side > 0 ? Math.min(b.open, stop) : Math.max(b.open, stop)];
    const target = t.e * (1 + side * t.tp / 100);
    return side * ((side > 0 ? b.high : b.low) - target) >= 0 ? ["TP", target] : null;
  }
  function settle(t, reason, price, half, fee) {
    if (reason === "LIQ") return -100 / t.l - fee;
    const out = price * (1 - t.d * half);
    return t.d * (out / t.e - 1) * 100 - fee * (1 + out / t.e);
  }
  // learner.py features() and score(): the expected result of a trade, in percent after costs
  function score(cfg, w, r) {
    const f = r.f, d = r.d, ideas = Object.keys(cfg.strategies), n = ideas.length, s = ideas.indexOf(r.s), clip = (v, m) => Math.max(-m, Math.min(m, v)), atr = Math.max(f.atr, 0.01);
    const v = [clip(Math.log(atr / 0.2), 2), clip(f.atrx - 1, 1.5), clip(Math.log(f.vol + 0.1), 3) / 2, d * f.trend, clip(d * (f.rsi - 50) / 20, 2), clip(d * f.z / 2, 2), clip(d * f.h1 / (atr * 3.5), 3), clip(d * f.d1 / (atr * 17), 3), clip(d * f.btc1 / 0.5, 3), d];
    let sum = w[0] + w[11 + Math.floor(Math.floor(r.t / 3600) % 24 / 4)] + w[17 + s * 3 + Object.keys(cfg.exit_rules).indexOf(r.x)] + w[17 + 3 * n + Object.keys(cfg.symbols).indexOf(r.c)];
    v.forEach((x, i) => { sum += w[1 + i] * x; }); [0, 1, 2, 3, 6, 7, 8].forEach((m, j) => { sum += w[33 + 3 * n + s * 7 + j] * v[m]; });
    return sum;
  }
  const seven = v => Number(v.toPrecision(7));

  // Handle one coin's closed candles from `first` on; trades open only from `opensFrom` on. Returns { open, done }
  async function replay(cfg, fee, coin, bars, btc, first, open, half, news, opensFrom = 0) {
    const at = new Map(btc.map((b, i) => [b.time, i])), done = [], info = cfg.symbols[coin];
    for (let i = 0; i < bars.length; i++) {
      const b = bars[i]; if (b.time < first) continue;
      const kept = [];
      for (const t of open) {
        if (i && bars[i - 1].time < t.t && t.t <= b.time) t.w = Math.round(t.d * (b.open / bars[i - 1].close - 1) * 1e5) / 1e3;
        const hit = t.t <= b.time ? exitOf(t, b) : null; if (!hit) { kept.push(t); continue; }
        const p = settle(t, hit[0], hit[1], half, fee), g = p * t.l, end = b.time + STEP;
        done.push({ ts_utc: new Date(end * 1000).toISOString(), s: t.s, x: t.x, c: t.c, d: t.d, t: t.t, e: t.e, m: (end - t.t) / 60, r: hit[0], w: t.w, ...(t.k != null && { k: t.k }), p, g, u: g / 100 * cfg.margin_usd, f: t.f, fresh: true });
      }
      open = kept;
      const j = at.get(b.time); if (b.time < opensFrom || i < LOOKBACK || j == null || j < LOOKBACK) continue;
      const { out, seen } = await signals(bars.slice(i - LOOKBACK, i + 1), btc.slice(j - LOOKBACK, j + 1), coin, news, cfg.news_min);
      const held = {}; for (const t of open) held[t.s + t.x] = (held[t.s + t.x] || 0) + 1;
      for (const s of Object.keys(cfg.strategies)) if (out[s]) for (const [x, rule] of Object.entries(cfg.exit_rules)) if ((held[s + x] || 0) < cfg.max_open) {
        const e = b.close * (1 + out[s] * half), room = 1 / info.leverage - info.maintenance_pct / 100;
        open.push({ s, x, c: coin, d: out[s], t: b.time + STEP, e: seven(e), tp: rule.tp_pct, sl: rule.sl_pct, l: info.leverage, q: seven(e * (1 - out[s] * room)), f: seen, fresh: true });
      }
    }
    return { open, done };
  }
  return { STEP, LOOKBACK, replay, signals, score, pythonRandom };
})();
if (typeof module !== "undefined") module.exports = LiveEngine;
