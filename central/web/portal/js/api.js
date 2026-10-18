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

// ── SETUP ── one file for each drone PC, a pairing code for each MK15
async function renderSetup() {
  const box = document.getElementById('setup-list');
  if (!box) return;
  let list = [];
  try { const r = await fetch('/api/portal/devices'); if (r.ok) list = (await r.json()).devices; } catch (e) {}
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  if (!list.length) { box.innerHTML = '<div style="opacity:.7">Agrocast has not prepared your drone PC and remote yet.</div>'; return; }
  box.innerHTML = list.map(d => {
    const what = d.kind === 'launcher' ? 'Drone PC (streaming)' : 'MK15 remote (camera control)';
    let action;
    if (!d.ready) action = '<div style="opacity:.7">Ask Agrocast to prepare this one again.</div>';
    else if (d.kind === 'launcher') action = `<a class="connect-btn" style="display:block;text-align:center;text-decoration:none;margin-top:6px"
        href="/api/portal/devices/${d.id}/setup.exe">Download setup file</a>
        <div style="opacity:.7;margin-top:4px">Run it on this drone's PC: it installs OBS if needed, finds the capture card and starts streaming.</div>`;
    else action = `<a class="connect-btn" style="display:block;text-align:center;text-decoration:none;margin-top:6px"
        href="/api/portal/remote-app.apk">Download Agrocast Remote app</a>
        <div style="opacity:.7;margin-top:4px">Open this page on the MK15, download and install the app, open it, then type the code:</div>
        <button class="connect-btn" style="margin-top:6px" onclick="getPairingCode(${d.id})">Get pairing code</button>
        <div id="pair-${d.id}" style="margin-top:6px"></div>`;
    return `<div style="border-top:1px solid rgba(255,255,255,.08);padding:10px 0">
      <div><b>${esc(d.camera_name)}</b> · ${what}</div>${action}</div>`;
  }).join('');
}

async function getPairingCode(id) {
  const out = document.getElementById('pair-' + id);
  out.textContent = 'Getting a code…';
  try {
    const r = await fetch(`/api/portal/devices/${id}/pairing-code`, {method: 'POST'});
    const d = await r.json();
    if (!r.ok) { out.textContent = d.error || 'Could not get a code.'; return; }
    out.innerHTML = `<div style="font-size:26px;font-weight:700;letter-spacing:2px;margin:4px 0">${d.code}</div>
      Type this code in the Agrocast Remote app on the MK15 (works once, for ${d.valid_minutes} minutes).`;
  } catch (e) { out.textContent = 'Could not reach the server.'; }
}

async function changeMyPassword() {
  const msg = document.getElementById('pw-msg');
  const cur = document.getElementById('pw-current').value, n1 = document.getElementById('pw-new').value,
        n2 = document.getElementById('pw-new2').value;
  const say = (text, ok) => { msg.textContent = text; msg.style.color = ok ? 'var(--green, #3ddc84)' : 'var(--red, #ff5c5c)'; };
  if (n1 !== n2) return say('The two new passwords are different.');
  if (n1.length < 10) return say('Use at least 10 characters.');
  try {
    const r = await fetch('/api/portal/password', {method: 'POST', headers: {'Content-Type': 'application/json'},
                                                   body: JSON.stringify({current: cur, new: n1})});
    const d = await r.json().catch(() => ({}));
    if (!r.ok) return say(d.error || 'Could not change the password.');
    ['pw-current', 'pw-new', 'pw-new2'].forEach(id => { document.getElementById(id).value = ''; });
    say('Password changed. Use the new one next time you sign in.', true);
  } catch (e) { say('Could not reach the server.'); }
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
