// Head-unit settings: map skin, display, driving, region & language, maps, updates, developer, test logs.
import { api, getSettings, saveSettings, loadThemes, applyUiTheme, followTheme, logEvent, toast, icons, contactsProgressText, contactsError, diagText } from '../common/hu.js';
import { initI18n, t, LANGS, lang, langTag } from '../common/i18n.js';
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
let S = {};

// "Back to map": opened from the map (embedded) -> close the layer; opened from Hudiy's menu -> Hudiy's
// home screen, which is the map when Start on the map is on (else Hudiy's dashboard).
const EMBEDDED = new URLSearchParams(location.search).has('embedded') && window.parent !== window;
// Opened over the map: close this layer. Opened from Hudiy's Drive menu: ask Hudiy for the Navigation app.
// Either way, if nothing happened a moment later, this page turns into the map itself, so Settings can
// never be a dead end.
async function exitSettings() {
  logEvent('settings_exit', { embedded: EMBEDDED });
  const toMap = () => { (EMBEDDED ? window.top : window).location.href = '/apps/nav/index.html'; };
  if (EMBEDDED) {
    window.parent.postMessage({ type: 'hu-close-settings' }, location.origin);
    setTimeout(() => { if (window.frameElement && !window.frameElement.hidden && window.frameElement.isConnected) toMap(); }, 800);
    return;
  }
  const r = await api('/api/hudiy/action', { json: { action: 'hu_navigation' } }).catch(() => null);
  if (!r?.ok) { toMap(); return; }
  setTimeout(() => { if (document.visibilityState === 'visible') toMap(); }, 1500);
}

// a column that can scroll fades at the edge where there's more (above / below)
function scrollCue(el) {
  const f = () => {
    el.classList.toggle('more-above', el.scrollTop > 4);
    el.classList.toggle('more-below', el.scrollTop + el.clientHeight < el.scrollHeight - 4);
  };
  el.addEventListener('scroll', f, { passive: true });
  new ResizeObserver(f).observe(el);
  new MutationObserver(() => requestAnimationFrame(f)).observe(el, { childList: true, subtree: true, attributes: true, attributeFilter: ['class'] });
  f(); return f;
}
let mainCue = null;
function page(id) {
  closeDropdown();
  const main = document.querySelector('main'); if (main) main.scrollTop = 0;      // each page starts at its top
  document.querySelectorAll('.page').forEach(p => p.classList.toggle('hidden', p.id !== id));
  document.querySelector(`#side [data-page="${id}"]`)?.scrollIntoView({ block: 'center' });
  requestAnimationFrame(() => mainCue?.());
  document.querySelectorAll('[data-page]').forEach(b => b.classList.toggle('on', b.dataset.page === id));
  ({ maps, about, display, updates, region, dev, sound })[id]?.();
  if (id === 'drive') trafficInfo();
  if (id === 'dev') { contactsInfo(); gpsInfo(); touchInfo(); wifiInfo(); }
}
// Day and night skins: with the switch on, the cards pick the skin for the selected slot (day or night);
// the bridge changes skins at sunrise and sunset (bin/hu_sun.py), using the GPS position.
let slot = null;
const clock = (x) => x ? new Date(x * 1000).toLocaleTimeString(langTag(), { hour: 'numeric', minute: '2-digit' }) : '–';
async function cards() {
  const themes = await loadThemes(); const box = $('cards'); box.innerHTML = '';
  const dn = !!S.dayNight, name = (id) => themes.find(x => x.id === id)?.name || id;
  const sun = dn ? await api('/api/sun').catch(() => null) : null;
  if (dn && !slot) slot = sun?.night ? 'night' : 'day';
  $('dayNight').textContent = onOff(dn); $('dayNight').classList.toggle('on', dn);
  $('slots').classList.toggle('hidden', !dn);
  // where the sunrise / sunset is worked out for, so a wrong guess (no GPS yet) is visible
  const where = sun && ({ gps: t('set.sun_gps'), last: t('set.sun_last'), home: t('set.sun_home'), timezone: t('set.sun_tz'),
                          region: t('set.sun_region'), default: t('set.sun_region') })[sun.source];
  $('sunNow').textContent = dn && sun
    ? (sun.clock_ok === false ? t('set.sun_clock') : [t('set.daynight_on_sub', { rise: clock(sun.sunrise), set: clock(sun.sunset), now: sun.night ? t('set.night') : t('set.day') }), where].filter(Boolean).join(' · '))
    : t('set.daynight_off_sub');
  $('slotDay').innerHTML = `<span class="lbl">${esc(t('set.day_skin'))}</span><b>${esc(name(S.dayTheme))}</b>`;
  $('slotNight').innerHTML = `<span class="lbl">${esc(t('set.night_skin'))}</span><b>${esc(name(S.nightTheme))}</b>`;
  $('slotDay').classList.toggle('on', slot === 'day'); $('slotNight').classList.toggle('on', slot === 'night');
  for (const th of themes) {
    const picked = dn ? th.id === (slot === 'night' ? S.nightTheme : S.dayTheme) : th.id === S.theme;
    const c = document.createElement('div'); c.className = 'tcard' + (picked ? ' on' : '');
    const tags = dn ? [th.id === S.dayTheme ? t('set.day') : '', th.id === S.nightTheme ? t('set.night') : ''].filter(Boolean) : [];
    c.innerHTML = `<img src="previews/${th.id}.png" alt=""><div class="tname" style="font-family:'${th.font}'">${esc(th.name)}</div><div class="tsub">${esc(th.inspiredBy)}</div>` +
      (tags.length ? `<div class="ttags">${tags.map(x => `<span>${esc(x)}</span>`).join('')}</div>` : '');
    c.onclick = async () => {
      S = await saveSettings(dn ? { [slot === 'night' ? 'nightTheme' : 'dayTheme']: th.id } : { theme: th.id });
      await applyUiTheme(S.theme); logEvent('skin_pick', { theme: th.id, from: 'settings', slot: dn ? slot : null }); cards();
      toast(t('set.applied', { name: th.name }));
    };
    box.appendChild(c);
  }
}
function wireSkins() {
  $('dayNight').onclick = async () => { S = await saveSettings({ dayNight: !S.dayNight }); slot = null; await applyUiTheme(S.theme); logEvent('setting', { k: 'dayNight', v: S.dayNight }); cards(); };
  $('slotDay').onclick = () => { slot = 'day'; cards(); };
  $('slotNight').onclick = () => { slot = 'night'; cards(); };
}
const onOff = (v) => v ? t('common.on') : t('common.off');
function switches() {
  for (const k of ['startOnMap', 'voice', 'nightAuto', 'syncHudiyColors', 'routeChoices', 'btSpeakerAuto', 'btCarToo', 'btLowDelay', 'traffic', 'gMeter', 'focusMode', 'trackOffer', 'trackUpload', 'uploadHotspot']) {
    const b = $(k); b.textContent = onOff(S[k]); b.classList.toggle('on', !!S[k]);
    b.onclick = async () => {
      S = await saveSettings({ [k]: !S[k] }); logEvent('setting', { k, v: S[k] }); switches();
      if (k === 'startOnMap') toast(t(S[k] ? 'set.start_map_on' : 'set.start_map_off'), 4000);
      if (k === 'btLowDelay') toast(t('set.bt_low_delay_restart'), 5000);
      if (k === 'traffic') trafficInfo();
      if (k === 'uploadHotspot' || k === 'trackUpload') uploadsInfo();
    };
  }
  // choices (not on / off): a drop-down menu with all of them
  const choice = (id, key, items, fallback) => {
    const b = $(id), cur = S[key] ?? fallback;
    b.textContent = items.find(i => i.value === cur)?.label ?? String(cur); b.classList.add('on', 'dd');
    b.onclick = () => dropdown(b, items, cur, async (v) => { S = await saveSettings({ [key]: v }); logEvent('setting', { k: key, v }); switches(); });
  };
  choice('phoneScreen', 'phoneScreen', [{ value: 'map', label: t('set.phone_map') }, { value: 'carplay', label: t('set.phone_carplay') }], 'map');
  choice('callScreen', 'callScreen', [{ value: 'map', label: t('set.call_bubble') }, { value: 'hudiy', label: t('set.call_full') }], 'map');
  voiceRow();
  choice('mapView', 'mapView', [{ value: 'bird', label: t('nav.view_bird') }, { value: 'chase', label: t('nav.view_chase') }], 'bird');
  choice('units', 'units', [{ value: 'imperial', label: t('set.miles') }, { value: 'metric', label: t('set.kilometers') }], 'imperial');
  trackRow(choice);
}

// ---- Driving > Track mode (the Miata: TRACK_MODE=1; apps/nav/track.js)
let trackInfo = null;
async function trackRow(choice) {
  trackInfo = trackInfo || await api('/api/track').catch(() => null);
  $('trackSet').classList.toggle('hidden', !trackInfo?.available); if (!trackInfo?.available) return;
  const apps = Object.entries(trackInfo.apps || {}).map(([value, a]) => ({ value, label: a.name, sub: `.${a.file}${a.confirmed ? '' : ' ' + t('set.track_unconfirmed')}` }));
  choice('trackApp', 'trackApp', apps, 'other');
  choice('trackCallouts', 'trackCallouts', [{ value: 'splits', label: t('set.track_say_splits') }, { value: 'lap', label: t('set.track_say_laps') },
                                            { value: 'off', label: t('common.off') }], 'splits');
  const em = S.trackEmergency || [], b = $('trackEmergency');
  b.textContent = em.length ? (em.length === 1 ? em[0] : t('set.track_n_contacts', { n: em.length })) : t('set.track_none'); b.classList.add('on', 'dd');
  b.onclick = async () => {
    const r = await api('/api/contacts/names').catch(() => null), names = r?.names || [];
    if (!names.length) { toast(t('set.track_no_contacts'), 4000); return; }
    // one at a time: a picked name is added, a ticked one taken off (the menu shows who's ticked)
    const items = [...em.map(n => ({ value: n, label: `✓ ${n}` })), ...names.filter(n => !em.includes(n)).map(n => ({ value: n, label: n }))];
    dropdown(b, items, null, async (v) => {
      const next = em.includes(v) ? em.filter(x => x !== v) : [...em, v].slice(0, 5);
      S = await saveSettings({ trackEmergency: next }); logEvent('setting', { k: 'trackEmergency', v: next.length }); switches();
    });
  };
  const go = (mode) => window.parent.postMessage({ type: 'hu-track-start', mode }, location.origin);
  $('trackGo').onclick = () => go('circuit'); $('trackGoAx').onclick = () => go('autocross');
  $('trackGoRx').onclick = () => go('rallycross'); $('trackGoStage').onclick = () => go('stage'); $('trackGoTsd').onclick = () => go('tsd');
  // stage rally's pace notes, RallyCross's cone penalty, the TSD odometer's calibration (set by an odometer check on the screen)
  choice('paceNotes', 'paceNotes', [{ value: 'both', label: t('set.pace_both') }, { value: 'auto', label: t('set.pace_auto') },
                                    { value: 'mine', label: t('set.pace_mine') }, { value: 'off', label: t('common.off') }], 'both');
  choice('paceLead', 'paceLead', [3, 4, 5, 6].map(v => ({ value: v, label: t(v === 3 ? 'set.pace_late' : v === 4 ? 'set.pace_normal' : v === 5 ? 'set.pace_early' : 'set.pace_earliest', { s: v }) })), 4);
  choice('rxCone', 'rxCone', [1, 2, 3, 5].map(v => ({ value: v, label: t('set.rx_cone_s', { s: v }) })), 2);
  const f = +(S.tsdFactor || 1);
  $('tsdFactorSub').textContent = t(f === 1 ? 'set.tsd_factor_none' : 'set.tsd_factor_sub', { f: f.toFixed(4) });
  $('tsdFactor').textContent = t('set.tsd_factor_reset'); $('tsdFactor').disabled = f === 1;
  $('tsdFactor').onclick = async () => { S = await saveSettings({ tsdFactor: 1 }); logEvent('setting', { k: 'tsdFactor', v: 1 }); switches(); };
}

// ---- Sound: a Bluetooth speaker for everything the head unit plays (bin/hu_btspeaker.py)
const BT_STEPS = { starting: 'set.bt_connecting', looking: 'set.bt_looking', pairing: 'set.bt_pairing', connecting: 'set.bt_connecting', sound: 'set.bt_connecting',
                   reconnecting: 'set.bt_connecting', disconnecting: 'set.bt_disconnecting', forgetting: 'set.bt_disconnecting' };
const BT_ERR = { pair: 'set.bt_err_pair', answer: 'set.bt_err_answer', gone: 'set.bt_err_gone', bt_off: 'set.bt_err_bt_off',
                 permission: 'set.bt_err_permission', sound: 'set.bt_err_sound', busy_other: 'set.bt_err_busy_other' };
let btDevices = [], btAll = false;
const btRow = (d, r, busy) => `<div class="opt"><div><b>${esc(d.name)}</b><div class="sub">${esc(
    d.connected ? t(r.driver === d.address ? 'set.bt_state_driver' : 'set.bt_state_on') : d.saved ? t('set.bt_state_off')
    : d.paired ? t('set.bt_state_paired') : t(d.audio === false ? 'set.bt_state_other' : 'set.bt_state_new'))}</div></div>
  <div class="row">${d.paired || d.saved ? `<button class="ghost" data-bt="forget" data-a="${esc(d.address)}">${esc(t('set.bt_forget'))}</button>` : ''}
  <button class="${d.connected ? 'ghost' : 'primary'}" data-bt="${d.connected ? 'disconnect' : 'connect'}" data-a="${esc(d.address)}">${esc(t(d.connected ? 'set.bt_disconnect' : 'set.bt_connect'))}</button></div></div>`;
async function sound() {
  const r = await api('/api/bt-speaker' + (btAll ? '?all=1' : '')).catch(() => null); if (!r) return;
  const busy = r.busy, info = $('btInfo');
  $('btFind').disabled = !!busy || r.available === false;
  $('btFind').textContent = busy === 'finding' ? t('set.bt_finding') : t('set.bt_find');
  if (r.available === false) info.textContent = t('set.bt_no_bt');
  else if (r.available == null) info.textContent = t('set.bt_not_answering', { error: t(BT_ERR[r.error] || 'set.bt_err_other') });
  else if (busy && busy !== 'finding') info.textContent = t(BT_STEPS[busy] || 'set.bt_connecting', { name: r.name || '' });
  else if (r.error) info.textContent = t('set.bt_failed', { name: r.name || '?', error: t(BT_ERR[r.error] || 'set.bt_err_other') });
  else if ((r.playing || []).length) info.textContent = t('set.bt_playing', { name: r.playing.join(', ') });
  else if ((r.saved || []).length) info.textContent = t('set.bt_saved', { name: r.saved.map(d => d.name).join(', ') });
  else info.textContent = t('set.bt_not_connected');
  // your devices (connected once): one tap to connect again; then what a scan found nearby
  const yours = (r.yours || []).map(d => ({ ...d, saved: true }));
  $('btYours').innerHTML = yours.map(d => btRow(d, r, busy)).join('') || `<p class="muted small">${esc(t('set.bt_yours_none'))}</p>`;
  const nearby = (r.devices || []).filter(d => !d.saved);
  $('btNearbyHead').classList.toggle('hidden', !nearby.length && !r.searched);
  $('btList').innerHTML = nearby.map(d => btRow(d, r, busy)).join('')
    || (busy === 'finding' ? '' : r.searched ? `<p class="muted small">${esc(t('set.bt_none_found'))}</p>` : '');
  $('btAll').classList.toggle('hidden', !r.searched || busy === 'finding');
  $('btAll').textContent = t(btAll ? 'set.bt_show_audio' : 'set.bt_show_all');
  document.querySelectorAll('#btYours [data-bt], #btList [data-bt]').forEach(b => { b.disabled = !!busy; b.onclick = () => btDo(b.dataset.bt, b.dataset.a); });
  // directions: the car's speakers or one of the saved headphones
  btDevices = r.saved || [];
  const items = [{ value: 'car', label: t('set.bt_driver_car') }, ...btDevices.map(d => ({ value: d.address, label: d.name }))];
  const cur = items.some(i => i.value === r.driver) ? r.driver : 'car', b = $('btDriver');
  b.textContent = items.find(i => i.value === cur).label; b.classList.add('on', 'dd');
  b.onclick = () => dropdown(b, items, cur, async (v) => { S = await saveSettings({ btDriver: v }); logEvent('setting', { k: 'btDriver', v: v === 'car' ? 'car' : 'bt' }); sound(); });
  const carForced = cur === 'car', c = $('btCarToo');
  c.disabled = carForced; c.textContent = onOff(carForced || S.btCarToo); c.classList.toggle('on', carForced || !!S.btCarToo);
  if (Date.now() - micsAt > 10000) mics();             // (the microphone list changes rarely: not every refresh)
}
let micsAt = 0;
async function mics() {
  micsAt = Date.now();
  const r = await api('/api/audio/mics').catch(() => null); if (!r) return;
  const items = [{ value: 'auto', label: t('set.mic_auto') }, ...(r.mics || []).map(m => ({ value: m.name, label: m.desc }))];
  const cur = items.some(i => i.value === r.setting) ? r.setting : 'auto', b = $('micBtn');
  b.textContent = items.find(i => i.value === cur).label; b.classList.add('on', 'dd');
  b.onclick = () => dropdown(b, items, cur, async (v) => { S = await saveSettings({ mic: v }); logEvent('setting', { k: 'mic', v: v === 'auto' ? 'auto' : 'picked' }); setTimeout(mics, 800); });
  const now = (r.mics || []).find(m => m.name === r.current);
  $('micInfo').textContent = now ? t('set.mic_using', { name: now.desc }) : (r.mics || []).length ? '' : t('set.mic_none');
}
async function btDo(op, address) {
  const r = await api('/api/bt-speaker', { json: { op, address } }).catch(() => null);
  if (r && !r.ok && r.error === 'busy') toast(t('set.bt_busy'));
  logEvent('bt_speaker', { op }); setTimeout(sound, 300);
}
function wireSound() {
  $('btFind').onclick = () => btDo('find');
  $('btAll').onclick = () => { btAll = !btAll; sound(); };
}

// ---- Display: brightness / auto-dim (hu-dimmer applies it within a quarter second)
let dimTimer = null;
function paintSlider(el) { el.style.setProperty('--pct', `${((el.value - el.min) / (el.max - el.min)) * 100}%`); }
async function display() {
  rotation();
  const st = await api('/api/display/status').catch(() => ({}));
  const d = st.settings || S.display || {};
  const auto = $('dimAuto'); auto.textContent = onOff(d.auto); auto.classList.toggle('on', !!d.auto);
  $('manualRow').classList.toggle('hidden', !!d.auto); $('autoRows').classList.toggle('hidden', !d.auto);
  for (const k of ['level', 'day', 'night']) {
    const el = $(k);
    if (document.activeElement !== el) { el.value = d[k]; }
    if (st.min) el.min = st.min;
    $(k + 'Val').textContent = `${el.value}%`; paintSlider(el);
  }
  $('dimStatus').textContent = st.method
    ? [t('set.dim_status', { label: st.label, pct: st.applied }), st.from === 'sun' ? t(st.night ? 'set.sun_down' : 'set.sun_up') : st.night ? t('set.lights_on') : t('set.lights_off'), st.min ? t('set.lowest', { pct: st.min }) : ''].filter(Boolean).join(' · ')
    : t('set.dim_starting');
}
// ---- Touch test (Settings > Developer; bin/hu_touch.py): five targets, each tap's miss; what's wrong and
// a one-tap fix (touch calibration kept, labwc applies it at once). The result goes to the diagnostics.
const TT_POINTS = [[0.08, 0.15], [0.92, 0.15], [0.92, 0.85], [0.08, 0.85], [0.5, 0.5]];
let tt = null;
function ttTarget() {
  const [x, y] = TT_POINTS[tt.i];
  Object.assign($('ttTarget').style, { left: `${x * 100}%`, top: `${y * 100}%`, display: 'block' });
  $('ttHint').textContent = t('set.touch_tap', { n: tt.i + 1, of: TT_POINTS.length });
  clearTimeout(tt.timer); tt.timer = setTimeout(() => ttNext(null), 10000);   // a tap that never arrives (landed off this page)
}
function touchTest() {
  tt = { i: 0, points: [], fix: null };
  $('touchTest').classList.remove('hidden'); $('ttResult').classList.add('hidden');
  document.querySelectorAll('.ttDot').forEach(d => d.remove());
  ttTarget();
}
function ttNext(e) {
  if (!tt || tt.i >= TT_POINTS.length) return;
  const [x, y] = TT_POINTS[tt.i], vw = innerWidth, vh = innerHeight;
  if (e) {
    // in screen coordinates (the app may not fill the whole screen): the page's place on it from the tap itself
    const offX = e.screenX - e.clientX, offY = e.screenY - e.clientY, W = screen.width || vw, H = screen.height || vh;
    tt.points.push({ tx: (offX + x * vw) / W, ty: (offY + y * vh) / H, ox: e.screenX / W, oy: e.screenY / H });
    const d = document.createElement('div'); d.className = 'ttDot'; d.style.left = `${e.clientX}px`; d.style.top = `${e.clientY}px`; $('touchTest').appendChild(d);
  }
  tt.i += 1;
  if (tt.i < TT_POINTS.length) { ttTarget(); return; }
  clearTimeout(tt.timer); $('ttTarget').style.display = 'none'; $('ttHint').textContent = '';
  ttResult();
}
const TT_WORDS = { turned_90: 'set.touch_turned', turned_270: 'set.touch_turned', turned_180: 'set.touch_upside', mirrored_lr: 'set.touch_mirrored',
  mirrored_ud: 'set.touch_mirrored', swapped: 'set.touch_swapped', swapped_turned: 'set.touch_swapped', shifted: 'set.touch_shifted' };
async function ttResult() {
  const r = await api('/api/touch', { json: { points: tt.points, width: screen.width || innerWidth, height: screen.height || innerHeight } }).catch(() => null);
  logEvent('touch_test', { verdict: r?.verdict, miss: r?.miss_px });
  tt.fix = r?.matrix || null;
  $('ttText').textContent = !r ? t('set.touch_failed') : r.verdict === 'ok' ? t('set.touch_ok', { px: r.miss_px })
    : r.verdict === 'not_enough' ? t('set.touch_not_enough') : t(TT_WORDS[r.verdict] || 'set.touch_shifted', { px: r.miss_px });
  $('ttFix').classList.toggle('hidden', !tt.fix);
  $('ttResult').classList.remove('hidden');
  touchInfo();
}
async function ttApply(what) {
  const r = await api('/api/touch', { json: { apply: what } }).catch(() => ({ ok: false }));
  toast(r.ok ? t(what === 'reset' ? 'set.touch_reset_done' : 'set.touch_fixed') : (r.error || t('set.touch_failed')), 5000);
  if (r.ok && what !== 'reset') touchTest();             // check it straight away
  touchInfo();
}
async function touchInfo() {
  const r = await api('/api/touch').catch(() => null); if (!r) return;
  const dev = (r.devices || []).map(d => d.name).join(', ');
  const last = r.last?.at ? t(r.last.verdict === 'ok' ? 'set.touch_last_ok' : 'set.touch_last_off', { px: r.last.miss_px ?? '?' }) : '';
  $('touchInfo').textContent = [dev || t('set.touch_none'), last].filter(Boolean).join(' · ');
}
function wireTouchTest() {
  $('touchTestBtn').onclick = touchTest;
  $('touchTest').addEventListener('pointerdown', (e) => { if (tt && tt.i < TT_POINTS.length && !e.target.closest('#ttResult')) { e.preventDefault(); ttNext(e); } });
  $('ttAgain').onclick = touchTest;
  $('ttFix').onclick = () => tt?.fix && ttApply(tt.fix);
  $('ttReset').onclick = () => ttApply('reset');
  $('ttClose').onclick = () => { $('touchTest').classList.add('hidden'); tt = null; };
}

// ---- Screen rotation (bin/hu-system.sh rotate: kept; the bridge turns the running screen at once)
let rotBusy = false;
async function rotation(st) {
  st = st || await api('/api/system').catch(() => null); if (!st) return;
  const deg = Number.isInteger(st.rotate) ? st.rotate : 0;
  $('rotateBtn').textContent = rotBusy ? '…' : `${deg}°`; $('rotateBtn').classList.add('on', 'dd'); $('rotateBtn').dataset.deg = deg;
}
function rotateMenu() {
  if (rotBusy) return;
  const cur = +$('rotateBtn').dataset.deg || 0;
  dropdown($('rotateBtn'), [0, 90, 180, 270].map(d => ({ value: d, label: `${d}°` })), cur, rotateTo);
}
async function rotateTo(next) {
  if (rotBusy) return;
  rotBusy = true; $('rotateBtn').textContent = '…';
  const r = await api('/api/system', { json: { rotate: next } }).catch(() => ({ ok: false }));
  rotBusy = false; logEvent('screen_rotate', { deg: next, ok: !!r.ok });
  if (!r.ok) { toast(r.error || t('set.rotate_failed'), 5000); rotation(); return; }
  if (r.restart) toast(t('set.rotate_restart'), 6000);
  rotation({ rotate: next });
}
function wireDisplay() {
  $('rotateBtn').onclick = rotateMenu; wireTouchTest();
  $('dimAuto').onclick = async () => { S = await saveSettings({ display: { auto: !(S.display?.auto ?? true) } }); display(); };
  for (const k of ['level', 'day', 'night']) {
    const el = $(k);
    el.oninput = () => {
      $(k + 'Val').textContent = `${el.value}%`; paintSlider(el);
      clearTimeout(dimTimer);
      dimTimer = setTimeout(async () => { S = await saveSettings({ display: { [k]: +el.value } }); logEvent('dim_set', { k, v: +el.value }); }, 120);
    };
  }
}

// ---- Region & language
let SYS = null;
let regionNames = null;   // country names in the screen language (falls back to the system's English list)
const countryName = (c) => { try { return (regionNames ||= new Intl.DisplayNames([langTag()], { type: 'region' })).of(c.code) || c.name; } catch { return c.name; } };
const tzLabel = (z) => z.split('/').slice(1).join(' / ').replace(/_/g, ' ') || z;
const tzTime = (z) => { try { return new Date().toLocaleTimeString(langTag(), { timeZone: z, hour: 'numeric', minute: '2-digit' }); } catch { return ''; } };
async function region() {
  SYS = await api('/api/system').catch(() => null) || SYS || {};
  $('langBtn').textContent = LANGS.find(l => l.code === lang())?.name || 'English';
  const c = (SYS.countries || []).find(x => x.code === SYS.country);
  $('countryBtn').textContent = c ? countryName(c) : (SYS.country || 'US');
  $('tzBtn').textContent = SYS.timezone ? tzLabel(SYS.timezone) : '—';
  $('tzNow').textContent = SYS.timezone ? t('set.local_time', { time: tzTime(SYS.timezone) }) : '';
}
// ---- Voice packs (bin/hu_voice.py): name, what state its offline voice is in, a sample
let VOICES = [];
// a voice's state: downloading / getting its common lines ready (made once, then instant) / ready
const voiceState = (v) => v.preload ? t('set.voice_preparing', { done: v.preload.done, total: v.preload.total })
  : v.state === 'ready' ? t('set.voice_ready') : v.state === 'downloading' ? t('set.voice_downloading', { pct: v.pct ?? 0 })
  : t('set.voice_waiting');
let VOICE_LANG = 'en';
async function loadVoices() {
  const r = await api('/api/voices').catch(() => null);
  if (r?.packs?.length) { VOICES = r.packs; VOICE_LANG = r.language || 'en'; }
  return VOICES;
}
const curVoice = () => VOICES.find(v => v.current) || VOICES.find(v => v.id === S.voicePack) || null;
async function voiceRow() {
  await loadVoices();
  const cur = curVoice();
  $('voicePack').textContent = cur?.name || (S.voicePack && S.voicePack !== 'standard' ? S.voicePack : 'Standard');
  $('voicePack').classList.add('on', 'dd');
  $('voiceSub').textContent = VOICE_LANG !== 'en' && cur?.language === 'en' ? t('set.voice_lang_note')
    : (cur && (cur.state !== 'ready' || cur.preload) ? `${cur.description} · ${voiceState(cur)}` : (cur?.description || t('set.voice_pack_sub')));
  if (cur?.preload || cur?.state === 'downloading') setTimeout(voiceRow, 3000);
}
// wired once, up front: the buttons work even before (or without) the voice list loading
function wireVoice() {
  $('voicePack').onclick = async () => {
    if (!VOICES.length) await loadVoices();
    if (!VOICES.length) { toast(t('set.voice_unavailable'), 4000); return; }
    dropdown($('voicePack'), VOICES.map(v => ({ value: v.id, label: v.name,
        sub: [v.description, v.kind === 'yours' ? t('set.voice_yours') : '', v.engine === 'piper' ? voiceState(v) : ''].filter(Boolean).join(' · ') })),
      curVoice()?.id, async (id) => {
        S = await saveSettings({ voicePack: id }); VOICES.forEach(v => { v.current = v.id === id; });
        logEvent('setting', { k: 'voicePack', v: id }); voiceRow(); sample(id); toast(t('set.saved'));
      });
  };
  $('voiceSample').onclick = () => sample(curVoice()?.id || S.voicePack || 'standard');
  // a short drive's worth of prompts back to back (heads-up, turn, two quick turns, an exit, arrived)
  $('voiceTest').onclick = () => { api('/api/voices/test', { json: { pack: curVoice()?.id || S.voicePack } }).catch(() => {}); toast(t('set.voice_test_note'), 4000); };
}
function sample(id) {
  const v = VOICES.find(x => x.id === id);
  api('/api/say', { json: { key: 'sample', pack: id, text: t('set.voice_sample_text', { name: v?.name || '' }) } }).catch(() => {});
}

// A drop-down menu under (or above) a setting's button: every choice at once, the current one ticked;
// tap one to choose it, anywhere else to close. items: [{ value, label, sub? }].
function dropdown(btn, items, current, onPick) {
  closeDropdown();
  const shade = document.createElement('div'); shade.id = 'ddShade';
  const menu = document.createElement('div'); menu.id = 'dropdown'; menu.className = 'panel'; menu.setAttribute('role', 'listbox');
  // many short choices (5 / 10 / ... / 50 mi): two columns, so they all fit on the short screen without scrolling
  if (items.length > 5 && items.every(i => !i.sub && String(i.label).length <= 8)) menu.classList.add('cols');
  for (const it of items) {
    const el = document.createElement('button'); el.className = 'ddItem' + (it.value === current ? ' on' : '');
    el.setAttribute('role', 'option'); el.setAttribute('aria-selected', it.value === current ? 'true' : 'false');
    el.innerHTML = `<span class="ddTick">${it.value === current ? '✓' : ''}</span><span class="ddText"><span>${esc(it.label)}</span>${it.sub ? `<span class="sub">${esc(it.sub)}</span>` : ''}</span>`;
    el.onclick = async (e) => { e.stopPropagation(); closeDropdown(); if (it.value !== current) await onPick(it.value); };
    menu.appendChild(el);
  }
  shade.onpointerdown = (e) => { e.preventDefault(); closeDropdown(); };
  document.body.append(shade, menu);
  // under the button if it fits, else above; never off the screen; scrolls when it's taller than the room
  const r = btn.getBoundingClientRect(), pad = 8, W = innerWidth, H = innerHeight;
  menu.style.minWidth = `${Math.max(r.width, 220)}px`;
  const mw = menu.offsetWidth, below = H - r.bottom - pad, above = r.top - pad;
  const down = below >= Math.min(menu.scrollHeight, 260) || below >= above;
  menu.style.maxHeight = `${Math.max(120, (down ? below : above) - 4)}px`;
  menu.style.left = `${Math.max(pad, Math.min(r.right - mw, W - mw - pad))}px`;
  if (down) menu.style.top = `${r.bottom + 4}px`; else menu.style.bottom = `${H - r.top + 4}px`;
  btn.classList.add('open'); menu._btn = btn;
  scrollCue(menu);
  menu.querySelector('.on')?.scrollIntoView({ block: 'nearest' });
}
function closeDropdown() {
  const m = document.getElementById('dropdown'); m?._btn?.classList.remove('open');
  m?.remove(); document.getElementById('ddShade')?.remove();
}
function pick(title, items, current, onPick) {
  $('pickTitle').textContent = title;
  const list = $('pickList'); list.innerHTML = '';
  for (const it of items) {
    const el = document.createElement('div'); el.className = 'item' + (it.value === current ? ' on' : '');
    el.innerHTML = `<div>${esc(it.label)}</div>${it.sub ? `<div class="sub">${esc(it.sub)}</div>` : ''}`;
    el.onclick = async () => { $('picker').classList.add('hidden'); await onPick(it.value); };
    list.appendChild(el);
  }
  $('picker').classList.remove('hidden');
  list.querySelector('.on')?.scrollIntoView({ block: 'center' });
}
async function setSystem(body) {
  const r = await api('/api/system', { json: body }).catch(e => ({ ok: false, error: String(e) }));
  if (!r.ok) { toast(t('set.save_failed', { err: r.error || '?' }), 4000); return false; }
  return r;
}
function wireRegion() {
  $('langBtn').onclick = () => pick(t('set.language'), LANGS.map(l => ({ value: l.code, label: l.name })), lang(), async (code) => {
    const r = await setSystem({ language: code }); if (!r) return;
    S = await getSettings(); await initI18n(code); regionNames = null; switches(); region(); toast(t('set.saved'));
    $('regionNote').classList.remove('hidden');
  });
  $('countryBtn').onclick = () => pick(t('set.country'), (SYS?.countries || []).map(c => ({ value: c.code, label: countryName(c), sub: c.code })).sort((a, b) => (b.value === 'US') - (a.value === 'US') || a.label.localeCompare(b.label, langTag())), SYS?.country, async (code) => {
    if (await setSystem({ country: code })) { toast(t('set.saved')); region(); }
  });
  $('tzBtn').onclick = () => pick(t('set.timezone'), (SYS?.timezones || []).map(z => ({ value: z, label: tzLabel(z), sub: tzTime(z) })), SYS?.timezone, async (z) => {
    if (await setSystem({ timezone: z })) { toast(t('set.saved')); region(); }
  });
  $('pickClose').innerHTML = icons.close; $('pickClose').onclick = () => $('picker').classList.add('hidden');
}

// ---- Developer
// start-up timeline (bin/hu_boot.py): how long from Linux starting to the map on screen, step by step
async function bootInfo() {
  const r = await api('/api/boot').catch(() => null); if (!r) return;
  const h = r.history || [], last = r.now?.map ? r.now : h.at(-1);
  const n = (x) => x == null ? '–' : x.toLocaleString(langTag(), { maximumFractionDigits: 1 });
  if (!last?.map) { $('bootInfo').textContent = t('set.boot_none'); return; }
  // earlier starts, marked: * = read ahead from the SD card, m = measuring start (nothing read ahead),
  // u = a software update was installed first (before the screen came up)
  const tag = (x) => n(x.map) + (x.update ? ' u' : x.preload === 'preload' ? '*' : x.preload === 'measuring' || x.preload === 'learning' ? ' m' : '');
  const prev = h.filter(x => x.map).slice(-8, -1).map(tag).join(', ');
  const pre = last.preload === 'preload' ? t('set.boot_preload', { mb: n(last.preload_mb), s: n(last.preload_s) })
    : last.preload === 'measuring' ? t('set.boot_measuring') : last.preload === 'learning' ? t('set.boot_learning') : '';
  $('bootInfo').innerHTML = `${esc(t('set.boot_line', { s: n(last.map) }))}<br><span class="muted">${esc(t('set.boot_parts', {
    sys: n(last.system), desk: n(last.desktop), bridge: n(last.bridge), hudiy: n(last.hudiy), map: n(last.map) }))}` +
    (last.page != null ? `<br>${esc(t('set.boot_page', { page: n(last.page), drawn: n(last.drawn) }))}` : '') +
    (last.update ? `<br>${esc(t('set.boot_update', { v: last.update, s: n(last.update_s) }))}` : '') +
    (pre ? `<br>${esc(pre)}` : '') + (prev ? `<br>${esc(t('set.boot_before', { list: prev }))}` : '') + '</span>';
}
// diagnostics bundles (bin/hu-diag.sh --bundle): collect one, show what's saved and how to get it off
async function diagInfo(r) {
  r = r || await api('/api/diag').catch(() => null); if (!r) return;
  const b = r.bundles || [], mb = (n) => (n / 2 ** 20).toLocaleString(langTag(), { maximumFractionDigits: 1 }) + ' MB';
  $('diagBtn').disabled = !!r.busy; $('diagBtn').textContent = r.busy ? t('set.diag_busy') : t('set.diag_collect');
  $('diagInfo').textContent = r.error ? t('set.diag_failed', { error: r.error })
    : b.length ? t('set.diag_saved', { name: b[0].name, size: mb(b[0].size) }) : '';
}
// the upload queue (bin/hu_diag_upload.py via /api/uploads): diagnostics and track sessions waiting for Wi-Fi
let upTimer = null;
function upItemName(i) {
  const when = new Date(i.at * 1000).toLocaleString(langTag(), { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });
  const why = i.kind === 'diag' ? (i.name.match(/-\d{8}-\d{6}-([a-z0-9_-]+)\.tar\.gz$/) || [])[1] : '';
  return `${t(i.kind === 'track' ? 'set.up_track' : 'set.up_diag')} · ${when}${why ? ' · ' + why : ''}`;
}
async function uploadsInfo() {
  const r = await api('/api/uploads').catch(() => null); if (!r) return;
  const mb = (n) => (n / 2 ** 20).toLocaleString(langTag(), { maximumFractionDigits: 1 }) + ' MB', L = r.link || {};
  const net = !L.up ? t('set.up_net_none') : L.hotspot ? t('set.up_net_hotspot') : L.ssid ? t('set.up_net_wifi', { ssid: L.ssid }) : t('set.up_net_wired');
  const n = r.waiting || 0;
  const line = !r.on ? t('set.up_not_set_up', { host: SYS?.hostname || 'this head unit' })
    : r.busy ? t('set.up_busy', { n })
    : !n ? (r.last ? t('set.up_all_done_at', { when: new Date(r.last * 1000).toLocaleString(langTag(), { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' }) }) : t('set.up_all_done'))
    : r.error ? t('set.up_error', { n, error: r.error, min: Math.max(1, Math.ceil((r.retryIn || 0) / 60)) })
    : !L.up ? t('set.up_wait_wifi', { n })
    : L.hotspot && !r.hotspotOk ? t('set.up_wait_hotspot', { n })
    : t('set.up_soon', { n });
  $('upInfo').innerHTML = esc(line) + (r.on ? `<br><span class="muted">${esc(net)}</span>` : '');
  $('upNow').disabled = !r.on || r.busy || !n; $('upNow').textContent = r.busy ? t('set.up_uploading') : t('set.up_now');
  $('uploadHotspot').closest('.opt').classList.toggle('hidden', !r.on);
  const items = r.items || [];
  const chip = (i) => i.name === r.item ? t('set.up_uploading') : i.kind === 'track' && i.state === 'waiting' && !r.trackOk ? t('set.up_track_off')
    : t({ waiting: 'set.up_waiting', uploaded: 'set.up_uploaded', skipped: 'set.up_skipped', too_big: 'set.up_too_big' }[i.state] || 'set.up_waiting');
  $('upList').innerHTML = items.map((i, k) => `<div class="opt upItem ${esc(i.state)}"><div><b>${esc(upItemName(i))}</b><div class="sub">${esc(chip(i))} · ${esc(mb(i.size))}</div></div>
    ${i.state === 'waiting' && i.name !== r.item ? `<button class="ghost" data-up="skip" data-k="${k}">${esc(t('set.up_skip'))}</button>`
      : i.state === 'skipped' ? `<button class="ghost" data-up="queue" data-k="${k}">${esc(t('set.up_queue'))}</button>` : ''}</div>`).join('');
  $('upList').querySelectorAll('[data-up]').forEach(b => b.onclick = async () => {
    const i = items[+b.dataset.k]; b.disabled = true;
    await api('/api/uploads', { json: { op: b.dataset.up, kind: i.kind, name: i.name } }).catch(() => null); uploadsInfo();
  });
  // while the Developer page is open: quick updates during an upload, slower otherwise
  clearTimeout(upTimer);
  if (!$('dev').classList.contains('hidden')) upTimer = setTimeout(uploadsInfo, r.busy ? 2000 : 8000);
}
function wireUploads() {
  $('upNow').onclick = async () => {
    $('upNow').disabled = true; $('upNow').textContent = t('set.up_uploading');
    await api('/api/uploads', { json: { op: 'now' } }).catch(() => null); setTimeout(uploadsInfo, 1200);
  };
}
async function dev() {
  bootInfo(); diagInfo();
  SYS = await api('/api/system').catch(() => null) || SYS || {}; uploadsInfo();
  const b = $('sshBtn'); b.textContent = onOff(SYS.ssh); b.classList.toggle('on', !!SYS.ssh);
  $('pwWarn').classList.toggle('hidden', !SYS.default_password);
  $('devInfo').innerHTML = [
    `${esc(t('set.user'))}: <b>${esc(SYS.user || '?')}</b> · ${esc(t('set.hostname'))}: <b>${esc(SYS.hostname || '?')}</b>`,
    `${esc(t('set.ip'))}: <b>${esc((SYS.addresses || []).join(', ') || t('set.no_network'))}</b>`,
    `${esc(t('set.version'))}: <b>${esc(SYS.version || '?')}</b>`,
  ].join('<br>');
}
function wireDiag() {
  $('diagBtn').onclick = async () => {
    $('diagBtn').disabled = true; $('diagBtn').textContent = t('set.diag_busy'); $('diagInfo').textContent = '';
    const r = await api('/api/diag', { json: { op: 'collect' } }).catch(() => null);
    diagInfo(r ? { ...r, busy: false } : null); uploadsInfo();
  };
}
function wireContacts() {
  $('contactsForget').onclick = async () => {
    const r = await api('/api/contacts', { json: { op: 'forget' } }).catch(() => null);
    if (r?.ok) { toast(t('set.contacts_forgotten')); contactsInfo(); }
  };
  $('contactsImport').onclick = async () => {
    $('contactsImport').disabled = true; $('devContactsReport').innerHTML = '';
    await api('/api/contacts', { json: { op: 'import' } }).catch(() => null); contactsInfo();
  };
  $('contactsCheck').onclick = async () => {
    const r = await api('/api/contacts', { json: { op: 'check' } }).catch(() => null);
    if (r) diagReport(r.report);
  };
}
// the step-by-step check / import result (bin/hu_contacts.py Contacts.diagnose / force_import)
function diagReport(rep) {
  $('devContactsReport').innerHTML = (rep || []).map(r => {
    const v = { ...r.vars, error: contactsError(r.vars?.error, t) };
    const detail = !r.ok && r.vars?.detail && r.vars.detail !== r.vars.error ? `<span class="muted"> (${esc(r.vars.detail)})</span>` : '';
    return `<div class="${r.ok ? 'ok' : 'bad'}">${esc(diagText(r.key === 'obexd' ? (r.ok ? 'obexd_ok' : 'obexd_missing') : r.key, v, t))}${detail}</div>`;
  }).join('');
}
function progressBars(box, list) {
  box.innerHTML = '';
  for (const p of list) {
    const [text, frac] = contactsProgressText(p, t);
    const d = document.createElement('div'); d.className = 'cprog' + (frac == null ? ' busy' : '') + (p.phase === 'error' ? ' err' : '');
    d.innerHTML = `<div class="pbar"><div class="cbar" style="width:${Math.round((frac ?? 0) * 100)}%"></div></div><div class="ctext">${esc(text)}</div>`;
    box.appendChild(d);
  }
}
// ---- Developer > Wi-Fi (bin/hu_wifi.py through the root helper): connected to what, the networks around,
// connect with a password typed on the page's own keyboard (the head unit has no other), forget one
let wifiNets = [], wifiBusy = false;
const bars = (sig) => `<span class="bars">${[25, 50, 70, 85].map((v, i) => `<i class="${sig >= v ? 'on' : ''}" style="height:${5 + i * 3.5}px"></i>`).join('')}</span>`;
async function wifiInfo(scan = false) {
  const r = await api('/api/wifi' + (scan ? '?scan=1' : '')).catch(() => null); if (!r) return;
  const st = r.status || {};
  $('wifiInfo').innerHTML = esc(r.busy ? t('set.wifi_connecting', { ssid: wifiPending || '' })
    : st.ok === false ? t('set.wifi_unavailable')
    : !st.device ? t('set.wifi_no_device')
    : st.ssid ? t('set.wifi_connected', { ssid: st.ssid, ip: st.ip || '…' })
    : t('set.wifi_not_connected'));
  if (scan) {
    wifiNets = r.networks || [];
    const rows = wifiNets.map((n, i) => `<div class="opt wifiNet"><div><b>${esc(n.ssid)}</b><div class="sub">${bars(n.signal)}${esc(
        [n.in_use ? t('set.wifi_in_use') : n.saved ? t('set.wifi_saved') : '', n.enterprise ? t('set.wifi_enterprise') : n.secure ? '🔒 ' + n.security : t('set.wifi_open')].filter(Boolean).join(' · '))}</div></div>
      <div class="row">${n.saved ? `<button class="ghost" data-wf="forget" data-i="${i}">${esc(t('set.wifi_forget'))}</button>` : ''}
      ${n.in_use || n.enterprise ? '' : `<button class="primary" data-wf="connect" data-i="${i}">${esc(t('set.wifi_connect'))}</button>`}</div></div>`);
    rows.push(`<div class="opt"><div><b>${esc(t('set.wifi_other'))}</b><div class="sub">${esc(t('set.wifi_other_sub'))}</div></div><button class="ghost" data-wf="hidden">${esc(t('set.wifi_type_name'))}</button></div>`);
    $('wifiList').innerHTML = rows.join('');
    $('wifiList').querySelectorAll('[data-wf]').forEach(b => b.onclick = () => wifiAction(b.dataset.wf, wifiNets[+b.dataset.i]));
  }
}
let wifiPending = '';
async function wifiAction(op, n) {
  if (wifiBusy) return;
  if (op === 'forget') { const r = await api('/api/wifi', { json: { op: 'forget', name: n.name || n.ssid } }).catch(() => null); toast(t(r?.ok ? 'set.wifi_forgotten' : 'set.wifi_failed', { ssid: n.ssid }), 3500); return wifiInfo(true); }
  if (op === 'hidden') return wifiKeyboard({ title: t('set.wifi_other'), hint: t('set.wifi_name_hint'), go: t('set.wifi_next'), plain: true },
    (ssid) => ssid && wifiKeyboard({ title: ssid, hint: t('set.wifi_pw_hint'), go: t('set.wifi_connect'), allowEmpty: true }, (pw) => wifiConnect(ssid, pw, true)));
  if (n.saved || !n.secure) return wifiConnect(n.ssid, '');
  wifiKeyboard({ title: n.ssid, hint: t('set.wifi_pw_hint'), go: t('set.wifi_connect') }, (pw) => wifiConnect(n.ssid, pw));
}
async function wifiConnect(ssid, password, hidden = false) {
  wifiBusy = true; wifiPending = ssid; $('wifiScan').disabled = true;
  $('wifiInfo').textContent = t('set.wifi_connecting', { ssid });
  const r = await api('/api/wifi', { json: { op: 'connect', ssid, password, hidden } }).catch(() => ({ ok: false, error: 'failed' }));
  wifiBusy = false; wifiPending = ''; $('wifiScan').disabled = false;
  toast(r.ok ? t('set.wifi_ok', { ssid }) : t('set.wifi_failed', { ssid }) + ' ' + t(WIFI_ERR[r.error] || 'set.wifi_err_failed'), r.ok ? 3500 : 7000);
  wifiInfo(true);
}
const WIFI_ERR = { bad_password: 'set.wifi_err_password_len', need_password: 'set.wifi_err_need_password', not_found: 'set.wifi_err_not_found',
                   enterprise: 'set.wifi_err_enterprise', no_wifi: 'set.wifi_no_device', busy: 'set.wifi_err_busy' };
// the keyboard: letters (Shift), numbers and the symbols passwords use
function wifiKeyboard(o, done) {
  let text = '', shift = false, sym = false, show = !!o.plain;
  const panel = $('wifiPw'), field = $('wpField'), kbd = $('wpKbd');
  $('wpTitle').textContent = o.title; $('wpHint').textContent = o.hint || ''; $('wpGo').textContent = o.go;
  const paintField = () => { field.textContent = show ? text : '•'.repeat(text.length); $('wpShow').textContent = t(show ? 'set.wifi_hide' : 'set.wifi_show');
    $('wpGo').disabled = !text && !o.allowEmpty; };
  const rows = () => sym ? ['1234567890', '!@#$%^&*()', "-_=+[]{};:", `'"\\|,.<>/?`, '`~€£'] :
    ['1234567890', 'qwertyuiop', 'asdfghjkl', 'zxcvbnm', '-_.@'].map(r => shift ? r.toUpperCase() : r);
  const paint = () => {
    kbd.innerHTML = '';
    rows().forEach((r, ri) => {
      const row = document.createElement('div'); row.className = 'krow';
      if (ri === 3 && !sym) row.appendChild(key('⇧', () => { shift = !shift; paint(); }, 'wide' + (shift ? ' on' : '')));
      for (const ch of [...r]) row.appendChild(key(ch, () => { text += ch; if (shift && !sym) { shift = false; paint(); } paintField(); }));
      if (ri === 0) row.appendChild(key('⌫', () => { text = text.slice(0, -1); paintField(); }, 'wide'));
      if (ri === 4) { row.appendChild(key(sym ? 'abc' : '?123', () => { sym = !sym; paint(); }, 'wide')); row.appendChild(key(t('nav.space'), () => { text += ' '; paintField(); }, 'wider')); }
      kbd.appendChild(row);
    });
  };
  function key(label, fn, cls = '') { const b = document.createElement('button'); b.textContent = label; b.className = cls; b.onpointerdown = (e) => { e.preventDefault(); fn(); }; return b; }
  const close = () => { panel.classList.add('hidden'); document.removeEventListener('keydown', onKey); text = ''; };
  const onKey = (e) => {                                  // (a USB keyboard works too)
    if (e.key === 'Enter') { e.preventDefault(); $('wpGo').click(); }
    else if (e.key === 'Escape') close();
    else if (e.key === 'Backspace') { text = text.slice(0, -1); paintField(); }
    else if (e.key.length === 1) { text += e.key; paintField(); }
  };
  $('wpShow').onclick = () => { show = !show; paintField(); };
  $('wpCancel').onclick = close;
  $('wpGo').onclick = () => { const v = text; close(); done(v); };
  document.addEventListener('keydown', onKey);
  panel.classList.remove('hidden'); paint(); paintField();
}

// ---- Driving > Traffic (bin/hu_traffic.py): what the routes use now, the TomTom key, forget what was learned
async function trafficInfo() {
  const r = await api('/api/traffic').catch(() => null); if (!r) return;
  const parts = [];
  if (!r.on) parts.push(t('set.traffic_off'));
  else if (r.building) parts.push(t('set.traffic_building', { pct: r.building.of ? Math.round(100 * r.building.done / r.building.of) : 0 }));
  else if (!r.ready) parts.push(t('set.traffic_waiting'));
  else {
    const n = r.roads || {};
    parts.push(r.source === 'live' ? t('set.traffic_live', { n: n.live }) : r.source === 'predicted' ? t('set.traffic_predicted', { n: n.predicted }) : t('set.traffic_none'));
    if (n.closure) parts.push(t('set.traffic_closures', { n: n.closure }));
    parts.push(t('set.traffic_learned', { n: r.learned?.roads || 0 }));
    parts.push(r.key ? t('set.traffic_key_on', { n: r.tomtom?.month || 0, limit: r.tomtom?.limit || 0 }) : t('set.traffic_no_key'));
  }
  $('trafficInfo').textContent = parts.join(' · ');
  $('trafficKey').textContent = t(r.key ? 'set.traffic_key_change' : 'set.traffic_key');
}
function wireTraffic() {
  $('trafficKey').onclick = () => wifiKeyboard({ title: t('set.traffic_key_title'), hint: t('set.traffic_key_hint'), go: t('set.traffic_key_save'), plain: true, allowEmpty: true },
    async (k) => {
      const r = await api('/api/traffic', { json: k ? { op: 'key', key: k.trim() } : { op: 'forget_key' } }).catch(() => null);
      toast(t(!r?.ok ? 'set.traffic_key_bad' : k ? 'set.traffic_key_saved' : 'set.traffic_key_removed'), 4000); trafficInfo();
    });
  // Forget: a second tap within 4 s confirms (no history gone from a stray touch)
  let armed = null; const fb = $('trafficForget');
  fb.onclick = async () => {
    if (!armed) { fb.textContent = t('set.traffic_forget_confirm'); armed = setTimeout(() => { armed = null; fb.textContent = t('set.traffic_forget'); }, 4000); return; }
    clearTimeout(armed); armed = null; fb.textContent = t('set.traffic_forget');
    await api('/api/traffic', { json: { op: 'forget' } }).catch(() => null); toast(t('set.traffic_forgotten'), 4000); trafficInfo();
  };
}

function wireDev() {
  $('wifiScan').onclick = async () => { $('wifiScan').disabled = true; $('wifiScan').textContent = t('set.wifi_scanning'); await wifiInfo(true);
    $('wifiScan').disabled = false; $('wifiScan').textContent = t('set.wifi_scan'); };
  $('termBtn').onclick = async () => { const r = await api('/api/dev/terminal', { json: {} }); if (!r.ok) toast(r.error || '?', 4000); };
  $('oskBtn').onclick = async () => { const r = await api('/api/dev/keyboard', { json: {} }); if (!r.ok) toast(t('set.osk_failed'), 4000); };
  $('sshBtn').onclick = async () => { if (await setSystem({ ssh: !SYS?.ssh })) dev(); };
  // Restart: a second tap within 4 s confirms (no restart from a stray touch while driving)
  let armed = null; const rb = $('rebootBtn');
  const disarm = () => { clearTimeout(armed); armed = null; rb.textContent = t('set.reboot_btn'); rb.classList.remove('primary'); rb.classList.add('ghost'); };
  rb.onclick = async () => {
    if (!armed) { rb.textContent = t('set.reboot_confirm'); rb.classList.replace('ghost', 'primary'); armed = setTimeout(disarm, 4000); return; }
    clearTimeout(armed); rb.disabled = true; rb.textContent = t('set.reboot_busy');
    const r = await api('/api/dev/reboot', { json: {} }).catch(() => ({ ok: false }));
    if (!r.ok) { rb.disabled = false; disarm(); toast(t('set.reboot_failed'), 5000); }
  };
}

// Search radius (bin/hu_search.py): how far a name search looks (it starts at 5 miles and widens to this)
const RADII = [5, 10, 15, 20, 25, 30, 40, 50];
const radiusLabel = (mi) => S.units === 'metric' ? `${Math.round(mi * 1.609)} km` : `${mi} mi`;
function searchRadiusRow() {
  const b = $('searchRadius'), cur = RADII.includes(+S.searchRadius) ? +S.searchRadius : 20;
  b.textContent = radiusLabel(cur); b.classList.add('on', 'dd');
  b.onclick = () => dropdown(b, RADII.map(mi => ({ value: mi, label: radiusLabel(mi) })), cur, async (next) => {
    S = await saveSettings({ searchRadius: next }); logEvent('setting', { k: 'searchRadius', v: next }); searchRadiusRow();
  });
}
async function maps() {
  searchRadiusRow();
  const st = await api('/api/status'); const m = st.maps;
  const yes = (v) => v ? `<span class="accent">${esc(t('set.installed'))}</span>` : `<span style="color:var(--warn)">${esc(t('set.missing'))}</span>`;
  $('mapInfo').innerHTML = `${esc(t('set.map_region'))}: <b>${esc(m.name || m.region || t('set.not_set'))}</b><br>${esc(t('set.map_display'))}: ${yes(m.basemap)} ${m.basemap_date ? '(' + esc(m.basemap_date) + ')' : ''}<br>${esc(t('set.routing'))}: ${yes(m.routing)}${routingPrep(m.routingPrep)} · ${esc(t('set.search'))}: ${yes(m.search)} ${m.built ? '(' + esc(t('set.built', { date: m.built.slice(0, 10) })) + ')' : ''}`;
  mapProgress(); contactsInfo(); camsInfo();
}
// license-plate cameras (bin/hu_cameras.py): Off / Flock only / every plate reader; the list and its age
async function camsInfo() {
  const a = $('avoidCams'), v = S.avoidCameras || 'off';
  a.textContent = v === 'off' ? t('common.off') : v === 'all' ? t('set.cams_all') : t('set.cams_flock'); a.classList.toggle('on', v !== 'off'); a.classList.add('dd');
  const r = await api('/api/cameras').catch(() => null); if (!r) return;
  const day = (x) => new Date(x * 1000).toLocaleDateString(langTag(), { month: 'short', day: 'numeric', year: 'numeric' });
  $('camsInfo').textContent = r.busy ? t('set.cams_busy') : r.error && !r.count ? t('set.cams_error', { error: r.error })
    : r.count ? t('set.cams_info', { n: r.count.toLocaleString(langTag()), flock: r.flock.toLocaleString(langTag()), date: day(r.updated) })
    : t('set.cams_none');
  $('camsUpdate').disabled = !!r.busy;
  if (r.busy) setTimeout(camsInfo, 3000);
}
function wireCams() {
  $('avoidCams').onclick = () => dropdown($('avoidCams'), [{ value: 'off', label: t('common.off') }, { value: 'flock', label: t('set.cams_flock') },
    { value: 'all', label: t('set.cams_all') }], S.avoidCameras || 'off', async (v) => {
    S = await saveSettings(v === 'off' ? { avoidCameras: v } : { avoidCameras: v, avoidCamerasWhich: v });
    logEvent('setting', { k: 'avoidCameras', v }); camsInfo();
  });
  $('camsUpdate').onclick = async () => {
    const r = await api('/api/cameras', { json: { op: 'update' } }).catch(() => null);
    if (r && !r.ok) toast(t('set.cams_error', { error: r.error || '?' })); camsInfo();
  };
}
// Phone contacts (bin/hu_contacts.py): which phones shared contacts, how many have an address on the map
async function contactsInfo() {
  const r = await api('/api/contacts').catch(() => null); if (!r) return;
  const day = (x) => new Date(x * 1000).toLocaleDateString(langTag(), { month: 'short', day: 'numeric' });
  const lines = (r.phones || []).map(p => p.state === 'syncing' ? t('set.contacts_syncing', { phone: p.phone })
    : p.state === 'error' && !p.updated ? t('set.contacts_error', { phone: p.phone })
    : t('set.contacts_line', { phone: p.phone, n: p.contacts, m: p.on_map, date: day(p.updated) }));
  $('contactsInfo').textContent = lines.length ? lines.join(' · ') : t('set.contacts_none');
  $('contactsForget').classList.toggle('hidden', !(r.phones || []).some(p => p.updated));
  // progress bars: what's running now, or finished in the last minute
  const now = Date.now() / 1000;
  const live = (r.progress || []).filter(p => ['connecting', 'downloading', 'placing'].includes(p.phase) || now - p.at < 60);
  progressBars($('mapsContactsProg'), live); progressBars($('devContactsProg'), live);
  $('contactsImport').disabled = !!r.importing;
  $('contactsImport').textContent = r.importing ? t('set.contacts_importing') : t('set.contacts_import');
  if (!r.importing && (r.report || []).length) diagReport(r.report);
  contactsBusy = !!(r.importing || r.busy);
}
let contactsBusy = false;
// GPS: is a receiver in use, how many satellites, or why not (bin/hu-bridge.py GPS.info)
async function gpsInfo() {
  const g = (await api('/api/status').catch(() => null))?.gps; if (!g) return;
  const ids = (g.plugged || []).map(p => p[1] ? `${p[1]}, ${p[0]}` : p[0]).join('; ');
  const line = g.state === 'fix' ? t('set.gps_fix', { used: g.used, seen: g.seen })
    : g.state === 'searching' ? t('set.gps_searching', { seen: g.seen })
    : g.state === 'no_gpsd' ? t('set.gps_no_service')
    : ids ? t('set.gps_unused', { ids }) : t('set.gps_none');
  // satellites by system (in view, or used / in view with a position), and what the receiver was set to listen to
  const ORDER = ['GPS', 'GLONASS', 'Galileo', 'BeiDou', 'QZSS', 'SBAS'];
  const sys = Object.entries(g.systems || {}).sort((a, b) => ORDER.indexOf(a[0]) - ORDER.indexOf(b[0]))
    .map(([n, [seen, used]]) => `${n} ${g.state === 'fix' ? `${used}/${seen}` : seen}`).join(' · ');
  const su = g.setup?.ok && (g.setup.systems || []).length
    ? t(g.setup.chip === 'ublox7' ? 'set.gps_one_system' : 'set.gps_systems', { list: g.setup.systems.join(' + ') }) : '';
  $('gpsInfo').innerHTML = [line, sys, su].filter(Boolean).map(x => `<div>${esc(x)}</div>`).join('');
}
// routing data from an older build gets index.bin once, in the background (bin/hu_valhalla_tar.py)
function routingPrep(p) {
  if (!p || p.phase === 'done' || !p.phase) return '';
  if (p.phase === 'no_space') return ` <span style="color:var(--warn)">(${esc(t('set.routing_no_space'))})</span>`;
  return ` <span class="muted">(${esc(t('set.routing_preparing', { pct: p.total ? Math.floor(p.done / p.total * 100) : 0 }))})</span>`;
}
// ---- Map download progress bar (status from bin/hu-update-maps.sh + hu-maps-progress.py)
const ACTIVE = ['preparing', 'downloading', 'retrying', 'checking'];
function bytes(n) {
  const u = ['B', 'KB', 'MB', 'GB', 'TB']; let i = 0; while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return n.toLocaleString(langTag(), { maximumFractionDigits: i >= 3 ? 1 : 0 }) + ' ' + u[i];
}
function timeLeft(s) {
  if (s < 60) return t('set.map_lt1');
  const m = Math.round(s / 60);
  return m >= 60 ? t('set.map_hm', { h: Math.floor(m / 60), m: m % 60 }) : t('set.map_m', { m });
}
async function mapProgress() {
  const u = await api('/api/maps/update-status').catch(() => null); if (!u) return;
  const box = $('mapProg'), bar = $('mapBar'), pctOf = (p) => (p ?? 0).toLocaleString(langTag(), { maximumFractionDigits: 0 }) + '%';
  const active = ACTIVE.includes(u.phase), running = !!u.running;
  box.classList.toggle('hidden', !active);
  $('update').disabled = active && running;
  $('upd').textContent = '';
  if (!active) {                                   // finished, failed, or never run
    $('upd').textContent = u.phase === 'done' ? t('set.map_done') : (u.message || '');
    return;
  }
  const stopped = !running, pct = u.percent;
  box.classList.toggle('stopped', stopped);
  box.classList.toggle('busy', running && (u.phase === 'preparing' || (u.phase === 'retrying' && pct == null)));
  bar.style.width = (u.phase === 'checking' ? 100 : (pct ?? 0)) + '%';
  $('mapPct').textContent = u.phase === 'checking' ? '100%' : (pct != null ? pctOf(pct) : '');
  let line = '';
  if (stopped) line = t('set.map_stopped', { pct: pctOf(pct) });
  else if (u.phase === 'preparing') line = t('set.map_preparing');
  else if (u.phase === 'retrying') line = t('set.map_retrying');
  else if (u.phase === 'checking') line = t('set.map_checking');
  else line = u.eta != null ? t('set.map_left', { time: timeLeft(u.eta) }) : t('set.map_calc');
  $('mapEta').textContent = line;
  const det = [];
  if (u.done != null && u.total) det.push(t('set.map_of', { done: bytes(u.done), total: bytes(u.total) }));
  if (u.rate && running && u.phase === 'downloading') det.push(bytes(u.rate) + '/s');
  $('mapDet').textContent = det.join(' · ');
}
async function about() {
  const r = await api('/api/logs/summary');
  $('logInfo').innerHTML = `${esc(t('set.logged_days'))}: <b>${r.days}</b> · ${esc(t('set.events'))}: <b>${r.events.toLocaleString(langTag())}</b> · ${esc(t('set.size'))}: <b>${(r.bytes / 1024).toFixed(0)} KB</b>`;
}
// ---- Updates: status written by bin/hu-update.py
async function updates() {
  const u = await api('/api/update/status').catch(() => ({}));
  const when = (x) => x ? new Date(x * 1000).toLocaleString(langTag(), { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' }) : t('set.never');
  const last = (u.history || []).filter(h => h.event === 'installed').pop();
  $('updInfo').innerHTML = `${esc(t('set.installed_version'))}: <b class="accent">${esc(u.version || '?')}</b>${last ? ' (' + esc(t('set.since', { date: when(last.time) })) + ')' : ''}<br>` +
    `${esc(t('set.auto_updates'))}: <b>${esc(onOff(u.enabled !== false))}</b> · ${esc(t('set.last_check'))}: <b>${esc(when(u.last_check))}</b><br>` +
    (u.pending ? `${esc(t('set.ready_install'))}: <b class="accent">${esc(u.pending)}</b> (${esc(t('set.next_key_on'))})` : '');
  $('updMsg').textContent = u.message || '';
  $('updCheck').disabled = ['checking', 'downloading', 'installing'].includes(u.state);
  // go back to an earlier version still kept on the head unit
  const older = u.older || [], box = $('goBackBtns');
  $('goBack').classList.toggle('hidden', !older.length);
  if (box.dataset.list !== older.join(',')) {
    box.dataset.list = older.join(','); box.innerHTML = '';
    for (const v of older.slice(0, 2)) {
      const b = document.createElement('button'); b.className = 'ghost'; b.textContent = t('set.go_back_to', { v });
      b.onclick = () => askGoBack(v, u.version); box.appendChild(b);
    }
  }
}
function askGoBack(v, cur) {
  $('goBackQ').textContent = t('set.go_back_ask', { v, cur });
  $('goBackYes').textContent = t('set.go_back_to', { v });
  $('goBackAsk').classList.remove('hidden');
  $('goBackNo').onclick = () => $('goBackAsk').classList.add('hidden');
  $('goBackYes').onclick = async () => {
    $('goBackYes').disabled = true;
    const r = await api('/api/update/goback', { json: { version: v } }).catch(() => ({ ok: false, message: '?' }));
    toast(r.ok ? t('set.going_back', { v }) : (r.message || '?'), 6000);
    $('goBackAsk').classList.add('hidden'); $('goBackYes').disabled = false; updates();
  };
}

(async () => {
  S = await getSettings(); await applyUiTheme(S.theme); await initI18n(S.language);
  document.querySelectorAll('[data-page]').forEach(b => b.onclick = () => page(b.dataset.page));
  $('update').onclick = async () => { const r = await api('/api/maps/update', { json: {} }); toast(r.message || ''); setTimeout(mapProgress, 1500); };
  $('updCheck').onclick = async () => { const r = await api('/api/update/check', { json: {} }); toast(r.message || ''); setTimeout(updates, 2000); };
  $('exitBtn').onclick = exitSettings;
  mainCue = scrollCue(document.querySelector('main')); scrollCue($('side'));
  wireVoice(); wireSkins(); cards(); switches(); wireDisplay(); followTheme((s) => { S = s; cards(); }); wireRegion(); wireDev(); wireTraffic(); wireContacts(); wireDiag(); wireUploads(); wireCams(); wireSound(); page(new URLSearchParams(location.search).get('page') || 'skins');
  setInterval(() => { if (!$('maps').classList.contains('hidden')) mapProgress(); }, 2000);
  setInterval(() => { if ((contactsBusy && !$('maps').classList.contains('hidden')) || !$('dev').classList.contains('hidden')) contactsInfo(); }, 1500);
  setInterval(() => { if (!$('dev').classList.contains('hidden')) gpsInfo(); }, 3000);
  setInterval(() => { if (!$('sound').classList.contains('hidden')) sound(); }, 1500);
  setInterval(() => { if (!$('maps').classList.contains('hidden')) maps(); }, 15000);
  setInterval(() => { if (!$('display').classList.contains('hidden')) display(); }, 2000);
  setInterval(() => { if (!$('updates').classList.contains('hidden')) updates(); }, 3000);
  setInterval(() => { if (!$('drive').classList.contains('hidden') && $('picker').classList.contains('hidden')) { voiceRow(); trafficInfo(); } }, 4000);
})();
