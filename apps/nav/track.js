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
//   rallycross    autocross on dirt or grass: after each run its cones (+2 s each, Settings) or off course (DNF),
//                 the runs ranked by the total
//   stage rally   point-to-point stages: made from the map (tap the start, then the finish: the road between) or
//                 by driving them (a recce); pace notes from the road's shape (bin/hu_pacenotes.py) plus your own
//                 voice notes (hold the button on a recce), spoken ahead of each corner on a timed run; a timed
//                 run is only started after "closed stages only" is confirmed (once a session)
//   TSD rally     time-speed-distance: ahead or behind the ideal time at the CAST (set average speed); a route
//                 file from the Mac switches CAST / free zones by mileage, the keypad sets them on the go, or no
//                 CAST at all (just the odometer, the clock and checkpoints)
//   the session   every fix to the head unit as it comes (bin/hu_track.py), and at the end the files for the
//                 analysis app (uploaded to your private repo, and to a HUEXPORT stick)
import { Timer, suggestSplits, gateAcross, fmtTime, fmtDelta, heading, dist, cross, MILE, PathTrack, stageGates, paceList, Pacer, Tsd } from './track-core.js';

const OFFER_EVERY = 20000, OFFER_SPEED = 9, FLUSH_MS = 2000, FLASH_MS = 4000, BAR_FULL = 1.5;
const GREEN = '#1c9a48', RED = '#d7263d', AMBER = '#e08a00';
const AX = (m) => m === 'autocross' || m === 'rallycross';
const MIC = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><rect x="9" y="3" width="6" height="11" rx="3" fill="currentColor"/><path d="M5.5 11a6.5 6.5 0 0 0 13 0M12 17.5V21"/></svg>';

export function setupTrack(ctx) {
  const { $, api, t, toast, logEvent, state, say } = ctx;
  const T = { on: false, timer: null, place: null, track: null, sid: null, buf: [], flushAt: 0, tick: null, fixes: [], offerAt: 0,
              declined: {}, available: false, mile: null, view: 'run', sel: null, flashUntil: 0,
              rx: [], stages: [], stageSel: null, stage: null, run: null, recce: null, note: null, closedOk: false, allRuns: [],
              tsd: null, tsdInfo: null, tsdRoutes: [], tsdSel: null, pad: null, clockOff: 0, pick: null, recording: false };
  const S = () => state.settings || {};
  const imperial = () => state.units !== 'metric';
  const fmtDist = (m) => imperial() ? `${(m / MILE).toFixed(m < 160 ? 2 : 1)} mi` : `${(m / 1000).toFixed(m < 100 ? 2 : 1)} km`;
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
    Object.assign(T, { on: true, mode, track: near, view: 'run', mile: null, fixes: [], buf: [], rx: [], allRuns: [], stage: null, run: null, recce: null,
                       note: null, closedOk: false, tsd: null, tsdInfo: null, pad: null, clockOff: 0, timer: null });
    bodyMode();
    $('track').classList.remove('hidden'); $('trkOffer').classList.add('hidden');
    ctx.onStart?.();
    await api('/api/track', { json: { op: 'mode', on: true, why } }).catch(() => {});
    const here = `${(state.pos?.[1] || 0).toFixed(3)}_${(state.pos?.[0] || 0).toFixed(3)}`;
    const pid = AX(mode) ? `${mode === 'rallycross' ? 'rx' : 'ax'}-${new Date().toISOString().slice(0, 10)}-${here}`
              : mode === 'stage' ? 'stage-rally' : mode === 'tsd' ? 'tsd' : near?.id || `here-${here}`;
    T.place = { id: pid, ...(near?.place || {}) };
    if (mode === 'circuit' && near?.place?.best) {           // (the all-time best lap, for the live delta from the first lap)
      const p = await api(`/api/track/place/${encodeURIComponent(pid)}`).catch(() => null); if (p?.bestLap) T.place.bestLap = p.bestLap;
    }
    if (mode === 'circuit' || AX(mode))
      T.timer = new Timer({ mode: AX(mode) ? 'autocross' : 'circuit', start: mode === 'circuit' ? T.place.start : null, splits: mode === 'circuit' ? T.place.splits || [] : [],
                            allTime: mode === 'circuit' ? T.place.best ?? null : null, ref: mode === 'circuit' ? T.place.bestLap : null });
    const s = await api('/api/track', { json: { op: 'start', place: pid, name: near?.name || '', mode, kind: near?.kind } }).catch(() => null);
    T.sid = s?.session || null;
    logEvent('track_start', { mode, kind: near?.kind || null, saved: !!T.place.start, why });
    clearInterval(T.tick); T.tick = setInterval(paintLive, 100);
    if (mode === 'stage') { await loadStages(); sheet('stages'); }
    else if (mode === 'tsd') { await loadTsd(); sheet('tsd_start'); }
    else if (!T.timer.start) sheet(AX(mode) ? 'start_ax' : 'line'); else hideSheet();
    paint();
  }
  function bodyMode() {
    const b = document.body.classList, m = T.on ? T.mode : null;
    b.toggle('track', !!m); b.toggle('trk-ax', AX(m)); b.toggle('trk-rx', m === 'rallycross'); b.toggle('trk-stage', m === 'stage'); b.toggle('trk-tsd', m === 'tsd');
    b.toggle('trk-recce', !!T.recce);
    $('stgVoice').classList.toggle('hidden', !T.recce); $('stgRecceDone').classList.toggle('hidden', !T.recce);
  }
  async function end(why = 'button') {
    if (!T.on) return;
    T.on = false; clearInterval(T.tick);
    if (T.recording) await clipStop(false);
    closePick();
    await flush(true);
    let laps = (T.timer?.laps || []).map(l => ({ n: l.n, time: l.time, sectors: l.sectors, miles: l.miles, dist: l.dist }));
    let best = T.timer?.best()?.time ?? null;
    if (T.mode === 'rallycross') {                                  // (the runs with their penalties, ranked by the total)
      laps = laps.map(l => { const r = T.rx.find(x => x.n === l.n) || {}; return { ...l, cones: r.cones || 0, penalty: (r.cones || 0) * cone(), dnf: !!r.dnf }; });
      best = rxBest()?.total ?? null;
    }
    if (T.mode === 'stage') { laps = T.allRuns; best = null; }
    const extra = T.mode === 'tsd' && T.tsd ? { checkpoints: T.tsd.marks.map(m => ({ ...m, odo_mi: +(m.odo / MILE).toFixed(3) })), factor: T.tsd.factor,
                                                route: T.tsdInfo?.name || (T.tsd.noCast ? 'no CAST' : 'keypad') } : {};
    if (T.sid) await api('/api/track', { json: { op: 'end', session: T.sid, summary: { mode: T.mode, laps, best, name: T.track?.name || '', ...extra } } }).catch(() => {});
    await api('/api/track', { json: { op: 'mode', on: false, why } }).catch(() => {});
    T.recce = null; bodyMode(); $('track').classList.add('hidden'); hideSheet();
    logEvent('track_end', { laps: laps.length, why, mode: T.mode });
    if (laps.length) toast(t(T.mode === 'circuit' ? 'trk.saved_laps' : 'trk.saved_runs', { n: laps.length, best: fmtTime(best) }), 6000);
    else if (T.mode === 'tsd' && T.tsd?.started) toast(t('trk.saved_session'), 5000);
    T.timer = null; T.sid = null; T.run = null; T.tsd = null;
    ctx.onEnd?.();
  }

  // ---------------------------------------------------------------- each fix (ten a second)
  function fix(f) {
    if (!T.on || f.lat == null) return;
    const tt = f.time ? Date.parse(f.time) / 1000 : Date.now() / 1000;
    const p = { t: tt, lon: f.lon, lat: f.lat, v: f.speed || 0, hdg: f.track };
    T.fixes.push(performance.now()); while (T.fixes.length && performance.now() - T.fixes[0] > 2000) T.fixes.shift();
    T.lastFixAt = performance.now(); T.lastP = p;
    if (T.timer) for (const e of T.timer.fix(p)) onEvent(e);
    if (T.recce) recceFix(p);
    if (T.run) stageFix(p);
    if (T.tsd) for (const e of T.tsd.fix(p)) tsdEvent(e);
    T.buf.push({ t: +tt.toFixed(2), lat: f.lat, lon: f.lon, v: f.speed ?? null, hdg: f.track ?? null, alt: f.alt ?? null,
                 gx: f.g?.x ?? null, gy: f.g?.y ?? null, lap: T.timer?.lap?.n ?? null });
    if (Date.now() - T.flushAt > FLUSH_MS) flush();
    if (T.view === 'run' && T.timer && T.mode !== 'stage') paintMap();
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
    if (e.type === 'run_start' && T.run) { T.run.pacer.reset(); T.run.path.reset(); T.note = null; }
    if (e.type === 'run' && T.mode === 'rallycross') {              // (the penalties first; the time is said with them)
      T.rx.push({ n: e.n, time: e.time, cones: 0, dnf: false }); T.rxEdit = e.n;
      logEvent('track_lap', { n: e.n, time: e.time, mode: 'rallycross' }); sheet('penalty'); paint(); return;
    }
    if (e.type === 'run' && T.mode === 'stage' && T.stage) {
      const last = T.stage.lastTime; T.stage.runs = (T.stage.runs || 0) + 1;
      T.allRuns.push({ n: T.allRuns.length + 1, time: e.time, stage: T.stage.name, vsLast: last != null ? +(e.time - last).toFixed(3) : null });
      savePlace({ lastTime: e.time, runs: T.stage.runs }); T.stage.lastTime = e.time; T.note = null;
    }
    if (e.type === 'lap' || e.type === 'run') {
      const vs = e.vsBest ?? e.vsPrev, tag = e.allTimeBest && e.vsAllTime != null ? t('trk.alltime_best') : e.best && e.n > 1 ? t('trk.new_best') : '';
      flash(e); logEvent('track_lap', { n: e.n, time: e.time, best: e.best, alltime: e.allTimeBest });
      callout(t(e.type === 'run' ? 'trk.say_run' : 'trk.say_lap', { n: e.n, time: spoken(e.time), delta: vs != null ? fmtDelta(vs, 1).replace('−', '-') : '' }) + (tag ? `, ${tag}` : ''), 'lap');
      if (e.allTimeBest && (T.mode === 'circuit' || T.mode === 'stage')) saveBest(e.lap);
      if (e.n === 1 && !(T.timer.splits || []).length && T.mode !== 'stage') {          // after the first lap: the split points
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
    if (T.mode !== 'circuit' && T.mode !== 'stage' && !('splits' in data)) return;
    Object.assign(T.place, data);
    api('/api/track', { json: { op: 'place', id: T.place.id, name: T.track?.name || '', kind: T.track?.kind || T.mode, mode: T.mode, ...data } }).catch(() => {});
  }

  // ---------------------------------------------------------------- the screens
  function paint() {
    if (!T.on) return;
    bodyMode();
    if (T.mode === 'stage') return paintStage();
    if (T.mode === 'tsd') return paintTsdInfo();
    const tm = T.timer, best = tm.best(), last = tm.laps[tm.laps.length - 1];
    $('trkLabel').textContent = tm.running ? t(AX(T.mode) ? 'trk.run_n' : 'trk.lap_n', { n: tm.lap.n })
      : t(AX(T.mode) ? 'trk.staged' : 'trk.waiting');
    $('trkChip').textContent = T.track?.name || t(T.mode === 'rallycross' ? 'set.track_rallycross' : AX(T.mode) ? 'trk.autocross' : 'trk.track');
    $('trkLast').textContent = fmtTime(last?.time); $('trkBest').textContent = fmtTime(best?.time);
    $('trkBestLbl').textContent = best ? t('trk.best_n', { n: best.n }) : t('trk.best');
    $('trkAll').textContent = fmtTime(tm.allTime);
    $('trkAllCell').classList.toggle('hidden', AX(T.mode));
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
    if (T.mode === 'rallycross') {                                  // the runs with their penalties, in place of the splits
      $('trkSplits').innerHTML = rxTable(); const b = rxBest(), l = T.rx[T.rx.length - 1];
      $('trkLast').textContent = l ? (l.dnf ? 'DNF' : fmtTime(rxScore(l))) : '–'; $('trkBest').textContent = fmtTime(b?.total);
      $('trkBestLbl').textContent = b ? t('trk.best_n', { n: b.n }) : t('trk.best');
    }
    paintMap();
  }
  const cell = (d) => d == null ? '<span></span>' : `<span style="color:${d <= 0 ? GREEN : RED}">${fmtDelta(d)}</span>`;
  function paintLive() {
    if (!T.on) return;
    if (T.mode === 'stage') return paintStageLive();
    if (T.mode === 'tsd') return paintTsdLive();
    if (!T.timer) return;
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
    $('trkSheet').classList.remove('list'); $('trkSheetBody').innerHTML = '';
    if (RALLY_SHEETS[kind]) { RALLY_SHEETS[kind](); $('trkSheet').classList.remove('hidden'); return; }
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
    if (!T.timer || !AX(T.mode)) return;
    const e = T.timer.finishHere(T.timer.last); if (e) { hideSheet(); onEvent(e); }
  };

  // ================================================================ rallycross: penalties
  const cone = () => +(S().rxCone ?? 2);
  const rxScore = (r) => r.dnf ? null : r.time + (r.cones || 0) * cone();
  function rxBest() {
    let b = null;
    for (const r of T.rx) { const s = rxScore(r); if (s != null && (!b || s < b.total)) b = { n: r.n, total: s }; }
    return b;
  }
  function rxTable() {
    if (!T.rx.length) return `<p class="muted">${t('trk.rx_none')}</p>`;
    const b = rxBest();
    return `<div class="trkSplit lbl"><span>${t('trk.run')}</span><span>${t('trk.rx_raw')}</span><span>${t('trk.rx_pen')}</span><span>${t('trk.rx_total')}</span></div>` +
      T.rx.slice(-6).map(r => `<div class="trkSplit"><span class="lbl">${r.n}</span><span>${fmtTime(r.time)}</span><span>${r.dnf ? 'DNF' : r.cones ? `+${r.cones * cone()}` : '–'}</span>` +
        `<b style="color:${r.dnf ? RED : b?.n === r.n ? GREEN : 'inherit'}">${r.dnf ? 'DNF' : fmtTime(rxScore(r))}</b></div>`).join('');
  }

  // ================================================================ stage rally
  const nSplits = (len) => Math.min(6, Math.max(1, Math.round(len / 2000)));
  async function loadStages() {
    const r = await api('/api/track?stages=1').catch(() => null); T.stages = r?.stages || [];
    if (!T.stages.some(x => x.id === T.stageSel)) T.stageSel = T.stages[0]?.id || null;
  }
  async function openStage(id) {
    const p = await api(`/api/track/place/${encodeURIComponent(id)}`).catch(() => null);
    return p?.line?.length > 1 ? { id, ...p } : null;
  }
  function beginRunSheet() { if (!T.stageSel) return; if (!T.closedOk) sheet('closed'); else beginRun(T.stageSel); }
  async function beginRun(id) {
    const st = await openStage(id); if (!st) { toast(t('trk.stage_missing'), 4000); return; }
    const g = stageGates(st.line, nSplits(st.length_m || 0)); if (!g) { toast(t('trk.stage_short'), 4000); return; }
    T.stage = st; T.track = { name: st.name, kind: 'stage' }; T.place = { id, best: st.best, bestLap: st.bestLap };
    T.timer = new Timer({ mode: 'autocross', start: g.start, finish: g.finish, splits: g.splits, ref: st.bestLap, allTime: st.best ?? null });
    const list = paceList(st.notes, st.voice, S().paceNotes || 'both');
    T.run = { path: new PathTrack(st.line), pacer: new Pacer(list, +(S().paceLead || 4)), s: 0, len: g.length };
    T.note = null; T.recce = null;
    api('/api/say/prepare', { json: { answer: true, items: list.filter(n => !n.voice).slice(0, 80).map(n => ({ key: 'answer', text: n.text })) } }).catch(() => {});
    logEvent('stage_run', { notes: list.length, km: +(g.length / 1000).toFixed(1) });
    hideSheet(); paint();
  }
  function stageFix(p) {
    const R = T.run, at = R.path.at(p.lon, p.lat); if (!at) return;
    R.s = at.s; R.off = at.d;
    const live = T.recce ? T.recce.started : T.timer?.running;          // (notes on a timed run, and while driving a recce)
    if (!live || at.d > 60) return;
    for (const n of R.pacer.due(at.s, p.v)) callNote(n);
  }
  function callNote(n) {
    T.note = n; logEvent('pace_note', { voice: !!n.voice });
    if (n.voice) api('/api/track', { json: { op: 'clip_play', id: T.stage?.id || '', cid: n.cid } }).catch(() => {});
    else say(n.text);
  }
  // a recce: the stage driven slowly - its line for better notes, and your own notes said at their spots
  async function startRecce(id) {
    const st = id ? await openStage(id) : null;
    if (id && !st) { toast(t('trk.stage_missing'), 4000); return; }
    T.stage = st; T.track = { name: st?.name || t('trk.new_stage'), kind: 'stage' }; T.timer = null; T.note = null;
    T.recce = { id: st?.id || null, gates: st ? stageGates(st.line, 1) : null, started: !st, line: [], voice: [], dist: 0, last: null, t0: null };
    T.run = st ? { path: new PathTrack(st.line), pacer: new Pacer(paceList(st.notes, st.voice, 'both'), +(S().paceLead || 4)), s: 0, len: st.length_m || 0 } : null;
    logEvent('stage_recce', { existing: !!st });
    hideSheet(); paint();
  }
  function recceFix(p) {
    const R = T.recce, prev = R.last; R.last = p;
    if (!R.started) { if (prev && R.gates && cross(R.gates.start, prev, p) != null) { R.started = true; R.t0 = p.t; } else return; }
    if (R.t0 == null) R.t0 = p.t;
    if (prev) R.dist += dist([prev.lon, prev.lat], [p.lon, p.lat]);
    const lastPt = R.line[R.line.length - 1];
    if (!lastPt || dist(lastPt, [p.lon, p.lat]) >= 3) R.line.push([+p.lon.toFixed(7), +p.lat.toFixed(7)]);
    if (R.gates && R.line.length > 20 && prev && cross(R.gates.finish, prev, p) != null) finishRecce();     // (the stage's own finish)
  }
  async function finishRecce() {
    const R = T.recce; if (!R) return;
    if (R.line.length < 10) { toast(t('trk.recce_short'), 4000); return; }
    if (T.recording) await clipStop(true);
    T.recce = null; T.run = null;
    const r = await api('/api/track', { json: { op: 'recce_done', id: R.id || '', line: R.line, voice: R.id ? [] : R.voice } }).catch(() => null);
    if (r?.ok) { T.stageSel = r.id; toast(t('trk.recce_saved', { n: (r.place?.notes || []).length, v: (r.place?.voice || []).length }), 5000); }
    else toast(t('trk.recce_failed'), 4000);
    await loadStages(); sheet('stages'); paint();
  }
  async function clipStart() {
    if (!T.recce || T.recording) return;
    T.recording = true; $('stgRec').classList.add('on'); $('stgRecTxt').textContent = t('trk.rec_on');
    const r = await api('/api/track', { json: { op: 'clip_start', id: T.recce.id || '' } }).catch(() => null);
    if (!r?.ok) { T.recording = false; $('stgRec').classList.remove('on'); $('stgRecTxt').textContent = t('trk.rec_hold'); toast(t(r?.error === 'no_mic' || r?.error === 'mic' ? 'trk.rec_no_mic' : 'trk.rec_failed'), 4000); }
  }
  async function clipStop(keep = true) {
    if (!T.recording) return;
    T.recording = false; $('stgRec').classList.remove('on'); $('stgRecTxt').textContent = t('trk.rec_hold');
    const p = T.lastP, at = T.run ? T.run.s : T.recce?.dist || 0;
    const r = await api('/api/track', { json: { op: 'clip_stop', id: T.recce?.id || '', at, lon: p?.lon, lat: p?.lat } }).catch(() => null);
    if (!keep) return;
    if (r?.ok) { T.recce?.voice.push(r.note); toast(t('trk.rec_saved', { at: fmtDist(at) }), 2500); logEvent('stage_voice_note', { ms: r.note.ms }); }
    else if (r?.error === 'short') toast(t('trk.rec_short'), 2500);
  }
  $('stgRec').innerHTML = MIC;
  $('stgRec').addEventListener('pointerdown', (e) => { e.preventDefault(); clipStart(); });
  for (const ev of ['pointerup', 'pointercancel', 'pointerleave']) $('stgRec').addEventListener(ev, () => clipStop(true));
  $('stgRecceDone').onclick = () => finishRecce();
  $('stgList').onclick = async () => { if (T.recording) await clipStop(true); T.recce = null; T.run = null; T.timer = null; await loadStages(); sheet('stages'); paint(); };
  $('stgEnd').onclick = () => end('button');
  // a new stage from the map: tap its start, then its finish - the road between them, from the routing
  function bar(text, btns) {
    $('trkMapBar').classList.remove('hidden'); $('trkMapBarText').textContent = text;
    $('trkMapBarBtns').innerHTML = btns.map(([id, key, cls]) => `<button id="${id}" class="${cls || 'ghost'}">${t(key)}</button>`).join('');
    const on = (id, fn) => { const b = $(id); if (b) b.onclick = fn; };
    on('trkMbCancel', async () => { closePick(); await loadStages(); sheet('stages'); });
    on('trkMbAgain', () => newFromMap());
    on('trkMbSave', async () => {
      const P = T.pick; if (!P?.line) return;
      const r = await api('/api/track', { json: { op: 'stage_new', line: P.line, name: P.name } }).catch(() => null);
      closePick();
      if (r?.ok) { T.stageSel = r.id; toast(t('trk.stage_saved', { name: r.place?.name || P.name, n: (r.place?.notes || []).length }), 5000); }
      else toast(t('trk.stage_failed'), 4000);
      await loadStages(); sheet('stages');
    });
  }
  function closePick() {
    ctx.mapTap?.(null); if (T.pick) ctx.showLine?.(null, []);
    T.pick = null; document.body.classList.remove('trk-pick'); $('trkMapBar').classList.add('hidden');
  }
  function stageName(r) {
    const m = (r.maneuvers || []).filter(x => x.streets?.length).sort((a, b) => (b.length || 0) - (a.length || 0))[0];
    return m?.streets?.[0] || t('trk.stage_n', { n: T.stages.length + 1 });
  }
  function newFromMap() {
    hideSheet(); T.pick = { a: null, b: null, line: null }; document.body.classList.add('trk-pick');
    ctx.showLine?.(null, []); bar(t('trk.tap_start'), [['trkMbCancel', 'common.cancel']]);
    ctx.mapTap?.(async (ll) => {
      const P = T.pick; if (!P) return;
      if (!P.a) { P.a = ll; ctx.showLine?.(null, [ll]); bar(t('trk.tap_finish'), [['trkMbCancel', 'common.cancel']]); return; }
      if (P.b) return;
      P.b = ll; ctx.showLine?.(null, [P.a, ll]); bar(t('trk.stage_routing'), [['trkMbCancel', 'common.cancel']]);
      const r = await api('/api/route', { json: { from: P.a, to: P.b, style: 'fastest', avoid: 'off' } }).catch(() => null);
      if (T.pick !== P) return;
      if (!r?.shape?.length) { P.b = null; bar(t('trk.stage_no_road'), [['trkMbAgain', 'trk.pick_again'], ['trkMbCancel', 'common.cancel']]); return; }
      P.line = r.shape; P.name = stageName(r);
      ctx.showLine?.(r.shape, [r.shape[0], r.shape[r.shape.length - 1]]);
      bar(t('trk.stage_found', { name: P.name, dist: fmtDist(new PathTrack(r.shape).length) }),
          [['trkMbSave', 'trk.save_stage', 'primary'], ['trkMbAgain', 'trk.pick_again'], ['trkMbCancel', 'common.cancel']]);
    });
  }
  function paintStage() {
    const R = T.run, tm = T.timer, name = T.stage?.name || T.track?.name || '';
    $('stgLabel').textContent = T.recce ? t('trk.recce_n', { name }) : tm?.running ? t('trk.stage_run', { name, n: tm.lap.n }) : R ? t('trk.stage_staged', { name }) : t('trk.stages');
    const best = tm?.best(), last = tm?.laps[tm.laps.length - 1], n = (tm?.splits || []).length, rows = [];
    for (let i = 0; i <= n && n && tm; i++) {
      const cur = tm.lap?.splitT?.[i], vb = cur != null && best?.sectors?.[i] != null ? cur - best.sectors[i] : null;
      rows.push(`<div class="trkSplit"><span class="lbl">S${i + 1}</span><b>${cur != null ? fmtTime(cur, 1) : '…'}</b><span></span>${cell(vb)}</div>`);
    }
    $('stgSplits').innerHTML = T.recce ? recceList() : (rows.length ? rows.join('') : '') +
      (last ? `<div class="row trkRow small"><span>${t('trk.last')} <b>${fmtTime(last.time)}</b></span><span>${t('trk.best')} <b>${fmtTime(best?.time)}</b></span></div>` : '');
  }
  function recceList() {
    const v = T.recce?.voice || [];
    return `<div class="lbl">${t('trk.recce_notes', { n: v.length })}</div>` + v.slice(-4).map(x => `<div class="trkSplit"><span class="lbl">🎙</span><span>${fmtDist(x.at)}</span><span>${(x.ms / 1000).toFixed(1)} s</span><span></span></div>`).join('');
  }
  const noteHtml = (n) => n ? (n.voice ? `🎙 ${t('trk.voice_note')}` : n.text.replace(/, /g, ' · ').split(' ').map(w => /^(tightens|opens|long|into|hairpin|square)$/.test(w) ? `<span class="mod">${w}</span>` : w).join(' ')) : '';
  function paintStageLive() {
    const R = T.run, tm = T.timer, k = imperial() ? 2.23694 : 3.6;
    const lagged = T.lastFixAt ? (performance.now() - T.lastFixAt) / 1000 : 0;
    const L = tm?.running ? tm.live(tm.last.t + Math.min(lagged, 1)) : null;
    if (T.recce) $('stgTime').textContent = fmtDist(T.recce.dist);
    else $('stgTime').textContent = L ? fmtTime(L.lap, 1) : tm?.laps.length ? fmtTime(tm.laps[tm.laps.length - 1].time) : '0.0';
    const d = L?.delta; $('stgDelta').textContent = d != null ? fmtDelta(d, 1) : '–'; $('stgDelta').style.color = d == null ? '' : d <= 0 ? GREEN : RED;
    $('stgDeltaLbl').classList.toggle('hidden', !!T.recce); $('stgDelta').classList.toggle('hidden', !!T.recce);
    const len = R?.len || 0, s = Math.min(len, R?.s || 0);
    $('stgProgFill').style.width = len ? `${Math.round(100 * s / len)}%` : '0%';
    $('stgDist').textContent = len ? t('trk.stage_of', { s: fmtDist(s), len: fmtDist(len) }) : '';
    $('stgToGo').textContent = len ? t('trk.stage_to_go', { d: fmtDist(len - s) }) : '';
    const hz = T.fixes.length / 2; $('stgChip').textContent = `${t('trk.gps_hz', { hz: Math.round(hz) })} · ${Math.round((T.lastP?.v || 0) * k)} ${imperial() ? 'mph' : 'km/h'}`;
    $('stgNoteLbl').textContent = T.note ? t('trk.pace_note') : R?.pacer.list.length ? t('trk.pace_ready', { n: R.pacer.list.length }) : T.recce && !T.recce.started ? t('trk.recce_wait') : '';
    $('stgNote').innerHTML = noteHtml(T.note);
    $('stgNext').innerHTML = R ? R.pacer.next(2).map(noteHtml).join(' · ') : '';
    $('trkFlash').classList.toggle('hidden', Date.now() > T.flashUntil);
  }

  // ================================================================ TSD rally
  const tsdPer = () => (T.tsdInfo?.unit || (imperial() ? 'mi' : 'km')) === 'km' ? 1000 : MILE;
  const tsdSpeedK = () => (T.tsdInfo?.unit || (imperial() ? 'mi' : 'km')) === 'km' ? 3.6 : 2.23694;
  const tsdUnit = () => T.tsdInfo?.unit || (imperial() ? 'mi' : 'km');
  async function loadTsd() {
    const r = await api('/api/track?tsd=1').catch(() => null); T.tsdRoutes = r?.tsd || [];
    if (!T.tsdRoutes.some(x => x.file === T.tsdSel)) T.tsdSel = T.tsdRoutes.find(x => x.rows.length)?.file || null;
  }
  function beginTsd(o) {
    T.tsd = new Tsd({ factor: +(S().tsdFactor || 1), rows: o.rows || [], noCast: !!o.noCast });
    T.tsdInfo = { unit: o.unit || (imperial() ? 'mi' : 'km'), name: o.name || '' };
    T.track = { name: o.name || t(o.noCast ? 'trk.tsd_nocast' : 'trk.tsd_keypad'), kind: 'tsd' };
    logEvent('tsd_start', { how: o.noCast ? 'nocast' : o.rows?.length ? 'route' : 'keypad', rows: o.rows?.length || 0 });
    pad(null); hideSheet(); paint();                              // (the keypad of an earlier session closed)
    if (o.pad) pad('cast');
  }
  const tsdNow = () => T.tsd?.last?.t ?? Date.now() / 1000;
  function tsdEvent(e) {
    if (e.type === 'cast') { const v = Math.round(e.cast * tsdSpeedK()); toast(t('trk.tsd_cast_now', { v }), 3500); say(t('trk.tsd_say_cast', { v })); }
    else if (e.type === 'free') { toast(t(e.on ? 'trk.tsd_free_start' : 'trk.tsd_free_end'), 3500); say(t(e.on ? 'trk.tsd_free_start' : 'trk.tsd_free_end')); }
    else if (e.type === 'cp_due') { const m = T.tsd.mark(e.name, tsdNow()); say(t('trk.tsd_say_cp', { name: m.name })); }
    else if (e.type === 'note') { toast(e.text, 6000); say(e.text); }
    paint();
  }
  function paintTsdLive() {
    const z = T.tsd; if (!z) return;
    const lag = T.lastFixAt ? Math.min(1, (performance.now() - T.lastFixAt) / 1000) : 0, now = z.started ? (z.tLast ?? tsdNow()) + lag : tsdNow();
    const d = z.started ? z.delta() : null, per = tsdPer(), k = tsdSpeedK();          // (at the last fix: no saw-tooth between fixes)
    $('tsdLabel').textContent = `${t('trk.tsd')} · ${T.track?.name || ''}`;
    if (z.noCast) { $('tsdDeltaLbl').textContent = t('trk.tsd_elapsed'); $('tsdDelta').textContent = fmtTime(z.elapsed(now), 1); $('tsdDelta').style.color = ''; $('tsdAdvice').textContent = z.started ? '' : t('trk.tsd_press_go'); }
    else if (!z.started) { $('tsdDeltaLbl').textContent = t('trk.tsd_vs_ideal'); $('tsdDelta').textContent = '–'; $('tsdDelta').style.color = ''; $('tsdAdvice').textContent = z.cast ? t('trk.tsd_press_go') : t('trk.tsd_need_cast'); }
    else if (d == null) { $('tsdDelta').textContent = '–'; $('tsdAdvice').textContent = t('trk.tsd_need_cast'); }
    else {
      $('tsdDeltaLbl').textContent = t('trk.tsd_vs_ideal');
      $('tsdDelta').textContent = `${d >= 0 ? '+' : '−'}${Math.abs(d).toFixed(1)} s`;
      const col = z.free ? '' : Math.abs(d) <= 1 ? GREEN : d > 0 ? RED : AMBER; $('tsdDelta').style.color = col; $('tsdAdvice').style.color = col;
      const need = z.advise(60), diff = need == null ? 0 : Math.round(Math.abs(need - z.cast) * k);
      $('tsdAdvice').textContent = z.free ? t('trk.tsd_free_on') : Math.abs(d) <= 1 ? t('trk.tsd_on_time') : t(d > 0 ? 'trk.tsd_late' : 'trk.tsd_early', { n: Math.max(1, diff), unit: tsdUnit() === 'km' ? 'km/h' : 'mph' });
    }
    const clock = new Date((now + T.clockOff) * 1000);
    $('tsdClock').textContent = clock.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false });
    $('tsdElapsed').textContent = z.started ? fmtTime(z.elapsed(now), 0) : '–';
    $('tsdOdo').innerHTML = `${(z.odo() / per).toFixed(2)} <small class="muted">${tsdUnit()}</small>`;
    $('tsdCast').textContent = z.noCast || !z.cast ? '–' : Math.round(z.cast * k);
    $('tsdSpeed').textContent = Math.round((z.last?.v || 0) * k);
    const el = z.elapsed(now); $('tsdAvg').textContent = z.started && el > 5 ? Math.round(z.odo() / el * k) : '–';
    $('tsdFree').classList.toggle('hidden', !z.free); $('tsdFreeBtn').classList.toggle('on', z.free);
    $('tsdGo').textContent = t(z.started ? 'trk.tsd_restart' : 'trk.tsd_go');
    $('tsdCastBtn').classList.toggle('hidden', false);
  }
  function paintTsdInfo() {
    const z = T.tsd; if (!z || T.pad) return;
    const per = tsdPer(), k = tsdSpeedK(), u = tsdUnit();
    const what = (r) => r.cast != null ? `${t('trk.tsd_cast')} ${Math.round(r.cast * k)}` : r.free === true ? t('trk.tsd_free') : r.free === false ? t('trk.tsd_resume') : r.cp ? r.cp : r.note || '';
    const up = z.upcoming(4);
    $('tsdInfo').innerHTML = `<div class="lbl">${t('trk.tsd_factor', { f: z.factor.toFixed(4) })}</div>` +
      (up.length ? `<div class="lbl">${t('trk.tsd_next')}</div>` + up.map(r => `<div class="rowi"><b>${(r.at / per).toFixed(2)} ${u}</b><span>${what(r)}</span></div>`).join('') : '') +
      (z.marks.length ? `<div class="lbl">${t('trk.tsd_cps')}</div>` + z.marks.slice(-4).map(m => `<div class="rowi"><b>${m.name}</b><span>${(m.odo / per).toFixed(2)} ${u}</span><span>${fmtTime(m.t, 0)}</span>` +
        `<span style="color:${m.delta == null ? 'inherit' : Math.abs(m.delta) <= 1 ? GREEN : m.delta > 0 ? RED : AMBER}">${m.delta == null ? '' : `${m.delta >= 0 ? '+' : '−'}${Math.abs(m.delta).toFixed(1)}`}</span></div>`).join('') : '') +
      (!up.length && !z.marks.length ? `<p class="muted">${t(z.rows.length ? 'trk.tsd_route_done' : 'trk.tsd_no_route')}</p>` : '');
  }
  // the navigator's keypad: a new CAST, an odometer check, or the small corrections
  function pad(kind) {
    T.pad = kind === null ? null : { kind, v: '' };
    $('tsdPad').classList.toggle('hidden', !T.pad); $('tsdInfo').classList.toggle('hidden', !!T.pad);
    if (!T.pad) { paintTsdInfo(); return; }
    drawPad();
  }
  function drawPad() {
    const P = T.pad, z = T.tsd, per = tsdPer(), u = tsdUnit(), k = tsdSpeedK();
    const key = (v, cls = '') => `<button class="ghost ${cls}" data-k="${v}">${v === 'del' ? '⌫' : v}</button>`;
    if (P.kind === 'adjust') {
      $('tsdPad').innerHTML = `<div class="padLbl lbl">${t('trk.tsd_adjust')}</div>` +
        `<button class="ghost wide" data-a="odo-">${t('trk.tsd_odo')} −0.01</button><button class="ghost wide" data-a="odo+">${t('trk.tsd_odo')} +0.01</button>` +
        `<button class="ghost wide" data-a="clk-">${t('trk.tsd_clock')} −1 s</button><button class="ghost wide" data-a="clk+">${t('trk.tsd_clock')} +1 s</button>` +
        `<button class="ghost wide" data-a="check">${t('trk.tsd_odo_check')}</button><button class="primary wide" data-a="close">${t('trk.done')}</button>`;
    } else {
      const lbl = P.kind === 'cast' ? t('trk.tsd_pad_cast', { at: `${(z.odo() / per).toFixed(2)} ${u}`, unit: u === 'km' ? 'km/h' : 'mph' }) : t('trk.tsd_pad_odo', { unit: u });
      $('tsdPad').innerHTML = `<div class="padLbl lbl">${lbl}</div><div class="padVal">${P.v || (P.kind === 'cast' && z.cast ? `<span class="muted">${Math.round(z.cast * k)}</span>` : '<span class="muted">–</span>')}</div>` +
        ['1', '2', '3', 'del', '4', '5', '6', '0', '7', '8', '9', P.kind === 'odo' ? '.' : ''].map(v => v ? key(v) : '<span></span>').join('') +
        `<button class="ghost wide" data-a="close">${t('common.cancel')}</button><button class="primary wide" data-a="set">${t('trk.tsd_set')}</button>`;
    }
    $('tsdPad').querySelectorAll('[data-k]').forEach(b => b.onclick = () => {
      const v = b.dataset.k; if (v === 'del') P.v = P.v.slice(0, -1); else if (P.v.length < 6 && !(v === '.' && P.v.includes('.'))) P.v += v; drawPad();
    });
    $('tsdPad').querySelectorAll('[data-a]').forEach(b => b.onclick = () => padAction(b.dataset.a));
  }
  function padAction(a) {
    const z = T.tsd, P = T.pad, per = tsdPer(), k = tsdSpeedK();
    if (a === 'close') return pad(null);
    if (a === 'odo-' || a === 'odo+') { z.adjust((a === 'odo+' ? 1 : -1) * 0.01 * per); logEvent('tsd_odo_adjust', {}); return; }
    if (a === 'clk-' || a === 'clk+') { T.clockOff += a === 'clk+' ? 1 : -1; return; }
    if (a === 'check') return pad('odo');
    if (a === 'set') {
      const v = parseFloat(P.v); if (!(v > 0)) return;
      if (P.kind === 'cast') { if (v < 1 || v > 120) return; z.setCast(v / k); toast(t('trk.tsd_cast_now', { v: Math.round(v) }), 3000); logEvent('tsd_cast', { v }); }
      else { const f = z.calibrate(v * per); saveSettings({ tsdFactor: +f.toFixed(5) }); toast(t('trk.tsd_factor_set', { f: f.toFixed(4) }), 4000); logEvent('tsd_odo_check', { f: +f.toFixed(4) }); }
      return pad(null);
    }
  }
  const saveSettings = (s) => api('/api/settings', { json: s }).then(r => { if (r) state.settings = r; }).catch(() => {});
  let goArmed = 0;
  $('tsdGo').onclick = () => {
    const z = T.tsd; if (!z) return;
    if (z.started && Date.now() - goArmed > 3000) { goArmed = Date.now(); toast(t('trk.tsd_restart_confirm'), 3000); return; }
    z.go(tsdNow()); goArmed = 0; logEvent('tsd_go', {}); say(t('trk.tsd_say_go')); paint();
  };
  $('tsdCp').onclick = () => {
    const z = T.tsd; if (!z?.started) { toast(t('trk.tsd_press_go'), 3000); return; }
    const m = z.mark(null, tsdNow()); toast(t('trk.tsd_cp_marked', { name: m.name }), 3000); say(t('trk.tsd_say_cp', { name: m.name })); logEvent('tsd_cp', {}); paint();
  };
  $('tsdFreeBtn').onclick = () => { const z = T.tsd; if (!z) return; z.setFree(!z.free); logEvent('tsd_free', { on: z.free }); paint(); };
  $('tsdCastBtn').onclick = () => pad(T.pad?.kind === 'cast' ? null : 'cast');
  $('tsdAdjust').onclick = () => pad(T.pad?.kind === 'adjust' ? null : 'adjust');
  $('tsdEnd').onclick = () => end('button');

  // ================================================================ the rally sheets
  const btn = (id, key, cls = '', vars) => `<button id="${id}" class="${cls}">${t(key, vars)}</button>`;
  const on = (id, fn) => { const b = $(id); if (b) b.onclick = fn; };
  function sheetText(title, text, btns, list) {
    $('trkSheetTitle').textContent = title; $('trkSheetText').textContent = text || ''; $('trkSheetBtns').innerHTML = btns;
    $('trkSheet').classList.toggle('list', list != null); if (list != null) $('trkSheetList').innerHTML = list;
  }
  const RALLY_SHEETS = {
    stages() {                                                     // stage rally: your stages, and what to do with one
      const sel = T.stages.find(x => x.id === T.stageSel);
      const list = T.stages.length ? T.stages.map((x, i) => `<div class="trkItem${x.id === T.stageSel ? ' on' : ''}" data-i="${i}"><b>SS${i + 1}</b><span class="grow">${x.name} · ${fmtDist(x.length_m)}</span>` +
        `<span class="chip">${t('trk.stage_chip', { n: x.notes, v: x.voice })}</span></div>`).join('') : `<p class="muted">${t('trk.stages_none')}</p>`;
      sheetText(t('trk.stage_title'), sel ? t('trk.stage_sel', { name: sel.name, best: sel.best ? fmtTime(sel.best) : '–' }) : t('trk.stages_how'),
        (sel ? btn('trkSRun', 'trk.stage_run_btn', 'primary') + btn('trkSRecce', 'trk.recce') + btn('trkSNotes', 'trk.notes') : '') +
        btn('trkSMap', 'trk.stage_from_map', sel ? '' : 'primary') + btn('trkSDrive', 'trk.stage_by_driving') + btn('trkSEnd', 'trk.end', 'warn'), list);
      $('trkSheetList').querySelectorAll('[data-i]').forEach(r => r.onclick = () => { T.stageSel = T.stages[+r.dataset.i].id; sheet('stages'); });
      on('trkSRun', beginRunSheet); on('trkSRecce', () => startRecce(T.stageSel)); on('trkSNotes', () => sheet('notes'));
      on('trkSMap', newFromMap); on('trkSDrive', () => startRecce(null)); on('trkSEnd', () => end('button'));
    },
    closed() {                                                     // before the first timed run: closed stages only
      sheetText(t('trk.closed_title'), t('trk.closed_text'), btn('trkCYes', 'trk.closed_yes', 'primary') + btn('trkCNo', 'common.cancel'), '');
      on('trkCYes', () => { T.closedOk = true; logEvent('stage_closed_ok', {}); beginRun(T.stageSel); });
      on('trkCNo', () => sheet('stages'));
    },
    async notes() {                                                // one stage's notes: grades up / down, out; your voice notes
      const st = await openStage(T.stageSel); if (!st) { sheet('stages'); return; }
      T.stage = st;
      const auto = (st.notes || []).map((n, i) => `<div class="trkItem"><span class="lbl" style="width:84px">${fmtDist(n.at)}</span><b class="grow">${n.text}</b>` +
        `<button class="ghost" data-g="${i}" data-d="-1">−</button><button class="ghost" data-g="${i}" data-d="1">+</button><button class="ghost" data-x="${i}">✕</button></div>`);
      const voice = (st.voice || []).map(v => `<div class="trkItem"><span class="lbl" style="width:84px">${fmtDist(v.at)}</span><b class="grow">🎙 ${(v.ms / 1000).toFixed(1)} s</b>` +
        `<button class="ghost" data-p="${v.cid}">▶</button><button class="ghost" data-r="${v.cid}">${t(v.replace ? 'trk.voice_replaces' : 'trk.voice_adds')}</button><button class="ghost" data-xv="${v.cid}">✕</button></div>`);
      const all = [...auto.map((h, i) => [st.notes[i].at, h]), ...voice.map((h, i) => [st.voice[i].at, h])].sort((a, b) => a[0] - b[0]).map(x => x[1]).join('');
      sheetText(t('trk.notes_title', { name: st.name }), t('trk.notes_text'), btn('trkNDone', 'trk.done', 'primary') + btn('trkNDel', 'trk.stage_delete', 'warn'),
        all || `<p class="muted">${t('trk.notes_none')}</p>`);
      const L = $('trkSheetList'), post = async (json) => { await api('/api/track', { json: { id: st.id, ...json } }).catch(() => null); sheet('notes'); };
      L.querySelectorAll('[data-g]').forEach(b => b.onclick = () => post({ op: 'stage_note', i: +b.dataset.g, grade: (st.notes[+b.dataset.g].grade || 3) + +b.dataset.d }));
      L.querySelectorAll('[data-x]').forEach(b => b.onclick = () => post({ op: 'stage_note', i: +b.dataset.x, delete: true }));
      L.querySelectorAll('[data-p]').forEach(b => b.onclick = () => api('/api/track', { json: { op: 'clip_play', id: st.id, cid: b.dataset.p } }).catch(() => {}));
      L.querySelectorAll('[data-r]').forEach(b => b.onclick = () => post({ op: 'voice_set', cid: b.dataset.r, replace: !(st.voice.find(v => v.cid === b.dataset.r)?.replace) }));
      L.querySelectorAll('[data-xv]').forEach(b => b.onclick = () => post({ op: 'clip_delete', cid: b.dataset.xv }));
      on('trkNDone', async () => { await loadStages(); sheet('stages'); });
      let armed = 0;
      on('trkNDel', async () => {
        if (Date.now() - armed > 3000) { armed = Date.now(); $('trkNDel').textContent = t('trk.stage_delete_confirm'); return; }
        await api('/api/track', { json: { op: 'stage_delete', id: st.id } }).catch(() => null); T.stageSel = null; await loadStages(); sheet('stages');
      });
    },
    penalty() {                                                    // rallycross: the run's cones, or off course
      const r = T.rx.find(x => x.n === T.rxEdit); if (!r) { hideSheet(); return; }
      const total = rxScore(r), b = rxBest();
      sheetText(t('trk.rx_done', { n: r.n }), '', btn('trkPSave', 'trk.rx_save', 'primary') + btn('trkPDnf', r.dnf ? 'trk.rx_not_dnf' : 'trk.rx_dnf', r.dnf ? 'warn' : ''),
        `<div class="lbl">${t('trk.rx_total')}</div><div class="trkBigT" style="color:${r.dnf ? RED : ''}">${r.dnf ? 'DNF' : fmtTime(total)}</div>` +
        (b && !r.dnf && b.n !== r.n ? `<div style="font-size:26px;font-weight:700;color:${total - b.total <= 0 ? GREEN : RED}">${fmtDelta(total - b.total)} ${t('trk.vs_best_l')}</div>` : '') + rxTable());
      $('trkSheetBody').innerHTML = `<div class="lbl">${t('trk.rx_raw')}</div><div class="trkBigT">${fmtTime(r.time)}</div>` +
        `<div class="trkPen"><span>${t('trk.rx_cones', { s: cone() })}</span><button id="trkPMinus" class="ghost">−</button><b>${r.cones}</b><button id="trkPPlus" class="ghost">+</button></div>`;
      on('trkPMinus', () => { r.cones = Math.max(0, r.cones - 1); sheet('penalty'); });
      on('trkPPlus', () => { r.cones = Math.min(50, r.cones + 1); sheet('penalty'); });
      on('trkPDnf', () => { r.dnf = !r.dnf; sheet('penalty'); });
      on('trkPSave', () => {
        const tot = rxScore(r), best = rxBest(), prev = T.rx.filter(x => x.n !== r.n).map(rxScore).filter(x => x != null);
        const pb = prev.length ? Math.min(...prev) : null;
        logEvent('rx_run', { n: r.n, cones: r.cones, dnf: r.dnf });
        callout(r.dnf ? t('trk.rx_say_dnf', { n: r.n }) : t('trk.say_run', { n: r.n, time: spoken(tot), delta: pb != null ? fmtDelta(tot - pb, 1).replace('−', '-') : '' }) + (best?.n === r.n && prev.length ? `, ${t('trk.new_best')}` : ''), 'lap');
        hideSheet(); paint();
      });
    },
    tsd_start() {                                                  // TSD: a route file, the keypad, or no CAST
      const sel = T.tsdRoutes.find(x => x.file === T.tsdSel);
      const list = T.tsdRoutes.length ? T.tsdRoutes.map((x, i) => `<div class="trkItem${x.file === T.tsdSel ? ' on' : ''}" data-i="${i}"><span class="grow"><b>${x.name}</b> · ${t('trk.tsd_rows', { n: x.rows.length })} · ${x.where}` +
        `${x.errors.length ? `<br><span class="err">${x.errors[0]}</span>` : ''}</span></div>`).join('') : `<p class="muted">${t('trk.tsd_no_files')}</p>`;
      sheetText(t('trk.tsd_title'), t('trk.tsd_how'),
        (sel?.rows.length ? btn('trkTRoute', 'trk.tsd_use_route', 'primary') : '') + btn('trkTPad', 'trk.tsd_keypad', sel?.rows.length ? '' : 'primary') + btn('trkTNone', 'trk.tsd_nocast') + btn('trkTEnd', 'trk.end', 'warn'), list);
      $('trkSheetList').querySelectorAll('[data-i]').forEach(r => r.onclick = () => { T.tsdSel = T.tsdRoutes[+r.dataset.i].file; sheet('tsd_start'); });
      on('trkTRoute', () => beginTsd({ rows: sel.rows, unit: sel.unit, name: sel.name }));
      on('trkTPad', () => beginTsd({ rows: [], pad: true })); on('trkTNone', () => beginTsd({ noCast: true })); on('trkTEnd', () => end('button'));
    },
  };

  // voice commands (bin/hu_listen.py): "track mode", "autocross", "rallycross", "stage rally", "road rally", "end track mode",
  // "finish", "checkpoint"
  function voice(cmd) {
    if (cmd.what === 'finish') { if (T.on && AX(T.mode)) $('trkFinishNow').onclick(); else return false; return true; }
    if (cmd.what === 'checkpoint') { if (T.on && T.tsd?.started) { $('tsdCp').onclick(); return true; } return false; }
    if (cmd.on === false) { end('voice'); return true; }
    if (!T.available) return false;
    start(['autocross', 'rallycross', 'stage', 'tsd'].includes(cmd.what) ? cmd.what : 'circuit', null, 'voice'); return true;
  }
  return { fix, offerCheck, start, end, voice, get on() { return T.on; }, get available() { return T.available; }, _T: T };
}
