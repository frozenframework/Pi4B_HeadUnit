// Track mode's screens (the Miata: TRACK_MODE=1). The timing is track-core.js, the files bin/hu_track.py.
//
//   at a track    driving slowly into a road course or kart track the map knows (maps/build-tracks.py), a card
//                 offers track mode (Settings > Driving > Track mode > Offer); or say "track mode" /
//                 "autocross", or start it from Settings
//   circuit       the start/finish line once per track (kept): "Set it here" parked at the line, or a tap on
//                 the track's outline; then laps, splits, the live delta and the lap flash
//   autocross     "Set start here" at the start line (the course changes every event); the first run is kept
//                 when the car stops, its finish set by a tap on the run's own line (or "Finish" / saying
//                 "finish" while crossing the lights); runs after that are timed start to finish
//   while on      the GPS at its fastest (ten fixes a second), spoken directions, rerouting, traffic checks, calls
//                 and phone alerts off (emergency contacts still ring: bin/hu-bridge.py track_watch); lap and
//                 split times said out loud (Settings: off / laps / laps and splits)
//   the session   every fix to the head unit as it comes (bin/hu_track.py), and at the end the files for the
//                 analysis app (uploaded to your private repo, and to a HUEXPORT stick)
import { Timer, suggestSplits, gateAcross, fmtTime, fmtDelta, heading, dist, MILE } from './track-core.js';

const OFFER_EVERY = 20000, OFFER_SPEED = 9, FLUSH_MS = 2000, FLASH_MS = 4000, BAR_FULL = 1.5;
const GREEN = '#1c9a48', RED = '#d7263d';

export function setupTrack(ctx) {
  const { $, api, t, toast, logEvent, state, say } = ctx;
  const T = { on: false, timer: null, place: null, track: null, sid: null, buf: [], flushAt: 0, tick: null, fixes: [], offerAt: 0,
              declined: {}, available: false, mile: null, view: 'run', sel: null, flashUntil: 0 };
  api('/api/track').then(r => { T.available = !!r?.available; T.apps = r?.apps || {}; }).catch(() => {});

  // ---------------------------------------------------------------- the offer at a track
  async function offerCheck(pos, speed) {
    if (!T.available || T.on || !state.settings?.trackOffer || !pos || speed > OFFER_SPEED || Date.now() - T.offerAt < OFFER_EVERY) return;
    T.offerAt = Date.now();
    const r = await api(`/api/track?lon=${pos[0].toFixed(5)}&lat=${pos[1].toFixed(5)}`).catch(() => null);   // (to the head unit only)
    const n = r?.near; if (!n || T.declined[n.id] === new Date().toDateString() || T.on) return;
    T.offer = n;
    $('trkOfferName').textContent = n.name;
    $('trkOfferSub').textContent = [t(n.kind === 'kart' ? 'trk.kart' : 'trk.road'), n.length_m ? `${(n.length_m / MILE).toFixed(2)} mi` : '',
                                    t(n.place?.start ? 'trk.line_saved' : 'trk.line_first')].filter(Boolean).join(' · ');
    $('trkOffer').classList.remove('hidden');
    logEvent('track_offer', { kind: n.kind, saved: !!n.place?.start });
  }
  $('trkOfferGo').onclick = () => { $('trkOffer').classList.add('hidden'); start('circuit', T.offer, 'offer'); };
  $('trkOfferAx').onclick = () => { $('trkOffer').classList.add('hidden'); start('autocross', null, 'offer'); };
  $('trkOfferNo').onclick = () => { $('trkOffer').classList.add('hidden'); if (T.offer) T.declined[T.offer.id] = new Date().toDateString(); };

  // ---------------------------------------------------------------- start / end
  async function start(mode, near = null, why = 'button') {
    if (T.on) return;
    if (!near && mode === 'circuit' && state.pos) near = (await api(`/api/track?lon=${state.pos[0].toFixed(5)}&lat=${state.pos[1].toFixed(5)}`).catch(() => null))?.near;
    T.on = true; T.mode = mode; T.track = near; T.view = 'run'; T.mile = null; T.fixes = []; T.buf = [];
    document.body.classList.add('track'); document.body.classList.toggle('trk-ax', mode === 'autocross');
    $('track').classList.remove('hidden'); $('trkOffer').classList.add('hidden');
    ctx.onStart?.();
    await api('/api/track', { json: { op: 'mode', on: true, why } }).catch(() => {});
    const pid = mode === 'autocross' ? `ax-${new Date().toISOString().slice(0, 10)}-${(state.pos?.[1] || 0).toFixed(3)}_${(state.pos?.[0] || 0).toFixed(3)}`
              : near?.id || `here-${(state.pos?.[1] || 0).toFixed(3)}_${(state.pos?.[0] || 0).toFixed(3)}`;
    T.place = { id: pid, ...(near?.place || {}) };
    if (mode === 'circuit' && near?.place?.best) {           // (the all-time best lap, for the live delta from the first lap)
      const p = await api(`/api/track/place/${encodeURIComponent(pid)}`).catch(() => null); if (p?.bestLap) T.place.bestLap = p.bestLap;
    }
    T.timer = new Timer({ mode, start: mode === 'circuit' ? T.place.start : null, splits: mode === 'circuit' ? T.place.splits || [] : [],
                          allTime: mode === 'circuit' ? T.place.best ?? null : null, ref: mode === 'circuit' ? T.place.bestLap : null });
    const s = await api('/api/track', { json: { op: 'start', place: pid, name: near?.name || '', mode, kind: near?.kind } }).catch(() => null);
    T.sid = s?.session || null;
    logEvent('track_start', { mode, kind: near?.kind || null, saved: !!T.place.start, why });
    clearInterval(T.tick); T.tick = setInterval(paintLive, 100);
    if (!T.timer.start) sheet(mode === 'autocross' ? 'start_ax' : 'line'); else hideSheet();
    paint();
  }
  async function end(why = 'button') {
    if (!T.on) return;
    T.on = false; clearInterval(T.tick);
    await flush(true);
    const laps = (T.timer?.laps || []).map(l => ({ n: l.n, time: l.time, sectors: l.sectors, miles: l.miles, dist: l.dist }));
    const best = T.timer?.best();
    if (T.sid) await api('/api/track', { json: { op: 'end', session: T.sid, summary: { mode: T.mode, laps, best: best?.time ?? null, name: T.track?.name || '' } } }).catch(() => {});
    await api('/api/track', { json: { op: 'mode', on: false, why } }).catch(() => {});
    document.body.classList.remove('track', 'trk-ax'); $('track').classList.add('hidden'); hideSheet();
    logEvent('track_end', { laps: laps.length, why });
    if (laps.length) toast(t(T.mode === 'autocross' ? 'trk.saved_runs' : 'trk.saved_laps', { n: laps.length, best: fmtTime(best?.time) }), 6000);
    T.timer = null; T.sid = null;
    ctx.onEnd?.();
  }

  // ---------------------------------------------------------------- each fix (ten a second)
  function fix(f) {
    if (!T.on || !T.timer || f.lat == null) return;
    const tt = f.time ? Date.parse(f.time) / 1000 : Date.now() / 1000;
    const p = { t: tt, lon: f.lon, lat: f.lat, v: f.speed || 0, hdg: f.track };
    T.fixes.push(performance.now()); while (T.fixes.length && performance.now() - T.fixes[0] > 2000) T.fixes.shift();
    T.lastFixAt = performance.now();
    for (const e of T.timer.fix(p)) onEvent(e);
    T.buf.push({ t: +tt.toFixed(2), lat: f.lat, lon: f.lon, v: f.speed ?? null, hdg: f.track ?? null, alt: f.alt ?? null,
                 gx: f.g?.x ?? null, gy: f.g?.y ?? null, lap: T.timer.lap?.n ?? null });
    if (Date.now() - T.flushAt > FLUSH_MS) flush();
    if (T.view === 'run') paintMap();
  }
  async function flush(force = false) {
    T.flushAt = Date.now();
    if (!T.sid || !T.buf.length) return;
    const samples = T.buf.splice(0, T.buf.length);
    await api('/api/track', { json: { op: 'samples', session: T.sid, samples } }).catch(() => { if (!force) T.buf.unshift(...samples); });
  }
  function callout(text, kind) {
    const c = state.settings?.trackCallouts ?? 'splits';
    if (c === 'off' || (kind === 'split' && c !== 'splits')) return;
    say(text);
  }
  const spoken = (s) => { const m = Math.floor(s / 60), r = (s - 60 * m).toFixed(1); return m ? `${m} ${r.padStart(4, '0')}` : r; };
  function onEvent(e) {
    if (e.type === 'lap' || e.type === 'run') {
      const vs = e.vsBest ?? e.vsPrev, tag = e.allTimeBest && e.vsAllTime != null ? t('trk.alltime_best') : e.best && e.n > 1 ? t('trk.new_best') : '';
      flash(e); logEvent('track_lap', { n: e.n, time: e.time, best: e.best, alltime: e.allTimeBest });
      callout(t(e.type === 'run' ? 'trk.say_run' : 'trk.say_lap', { n: e.n, time: spoken(e.time), delta: vs != null ? fmtDelta(vs, 1).replace('−', '-') : '' }) + (tag ? `, ${tag}` : ''), 'lap');
      if (e.allTimeBest && T.mode === 'circuit') saveBest(e.lap);
      if (e.n === 1 && !(T.timer.splits || []).length) {          // after the first lap: the split points
        const g = suggestSplits(e.lap.samples); if (g.length) { T.timer.splits = g; savePlace({ splits: g }); toast(t('trk.splits_set', { n: g.length }), 6000); }
      }
    } else if (e.type === 'split') {
      callout(t('trk.say_split', { i: e.i + 1, delta: e.vsBest != null ? fmtDelta(e.vsBest, 1).replace('−', '-') : fmtTime(e.time, 1) }), 'split');
    } else if (e.type === 'mile') {
      T.mile = e;
    } else if (e.type === 'needs_finish') {
      sheet('finish'); logEvent('track_needs_finish', {});
    }
    paint();
  }
  function saveBest(lap) {                                      // (the lap itself at 5 a second: the next visit's live delta)
    const s = lap.samples.filter((_, i) => i % 2 === 0).map(x => ({ t: +x.t.toFixed(2), lon: x.lon, lat: x.lat, v: +(x.v || 0).toFixed(2) }));
    savePlace({ best: lap.time, bestLap: s });
  }
  function savePlace(data) {
    if (T.mode !== 'circuit' && !('splits' in data)) return;
    Object.assign(T.place, data);
    api('/api/track', { json: { op: 'place', id: T.place.id, name: T.track?.name || '', kind: T.track?.kind || T.mode, mode: T.mode, ...data } }).catch(() => {});
  }

  // ---------------------------------------------------------------- the screens
  function paint() {
    if (!T.on) return;
    const tm = T.timer, best = tm.best(), last = tm.laps[tm.laps.length - 1];
    $('trkLabel').textContent = tm.running ? t(T.mode === 'autocross' ? 'trk.run_n' : 'trk.lap_n', { n: tm.lap.n })
      : t(T.mode === 'autocross' ? 'trk.staged' : 'trk.waiting');
    $('trkChip').textContent = T.track?.name || t(T.mode === 'autocross' ? 'trk.autocross' : 'trk.track');
    $('trkLast').textContent = fmtTime(last?.time); $('trkBest').textContent = fmtTime(best?.time);
    $('trkBestLbl').textContent = best ? t('trk.best_n', { n: best.n }) : t('trk.best');
    $('trkAll').textContent = fmtTime(tm.allTime);
    $('trkAllCell').classList.toggle('hidden', T.mode === 'autocross');
    // splits: this lap's so far against the last lap and the best
    const prev = last, rows = [];
    const n = (tm.splits || []).length;
    for (let i = 0; i <= n && n; i++) {
      const cur = tm.lap?.splitT?.[i], ref = cur != null ? cur : null;
      const vp = cur != null && prev?.sectors?.[i] != null ? cur - prev.sectors[i] : null, vb = cur != null && best?.sectors?.[i] != null ? cur - best.sectors[i] : null;
      rows.push(`<div class="trkSplit"><span class="lbl">S${i + 1}</span><b>${ref != null ? fmtTime(ref) : '…'}</b>${cell(vp)}${cell(vb)}</div>`);
    }
    $('trkSplits').innerHTML = rows.length ? `<div class="trkSplit lbl"><span></span><span>${t('trk.split')}</span><span>${t('trk.vs_prev')}</span><span>${t('trk.vs_best')}</span></div>` + rows.join('')
      : `<p class="muted">${t(tm.laps.length ? 'trk.no_splits' : 'trk.splits_after')}</p>`;
    $('trkMile').textContent = T.mile ? t('trk.mile', { k: T.mile.k, time: fmtTime(T.mile.time, 1) }) + (T.mile.vsPrev != null ? ` (${fmtDelta(T.mile.vsPrev, 1)})` : '') : '';
    $('trkMile').classList.toggle('hidden', !T.mile);
    paintMap();
  }
  const cell = (d) => d == null ? '<span></span>' : `<span style="color:${d <= 0 ? GREEN : RED}">${fmtDelta(d)}</span>`;
  function paintLive() {
    if (!T.on || !T.timer) return;
    const tm = T.timer, lagged = T.lastFixAt ? (performance.now() - T.lastFixAt) / 1000 : 0;
    const L = tm.running ? tm.live(tm.last.t + Math.min(lagged, 1)) : null;
    $('trkTime').textContent = L ? fmtTime(L.lap, 1) : tm.laps.length ? fmtTime(tm.laps[tm.laps.length - 1].time) : '0.0';
    const d = L?.delta, dv = L?.dv, imp = state.units !== 'metric', k = imp ? 2.23694 : 3.6, unit = imp ? 'mph' : 'km/h';
    $('trkDelta').textContent = d != null ? fmtDelta(d) : '–'; $('trkDelta').style.color = d == null ? '' : d <= 0 ? GREEN : RED;
    const w = d == null ? 0 : Math.min(1, Math.abs(d) / BAR_FULL) * 50;
    Object.assign($('trkBarFill').style, { width: `${w}%`, left: d != null && d < 0 ? `${50 - w}%` : '50%', background: d != null && d < 0 ? GREEN : RED });
    $('trkDv').textContent = dv != null ? `${dv >= 0 ? '+' : '−'}${Math.abs(dv * k).toFixed(0)} ${unit}` : '–';
    $('trkDv').style.color = dv == null ? '' : dv >= 0 ? GREEN : RED;
    $('trkNow').textContent = Math.round((tm.last?.v || 0) * k); $('trkRefV').textContent = L?.refV != null ? Math.round(L.refV * k) : '–';
    const hz = T.fixes.length / 2; $('trkGps').textContent = t('trk.gps_hz', { hz: Math.round(hz) }); $('trkGps').classList.toggle('warn', hz > 0 && hz < 4);
    $('trkFlash').classList.toggle('hidden', Date.now() > T.flashUntil);
  }
  function flash(e) {
    const vs = [[e.vsBest, 'trk.vs_best_l'], [e.vsPrev, 'trk.vs_lap', { n: e.n - 1 }], ...(T.mode === 'circuit' ? [[e.vsAllTime, 'trk.vs_alltime']] : [])]
      .filter(x => x[0] != null);
    $('trkFlashLbl').textContent = t(e.type === 'run' ? 'trk.run_n' : 'trk.lap_n', { n: e.n }) + (e.allTimeBest && e.vsAllTime != null ? ` · ${t('trk.alltime_best')}` : e.best && e.n > 1 ? ` · ${t('trk.new_best')}` : '');
    $('trkFlashTime').textContent = fmtTime(e.time);
    $('trkFlashVs').innerHTML = vs.map(([d, k, v]) => `<span style="color:${d <= 0 ? GREEN : RED}">${fmtDelta(d)} ${t(k, v)}</span>`).join('');
    $('trkFlash').style.borderColor = (e.vsBest ?? e.vsPrev ?? -1) <= 0 ? GREEN : RED;
    T.flashUntil = Date.now() + FLASH_MS; $('trkFlash').classList.remove('hidden');
  }
  // the little track map: the outline (or the best lap's line), the lines, the car
  function project(lines, box) {
    const pts = lines.flat(); if (!pts.length) return null;
    let w = Infinity, s = Infinity, e = -Infinity, n = -Infinity;
    for (const p of pts) { w = Math.min(w, p[0]); e = Math.max(e, p[0]); s = Math.min(s, p[1]); n = Math.max(n, p[1]); }
    const k = Math.cos((s + n) / 2 * Math.PI / 180), W = Math.max(1e-6, (e - w) * k), H = Math.max(1e-6, n - s);
    const sc = Math.min((box.w - 2 * box.pad) / W, (box.h - 2 * box.pad) / H), ox = (box.w - W * sc) / 2, oy = (box.h - H * sc) / 2;
    const fwd = (p) => [ox + (p[0] - w) * k * sc, box.h - oy - (p[1] - s) * sc];
    const back = (x, y) => [w + (x - ox) / sc / k, s + (box.h - oy - y) / sc];
    return { fwd, back };
  }
  const path = (P, l) => l.map((p, i) => `${i ? 'L' : 'M'}${P.fwd(p)[0].toFixed(1)} ${P.fwd(p)[1].toFixed(1)}`).join(' ');
  function lineSvg(P, g, color, w = 6) {
    let a = P.fwd(g.a), b = P.fwd(g.b);
    const L = Math.hypot(b[0] - a[0], b[1] - a[1]), want = 22;           // (at least this long on screen, to be seen)
    if (L < want && L > 0) { const m = [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2], u = [(b[0] - a[0]) / L, (b[1] - a[1]) / L];
      a = [m[0] - u[0] * want / 2, m[1] - u[1] * want / 2]; b = [m[0] + u[0] * want / 2, m[1] + u[1] * want / 2]; }
    return `<line x1="${a[0]}" y1="${a[1]}" x2="${b[0]}" y2="${b[1]}" stroke="${color}" stroke-width="${w}" stroke-linecap="round"/>`;
  }
  function outline() {
    const best = T.timer?.best();
    if (best) return [best.samples.map(x => [x.lon, x.lat])];
    if (T.track?.lines?.length) return T.track.lines;
    if (T.timer?.pending) return [T.timer.pending.samples.map(x => [x.lon, x.lat])];
    return T.timer?.lap ? [T.timer.lap.samples.map(x => [x.lon, x.lat])] : [];
  }
  let mapAt = 0;
  function paintMap() {
    if (performance.now() - mapAt < 300) return; mapAt = performance.now();      // (three times a second is plenty)
    const svg = $('trkMap'), box = { w: 240, h: 200, pad: 12 }, lines = outline();
    const car = state.pos && T.timer?.last ? [T.timer.last.lon, T.timer.last.lat] : state.pos;
    const P = project(car ? [...lines, [car]] : lines, box); if (!P) { svg.innerHTML = ''; return; }
    let h = lines.map(l => `<path d="${path(P, l)}" fill="none" stroke="var(--muted)" stroke-opacity=".35" stroke-width="10" stroke-linejoin="round"/>`).join('');
    if (T.timer?.start) h += lineSvg(P, T.timer.start, 'var(--text)');
    if (T.timer?.finish) h += lineSvg(P, T.timer.finish, RED);
    (T.timer?.splits || []).forEach(g => { h += lineSvg(P, g, 'var(--accent2)', 5); });
    if (car) { const c = P.fwd(car); h += `<circle cx="${c[0]}" cy="${c[1]}" r="9" fill="var(--accent)" stroke="#fff" stroke-width="3"/>`; }
    svg.setAttribute('viewBox', `0 0 ${box.w} ${box.h}`); svg.innerHTML = h;
  }

  // ---------------------------------------------------------------- sheets: the line, the autocross start and finish, the splits
  function hideSheet() { $('trkSheet').classList.add('hidden'); T.view = 'run'; T.sel = null; }
  function sheet(kind) {
    T.view = kind; T.sel = null;
    const btn = (id, key, cls = '') => `<button id="${id}" class="${cls}">${t(key)}</button>`;
    const S = {
      line: [t('trk.line_title'), t('trk.line_text'), btn('trkHere', 'trk.set_here', 'primary') + btn('trkSkip', 'trk.later')],
      start_ax: [t('trk.ax_title'), t('trk.ax_text'), btn('trkHere', 'trk.set_start', 'primary') + btn('trkSkip', 'common.cancel')],
      finish: [t('trk.finish_title'), t('trk.finish_text'), btn('trkUse', 'trk.use_finish', 'primary') + btn('trkSkip', 'trk.later')],
      splits: [t('trk.splits_title'), t('trk.splits_text'), btn('trkDone', 'trk.done', 'primary') + btn('trkRedo', 'trk.redo') + btn('trkClear', 'trk.clear')],
    }[kind];
    $('trkSheetTitle').textContent = S[0]; $('trkSheetText').textContent = S[1]; $('trkSheetBtns').innerHTML = S[2];
    $('trkSheet').classList.remove('hidden'); T.pick = null; drawPick();
    const on = (id, fn) => { const b = $(id); if (b) b.onclick = fn; };
    on('trkSkip', () => { if (kind === 'start_ax' && !T.timer.start) { end('cancel'); return; } hideSheet(); paint(); });
    on('trkHere', () => {
      const p = T.timer?.last || (state.pos && { lon: state.pos[0], lat: state.pos[1], hdg: state.heading });
      if (!p) { toast(t('trk.no_gps'), 3000); return; }
      // the line across the track here: its direction from the outline (parked, the car's heading means nothing)
      const g = gateAcross([p.lon, p.lat], outlineHeading([p.lon, p.lat]) ?? p.hdg ?? state.heading ?? 0, undefined, null);
      T.timer.start = g; if (T.mode === 'circuit') savePlace({ start: g });
      logEvent('track_line', { how: 'here', mode: T.mode }); hideSheet(); paint();
    });
    on('trkUse', () => {
      if (!T.pick) { toast(t('trk.tap_first'), 3000); return; }
      const e = T.timer.finishFromTap(T.pick);
      if (!e) { toast(t('trk.finish_off_line'), 4000); return; }
      logEvent('track_line', { how: 'tap', mode: 'finish' }); hideSheet(); onEvent(e);
    });
    on('trkDone', () => { savePlace({ splits: T.timer.splits }); logEvent('track_splits', { n: T.timer.splits.length }); hideSheet(); paint(); });
    on('trkRedo', () => { const b = T.timer.best(); if (b) { T.timer.splits = suggestSplits(b.samples); drawPick(); } });
    on('trkClear', () => { T.timer.splits = []; drawPick(); });
  }
  function outlineHeading(p) {
    let best = null;
    for (const l of T.track?.lines || []) for (let i = 0; i < l.length - 1; i++) {
      const d = dist(p, l[i]) + dist(p, l[i + 1]); if (!best || d < best.d) best = { d, h: heading(l[i], l[i + 1]) };
    }
    return best && best.d < 200 ? best.h : null;
  }
  // the sheet's map: tap a spot on the outline / the run's line (the line, the finish), or a split point then where it goes
  function pickLines() {
    if (T.view === 'finish') return [T.timer.pending?.samples.map(x => [x.lon, x.lat]) || []];
    if (T.view === 'splits') return [T.timer.best()?.samples.map(x => [x.lon, x.lat]) || []];
    return outline();
  }
  function drawPick() {
    const svg = $('trkPick'), box = { w: 760, h: 340, pad: 24 }, lines = pickLines(); T.pickP = project(lines, box);
    const P = T.pickP; if (!P) { svg.innerHTML = `<text x="380" y="170" text-anchor="middle" fill="var(--muted)" font-size="22">${t('trk.no_outline')}</text>`; return; }
    let h = lines.map(l => `<path d="${path(P, l)}" fill="none" stroke="var(--accent)" stroke-width="7" stroke-linecap="round" stroke-linejoin="round" opacity=".8"/>`).join('');
    if (T.timer?.start) h += lineSvg(P, T.timer.start, GREEN, 7);
    if (T.view === 'splits') T.timer.splits.forEach((g, i) => { h += lineSvg(P, g, i === T.sel ? RED : 'var(--accent2)', i === T.sel ? 9 : 6); });
    if (T.pick) { const c = P.fwd(T.pick); h += `<circle cx="${c[0]}" cy="${c[1]}" r="16" fill="none" stroke="${RED}" stroke-width="5"/>`; }
    const car = T.timer?.last ? [T.timer.last.lon, T.timer.last.lat] : state.pos;
    if (car && T.view !== 'splits') { const c = P.fwd(car); if (c[0] > -20 && c[0] < box.w + 20 && c[1] > -20 && c[1] < box.h + 20)
      h += `<circle cx="${c[0]}" cy="${c[1]}" r="11" fill="var(--accent)" stroke="#fff" stroke-width="4"/>`; }
    svg.setAttribute('viewBox', `0 0 ${box.w} ${box.h}`); svg.innerHTML = h;
  }
  $('trkPick').addEventListener('click', (ev) => {
    if (!T.pickP) return;
    const r = $('trkPick').getBoundingClientRect(), x = (ev.clientX - r.left) * 760 / r.width, y = (ev.clientY - r.top) * 340 / r.height;
    const ll = T.pickP.back(x, y);
    const lines = pickLines(); let best = null;                     // (onto the line: the nearest point of it)
    for (const l of lines) for (let i = 0; i < l.length; i++) { const d = dist(ll, l[i]); if (!best || d < best.d) best = { d, i, l }; }
    if (!best) return;
    const at = best.l[best.i], h = heading(best.l[Math.max(0, best.i - 1)], best.l[Math.min(best.l.length - 1, best.i + 1)]);
    if (T.view === 'line') { const g = gateAcross(at, h, undefined, null); T.timer.start = g; savePlace({ start: g }); logEvent('track_line', { how: 'tap', mode: T.mode }); hideSheet(); paint(); return; }
    if (T.view === 'finish') { T.pick = at; drawPick(); return; }
    if (T.view === 'splits') {
      const near = T.timer.splits.findIndex(g => dist(at, [(g.a[0] + g.b[0]) / 2, (g.a[1] + g.b[1]) / 2]) < 40);
      if (T.sel == null && near >= 0) T.sel = near;
      else if (T.sel != null) { T.timer.splits[T.sel] = gateAcross(at, h); T.sel = null; }
      else if (near < 0 && T.timer.splits.length < 8) T.timer.splits.push(gateAcross(at, h));
      sortSplits(); drawPick();
    }
  });
  function sortSplits() {                                        // (in order round the lap)
    const b = T.timer.best()?.samples; if (!b) return;
    const idx = (g) => { const m = [(g.a[0] + g.b[0]) / 2, (g.a[1] + g.b[1]) / 2]; let bi = 0, bd = Infinity; b.forEach((s, i) => { const d = dist(m, [s.lon, s.lat]); if (d < bd) { bd = d; bi = i; } }); return bi; };
    T.timer.splits.sort((a, c) => idx(a) - idx(c));
  }
  $('trkEnd').onclick = () => end('button');
  $('trkSplitsBtn').onclick = () => { if (T.timer?.best()) sheet('splits'); else toast(t('trk.splits_after'), 3000); };
  $('trkPit').onclick = () => {                                  // pit / pause: this lap isn't timed; the next crossing starts one
    if (!T.timer) return;
    if (T.timer.pending) { sheet('finish'); return; }
    T.timer.lap = null; logEvent('track_pause', {}); toast(t('trk.paused'), 3000); paint();
  };
  $('trkFinishNow').onclick = () => {                            // autocross: crossing the finish lights now
    if (!T.timer || T.mode !== 'autocross') return;
    const e = T.timer.finishHere(T.timer.last); if (e) { hideSheet(); onEvent(e); }
  };

  // voice commands (bin/hu_listen.py): "track mode", "autocross", "end track mode", "finish"
  function voice(cmd) {
    if (cmd.what === 'finish') { if (T.on && T.mode === 'autocross') $('trkFinishNow').onclick(); else return false; return true; }
    if (cmd.on === false) { end('voice'); return true; }
    if (!T.available) return false;
    start(cmd.what === 'autocross' ? 'autocross' : 'circuit', null, 'voice'); return true;
  }
  return { fix, offerCheck, start, end, voice, get on() { return T.on; }, get available() { return T.available; }, _T: T };
}
