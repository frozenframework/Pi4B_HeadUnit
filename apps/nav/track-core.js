// Track mode's timing (the screens: track.js; the files: bin/hu_track.py). No screen code here, so it can be
// tested by itself (tools/tests/test_track.py).
//
// Lines ("gates") are short segments across the track: the start/finish line, an autocross finish, the split
// points. A lap or a split counts when the car's path between two fixes crosses one, the right way, and the
// moment is worked out between the two fixes (where along the step the line was crossed) - so ten fixes a
// second time a lap to about a twentieth of a second, not to the tenth between fixes.
//
//   circuit    a lap from one crossing of the start/finish line to the next (the first starts the timer)
//   autocross  a run from the start line to the finish line; with no finish yet (the first run of the day,
//              the car can't be driven to it beforehand), the run is kept when the car stops, and the finish is
//              set afterwards by tapping the spot on the run's own line (finishFromTap) or by marking it while
//              crossing it (finishHere); the run's time is then worked out from the recording
//   splits     mile splits always (each mile's time, against the same mile last lap); after the first lap,
//              split points at the end of the big straights (suggestSplits), movable
//   live       the time now against the reference lap (the session's best, else the all-time best) at the
//              same spot on the track (nearest point on its line, not the same distance - a wider line
//              doesn't drift the delta), and the speed now against its speed there
const R = 6371008.8, RAD = Math.PI / 180;
export const MILE = 1609.344, MIN_LAP_S = 10, GATE_W = 30, STOP_V = 2, STOP_S = 3, GATE_V = 1.5;

export function dist(a, b) {
  const k = Math.cos((a[1] + b[1]) / 2 * RAD);
  return Math.hypot((b[0] - a[0]) * k, b[1] - a[1]) * RAD * R;
}
export function heading(a, b) {
  const k = Math.cos((a[1] + b[1]) / 2 * RAD);
  return (Math.atan2((b[0] - a[0]) * k, b[1] - a[1]) / RAD + 360) % 360;
}
const angle = (a, b) => Math.abs(((a - b + 540) % 360) - 180);
function local(o) {
  const k = Math.cos(o[1] * RAD);
  return (p) => [(p[0] - o[0]) * k * RAD * R, (p[1] - o[1]) * RAD * R];
}
function offset(p, deg, m) {
  const k = m / R / RAD;
  return [p[0] + k * Math.sin(deg * RAD) / Math.cos(p[1] * RAD), p[1] + k * Math.cos(deg * RAD)];
}
// a line across the direction of travel at p, `w` metres wide; dir: which way across counts (null: either,
// the first crossing decides)
export function gateAcross(p, hdg, w = GATE_W, dir = hdg) {
  return { a: offset(p, hdg - 90, w / 2), b: offset(p, hdg + 90, w / 2), dir: dir == null ? null : Math.round(dir) };
}
// where along the step f0 -> f1 it crosses the gate (0..1), or null
export function cross(g, f0, f1) {
  const P = local(g.a), A = [0, 0], B = P(g.b), p = P([f0.lon, f0.lat]), q = P([f1.lon, f1.lat]);
  const r = [q[0] - p[0], q[1] - p[1]], s = [B[0] - A[0], B[1] - A[1]], den = r[0] * s[1] - r[1] * s[0];
  if (Math.abs(den) < 1e-9) return null;
  const t = ((A[0] - p[0]) * s[1] - (A[1] - p[1]) * s[0]) / den, u = ((A[0] - p[0]) * r[1] - (A[1] - p[1]) * r[0]) / den;
  if (t < 0 || t > 1 || u < 0 || u > 1) return null;
  if (g.dir != null && angle(heading([f0.lon, f0.lat], [f1.lon, f1.lat]), g.dir) > 90) return null;   // (the wrong way across)
  return t;
}
// the reference lap: where on it is the car now, and what was its time and speed there
export class Ref {
  constructor(samples) {
    this.s = (samples || []).filter(x => x && x.lon != null);
    const P = this.s.length ? local([this.s[0].lon, this.s[0].lat]) : null;
    this.xy = this.s.map(x => P([x.lon, x.lat])); this.P = P; this.hint = 0;
  }
  get ok() { return this.s.length > 10; }
  reset() { this.hint = 0; }
  at(lon, lat) {
    if (!this.ok) return null;
    const p = this.P([lon, lat]);
    const near = (lo, hi) => {
      let best = null;
      for (let i = Math.max(0, lo); i < Math.min(this.s.length - 1, hi); i++) {
        const a = this.xy[i], b = this.xy[i + 1], dx = b[0] - a[0], dy = b[1] - a[1], L = dx * dx + dy * dy;
        const k = L ? Math.max(0, Math.min(1, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / L)) : 0;
        const d = Math.hypot(a[0] + k * dx - p[0], a[1] + k * dy - p[1]);
        if (!best || d < best.d) best = { d, i, k };
      }
      return best;
    };
    let m = near(this.hint - 20, this.hint + 80);
    if (!m || m.d > 40) m = near(0, this.s.length);          // (lost it - a spin, the pits: look along all of it)
    if (!m || m.d > 60) return null;
    this.hint = m.i;
    const a = this.s[m.i], b = this.s[m.i + 1];
    return { t: a.t + (b.t - a.t) * m.k, v: a.v + (b.v - a.v) * m.k, d: m.d };
  }
}
// split points after the first lap: the end of the big straights (top speed, then hard braking), at most n,
// spread round the lap; fewer such places: evenly by distance
export function suggestSplits(samples, n = 3) {
  const s = samples.filter(x => x.lon != null); if (s.length < 20) return [];
  const cum = [0]; for (let i = 1; i < s.length; i++) cum.push(cum[i - 1] + dist([s[i - 1].lon, s[i - 1].lat], [s[i].lon, s[i].lat]));
  const total = cum[cum.length - 1]; if (total < 200) return [];
  const v = s.map((_, i) => { let a = 0, c = 0; for (let j = Math.max(0, i - 3); j <= Math.min(s.length - 1, i + 3); j++) { a += s[j].v || 0; c++; } return a / c; });
  const cands = [];
  for (let i = 1; i < s.length - 1; i++) {
    let isMax = true;
    for (let j = i - 1; j >= 0 && cum[i] - cum[j] < 60; j--) if (v[j] > v[i]) { isMax = false; break; }
    for (let j = i + 1; isMax && j < s.length && cum[j] - cum[i] < 60; j++) if (v[j] > v[i]) isMax = false;
    if (!isMax) continue;
    let lo = v[i]; for (let j = i + 1; j < s.length && cum[j] - cum[i] < 200; j++) lo = Math.min(lo, v[j]);
    if (v[i] - lo >= 6 && cum[i] > total * 0.08 && cum[i] < total * 0.92) cands.push({ i, drop: v[i] - lo });
  }
  cands.sort((a, b) => b.drop - a.drop);
  const pick = [];
  for (const c of cands) if (pick.length < n && pick.every(p => Math.abs(cum[p] - cum[c.i]) > total * 0.12)) pick.push(c.i);
  for (let k = 1; pick.length < n && k <= n; k++) {            // (not enough straights: fill in evenly)
    const want = total * k / (n + 1); let i = cum.findIndex(c => c >= want); if (i < 0) i = s.length - 2;
    if (pick.every(p => Math.abs(cum[p] - cum[i]) > total * 0.12)) pick.push(i);
  }
  return pick.sort((a, b) => a - b).map(i => gateAcross([s[i].lon, s[i].lat], heading([s[Math.max(0, i - 1)].lon, s[Math.max(0, i - 1)].lat], [s[i + 1].lon, s[i + 1].lat])));
}
export function fmtTime(t, dp = 2) {
  if (t == null || !isFinite(t)) return '–';
  const m = Math.floor(t / 60), s = t - 60 * m;
  return m ? `${m}:${s.toFixed(dp).padStart(dp ? 3 + dp : 2, '0')}` : s.toFixed(dp);
}
export const fmtDelta = (d, dp = 2) => d == null || !isFinite(d) ? '' : (d < 0 ? '−' : '+') + Math.abs(d).toFixed(dp);

export class Timer {
  // o: { mode: 'circuit'|'autocross', start, finish, splits, ref (lap samples), allTime }
  constructor(o) {
    this.mode = o.mode === 'autocross' ? 'autocross' : 'circuit';
    this.start = o.start || null; this.finish = o.finish || null; this.splits = o.splits || [];
    this.allTime = o.allTime ?? null; this.ref = new Ref(o.ref); this.refFrom = this.ref.ok ? 'allTime' : null;
    this.laps = []; this.last = null; this.lap = null; this.pending = null;
  }
  get running() { return !!this.lap; }
  best() { return this.laps.filter(l => l.time).reduce((b, l) => !b || l.time < b.time ? l : b, null); }
  _begin(tc, f0, f1, k) {
    this.lap = { n: this.laps.length + 1, t0: tc, samples: [], dist: 0, splitT: [], nextSplit: 0, miles: [], mileT0: tc, nextMile: 1, slowSince: null };
    this.ref.reset();
    const p = { t: tc, lon: f0.lon + (f1.lon - f0.lon) * k, lat: f0.lat + (f1.lat - f0.lat) * k, v: f0.v + (f1.v - f0.v) * k, hdg: f1.hdg };
    this.lap.samples.push({ ...p, t: 0, abs: tc });
    return { type: this.mode === 'autocross' ? 'run_start' : 'lap_start', n: this.lap.n };
  }
  _end(tc, f0, f1, k) {
    const L = this.lap; this.lap = null;
    const p = { lon: f0.lon + (f1.lon - f0.lon) * k, lat: f0.lat + (f1.lat - f0.lat) * k, v: f0.v + (f1.v - f0.v) * k, hdg: f1.hdg };
    L.samples.push({ ...p, t: tc - L.t0, abs: tc });
    const prev = this.laps[this.laps.length - 1], bestBefore = this.best();
    const lap = { n: L.n, time: +(tc - L.t0).toFixed(3), samples: L.samples, sectors: [...L.splitT, tc - (L.splitT.length ? L.t0 + L.splitT.reduce((a, b) => a + b, 0) : L.t0)].map(x => +x.toFixed(3)),
                  miles: L.miles, dist: Math.round(L.dist) };
    if (!this.splits.length) lap.sectors = [];
    this.laps.push(lap);
    const isBest = !bestBefore || lap.time < bestBefore.time, isAllTime = this.allTime == null || lap.time < this.allTime;
    if (isBest) { this.ref = new Ref(lap.samples); this.refFrom = 'session'; }
    const ev = { type: this.mode === 'autocross' ? 'run' : 'lap', n: lap.n, time: lap.time, vsPrev: prev ? lap.time - prev.time : null,
                 vsBest: bestBefore ? lap.time - bestBefore.time : null, vsAllTime: this.allTime != null ? lap.time - this.allTime : null,
                 best: isBest, allTimeBest: isAllTime, lap };
    if (isAllTime) this.allTime = lap.time;
    return ev;
  }
  // one fix: { t (s), lon, lat, v (m/s), hdg } -> what happened ([events])
  fix(f) {
    const ev = [], g = this.last; this.last = f;
    if (!g || f.t <= g.t) return ev;
    // (a line only counts while driving: parked on it, GPS wander back and forth across it isn't a lap)
    const moving = Math.max(f.v || 0, g.v || 0) >= GATE_V;
    if (!moving) { /* nothing crosses */ }
    else if (this.mode === 'circuit' && this.start) {
      const k = cross(this.start, g, f);
      if (k != null) {
        const tc = g.t + (f.t - g.t) * k;
        if (this.start.dir == null) this.start.dir = Math.round(heading([g.lon, g.lat], [f.lon, f.lat]));
        if (!this.lap) ev.push(this._begin(tc, g, f, k));
        else if (tc - this.lap.t0 >= MIN_LAP_S) { ev.push(this._end(tc, g, f, k)); ev.push(this._begin(tc, g, f, k)); }
      }
    } else if (this.mode === 'autocross' && this.start && !this.pending) {
      if (!this.lap) {
        const k = cross(this.start, g, f);
        if (k != null) { if (this.start.dir == null) this.start.dir = Math.round(heading([g.lon, g.lat], [f.lon, f.lat])); ev.push(this._begin(g.t + (f.t - g.t) * k, g, f, k)); }
      } else if (this.finish) {
        const k = cross(this.finish, g, f);
        if (k != null && g.t + (f.t - g.t) * k - this.lap.t0 >= 3) {
          if (this.finish.dir == null) this.finish.dir = Math.round(heading([g.lon, g.lat], [f.lon, f.lat]));
          ev.push(this._end(g.t + (f.t - g.t) * k, g, f, k));
        }
      }
    }
    const L = this.lap;
    if (!L) return ev;
    const step = dist([g.lon, g.lat], [f.lon, f.lat]);
    // split points, in order round the lap
    const sp = moving && this.splits[L.nextSplit];
    if (sp) {
      const k = cross(sp, g, f);
      if (k != null) {
        const tc = g.t + (f.t - g.t) * k, cum = tc - L.t0, sector = cum - L.splitT.reduce((a, b) => a + b, 0), i = L.nextSplit;
        L.splitT.push(sector); L.nextSplit++;
        const prev = this.laps[this.laps.length - 1], best = this.best();
        ev.push({ type: 'split', i, time: sector, cum, vsPrev: prev?.sectors?.[i] != null ? sector - prev.sectors[i] : null,
                  vsBest: best?.sectors?.[i] != null ? sector - best.sectors[i] : null });
      }
    }
    // mile splits: each mile's own time against the same mile last lap
    const d0 = L.dist; L.dist += step;
    while (L.dist >= L.nextMile * MILE) {
      const k = step ? (L.nextMile * MILE - d0) / step : 1, tc = g.t + (f.t - g.t) * k, time = tc - L.mileT0;
      const prev = this.laps[this.laps.length - 1];
      L.miles.push(+time.toFixed(3));
      ev.push({ type: 'mile', k: L.nextMile, time, vsPrev: prev?.miles?.[L.nextMile - 1] != null ? time - prev.miles[L.nextMile - 1] : null });
      L.mileT0 = tc; L.nextMile++;
    }
    L.samples.push({ t: f.t - L.t0, abs: f.t, lon: f.lon, lat: f.lat, v: f.v, hdg: f.hdg });
    // autocross with no finish yet: the run ends where the car stops (kept until its finish is set)
    if (this.mode === 'autocross' && !this.finish) {
      if (f.v < STOP_V && f.t - L.t0 > 8) {
        L.slowSince = L.slowSince ?? f.t;
        if (f.t - L.slowSince >= STOP_S) { this.pending = L; this.lap = null; ev.push({ type: 'needs_finish', n: L.n, samples: L.samples }); }
      } else L.slowSince = null;
    }
    return ev;
  }
  // the live comparison now: { lap (s), delta (s, - = ahead), dv (m/s, + = faster than the reference here) }
  live(t) {
    const L = this.lap; if (!L) return null;
    const f = this.last, out = { lap: Math.max(0, (t ?? f.t) - L.t0), delta: null, dv: null, refV: null };
    const r = f && this.ref.at(f.lon, f.lat);
    if (r) { out.delta = (f.t - L.t0) - r.t; out.dv = (f.v || 0) - r.v; out.refV = r.v; }
    return out;
  }
  // autocross, first run: the finish where the driver taps on the run's line -> the run's time from the recording
  finishFromTap(lonlat) {
    const L = this.pending; if (!L) return null;
    let best = null;
    // (the nearest point where the car was moving: a tap near where it stopped would put the line where it never crossed)
    L.samples.forEach((s, i) => { const d = dist([s.lon, s.lat], lonlat); if (i > 0 && i < L.samples.length - 1 && (s.v || 0) >= GATE_V && (!best || d < best.d)) best = { d, i }; });
    if (!best) return null;
    const s = L.samples, i = best.i, a = s[i - 1], b = s[i];               // (the line midway along that step: crossed for sure)
    return this._finishOn(gateAcross([(a.lon + b.lon) / 2, (a.lat + b.lat) / 2], heading([a.lon, a.lat], [b.lon, b.lat])));
  }
  // ... or where the car is as the driver marks it (crossing the finish lights)
  finishHere(f) {
    const L = this.lap || this.pending; if (!L || !f) return null;
    if (this.lap) { this.pending = this.lap; this.lap = null; }
    const s = this.pending.samples, a = s[Math.max(0, s.length - 2)];
    return this._finishOn(gateAcross([f.lon, f.lat], f.hdg ?? heading([a.lon, a.lat], [f.lon, f.lat])), true);
  }
  _finishOn(g, here = false) {
    const L = this.pending, s = L.samples;
    for (let i = 1; i < s.length; i++) {
      const k = cross(g, { ...s[i - 1], t: s[i - 1].abs }, { ...s[i], t: s[i].abs });
      if (k != null) {
        this.finish = g; this.lap = L; this.pending = null;
        L.samples = s.slice(0, i);
        return this._end(s[i - 1].abs + (s[i].abs - s[i - 1].abs) * k, { ...s[i - 1] }, { ...s[i] }, k);
      }
    }
    if (here) {                                             // (marked right at the newest fix: the run ends there)
      this.finish = g; this.lap = L; this.pending = null; const z = s[s.length - 1], y = s[Math.max(0, s.length - 2)];
      L.samples = s.slice(0, -1); return this._end(z.abs, y, z, 1);
    }
    return null;
  }
}

// ---------------------------------------------------------------- stage rally: where along the stage, and the pace notes
// PathTrack: the distance along a stage's line (metres from its start) for a position - the nearest point of the
// line, searched near the last answer first (a stage can pass close to itself).
export class PathTrack {
  constructor(line) {
    this.line = (line || []).filter(p => p && p.length >= 2);
    this.P = this.line.length ? local(this.line[0]) : null;
    this.xy = this.line.map(p => this.P(p)); this.cum = [0];
    for (let i = 1; i < this.xy.length; i++) this.cum.push(this.cum[i - 1] + Math.hypot(this.xy[i][0] - this.xy[i - 1][0], this.xy[i][1] - this.xy[i - 1][1]));
    this.hint = 0;
  }
  get length() { return this.cum[this.cum.length - 1] || 0; }
  get ok() { return this.line.length > 1; }
  reset() { this.hint = 0; }
  // -> { s (m along), d (m off the line) } or null
  at(lon, lat) {
    if (!this.ok) return null;
    const p = this.P([lon, lat]);
    const near = (lo, hi) => {
      let best = null;
      for (let i = Math.max(0, lo); i < Math.min(this.xy.length - 1, hi); i++) {
        const a = this.xy[i], b = this.xy[i + 1], dx = b[0] - a[0], dy = b[1] - a[1], L = dx * dx + dy * dy;
        const k = L ? Math.max(0, Math.min(1, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / L)) : 0;
        const d = Math.hypot(a[0] + k * dx - p[0], a[1] + k * dy - p[1]);
        if (!best || d < best.d) best = { d, i, k };
      }
      return best;
    };
    let m = near(this.hint - 10, this.hint + 60);
    if (!m || m.d > 50) m = near(0, this.xy.length);
    if (!m) return null;
    this.hint = m.i;
    return { s: this.cum[m.i] + (this.cum[m.i + 1] - this.cum[m.i]) * m.k, d: m.d };
  }
  // the point `s` metres along, and the heading there
  point(s) {
    if (!this.ok) return null;
    let i = this.cum.findIndex(c => c >= s); if (i < 0) i = this.cum.length - 1; if (i === 0) i = 1;
    const a = this.line[i - 1], b = this.line[i], L = this.cum[i] - this.cum[i - 1], k = L ? Math.max(0, Math.min(1, (s - this.cum[i - 1]) / L)) : 0;
    return { p: [a[0] + (b[0] - a[0]) * k, a[1] + (b[1] - a[1]) * k], hdg: heading(a, b) };
  }
}
// the gates of a stage from its line: start, finish, and split points evenly along it (n of them)
export function stageGates(line, n = 3) {
  const P = new PathTrack(line); if (!P.ok || P.length < 100) return null;
  const g = (s) => { const q = P.point(s); return gateAcross(q.p, q.hdg); };
  return { start: g(Math.min(5, P.length * 0.01)), finish: g(P.length - Math.min(5, P.length * 0.01)),
           splits: Array.from({ length: n }, (_, k) => g(P.length * (k + 1) / (n + 1))), length: P.length };
}
// Pacer: which pace notes are due. Each note { at (m along), text, clip?, voice?, replace? } is called once, `lead`
// seconds ahead at the car's speed (never closer than MIN_CALL m: slow, it would come too late to use).
// which: both | auto | mine | off. A voice note set to replace takes the place of the auto note within 20 m of it.
export const MIN_CALL = 50;
export function paceList(auto, voice, which = 'both') {
  if (which === 'off') return [];
  const v = which === 'auto' ? [] : (voice || []).map(x => ({ ...x, voice: true }));
  let a = which === 'mine' ? [] : (auto || []).map(x => ({ ...x }));
  for (const x of v) if (x.replace) a = a.filter(n => Math.abs(n.at - x.at) > 20);
  return [...a, ...v].sort((p, q) => p.at - q.at || (p.voice ? 1 : 0) - (q.voice ? 1 : 0));
}
export class Pacer {
  constructor(list, lead = 4) { this.list = list || []; this.lead = lead; this.i = 0; }
  reset() { this.i = 0; }
  // s: metres along the stage now; v: m/s -> the notes to call now (in order)
  due(s, v) {
    const out = [], ahead = Math.max(MIN_CALL, (v || 0) * this.lead);
    while (this.i < this.list.length && this.list[this.i].at < s - 15) this.i++;           // (already past: not called late)
    while (this.i < this.list.length && this.list[this.i].at - s <= ahead) out.push(this.list[this.i++]);
    return out;
  }
  next(k = 2) { return this.list.slice(this.i, this.i + k); }
}

// ---------------------------------------------------------------- TSD rally (time-speed-distance)
// The odometer is the GPS distance driven since the start (only while moving, so standing still doesn't add
// jitter), times a calibration factor (an odometer check: official / measured). The ideal time grows with the
// distance at the current CAST (set average speed); in a free zone, or with no CAST, the timing waits (ideal
// time keeps pace with the clock). Delta = actual time - ideal time: + = late (drive faster), - = early.
// The route (optional): rows { at (m, official), cast (m/s) | free: true | free: false | cp: name | note } - CAST
// changes, free zones and checkpoints switch by themselves at their mileage. The keypad can override any time.
export const TSD_MOVING = 1.0;
export class Tsd {
  constructor(o = {}) {
    this.factor = o.factor || 1; this.rows = (o.rows || []).slice().sort((a, b) => a.at - b.at);
    this.cast = o.cast || 0; this.free = false; this.raw = 0; this.adj = 0; this.t0 = null; this.tLast = null; this.ideal = 0;
    this.last = null; this.next = 0; this.marks = []; this.noCast = !!o.noCast;
    this._apply(0);
  }
  get started() { return this.t0 != null; }
  odo() { return this.raw * this.factor + this.adj; }                              // (metres, official)
  elapsed(t) { return this.t0 == null ? 0 : (t ?? this.tLast) - this.t0; }
  delta(t) { return this.t0 == null || this.noCast || !this.cast ? null : this.elapsed(t) - this.ideal; }
  go(t) { this.t0 = t; this.tLast = t; this.ideal = 0; this.raw = 0; this.adj = 0; this.next = 0; this.marks = []; this._apply(0); }
  _apply(odo) {                                                                    // the route's rows up to here
    const ev = [];
    while (this.next < this.rows.length && this.rows[this.next].at <= odo + 0.5) {
      const r = this.rows[this.next++];
      if (r.cast != null) { this.cast = r.cast; ev.push({ type: 'cast', cast: r.cast, row: r }); }
      if (r.free === true) { this.free = true; ev.push({ type: 'free', on: true, row: r }); }
      if (r.free === false) { this.free = false; ev.push({ type: 'free', on: false, row: r }); }
      if (r.cp) ev.push({ type: 'cp_due', name: r.cp, row: r });
      if (r.note) ev.push({ type: 'note', text: r.note, row: r });
    }
    return ev;
  }
  // one fix { t, lon, lat, v } -> [events]
  fix(f) {
    const g = this.last; this.last = f; if (this.t0 == null) return [];
    const dt = g ? f.t - g.t : 0; this.tLast = f.t; if (!g || dt <= 0) return [];
    const before = this.odo();
    if (Math.max(f.v || 0, g.v || 0) >= TSD_MOVING) this.raw += dist([g.lon, g.lat], [f.lon, f.lat]);
    const d = this.odo() - before;
    if (this.free || this.noCast || !this.cast) this.ideal += dt;                  // (timing waits)
    else this.ideal += d / this.cast;
    return this._apply(this.odo());
  }
  setCast(c) { this.cast = c; this.noCast = false; }
  setFree(on) { this.free = !!on; }
  adjust(m) { this.adj += m; }
  // an odometer check: the official distance here -> the new factor (the distance so far re-scaled)
  calibrate(officialM) { if (this.raw > 100 && officialM > 0) { this.factor = (officialM - this.adj) / this.raw; } return this.factor; }
  mark(name, t) { const m = { name: name || `CP${this.marks.length + 1}`, odo: this.odo(), t: this.elapsed(t), delta: this.delta(t) }; this.marks.push(m); return m; }
  upcoming(k = 3) { return this.rows.slice(this.next, this.next + k); }
  // the speed to hold to be back on time in `over` seconds (m/s), or null
  advise(over = 60) { const d = this.delta(); return d == null ? null : Math.max(0, this.cast * (1 + d / over)); }
}
