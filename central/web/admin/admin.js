// Agrocast Control Room. Everything here is a call to /admin/api (see central/routes/admin_routes.py).
'use strict';

const API = '/admin/api';
let OVERVIEW = null;
let refreshTimer = null;

// ------------------------------------------------------------------ helpers
const $ = id => document.getElementById(id);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const ago = ts => {
  if (!ts) return 'never';
  const s = Math.max(0, Date.now() / 1000 - ts);
  if (s < 90) return `${Math.round(s)} s ago`;
  if (s < 5400) return `${Math.round(s / 60)} min ago`;
  if (s < 129600) return `${Math.round(s / 3600)} h ago`;
  return new Date(ts * 1000).toLocaleDateString();
};

const when = ts => ts ? new Date(ts * 1000).toLocaleString() : 'never';

async function api(path, method = 'GET', body) {
  const opts = {method, credentials: 'same-origin', headers: {'X-Requested-With': 'agrocast'}};
  if (body !== undefined || method !== 'GET') {
    opts.headers['Content-Type'] = 'application/json';
    opts.body = JSON.stringify(body || {});
  }
  const r = await fetch(API + path, opts);
  let data = null;
  try { data = await r.json(); } catch (e) {}
  if (r.status === 401 && path !== '/login') { showLogin(); throw new Error('Please log in'); }
  if (!r.ok) throw new Error((data && data.error) || `HTTP ${r.status}`);
  return data;
}

function toast(msg, bad) {
  const t = $('toast');
  t.textContent = msg;
  t.className = 'toast' + (bad ? ' bad' : '');
  t.hidden = false;
  clearTimeout(toast._t);
  toast._t = setTimeout(() => { t.hidden = true; }, bad ? 6000 : 3000);
}

async function act(fn, okMsg) {
  try { const r = await fn(); if (okMsg) toast(okMsg); refresh(); return r; }
  catch (e) { toast(e.message, true); return null; }
}

function openModal(title, html) {
  $('modal-title').textContent = title;
  $('modal-body').innerHTML = html;
  $('modal').hidden = false;
}
function closeModal() { $('modal').hidden = true; $('modal-body').innerHTML = ''; clearInterval(openJob._t); }
$('modal').addEventListener('click', e => { if (e.target.id === 'modal') closeModal(); });

function copy(text) { navigator.clipboard.writeText(text).then(() => toast('Copied')); }
function download(name, obj) {
  const a = document.createElement('a');
  a.href = URL.createObjectURL(new Blob([JSON.stringify(obj, null, 2)], {type: 'application/json'}));
  a.download = name;
  a.click();
}

// ------------------------------------------------------------------ login
function showLogin() {
  clearInterval(refreshTimer);
  $('app').hidden = true;
  $('login').hidden = false;
}
$('login-form').addEventListener('submit', async e => {
  e.preventDefault();
  $('login-err').textContent = '';
  try {
    await api('/login', 'POST', {username: $('login-user').value.trim(), password: $('login-pass').value});
    $('login-pass').value = '';
    start();
  } catch (err) { $('login-err').textContent = err.message; }
});
async function logout() { try { await api('/logout', 'POST'); } catch (e) {} showLogin(); }

async function start() {
  try { const me = await api('/me'); $('me').textContent = me.user; } catch (e) { return showLogin(); }
  $('login').hidden = true;
  $('app').hidden = false;
  await refresh();
  clearInterval(refreshTimer);
  refreshTimer = setInterval(refresh, 5000);
}

// ------------------------------------------------------------------ overview
async function refresh() {
  try {
    OVERVIEW = await api('/overview');
  } catch (e) { return; }
  const pill = $('aws-pill');
  pill.textContent = OVERVIEW.aws_reachable ? 'AWS connected' : 'AWS not answering - showing last known';
  pill.className = 'pill ' + (OVERVIEW.aws_reachable ? 'ok' : 'bad');
  $('rel-edge').textContent = OVERVIEW.releases.edge || 'none yet';
  $('rel-agent').textContent = OVERVIEW.releases.gimbal_agent || 'none yet';
  renderClients();
  renderJobs(OVERVIEW.jobs);
  try { renderAudit((await api('/audit?limit=25')).entries); } catch (e) {}
}

function light(label, value) {
  const cls = value === true ? 'on' : value === false ? 'off' : 'na';
  return `<span class="light"><span class="dot ${cls}"></span>${esc(label)}</span>`;
}

function edgeLights(s) {
  if (s.state !== 'running') return '<span class="dim">-</span>';
  const e = s.edge;
  if (!e) return '<span class="dim">checking…</span>';
  if (e.reachable === null) return `<span class="dim">${esc(e.reason || 'not set up')}</span>`;
  if (!e.reachable) return light('API not answering', false);
  const cams = (e.cameras || []).map(c => `<div><b>${esc(c.name || c.id)}</b> ` +
    light('video', c.video_in) + ' ' + (s.role === 'ai' ? light('AI', c.worker_alive) + ' ' : '') +
    light('remote', c.remote_connected) + '</div>');
  return `<div class="lights">${cams.join('') || '<span class="dim">no cameras on the server</span>'}</div>`;
}

function serverRow(c, s) {
  const current = OVERVIEW.releases.edge;
  const ver = s.deployed_version
    ? `<span class="${s.deployed_version !== current ? 'outdated' : ''}" title="deployed ${esc(when(s.deployed_at))}">${esc(s.deployed_version)}${s.deployed_version !== current ? ' (old)' : ''}</span>`
    : '<span class="dim">not deployed</span>';
  const running = s.state === 'running', stopped = s.state === 'stopped';
  return `<tr>
    <td><div>${esc(s.instance_id)}</div><div class="dim small">${esc(s.instance_type || '')} · ${esc(s.role)}</div></td>
    <td><span class="state ${esc(s.state)}">${esc(s.state)}</span>${s.stale ? '<div class="stale">last known</div>' : ''}</td>
    <td>${s.ip ? `${esc(s.ip)} <button class="btn small ghost" onclick="copy('${esc(s.ip)}')">copy</button>` : '<span class="dim">-</span>'}</td>
    <td>${ver}</td>
    <td>${edgeLights(s)}</td>
    <td><div class="actions" style="margin:0">
      <button class="btn small" ${stopped ? '' : 'disabled'} onclick="serverAction(${s.id},'start')">Start</button>
      <button class="btn small danger" ${running ? '' : 'disabled'} onclick="confirmStop(${s.id},'${esc(s.instance_id)}')">Stop</button>
      <button class="btn small" ${running ? '' : 'disabled'} onclick="deployServer(${s.id})">Deploy</button>
      <button class="btn small" ${running ? '' : 'disabled'} onclick="openLogs(${s.id})">Logs</button>
    </div></td>
  </tr>`;
}

// redraw a block only when its content changed, so a refresh never flickers or eats a click
function setHtml(id, html) {
  const el = $(id);
  if (el._html !== html) { el.innerHTML = html; el._html = html; }
}

function renderClients() {
  const clients = OVERVIEW.clients;
  if (!clients.length) {
    setHtml('clients', '<div class="card dim">No clients yet. Press <b>+ New client</b>.</div>');
    return;
  }
  setHtml('clients', clients.map(c => {
    const rec = c.recommended.map(r => `${r.instance_type} (${r.cameras} cam)`).join(' + ');
    const servers = c.servers.length
      ? `<div class="table-wrap"><table><tr><th>Server</th><th>State</th><th>IP now</th><th>Code</th><th>Cameras</th><th></th></tr>
         ${c.servers.map(s => serverRow(c, s)).join('')}</table></div>`
      : `<div class="dim">No server yet. Recommended: ${esc(rec)}.</div>`;
    const cams = c.cameras.map(k => `<span class="tag">${esc(k.name)} · ${esc(k.stream)}</span>`).join(' ');
    const devs = c.devices.filter(d => !d.revoked_at).map(d =>
      `<span class="tag" title="last seen ${esc(when(d.last_seen))}">${d.kind === 'remote' ? 'MK15' : 'OBS'} · ${esc(d.camera_id)} · ${esc(d.label)} ` +
      `<a href="#" onclick="revokeDevice(${d.id});return false" title="revoke">✕</a></span>`).join(' ');
    return `<div class="card client">
      <div class="client-head">
        <span class="name">${esc(c.name)}</span><span class="dim">${esc(c.id)}</span>
        <span class="tag ${esc(c.plan)}">${c.plan === 'ai' ? 'AI + follow' : 'Live + control'}</span>
        <span class="tag">${c.camera_count} camera${c.camera_count > 1 ? 's' : ''}</span>
        ${c.auto_stop_minutes ? `<span class="tag">auto-stop ${c.auto_stop_minutes} min</span>` : ''}
        ${c.has_portal_password ? '' : '<span class="tag" style="color:var(--amber)">no portal password</span>'}
      </div>
      <div class="actions">
        ${c.servers.length ? '' : `<button class="btn primary small" onclick="provision('${esc(c.id)}')">Create server(s)</button>`}
        <button class="btn small" onclick="openDevice('${esc(c.id)}')">+ Remote / OBS laptop</button>
        <button class="btn small" onclick="openCamera('${esc(c.id)}')">+ Camera</button>
        <button class="btn small" onclick="openPortalPassword('${esc(c.id)}')">Portal password</button>
        <button class="btn small" onclick="revealKey('${esc(c.id)}')">API key</button>
        <button class="btn small" onclick="openAutoStop('${esc(c.id)}', ${c.auto_stop_minutes || 0})">Auto-stop</button>
        <button class="btn small ghost" onclick="openAttach('${esc(c.id)}')">Attach existing server</button>
      </div>
      ${servers}
      <div style="margin-top:8px" class="small"><span class="dim">Cameras:</span> ${cams || '<span class="dim">none</span>'}</div>
      <div style="margin-top:4px" class="small"><span class="dim">Devices:</span> ${devs || '<span class="dim">none</span>'}</div>
    </div>`;
  }).join(''));
}

function renderJobs(jobs) {
  setHtml('jobs', jobs.length ? jobs.map(j => `<div class="item click" onclick="openJob(${j.id})">
      <div class="row-between"><b>${esc(j.kind)}</b><span class="job-state ${esc(j.state)}">${esc(j.state)}</span></div>
      <div class="dim small">${esc(j.target)} · ${esc(ago(j.created_at))}</div></div>`).join('')
    : '<div class="dim small">Nothing yet</div>');
}

function renderAudit(entries) {
  setHtml('audit', entries.map(e => `<div class="item"><b>${esc(e.action)}</b> ${esc(e.target || '')}
    <div class="dim">${esc(e.actor)} · ${esc(ago(e.ts))}${e.detail ? ' · ' + esc(e.detail) : ''}</div></div>`).join(''));
}

// ------------------------------------------------------------------ new client
function openNewClient() {
  openModal('New client', `
    <div class="form-grid">
      <label>Client ID (lowercase, used in links)<input id="nc-id" placeholder="acme-farms"></label>
      <label>Name<input id="nc-name" placeholder="Acme Farms"></label>
      <label>Plan<select id="nc-plan"><option value="live">Live stream + camera control</option>
        <option value="ai">AI detection + auto-follow</option></select></label>
      <label>Cameras (drones)<input id="nc-cams" type="number" min="1" max="50" value="1"></label>
    </div>
    <div id="nc-sizing" class="dim"></div>
    <label style="flex-direction:row;align-items:center;gap:8px;color:var(--text)">
      <input type="checkbox" id="nc-provision" checked> Create the server(s) now and install everything</label>
    <div class="err" id="nc-err"></div>
    <div><button class="btn primary" onclick="createClient()">Create</button></div>`);
  ['nc-plan', 'nc-cams'].forEach(id => $(id).addEventListener('input', sizingPreview));
  sizingPreview();
}

async function sizingPreview() {
  try {
    const r = await api(`/sizing?plan=${$('nc-plan').value}&cameras=${Math.max(1, +$('nc-cams').value || 1)}`);
    $('nc-sizing').innerHTML = 'Server(s): ' + r.servers.map(s => `<b>${esc(s.instance_type)}</b> for ${s.cameras} camera(s)`).join(' + ');
  } catch (e) {}
}

async function createClient() {
  const body = {id: $('nc-id').value.trim(), name: $('nc-name').value.trim(), plan: $('nc-plan').value,
                cameras: +$('nc-cams').value || 1};
  try {
    await api('/clients', 'POST', body);
    if ($('nc-provision').checked) {
      const r = await api(`/clients/${encodeURIComponent(body.id)}/provision`, 'POST', {});
      toast(`Creating ${r.servers.length} server(s). Follow it under Jobs.`);
    } else toast('Client created');
    closeModal();
    refresh();
  } catch (e) { $('nc-err').textContent = e.message; }
}

function provision(clientId) {
  const c = OVERVIEW.clients.find(x => x.id === clientId);
  const rec = c.recommended.map(r => `${r.instance_type} (${r.cameras} cam)`).join(' + ');
  if (!confirm(`Create ${rec} for ${c.name}? AWS starts billing when they run.`)) return;
  act(() => api(`/clients/${encodeURIComponent(clientId)}/provision`, 'POST', {}), 'Creating. Follow it under Jobs.');
}

// ------------------------------------------------------------------ servers
function serverAction(id, action) { act(() => api(`/servers/${id}/${action}`, 'POST'), `${action} sent`); }
function confirmStop(id, iid) {
  if (confirm(`Stop ${iid}? Live video for this client ends until it is started again.`)) serverAction(id, 'stop');
}
function deployServer(id) { act(() => api(`/servers/${id}/deploy`, 'POST', {}), 'Deploy started. Follow it under Jobs.'); }
function deployAll() {
  if (confirm('Deploy the current edge code to every running server?'))
    act(() => api('/deploy-all', 'POST', {}), 'Deploys started. Follow them under Jobs.');
}

async function openLogs(id) {
  let units;
  try { units = (await api(`/servers/${id}/units`)).units; } catch (e) { return toast(e.message, true); }
  openModal('Server logs', `
    <div class="actions">
      <select id="lg-unit">${units.map(u => `<option>${esc(u)}</option>`).join('')}</select>
      <select id="lg-lines"><option>100</option><option selected>200</option><option>1000</option></select>
      <button class="btn" onclick="loadLogs(${id})">Show</button>
      <button class="btn danger" onclick="restartUnit(${id})">Restart this service</button>
    </div>
    <pre class="out" id="lg-out">Pick a service and press Show.</pre>`);
}
async function loadLogs(id) {
  $('lg-out').textContent = 'Asking the server… (a few seconds)';
  try {
    const r = await api(`/servers/${id}/logs?unit=${encodeURIComponent($('lg-unit').value)}&lines=${$('lg-lines').value}`);
    $('lg-out').textContent = r.output || `(no output, status ${r.status})`;
    $('lg-out').scrollTop = 1e9;
  } catch (e) { $('lg-out').textContent = e.message; }
}
async function restartUnit(id) {
  const unit = $('lg-unit').value;
  if (!confirm(`Restart ${unit}?`)) return;
  $('lg-out').textContent = `Restarting ${unit}…`;
  try { const r = await api(`/servers/${id}/restart`, 'POST', {unit}); $('lg-out').textContent = r.output; }
  catch (e) { $('lg-out').textContent = e.message; }
}

function openAttach(clientId) {
  const c = OVERVIEW.clients.find(x => x.id === clientId);
  openModal(`Attach an existing EC2 server to ${c.name}`, `
    <p class="dim">For a server you already have. It gets tagged as Agrocast's, so central may start/stop it.</p>
    <div class="form-grid">
      <label>Instance ID<input id="at-iid" placeholder="i-0123456789abcdef0"></label>
      <label>Role<select id="at-role"><option value="${esc(c.plan)}">${esc(c.plan)}</option>
        <option value="${c.plan === 'ai' ? 'live' : 'ai'}">${c.plan === 'ai' ? 'live' : 'ai'}</option></select></label>
    </div><div class="err" id="at-err"></div>
    <div><button class="btn primary" onclick="attachServer('${esc(clientId)}')">Attach</button></div>`);
}
async function attachServer(clientId) {
  try {
    await api(`/clients/${encodeURIComponent(clientId)}/servers`, 'POST', {instance_id: $('at-iid').value.trim(), role: $('at-role').value});
    closeModal(); toast('Server attached'); refresh();
  } catch (e) { $('at-err').textContent = e.message; }
}

// ------------------------------------------------------------------ cameras and devices
function openCamera(clientId) {
  const c = OVERVIEW.clients.find(x => x.id === clientId);
  if (!c.servers.length) return toast('Create or attach a server first', true);
  const n = c.cameras.length + 1;
  openModal(`Add a camera to ${c.name}`, `
    <div class="form-grid">
      <label>Name<input id="cm-name" value="Drone ${n}"></label>
      <label>Stream name<input id="cm-stream" value="${n === 1 ? 'drone' : 'drone' + n}"></label>
      <label>Server<select id="cm-server">${c.servers.map(s => `<option value="${s.id}">${esc(s.instance_id)} (${esc(s.role)})</option>`).join('')}</select></label>
    </div>
    <p class="dim small">Then press Deploy on that server so it knows the new camera.</p>
    <div class="err" id="cm-err"></div>
    <div><button class="btn primary" onclick="addCamera('${esc(clientId)}')">Add</button></div>`);
}
async function addCamera(clientId) {
  const stream = $('cm-stream').value.trim();
  try {
    await api(`/clients/${encodeURIComponent(clientId)}/cameras`, 'POST',
      {camera_id: 'cam_' + stream, name: $('cm-name').value.trim(), stream, server_id: +$('cm-server').value});
    closeModal(); toast('Camera added'); refresh();
  } catch (e) { $('cm-err').textContent = e.message; }
}

function openDevice(clientId) {
  const c = OVERVIEW.clients.find(x => x.id === clientId);
  if (!c.cameras.length) return toast('Add a camera first', true);
  openModal(`New device for ${c.name}`, `
    <div class="form-grid">
      <label>Device<select id="dv-kind"><option value="remote">MK15 remote (gimbal control)</option>
        <option value="launcher">OBS laptop (one-click streaming)</option></select></label>
      <label>Camera<select id="dv-cam">${c.cameras.map(k => `<option value="${esc(k.camera_id)}">${esc(k.name)} (${esc(k.stream)})</option>`).join('')}</select></label>
      <label>Label<input id="dv-label" placeholder="e.g. RC #2"></label>
    </div>
    <div class="err" id="dv-err"></div>
    <div><button class="btn primary" onclick="addDevice('${esc(clientId)}')">Create</button></div>
    <div id="dv-out"></div>`);
}
async function addDevice(clientId) {
  try {
    const d = await api(`/clients/${encodeURIComponent(clientId)}/devices`, 'POST',
      {kind: $('dv-kind').value, camera_id: $('dv-cam').value, label: $('dv-label').value.trim()});
    let html = `<p><b>Shown once.</b> Copy it now; it can't be shown again (make a new one if lost).</p>`;
    if (d.kind === 'remote') {
      html += `<p>On the MK15, open Termux and paste:</p><div class="secret" id="dv-cmd">${esc(d.install_command)}</div>
        <div class="actions"><button class="btn" onclick="copy($('dv-cmd').textContent)">Copy command</button></div>`;
    } else {
      window._launcherCfg = d.launcher_config;
      html += `<p>Save this file next to <b>AgrocastLauncher.exe</b> on the laptop:</p>
        <div class="actions"><button class="btn primary" onclick="download('agrocast-launcher.json', window._launcherCfg)">Download agrocast-launcher.json</button></div>`;
    }
    $('dv-out').innerHTML = html;
    refresh();
  } catch (e) { $('dv-err').textContent = e.message; }
}
function revokeDevice(id) {
  if (confirm('Revoke this device? It stops working immediately.'))
    act(() => api(`/devices/${id}/revoke`, 'POST'), 'Revoked');
}

// ------------------------------------------------------------------ client settings
function openPortalPassword(clientId) {
  openModal(`Portal password for ${clientId}`, `
    <p class="dim">The client signs in to the website with client ID <b>${esc(clientId)}</b> and this password.</p>
    <label>New password (10+ characters)<input id="pp-pass" type="text" autocomplete="off"></label>
    <div class="actions"><button class="btn" onclick="$('pp-pass').value=randomPassword()">Generate</button>
      <button class="btn primary" onclick="setPortalPassword('${esc(clientId)}')">Save</button></div>
    <div class="err" id="pp-err"></div>`);
}
function randomPassword() {
  const a = new Uint8Array(12); crypto.getRandomValues(a);
  return Array.from(a, b => 'abcdefghjkmnpqrstuvwxyz23456789'[b % 31]).join('').replace(/(.{4})(?=.)/g, '$1-');
}
async function setPortalPassword(clientId) {
  try { await api(`/clients/${encodeURIComponent(clientId)}/portal-password`, 'POST', {password: $('pp-pass').value}); closeModal(); toast('Saved'); refresh(); }
  catch (e) { $('pp-err').textContent = e.message; }
}

async function revealKey(clientId) {
  if (!confirm('Show this client\'s edge API key? (This is logged.)')) return;
  try {
    const r = await api(`/clients/${encodeURIComponent(clientId)}/api-key`);
    openModal(`API key for ${clientId}`, `<div class="secret" id="key-out">${esc(r.api_key)}</div>
      <p class="dim small">Stored in AWS Parameter Store as ${esc(r.parameter)}. Remotes, launchers and the website
      don't need it: they get it from central.</p>
      <div class="actions"><button class="btn" onclick="copy($('key-out').textContent)">Copy</button></div>`);
  } catch (e) { toast(e.message, true); }
}

function openAutoStop(clientId, minutes) {
  openModal(`Auto-stop for ${clientId}`, `
    <p class="dim">Stop the server(s) when no camera sends video and no remote is connected for this long.
      Never stops a server it can't check.</p>
    <label>Minutes (empty = off)<input id="as-min" type="number" min="5" max="1440" value="${minutes || ''}"></label>
    <div class="err" id="as-err"></div>
    <div><button class="btn primary" onclick="setAutoStop('${esc(clientId)}')">Save</button></div>`);
}
async function setAutoStop(clientId) {
  const v = $('as-min').value.trim();
  try { await api(`/clients/${encodeURIComponent(clientId)}/auto-stop`, 'POST', {minutes: v ? +v : null}); closeModal(); refresh(); }
  catch (e) { $('as-err').textContent = e.message; }
}

// ------------------------------------------------------------------ releases and jobs
function publish(kind) {
  const what = kind === 'edge' ? 'edge server code' : 'remote agent';
  if (!confirm(`Package the current ${what} as a new version?` + (kind === 'agent' ? ' Remotes update themselves within seconds.' : ' Servers get it when you press Deploy.'))) return;
  act(() => api(`/${kind === 'edge' ? 'edge' : 'agent'}/publish`, 'POST'), 'Published');
}

async function openReleases(kind) {
  const base = kind === 'edge' ? 'edge' : 'agent';
  try {
    const list = (await api(`/${base}/releases`)).releases;
    openModal(kind === 'edge' ? 'Edge code versions' : 'Remote agent versions', list.length ? `<table>
      <tr><th>Version</th><th>Published</th><th>By</th><th></th></tr>
      ${list.map(r => `<tr><td>${esc(r.version)}${r.is_current ? ' <span class="tag live">current</span>' : ''}</td>
        <td>${esc(ago(r.created_at))}</td><td>${esc(r.created_by || '')}</td>
        <td>${r.is_current ? '' : `<button class="btn small" onclick="setCurrent('${base}','${esc(r.version)}')">Make current (roll back)</button>`}</td></tr>`).join('')}
      </table>` : '<p class="dim">Nothing published yet.</p>');
  } catch (e) { toast(e.message, true); }
}
function setCurrent(base, version) {
  act(() => api(`/${base}/current`, 'POST', {version}), `Current version is now ${version}`).then(() => closeModal());
}

async function openJob(id) {
  const load = async () => {
    try {
      const j = await api(`/jobs/${id}`);
      $('modal-title').textContent = `${j.kind}: ${j.target} (${j.state})`;
      $('job-out').textContent = j.log || '(no output yet)';
      $('job-out').scrollTop = 1e9;
      if (!['queued', 'running'].includes(j.state)) clearInterval(openJob._t);
    } catch (e) {}
  };
  openModal('Job', '<pre class="out" id="job-out">Loading…</pre>');
  clearInterval(openJob._t);
  await load();
  openJob._t = setInterval(load, 2000);
}

start();
