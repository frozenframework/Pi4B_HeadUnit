// Themed offline navigation for the head unit.
// Map: MapLibre + Protomaps PMTiles. Routing/search: hu-bridge (Valhalla + SQLite). GPS: gpsd via SSE.
import * as maplibregl from '../lib/maplibre-gl.mjs';
import { Protocol } from '../lib/pmtiles.mjs';
import { api, getSettings, saveSettings, loadThemes, applyUiTheme, THEME_FADE, logEvent, fmtDist, fmtTime, toast, icons, onHudiy, contactsProgressText, hideToast } from '../common/hu.js';
import { initI18n, t, has, langTag } from '../common/i18n.js';
import { setupTrack } from './track.js';

const $ = (id) => document.getElementById(id);
const params = new URLSearchParams(location.search);
let track = null;                         // track mode (track.js): set up in main()
const SIM = params.has('sim');            // drive along the route by itself (bench testing)
const PREVIEW = params.has('preview');    // static render for skin previews
if (params.has('clean')) document.documentElement.classList.add('clean');
if (PREVIEW || params.has('clean') || params.has('norail')) document.documentElement.classList.add('norail');   // skin previews: map only

const state = {
  settings: null, theme: null, map: null, pos: null, heading: 0, speed: 0, follow: true,
  route: null, dest: null, progress: 0, offCount: 0, lastReroute: 0, reroutes: [], rerouting: false, driftUntil: 0, saidReroute: 0, trail: [], gpsSuspect: null, along: 0, spoken: new Set(), favorites: [],
  units: 'imperial', simTimer: null,
};

maplibregl.setWorkerUrl(new URL('../lib/maplibre-gl-worker.mjs', import.meta.url).href);
const protocol = new Protocol();
maplibregl.addProtocol('pmtiles', protocol.tile);

// ------------------------------------------------------------------ geometry helpers
const R = 6371008.8, rad = Math.PI / 180;
function hav(a, b) {
  const dLat = (b[1] - a[1]) * rad, dLon = (b[0] - a[0]) * rad;
  const s = Math.sin(dLat / 2) ** 2 + Math.cos(a[1] * rad) * Math.cos(b[1] * rad) * Math.sin(dLon / 2) ** 2;
  return 2 * R * Math.asin(Math.sqrt(s));
}
function bearing(a, b) {
  const y = Math.sin((b[0] - a[0]) * rad) * Math.cos(b[1] * rad);
  const x = Math.cos(a[1] * rad) * Math.sin(b[1] * rad) - Math.sin(a[1] * rad) * Math.cos(b[1] * rad) * Math.cos((b[0] - a[0]) * rad);
  return (Math.atan2(y, x) / rad + 360) % 360;
}
// Nearest point on segment a-b to p, in a local flat projection (fine at street scale).
function projectOnSeg(p, a, b) {
  const kx = Math.cos(p[1] * rad) * R * rad, ky = R * rad;
  const ax = (a[0] - p[0]) * kx, ay = (a[1] - p[1]) * ky, bx = (b[0] - p[0]) * kx, by = (b[1] - p[1]) * ky;
  const dx = bx - ax, dy = by - ay, L2 = dx * dx + dy * dy;
  let t = L2 ? -(ax * dx + ay * dy) / L2 : 0; t = Math.max(0, Math.min(1, t));
  const x = ax + t * dx, y = ay + t * dy;
  return { t, d: Math.hypot(x, y) };
}
function cumulative(shape) {
  const c = [0];
  for (let i = 1; i < shape.length; i++) c.push(c[i - 1] + hav(shape[i - 1], shape[i]));
  return c;
}
function pointAlong(shape, cum, dist) {
  let i = cum.findIndex(c => c >= dist);
  if (i <= 0) return { p: shape[0], i: 0 };
  const f = (dist - cum[i - 1]) / ((cum[i] - cum[i - 1]) || 1);
  const a = shape[i - 1], b = shape[i];
  return { p: [a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f], i: i - 1 };
}

// ------------------------------------------------------------------ maneuver arrows (Valhalla maneuver types)
const TURN = { 8: 0, 22: 0, 17: 0, 9: 45, 23: 30, 18: 40, 20: 45, 37: 30, 10: 90, 11: 135, 12: 180, 13: -180,
  14: -135, 15: -90, 16: -45, 24: -30, 19: -40, 21: -45, 38: -30, 25: 0, 7: 0, 1: 0, 2: 0, 3: 0 };
function manIcon(m) {
  if (!m) return '';
  if ([4, 5, 6].includes(m.type)) return icons.flag.replace('class="icon"', '');
  if ([26, 27].includes(m.type)) return '<svg viewBox="0 0 64 64"><circle cx="32" cy="34" r="12"/><path d="M32 22V6M24 14l8-8 8 8"/></svg>';
  const a = TURN[m.type] ?? 0;
  if (Math.abs(a) === 180) return `<svg viewBox="0 0 64 64"><path d="M40 58V26a12 12 0 0 0-24 0v8" transform="${a > 0 ? 'scale(-1,1) translate(-64,0)' : ''}"/><path d="M8 26l8 10 8-10" transform="${a > 0 ? 'scale(-1,1) translate(-64,0)' : ''}"/></svg>`;
  // stem from the bottom, then bend by angle a
  const r = a * rad, len = 22, cx = 32, cy = 30;
  const ex = cx + Math.sin(r) * len, ey = cy - Math.cos(r) * len;
  const hx1 = ex + Math.sin(r - 2.5) * 10, hy1 = ey - Math.cos(r - 2.5) * 10, hx2 = ex + Math.sin(r + 2.5) * 10, hy2 = ey - Math.cos(r + 2.5) * 10;
  return `<svg viewBox="0 0 64 64"><path d="M32 60V${cy} L${ex.toFixed(1)} ${ey.toFixed(1)}"/><path d="M${hx1.toFixed(1)} ${hy1.toFixed(1)}L${ex.toFixed(1)} ${ey.toFixed(1)}L${hx2.toFixed(1)} ${hy2.toFixed(1)}"/></svg>`;
}

// Turn text for languages the router can't write (Chinese, Tagalog): built from the maneuver type.
const MAN_KEY = { 1: 'depart', 2: 'depart', 3: 'depart', 4: 'arrive', 5: 'arrive', 6: 'arrive', 7: 'continue', 8: 'continue',
  9: 'slight_right', 10: 'right', 11: 'sharp_right', 12: 'uturn', 13: 'uturn', 14: 'sharp_left', 15: 'left', 16: 'slight_left',
  17: 'ramp', 18: 'ramp', 19: 'ramp', 20: 'exit_right', 21: 'exit_left', 22: 'keep_straight', 23: 'keep_right', 24: 'keep_left',
  25: 'merge', 37: 'merge', 38: 'merge', 26: 'roundabout', 27: 'roundabout_exit', 28: 'ferry', 29: 'continue' };
function phrase(m) {
  if (!m) return '';
  if (!has('m.continue')) return m.instruction || '';          // the router already wrote it in this language
  const k = MAN_KEY[m.type] || 'continue', st = m.streets?.[0];
  return t('m.' + k) + (st && k !== 'arrive' ? t('m.onto', { street: st }) : '');
}
const spoken = (m) => has('m.continue') ? phrase(m) : (m?.verbal || m?.instruction || '');
function sayDist(m) {
  return fmtDist(m, state.units).replace(/ mi$/, ' ' + t('unit.miles')).replace(/ ft$/, ' ' + t('unit.feet'))
    .replace(/ km$/, ' ' + t('unit.kilometers')).replace(/ m$/, ' ' + t('unit.meters'));
}

// ------------------------------------------------------------------ map + theme
function vehicleEl(t) {
  const el = document.createElement('div'); el.className = 'hu-vehicle';
  el.innerHTML = `<svg viewBox="0 0 54 54"><defs><filter id="vg" x="-50%" y="-50%" width="200%" height="200%"><feGaussianBlur stdDeviation="2.5"/></filter></defs>
    <path class="vglow" d="M27 6 L44 46 L27 37 L10 46 Z" opacity=".55" filter="url(#vg)"/>
    <path class="vbody" d="M27 6 L44 46 L27 37 L10 46 Z" stroke-width="2.5" stroke-linejoin="round"/></svg>`;
  return paintMarker(el, t);
}
function destEl(t) {
  const el = document.createElement('div'); el.className = 'hu-dest';
  el.innerHTML = `<svg viewBox="0 0 34 34"><circle class="dring" cx="17" cy="17" r="11" stroke-width="4"/><circle class="ddot" cx="17" cy="17" r="4"/></svg>`;
  return paintMarker(el, t);
}
// the arrow's and the destination's colours (as styles: a skin change glides them, nav.css)
function paintMarker(el, t) {
  const set = (sel, fill, stroke) => { const p = el.querySelector(sel); if (!p) return; p.style.fill = fill; if (stroke) p.style.stroke = stroke; };
  set('.vglow', t.vehicle.fill); set('.vbody', t.vehicle.fill, t.vehicle.stroke);
  set('.dring', t.route.color, t.ui.bg); set('.ddot', t.ui.bg);
  return el;
}
// our layers' colours in a skin: the add* functions and a skin change (morphTo) both take them from here
function ownPaint(t) {
  const f = fuelColors(t);
  return { 'hu-route-glow': { 'line-color': t.route.glow }, 'hu-route-casing': { 'line-color': t.route.casing }, 'hu-route-line': { 'line-color': t.route.color },
    'hu-opts-casing': { 'line-color': t.route.casing }, 'hu-opts-line': { 'line-color': t.route.color },
    'hu-fuel': { 'text-color': f.fg, 'text-halo-color': t.ui.bg } };
}

function addRouteLayers() {
  const map = state.map, c = ownPaint(state.theme);
  if (map.getSource('hu-route')) return;
  map.addSource('hu-route', { type: 'geojson', data: routeGeo() });
  const w = (k) => ['interpolate', ['exponential', 1.5], ['zoom'], 8, 3 * k, 13, 6 * k, 17, 16 * k];
  const before = map.getLayer('roads_labels_minor') ? 'roads_labels_minor' : undefined;
  map.addLayer({ id: 'hu-route-glow', type: 'line', source: 'hu-route', layout: { 'line-cap': 'round', 'line-join': 'round' },
    paint: { ...c['hu-route-glow'], 'line-width': w(2.6), 'line-blur': 8, 'line-opacity': 0.55 } }, before);
  map.addLayer({ id: 'hu-route-casing', type: 'line', source: 'hu-route', layout: { 'line-cap': 'round', 'line-join': 'round' },
    paint: { ...c['hu-route-casing'], 'line-width': w(1.45) } }, before);
  map.addLayer({ id: 'hu-route-line', type: 'line', source: 'hu-route', layout: { 'line-cap': 'round', 'line-join': 'round' },
    paint: { ...c['hu-route-line'], 'line-width': w(1) } }, before);
}
function routeGeo() {
  if (!state.route) return { type: 'FeatureCollection', features: [] };
  const rest = state.route.shape.slice(Math.max(0, state.progress));
  return { type: 'Feature', geometry: { type: 'LineString', coordinates: rest.length > 1 ? rest : state.route.shape }, properties: {} };
}
function refreshRoute() { state.map?.getSource('hu-route')?.setData(routeGeo()); }

// ------------------------------------------------------------------ gas stations (bin/hu_fuel.py)
// Every gas station in the offline search data, as an icon in the skin's own colours (themes.json "fuel",
// or the skin's panel / accent colours): tap one for Go. "D" on the icon: known to sell diesel.
// Places > Gas (and "gas" in Search) lists the nearest ones, or the ones along the route ahead.
const FUEL_MINZOOM = 11;
const FUEL_PUMP = 'M5 21V5.5A1.5 1.5 0 0 1 6.5 4h6A1.5 1.5 0 0 1 14 5.5V21M3.5 21h12M7.5 7.5h4v3.5h-4zM14 10.5h1.5a1.5 1.5 0 0 1 1.5 1.5v4.5a1.25 1.25 0 0 0 2.5 0V8.5L17 6';
const FUEL_ICON = `<svg viewBox="0 0 24 24"><path d="${FUEL_PUMP}"/></svg>`;
const EMPTY_FC = { type: 'FeatureCollection', features: [] };
let fuelData = null, fuelBox = null, fuelTimer = null, fuelSeq = 0;
function fuelColors(t) {
  const f = t.fuel || {};
  return { bg: f.bg || t.ui.panel, fg: f.fg || t.ui.accent, ring: f.ring || t.ui.accent, badge: f.badge || t.ui.accent2, badgeText: f.badgeText || t.ui.bg };
}
// the same badge in lists (Places > Gas, Search), in the skin's fuel colours
const fuelBadge = () => { const c = fuelColors(state.theme); return `<span class="fico" style="background:${c.bg};border-color:${c.ring};color:${c.fg}">${FUEL_ICON}</span>`; };
function fuelImage(t, diesel) {
  const px = 2, S = 34, c = document.createElement('canvas'); c.width = c.height = S * px;
  const g = c.getContext('2d'); g.scale(px, px);
  const col = fuelColors(t);
  g.shadowColor = 'rgba(0,0,0,.45)'; g.shadowBlur = 3; g.shadowOffsetY = 1;
  g.beginPath(); g.roundRect(3, 3, 28, 28, 7); g.fillStyle = col.bg; g.fill();
  g.shadowColor = 'transparent'; g.lineWidth = 2.2; g.strokeStyle = col.ring; g.stroke();
  g.save(); g.translate(5.5, 5.5); g.scale(0.96, 0.96);
  g.strokeStyle = col.fg; g.lineWidth = 1.9; g.lineCap = 'round'; g.lineJoin = 'round'; g.stroke(new Path2D(FUEL_PUMP)); g.restore();
  if (diesel) {
    g.beginPath(); g.arc(27, 7, 6.2, 0, 2 * Math.PI); g.fillStyle = col.badge; g.fill();
    g.lineWidth = 1.4; g.strokeStyle = col.bg; g.stroke();
    g.fillStyle = col.badgeText; g.font = 'bold 8.5px sans-serif'; g.textAlign = 'center'; g.textBaseline = 'middle'; g.fillText('D', 27, 7.4);
  }
  const img = g.getImageData(0, 0, S * px, S * px);
  return { width: img.width, height: img.height, data: new Uint8Array(img.data.buffer) };
}
function addFuelLayer() {
  const map = state.map, t = state.theme;
  if (!map || map.getLayer('hu-fuel')) return;
  for (const [id, d] of [['hu-fuel', false], ['hu-fuel-d', true]]) {
    if (map.hasImage(id)) map.removeImage(id);
    map.addImage(id, fuelImage(t, d), { pixelRatio: 2 });
  }
  if (!map.getSource('hu-fuel')) map.addSource('hu-fuel', { type: 'geojson', data: fuelData || EMPTY_FC });
  // names in the skin's place-label font, in the icon's colour (the skin's own POI colours hide unknown kinds)
  const font = (map.getLayer('pois') && map.getLayoutProperty('pois', 'text-font')) || ['Saira Condensed Regular'];
  const before = map.getLayer('places_subplace') ? 'places_subplace' : undefined;
  map.addLayer({ id: 'hu-fuel', type: 'symbol', source: 'hu-fuel', minzoom: FUEL_MINZOOM,
    layout: { 'icon-image': ['case', ['==', ['get', 'diesel'], 1], 'hu-fuel-d', 'hu-fuel'],
      'icon-size': ['interpolate', ['linear'], ['zoom'], FUEL_MINZOOM, 0.72, 14, 0.9, 17, 1.1], 'icon-padding': 2,
      'symbol-sort-key': ['case', ['==', ['get', 'diesel'], 1], 0, 1],
      'text-field': ['step', ['zoom'], '', 15, ['get', 'name']], 'text-font': font, 'text-size': 13,
      'text-anchor': 'top', 'text-offset': [0, 1.3], 'text-optional': true, 'text-max-width': 8 },
    paint: { ...ownPaint(t)['hu-fuel'], 'text-halo-width': 1.6 } }, before);
}
// the stations around the view (a margin around it, so driving on doesn't ask again every moment)
function refreshFuel(force = false) {
  const map = state.map; if (!map || map.getZoom() < FUEL_MINZOOM - 0.5) return;
  const b = map.getBounds(), box = [b.getWest(), b.getSouth(), b.getEast(), b.getNorth()];
  if (!force && fuelBox && box[0] >= fuelBox[0] && box[1] >= fuelBox[1] && box[2] <= fuelBox[2] && box[3] <= fuelBox[3]) return;
  const dx = (box[2] - box[0]) * 0.5, dy = (box[3] - box[1]) * 0.5, want = [box[0] - dx, box[1] - dy, box[2] + dx, box[3] + dy];
  const seq = ++fuelSeq;
  api(`/api/fuel?bbox=${want.map(v => v.toFixed(4)).join(',')}`).then(r => {
    if (!r || seq !== fuelSeq) return;
    fuelData = r; map.getSource('hu-fuel')?.setData(r);
    if (r.ready) fuelBox = want;
    else setTimeout(() => refreshFuel(true), 5000);          // still being worked out (first start after a map update)
  }).catch(() => {});
}
// ------------------------------------------------------------------ license-plate cameras (bin/hu_cameras.py)
// With "avoid Flock cameras" on (Go sheet, or Settings > Maps), routes go around the known cameras and
// the cameras show on the map (from zoom 12) in the skin's warning colour.
const CAM_GLYPH = 'M4 8.5h9.5a1.5 1.5 0 0 1 1.5 1.5v5a1.5 1.5 0 0 1-1.5 1.5H4a1.5 1.5 0 0 1-1.5-1.5v-5A1.5 1.5 0 0 1 4 8.5zM15 11.5l5-2.5v7l-5-2.5M6 12.5h.01';
const CAM_ICON = `<svg viewBox="0 0 24 24"><path d="${CAM_GLYPH}"/><path d="M3 21L21 3"/></svg>`;   // (crossed out: "avoid")
let camBox = null, camSeq = 0;
const camsOn = () => ['flock', 'all'].includes(state.settings?.avoidCameras);
function camImage(t) {
  const px = 2, S = 26, c = document.createElement('canvas'); c.width = c.height = S * px;
  const g = c.getContext('2d'); g.scale(px, px);
  g.beginPath(); g.arc(13, 13, 11, 0, 2 * Math.PI); g.fillStyle = t.ui.panel; g.fill();
  g.lineWidth = 2; g.strokeStyle = t.ui.warn; g.stroke();
  g.save(); g.translate(3.4, 3.6); g.scale(0.8, 0.8); g.strokeStyle = t.ui.warn; g.lineWidth = 2; g.lineCap = 'round'; g.lineJoin = 'round';
  g.stroke(new Path2D(CAM_GLYPH)); g.restore();
  const img = g.getImageData(0, 0, S * px, S * px);
  return { width: img.width, height: img.height, data: new Uint8Array(img.data.buffer) };
}
function addCamLayer() {
  const map = state.map; if (!map || map.getLayer('hu-cams')) return;
  if (map.hasImage('hu-cam')) map.removeImage('hu-cam');
  map.addImage('hu-cam', camImage(state.theme), { pixelRatio: 2 });
  if (!map.getSource('hu-cams')) map.addSource('hu-cams', { type: 'geojson', data: EMPTY_FC });
  map.addLayer({ id: 'hu-cams', type: 'symbol', source: 'hu-cams', minzoom: 12,
    layout: { 'icon-image': 'hu-cam', 'icon-size': ['interpolate', ['linear'], ['zoom'], 12, 0.7, 16, 1], 'icon-allow-overlap': true } },
    map.getLayer('hu-fuel') ? 'hu-fuel' : undefined);
  camBox = null; refreshCams();
}
function refreshCams(force = false) {
  const map = state.map; if (!map?.getSource('hu-cams')) return;
  if (!camsOn() || map.getZoom() < 11.5) { if (!camsOn()) { map.getSource('hu-cams').setData(EMPTY_FC); camBox = null; } return; }
  const b = map.getBounds(), box = [b.getWest(), b.getSouth(), b.getEast(), b.getNorth()];
  if (!force && camBox && box[0] >= camBox[0] && box[1] >= camBox[1] && box[2] <= camBox[2] && box[3] <= camBox[3]) return;
  const dx = (box[2] - box[0]) * 0.5, dy = (box[3] - box[1]) * 0.5, want = [box[0] - dx, box[1] - dy, box[2] + dx, box[3] + dy];
  const seq = ++camSeq;
  api(`/api/cameras?bbox=${want.map(v => v.toFixed(4)).join(',')}`).then(r => {
    if (!r || seq !== camSeq) return;
    map.getSource('hu-cams')?.setData(r); camBox = want;
  }).catch(() => {});
}
function paintPrivacy() {
  const b = $('privacyBtn'); if (!b) return;
  b.innerHTML = `${CAM_ICON}<span>${esc(t(state.settings?.avoidCamerasWhich === 'all' ? 'nav.avoid_alpr' : 'nav.avoid_flock'))}</span>`;
  b.classList.toggle('on', camsOn()); b.setAttribute('aria-pressed', camsOn() ? 'true' : 'false');
}
async function togglePrivacy() {
  const v = camsOn() ? 'off' : (state.settings?.avoidCamerasWhich === 'all' ? 'all' : 'flock');
  state.settings = { ...state.settings, avoidCameras: v }; paintPrivacy(); refreshCams(true);
  logEvent('avoid_cameras', { v });
  saveSettings({ avoidCameras: v }).then(s => { if (s) state.settings = s; }).catch(() => {});
}
// after Go: how the route did with cameras
function camNote(c) {
  if (!c) return '';
  const what = t(c.which === 'all' ? 'nav.cam_alpr' : 'nav.cam_flock');
  if (!c.known) return t('nav.cams_no_data');
  if (c.passed) return t(c.unavoidable === c.passed ? 'nav.cams_unavoidable' : 'nav.cams_passed', { n: c.passed, what });
  return c.avoided ? t('nav.cams_avoided', { n: c.avoided, what }) : t('nav.cams_none', { what });
}
const fuelSub = (s, extra = []) => [s.brand && s.brand !== s.name ? s.brand : '', s.diesel === 1 ? t('nav.diesel') : '', ...extra].filter(Boolean).join(' · ');
function showFuel(s) {
  const lnglat = [s.lon, s.lat];
  const dist = state.pos ? t('nav.away', { dist: fmtDist(hav(state.pos, lnglat), state.units) }) : '';
  showDest({ name: s.name || s.brand || t('nav.gas_station'), sub: fuelSub(s, [s.detail, dist]), lnglat, fuel: true });
  logEvent('fuel_pick', { diesel: s.diesel === 1 });
}
// Places > Gas: along the route ahead (when there's one), then the nearest
async function openFuel() {
  closeSheets();
  const list = $('fuelList'); $('fuelPanel').classList.remove('hidden');
  list.innerHTML = `<div class="item muted">${esc(t('nav.fuel_looking'))}</div>`;
  const near = state.pos || state.map.getCenter().toArray();
  const body = { near };
  if (state.route) {                                  // the rest of the route, thinned to at most ~1500 points
    const rest = state.route.shape.slice(Math.max(0, state.progress)), k = Math.ceil(rest.length / 1500);
    body.route = rest.filter((_, i) => i % k === 0 || i === rest.length - 1);
  }
  const r = await api('/api/fuel', { json: body }).catch(() => null);
  if ($('fuelPanel').classList.contains('hidden')) return;
  list.innerHTML = '';
  if (!r) { list.innerHTML = `<div class="item muted">${esc(t('nav.fuel_none'))}</div>`; return; }
  if (!r.ready && !r.count) { list.innerHTML = `<div class="item muted">${esc(t('nav.fuel_building'))}</div>`; setTimeout(() => { if (!$('fuelPanel').classList.contains('hidden')) openFuel(); }, 4000); return; }
  $('fuelNote').textContent = r.fuel === 'diesel' ? t('nav.fuel_diesel_first') : '';
  const sect = (txt) => { const d = document.createElement('div'); d.className = 'item sect'; d.textContent = txt; list.appendChild(d); };
  const row = (s, extra) => {
    const el = document.createElement('div'); el.className = 'item fuel';
    el.innerHTML = `${fuelBadge()}<div class="grow"><div>${esc(s.name || s.brand || t('nav.gas_station'))}</div><div class="sub">${esc(fuelSub(s, extra))}</div></div>`;
    el.onclick = () => { closeSheets(); state.map.flyTo({ center: [s.lon, s.lat], zoom: 16, pitch: 0 }); state.follow = false; showFuel(s); };
    list.appendChild(el);
  };
  if (r.along.length) {
    sect(t('nav.fuel_along'));
    for (const s of r.along) row(s, [t('nav.fuel_ahead', { dist: fmtDist(s.ahead, state.units) }), s.off > 150 ? t('nav.fuel_off', { dist: fmtDist(s.off, state.units) }) : '']);
  }
  if (r.near.length) {
    sect(t('nav.fuel_near'));
    for (const s of r.near) row(s, [s.detail, fmtDist(s.dist, state.units)]);
  }
  if (!r.along.length && !r.near.length) list.innerHTML = `<div class="item muted">${esc(r.count ? t('nav.fuel_none_near') : t('nav.fuel_none'))}</div>`;
  logEvent('fuel_list', { along: r.along.length, near: r.near.length, nav: !!state.route });
}

// ------------------------------------------------------------------ changing skins
// A skin change (day / night skins at sunrise and sunset, or one picked) glides instead of reloading the map: its
// colours slide to the new skin's in THEME_FADE ms, the menus with them (common/hu.js applyUiTheme; the screen's
// brightness eases on its own signal, bin/hu-dimmer.py). What can't slide - the label fonts, the icons, colours picked
// per feature (land, parks, place names) and a layer only one skin has - fades out in the first half, changes in one go
// (one re-read of the map tiles, the ones on screen staying up meanwhile) and fades back in. Before (1.2.93) the whole
// map was thrown away and drawn again: a blink, and more work for the Pi. A different kind of map: reloaded as before.
const FADE_HALF = THEME_FADE / 2, FADE_WAIT = 2500;        // ms: half the glide; the longest wait for the re-read tiles
const OPACITY = { fill: ['fill-opacity'], line: ['line-opacity'], symbol: ['text-opacity', 'icon-opacity'], circle: ['circle-opacity', 'circle-stroke-opacity'],
  'fill-extrusion': ['fill-extrusion-opacity'], background: ['background-opacity'], raster: ['raster-opacity'], heatmap: ['heatmap-opacity'] };
const BY_FEATURE = /\["(get|has|!has|properties|feature-state|geometry-type|id|line-progress|accumulated)"|"property"\s*:/;
const byFeature = (v) => v != null && typeof v === 'object' && BY_FEATURE.test(JSON.stringify(v));   // (MapLibre can't slide those)
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
const isOwn = (id) => id.startsWith('hu-');                 // our layers and sources: route, route choices, gas, cameras
const usesImages = (l) => 'icon-image' in (l.layout || {}) || Object.keys(l.paint || {}).some(k => k.endsWith('-pattern'));
const wait = (ms) => new Promise(r => setTimeout(r, ms));
let morphSeq = 0;

// What changes from the map as it is now (cur: map.getStyle()) to a skin's style; null: not the same kind of map.
// glide: [layer, property, value] that slide; swap: changes made halfway; hide: layers faded out and back in around
// them; add / drop: layers only the new / the old skin has.
function morphPlan(cur, next, spriteChanged) {
  if (!same(cur.glyphs, next.glyphs) || ['light', 'sky', 'terrain', 'projection'].some(k => k in next && !same(cur[k], next[k]))) return null;
  for (const [id, s] of Object.entries(next.sources || {})) {
    const c = cur.sources?.[id];
    if (!c || c.type !== s.type || c.url !== s.url || !same(c.tiles, s.tiles)) return null;
  }
  const base = cur.layers.filter(l => !isOwn(l.id)), have = new Map(base.map(l => [l.id, l])), want = new Set(next.layers.map(l => l.id));
  if (!same(base.filter(l => want.has(l.id)).map(l => l.id), next.layers.filter(l => have.has(l.id)).map(l => l.id))) return null;   // (another order)
  const plan = { glide: [], swap: [], hide: [], add: [], drop: [], next: new Map(next.layers.map(l => [l.id, l])) };
  const keys = (a, b) => new Set([...Object.keys(a || {}), ...Object.keys(b || {})]);
  next.layers.forEach((n, i) => {
    const ops = OPACITY[n.type] || [], c = have.get(n.id);
    const hideable = (l) => ops.every(op => !byFeature(l?.paint?.[op]));
    if (!c) {                                               // only in the new skin: added halfway, then faded in
      const after = next.layers.slice(i + 1).find(l => have.has(l.id)), hidden = hideable(n);
      plan.add.push({ spec: hidden ? { ...n, paint: { ...n.paint, ...Object.fromEntries(ops.map(op => [op, 0])) } } : n,
                      before: after ? after.id : cur.layers.find(l => isOwn(l.id))?.id });
      if (hidden) plan.hide.push({ id: n.id, ops, to: n.paint || {}, added: true });
      return;
    }
    if (c.type !== n.type || c.source !== n.source || c['source-layer'] !== n['source-layer']) { plan.bad = n.id; return; }
    const s = { id: n.id, layout: {}, paint: {} }, glide = [];
    if (!same(c.filter, n.filter)) s.filter = n.filter ?? null;
    if ((c.minzoom ?? 0) !== (n.minzoom ?? 0) || (c.maxzoom ?? 24) !== (n.maxzoom ?? 24)) s.zoom = [n.minzoom ?? 0, n.maxzoom ?? 24];
    for (const k of keys(c.layout, n.layout)) if (!same(c.layout?.[k], n.layout?.[k])) s.layout[k] = n.layout?.[k];
    for (const k of keys(c.paint, n.paint)) {
      if (k.endsWith('-transition')) continue;
      const a = c.paint?.[k], b = n.paint?.[k];
      if (same(a, b)) continue;
      if (byFeature(a) || byFeature(b)) s.paint[k] = b; else glide.push([n.id, k, b]);
    }
    const swap = 'filter' in s || s.zoom || Object.keys(s.layout).length || Object.keys(s.paint).length || (spriteChanged && usesImages(n));
    const hide = swap && hideable(c) && hideable(n);
    plan.glide.push(...(hide ? glide.filter(([, k]) => !ops.includes(k)) : glide));
    if (swap) plan.swap.push(s);
    if (hide) plan.hide.push({ id: n.id, ops, to: n.paint || {} });
  });
  if (plan.bad) return null;
  for (const c of base) if (!want.has(c.id)) {
    const ops = OPACITY[c.type] || [];
    plan.drop.push({ id: c.id, ops: ops.every(op => !byFeature(c.paint?.[op])) ? ops : [] });
  }
  return plan;
}

// a skin's icon sheet (apps/sprites/<skin>/sprite.json + .png), cut into images for map.updateImage
async function spriteImages(url) {
  const sfx = state.map.getPixelRatio() > 1 ? '@2x' : '';
  const [idx, png] = await Promise.all([fetch(`${url}${sfx}.json`).then(r => r.json()), fetch(`${url}${sfx}.png`).then(r => r.blob()).then(b => createImageBitmap(b))]);
  const c = document.createElement('canvas'); c.width = png.width; c.height = png.height;
  const g = c.getContext('2d', { willReadFrequently: true }); g.drawImage(png, 0, 0);
  return Object.fromEntries(Object.entries(idx).map(([id, r]) => [id, { width: r.width, height: r.height, data: new Uint8Array(g.getImageData(r.x, r.y, r.width, r.height).data.buffer) }]));
}

// the tiles read again (counted from the next frame: until then the map hasn't started on them); at most FADE_WAIT ms
function tilesReady(map) {
  const t0 = performance.now();
  return new Promise(res => {
    let started = false;
    const check = () => { const ms = performance.now() - t0; if (map.areTilesLoaded() || ms > FADE_WAIT) res(Math.round(ms)); else setTimeout(check, 100); };
    const go = () => { if (!started) { started = true; setTimeout(check, 50); } };
    map.once('render', go); setTimeout(go, 300);           // (the page not being drawn just now: no frame to wait for)
  });
}

// Glide to skin t. Returns once the colours are sliding (false: not the same kind of map - reload it); the rest
// runs on its own, and stops when a newer skin change (morphSeq) takes over - that one starts from wherever this got to.
async function morphTo(t) {
  const map = state.map, seq = ++morphSeq, t0 = performance.now();
  const next = await fetch(`/apps/styles/${t.id}.json`).then(r => r.json()).catch(() => null);
  if (seq !== morphSeq) return true;
  let cur = null;
  try { cur = map.getStyle(); } catch (e) { /* not loaded yet */ }
  const plan = next && cur?.layers && morphPlan(cur, next, next.sprite !== state.sprite);
  if (!plan) return false;
  const slide = { duration: THEME_FADE, delay: 0 }, half = { duration: FADE_HALF, delay: 0 };
  const paint = (id, k, v, tr) => { map.setPaintProperty(id, `${k}-transition`, tr); map.setPaintProperty(id, k, v); };
  const own = ['hu-fuel', 'hu-cams'].filter(id => map.getLayer(id));     // (their icons are drawn in the skin's colours)
  // 1) now: the colours start sliding, what can't slide starts fading out
  for (const [id, k, v] of plan.glide) paint(id, k, v, slide);
  for (const [id, p] of Object.entries(ownPaint(t))) if (map.getLayer(id)) for (const [k, v] of Object.entries(p)) paint(id, k, v, slide);
  for (const h of plan.hide) if (!h.added) for (const op of h.ops) paint(h.id, op, 0, half);
  for (const d of plan.drop) for (const op of d.ops) paint(d.id, op, 0, half);
  for (const id of own) for (const op of OPACITY.symbol) paint(id, op, 0, half);
  for (const m of [state.vehicle, state.destMarker]) if (m) paintMarker(m.getElement(), t);
  const icons = next.sprite !== state.sprite ? spriteImages(next.sprite) : null;     // (fetched meanwhile)
  (async () => {
    // 2) halfway: all that can't slide, in one go (one re-read of the tiles)
    await wait(FADE_HALF);
    const imgs = await icons;
    if (seq !== morphSeq) return;
    for (const s of plan.swap) {
      for (const [k, v] of Object.entries(s.layout)) map.setLayoutProperty(s.id, k, v);
      if ('filter' in s) map.setFilter(s.id, s.filter);
      if (s.zoom) map.setLayerZoomRange(s.id, ...s.zoom);
      for (const [k, v] of Object.entries(s.paint)) map.setPaintProperty(s.id, k, v);
    }
    for (const d of plan.drop) map.removeLayer(d.id);
    for (const a of plan.add) map.addLayer(a.spec, a.before && map.getLayer(a.before) ? a.before : undefined);
    if (imgs) { for (const [id, img] of Object.entries(imgs)) if (map.hasImage(id)) map.updateImage(id, img); state.sprite = next.sprite; }
    if (map.hasImage('hu-fuel')) { map.updateImage('hu-fuel', fuelImage(t, false)); map.updateImage('hu-fuel-d', fuelImage(t, true)); }
    if (map.hasImage('hu-cam')) map.updateImage('hu-cam', camImage(t));
    const font = plan.next.get('pois')?.layout?.['text-font'];        // (gas station names: in the place-label font)
    if (font && map.getLayer('hu-fuel') && !same(map.getLayoutProperty('hu-fuel', 'text-font'), font)) map.setLayoutProperty('hu-fuel', 'text-font', font);
    // 3) the tiles read again with the new fonts and icons: those fade back in
    const waited = await tilesReady(map);
    if (seq !== morphSeq) return;
    for (const h of plan.hide) for (const op of h.ops) paint(h.id, op, h.to[op], half);
    for (const id of own) for (const op of OPACITY.symbol) paint(id, op, undefined, half);
    logEvent('skin_fade', { theme: t.id, ms: Math.round(performance.now() - t0), wait: waited, swaps: plan.swap.length + plan.add.length + plan.drop.length });
  })().catch(e => { logEvent('skin_fade_error', { msg: String(e?.message || e).slice(0, 160) }); if (seq === morphSeq) reloadStyle(t); });
  return true;
}

// the old way: the new skin's map from scratch (another kind of map, or a glide that went wrong)
function reloadStyle(t) {
  morphSeq++;                                               // (a glide still under way stops)
  state.map.setStyle(`/apps/styles/${t.id}.json`, { diff: false });
  state.map.once('style.load', () => { state.sprite = state.map.getStyle().sprite; addFuelLayer(); addCamLayer(); addChoiceLayers(); addRouteLayers(); refreshRoute(); paintChoices(); });
  resetMarkers();
  logEvent('skin_reload', { theme: t.id });
}

async function setTheme(id, persist = true) {
  const themes = await loadThemes();
  const t = state.theme = themes.find(x => x.id === id) || themes[0];
  await applyUiTheme(t.id, THEME_FADE);                    // the menus glide with the map
  applyNight();
  if (state.map && !(await morphTo(t).catch(e => { logEvent('skin_fade_error', { msg: String(e?.message || e).slice(0, 160) }); return false; }))) reloadStyle(t);
  if (persist) { state.settings = await saveSettings({ theme: t.id }); }
  // the app open over the map (music, radio, Settings) glides along now, not at its next look (common/hu.js followTheme)
  document.querySelectorAll('#appLayer iframe').forEach(f => { try { f.contentWindow?.postMessage({ huTheme: t.id }, location.origin); } catch (e) { /* gone */ } });
}

function resetMarkers() {
  const pos = state.pos || state.map.getCenter().toArray();
  state.vehicle?.remove();
  state.vehicle = new maplibregl.Marker({ element: vehicleEl(state.theme), rotationAlignment: 'map', pitchAlignment: 'map' })
    .setLngLat(pos).setRotation(state.heading).addTo(state.map);
  sm.drawn = null;                                  // (the frame loop places the new arrow)
  if (state.dest) { state.destMarker?.remove(); state.destMarker = new maplibregl.Marker({ element: destEl(state.theme) }).setLngLat(state.dest.lnglat).addTo(state.map); }
}

// the extra shade over a light skin's map at night: when the bridge says so (bin/hu-bridge.py map_shade - not
// while the screen dimmer already dims everything for the night, or the map came out darker than the menus)
function applyNight() {
  const shade = !!state.mapShade && !state.theme?.dark;
  $('nightveil').classList.toggle('on', shade);            // (fades: nav.css)
}

// ------------------------------------------------------------------ GPS
function startGps() {
  if (SIM || PREVIEW) return;
  const es = new EventSource('/api/gps/stream');
  es.onmessage = (e) => {
    const f = JSON.parse(e.data);
    state.gps = f;
    gpsChip(f);
    if (!(f.mode >= 2) || f.lat == null) { $('speed').textContent = '--'; gMeter(null); focusNoFix(); return; }
    gMeter(state.gpsSuspect ? null : f);
    if (track?.on) {                        // track mode: every fix (ten a second) to the timing; the map once a second
      track.fix(f);
      if (performance.now() - (state.mapFixAt || 0) < 900) return;
      state.mapFixAt = performance.now();
    }
    if (!fixGood(f)) return;
    onFix([f.lon, f.lat], f.track, f.speed || 0);
    firstFixRoute([f.lon, f.lat]);
  };
  // no receiver at all a little after start: say so once, instead of a map that quietly waits
  setTimeout(() => { if (!state.pos && ['no_receiver', 'no_gpsd'].includes(state.gps?.state)) toast(gpsWaiting(), 6000); }, 25000);
}
// A receiver's first fixes after a cold start can be hundreds of metres out (few satellites, 2D): the arrow
// would start on the wrong street and the first route from there. Fixes gpsd rates worse than POOR_FIX
// metres (eph) are skipped for up to POOR_WAIT s after the first one, and right after good ones (one bad
// fix mid-drive); after that a poor fix is still better than none. The first usable fix is logged with how
// long it took, how good it was and how far from the last parked spot (distances only, no positions).
const POOR_FIX = 100, POOR_WAIT = 20000;
const gpsStart = { first: 0, good: 0, logged: false };
function fixGood(f) {
  const now = performance.now(), poor = f.eph != null && f.eph > POOR_FIX;
  if (!gpsStart.first) gpsStart.first = now;
  if (poor && (now - gpsStart.first < POOR_WAIT || now - gpsStart.good < 15000)) return false;
  if (!poor) gpsStart.good = now;
  if (!gpsStart.logged) {
    gpsStart.logged = true;
    const last = state.settings?.lastPos;
    logEvent('gps_first_fix', { s: Math.round(now / 1000), eph: f.eph == null ? null : Math.round(f.eph), mode: f.mode, used: state.gps?.used ?? null,
      waited_s: Math.round((now - gpsStart.first) / 1000), from_last_m: last ? Math.round(hav(last, [f.lon, f.lat]) / 10) * 10 : null });
  }
  return true;
}
// A route planned before the GPS had a position starts where the car was parked last (1.2.70's morning
// drive: picked from Favorites before the first fix, the car already 800 m on). At the first good fix, if the
// car isn't on it: a new route from here at once, quietly - not the off-route wait and "Rerouting" of up to
// a minute (two reroutes that morning). Rerouting picks the same choice (Fastest / Less stops, cameras).
function firstFixRoute(p) {
  if (!state.routeGuess) return;
  state.routeGuess = false;
  if (!state.route || !state.dest || state.rerouting) return;
  const d = distToRoute(p);
  if (d <= offLimits().off) return;
  logEvent('route_from_fix', { d: Math.round(d) });
  state.rerouting = true;
  routeTo(state.dest, 'first_fix').finally(() => { state.rerouting = false; });
}
// Traffic on the way (bin/hu_traffic.py): every TRAFFIC_EVERY, the route worked out again from here with what's
// known now (live speeds when online, else this hour's prediction). Clearly faster another way (TRAFFIC_SAVE s
// and TRAFFIC_SHARE of the time left): switch to it and say so. The same way: only the arrival time is updated.
const TRAFFIC_EVERY = 300000, TRAFFIC_SAVE = 120, TRAFFIC_SHARE = 0.08;
async function trafficCheck(remaining) {
  if (!state.route || state.rerouting || state.gpsSuspect || !state.settings?.traffic || SIM || PREVIEW || !state.pos || !state.dest || track?.on) return;
  if (Date.now() - (state.trafficAt || 0) < TRAFFIC_EVERY || remaining < 3000 || state.speed < 2) return;
  state.trafficAt = Date.now(); state.rerouting = true;
  try {
    const keep = state.routeChoice;
    const r = await api('/api/route', { json: { from: state.pos, to: state.dest.lnglat, heading: state.heading, heading_tolerance: 45, quick: true, drive: false,
      style: keep ? keep.style : savedStyle(), avoid: keep ? keep.avoid : camsOn() ? state.settings.avoidCameras : 'off',
      roads: keep?.roads || [], around: keep ? aroundNow(keep) : null } }).catch(() => null);
    if (!r || r.error || !state.route || !r.traffic || r.traffic === 'none') return;
    const now = state.etaBase * (state.etaAdj || 1), next = r.summary.time;
    const sameWay = Math.abs(r.summary.length * (state.units === 'imperial' ? 1609.344 : 1000) - remaining) < Math.max(300, remaining * 0.03);
    if (!sameWay && now - next >= TRAFFIC_SAVE && (now - next) / now >= TRAFFIC_SHARE) {
      const min = Math.round((now - next) / 60);
      logEvent('traffic_faster', { saves_s: Math.round(now - next), traffic: r.traffic });
      api('/api/traffic', { json: { op: 'use_check' } }).catch(() => {});
      beginRoute(r, state.dest, 'traffic', performance.now());
      toast(t('nav.traffic_faster', { min }), 6000); say(t('nav.traffic_faster', { min }), 'traffic_faster', { min });
    } else if (sameWay && state.etaBase > 0) {
      state.etaAdj = next / state.etaBase;
      logEvent('traffic_eta', { was_s: Math.round(now), now_s: Math.round(next), traffic: r.traffic });
    }
  } finally { state.rerouting = false; }
}
// ------------------------------------------------------------------ focus mode while driving (Settings > Driving)
// Moving (over FOCUS_ON_SPEED for FOCUS_ON_S s): the screen keeps what helps you drive - the next turns, the
// speed with the road's speed limit, the arrival time, music and call buttons, and search (always there, by
// choice), and Settings and skins (all settings can be changed while moving) - and what else needs reading or
// typing waits until you stop: dropping a pin, the address book,
// changing saved places, Hudiy's call screen. Tapping one says "Available when stopped" (and "or tap the
// mic" when voice commands are ready). Background notices (contacts syncing) stay hidden. Parked
// (under FOCUS_OFF_SPEED for FOCUS_OFF_S s, or no GPS for FOCUS_NOFIX_S s): everything is back.
// Why: what distracts on a car screen is reading and typing, not looking at a map - a glance of
// 2 seconds or less is the aim (NHTSA's driver-distraction guidelines).
const FOCUS_ON_SPEED = 4.5, FOCUS_ON_S = 5, FOCUS_OFF_SPEED = 1, FOCUS_OFF_S = 30, FOCUS_NOFIX_S = 60;
const LIMIT_EVERY = 5000, LIMIT_KEEP = 20000, LIMIT_TRAIL_S = 10, OVER_MPH = 5, OVER_KPH = 8;
const focusAllowed = () => state.settings?.focusMode !== false && !PREVIEW && !SIM;
function focusTick(speed, now = Date.now()) {
  const f = state.focusT || (state.focusT = { fast: 0, slow: 0, fix: now });
  f.fix = now;
  if (speed >= FOCUS_ON_SPEED) { f.fast = f.fast || now; f.slow = 0; } else f.fast = 0;
  if (speed < FOCUS_OFF_SPEED) f.slow = f.slow || now; else if (speed >= FOCUS_OFF_SPEED) f.slow = 0;
  if (!state.focus && f.fast && now - f.fast >= FOCUS_ON_S * 1000 && focusAllowed()) setFocus(true);
  else if (state.focus && ((f.slow && now - f.slow >= FOCUS_OFF_S * 1000) || !focusAllowed())) setFocus(false);
  if (state.focus) limitTick(now);
}
function focusNoFix(now = Date.now()) {               // no position: focus ends after a while (parked in a garage)
  if (state.focus && state.focusT && now - state.focusT.fix > FOCUS_NOFIX_S * 1000) setFocus(false);
}
function setFocus(on) {
  if (!!state.focus === on) return;
  state.focus = on; document.body.classList.toggle('focus', on);
  logEvent('focus', { on });
  if (on) {                                            // what was open for reading or typing closes
    ['bookPanel', 'chooser'].forEach(id => $(id)?.classList.add('hidden'));   // (search, skins and Settings stay: always available)
  } else { state.limit = null; paintLimit(); }
  if (state.route) guide();
}
// a control that waits until the car stops: true (and says so) while focused
function focusBlocked(what) {
  if (!state.focus) return false;
  toast(t(state.listenReady ? 'nav.focus_blocked_mic' : 'nav.focus_blocked'), 3500);
  logEvent('focus_blocked', { what });
  return true;
}
// the road's speed limit (bin/hu_match.py: OpenStreetMap's maxspeed), looked up every LIMIT_EVERY while focused
async function limitTick(now) {
  if (state.limitBusy || now - (state.limitAt || 0) < LIMIT_EVERY || state.rerouting || state.speed < 3) { paintLimit(); return; }
  state.limitBusy = true; state.limitAt = now;
  try {
    const trail = state.trail.filter(f => Date.now() / 1000 - f[2] <= LIMIT_TRAIL_S);
    const m = trail.length >= 4 ? await api('/api/match', { json: { trail, for: 'limit' } }).catch(() => null) : null;
    if (m?.ok) { state.limit = m.limit || null; state.limitSeen = Date.now(); }
  } finally { state.limitBusy = false; paintLimit(); }
}
function paintLimit() {
  const el = $('speedLimit'); if (!el) return;
  const kph = state.focus && state.limit && Date.now() - (state.limitSeen || 0) < LIMIT_KEEP ? state.limit : null;
  if (!kph) { el.classList.add('hidden'); $('speedo').classList.remove('over'); return; }
  const imperial = state.units === 'imperial';
  const shown = imperial ? Math.round(kph / 1.609344 / 5) * 5 : kph;         // (a "70 mph" sign is 113 km/h in the map)
  const now = imperial ? state.speed * 2.23694 : state.speed * 3.6;
  el.textContent = shown; el.classList.remove('hidden');
  $('speedo').classList.toggle('over', now > shown + (imperial ? OVER_MPH : OVER_KPH));
}
// --------------------------------------------------------------- end of focus mode

// ------------------------------------------------------------------ the g-force meter (Settings > Driving)
// A dot for the force felt in the seat (bin/hu_gforce.py, from the GPS's speed and heading): braking pushes it
// up, speeding up down, a corner to the side you're pushed. Each new value glides in over GM_GLIDE ms and
// leaves a trail that fades over GM_TRAIL_S, so a corner draws its shape. Rings at 0.25 / 0.5 / 0.75 g, the
// edge GM_FULL; the dot green, amber past 0.5 g, red past 0.7 g. Switched on, it's always on the map - parked,
// at any speed, in every view; with no g to show (no GPS fix, or one not believed) the dot rests grey in the
// middle and the number reads "– g" until the GPS is back.
const GM_FULL = 0.8, GM_TRAIL_S = 6, GM_GLIDE = 500, GM_STALE = 3000;
const gm = { pts: [], from: { x: 0, y: 0 }, to: { x: 0, y: 0 }, at: 0, t0: 0, raf: 0, seen: 0, live: false };
const gmOn = () => !!state.settings?.gMeter && !PREVIEW;
function gmShow() {                                    // on / off from Settings: shown at once, before any fix
  const on = gmOn(); $('gMeter')?.classList.toggle('hidden', !on); document.body.classList.toggle('gm', on);
  if (on) gMeter(null);
}
function gMeter(f) {
  const el = $('gMeter'); if (!el) return;
  const now = performance.now();
  if (!gmOn()) { el.classList.add('hidden'); document.body.classList.remove('gm'); return; }
  el.classList.remove('hidden'); document.body.classList.add('gm');
  if (!f?.g) {                                         // nothing to show: back to the middle, greyed (shown, not hidden)
    if (gm.live && now - gm.seen < GM_STALE) return;   // (one missing value: keep the last a moment)
    if (!gm.live && gm.pts.length) return;
    gm.live = false; gm.from = gmAt(now); gm.to = { x: 0, y: 0, g: 0 }; gm.t0 = now; $('gVal').textContent = '– g';
  } else {
    gm.seen = now; gm.live = true;
    gm.from = gmAt(now); gm.to = { x: f.g.x, y: f.g.y, g: f.g.g }; gm.t0 = now;
    $('gVal').textContent = `${f.g.g.toFixed(2)} g`;
  }
  if (!gm.raf) gm.raf = requestAnimationFrame(gmFrame);
}
function gmAt(now) {                                   // where the dot is drawn at `now` (gliding to the newest value)
  const k = Math.min(1, (now - gm.t0) / GM_GLIDE), e = k * (2 - k);
  return { x: gm.from.x + (gm.to.x - gm.from.x) * e, y: gm.from.y + (gm.to.y - gm.from.y) * e };
}
function gmFrame(now) {
  const p = gmAt(now); gm.pts.push({ x: p.x, y: p.y, t: now });
  while (gm.pts.length && now - gm.pts[0].t > GM_TRAIL_S * 1000) gm.pts.shift();
  gmDraw(p, now);
  gm.raf = now - gm.t0 < GM_GLIDE ? requestAnimationFrame(gmFrame) : 0;     // (only while gliding: no steady redraw)
}
function gmDraw(p, now) {
  const c = $('gCanvas'), ctx = c.getContext('2d'), dpr = window.devicePixelRatio || 1;
  const W = c.clientWidth || 120; if (c.width !== Math.round(W * dpr)) { c.width = c.height = Math.round(W * dpr); }
  const css = getComputedStyle(document.body), muted = css.getPropertyValue('--muted').trim() || '#888', accent = css.getPropertyValue('--accent').trim() || '#0ff';
  const R = W / 2 - 4, cx = W / 2, cy = W / 2, px = (g) => g / GM_FULL * R;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0); ctx.clearRect(0, 0, W, W);
  ctx.strokeStyle = muted; ctx.lineWidth = 1;
  for (const r of [0.25, 0.5, 0.75]) { ctx.globalAlpha = r === 0.5 ? 0.55 : 0.3; ctx.beginPath(); ctx.arc(cx, cy, px(r), 0, 2 * Math.PI); ctx.stroke(); }
  ctx.globalAlpha = 0.25; ctx.beginPath(); ctx.moveTo(cx - R, cy); ctx.lineTo(cx + R, cy); ctx.moveTo(cx, cy - R); ctx.lineTo(cx, cy + R); ctx.stroke();
  const clamp = (q) => { const m = Math.hypot(q.x, q.y), s = m > GM_FULL ? GM_FULL / m : 1; return [cx + px(q.x * s), cy - px(q.y * s)]; };
  ctx.strokeStyle = accent; ctx.lineWidth = 3; ctx.lineCap = 'round';
  for (let i = 1; i < gm.pts.length; i++) {           // the trail: older is fainter
    const a = gm.pts[i - 1], b = gm.pts[i];
    ctx.globalAlpha = 0.7 * Math.max(0, 1 - (now - b.t) / (GM_TRAIL_S * 1000));
    const [x0, y0] = clamp(a), [x1, y1] = clamp(b);
    ctx.beginPath(); ctx.moveTo(x0, y0); ctx.lineTo(x1, y1); ctx.stroke();
  }
  const g = Math.hypot(p.x, p.y), [dx, dy] = clamp(p);
  ctx.globalAlpha = 1; ctx.fillStyle = !gm.live ? muted : g >= 0.7 ? '#ff4d4d' : g >= 0.5 ? '#ffb020' : '#3ddc84';
  ctx.beginPath(); ctx.arc(dx, dy, 7, 0, 2 * Math.PI); ctx.fill();
  ctx.lineWidth = 2; ctx.strokeStyle = 'rgba(0,0,0,.55)'; ctx.stroke();
}
// No position for more than 20 s: say what the GPS is doing (satellites seen, how long), so a long first fix
// after the car sat for hours isn't taken for a frozen head unit - and restarting doesn't help it.
function gpsChip(f) {
  const chip = $('gpsChip'), lost = !(f.mode >= 2) || f.lat == null;
  const secs = Math.max(0, Math.round(Date.now() / 1000 - (f.since || Date.now() / 1000)));
  if (!lost || secs < 20 || SIM || PREVIEW) { chip.classList.add('hidden'); return; }
  const mins = Math.floor(secs / 60);
  chip.textContent = f.state === 'searching' ? t('nav.gps_chip', { n: f.seen || 0, used: f.used || 0, time: mins ? `${mins} min` : `${secs} s` }) : gpsWaiting(f);
  chip.classList.remove('hidden');
}
// why there's no position yet (bin/hu-bridge.py GPS.info)
function gpsWaiting(g = state.gps) {
  if (g?.state === 'no_receiver') return t('nav.gps_none');
  if (g?.state === 'no_gpsd') return t('nav.gps_no_service');
  if (g?.state === 'searching') return t('nav.gps_searching', { n: g.seen || 0 });
  return t('nav.waiting_gps');
}

// (course: the GPS's direction of travel, degrees. Not named track: that's track mode's module, below)
function onFix(p, course, speed) {
  const prev = state.pos, now = performance.now();
  state.trail.push([p[0], p[1], Date.now() / 1000, state.gps?.eph ?? null]);           // (the last 20 s, for rerouteCheck; never saved)
  while (state.trail.length && Date.now() / 1000 - state.trail[0][2] > TRAIL_S) state.trail.shift();
  const held = suspectFix(p, speed);                  // the GPS isn't believed right now: along the route instead
  if (held) { p = held.p; course = held.bearing; }
  const shown = smoothNow(now);                     // where the arrow is drawn this instant (before this fix)
  state.pos = p; state.speed = speed;
  if (course != null && speed > 1.5) state.heading = course;
  else if (prev && hav(prev, p) > (speed > 1.5 ? 4 : 12)) state.heading = bearing(prev, p);   // (parked: GPS wander isn't a direction)
  newFix(held ? p : onRouteLine(p), state.heading, speed, now, shown);
  const mph = state.units === 'imperial' ? speed * 2.23694 : speed * 3.6;
  $('speed').textContent = Math.round(mph);
  focusTick(speed);
  if (state.route) guide();                           // the turn, distance, time left and arrival - every fix
  try { track?.offerCheck(p, speed); }                // (at a race track, slowly: track mode offered)
  catch (e) { console.error('track offer', e); }      // (never in the way of the route)
}

// ------------------------------------------------------------------ the arrow glides instead of hopping
// GPS gives about one fix a second. Moving the arrow only on each fix (and the map in a separate glide)
// makes it hop. Instead, every screen frame:
//   - the arrow keeps rolling forward from the last fix at the car's speed and heading (where the car is
//     now, not where it was at the last fix), for up to PREDICT_MAX seconds if a fix is late;
//   - when a fix lands somewhere a little different (a curve, braking), the difference is not snapped
//     away: it fades out over a fraction of a second (FADE), the same for the arrow's direction;
//   - the map camera rides on that same point, so arrow and road move together;
//   - parked, GPS wander under PARK_JITTER metres is ignored, so a stopped car's arrow stays put.
const FADE = { pos: 0.45, heading: 0.35, camera: 0.8 };   // seconds for a difference to fade to about a third
const PREDICT_MAX = 1.6, STILL = 0.7, PARK_JITTER = 12, TELEPORT = 250;
const sm = { anchor: null, heading: 0, speed: 0, at: 0, err: [0, 0], herr: 0, last: 0, cam: null, camErr: [0, 0], gesture: false, drawn: null };
function angleDiff(a, b) { return ((a - b + 540) % 360) - 180; }        // a - b, the short way round (-180..180)
function rollForward(p, deg, m) {                                       // p moved m metres toward deg
  const k = m / R / rad;
  return [p[0] + k * Math.sin(deg * rad) / Math.cos(p[1] * rad), p[1] + k * Math.cos(deg * rad)];
}
// where the car is at time `now` by the last fix (no smoothing): rolled forward when moving
function predicted(now) {
  if (!sm.anchor) return null;
  const age = Math.max(0, Math.min(PREDICT_MAX, (now - sm.at) / 1000));
  return sm.speed >= STILL ? rollForward(sm.anchor, sm.heading, sm.speed * age) : sm.anchor;
}
// the drawn arrow at `now`: the prediction plus what's left of the last correction
function smoothNow(now) {
  const p = predicted(now); if (!p) return null;
  return { pos: [p[0] + sm.err[0], p[1] + sm.err[1]], heading: (sm.heading + sm.herr + 360) % 360 };
}
function newFix(p, heading, speed, now, shown) {
  if (sm.anchor && speed < STILL && sm.speed < STILL && hav(sm.anchor, p) < PARK_JITTER) {   // parked: hold still
    sm.at = now; sm.speed = speed; return;
  }
  sm.anchor = p; sm.heading = heading; sm.speed = speed; sm.at = now;
  if (shown && hav(shown.pos, p) < TELEPORT) {                          // carry on from where the arrow is drawn
    sm.err = [shown.pos[0] - p[0], shown.pos[1] - p[1]]; sm.herr = angleDiff(shown.heading, heading);
  } else { sm.err = [0, 0]; sm.herr = 0; }                              // first fix, or a jump across town: go there
}
function frame(now) {
  requestAnimationFrame(frame);
  const dt = Math.min(0.1, Math.max(0, (now - (sm.last || now)) / 1000)); sm.last = now;
  const kp = Math.exp(-dt / FADE.pos), kh = Math.exp(-dt / FADE.heading);
  sm.err = [sm.err[0] * kp, sm.err[1] * kp]; sm.herr *= kh;
  if (Math.abs(sm.herr) < 0.05) sm.herr = 0;
  const s = smoothNow(now); if (!s || !state.vehicle || currentApp !== 'map') return;   // (map covered: nothing to draw)
  const d = sm.drawn, moved = !d || Math.abs(d.pos[0] - s.pos[0]) + Math.abs(d.pos[1] - s.pos[1]) > 1e-8 || Math.abs(angleDiff(d.heading, s.heading)) > 0.05;
  if (moved) { state.vehicle.setLngLat(s.pos).setRotation(s.heading); sm.drawn = s; }
  if (state.follow && currentApp === 'map' && !sm.gesture) followCamera(s, dt, moved);
  else sm.cam = null;
}
// the camera: centred on the drawn arrow every frame; zoom / tilt / turn / room for the route panel
// ease toward what cameraFor() wants (pulling back with speed, the view button) instead of jumping
function followCamera(s, dt, moved) {
  const m = state.map;
  const want = cameraFor(state.view, !!state.route, state.speed, m.getContainer().clientHeight, m.getZoom(), m.getBearing(), s.heading);
  if (!sm.cam) {                                                         // (just started following: glide from where the map is)
    const c = m.getCenter().toArray();
    sm.cam = { zoom: m.getZoom(), pitch: m.getPitch(), bearing: m.getBearing(), padding: { ...m.getPadding() } };
    sm.camErr = [c[0] - s.pos[0], c[1] - s.pos[1]];
  }
  const k = 1 - Math.exp(-dt / FADE.camera), c = sm.cam, ke = Math.exp(-dt / (FADE.camera / 2));
  const before = JSON.stringify(c);
  c.zoom += (want.zoom - c.zoom) * k; c.pitch += (want.pitch - c.pitch) * k;
  c.bearing = (c.bearing - angleDiff(c.bearing, want.bearing) * k + 360) % 360;
  for (const side of ['left', 'right', 'top', 'bottom']) c.padding[side] += ((want.padding[side] || 0) - (c.padding[side] || 0)) * k;
  sm.camErr = [sm.camErr[0] * ke, sm.camErr[1] * ke];
  if (Math.abs(sm.camErr[0]) + Math.abs(sm.camErr[1]) < 1e-7) sm.camErr = [0, 0];
  if (!moved && JSON.stringify(c) === before && !sm.camErr[0] && !sm.camErr[1]) return;   // nothing changed: let the map rest
  const next = { center: [s.pos[0] + sm.camErr[0], s.pos[1] + sm.camErr[1]], zoom: c.zoom, pitch: c.pitch, bearing: c.bearing, padding: c.padding };
  const now = { center: m.getCenter().toArray(), zoom: m.getZoom(), pitch: m.getPitch(), bearing: m.getBearing(), padding: m.getPadding() };
  if (!camChanged(now, next)) return;                    // only the eases' invisible tails: the map rests (no redraw)
  m.jumpTo({ ...next, padding: { ...next.padding } });   // (a copy: the map keeps and changes what it's given)
}
// The camera is moved only when the change would show: a few centimetres on the ground, a thousandth of a zoom
// step, a hundredth of a degree, a quarter pixel of padding. The eases above approach their target forever, and
// moving the camera makes the map draw again: parked or stopped at a light the map was redrawn ~60 times a
// second for changes nobody could see (1.2.91 and before) - the Pi's GPU busy for nothing, heat, and less for
// CarPlay. While moving, every frame's change is far above these.
const CAM_EPS = { deg: 3e-7, zoom: 1e-3, angle: 0.01, pad: 0.25 };
function camChanged(a, b) {
  if (!a) return true;
  if (Math.abs(a.center[0] - b.center[0]) > CAM_EPS.deg || Math.abs(a.center[1] - b.center[1]) > CAM_EPS.deg) return true;
  if (Math.abs(a.zoom - b.zoom) > CAM_EPS.zoom || Math.abs(a.pitch - b.pitch) > CAM_EPS.angle) return true;
  if (Math.abs(angleDiff(a.bearing, b.bearing)) > CAM_EPS.angle) return true;
  return ['left', 'right', 'top', 'bottom'].some(k => Math.abs((a.padding[k] || 0) - (b.padding[k] || 0)) > CAM_EPS.pad);
}

// Two ways to look at the road (the view button, top left; Settings > Driving > Map view):
//   bird   straight down from above, the direction of travel up
//   chase  3rd person: from behind and above the car, looking ahead down the road; the car sits low on
//          the screen so most of it shows what's coming, and the view pulls back as speed goes up
const CHASE_PITCH = 58;                             // (the horizon stays just off-screen: no far tiles to load)
function cameraFor(view, nav, speed, mapH, curZoom, curBearing, heading) {
  if (view === 'chase') {
    return { pitch: CHASE_PITCH, bearing: heading, zoom: speed > 25 ? 15.7 : speed > 13 ? 16.1 : 16.4,   // (under 16.5: no shop / cafe labels while driving)
             padding: { left: nav ? 340 : 0, right: nav ? 80 : 0, top: Math.round(mapH * 0.4), bottom: 0 } };
  }
  return { pitch: 0, bearing: speed > 2 || nav ? heading : curBearing,
           zoom: nav ? (speed > 25 ? 15.2 : speed > 13 ? 15.8 : 16.4) : Math.max(curZoom, 14.5),
           padding: nav ? { left: 340, top: 60, bottom: 0, right: 80 } : { left: 0, top: 0, bottom: 0, right: 0 } };
}
function camera() {                                // (follow the car again: the frame loop glides there from where the map is)
  sm.cam = null;
  if (PREVIEW && state.pos) { const m = state.map; m.jumpTo({ center: state.pos, ...cameraFor(state.view, !!state.route, state.speed, m.getContainer().clientHeight, m.getZoom(), m.getBearing(), state.heading) }); }
}
const VIEW_ICONS = {
  bird: '<svg class="icon" viewBox="0 0 24 24"><rect x="4" y="4" width="16" height="16" rx="2"/><path d="M12 8l3.5 8-3.5-2-3.5 2z"/></svg>',
  chase: '<svg class="icon" viewBox="0 0 24 24"><path d="M9 4h6l5 16H4z"/><path d="M12 11l2.5 6-2.5-1.5L9.5 17z"/></svg>',
};
function applyView(view, announce = false) {
  state.view = view === 'chase' ? 'chase' : 'bird';
  document.body.classList.toggle('view-chase', state.view === 'chase');
  const b = $('viewBtn'); b.innerHTML = VIEW_ICONS[state.view]; b.classList.toggle('on', state.view === 'chase');
  if (announce) toast(t(state.view === 'chase' ? 'nav.view_chase' : 'nav.view_bird'), 1800);
  if (!state.map) return;
  state.follow = true;
  if (state.pos) camera();
  else state.map.easeTo({ pitch: state.view === 'chase' ? CHASE_PITCH : 0, duration: 700 });
}
async function toggleView() {
  applyView(state.view === 'chase' ? 'bird' : 'chase', true);
  logEvent('map_view', { view: state.view, nav: !!state.route });
  state.settings = await saveSettings({ mapView: state.view }).catch(() => state.settings);
}

// ------------------------------------------------------------------ routing + guidance
async function routeTo(dest, reason = 'new', at = null) {
  const from = at?.from || state.pos || state.map.getCenter().toArray();   // (a reroute: the matched spot on the road, rerouteCheck)
  const t0 = performance.now();
  // the Go button answers at once; "Finding route" only shows if it takes a moment (first route after start-up)
  const busy = setTimeout(() => { toast(t('nav.finding_route'), 60000); $('destGo').disabled = true; }, 350);
  // Fastest / Less stops (bin/hu_route_style.py) and the cameras: the saved choice, or - rerouting - what the
  // route picked on the map was (route choices)
  // (a voice command - "avoid tolls", "traffic ahead" - changed the route choice: kept the same way)
  const keep = KEEP_CHOICE.includes(reason) && state.routeChoice;
  const style = keep ? state.routeChoice.style : savedStyle();
  const avoid = keep ? state.routeChoice.avoid : camsOn() ? state.settings.avoidCameras : 'off';
  const r = await api('/api/route', { json: { from, to: dest.lnglat, heading: at?.heading ?? (state.speed > 3 ? state.heading : null), heading_tolerance: at?.heading != null ? 30 : null, style, quick: reason === 'reroute' || reason === 'first_fix', avoid,
                                              roads: keep ? keep.roads || [] : [], around: keep ? aroundNow(keep) : null } })
    .catch(() => ({ error: 'route_failed' }));
  clearTimeout(busy); $('destGo').disabled = false;
  if (performance.now() - t0 > 350) hideToast();
  if (r.error) { toast(r.message || t('nav.no_route')); logEvent('route_fail', { reason, err: r.error }); return false; }
  if (!KEEP_CHOICE.includes(reason)) state.routeChoice = null;
  return beginRoute(r, dest, reason, t0);
}
const KEEP_CHOICE = ['reroute', 'resume', 'first_fix', 'voice', 'undo'];
function beginRoute(r, dest, reason, t0) {
  state.route = { ...r, cum: cumulative(r.shape) };
  state.dest = dest; state.progress = 0; state.offCount = 0; state.wrongWay = 0; endSuspect('new_route'); state.spoken.clear(); state.prepIdx = null;
  state.routeGuess = !gpsStart.logged && !SIM && !PREVIEW;     // (planned from the last parked spot: no position yet - firstFixRoute)
  state.etaAdj = null; state.trafficAt = Date.now();
  state.routeDrawn = 0; refreshRoute(); resetMarkers();
  document.body.classList.add('navigating'); $('guide').classList.remove('hidden'); $('destSheet').classList.add('hidden');
  logEvent('route_ok', { reason, ms: Math.round(performance.now() - t0), miles: +(r.summary.length).toFixed(1) });
  if (reason === 'new') {
    if (!PREVIEW && !SIM && dest.name) {                // remembered for Places: recent + often-visited
      state.lastDest = { name: dest.name, lnglat: dest.lnglat };
      placesApi({ op: 'route', name: dest.name, lnglat: dest.lnglat }).catch(() => {});
    }
    const b = r.shape.reduce((bb, c) => bb.extend(c), new maplibregl.LngLatBounds(r.shape[0], r.shape[0]));
    state.map.fitBounds(b, { padding: { left: 360, right: 110, top: 40, bottom: 40 }, duration: 800, pitch: 0, bearing: 0 });
    state.follow = false; setTimeout(() => { state.follow = true; if (state.pos) camera(); }, 3500);
    { const first = spoken(r.maneuvers[0]); say(first || t('nav.route_started'), 'route_started', first ? { then: first } : {}); }
    routeNote(r);
  }
  if (reason === 'resume') { toast(t('nav.resuming', { name: dest.name || '' }), 6000); say(t('nav.resuming', { name: dest.name || '' }), 'resuming', { name: dest.name || '' }); }
  if (reason !== 'preview') rememberRoute(dest);
  guide();
  if (SIM) startSim();
  return true;
}

// ------------------------------------------------------------------ a route survives the power going off
// The route in progress is kept in the settings (where to, the route choice, the destination after a gas
// stop) and refreshed every couple of minutes while driving; arriving or End route clears it. When the head
// unit starts again with one kept (the key turned off on the way, or the power cut), the route goes on from
// where the car is now - unless the car is already there, or it was kept more than RESUME_HOURS ago.
const RESUME_HOURS = 12, RESUME_AT_DEST = 150;
function rememberRoute(dest = state.dest) {
  if (PREVIEW || SIM || !dest) return;
  const active = { dest: { name: dest.name || '', lnglat: dest.lnglat, sub: dest.sub || '' }, choice: state.routeChoice || null,
                   resume: state.resumeDest ? { name: state.resumeDest.name, lnglat: state.resumeDest.lnglat } : null, at: Date.now() };
  saveSettings({ activeRoute: active }).catch(() => {});
}
function forgetRoute() { if (!PREVIEW && !SIM) saveSettings({ activeRoute: null }).catch(() => {}); }
async function resumeRoute() {
  const a = state.settings?.activeRoute;
  if (!a?.dest?.lnglat || !(Date.now() - (a.at || 0) < RESUME_HOURS * 3600e3)) { if (a) forgetRoute(); return; }
  for (let i = 0; i < 90 && !state.pos; i++) await new Promise(r => setTimeout(r, 1000));     // a GPS fix (or start from the last spot)
  if (!state.pos && state.settings?.lastPos) state.pos = state.settings.lastPos;
  if (state.route || state.choice) return;                                                     // (something else started meanwhile)
  if (state.pos && hav(state.pos, a.dest.lnglat) < RESUME_AT_DEST) { logEvent('route_resume', { skipped: 'there' }); forgetRoute(); return; }
  state.routeChoice = a.choice || null; state.resumeDest = a.resume || null;
  for (let tries = 0; tries < 4; tries++) {                                                    // (routing may still be starting up)
    if (await routeTo(a.dest, 'resume')) { logEvent('route_resume', { mins: Math.round((Date.now() - a.at) / 60000), tries }); return; }
    if (state.route || state.choice) return;
    await new Promise(r => setTimeout(r, 20000));
  }
}

// ------------------------------------------------------------------ route choices (before Go)
// Go shows every way there on the map at once (bin/hu-bridge.py do_route_options): the fastest, the map's
// other routes, Less stops and - with plate-camera data - the one around the cameras. The one the saved
// settings prefer is picked; tap a line, its time on the map or its card to pick another, then Start.
// While the car is moving, Start goes by itself after a few seconds. Settings > Driving > Route choices
// off: Go starts the saved choice straight away, as before.
const CHOICE_WAIT = 10;
const OPT_LABEL = { fastest: 'nav.opt_fastest', manual: 'nav.opt_manual', scenic: 'nav.opt_scenic', alt: 'nav.opt_alt' };
const LABEL_ORDER = ['fastest', 'manual', 'scenic', 'cams', 'alt'];
const optTitle = (o, cams) => o.labels.filter(k => k !== 'alt' || o.labels.length === 1).sort((a, b) => LABEL_ORDER.indexOf(a) - LABEL_ORDER.indexOf(b))
  .map(k => k === 'cams' ? t(cams?.which === 'all' ? 'nav.opt_cams_alpr' : 'nav.opt_cams_flock') : t(OPT_LABEL[k])).join(' · ');
const meters = (len, units) => len * (units === 'miles' ? 1609.344 : 1000);
async function chooseRoute(dest, keep = null) {
  if (state.settings?.routeChoices === false || PREVIEW || SIM) {
    const ok = await routeTo(dest); if (ok) state.resumeDest = keep; return ok;
  }
  const from = state.pos || state.map.getCenter().toArray();
  const t0 = performance.now();
  const busy = setTimeout(() => { toast(t('nav.finding_routes'), 60000); $('destGo').disabled = true; }, 350);
  const r = await api('/api/route/options', { json: { from, to: dest.lnglat, heading: state.speed > 3 ? state.heading : null } })
    .catch(() => ({ error: 'route_failed' }));
  clearTimeout(busy); $('destGo').disabled = false;
  if (performance.now() - t0 > 350) hideToast();
  if (r.error || !r.options?.length) { toast(r.message || t('nav.no_route')); logEvent('route_fail', { reason: 'choices', err: r.error }); return false; }
  logEvent('route_choices', { n: r.options.length, ms: Math.round(performance.now() - t0), pick: r.options[r.pick || 0].labels.join('+') });
  state.choice = { dest, keep, opts: r.options, sel: r.pick || 0, t0, cams: r.cameras, left: CHOICE_WAIT };
  if (r.options.length === 1) return startChoice();     // only one way there: no need to ask
  $('destSheet').classList.add('hidden'); closeSheets();
  paintChoices(true);
  $('choices').classList.remove('hidden'); document.body.classList.add('choosing');
  const all = r.options.flatMap(o => o.shape);
  const b = all.reduce((bb, c) => bb.extend(c), new maplibregl.LngLatBounds(all[0], all[0]));
  state.follow = false;
  state.map.fitBounds(b, { padding: { left: 400, right: 110, top: 50, bottom: 50 }, duration: 700, pitch: 0, bearing: 0 });
  clearInterval(state.choiceTimer);
  state.choiceTimer = setInterval(() => {               // moving: Start counts down; parked: it waits for you
    const c = state.choice; if (!c) return;
    if (state.speed > 4) { c.left -= 1; if (c.left <= 0) { startChoice(); return; } } else c.left = CHOICE_WAIT;
    paintStart();
  }, 1000);
  return true;
}
function paintStart() {
  const c = state.choice; if (!c) return;
  $('choiceStart').textContent = state.speed > 4 ? t('nav.opt_start_in', { n: c.left }) : t('nav.opt_start');
}
// the options on the map: picked one on top in the skin's route colours, the others fainter; each with its time
function choiceGeo() {
  const c = state.choice; if (!c) return EMPTY_FC;
  return { type: 'FeatureCollection', features: c.opts.map((o, i) => ({ type: 'Feature', geometry: { type: 'LineString', coordinates: o.shape },
    properties: { i, sel: i === c.sel } })) };
}
function addChoiceLayers() {
  const map = state.map, c = ownPaint(state.theme);
  if (map.getSource('hu-opts')) return;
  map.addSource('hu-opts', { type: 'geojson', data: choiceGeo() });
  const sel = (a, b) => ['case', ['get', 'sel'], a, b];
  // (zoom has to be the outside of the expression: the picked / other width at each zoom)
  const w = (k, o) => ['interpolate', ['exponential', 1.5], ['zoom'], 8, sel(3 * k, 3 * o), 13, sel(6 * k, 6 * o), 17, sel(16 * k, 16 * o)];
  const before = map.getLayer('hu-route-glow') ? 'hu-route-glow' : map.getLayer('roads_labels_minor') ? 'roads_labels_minor' : undefined;
  map.addLayer({ id: 'hu-opts-casing', type: 'line', source: 'hu-opts', layout: { 'line-cap': 'round', 'line-join': 'round', 'line-sort-key': sel(1, 0) },
    paint: { ...c['hu-opts-casing'], 'line-width': w(1.45, 1.2), 'line-opacity': sel(1, 0.8) } }, before);
  map.addLayer({ id: 'hu-opts-line', type: 'line', source: 'hu-opts', layout: { 'line-cap': 'round', 'line-join': 'round', 'line-sort-key': sel(1, 0) },
    paint: { ...c['hu-opts-line'], 'line-width': w(1, 0.75), 'line-opacity': sel(1, 0.5) } }, before);
  map.addLayer({ id: 'hu-opts-hit', type: 'line', source: 'hu-opts', paint: { 'line-color': '#000', 'line-width': 30, 'line-opacity': 0 } }, before);
  map.on('click', 'hu-opts-hit', (e) => {
    if (!state.choice) return;
    const hits = (e.features || []).map(f => f.properties.i);
    if (hits.length) pickChoice(hits.includes(state.choice.sel) && hits.length > 1 ? hits.find(i => i !== state.choice.sel) : hits[0]);
  });
}
// where each option's time goes: the part of its line farthest from the other options
function labelPoint(opts, i) {
  const sh = opts[i].shape, n = sh.length;
  const others = opts.filter((_, j) => j !== i).map(o => o.shape.filter((_, k) => k % Math.max(1, Math.floor(o.shape.length / 60)) === 0));
  let best = sh[Math.floor(n / 2)], bestD = -1;
  for (let k = Math.floor(n * 0.2); k < Math.ceil(n * 0.8); k += Math.max(1, Math.floor(n / 40))) {
    const d = Math.min(...others.map(o => Math.min(...o.map(q => hav(sh[k], q)))), Infinity);
    if (d > bestD) { bestD = d; best = sh[k]; }
  }
  return best;
}
function paintChoices(first = false) {
  const c = state.choice; if (!c) return;
  state.map.getSource('hu-opts')?.setData(choiceGeo());
  if (first) {
    (state.choiceMarkers || []).forEach(m => m.remove());
    state.choiceMarkers = c.opts.map((o, i) => {
      const el = document.createElement('button'); el.className = 'hu-optlabel'; el.textContent = fmtTime(o.summary.time);
      el.onclick = (e) => { e.stopPropagation(); pickChoice(i); };
      return new maplibregl.Marker({ element: el }).setLngLat(labelPoint(c.opts, i)).addTo(state.map);
    });
  }
  state.choiceMarkers?.forEach((m, i) => m.getElement().classList.toggle('sel', i === c.sel));
  const fastest = Math.min(...c.opts.map(o => o.summary.time));
  const list = $('choiceList'); list.innerHTML = '';
  c.opts.forEach((o, i) => {
    const b = document.createElement('button'); b.className = 'choice' + (i === c.sel ? ' sel' : '');
    const extra = o.summary.time - fastest;
    const alpr = c.cams?.which === 'all';
    const facts = [fmtDist(meters(o.summary.length, o.summary.units), state.units),
      t(o.stops === 1 ? 'nav.opt_stop_one' : 'nav.opt_stops', { n: o.stops }),
      o.style === 'scenic' && o.styleInfo?.scenic_m ? t('nav.opt_scenic_dist', { dist: fmtDist(o.styleInfo.scenic_m, state.units) }) : '',
      o.camsPassed == null ? '' : o.camsPassed === 1 ? t(alpr ? 'nav.opt_cam_one_alpr' : 'nav.opt_cam_one_flock')
        : t(alpr ? 'nav.opt_cams_n_alpr' : 'nav.opt_cams_n_flock', { n: o.camsPassed })].filter(Boolean);
    b.innerHTML = `<div class="ctop"><b>${esc(optTitle(o, c.cams))}</b><span class="ctime">${esc(fmtTime(o.summary.time))}</span></div>
      <div class="csub muted">${esc(facts.join(' · '))}${extra >= 60 ? ` <span class="cextra">${esc(t('nav.opt_slower', { min: Math.round(extra / 60) }))}</span>` : ''}</div>`;
    b.onclick = () => pickChoice(i);
    list.appendChild(b);
  });
  $('choiceTitle').textContent = c.dest.name || t('nav.opt_title');
  paintStart();
}
function pickChoice(i) {
  const c = state.choice; if (!c || i == null || i === c.sel) return;
  c.sel = i; c.left = CHOICE_WAIT; paintChoices();
  logEvent('route_choice_pick', { pick: c.opts[i].labels.join('+') });
}
function clearChoices() {
  clearInterval(state.choiceTimer); state.choiceTimer = null;
  (state.choiceMarkers || []).forEach(m => m.remove()); state.choiceMarkers = null;
  state.choice = null; state.map?.getSource('hu-opts')?.setData(EMPTY_FC);
  $('choices').classList.add('hidden'); document.body.classList.remove('choosing');
}
function startChoice() {
  const c = state.choice; if (!c) return false;
  const o = c.opts[c.sel];
  clearChoices();
  state.routeChoice = { style: o.style, avoid: o.avoid || 'off' };   // reroutes keep to it
  logEvent('route_choice_start', { pick: o.labels.join('+'), of: c.opts.length });
  const ok = beginRoute(o, c.dest, 'new', c.t0);
  if (ok) { state.resumeDest = c.keep; rememberRoute(c.dest); }      // (kept with the route choice and any after-stop destination)
  return ok;
}
function cancelChoices() {
  const c = state.choice; clearChoices();
  if (c) showDest(c.dest);
  state.follow = true; if (state.pos) camera();
}

// after Go: Less stops compared with the fastest ("8 fewer stops, 3 min longer"), and the plate cameras
function routeNote(r) {
  const parts = [], i = r.styleInfo;
  if (r.style === 'manual' && i && 'fastest' in i) {
    const f = i.fastest, min = f ? Math.max(0, Math.round((r.summary.time - f.time) / 60)) : 0;
    // hill starts (stops on an uphill) the route got around: only known with a routing map that has heights
    const hills = f && i.uphill != null && f.uphill != null ? f.uphill - i.uphill : 0;
    if (f && f.stops > i.stops) {
      parts.push(t('nav.style_saved', { n: f.stops - i.stops, min }));
      if (hills > 0) parts.push(t('nav.hills_fewer', { n: hills }));
    } else if (hills > 0) parts.push(t('nav.hills_saved', { n: hills, min }));
    else parts.push(t('nav.style_same', { n: i.stops }));
    logEvent('route_style_result', { stops: i.stops, fastest: f?.stops, extra: f ? Math.round(r.summary.time - f.time) : null,
                                     uphill: i.uphill, fastestUphill: f?.uphill, downhill: i.downhill });
  }
  if (r.style === 'scenic' && i && 'fastest' in i) {
    // the scenic road on it, and what it costs ("Scenic: 18 mi of scenic road, 12 min longer")
    const f = i.fastest, min = f ? Math.max(0, Math.round((r.summary.time - f.time) / 60)) : 0;
    parts.push(t('nav.scenic_note', { dist: fmtDist(i.scenic_m || 0, state.units), min }));
    logEvent('route_scenic_result', { score: i.score, fastest: f?.score, scenic_m: i.scenic_m, extra: f ? Math.round(r.summary.time - f.time) : null,
                                      parts: i.parts, weights: i.weights });
  }
  if (r.cameras) { parts.push(camNote(r.cameras)); logEvent('route_cameras', { passed: r.cameras.passed, avoided: r.cameras.avoided }); }
  if (parts.length) toast(parts.join(' · '), 6500);
}
// the route style on the Go sheet: Fastest -> Less stops -> Scenic (kept for the next routes, and for reroutes)
const STYLES = ['fastest', 'manual', 'scenic'];
const savedStyle = () => STYLES.includes(state.settings?.routeStyle) ? state.settings.routeStyle : 'fastest';
const STYLE_ICONS = {
  fastest: '<svg viewBox="0 0 24 24"><path d="M13 2L4.5 13.5H11l-1 8.5 8.5-11.5H12z"/></svg>',
  manual: '<svg viewBox="0 0 24 24"><circle cx="6" cy="5" r="1.6"/><circle cx="12" cy="5" r="1.6"/><circle cx="18" cy="5" r="1.6"/><circle cx="6" cy="19" r="1.6"/><circle cx="12" cy="19" r="1.6"/><path d="M6 6.6v10.8M12 6.6v10.8M18 6.6V12H6"/></svg>',
  scenic: '<svg viewBox="0 0 24 24"><path d="M2 20l6.5-10 4 6 3-4.5L22 20z"/><circle cx="17" cy="6" r="2.2"/></svg>',
};
const STYLE_NAME = { fastest: 'nav.style_fastest', manual: 'nav.style_manual', scenic: 'nav.style_scenic' };
function paintStyle() {
  const v = savedStyle();
  $('routeStyle').innerHTML = `${STYLE_ICONS[v]}<span>${esc(t(STYLE_NAME[v]))}</span>`;
  $('routeStyle').classList.toggle('on', v !== 'fastest');
}
async function toggleStyle() {
  const v = STYLES[(STYLES.indexOf(savedStyle()) + 1) % STYLES.length];
  state.settings = { ...state.settings, routeStyle: v }; paintStyle();
  logEvent('route_style', { style: v });
  saveSettings({ routeStyle: v }).then(s => { if (s) state.settings = s; }).catch(() => {});
}

function endRoute(arrived = false) {
  logEvent('route_end', { arrived });
  forgetRoute();
  state.route = null; state.dest = null; state.destMarker?.remove(); state.destMarker = null; state.routeChoice = null;
  refreshRoute(); clearInterval(state.simTimer);
  document.body.classList.remove('navigating'); $('guide').classList.add('hidden');
  if (arrived) { say(t('nav.arrived'), 'arrived'); toast(t('nav.arrived')); if (state.lastDest) placesApi({ op: 'arrive', ...state.lastDest }).catch(() => {}); }
  const resume = arrived ? state.resumeDest : null; state.resumeDest = null;
  if (resume) showDest({ ...resume, sub: t('nav.resume_to', { name: resume.name }) });   // after the gas stop: Go to continue
  if (state.pos) camera();
}

// Off the route: a new one. Working it out takes a fraction of a second; the wait is in being sure the car
// really left the route (one GPS fix can jump). Sure sooner when the car is also heading away from the road
// it should be on (a missed turn: 2 fixes instead of 3) or is far off; driving the route the wrong way (a
// U-turn) counts too. Called once per GPS fix with the distance to the route and that road's direction.
// How far off counts as off: 45 m, or more when the GPS itself says it's unsure (eph: its error estimate; a
// receiver under the dash often reports 30-60 m) - a fix that may be 60 m out isn't proof of leaving the road.
// A precise GPS (gpsPrecise: an external antenna, or a strong signal, with a small error estimate) is believed
// sooner: 25 m off (a frontage road is ~30-60 m from the main lanes) on the 2nd fix, the arrow drawn on the
// route line only within ~15 m (else it stayed on the highway while the car was on the feeder road), and
// map matching that puts the car back on the route must agree within the GPS's own error.
//   off / far / turn: off the route (3 fixes; far, or off and heading away: 2); snap: the arrow on the route
//   line within this; drift: map matching's spot this close to the route = GPS drift, no reroute.
function offLimits() {
  const eph = Math.min(150, state.gps?.eph || 0);
  if (gpsPrecise()) return { precise: true, off: Math.max(25, 1.5 * eph), far: Math.max(50, 2.5 * eph), turn: Math.max(12, eph),
                             snap: Math.max(12, Math.min(20, eph)), drift: Math.max(12, eph), need: 2 };
  const off = Math.max(45, 1.5 * eph);
  return { precise: false, off, far: Math.max(80, 2.5 * eph), turn: Math.max(20, eph), snap: Math.max(25, Math.min(60, off * 0.8)), drift: 25, need: 3 };
}
// The GPS is precise: its own error estimate small, enough satellites, and either the Adafruit's report of an
// external antenna (bin/hu-gps-setup.py) or - another receiver - a strong signal (the antenna on the roof / dash top).
const PRECISE_EPH = 15, PRECISE_USED = 6, PRECISE_SNR = 30;
function gpsPrecise(g = state.gps) {
  if (!g || g.eph == null || g.eph > PRECISE_EPH || (g.used || 0) < PRECISE_USED) return false;
  if (g.antenna) return g.antenna === 'external';
  return (g.snr || 0) >= PRECISE_SNR;
}
function offRoute(d, seg) {
  const L = offLimits();
  const away = state.speed > 5 ? Math.abs(angleDiff(state.heading, seg)) : 0;
  state.offCount = state.speed > 2 && (d > L.off || (d > L.turn && away > 60)) ? state.offCount + 1 : 0;
  state.wrongWay = state.speed > 5 && d <= 20 && away > 135 ? (state.wrongWay || 0) + 1 : 0;
  const need = d > L.far || (d > L.turn && away > 60) ? 2 : L.need;
  if (state.offCount < need && state.wrongWay < 5) return null;
  return { d: Math.round(d), away: Math.round(away), fixes: Math.max(state.offCount, state.wrongWay), wrong_way: state.wrongWay >= 5,
           eph: state.gps?.eph == null ? null : Math.round(state.gps.eph), precise: L.precise };
}
// Where the arrow is drawn while following a route: on the route line when the fix is close to it and going
// its way (GPS wander of a few tens of metres doesn't put the car in the field next to the road). Only the
// drawing: the off-route check still uses the real fix.
function onRouteLine(p) {
  const rt = state.route; if (!rt || state.speed < 2 || state.gpsSuspect) return p;
  let best = null;
  for (let i = Math.max(0, state.progress - 3); i < Math.min(rt.shape.length - 1, state.progress + 60); i++) {
    const pr = projectOnSeg(p, rt.shape[i], rt.shape[i + 1]);
    if (!best || pr.d < best.d) best = { ...pr, i };
  }
  if (!best || best.d > offLimits().snap) return p;
  const a = rt.shape[best.i], b = rt.shape[best.i + 1];
  if (Math.abs(angleDiff(state.heading, bearing(a, b))) > 50) return p;
  return [a[0] + (b[0] - a[0]) * best.t, a[1] + (b[1] - a[1]) * best.t];
}
// Before rerouting: which road is the car really on? (bin/hu_match.py, from the last ~20 s of fixes.) A fix
// that jumped onto the frontage road next to the highway is put back on the main lanes: still on the route
// = GPS drift, no reroute. Off it for real: the new route starts from that matched spot, on the car's road,
// in its direction (not from the drifted fix, which made the new route start on the frontage road - a loop).
// Reroutes close together wait longer each time (8 s, 20 s, 40 s, 60 s), and "Rerouting" is said once a minute.
// (a precise GPS: map matching on the last PRECISE_TRAIL_S only - 20 s of highway behind the car outweighed the
// exit ramp - and a fix the GPS is sure of that's near a road isn't taken for drift when no path fits it)
const TRAIL_S = 20, PRECISE_TRAIL_S = 8, OFF_ROAD_M = 40;
function rerouteGap() {
  const n = state.reroutes.filter(x => Date.now() - x < 120000).length;
  return [8000, 20000, 40000, 60000][Math.min(n, 3)];
}
function distToRoute(p) {
  const rt = state.route; if (!rt) return Infinity;
  let d = Infinity;
  for (let i = Math.max(0, state.progress - 5); i < Math.min(rt.shape.length - 1, state.progress + 120); i++)
    d = Math.min(d, projectOnSeg(p, rt.shape[i], rt.shape[i + 1]).d);
  return d;
}
async function rerouteCheck(why) {
  state.rerouting = true;
  try {
    const L = offLimits();
    const trail = state.trail.filter(f => Date.now() / 1000 - f[2] <= (L.precise ? PRECISE_TRAIL_S : TRAIL_S));
    const m = trail.length >= 4 ? await api('/api/match', { json: { trail } }).catch(() => null) : null;
    if (!state.route) return;
    if (m?.ok) {
      const dm = distToRoute(m.pos);
      if (dm < L.drift) {                               // the car is on the route; the GPS drifted to the side
        logEvent('reroute_skip', { d: why.d, matched_d: Math.round(dm), drift_m: Math.round(m.off_m), precise: L.precise });
        state.offCount = 0; state.wrongWay = 0; state.driftUntil = Date.now() + 10000; return;
      }
    } else if (m && ['no_path', 'off_road'].includes(m.why) && state.speed > SUSPECT_SPEED
               && !(L.precise && m.road_m != null && m.road_m < Math.max(OFF_ROAD_M, 2.5 * (state.gps?.eph || 0)))) {
      startSuspect(why, m); return;                     // no road fits where the GPS says the car went: not believable
    }
    logEvent('reroute_why', { ...why, matched: !!m?.ok, gap_s: rerouteGap() / 1000, ...(m && !m.ok ? { match: m.why, road_m: m.road_m } : {}) });
    state.lastReroute = Date.now(); state.reroutes = [...state.reroutes.filter(x => Date.now() - x < 120000), Date.now()];
    state.offCount = 0; state.wrongWay = 0;
    toast(t('nav.rerouting'));
    if (Date.now() - state.saidReroute > 60000) { state.saidReroute = Date.now(); say(t('nav.rerouting'), 'rerouting'); }
    await routeTo(state.dest, 'reroute', m?.ok ? { from: m.pos, heading: m.heading } : null);
  } finally { state.rerouting = false; }
}
// The GPS's sanity check. Driving at speed, the car can't leave the highway across a field, or appear on a
// street in a neighbourhood with no road in between: when no drivable path fits the last fixes (map
// matching, bin/hu_match.py), the GPS is drifting (multipath, few satellites). Then the arrow keeps going
// along the route at the car's speed instead (dead reckoning), there's no reroute, and the GPS is trusted
// again as soon as a fix is back by the route, or a road fits the fixes again (then: a reroute from there
// if it's off the route), or after SUSPECT_MAX s.
const SUSPECT_SPEED = 8, SUSPECT_MAX = 180000, SUSPECT_BACK = 40;
function routePointAt(a) {
  const rt = state.route, c = rt.cum;
  let i = 0; while (i < c.length - 2 && c[i + 1] < a) i++;
  const seg = c[i + 1] - c[i] || 1, k = Math.max(0, Math.min(1, (a - c[i]) / seg));
  const A = rt.shape[i], B = rt.shape[i + 1];
  return { p: [A[0] + (B[0] - A[0]) * k, A[1] + (B[1] - A[1]) * k], bearing: bearing(A, B) };
}
function startSuspect(why, m) {
  const now = Date.now();
  state.gpsSuspect = { since: now, at: now, checked: now, along: state.along || 0 };
  state.offCount = 0; state.wrongWay = 0;
  logEvent('gps_suspect', { d: why.d, why: m.why, road_m: m.road_m == null ? null : Math.round(m.road_m), speed: Math.round(state.speed), precise: !!why.precise });
  toast(t('nav.gps_hold'), 5000);
}
function endSuspect(how) {
  const g = state.gpsSuspect; if (!g) return;
  state.gpsSuspect = null;
  logEvent('gps_suspect_end', { how, s: Math.round((Date.now() - g.since) / 1000) });
}
// each raw fix while the GPS isn't believed: where the arrow goes instead (null = the GPS is fine again)
function suspectFix(raw, speed) {
  const g = state.gpsSuspect, now = Date.now();
  if (!g) return null;
  if (!state.route) { endSuspect('no_route'); return null; }
  if (distToRoute(raw) < SUSPECT_BACK) { endSuspect('back'); return null; }
  if (now - g.since > SUSPECT_MAX) { endSuspect('timeout'); return null; }
  const total = state.route.cum[state.route.cum.length - 1];
  g.along = Math.min(total, g.along + speed * (now - g.at) / 1000); g.at = now;
  if (now - g.checked > 5000) { g.checked = now; suspectCheck(); }
  return routePointAt(g.along);
}
async function suspectCheck() {                        // does a road fit the fixes again?
  const trail = state.trail.filter(f => Date.now() / 1000 - f[2] <= 10);
  const m = trail.length >= 4 ? await api('/api/match', { json: { trail } }).catch(() => null) : null;
  if (!m?.ok || !state.gpsSuspect) return;
  if (distToRoute(m.pos) < offLimits().drift) { endSuspect('matched_back'); return; }
  endSuspect('left_route');                            // really off the route: a new one from that road
  if (!state.rerouting && state.route) {
    state.rerouting = true;
    try { logEvent('reroute_why', { d: Math.round(distToRoute(m.pos)), matched: true, after: 'gps_suspect' }); state.lastReroute = Date.now();
          toast(t('nav.rerouting')); await routeTo(state.dest, 'reroute', { from: m.pos, heading: m.heading }); }
    finally { state.rerouting = false; }
  }
}
function guide() {
  const rt = state.route; if (!rt) return;
  const p = state.pos || rt.shape[0];
  const lo = Math.max(0, state.progress - 5), hi = Math.min(rt.shape.length - 1, state.progress + 80);
  let best = { d: Infinity, i: state.progress, t: 0 };
  for (let i = lo; i < hi; i++) {
    const pr = projectOnSeg(p, rt.shape[i], rt.shape[i + 1]);
    if (pr.d < best.d) best = { d: pr.d, i, t: pr.t };
  }
  state.progress = best.i;
  const along = rt.cum[best.i] + best.t * (rt.cum[best.i + 1] - rt.cum[best.i] || 0); state.along = along;
  const total = rt.cum[rt.cum.length - 1];
  const remaining = Math.max(0, total - along);
  const seg = rt.shape[best.i + 1] ? bearing(rt.shape[best.i], rt.shape[best.i + 1]) : state.heading;
  const why = offRoute(best.d, seg);
  if (why && !state.rerouting && Date.now() - state.lastReroute > rerouteGap() && Date.now() > state.driftUntil) { rerouteCheck(why); return; }
  if (remaining < 25) { endRoute(true); return; }
  const idx = rt.maneuvers.findIndex((m, k) => k > 0 && rt.cum[m.begin] > along + 3);
  const next = rt.maneuvers[idx] || rt.maneuvers[rt.maneuvers.length - 1];
  const then = rt.maneuvers[idx + 1];
  const toNext = Math.max(0, rt.cum[next.begin] - along);
  $('manIcon').innerHTML = manIcon(next);
  $('manDist').textContent = fmtDist(toNext, state.units);
  showManText(phrase(next));
  // (focus mode: the turn after the next one, further out - one glance, two turns)
  showThenText(then && toNext < (state.focus ? 1600 : 600) ? t('nav.then', { text: phrase(then) }) : (next.streets[0] ? t('nav.on_street', { street: next.streets[0] }) : ''));
  const base = rt.summary.time * (remaining / (total || 1)); state.etaBase = base;
  const secs = base * (state.etaAdj || 1);          // (traffic on the way since the route was made: trafficCheck)
  trafficCheck(remaining);
  $('etaTime').textContent = new Date(Date.now() + secs * 1000).toLocaleTimeString(langTag(), { hour: 'numeric', minute: '2-digit' });
  $('etaLeft').textContent = fmtTime(secs);
  $('etaDist').textContent = fmtDist(remaining, state.units);
  // voice prompts: about half a mile out (highway) or 1000 ft (city), then right before the turn
  const ni = idx >= 0 ? idx : rt.maneuvers.length - 1, P = prompts(rt, ni), key = `${idx}`;
  // through Bluetooth the words arrive a moment late (state.audioLead seconds): start them that much earlier
  const early = state.speed * (state.audioLead || 0);
  if (toNext - early < P.far && toNext > 120 && !state.spoken.has(key + 'f')) {
    state.spoken.add(key + 'f');
    if (toNext >= P.far * 0.6) say(P.heads.text, P.heads.key, P.heads.vars);     // the words spoken ahead of time
    else { const dist = sayDist(toNext); say(t('nav.in_dist', { dist, text: P.txt }), 'in_dist', { dist, text: P.txt }); }
  }
  if (toNext - early <= 60 + state.speed * 3 && !state.spoken.has(key + 'n')) {
    state.spoken.add(key + 'n'); say(P.now.text, P.now.key, P.now.vars);
    if (P.quick) state.spoken.add(`${idx + 1}f`);     // its own heads-up would come right after: skip it
  }
  if (state.prepIdx !== ni) { state.prepIdx = ni; prepareAhead(rt, ni); }
  // the line behind the car trimmed every few points passed (not only on every 5th point: a fix can skip past it)
  if (Math.abs(best.i - (state.routeDrawn ?? -1e9)) >= 5) { state.routeDrawn = best.i; refreshRoute(); }
}

// The instruction in the guide panel: a long sign ("Riverside/Crockett/Grapeland") may break after each slash
// (it's one word to the browser, and it pushed the text past the panel's edge, under the camera button), and
// a text that still needs more lines than the box holds steps its size down until it fits (not below 16 px)
// instead of being cut off. Only when the text, or focus mode, changes.
function showManText(text) {
  const el = $('manText'), key = `${text}|${state.focus ? 1 : 0}`;
  if (el.dataset.fit === key) return;
  el.dataset.fit = key; el.style.fontSize = '';
  el.textContent = text.replace(/\//g, '/\u200b');
  let px = parseFloat(getComputedStyle(el).fontSize) || 22;
  while (el.scrollHeight > el.clientHeight + 1 && px > 16) { px -= 1; el.style.fontSize = px + 'px'; }
}

// The gray line under the instruction ("Then: ...", "on I 45"): always one line. One that doesn't fit shows its
// start for THEN_PAUSE s, scrolls left at THEN_SPEED px/s until its end is in view, holds THEN_HOLD s so the
// last words can be read, then starts over - instead of wrapping onto a second line and running into the
// arrival row (Dec 28: "Then: Bear left onto Interstate 45 North Frontage Road." printed over "5:45 PM").
// Restarted only when the text, or focus mode (a bigger size), changes - not at every GPS fix.
const THEN_PAUSE = 5, THEN_SPEED = 40, THEN_HOLD = 1.5;
function showThenText(text) {
  const row = $('thenRow'), key = `${text}|${state.focus ? 1 : 0}`;
  if (row.dataset.fit === key) return;
  let span = row.firstElementChild;
  if (!span) { row.textContent = ''; span = document.createElement('span'); row.appendChild(span); }
  span.getAnimations().forEach(a => a.cancel());
  span.textContent = text;
  if (!row.clientWidth) return;                          // (panel not on screen yet: measured at the next fix)
  row.dataset.fit = key;
  const over = Math.ceil(span.offsetWidth - row.clientWidth);
  if (over <= 1) return;                                 // fits: stays still
  const move = over / THEN_SPEED, total = THEN_PAUSE + move + THEN_HOLD;
  span.animate([{ transform: 'translateX(0)', offset: 0 }, { transform: 'translateX(0)', offset: THEN_PAUSE / total },
                { transform: `translateX(${-over}px)`, offset: (THEN_PAUSE + move) / total }, { transform: `translateX(${-over}px)`, offset: 1 }],
               { duration: total * 1000, iterations: Infinity });
}

// What's said for a maneuver: a heads-up at a set distance ("In half a mile, ...": the same words every time,
// so it can be spoken ahead of time) and the turn itself. The heads-up distance follows the road (highway
// speeds: half a mile; town: 1000 ft), not the moment's speed, so it's known in advance.
function prompts(rt, idx) {
  const next = rt.maneuvers[idx], then = rt.maneuvers[idx + 1], prev = rt.maneuvers[idx - 1];
  const perUnit = rt.summary.units === 'miles' ? 1609.344 : 1000;
  const roadSpeed = prev && prev.time > 0 ? prev.length * perUnit / prev.time : state.speed;
  const far = roadSpeed > 20 ? 800 : 300;
  // two turns close together are said in one breath, like a person would: "turn left, then right onto Elm"
  const quick = !!then && rt.cum[then.begin] - rt.cum[next.begin] < 160 && ![4, 5, 6].includes(next.type);
  const txt0 = spoken(next), txt = quick ? `${txt0.replace(/[.!]\s*$/, '')}, ${t('nav.then_say', { text: spoken(then) })}` : txt0;
  const dist = sayDist(far);
  return { far, quick, txt, heads: { text: t('nav.in_dist', { dist, text: txt }), key: 'in_dist', vars: { dist, text: txt } },
           now: { text: txt, key: 'turn', vars: {} } };
}
// the next few turns' prompts, spoken into the cache in the background (bin/hu_voice.py prepare)
function prepareAhead(rt, idx) {
  if (!state.settings?.voice || PREVIEW || !rt) return;
  const items = [];
  for (let i = Math.max(1, idx); i < Math.min(rt.maneuvers.length, idx + 4); i++) {
    const P = prompts(rt, i); items.push(P.heads, P.now);
  }
  if (items.length) api('/api/say/prepare', { json: { items } }).catch(() => {});
}

// key lets the chosen voice pack use its own line (Settings > Driving > Voice); text is the plain wording
function say(text, key = '', vars = {}) { if (state.settings?.voice && !track?.on) api('/api/say', { json: { text, key, vars } }).catch(() => {}); }   // (track mode: quiet)

// ------------------------------------------------------------------ voice commands (bin/hu_listen.py)
// The mic button: tap, say it ("there's traffic ahead, avoid all major roads"), the map does it. The
// bridge listens and turns the words into a command; here it's carried out. A route change happens at
// once and says what it cost ("Avoiding major roads, 4 min longer"), with Undo on screen for UNDO_S
// seconds (and "undo" said for UNDO_SAY_S). Roads to avoid and the stretch to go around stay with the
// route (state.routeChoice): reroutes, the traffic check and a resumed route keep them; the stretch ahead
// is let go after AROUND_KEEP. Questions are answered out loud (even with spoken directions off) and on screen.
const AHEAD_FROM = 300, AHEAD_LEN = 3000, AHEAD_STEP = 200, AROUND_KEEP = 30 * 60e3, UNDO_S = 10, UNDO_SAY_S = 120;
const VC_ERR = { no_model: 'nav.vc_no_model', downloading: 'nav.vc_downloading', no_mic: 'nav.vc_no_mic', nothing: 'nav.vc_nothing',
                 mic: 'nav.vc_no_mic', engine: 'nav.vc_broken', failed: 'nav.vc_broken' };
const ROAD_SAY = { major: 'nav.vc_avoid_major', highways: 'nav.vc_avoid_highways', tolls: 'nav.vc_avoid_tolls', unpaved: 'nav.vc_avoid_unpaved', ferries: 'nav.vc_avoid_ferries' };
const MIC_ICON = '<svg class="icon" viewBox="0 0 24 24"><rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5.5 11a6.5 6.5 0 0 0 13 0M12 17.5V21M8.5 21h7"/></svg>';
function aroundNow(c) { return c?.around && Date.now() - c.around.at < AROUND_KEEP ? c.around.pts : null; }
function paintMic() { $('micBtn')?.classList.toggle('on', !!state.listening); }
async function micTap() {
  if (state.listening) { api('/api/listen/stop', { json: {} }).catch(() => {}); return; }
  if (state.settings?.language && state.settings.language !== 'en' && !state.vcLangSaid) { state.vcLangSaid = true; toast(t('nav.vc_english'), 4000); }
  state.listening = true; paintMic();
  const r = await api('/api/listen', { json: {} }).catch(() => ({ error: 'failed' }));
  state.listening = false; paintMic();
  if (r.error) { if (VC_ERR[r.error]) toast(t(VC_ERR[r.error]), 4500); return; }
  return voiceDo(r.cmd);
}
function answer(text) { toast(text, 6500); api('/api/say', { json: { text, key: 'answer', answer: true } }).catch(() => {}); }
async function voiceDo(cmd) {
  if (!cmd) { answer(t('nav.vc_sorry')); return; }
  logEvent('voice_do', { do: cmd.do, what: cmd.what || cmd.style || cmd.roads, ahead: cmd.ahead, navigating: !!state.route });
  if (cmd.do === 'none') return;
  if (cmd.do === 'track') { if (!track?.voice(cmd)) answer(t(cmd.what === 'finish' ? 'trk.no_finish_now' : 'trk.unavailable')); return; }
  if (cmd.do === 'ask') { answer(await voiceAnswer(cmd.what)); return; }
  if (cmd.do === 'undo') return voiceUndo();
  if (cmd.do === 'cancel') { if (!state.route) { answer(t('nav.vc_no_route')); return; } endRoute(false); answer(t('nav.vc_ended')); return; }
  if (cmd.do === 'style' && !state.route) {            // no route going: the style for the next one (the Go sheet's button)
    state.settings = { ...state.settings, routeStyle: cmd.style }; paintStyle();
    saveSettings({ routeStyle: cmd.style }).then(s => { if (s) state.settings = s; }).catch(() => {});
    answer(t('nav.vc_style', { name: t(STYLE_NAME[cmd.style]) })); return;
  }
  if (!state.route || !state.dest) { answer(t('nav.vc_no_route')); return; }
  return voiceReroute(cmd);
}
// points on the route ahead to go around: from AHEAD_FROM (more at speed: room to turn off) to AHEAD_LEN
function aheadPoints() {
  const rt = state.route, total = rt.cum[rt.cum.length - 1], from = (state.along || 0) + Math.max(AHEAD_FROM, state.speed * 12);
  const pts = [];
  for (let a = from; a <= Math.min(from + AHEAD_LEN, total - 300); a += AHEAD_STEP) {
    const q = routePointAt(a); pts.push([+q.p[0].toFixed(6), +q.p[1].toFixed(6), Math.round(q.bearing)]);
  }
  return pts;
}
async function voiceReroute(cmd) {
  const was = state.routeChoice ? { ...state.routeChoice } : null;
  const cur = state.routeChoice || { style: STYLES.includes(state.route.style) ? state.route.style : savedStyle(), avoid: camsOn() ? state.settings.avoidCameras : 'off' };
  let roads = [...(cur.roads || [])], around = cur.around || null, style = cur.style;
  const said = [];
  if (cmd.do === 'avoid') {
    roads = [...new Set([...roads, ...cmd.roads])];
    cmd.roads.forEach(k => said.push(t(ROAD_SAY[k])));
    if (cmd.ahead) {
      const pts = aheadPoints();
      if (!pts.length) { answer(t('nav.vc_ahead_short')); if (!cmd.roads.length) return; }
      else { around = { pts, at: Date.now() }; said.push(t('nav.vc_around')); }
    }
  } else if (cmd.do === 'allow') {
    roads = cmd.roads.length ? roads.filter(k => !cmd.roads.includes(k) && !(cmd.roads.includes('highways') && k === 'major')) : [];
    if (!cmd.roads.length) around = null;
    said.push(t('nav.vc_allow'));
  } else if (cmd.do === 'style') { style = cmd.style; said.push(t('nav.vc_style', { name: t(STYLE_NAME[style]) })); }
  else said.push(t('nav.vc_rerouted'));
  const before = state.etaBase ? state.etaBase * (state.etaAdj || 1) : null;
  state.routeChoice = { ...cur, style, roads, around };
  const ok = await routeTo(state.dest, 'voice');
  if (!ok || !state.route) { state.routeChoice = was; answer(t('nav.vc_failed')); return; }
  const info = state.route.avoidRoads || {};
  if (info.around_failed) { const i = said.indexOf(t('nav.vc_around')); if (i >= 0) said.splice(i, 1); said.push(t('nav.vc_no_way_around')); state.routeChoice.around = null; }
  if (before != null) {
    const min = Math.round((state.route.summary.time - before) / 60);
    said.push(min > 0 ? t('nav.vc_longer', { min }) : min < 0 ? t('nav.vc_shorter', { min: -min }) : t('nav.vc_same_time'));
  }
  state.undo = { choice: was, until: Date.now() + UNDO_SAY_S * 1000 };
  showUndo(said.join(', '));
  answer(said.join(', '));
  logEvent('voice_route', { roads, around: (around?.pts || []).length, around_failed: !!info.around_failed, major: info.major, style,
                            extra: before != null ? Math.round(state.route.summary.time - before) : null });
}
function showUndo(text) {
  $('undoText').textContent = text; $('undoBar').classList.remove('hidden');
  clearTimeout(state.undoTimer); state.undoTimer = setTimeout(() => $('undoBar').classList.add('hidden'), UNDO_S * 1000);
}
async function voiceUndo() {
  $('undoBar').classList.add('hidden'); clearTimeout(state.undoTimer);
  const u = state.undo; state.undo = null;
  if (!u || Date.now() > u.until || !state.route || !state.dest) { answer(t('nav.vc_nothing_undo')); return; }
  state.routeChoice = u.choice;
  if (await routeTo(state.dest, 'undo')) answer(t('nav.vc_undone'));
}
// the questions: from what the screen shows
async function voiceAnswer(what) {
  const rt = state.route;
  if (what === 'road') {
    const trail = state.trail.filter(f => Date.now() / 1000 - f[2] <= TRAIL_S);
    const m = trail.length >= 4 ? await api('/api/match', { json: { trail } }).catch(() => null) : null;
    let road = m?.ok ? m.road : null;
    if (!road && rt) { const a = state.along || 0; const cur = [...rt.maneuvers].reverse().find(x => rt.cum[x.begin] <= a + 3); road = cur?.streets?.[0]; }
    return road ? t('nav.vc_road', { road }) : t('nav.vc_road_unknown');
  }
  if (!rt) return t('nav.vc_no_route');
  const total = rt.cum[rt.cum.length - 1], along = state.along || 0, remaining = Math.max(0, total - along);
  const secs = (state.etaBase ?? rt.summary.time) * (state.etaAdj || 1);
  const at = new Date(Date.now() + secs * 1000).toLocaleTimeString(langTag(), { hour: 'numeric', minute: '2-digit' });
  if (what === 'arrive') return t('nav.vc_arrive', { at, time: fmtTime(secs) });
  if (what === 'eta') return t('nav.vc_eta', { time: fmtTime(secs), at });
  if (what === 'left_dist') return t('nav.vc_left', { dist: sayDist(remaining) });
  const idx = rt.maneuvers.findIndex((m, k) => k > 0 && rt.cum[m.begin] > along + 3);
  const next = rt.maneuvers[idx] || rt.maneuvers[rt.maneuvers.length - 1];
  return t('nav.in_dist', { dist: sayDist(Math.max(0, rt.cum[next.begin] - along)), text: spoken(next) });
}
// --------------------------------------------------------------- end of voice commands

// Bench-test driver: moves the car along the route at ~35 mph.
function startSim() {
  clearInterval(state.simTimer);
  const rt = state.route; let d = 0; const v = +(params.get('sim') || 15.6) || 15.6;
  state.simTimer = setInterval(() => {
    if (!state.route) return clearInterval(state.simTimer);
    d += v;
    const { p, i } = pointAlong(rt.shape, rt.cum, d);
    const h = bearing(rt.shape[i], rt.shape[Math.min(i + 1, rt.shape.length - 1)]);
    onFix(p, h, v);
  }, 1000);
}

// ------------------------------------------------------------------ destination by long-press
// stage rally: the stage being made, on the map (its line, and the start / finish dots)
function stageLine(line, pts = []) {
  const map = state.map; if (!map) return;
  const data = { type: 'FeatureCollection', features: [
    ...(line?.length > 1 ? [{ type: 'Feature', geometry: { type: 'LineString', coordinates: line }, properties: {} }] : []),
    ...pts.map((p, i) => ({ type: 'Feature', geometry: { type: 'Point', coordinates: p }, properties: { end: i ? 1 : 0 } }))] };
  if (!map.getSource('hu-stage')) {
    map.addSource('hu-stage', { type: 'geojson', data });
    map.addLayer({ id: 'hu-stage-line', type: 'line', source: 'hu-stage', filter: ['==', ['geometry-type'], 'LineString'],
      layout: { 'line-cap': 'round', 'line-join': 'round' }, paint: { 'line-color': '#ff6b1a', 'line-width': 7 } });
    map.addLayer({ id: 'hu-stage-pts', type: 'circle', source: 'hu-stage', filter: ['==', ['geometry-type'], 'Point'],
      paint: { 'circle-radius': 11, 'circle-color': ['case', ['==', ['get', 'end'], 1], '#d7263d', '#1c9a48'], 'circle-stroke-color': '#fff', 'circle-stroke-width': 3 } });
  } else map.getSource('hu-stage').setData(data);
  if (line?.length > 1) {
    let w = 180, s = 90, e = -180, n = -90; for (const p of line) { w = Math.min(w, p[0]); e = Math.max(e, p[0]); s = Math.min(s, p[1]); n = Math.max(n, p[1]); }
    state.follow = false; map.fitBounds([[w, s], [e, n]], { padding: { top: 110, bottom: 40, left: 140, right: 60 }, bearing: 0, pitch: 0, duration: 600 });
  }
}
function setupLongPress() {
  const map = state.map; let timer = null, startPt = null;
  map.on('click', (e) => { const f = state.mapTapHook; if (f) f([e.lngLat.lng, e.lngLat.lat]); });   // (stage rally: picking a stage's ends)
  map.on('touchstart', (e) => { if (e.originalEvent.touches.length !== 1) return; startPt = e.point; timer = setTimeout(() => pick(e.lngLat), 650); });
  map.on('touchmove', (e) => { if (startPt && Math.hypot(e.point.x - startPt.x, e.point.y - startPt.y) > 12) clearTimeout(timer); });
  map.on('touchend', () => clearTimeout(timer));
  map.on('contextmenu', (e) => pick(e.lngLat));
  map.on('click', 'hu-fuel', (e) => { const f = e.features?.[0]; if (f) showFuel({ ...f.properties, lon: f.geometry.coordinates[0], lat: f.geometry.coordinates[1] }); });
  map.on('moveend', () => {                          // (while following, the map moves every frame: look at most ~3 times a second)
    if (!fuelTimer) fuelTimer = setTimeout(() => { fuelTimer = null; refreshFuel(); refreshCams(); }, 300);
  });
  map.on('dragstart', () => { state.follow = false; });
  for (const g of ['zoom', 'rotate', 'pitch']) {                        // a pinch / twist while following: hands off till it's done
    map.on(g + 'start', (e) => { if (e.originalEvent) sm.gesture = true; });
    map.on(g + 'end', (e) => { if (e.originalEvent || sm.gesture) { sm.gesture = false; sm.cam = null; } });
  }
}
function pick(lngLat) {
  if (state.mapTapHook || focusBlocked('pin')) return;          // (picking a stage's ends: the tap is the stage's)
  const gas = state.map.getLayer('hu-fuel') && state.map.queryRenderedFeatures(state.map.project(lngLat), { layers: ['hu-fuel'] })[0];
  if (gas) { showFuel({ ...gas.properties, lon: gas.geometry.coordinates[0], lat: gas.geometry.coordinates[1] }); return; }
  const feats = state.map.queryRenderedFeatures(state.map.project(lngLat), { layers: ['pois', 'roads_labels_major', 'roads_labels_minor'].filter(l => state.map.getLayer(l)) });
  const name = feats.find(f => f.properties.name)?.properties.name || t('nav.dropped_pin');
  const dist = state.pos ? t('nav.away', { dist: fmtDist(hav(state.pos, lngLat.toArray()), state.units) }) : '';
  showDest({ name, sub: dist, lnglat: lngLat.toArray() });
  logEvent('long_press');
}
function showDest(d) {
  state.pending = d; paintStyle(); paintPrivacy();
  $('destName').textContent = d.name; $('destSub').textContent = d.sub || '';
  $('destSheet').classList.remove('hidden');
}

// ------------------------------------------------------------------ search with on-screen keyboard
function buildKeyboard() {
  // letters, numbers and the characters addresses and names use: 1234 N. Main St., Apt #2 / A&W / O'Reilly
  // ⌫ top right, Enter where a keyboard has it: Enter shows the best match on the map, ready to Go
  const rows = ['1234567890', 'QWERTYUIOP', 'ASDFGHJKL', 'ZXCVBNM,.', "&-'#/"];
  const kbd = $('kbd'); kbd.innerHTML = '';
  rows.forEach((r, ri) => {
    const row = document.createElement('div'); row.className = 'krow';
    for (const ch of r) row.appendChild(key(ch, () => typeKey(ch), /[A-Z0-9]/.test(ch) ? '' : 'sym'));
    if (ri === 0) row.appendChild(key('⌫', () => typeKey('back'), 'wide'));
    if (ri === 2) row.appendChild(key(t('nav.enter') + ' ⏎', () => typeKey('enter'), 'wider enter'));
    if (ri === 4) { row.appendChild(key(t('nav.space'), () => typeKey(' '), 'wider')); row.appendChild(key(t('nav.clear'), () => typeKey('clear'), 'wide')); }
    kbd.appendChild(row);
  });
  function key(label, fn, cls = '') { const b = document.createElement('button'); b.textContent = label; b.className = cls; b.onpointerdown = (e) => { e.preventDefault(); fn(); }; return b; }
}
let query = '', searchTimer = null, lastResults = { q: null, res: [], near: null };
function typeKey(k) {
  if (k === 'enter') { enterSearch(); return; }
  if (k === 'back') query = query.slice(0, -1); else if (k === 'clear') query = ''; else query += k.toLowerCase();
  $('searchText').textContent = query;
  clearTimeout(searchTimer); searchTimer = setTimeout(runSearch, 280);
}
// a USB keyboard works too (bench testing): typing, Backspace, Enter, Escape
document.addEventListener('keydown', (e) => {
  if ($('searchPanel').classList.contains('hidden') || e.ctrlKey || e.altKey || e.metaKey) return;
  if (e.key === 'Enter') { e.preventDefault(); typeKey('enter'); }
  else if (e.key === 'Backspace') { e.preventDefault(); typeKey('back'); }
  else if (e.key === 'Escape') closeSheets();
  else if (e.key.length === 1 && /[\p{L}\p{N} ,.&'#/-]/u.test(e.key)) { e.preventDefault(); typeKey(e.key); }
});
// a contact's address: Home / Work / Contact, and a note when only the street was found on the map
const contactKind = (r) => [({ home: t('nav.home'), work: t('nav.work') })[r.label] || t('nav.k_contact'), r.found === 'street_only' ? t('nav.k_contact_street') : ''].filter(Boolean).join(' · ');
const kindName = (k) => ({ fuel: t('nav.gas_station'), address: t('nav.k_address'), address_approx: t('nav.k_address_approx'), street_only: t('nav.k_street_only'), street: t('nav.k_street'), area: t('nav.k_area') })[k] || k;
async function pickResult(r, near) {
  const dist = fmtDist(hav(near, [r.lon, r.lat]), state.units);
  if (state.assign) {                                // finding Home / Work / ... from the Places panel
    const label = state.assign; state.assign = null; closeSheets();
    if (await savePlace(label, { name: r.name, sub: r.detail || '', lnglat: [r.lon, r.lat] })) openFavorites();
    return;
  }
  closeSheets(); state.map.flyTo({ center: [r.lon, r.lat], zoom: 16, pitch: 0 }); state.follow = false;
  if (r.kind === 'fuel') { showFuel(r); return; }
  const sub = [r.kind === 'contact' ? contactKind(r) : r.kind === 'address' || r.kind === 'address_approx' || r.kind === 'street_only' ? kindName(r.kind) : '', r.detail, t('nav.away', { dist })].filter(Boolean).join(' · ');
  showDest({ name: r.name, sub, lnglat: [r.lon, r.lat] }); logEvent('search_pick', { kind: r.kind });
}
async function runSearch() {
  const list = $('results'); list.innerHTML = '';
  if (query.trim().length < 2) { lastResults = { q: query, res: [], near: null }; searchIdle(); return []; }
  const q = query, near = state.pos || state.map.getCenter().toArray();
  const res = await api(`/api/search?q=${encodeURIComponent(q)}&near=${near.join(',')}`).catch(() => []);
  if (q !== query) return null;                      // typed on meanwhile: a newer search is coming
  lastResults = { q, res, near };
  if (!res.length) { list.innerHTML = `<div class="item muted">${esc(t('nav.no_matches'))}</div>`; return res; }
  // nothing found: the search lists options instead (similar spellings, the city / ZIP typed)
  if (res[0].option) list.innerHTML = `<div class="item muted">${esc(t('nav.did_you_mean'))}</div>`;
  // name search near you (bin/hu_search.py): how far it had to look, or nothing within the search radius
  const radius = (mi) => fmtDist(mi * 1609.344, state.units);
  const wi = res.find(r => r.within), bey = res.find(r => r.beyond);
  if (bey) list.insertAdjacentHTML('beforeend', `<div class="item muted">${esc(t('nav.search_beyond', { dist: radius(bey.beyond) }))}</div>`);
  else if (wi) list.insertAdjacentHTML('beforeend', `<div class="item muted small">${esc(t('nav.search_within', { dist: radius(wi.within) }))}</div>`);
  for (const r of res) {
    const el = document.createElement('div'); el.className = 'item';
    const dist = fmtDist(hav(near, [r.lon, r.lat]), state.units);
    const sub = r.kind === 'fuel' ? fuelSub(r, [kindName('fuel'), r.detail]) : [r.kind === 'contact' ? contactKind(r) : kindName(r.kind), r.detail].filter(Boolean).join(' · ');
    el.innerHTML = `<div><div>${esc(r.name || r.brand || kindName(r.kind))}</div><div class="sub">${esc(sub)} · ${dist}</div></div>`;
    el.onclick = () => pickResult(r, near);
    list.appendChild(el);
  }
  return res;
}
// nothing typed yet: one tap to the gas stations (nearest, or along the route)
function searchIdle() {
  const list = $('results'); list.innerHTML = '';
  const el = document.createElement('div'); el.className = 'item fuel quick';
  el.innerHTML = `${fuelBadge()}<div class="grow"><div>${esc(t(state.route ? 'nav.gas_along' : 'nav.gas_nearby'))}</div></div>`;
  el.onclick = openFuel; list.appendChild(el);
}
// Enter: search right away and show the best match (an address first) on the map, with Go
async function enterSearch() {
  clearTimeout(searchTimer);
  if (query.trim().length < 2) return;
  const res = lastResults.q === query ? lastResults.res : await runSearch();
  if (!res) return;
  if (!res.length) { toast(t('nav.no_matches')); return; }
  if (res[0].option) { toast(t('nav.did_you_mean')); return; }   // options are listed: let the driver pick
  logEvent('search_enter', { n: res.length });
  pickResult(res[0], lastResults.near || state.pos || state.map.getCenter().toArray());
}
const esc = (s) => String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

// ------------------------------------------------------------------ Places (address book; bin/hu_places.py)
// Home / Work / Gym / School tiles, your saved places, places you go often (learned on the head unit
// from where you arrive and where the car was parked) and recent destinations.
const PLACE_LABELS = ['home', 'work', 'gym', 'school'];
const PLACE_ICONS = {
  home: '<svg viewBox="0 0 24 24"><path d="M3 11l9-7 9 7"/><path d="M5 10v10h14V10"/><path d="M10 20v-6h4v6"/></svg>',
  work: '<svg viewBox="0 0 24 24"><rect x="3" y="7" width="18" height="13" rx="2"/><path d="M9 7V5h6v2M3 13h18"/></svg>',
  gym: '<svg viewBox="0 0 24 24"><path d="M6 8v8M18 8v8M3 10v4M21 10v4M6 12h12"/></svg>',
  school: '<svg viewBox="0 0 24 24"><path d="M2 9l10-5 10 5-10 5z"/><path d="M6 11v5c3 2 9 2 12 0v-5"/></svg>',
  favorite: '<svg viewBox="0 0 24 24"><path d="M12 3l2.7 5.6 6.1.9-4.4 4.3 1 6.1L12 17l-5.4 2.9 1-6.1-4.4-4.3 6.1-.9z"/></svg>',
  here: '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="3"/><path d="M12 2v4M12 18v4M2 12h4M18 12h4"/></svg>',
  search: '<svg viewBox="0 0 24 24"><circle cx="10.5" cy="10.5" r="6.5"/><path d="M20 20l-4.6-4.6"/></svg>',
  book: '<svg viewBox="0 0 24 24"><path d="M5 3h12a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H5z"/><path d="M9 3v18"/><circle cx="14" cy="10" r="2"/><path d="M11.5 15.5c.6-1.4 1.5-2 2.5-2s1.9.6 2.5 2"/></svg>',
};
const labelName = (l) => ({ home: t('nav.home'), work: t('nav.work'), gym: t('nav.gym'), school: t('nav.school'), favorite: t('nav.favorite') })[l] || l;
let PLACES = { places: [], frequent: [], recent: [] };
const placesApi = (body) => api('/api/places', { json: body }).then(r => { if (r && r.places) PLACES = r; return r; });

// a small chooser over the map: resolves with the picked value, or null
function choose(title, options, wide = false) {
  return new Promise((resolve) => {
    $('chooseTitle').textContent = title;
    const box = $('chooseList'); box.innerHTML = ''; box.classList.toggle('wide', wide);
    const done = (v) => { $('chooser').classList.add('hidden'); resolve(v); };
    for (const o of options) {
      const b = document.createElement('button'); b.className = o.danger ? 'danger' : (o.primary ? 'primary' : '');
      b.innerHTML = (o.icon ? PLACE_ICONS[o.icon] || '' : '') + `<span>${esc(o.label)}</span>`;
      b.onclick = () => done(o.value); box.appendChild(b);
    }
    $('chooseClose').onclick = () => done(null);
    $('chooser').classList.remove('hidden');
  });
}
const saveAsOptions = () => [...PLACE_LABELS.map(l => ({ value: l, label: labelName(l), icon: l })), { value: 'favorite', label: t('nav.favorite'), icon: 'favorite' }];

async function savePlace(label, d) {
  const r = await placesApi({ op: 'save', label, name: label === 'favorite' ? d.name : (d.name || labelName(label)), lnglat: d.lnglat, sub: d.sub || '' });
  if (r?.ok) { toast(t('nav.saved_as', { label: label === 'favorite' ? t('nav.favorite') : labelName(label) })); logEvent('place_saved', { label }); }
  return r?.ok;
}
async function saveFavorite(d) {                      // the star on the destination sheet
  const label = await choose(t('nav.save_as'), saveAsOptions());
  if (label) await savePlace(label, d);
}
function goPlace(p) { closeSheets(); chooseRoute({ name: p.name, lnglat: p.lnglat }); }

// Home / Work / ...: set it to where the car is, or find it with search
async function setLabel(label, existing) {
  const opts = [{ value: 'here', label: t('nav.here_now'), icon: 'here' }, { value: 'search', label: t('nav.search_it'), icon: 'search' },
                { value: 'book', label: t('nav.from_book'), icon: 'book' }];
  if (existing) opts.push({ value: 'remove', label: t('common.remove'), danger: true });
  const how = await choose(existing ? labelName(label) : t('nav.set_place', { label: labelName(label) }), opts);
  if (how === 'here') {
    if (!state.pos) { toast(gpsWaiting()); return; }
    if (await savePlace(label, { name: labelName(label), lnglat: state.pos })) openFavorites();
  } else if (how === 'search') {
    state.assign = label; closeSheets(); buildKeyboard();
    $('searchPanel').classList.remove('hidden'); toast(t('nav.search_for', { label: labelName(label) }), 3500);
  } else if (how === 'book') {
    openBook(label);
  } else if (how === 'remove') {
    await placesApi({ op: 'remove', id: existing.id }); openFavorites();
  }
}

async function openFavorites() {
  const r = await api('/api/places').catch(() => null); if (r) PLACES = r;
  const dist = (ll) => state.pos ? fmtDist(hav(state.pos, ll), state.units) : '';
  // tiles
  const tiles = $('placeTiles'); tiles.innerHTML = '';
  for (const l of PLACE_LABELS) {
    const p = PLACES.places.find(x => x.label === l);
    const b = document.createElement('button'); b.className = 'tile' + (p ? '' : ' unset');
    b.innerHTML = `<span class="ti">${PLACE_ICONS[l]}${esc(labelName(l))}</span><span class="ts">${esc(p ? dist(p.lnglat) || p.name : t('nav.tap_to_set'))}</span>` +
      (p ? `<span class="edit" role="button" aria-label="${esc(t('nav.change'))}">⋯</span>` : '');
    b.onclick = (e) => { if (!p || e.target.classList.contains('edit')) setLabel(l, p); else goPlace(p); };
    tiles.appendChild(b);
  }
  // lists
  const list = $('favList'); list.innerHTML = '';
  const sect = (txt) => { const d = document.createElement('div'); d.className = 'item sect'; d.textContent = txt; list.appendChild(d); };
  const row = (title, sub, onGo, btnLabel, onBtn) => {
    const el = document.createElement('div'); el.className = 'item';
    el.innerHTML = `<div class="grow"><div>${esc(title)}</div><div class="sub">${esc(sub)}</div></div>` + (btnLabel ? `<button class="ghost">${esc(btnLabel)}</button>` : '');
    el.onclick = (e) => { if (e.target.tagName === 'BUTTON') { e.stopPropagation(); onBtn(); } else onGo(); };
    list.appendChild(el);
  };
  const saved = PLACES.places.filter(p => !PLACE_LABELS.includes(p.label) && p.label !== 'contact');
  const people = PLACES.places.filter(p => p.label === 'contact');     // starred in the Address book (at most 3)
  sect(t('nav.saved_places'));
  if (!saved.length) { const d = document.createElement('div'); d.className = 'item muted'; d.textContent = t('nav.places_empty'); list.appendChild(d); }
  for (const p of saved) row(p.name, [p.sub, dist(p.lnglat)].filter(Boolean).join(' · '), () => goPlace(p), t('common.remove'),
    async () => { await placesApi({ op: 'remove', id: p.id }); openFavorites(); });
  if (people.length) {
    sect(t('nav.fav_contacts'));
    for (const p of people) row(p.name, [({ home: t('nav.home'), work: t('nav.work') })[p.ctype] || '', p.sub, dist(p.lnglat)].filter(Boolean).join(' · '),
      () => goPlace(p), t('common.remove'), async () => { await placesApi({ op: 'remove', id: p.id }); openFavorites(); });
  }
  if (PLACES.frequent.length) {
    sect(t('nav.often'));
    for (const f of PLACES.frequent) row(f.name || t('nav.often_here'), [t('nav.visits', { n: f.visits }), dist(f.lnglat)].filter(Boolean).join(' · '),
      () => goPlace({ name: f.name || t('nav.often_here'), lnglat: f.lnglat }), t('nav.save_as'),
      async () => { const l = await choose(t('nav.save_as'), saveAsOptions()); if (l && await savePlace(l, { name: f.name || t('nav.often_here'), lnglat: f.lnglat })) openFavorites(); });
  }
  if (PLACES.recent.length) {
    sect(t('nav.recent'));
    for (const rc of PLACES.recent) row(rc.name, dist(rc.lnglat), () => goPlace(rc), '★',
      async () => { const l = await choose(t('nav.save_as'), saveAsOptions()); if (l && await savePlace(l, rc)) openFavorites(); });
  }
  $('favPanel').classList.remove('hidden');
}
// contacts coming in from the phone: a chip at the top of the map with a progress bar (and in the address book)
// diagnostics / track sessions waiting to upload (Settings > Developer > Uploads): a small count on Settings
function uploadBadge(n) {
  const b = document.querySelector('#rail [data-app-btn="settings"]'); if (!b) return;
  let d = b.querySelector('.railBadge');
  if (!n) { d?.remove(); return; }
  if (!d) { d = document.createElement('span'); d.className = 'railBadge'; b.appendChild(d); }
  d.textContent = n > 9 ? '9+' : String(n); d.title = t('nav.uploads_waiting', { n });
}
let chipTimer = null, chipDoneAt = null;
function showContactsChip(p) {
  const chip = $('contactsChip');
  if (!p) { chip.classList.add('hidden'); clearInterval(chipTimer); chipTimer = null; return; }
  const [text, frac] = contactsProgressText(p, t);
  chip.querySelector('.ctext').textContent = text;
  chip.querySelector('.cbar').style.width = Math.round((frac ?? 0) * 100) + '%';
  chip.classList.toggle('busy', frac == null); chip.classList.toggle('err', p.phase === 'error'); chip.classList.remove('hidden');
  if (!$('bookPanel').classList.contains('hidden')) $('bookFrom').innerHTML = `<span class="busy">${esc(text)}</span>`;
  if (!chipTimer) chipTimer = setInterval(async () => {          // quicker updates while it runs
    const st = await api('/api/status').catch(() => null); showContactsChip(st?.contactsSync);
    const c = st?.contactsSync;                                  // finished: refresh an open address book once
    if (c?.phase === 'done' && c.at !== chipDoneAt && !$('bookPanel').classList.contains('hidden')) { chipDoneAt = c.at; openBook(state.bookAssign); }
  }, 1500);
}
// ------------------------------------------------------------------ address book (the phone's contacts)
// Everyone with an address from the phone (Settings > Maps > Phone contacts), A to Z: scroll, or tap a
// letter on the side. A person with one address on the map goes straight to it (Go / save); with more,
// pick Home / Work / ... Opened from "Set Home" etc., the picked address becomes that place.
const BOOK_ICON = '<svg viewBox="0 0 24 24"><path d="M5 3h12a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H5z"/><path d="M9 3v18"/><circle cx="14" cy="10" r="2"/><path d="M11.5 15.5c.6-1.4 1.5-2 2.5-2s1.9.6 2.5 2"/></svg>';
const BACK_ICON = '<svg viewBox="0 0 24 24"><path d="M15 5l-7 7 7 7"/></svg>';
const addrLabel = (l) => ({ home: t('nav.home'), work: t('nav.work') })[l] || t('nav.k_contact');
async function openBook(assign = null) {
  if (focusBlocked('book')) return;
  state.bookAssign = assign;
  const [r, pl] = await Promise.all([api('/api/contacts/book').catch(() => null), api('/api/places').catch(() => null)]);
  if (pl) PLACES = pl;
  const book = r || { phones: [], contacts: [] };
  return renderBook(book, assign);
}
// the star on each person: up to 3 starred contacts show in Places (and follow the phone's address)
const favOf = (name) => PLACES.places.find(p => p.label === 'contact' && p.name.toLowerCase() === name.toLowerCase());
function paintStar(b, on) { b.classList.toggle('on', on); b.setAttribute('aria-pressed', on ? 'true' : 'false'); }
async function toggleFav(c, btn) {
  const fav = favOf(c.name);
  if (fav) {
    await placesApi({ op: 'remove', id: fav.id }); paintStar(btn, false);
    toast(t('nav.fav_removed', { name: c.name })); logEvent('fav_contact', { on: false }); return;
  }
  if (PLACES.places.filter(p => p.label === 'contact').length >= 3) { toast(t('nav.fav_limit'), 4500); return; }
  const onMap = c.addresses.filter(a => a.lon != null);
  if (!onMap.length) { toast(t('nav.not_on_map_long'), 4000); return; }
  let a = onMap[0];
  if (onMap.length > 1) {
    const i = await choose(t('nav.fav_which', { name: c.name }), onMap.map((x, n) => ({ value: n, label: `${addrLabel(x.label)}: ${x.text}`, icon: x.label === 'home' || x.label === 'work' ? x.label : 'favorite' })), true);
    if (i === null) return; a = onMap[i];
  }
  const r = await placesApi({ op: 'fav_contact', name: c.name, ctype: a.label, sub: a.text, lnglat: [a.lon, a.lat], src: c.src, phone: c.phone });
  if (r?.ok) { paintStar(btn, true); toast(t('nav.fav_added', { name: c.name })); logEvent('fav_contact', { on: true }); }
  else if (r?.error === 'limit') toast(t('nav.fav_limit'), 4500);
}
function renderBook(r, assign) {
  const list = $('bookList'), idx = $('bookIndex'); list.innerHTML = ''; idx.innerHTML = '';
  $('bookFrom').textContent = r.phones.length ? t('nav.book_from', { phone: r.phones.join(', ') }) : '';
  if (!r.contacts.length) list.innerHTML = `<div class="item muted">${esc(t('nav.book_empty'))}</div>`;
  const first = {}, letterOf = (n) => { const c = (n[0] || '#').toLocaleUpperCase(); return /\p{L}/u.test(c) ? c : '#'; };
  for (const c of r.contacts) {
    const L = letterOf(c.name);
    if (!first[L]) {
      const h = document.createElement('div'); h.className = 'item sect'; h.textContent = L; list.appendChild(h); first[L] = h;
    }
    const onMap = c.addresses.filter(a => a.lon != null);
    const el = document.createElement('div'); el.className = 'item' + (onMap.length ? '' : ' off');
    const sub = onMap.length === 1 ? [addrLabel(onMap[0].label), onMap[0].text].join(' · ')
      : onMap.length ? onMap.map(a => addrLabel(a.label)).join(' · ') : [c.addresses[0].text, t('nav.not_on_map')].join(' · ');
    el.innerHTML = `<div class="grow"><div>${esc(c.name)}</div><div class="sub">${esc(sub)}</div></div>` + (onMap.length > 1 ? `<span class="n">${onMap.length} ›</span>` : '') +
      (onMap.length && !assign ? `<button class="ghost favStar" aria-label="${esc(t('nav.fav_star'))}">${icons.star}</button>` : '');
    const star = el.querySelector('.favStar');
    if (star) { paintStar(star, !!favOf(c.name)); star.onclick = (e) => { e.stopPropagation(); toggleFav(c, star); }; }
    el.onclick = () => pickContact(c);
    list.appendChild(el);
  }
  // letter groups on the side, big enough to hit while parked: ABC DEF ... (other alphabets and # at the end)
  const groups = ['ABC', 'DEF', 'GHI', 'JKL', 'MNO', 'PQRS', 'TUV', 'WXYZ'];
  const other = Object.keys(first).filter(l => !/^[A-Z]$/.test(l) && l !== '#').sort();
  if (other.length) groups.push(other.join('')); groups.push('#');
  if (r.contacts.length > 12) for (const g of groups) {
    const target = [...g].map(L => first[L]).find(Boolean);
    const b = document.createElement('button'); b.textContent = g.length > 4 ? g.slice(0, 2) + '…' : g; b.disabled = !target;
    b.onclick = () => target?.scrollIntoView({ block: 'start' }); idx.appendChild(b);
  }
  $('favPanel').classList.add('hidden'); $('bookPanel').classList.remove('hidden');
  logEvent('book_open', { n: r.contacts.length, assign: !!assign });
}
async function pickContact(c) {
  const onMap = c.addresses.filter(a => a.lon != null);
  if (!onMap.length) { toast(t('nav.not_on_map_long'), 4000); return; }
  let a = onMap[0];
  if (onMap.length > 1) {
    const i = await choose(c.name, onMap.map((x, n) => ({ value: n, label: `${addrLabel(x.label)}: ${x.text}`, icon: x.label === 'home' || x.label === 'work' ? x.label : 'favorite' })), true);
    if (i === null) return; a = onMap[i];
  }
  const d = { name: c.name, sub: [addrLabel(a.label), a.found === 'street_only' ? t('nav.k_contact_street') : '', a.text].filter(Boolean).join(' · '), lnglat: [a.lon, a.lat] };
  logEvent('book_pick', { assign: !!state.bookAssign });
  if (state.bookAssign) {                            // setting Home / Work / ... from the address book
    const label = state.bookAssign; state.bookAssign = null; closeSheets();
    if (await savePlace(label, { name: label === 'favorite' ? c.name : labelName(label), sub: d.sub, lnglat: d.lnglat })) openFavorites();
    return;
  }
  closeSheets(); state.map.flyTo({ center: d.lnglat, zoom: 16, pitch: 0 }); state.follow = false;
  showDest(d);
}
async function clearHistory() {
  const ok = await choose(t('nav.clear_history_q'), [{ value: 'yes', label: t('nav.clear_history'), danger: true }, { value: null, label: t('common.cancel') }]);
  if (!ok) return;
  await placesApi({ op: 'clear_history' }); toast(t('nav.history_cleared')); openFavorites();
}

// ------------------------------------------------------------------ skin picker
async function openThemes() {
  const themes = await loadThemes(); const box = $('themeCards'); box.innerHTML = '';
  for (const t of themes) {
    const c = document.createElement('div'); c.className = 'tcard' + (t.id === state.theme.id ? ' on' : '');
    c.innerHTML = `<img src="../theme/previews/${t.id}.png" alt=""><div class="tname" style="font-family:'${t.font}'">${esc(t.name)}</div><div class="tsub">${esc(t.inspiredBy)}</div>`;
    c.onclick = async () => { logEvent('skin_pick', { theme: t.id }); await setTheme(t.id); closeSheets(); };
    box.appendChild(c);
  }
  $('themePanel').classList.remove('hidden');
}
function closeSheets() { document.querySelectorAll('.sheet, #chooser').forEach(s => s.classList.add('hidden')); }

// ------------------------------------------------------------------ apps from the map screen (left rail)
// iPod & USB, AM/FM Radio and Head Unit Settings open in a layer over the map; the map (and any route)
// keeps running underneath. Music and radio stay loaded once opened (playback runs on the head unit
// either way); Settings starts fresh each time and its Back to map button closes it.
const APPS = { music: '../music/index.html', radio: '../radio/index.html', settings: '../theme/index.html?embedded=1' };
const SOUND_ICON = '<svg class="icon" viewBox="0 0 24 24"><path d="M4 9h4l5-4v14l-5-4H4z"/><path d="M16.5 8.5a5 5 0 0 1 0 7M19 6a8.5 8.5 0 0 1 0 12"/></svg>';   // speaker
const MIX = [   // the mixer's channels (bin/hu-bridge.py mixer_api)
  { k: 'master', lbl: 'nav.mix_master', ico: SOUND_ICON },
  { k: 'music', lbl: 'nav.mix_music', ico: '<svg class="icon" viewBox="0 0 24 24"><path d="M9 18V5l11-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="17" cy="16" r="3"/></svg>' },
  { k: 'narrator', lbl: 'nav.mix_narrator', ico: '<svg class="icon" viewBox="0 0 24 24"><path d="M12 3l7 7-7 11-7-11z"/><circle cx="12" cy="10" r="2.5"/></svg>' },
  { k: 'calls', lbl: 'nav.mix_calls', ico: '<svg class="icon" viewBox="0 0 24 24"><path d="M6.6 10.8a15 15 0 0 0 6.6 6.6l2.2-2.2c.3-.3.7-.4 1-.2 1.1.4 2.3.6 3.6.6.6 0 1 .4 1 1V20c0 .6-.4 1-1 1A17 17 0 0 1 3 4c0-.6.4-1 1-1h3.5c.6 0 1 .4 1 1 0 1.3.2 2.5.6 3.6.1.3 0 .7-.2 1z"/></svg>' },
];
const RAIL_ICONS = {
  map: '<svg class="icon" viewBox="0 0 24 24"><path d="M3 6.5l6-2.5 6 2.5 6-2.5v13.5l-6 2.5-6-2.5-6 2.5z"/><path d="M9 4v13.5M15 6.5V20"/></svg>',
  music: '<svg class="icon" viewBox="0 0 24 24"><path d="M9 18V5l11-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="17" cy="16" r="3"/></svg>',
  radio: '<svg class="icon" viewBox="0 0 24 24"><rect x="3" y="8" width="18" height="12" rx="2"/><path d="M7 8l10-5"/><circle cx="15.5" cy="14" r="3"/><path d="M6.5 12h4M6.5 15h4M6.5 18h4"/></svg>',
  settings: icons.gear,
};
let currentApp = 'map', settingsLang = null;
function railOn(id) { document.querySelectorAll('[data-app-btn]').forEach(b => b.classList.toggle('on', b.dataset.appBtn === id)); }
function openApp(id, query = '') {
  if (id === 'map') { showMap(); return; }
  closeSheets();
  const layer = $('appLayer');
  let f = layer.querySelector(`iframe[data-app="${id}"]`);
  if (id === 'settings' && f) { f.remove(); f = null; }               // Settings: fresh every time
  if (!f) {
    f = document.createElement('iframe'); f.dataset.app = id; f.title = id; f.src = APPS[id] + query;
    layer.appendChild(f);
  }
  if (id === 'settings') settingsLang = state.settings?.language;
  layer.querySelectorAll('iframe').forEach(x => { x.hidden = x !== f; });
  layer.classList.remove('hidden'); currentApp = id; railOn(id);
  logEvent('app_open', { app: id, from: 'map' });
}
async function showMap() {
  const wasSettings = currentApp === 'settings';
  $('appLayer').classList.add('hidden'); currentApp = 'map'; railOn('map');
  const sf = $('appLayer').querySelector('iframe[data-app="settings"]'); if (sf) sf.remove();
  state.map?.resize();
  if (state.pos && state.follow) camera();          // catch up with where the car went meanwhile
  if (!wasSettings) return;
  const s = await getSettings().catch(() => null); if (!s) return;     // pick up what changed in Settings
  if (s.language !== settingsLang) { location.reload(); return; }      // new language: redraw everything
  state.settings = s; state.units = s.units || 'imperial';
  if ((s.mapView || 'bird') !== state.view) applyView(s.mapView);
  $('speedUnit').textContent = state.units === 'imperial' ? 'mph' : 'km/h';
  if (s.theme && s.theme !== state.theme?.id) await setTheme(s.theme, false); else applyNight();
  gmShow();                                              // (G-force meter switched in Settings > Driving: at once)
  if (!focusAllowed()) setFocus(false);                  // (Focus mode turned off in Settings: everything back now)
  if (state.route) guide();
}
function setupRail() {
  document.querySelectorAll('[data-app-btn]').forEach(b => {
    b.querySelector('.ico').innerHTML = RAIL_ICONS[b.dataset.appBtn];
    b.onclick = () => openApp(b.dataset.appBtn);
  });
  $('btRail').querySelector('.ico').innerHTML = SOUND_ICON; $('btRail').onclick = openBtQuick;
  setupMixer();
  $('btQuickMore').onclick = () => openApp('settings', '&page=sound');
}
const openSettings = () => openApp('settings');

// Sound from the rail (over the map or any app): the mixer - Master (the head unit's volume, the same as
// Hudiy's volume buttons), Music, Narrator (the map's and CarPlay's spoken directions), Calls - and the
// Bluetooth headphones / speakers connected before, each one tap to connect or disconnect, and who hears
// the directions. New ones: Settings > Sound.
const mix = { v: {}, dragging: null, sendAt: 0, timer: null };
function setupMixer() {
  $('mixer').innerHTML = MIX.map(c => `<div class="ch ${c.k}" data-k="${c.k}"><span class="chIco">${c.ico}</span><span class="val"></span>
    <div class="fader" role="slider" aria-label="${esc(t(c.lbl))}" aria-valuemin="0" aria-valuemax="100"><div class="fill"></div><div class="knob"></div></div>
    <span class="lbl">${esc(t(c.lbl))}</span></div>`).join('');
  $('mixer').querySelectorAll('.ch').forEach(ch => {
    const k = ch.dataset.k, f = ch.querySelector('.fader');
    const at = (e) => { const r = f.getBoundingClientRect(); return Math.round(Math.max(0, Math.min(1, (r.bottom - e.clientY) / r.height)) * 100); };
    f.onpointerdown = (e) => { f.setPointerCapture(e.pointerId); mix.dragging = k; mixSet(k, at(e)); };
    f.onpointermove = (e) => { if (mix.dragging === k) mixSet(k, at(e)); };
    f.onpointerup = f.onpointercancel = (e) => { if (mix.dragging !== k) return; mix.dragging = null; mixSet(k, at(e), true); };
  });
}
function mixPaint(k) {
  const ch = $('mixer').querySelector(`.ch[data-k="${k}"]`); if (!ch) return;
  const v = mix.v[k]; ch.classList.toggle('off', v == null);
  ch.querySelector('.val').textContent = v == null ? '–' : `${v}`;
  ch.querySelector('.fill').style.height = `${v ?? 0}%`; ch.querySelector('.knob').style.bottom = `${v ?? 0}%`;
  ch.querySelector('.fader').setAttribute('aria-valuenow', v ?? 0);
}
function mixSet(k, v, final = false) {                // the fader moves at once; the head unit hears it ~8 times a second
  mix.v[k] = v; mixPaint(k);
  const send = () => { mix.sendAt = performance.now(); api('/api/mixer', { json: { key: k, value: mix.v[k], final } }).catch(() => {}); };
  clearTimeout(mix.timer);
  if (final || performance.now() - mix.sendAt > 120) send(); else mix.timer = setTimeout(send, 120);
  if (final) logEvent('mixer', { k, v });
}
async function mixerPaint() {
  if (mix.dragging) return;
  const r = await api('/api/mixer').catch(() => null); if (!r || mix.dragging) return;
  for (const c of MIX) { mix.v[c.k] = r[c.k] ?? null; mixPaint(c.k); }
}
let btQuickTimer = null;
function openBtQuick() {
  const p = $('btQuick');
  if (!p.classList.contains('hidden')) { closeSheets(); return; }
  closeSheets(); p.classList.remove('hidden'); $('btRail').classList.add('on'); btQuickPaint(); mixerPaint();
  clearInterval(btQuickTimer);
  btQuickTimer = setInterval(() => { if (p.classList.contains('hidden')) { clearInterval(btQuickTimer); $('btRail').classList.remove('on'); } else { btQuickPaint(); mixerPaint(); } }, 1500);
}
async function btQuickPaint() {
  const r = await api('/api/bt-speaker').catch(() => null); if (!r) return;
  const busy = r.busy, steps = { looking: 'set.bt_looking', pairing: 'set.bt_pairing', disconnecting: 'set.bt_disconnecting', forgetting: 'set.bt_disconnecting', restarting: 'nav.bt_restarting' };
  $('btQuickInfo').textContent = r.available === false ? t('set.bt_no_bt')
    : busy && busy !== 'finding' ? t(steps[busy] || 'set.bt_connecting', { name: r.name || '' })
    : r.error ? t('set.bt_failed', { name: r.name || '?', error: t({ pair: 'set.bt_err_pair', answer: 'set.bt_err_answer', gone: 'set.bt_err_gone', bt_off: 'set.bt_err_bt_off', permission: 'set.bt_err_permission', sound: 'set.bt_err_sound', busy_other: 'set.bt_err_busy_other' }[r.error] || 'set.bt_err_other') })
    : (r.playing || []).length ? t('set.bt_playing', { name: r.playing.join(', ') }) : t('set.bt_not_connected');
  const dirBtn = (v, on) => `<button class="ghost dir${on ? ' on' : ''}" data-dir="${esc(v)}">${esc(t('nav.bt_directions'))}</button>`;
  // your phone first: its Bluetooth (calls, contacts) rebuilt with one tap when it dropped
  const rows = (r.phones || []).map(ph => `<div class="btq phone"><div class="btn"><b>${esc(ph.name)}</b><div class="sub">${esc(t(ph.connected ? 'nav.phone_on' : 'nav.phone_off'))}</div></div>
      <button class="${ph.connected ? 'ghost' : 'primary'}" data-bt="phone" data-a="${esc(ph.address)}">${esc(t('nav.phone_reconnect'))}</button></div>`);
  rows.push(`<div class="btq"><div class="btn"><b>${esc(t('set.bt_driver_car'))}</b><div class="sub">${esc(t('nav.bt_car_sub'))}</div></div>${dirBtn('car', r.driver === 'car' || !r.driver)}</div>`);
  for (const d of r.yours || []) {
    rows.push(`<div class="btq"><div class="btn"><b>${esc(d.name)}</b><div class="sub">${esc(t(d.connected ? (r.driver === d.address ? 'set.bt_state_driver' : 'set.bt_state_on') : 'set.bt_state_off'))}</div></div>
      ${dirBtn(d.address, r.driver === d.address)}
      <button class="${d.connected ? 'ghost' : 'primary'}" data-bt="${d.connected ? 'disconnect' : 'connect'}" data-a="${esc(d.address)}">${esc(t(d.connected ? 'set.bt_disconnect' : 'set.bt_connect'))}</button></div>`);
  }
  if (!(r.yours || []).length) rows.push(`<p class="muted">${esc(t('set.bt_yours_none'))}</p>`);
  const list = $('btQuickList'); list.innerHTML = rows.join('');
  list.querySelectorAll('[data-bt]').forEach(b => { b.disabled = !!busy; b.onclick = async () => {
    const x = await api('/api/bt-speaker', { json: { op: b.dataset.bt, address: b.dataset.a } }).catch(() => null);
    if (x && !x.ok && x.error === 'busy') toast(t('set.bt_busy'));
    logEvent('bt_quick', { op: b.dataset.bt }); setTimeout(btQuickPaint, 300);
  }; });
  list.querySelectorAll('[data-dir]').forEach(b => b.onclick = async () => {
    state.settings = await saveSettings({ btDriver: b.dataset.dir }).catch(() => state.settings);
    logEvent('bt_quick', { op: 'directions', to: b.dataset.dir === 'car' ? 'car' : 'bt' }); btQuickPaint();
  });
}
const PALETTE_ICON = '<svg class="icon" viewBox="0 0 24 24"><path d="M12 3a9 9 0 1 0 0 18c1.2 0 1.8-.8 1.8-1.7 0-1.2-1-1.5-1-2.6 0-.9.7-1.5 1.7-1.5H17a4 4 0 0 0 4-4C21 6.6 17 3 12 3z"/><circle cx="7.5" cy="11" r="1.2"/><circle cx="10" cy="7" r="1.2"/><circle cx="14.5" cy="7" r="1.2"/></svg>';   // map skin (the gear is Settings)
window.addEventListener('message', (e) => {
  if (e.origin !== location.origin) return;
  if (e.data?.type === 'hu-close-settings') showMap();
  if (e.data?.type === 'hu-track-start') {                                // (Settings > Track mode)
    const modes = ['circuit', 'autocross', 'rallycross', 'stage', 'tsd'];
    showMap(); track?.start(modes.includes(e.data.mode) ? e.data.mode : 'circuit', null, 'settings');
  }
});
document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && currentApp !== 'map') showMap(); });

// ------------------------------------------------------------------ boot
// ------------------------------------------------------------------ from the phone (CarPlay / Android Auto via Hudiy)
// Its next turn while Apple Maps / Google Maps / Waze guides on the phone, now playing, calls; the phone
// button brings CarPlay to the front. The phone speaks its own directions, so nothing is spoken here.
const PHONE_TURN = { turn: 10, slight_turn: 9, sharp_turn: 11, u_turn: 12, straight: 8, name_change: 8, depart: 1,
  destination: 4, roundabout_enter: 26, roundabout: 26, roundabout_exit: 27, merge: 25, on_ramp: 17, off_ramp: 20, fork: 23 };
const LEFT_OF = { 10: 15, 9: 16, 11: 14, 12: 13, 17: 19, 20: 21, 23: 24 };
function phoneArrow(n) {
  let type = PHONE_TURN[n.type] ?? 8;
  if (n.side === 'left' && LEFT_OF[type]) type = LEFT_OF[type];
  return manIcon({ type });
}
const PHONE_ICON = '<svg class="icon" viewBox="0 0 24 24"><rect x="7" y="2.5" width="10" height="19" rx="2.2"/><path d="M10.5 18.5h3"/></svg>';
const phoneSeen = { navV: -1, coverV: -1, src: null };
async function phoneTick() {
  const p = await api('/api/phone').catch(() => null);
  if (!p || p.error) return;
  const srcName = p.source === 'android_auto' ? 'Android Auto' : 'CarPlay';
  // phone button
  const btn = $('phoneBtn'); btn.classList.toggle('hidden', !p.connected); document.body.classList.toggle('phonebtn', !!p.connected);
  if (phoneSeen.src !== srcName) { btn.setAttribute('aria-label', srcName); phoneSeen.src = srcName; }
  // next turn
  const n = p.nav || {}, showTurn = n.active && (n.text || n.distance);
  $('phoneTurn').classList.toggle('hidden', !showTurn);
  if (showTurn) {
    if (n.v !== phoneSeen.navV) {
      phoneSeen.navV = n.v;
      $('ptIcon').innerHTML = n.has_icon ? `<img src="/api/phone/icon?v=${n.v}" alt="">` : phoneArrow(n);
      $('ptText').textContent = n.text || '';
      $('ptSrc').textContent = (n.source === 'android_auto' ? 'Android Auto' : 'CarPlay');
      logEvent('phone_turn', { type: n.type, src: n.source });
    }
    $('ptDist').textContent = n.distance || '';
  }
  callBubble(p.call || {});
  // now playing from the phone
  const m = p.media || {}, showMusic = (m.source === 'carplay' || m.source === 'android_auto') && (m.title || m.artist);
  $('nowPlaying').classList.toggle('hidden', !showMusic); document.body.classList.toggle('np', !!showMusic);
  if (showMusic) {
    $('npTitle').textContent = m.title || ''; $('npArtist').textContent = [m.artist, m.album].filter(Boolean).join(' · ');
    if (m.v !== phoneSeen.coverV) {
      phoneSeen.coverV = m.v; const img = $('npCover');
      if (m.has_cover) { img.src = `/api/phone/cover?v=${m.v}`; img.hidden = false; } else img.hidden = true;
    }
    $('npPlay').innerHTML = m.playing ? icons.pause : icons.play;
  }
}
// A call: the caller's name in a bubble at the bottom right (bin/hu_phone.py puts the map back in front of
// Hudiy's full call screen). Ringing: Answer and End beside it; talking: End and the call's length; calling
// out: End. Tapping the bubble opens Hudiy's call screen (keypad, mute).
const CALL_ICON = '<svg viewBox="0 0 24 24"><path d="M6.6 10.8a15.1 15.1 0 0 0 6.6 6.6l2.2-2.2c.3-.3.7-.4 1-.2 1.1.4 2.3.6 3.6.6.6 0 1 .4 1 1V20c0 .6-.4 1-1 1A17 17 0 0 1 3 4c0-.6.4-1 1-1h3.5c.6 0 1 .4 1 1 0 1.3.2 2.5.6 3.6.1.3 0 .7-.2 1z"/></svg>';
const callSeen = { state: null, name: null, base: 0, at: 0 };
function callBubble(c) {
  const box = $('callBubble'); box.classList.toggle('hidden', !c.state); document.body.classList.toggle('incall', !!c.state);
  box.classList.toggle('emergency', !!c.emergency);     // (track mode shows only an emergency contact's call)
  if (!c.state) { if (callSeen.state) logEvent('call_bubble_end', {}); callSeen.state = null; return; }
  const who = c.name || phoneNumber(c.number);       // (bin/hu_contacts.py caller: the phone's own contacts, by exact number)
  if (who !== callSeen.name) {
    callSeen.name = who; $('cbName').textContent = who; $('cbName').classList.toggle('long', who.length > 16);
    $('cbCircle').setAttribute('aria-label', t(c.state === 'incoming' ? 'nav.call_incoming' : c.state === 'ringing' ? 'nav.call_ringing' : 'nav.call_active', { name: who }));
  }
  if (c.state !== callSeen.state) { callSeen.state = c.state; logEvent('call_bubble', { state: c.state }); }
  callSeen.base = c.secs || 0; callSeen.at = performance.now();
  box.classList.toggle('ring', c.state === 'incoming');
  $('cbAnswer').classList.toggle('hidden', c.state !== 'incoming');
  callClock();
}
function callClock() {                                // the call's length, between the once-a-second updates too
  if (!callSeen.state) return;
  const s = callSeen.base + Math.floor((performance.now() - callSeen.at) / 1000);
  $('cbState').textContent = callSeen.state === 'active' ? `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`
    : t(callSeen.state === 'incoming' ? 'nav.call_bubble_incoming' : 'nav.call_bubble_calling');
}
async function callAct(what) {
  const r = await api('/api/phone/' + what, { json: {} }).catch(() => null);
  if (!r?.ok) toast(t('nav.call_failed'), 3000);
  phoneTick();
}
// a caller no contact has: the number, written the usual way ((936) 555-0142)
function phoneNumber(n) {
  const d = (n || '').replace(/\D/g, ''), us = d.length === 11 && d[0] === '1' ? d.slice(1) : d;
  return us.length === 10 && !/^\+(?!1)/.test(n || '') ? `(${us.slice(0, 3)}) ${us.slice(3, 6)}-${us.slice(6)}` : (n || '');
}
function setupPhone() {
  $('phoneBtn').innerHTML = PHONE_ICON; $('npPrev').innerHTML = icons.prev; $('npNext').innerHTML = icons.next; $('npPlay').innerHTML = icons.play;
  $('phoneBtn').onclick = () => api('/api/phone/show', { json: {} }).catch(() => {});
  $('cbAnswer').innerHTML = CALL_ICON; $('cbEnd').innerHTML = CALL_ICON;
  $('cbAnswer').onclick = () => callAct('answer'); $('cbEnd').onclick = () => callAct('end'); $('cbCircle').onclick = () => { if (!focusBlocked('call_screen')) callAct('open'); };
  $('nowPlaying').querySelector('.npText').onclick = () => api('/api/phone/show', { json: {} }).catch(() => {});
  $('npPlay').onclick = () => api('/api/phone/toggle', { json: {} }).then(phoneTick).catch(() => {});
  $('npPrev').onclick = () => api('/api/phone/previous', { json: {} }).catch(() => {});
  $('npNext').onclick = () => api('/api/phone/next', { json: {} }).catch(() => {});
  if (!PREVIEW) { phoneTick(); setInterval(() => { if (currentApp === 'map') phoneTick(); }, 1000); }
}

const bootMark = (mark) => { if (!PREVIEW && !SIM) api('/api/boot', { json: { mark } }).catch(() => {}); };   // start-up timeline
async function main() {
  bootMark('page');
  // settings, skins and screen text are asked for together (not one after the other)
  const [settings, themes] = await Promise.all([
    getSettings().catch(() => ({ theme: 'neon-overdrive', units: 'imperial', voice: false })), loadThemes(), initI18n(null, false)]);
  state.settings = settings;
  state.units = state.settings.units || 'imperial';
  applyView(state.settings.mapView);
  await initI18n(state.settings.language);
  $('speedUnit').textContent = state.units === 'imperial' ? 'mph' : 'km/h';
  const startTheme = params.get('theme') || state.settings.theme;
  state.theme = themes.find(t => t.id === startTheme) || themes[0];
  await applyUiTheme(state.theme.id);
  const center = params.get('center')?.split(',').map(Number) || state.settings.lastPos || [-99.0, 31.0];
  const t0 = performance.now();
  state.map = new maplibregl.Map({
    container: 'map', style: `/apps/styles/${state.theme.id}.json`, center, zoom: +(params.get('zoom') || (state.settings.lastPos ? 15 : 5.5)),
    bearing: +(params.get('bearing') || 0), pitch: +(params.get('pitch') || (!PREVIEW && state.view === 'chase' ? CHASE_PITCH : 0)), maxPitch: 60, attributionControl: { compact: true },
    fadeDuration: 0, pixelRatio: 1, renderWorldCopies: false, canvasContextAttributes: { antialias: false, preserveDrawingBuffer: PREVIEW },
  });
  window.huMap = state.map;
  state.map.on('load', async () => {
    bootMark('drawn');
    state.sprite = state.map.getStyle().sprite;      // (the icons a skin change starts from: morphTo)
    // "everything is loaded": asked for right here - the map can go idle while the requests below are still
    // out, and an 'idle' that already happened is never reported again (then no greeting, no start-up time)
    const settled = Promise.race([new Promise(r => state.map.once('idle', r)), new Promise(r => setTimeout(r, 10000))]);
    logEvent('map_load', { ms: Math.round(performance.now() - t0), theme: state.theme.id });
    addFuelLayer(); addCamLayer(); addChoiceLayers(); addRouteLayers(); resetMarkers(); refreshFuel();
    if (!PREVIEW) requestAnimationFrame(frame);       // the arrow and camera, every frame
    const st = await api('/api/status').catch(() => null);
    if (st && !st.maps.basemap) $('nomaps').classList.remove('hidden');
    state.night = !!st?.night; state.mapShade = !!st?.mapShade; applyNight(); uploadBadge(st?.uploads);
    if (params.get('route')) {
      const [a, b] = params.get('route').split(';').map(s => s.split(',').map(Number));
      state.pos = a;
      if (params.has('choose')) await chooseRoute({ name: params.get('name') || 'Preview', lnglat: b });   // bench: the route choices
      else await routeTo({ name: 'Preview', lnglat: b }, PREVIEW ? 'preview' : 'new');
      if (PREVIEW) { state.follow = false; const k = +(params.get('progress') || 0.3); const { p, i } = pointAlong(state.route.shape, state.route.cum, state.route.cum.at(-1) * k);
        state.pos = p; state.heading = bearing(state.route.shape[i], state.route.shape[i + 1]); state.progress = i; guide(); refreshRoute(); resetMarkers();
        state.map.jumpTo({ center: p, bearing: state.heading, pitch: 55, zoom: +(params.get('zoom') || 16), padding: { left: 340, top: 60, right: 80, bottom: 0 } }); }
    } else if (!PREVIEW && !SIM) resumeRoute();        // a route that was going when the power went off
    settled.then(() => {
      document.body.dataset.ready = '1';
      if (!PREVIEW && !SIM) say('', 'greet');
      bootMark('map');
    });
  });
  state.map.on('error', (e) => logEvent('map_error', { msg: String(e.error?.message || e.error).slice(0, 160) }));
  // frame-rate sampling, so test drives show whether the Pi keeps up with a given skin
  let frames = 0; state.map.on('render', () => frames++);
  setInterval(() => { if (frames) logEvent('fps', { fps: Math.round(frames / 30), theme: state.theme.id, nav: !!state.route, view: state.view }); frames = 0; }, 30000);
  setInterval(() => {
    if (state.pos && !SIM) saveSettings({ lastPos: state.pos }).catch(() => {});
    if (state.route && state.dest) rememberRoute();      // (still on the way: the kept route stays fresh)
  }, 120000);
  setInterval(async () => {
    const st = await api('/api/status').catch(() => null); if (!st) return;
    state.night = !!st.night; state.mapShade = !!st.mapShade; applyNight();
    state.audioLead = +(st.audio?.lead || 0);          // Bluetooth headphones: their sound comes this much later
    showContactsChip(st.contactsSync); uploadBadge(st.uploads);
    if (st.theme && st.theme !== state.theme?.id && !PREVIEW && !params.get('theme')) setTheme(st.theme, false);   // day/night skins: sunrise/sunset
  }, 10000);

  $('searchBtn').innerHTML = icons.search; $('favBtn').innerHTML = icons.star; $('centerBtn').innerHTML = icons.center; $('themeBtn').innerHTML = PALETTE_ICON;
  $('destFav').innerHTML = icons.star; document.querySelectorAll('.closeBtn').forEach(b => { b.innerHTML = icons.close; b.onclick = closeSheets; });
  $('searchBtn').onclick = () => { buildKeyboard(); $('searchPanel').classList.remove('hidden'); };   // (always: focus mode doesn't lock search)
  $('favBtn').onclick = openFavorites;
  $('clearHist').onclick = clearHistory;
  $('bookBtn').insertAdjacentHTML('afterbegin', BOOK_ICON); $('bookBtn').onclick = () => openBook();
  $('fuelBtn').insertAdjacentHTML('afterbegin', FUEL_ICON); $('fuelBtn').onclick = openFuel;
  $('searchBtn').addEventListener('click', () => { if (query.trim().length < 2) searchIdle(); });
  $('bookBack').innerHTML = BACK_ICON; $('bookBack').onclick = () => { state.bookAssign = null; $('bookPanel').classList.add('hidden'); openFavorites(); };
  $('themeBtn').onclick = openThemes;                 // (skins and Settings: changeable while driving too)
  $('moreSettings').onclick = openSettings;
  $('viewBtn').onclick = toggleView;
  $('centerBtn').onclick = () => { state.follow = true; if (state.pos) camera(); else toast(gpsWaiting()); };
  $('endBtn').onclick = () => endRoute(false);
  $('micBtn').innerHTML = MIC_ICON; $('micBtn').onclick = micTap; $('undoBtn').onclick = voiceUndo;
  if (!PREVIEW && !SIM) api('/api/listen').then(l => { if (l?.on) $('micBtn').classList.remove('hidden'); state.listenReady = l?.on && l.state === 'ready'; }).catch(() => {});   // (LISTEN=0: no button)
  $('destCancel').onclick = () => $('destSheet').classList.add('hidden');
  $('routeStyle').onclick = toggleStyle;
  $('privacyBtn').onclick = togglePrivacy;
  $('destGo').onclick = () => {
    const d = state.pending, keep = d?.fuel && state.route && !state.dest?.fuel ? state.dest : d?.fuel ? state.resumeDest : null;
    chooseRoute(d, keep);
  };
  $('choiceStart').onclick = startChoice;
  $('choiceCancel').onclick = cancelChoices;
  $('destFav').onclick = () => saveFavorite(state.pending);
  setupLongPress();
  setupRail();
  setupPhone();
  if (!PREVIEW && !SIM) track = setupTrack({ $, api, t, toast, logEvent, state,
    say: (text) => api('/api/say', { json: { text, key: 'answer', answer: true } }).catch(() => {}),   // (lap times: said with directions off too)
    onStart: () => { if (state.route) endRoute(false); closeSheets(); },
    // stage rally, a new stage from the map: the next tap on the map (null: stop listening), a line drawn on it
    mapTap: (fn) => { state.mapTapHook = fn; },
    showLine: (line, pts) => stageLine(line, pts),
    follow: (on) => { state.follow = on; if (on && state.pos) state.map.jumpTo({ center: state.pos }); } });
  window.huTrack = track;                              // (for the bench and the tests)
  gmShow();                                            // (the g-meter is on the map from the start, fix or not)
  startGps();
  onHudiy('onActivatedChanged', () => { if (window.hudiy?.activated) state.map?.resize(); });
}
main();
