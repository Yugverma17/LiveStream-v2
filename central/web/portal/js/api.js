// ── NETWORK ── every request the portal makes goes through here.
// The browser never sees a server IP or an API key: it names a server by id and central
// adds the address and key itself (this replaces proxy.php).

let PORTAL = null;          // {client, name, plan, servers:[{id, role, state}], cameras:[...]}
const CAM_SERVER = {};      // camera id -> server id (clients with 5+ AI cameras have several)

// Requests to central carry the session cookie and the header central requires on
// anything that changes state. A 401 means the session ended: back to the login screen.
const _fetch = window.fetch.bind(window);
window.fetch = function (url, opts) {
  opts = opts || {};
  if (typeof url === 'string' && url.startsWith('/api/portal/')) {
    opts = Object.assign({}, opts, {
      credentials: 'same-origin',
      headers: Object.assign({}, opts.headers || {}, {'X-Requested-With': 'agrocast'})
    });
  }
  return _fetch(url, opts).then(r => {
    if (r.status === 401 && typeof url === 'string' && url.startsWith('/api/portal/edge/')) showLoginAgain();
    return r;
  });
};

function currentServerId() {
  if (selectedCamId && CAM_SERVER[selectedCamId]) return CAM_SERVER[selectedCamId];
  const s = PORTAL && PORTAL.servers[0];
  return s ? s.id : 0;
}

// "get_gimbal_status&camera_id=cam_drone" -> /api/portal/edge/<server>/get_gimbal_status?camera_id=cam_drone
function edgeUrl(pathAndQuery) {
  const i = pathAndQuery.indexOf('&');
  const path = i < 0 ? pathAndQuery : pathAndQuery.slice(0, i);
  const query = i < 0 ? '' : pathAndQuery.slice(i + 1);
  const m = query.match(/(?:^|&)camera_id=([^&]*)/);
  const cam = m ? decodeURIComponent(m[1]) : selectedCamId;
  const sid = CAM_SERVER[cam] || currentServerId();
  return `/api/portal/edge/${sid}/${path}` + (query ? `?${query}` : '');
}

function whepUrl(cam, streamPath) {
  const sid = CAM_SERVER[cam.id] || currentServerId();
  return `/api/portal/video/${sid}/${encodeURIComponent(streamPath)}/whep`;
}

// One sign-in for everyone: a client lands on their panel, an admin on the control room.
async function portalLogin(id, password) {
  const r = await fetch('/api/login', {method: 'POST', credentials: 'same-origin',
                                       headers: {'Content-Type': 'application/json', 'X-Requested-With': 'agrocast'},
                                       body: JSON.stringify({id, password})});
  if (r.status === 429) throw new Error('Too many attempts. Wait a few minutes.');
  if (!r.ok) throw new Error('Wrong ID or password.');
  const res = await r.json();
  if (res.go === '/admin/') { location.href = '/admin/'; return null; }
  return portalSession();
}

async function portalSession() {
  try {
    const r = await fetch('/api/portal/session');
    if (!r.ok) return null;
    PORTAL = await r.json();
    PORTAL.cameras.forEach(c => { CAM_SERVER[c.camera_id] = c.server_id; });
    return PORTAL;
  } catch (e) { return null; }
}

// ── SETUP ── per drone, folded: its PC setup file, the MK15 app and the MK15 pairing code
async function renderSetup() {
  const box = document.getElementById('setup-list');
  if (!box) return;
  let list = [];
  try { const r = await fetch('/api/portal/devices'); if (r.ok) list = (await r.json()).devices; } catch (e) {}
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  const cams = [], byCam = {};
  list.forEach(d => {
    if (!byCam[d.camera_id]) { byCam[d.camera_id] = {name: d.camera_name, pc: null, rc: null}; cams.push(d.camera_id); }
    const c = byCam[d.camera_id];
    if (d.ready && d.kind === 'launcher' && !c.pc) c.pc = d;
    if (d.ready && d.kind === 'remote' && !c.rc) c.rc = d;
  });
  if (!cams.length) { box.innerHTML = '<div class="setup-note">Nothing prepared yet. Ask Agrocast.</div>'; return; }
  box.innerHTML = cams.map(id => {
    const c = byCam[id];
    const pc = c.pc ? `<a class="setup-btn" href="/api/portal/devices/${c.pc.id}/setup.exe" title="Run it on this drone's PC">PC file</a>` : '';
    const rc = c.rc ? `<a class="setup-btn" href="/api/portal/remote-app.apk" title="Install it on this drone's MK15">MK15 app</a>
        <button class="setup-btn" onclick="getPairingCode(${c.rc.id})" title="Type it in the MK15 app">Code</button>` : '';
    return `<details class="setup-cam"><summary>${esc(c.name)}</summary>
      <div class="setup-row">${pc}${rc}${!pc && !rc ? '<span class="setup-note">Ask Agrocast to prepare it again.</span>' : ''}</div>
      ${c.rc ? `<div id="pair-${c.rc.id}" class="setup-note"></div>` : ''}
      <div class="setup-note">PC file: run on the drone's PC. MK15: install the app, open it, type the code.</div>
    </details>`;
  }).join('');
}

async function getPairingCode(id) {
  const out = document.getElementById('pair-' + id);
  out.textContent = 'Getting a code…';
  try {
    const r = await fetch(`/api/portal/devices/${id}/pairing-code`, {method: 'POST'});
    const d = await r.json();
    if (!r.ok) { out.textContent = d.error || 'Could not get a code.'; return; }
    out.innerHTML = `<span class="setup-code">${d.code}</span> type it in the MK15 app (once, ${d.valid_minutes} min)`;
  } catch (e) { out.textContent = 'Could not reach the server.'; }
}

// Sign-in screen <-> change-password screen (one box at a time, like most websites)
function showPwChange(on) {
  const $ = id => document.getElementById(id);
  $('signin-view').style.display = on ? 'none' : '';
  $('pw-view').style.display = on ? '' : 'none';
  $('pw-msg').style.display = 'none';
  $('login-err').style.display = 'none';
  if (on) {
    $('login-ok').textContent = '';
    $('pw-id').value = $('client-id').value.trim();
    ['pw-current', 'pw-new', 'pw-new2'].forEach(id => { $(id).value = ''; });
    ($('pw-id').value ? $('pw-current') : $('pw-id')).focus();
  }
}

// ID + current + new password; no need to sign in first. Done -> back to sign-in.
async function changeMyPassword() {
  const $ = id => document.getElementById(id);
  const msg = $('pw-msg');
  const say = text => { msg.textContent = text; msg.style.display = 'block'; };
  const id = $('pw-id').value.trim(), cur = $('pw-current').value, n1 = $('pw-new').value, n2 = $('pw-new2').value;
  if (!id) return say('Type your client ID (or admin username).');
  if (!cur) return say('Type your current password.');
  if (n1.length < 10) return say('The new password needs at least 10 characters.');
  if (n1 !== n2) return say('The new password and the confirmation are different.');
  try {
    const r = await fetch('/api/password', {method: 'POST', credentials: 'same-origin',
                                            headers: {'Content-Type': 'application/json', 'X-Requested-With': 'agrocast'},
                                            body: JSON.stringify({id, current: cur, new: n1})});
    const d = await r.json().catch(() => ({}));
    if (!r.ok) return say(d.error || 'Could not change the password.');
  } catch (e) { return say('Could not reach the server.'); }
  showPwChange(false);
  $('client-id').value = id;
  $('password').value = '';
  $('login-ok').textContent = 'Password changed. Sign in with your new password.';
  $('password').focus();
}

async function portalLogout() {
  try { await fetch('/api/portal/logout', {method: 'POST'}); } catch (e) {}
  PORTAL = null;
}

// Cameras from every server of this client, merged into one list.
async function portalCameras() {
  if (!PORTAL) await portalSession();
  const servers = (PORTAL ? PORTAL.servers : []).filter(s => s.state === 'running');
  let all = [], anyOk = false;
  await Promise.all(servers.map(async s => {
    try {
      const r = await fetch(`/api/portal/edge/${s.id}/get_cameras`);
      if (!r.ok) return;
      anyOk = true;
      (await r.json()).forEach(c => { CAM_SERVER[c.id] = s.id; all.push(c); });
    } catch (e) {}
  }));
  all.sort((a, b) => (a.added_at || 0) - (b.added_at || 0));
  return new Response(JSON.stringify(all), {status: anyOk ? 200 : 502});
}

function serverStateText() {
  if (!PORTAL) return '';
  const states = PORTAL.servers.map(s => s.state);
  if (!states.length) return 'No server yet - contact Agrocast';
  if (states.every(s => s === 'running')) return 'Server online';
  return 'Server ' + states.join(', ') + ' - contact Agrocast to start it';
}
