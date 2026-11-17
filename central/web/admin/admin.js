// Agrocast Control Room. Every action is a call to /admin/api (central/routes/admin_routes.py).
//   #            dashboard: every client at a glance
//   #client/<id> one client: its servers (with live IP and IP sync), cameras, devices,
//                its own code (view, edit, save, deploy), its jobs and activity
'use strict';

const API = '/admin/api';
const SERVER_TYPES = ['t3.medium', 't3.large', 't3.xlarge', 'g4dn.xlarge', 'g4dn.2xlarge', 'g4dn.4xlarge'];
let OVERVIEW = null;     // dashboard data
let PAGE = null;         // the open client's data
let COSTS = {bill: null, at: 0, error: null};   // /costs: the AWS bill split by client (central keeps it 12 h)
let CLIENT_COST = {id: null, data: null, at: 0, error: null};
const COST_EVERY_MS = 5 * 60 * 1000;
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
const enc = encodeURIComponent;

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
  toast._t = setTimeout(() => { t.hidden = true; }, bad ? 7000 : 3000);
}

async function act(fn, okMsg) {
  try { const r = await fn(); if (okMsg) toast(okMsg); refresh(); return r; }
  catch (e) { toast(e.message, true); return null; }
}

// redraw a block only when its content changed, so a refresh never flickers or eats a click
function setHtml(id, html) {
  const el = $(id);
  if (el && el._html !== html) { el.innerHTML = html; el._html = html; }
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
  route();
  clearInterval(refreshTimer);
  refreshTimer = setInterval(refresh, 5000);
}

// ------------------------------------------------------------------ routing
function currentClient() {
  const m = location.hash.match(/^#client\/([a-z0-9-]+)$/);
  return m ? m[1] : null;
}
window.addEventListener('hashchange', route);
function route() {
  CODE.client = null;
  $('view').innerHTML = '';
  $('view')._html = null;
  if (currentClient()) {
    $('view').innerHTML = `<a href="#" class="back">← All clients</a><div id="client-page">Loading…</div>`;
  } else {
    $('view').innerHTML = `<div class="row-between"><h2>Clients</h2>
      <div><button class="btn" onclick="deployAll()">Deploy to all running servers</button>
      <button class="btn primary" onclick="openNewClient()">+ New client</button></div></div>
      <div id="cost-total" class="small cost-summary"></div>
      <div id="clients"><div class="dim">Loading…</div></div>`;
  }
  refresh();
}

async function refresh() {
  try {
    OVERVIEW = await api('/overview');
  } catch (e) { return; }
  const pill = $('aws-pill');
  pill.textContent = OVERVIEW.aws_reachable ? 'AWS connected' : 'AWS not answering - showing last known';
  pill.className = 'pill ' + (OVERVIEW.aws_reachable ? 'ok' : 'bad');
  $('rel-edge').textContent = OVERVIEW.releases.edge || 'none yet';
  $('rel-agent').textContent = OVERVIEW.releases.gimbal_agent || 'none yet';
  const cid = currentClient();
  if (cid) {
    try { PAGE = (await api(`/clients/${enc(cid)}`)).client; } catch (e) { setHtml('client-page', `<div class="err">${esc(e.message)}</div>`); return; }
    renderClientPage();
    loadClientCost(cid);
    renderJobs(PAGE.jobs);
    renderAudit(PAGE.audit);
  } else {
    renderDashboard();
    loadCosts();
    renderJobs(OVERVIEW.jobs);
    try { renderAudit((await api('/audit?limit=25')).entries); } catch (e) {}
  }
}

// ------------------------------------------------------------------ shared bits
function light(label, value) {
  const cls = value === true ? 'on' : value === false ? 'off' : 'na';
  return `<span class="light"><span class="dot ${cls}"></span>${esc(label)}</span>`;
}

function ipSync(s) {
  if (s.state !== 'running' || !s.edge || !s.edge.reachable) return '<span class="dim">-</span>';
  if (s.edge.ip_synced === true) return `<span class="ok" title="The server configured its video with ${esc(s.edge.public_ip)} at boot">✓ synced</span>`;
  if (s.edge.ip_synced === false) return `<span class="warn" title="The server still uses ${esc(s.edge.public_ip)}">not yet (restart it)</span>`;
  return '<span class="dim">not reported</span>';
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

function problems(c) {
  const p = [];
  if (!c.servers.length) p.push('no server yet');
  if (!c.has_portal_password) p.push('no portal password');
  c.servers.forEach(s => {
    if (s.state === 'running' && s.edge && s.edge.reachable === false) p.push(`${s.instance_id}: API not answering`);
    if (s.state === 'running' && s.edge && s.edge.ip_synced === false) p.push(`${s.instance_id}: IP not synced`);
    if (s.state === 'running' && s.deployed_version && c.edge_in_use && s.deployed_version !== c.edge_in_use) p.push(`${s.instance_id}: code not deployed`);
  });
  return p;
}

// ------------------------------------------------------------------ dashboard
function renderDashboard() {
  const clients = OVERVIEW.clients;
  if (!clients.length) {
    setHtml('clients', '<div class="card dim">No clients yet. Press <b>+ New client</b>.</div>');
    return;
  }
  setHtml('clients', `<div class="grid">${clients.map(c => {
    const running = c.servers.filter(s => s.state === 'running').length;
    const ips = c.servers.filter(s => s.ip).map(s => esc(s.ip)).join(', ');
    const p = problems(c);
    return `<div class="card client-card" onclick="location.hash='client/${esc(c.id)}'">
      <div class="row-between"><span class="name">${esc(c.name)}</span><span class="dim">${esc(c.id)}</span></div>
      <div><span class="tag ${esc(c.plan)}">${c.plan === 'ai' ? 'AI + auto-follow' : 'Live + camera control'}</span>
        <span class="tag">${c.camera_count} camera${c.camera_count > 1 ? 's' : ''}</span>
        ${c.edge_version ? '<span class="tag" title="This client runs its own edited code">own code</span>' : ''}</div>
      <div class="small">${c.servers.length ? `<span class="${running ? 'ok' : 'dim'}">${running}/${c.servers.length} server${c.servers.length > 1 ? 's' : ''} running</span>` : '<span class="dim">no server</span>'}
        ${ips ? ` · <span>${ips}</span>` : ''}</div>
      ${p.length ? `<div class="warn">${p.map(esc).join('<br>')}</div>` : '<div class="ok small">all good</div>'}
      <div class="small cost-line" id="cost-${esc(c.id)}">${costLine(c.id)}</div>
    </div>`;
  }).join('')}</div>`);
}

// ------------------------------------------------------------------ AWS bill per client (Cost Explorer)
const usd = n => (n < 0 ? '−$' : '$') + Math.abs(Number(n) || 0).toFixed(2);
// rupees at the rate central sent with the bill (k.usd_inr); paise only for small amounts
const inr = (n, k) => {
  const r = (Number(n) || 0) * ((k && k.usd_inr) || 0);
  const a = Math.abs(r);
  return (r < 0 ? '−₹' : '₹') + a.toLocaleString('en-IN', {minimumFractionDigits: a < 1000 ? 2 : 0, maximumFractionDigits: a < 1000 ? 2 : 0});
};
const money = (n, k) => `${inr(n, k)} <span class="dim usd">${usd(n)}</span>`;
const billAge = b => `AWS bill as of ${esc(ago(b.as_of))} · AWS adds each day's use about a day later` +
  (b.months.this_month.final ? '' : ' · this month is not closed yet');

function costLine(cid) {
  const b = COSTS.bill;
  if (!b) return `<span class="dim">cost: ${COSTS.error ? 'AWS did not answer' : 'loading…'}</span>`;
  if (!b.split_by_client) return '<span class="dim">cost: AWS has not split the bill by client yet (up to a day)</span>';
  const k = b.clients[cid];
  if (!k) return `<span class="dim">This month ${inr(0, b)} · nothing billed yet</span>`;
  return `This month <b>${inr(k.this_month.total, b)}</b> <span class="dim usd">${usd(k.this_month.total)}</span>
    <span class="dim">· last month ${inr(k.last_month.total, b)}</span>`;
}

async function loadCosts(force) {
  if (!force && Date.now() - COSTS.at < COST_EVERY_MS) { paintCosts(); return; }
  COSTS.at = Date.now();
  try { COSTS.bill = await api('/costs' + (force ? '?fresh=1' : '')); COSTS.error = null; }
  catch (e) { COSTS.error = e.message; COSTS.at = 0; }
  paintCosts();
}

function paintCosts() {
  if (!OVERVIEW) return;
  OVERVIEW.clients.forEach(c => setHtml('cost-' + c.id, costLine(c.id)));
  const b = COSTS.bill;
  if (!b) { setHtml('cost-total', COSTS.error ? `<span class="dim">AWS bill: ${esc(COSTS.error)}</span>` : ''); return; }
  const a = b.account.this_month, clients = Object.values(b.clients).reduce((s, k) => s + k.this_month.total, 0);
  setHtml('cost-total', `<b>AWS bill this month: ${money(a.usage, b)}</b>
    <span class="dim">= clients ${inr(clients, b)} + shared ${inr(b.shared.this_month.total, b)}
      <span title="Not made by the control room: old servers, server images, anything without a client tag">ⓘ</span></span>
    · credits ${money(a.credit, b)} · tax ${money(a.tax, b)} · <b>to pay ${money(a.net, b)}</b>
    <div class="dim">Last month: ${inr(b.account.last_month.usage, b)} used, credits ${inr(b.account.last_month.credit, b)},
      tax ${inr(b.account.last_month.tax, b)}, paid ${inr(b.account.last_month.net, b)} · ${billAge(b)}
      <button class="btn small ghost" onclick="loadCosts(true)">Refresh</button></div>`);
}

async function loadClientCost(cid, fresh) {
  if (!fresh && CLIENT_COST.id === cid && Date.now() - CLIENT_COST.at < COST_EVERY_MS) { renderClientCost(); return; }
  CLIENT_COST = {id: cid, data: CLIENT_COST.id === cid ? CLIENT_COST.data : null, at: Date.now(), error: null};
  if (fresh) setHtml('client-cost', '<div class="dim">Asking AWS…</div>');
  try { CLIENT_COST.data = await api(`/clients/${enc(cid)}/costs${fresh ? '?fresh=1' : ''}`); }
  catch (e) { CLIENT_COST.error = e.message; CLIENT_COST.at = 0; }
  renderClientCost();
}

function renderClientCost() {
  const k = CLIENT_COST.data;
  if (!k) { setHtml('client-cost', `<div class="${CLIENT_COST.error ? 'err' : 'dim'}">${esc(CLIENT_COST.error || 'Loading…')}</div>`); return; }
  const foot = `<p class="dim small">${billAge(k)}. In rupees at $1 = ₹${esc(k.usd_inr)}
      (${k.rate_source === 'ECB' ? `reference rate of ${esc(k.rate_date)}` : 'fixed rate, the rate site was not reachable'}).
      Credits and tax (GST) are on the whole account, shown on the Clients page.
      <button class="btn small ghost" onclick="loadClientCost('${esc(PAGE.id)}', true)">Refresh</button></p>`;
  if (!k.split_by_client) {
    setHtml('client-cost', `<div class="dim">The client tag was just switched on in AWS Billing. AWS needs up to a day
      to split the bill by client; then this client's actual cost shows here.</div>${foot}`);
    return;
  }
  const row = (label, f) => `<tr><td>${label}</td><td class="num">${money(k.this_month[f], k)}</td>
      <td class="num">${money(k.last_month[f], k)}</td></tr>`;
  setHtml('client-cost', `<div class="table-wrap"><table class="cost-table">
      <tr><th></th><th class="num">This month so far</th><th class="num">Last month</th></tr>
      ${row('Server time', 'compute')}
      ${row('Disk <span class="dim small">(billed even when stopped)</span>', 'disk')}
      ${row('Public IP', 'public_ip')}
      ${row('Video sent out', 'data_out')}
      ${k.this_month.other || k.last_month.other ? row('Other', 'other') : ''}
      <tr class="total"><td>Total</td><td class="num">${money(k.this_month.total, k)}</td><td class="num">${money(k.last_month.total, k)}</td></tr>
    </table></div>${foot}`);
}

// ------------------------------------------------------------------ one client's page
function serverRow(c, s) {
  const inUse = c.code.edge && c.code.edge.version;
  const ver = s.deployed_version
    ? `<span class="${s.deployed_version !== inUse ? 'warn' : ''}" title="deployed ${esc(when(s.deployed_at))}">${esc(s.deployed_version)}${s.deployed_version !== inUse ? ' (not the latest for this client)' : ''}</span>`
    : '<span class="dim">not deployed</span>';
  const running = s.state === 'running', stopped = s.state === 'stopped';
  // switched to another size for the day (AWS had none of its usual one): say so, it costs more
  const offSize = s.usual_type && s.instance_type && s.usual_type !== s.instance_type;
  return `<tr>
    <td><div>${esc(s.instance_id)}</div><div class="dim small">${esc(s.instance_type || '')} · ${esc(s.role)}</div>
      ${offSize ? `<div class="small warn">not its usual size (${esc(s.usual_type)})</div>` : ''}
      ${reservationLine(s)}</td>
    <td><span class="state ${esc(s.state)}">${esc(s.state)}</span>${s.stale ? '<div class="stale">last known</div>' : ''}</td>
    <td>${s.ip ? `${esc(s.ip)} <button class="btn small ghost" onclick="copy('${esc(s.ip)}')">copy</button>` : '<span class="dim">-</span>'}</td>
    <td>${ipSync(s)}</td>
    <td>${ver}</td>
    <td>${edgeLights(s)}</td>
    <td><div class="actions" style="margin:0">
      <button class="btn small" ${stopped ? '' : 'disabled'} onclick="serverAction(${s.id},'start')">Start</button>
      <button class="btn small danger" ${running ? '' : 'disabled'} onclick="confirmStop(${s.id},'${esc(s.instance_id)}')">Stop</button>
      <button class="btn small" ${running ? '' : 'disabled'} onclick="deployServer(${s.id})">Deploy</button>
      <button class="btn small" ${running ? '' : 'disabled'} onclick="openLogs(${s.id})">Logs</button>
      <button class="btn small" ${stopped ? '' : 'disabled'} title="${stopped ? 'Change the server size' : 'Stop the server to change its size'}" onclick="openSize(${s.id})">Size</button>
      ${offSize && stopped ? `<button class="btn small" onclick="sizeBack(${s.id})">Back to usual size</button>` : ''}
      ${s.reservation ? `<button class="btn small danger" onclick="unreserveServer(${s.id})">Cancel reservation</button>`
        : `<button class="btn small" title="Have AWS hold a machine for this server, so Start always works" onclick="reserveServer(${s.id})">Reserve</button>`}
    </div></td>
  </tr>`;
}

// The page skeleton is created once per client; refreshes only update the blocks inside.
function renderClientPage() {
  if (!$('client-top')) {
    $('client-page').innerHTML = `
      <div class="card" id="client-top"></div>
      <div class="card section"><h3>Servers</h3><div id="client-servers"></div></div>
      <div class="card section"><h3>Cost on AWS</h3><div id="client-cost"><div class="dim">Loading…</div></div></div>
      <div class="card section"><h3>Code</h3><div id="code-area"></div></div>
      <div class="card section"><h3>Cameras</h3><div id="client-cams"></div></div>
      <div class="card section"><h3>Remotes and laptops</h3><div id="client-devs"></div></div>`;
  }
  renderClientBlocks();
}

function renderClientBlocks() {
  const c = PAGE;
  const cid = esc(c.id);
  const rec = c.recommended.map(r => `${r.instance_type} (${r.cameras} cam)`).join(' + ');
  const servers = c.servers.length
    ? `<div class="table-wrap"><table><tr><th>Server</th><th>State</th><th>IP now</th><th>IP in server config</th><th>Code</th><th>Cameras</th><th></th></tr>
       ${c.servers.map(s => serverRow(c, s)).join('')}</table></div>
       <p class="dim small">When a server is stopped and started, AWS gives it a new IP. At boot the server writes its new IP
       into its own video config (✓ synced), and remotes, laptops and the website ask central for it, so nothing is edited by hand.</p>`
    : `<div class="dim">No server yet. Recommended: ${esc(rec)}.</div>`;
  const cams = c.cameras.map(k => `<tr><td>${esc(k.name)}</td><td>${esc(k.stream)}</td><td>${esc(k.camera_id)}</td>
      <td>${esc((c.servers.find(s => s.id === k.server_id) || {}).instance_id || '')}</td>
      <td><select onchange="setVideoSource('${cid}', '${esc(k.camera_id)}', this)"
            title="Who sends this drone's video to the server. The other one stops within about 30 s.">
        <option value="remote"${k.video_source === 'laptop' ? '' : ' selected'}>MK15 remote</option>
        <option value="laptop"${k.video_source === 'laptop' ? ' selected' : ''}>Laptop (OBS) - fallback</option>
      </select></td></tr>`).join('');
  const devs = c.devices.map(d => `<tr><td>${d.kind === 'remote' ? 'MK15 remote' : 'OBS laptop'}</td><td>${esc(d.label)}</td>
      <td>${esc(d.camera_id)}</td><td>${d.revoked_at ? '<span class="dim">revoked</span>' : esc(ago(d.last_seen))}</td>
      <td>${d.revoked_at ? '' : (d.kind === 'launcher'
            ? `<a class="btn small" href="${API}/devices/${d.id}/setup.exe">Setup file</a> `
            : `<button class="btn small" onclick="adminPairingCode(${d.id})">Pairing code</button> ` +
              `<button class="btn small" onclick="showDeviceLog(${d.id})">Log</button> `) +
          `<button class="btn small danger" onclick="revokeDevice(${d.id})">Revoke</button>`}</td></tr>`).join('');
  setHtml('client-top', `
    <div class="client-head">
      <span class="name">${esc(c.name)}</span><span class="dim">${cid}</span>
      <span class="tag ${esc(c.plan)}">${c.plan === 'ai' ? 'AI + auto-follow' : 'Live + camera control'}</span>
      <span class="tag">${c.camera_count} camera${c.camera_count > 1 ? 's' : ''}</span>
      ${c.auto_stop_minutes ? `<span class="tag">auto-stop ${c.auto_stop_minutes} min</span>` : ''}
      ${c.has_portal_password ? '' : '<span class="tag" style="color:var(--amber)">no portal password</span>'}
    </div>
    <div class="actions">
      ${c.servers.length ? `<button class="btn primary small" onclick="deployClient('${cid}')">Deploy this client's code to its servers</button>`
                         : `<button class="btn primary small" onclick="provision('${cid}')">Create server(s)</button>`}
      <button class="btn small" onclick="openAddServer('${cid}')">+ Server</button>
      <button class="btn small" onclick="openClientPanel('${cid}')" title="See exactly what this client sees">Open client panel ↗</button>
      <button class="btn small" onclick="openDevice('${cid}')">+ Remote / OBS laptop</button>
      <button class="btn small" onclick="openCamera('${cid}')">+ Camera</button>
      <button class="btn small" onclick="openPortalPassword('${cid}')">Portal password</button>
      <button class="btn small" onclick="revealKey('${cid}')">API key</button>
      <button class="btn small" onclick="openAutoStop('${cid}', ${c.auto_stop_minutes || 0})">Auto-stop</button>
      <button class="btn small ghost" onclick="openAttach('${cid}')">Attach existing server</button>
      <button class="btn small danger" onclick="openDeleteClient('${cid}')">Delete client</button>
    </div>`);
  setHtml('client-servers', servers);
  setHtml('client-cams', `<table><tr><th>Camera</th><th>Stream</th><th>ID</th><th>Server</th><th>Video from</th></tr>${cams || ''}</table>
    ${cams ? '' : '<div class="dim small">none</div>'}`);
  setHtml('client-devs', `<table><tr><th>Device</th><th>Label</th><th>Camera</th><th>Last seen</th><th></th></tr>${devs}</table>
    ${devs ? '' : '<div class="dim small">none</div>'}`);
  if (!$('code-area')) return;
  if (CODE.client !== c.id) openCode(CODE.component || 'edge');       // first time on this client
}

// ------------------------------------------------------------------ code: view, edit, save, deploy
const CODE = {client: null, component: 'edge', versions: null, version: null, files: [], open: null,
              original: {}, edits: {}};

async function openCode(component, version) {
  const c = PAGE;
  CODE.client = c.id;
  CODE.component = component;
  try {
    CODE.versions = await api(`/clients/${enc(c.id)}/code/${component}/versions`);
  } catch (e) { $('code-area').innerHTML = `<div class="err">${esc(e.message)}</div>`; return; }
  CODE.version = version || CODE.versions.in_use;
  CODE.edits = {}; CODE.original = {}; CODE.open = null; CODE.files = [];
  if (CODE.version) {
    try { CODE.files = (await api(`/clients/${enc(c.id)}/code/${component}/${CODE.version}/files`)).files; }
    catch (e) { toast(e.message, true); }
  }
  renderCode();
}

function versionLabel(v) {
  const own = v.client_id ? `${esc(PAGE.name)}'s own` : 'shared';
  return `${esc(v.version)} · ${own} · ${esc(ago(v.created_at))}${v.note ? ' · ' + esc(v.note) : ''}`;
}

function renderCode() {
  const comp = CODE.component, cid = esc(PAGE.id);
  const V = CODE.versions;
  const inUse = V.versions.find(v => v.version === V.in_use);
  const tabs = `<div class="tabs">
    <button class="btn small ${comp === 'edge' ? 'on' : ''}" onclick="openCode('edge')">Server code (detection, API, video config)</button>
    <button class="btn small ${comp === 'agent' ? 'on' : ''}" onclick="openCode('agent')">Remote code (MK15 gimbal agent)</button></div>`;
  if (!V.versions.length) {
    $('code-area').innerHTML = tabs + `<p class="dim">No version published yet. It is published automatically on the first
      ${comp === 'edge' ? 'server' : 'remote'}, or press Publish at the top.</p>`;
    return;
  }
  const opts = V.versions.map(v => `<option value="${esc(v.version)}" ${v.version === CODE.version ? 'selected' : ''}>${versionLabel(v)}</option>`).join('');
  const files = CODE.files.map(f => `<div class="${f.path === CODE.open ? 'sel' : ''} ${CODE.edits[f.path] !== undefined ? 'changed' : ''} ${f.editable ? '' : 'locked'}"
      ${f.editable ? `onclick="openFile('${esc(f.path)}')"` : 'title="not a text file"'}>${esc(f.path)}</div>`).join('');
  const nEdits = Object.keys(CODE.edits).length;
  $('code-area').innerHTML = tabs + `
    <div class="small">In use for ${esc(PAGE.name)}: <b>${esc(V.in_use || '-')}</b>
      ${inUse && inUse.client_id ? `(this client's own version)` : '(shared)'}
      ${inUse && inUse.client_id ? `<button class="btn small ghost" onclick="useShared('${cid}')">Go back to the shared version</button>` : ''}
    </div>
    <div class="actions">
      <label style="flex-direction:row;align-items:center;gap:8px">Viewing version
        <select id="code-version" onchange="openCode('${comp}', this.value)">${opts}</select></label>
      ${CODE.version !== V.in_use ? `<button class="btn small" onclick="useVersion('${cid}','${esc(CODE.version)}')">Use this version for ${esc(PAGE.name)}</button>` : ''}
    </div>
    <div class="code-wrap">
      <div class="files">${files}</div>
      <div>
        <div class="row-between small"><span id="code-path" class="dim">${CODE.open ? esc(CODE.open) : 'Pick a file on the left'}</span>
          <span class="dim">${nEdits ? `${nEdits} file(s) changed, not saved` : ''}</span></div>
        <textarea class="code" id="code-text" spellcheck="false" ${CODE.open ? '' : 'disabled'}></textarea>
        <div class="actions">
          <input id="code-note" placeholder="What did you change? (shown in the version list)" style="flex:1;min-width:200px">
          <button class="btn primary" ${nEdits ? '' : 'disabled'} onclick="saveCode('${cid}')">Save as ${esc(PAGE.name)}'s version</button>
          <button class="btn danger" ${nEdits ? '' : 'disabled'} onclick="discardCode()">Discard changes</button>
        </div>
        <p class="dim small">Saving makes a new version for <b>${esc(PAGE.name)} only</b> (other clients keep theirs) and checks
          Python files for mistakes first. ${comp === 'edge'
            ? 'Then press <b>Deploy this client\'s code to its servers</b>; a server that fails its health check goes back to the previous version by itself.'
            : 'This client\'s remotes install it by themselves within about 10 seconds.'}</p>
      </div>
    </div>`;
  const ta = $('code-text');
  if (CODE.open) ta.value = CODE.edits[CODE.open] ?? CODE.original[CODE.open] ?? '';
  ta.addEventListener('input', () => {
    if (!CODE.open) return;
    const changed = ta.value !== CODE.original[CODE.open];
    const was = CODE.edits[CODE.open] !== undefined;
    if (changed) CODE.edits[CODE.open] = ta.value; else delete CODE.edits[CODE.open];
    if (changed !== was) { const pos = ta.selectionStart; renderCode(); $('code-text').focus(); $('code-text').selectionStart = $('code-text').selectionEnd = pos; }
  });
  ta.addEventListener('keydown', e => {          // Tab inserts spaces instead of leaving the box
    if (e.key !== 'Tab') return;
    e.preventDefault();
    const s = ta.selectionStart;
    ta.setRangeText('    ', s, ta.selectionEnd, 'end');
    ta.dispatchEvent(new Event('input'));
  });
}

async function openFile(path) {
  if (CODE.original[path] === undefined) {
    try {
      const r = await api(`/clients/${enc(PAGE.id)}/code/${CODE.component}/${CODE.version}/file?path=${enc(path)}`);
      CODE.original[path] = r.text;
    } catch (e) { return toast(e.message, true); }
  }
  CODE.open = path;
  renderCode();
}

function discardCode() {
  if (confirm('Throw away the unsaved changes?')) { CODE.edits = {}; renderCode(); }
}

async function saveCode(cid) {
  const n = Object.keys(CODE.edits).length;
  if (!confirm(`Save ${n} changed file(s) as a new version for ${PAGE.name}?`)) return;
  try {
    const rel = await api(`/clients/${enc(cid)}/code/${CODE.component}`, 'POST',
      {base_version: CODE.version, changes: CODE.edits, note: $('code-note').value.trim()});
    toast(`Saved as ${rel.version} for ${PAGE.name}` + (CODE.component === 'edge' ? '. Press Deploy to send it to the servers.' : '. Remotes update in ~10 s.'));
    await openCode(CODE.component, rel.version);
    refresh();
  } catch (e) { toast(e.message, true); }
}

async function useVersion(cid, version) {
  if (!confirm(`Make ${version} the version ${PAGE.name} uses?`)) return;
  await act(() => api(`/clients/${enc(cid)}/code/${CODE.component}/use`, 'POST', {version}), 'Done');
  openCode(CODE.component);
}
async function useShared(cid) {
  if (!confirm(`Go back to the shared version for ${PAGE.name}? (Its own versions are kept and can be picked again.)`)) return;
  await act(() => api(`/clients/${enc(cid)}/code/${CODE.component}/use`, 'POST', {version: null}), 'Now using the shared version');
  openCode(CODE.component);
}
function openDeleteClient(cid) {
  const servers = PAGE.servers.map(s => `<li>${esc(s.instance_id)} (${esc(s.instance_type || '')}, ${esc(s.state)})</li>`).join('');
  openModal(`Delete ${PAGE.name}`, `
    <p><b>This can't be undone.</b> It will:</p>
    <ul>
      <li>terminate the client's servers in AWS: they and their disks are deleted, billing stops${servers ? `:<ul>${servers}</ul>` : ' (it has none)'}</li>
      <li>delete its API key and video password from AWS</li>
      <li>remove its cameras, remotes and laptops (they stop working at once), its own code versions and its portal login</li>
    </ul>
    <p class="dim">The activity log keeps a record of it.</p>
    <label style="flex-direction:row;align-items:center;gap:8px;color:var(--text)">
      <input type="checkbox" id="del-term" checked> Terminate its servers in AWS
      <span class="dim">(untick to keep a server you attached from elsewhere)</span></label>
    <label>Type <b>${esc(cid)}</b> to confirm<input id="del-confirm" autocomplete="off"></label>
    <div class="err" id="del-err"></div>
    <div><button class="btn danger" onclick="deleteClient('${esc(cid)}')">Delete ${esc(PAGE.name)} for good</button></div>`);
}

async function deleteClient(cid) {
  if ($('del-confirm').value.trim() !== cid) { $('del-err').textContent = `Type ${cid} exactly.`; return; }
  $('del-err').textContent = 'Deleting…';
  try {
    const r = await api(`/clients/${enc(cid)}/delete`, 'POST', {confirm: cid, terminate_servers: $('del-term').checked});
    closeModal();
    toast(`${cid} deleted. Servers terminated: ${r.terminated.length}${r.kept.length ? `, kept: ${r.kept.length}` : ''}.`);
    location.hash = '';
  } catch (e) { $('del-err').textContent = e.message; }
}

async function openClientPanel(cid) {
  const tab = window.open('about:blank', '_blank');            // opened now, so pop-up blockers allow it
  try {
    const r = await api(`/clients/${enc(cid)}/view-as`, 'POST');
    if (tab) tab.location = r.go; else location.href = r.go;
  } catch (e) { if (tab) tab.close(); toast(e.message, true); }
}

function deployClient(cid) {
  if (confirm(`Deploy ${PAGE.name}'s code to all of its running servers?`))
    act(() => api(`/clients/${enc(cid)}/deploy`, 'POST'), 'Deploy started. Follow it under Jobs.');
}

// ------------------------------------------------------------------ jobs and activity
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

// ------------------------------------------------------------------ new client and servers
function openNewClient() {
  openModal('New client', `
    <div class="form-grid">
      <label>Client ID (short code: used for their website login and in links)<input id="nc-id" placeholder="acme-farms"></label>
      <label>Name (shown in this control room)<input id="nc-name" placeholder="Acme Farms"></label>
      <label>What they get<select id="nc-plan"><option value="live">Live stream + camera control</option>
        <option value="ai">Live + AI detection + auto-follow</option></select></label>
      <label>Cameras (drones)<input id="nc-cams" type="number" min="1" max="50" value="1"></label>
    </div>
    <div id="nc-sizing" class="dim"></div>
    <label style="flex-direction:row;align-items:center;gap:8px;color:var(--text)">
      <input type="checkbox" id="nc-provision" checked> Create the server(s) now and install the code</label>
    <div class="err" id="nc-err"></div>
    <div><button class="btn primary" onclick="createClient()">Create</button></div>`);
  ['nc-plan', 'nc-cams'].forEach(id => $(id).addEventListener('input', sizingPreview));
  sizingPreview();
}

async function sizingPreview() {
  try {
    const r = await api(`/sizing?plan=${$('nc-plan').value}&cameras=${Math.max(1, +$('nc-cams').value || 1)}`);
    $('nc-sizing').innerHTML = 'Server(s) for this client: ' + r.servers.map(s => `<b>${esc(s.instance_type)}</b> for ${s.cameras} camera(s)`).join(' + ');
  } catch (e) {}
}

async function createClient() {
  const body = {id: $('nc-id').value.trim().toLowerCase(), name: $('nc-name').value.trim(), plan: $('nc-plan').value,
                cameras: +$('nc-cams').value || 1};
  let made;
  try { made = await api('/clients', 'POST', body); }
  catch (e) { $('nc-err').textContent = e.message; return; }
  let note = 'Client created.';
  if ($('nc-provision').checked) {
    try {
      const r = await api(`/clients/${enc(body.id)}/provision`, 'POST', {});
      note = `Client created. Creating ${r.servers.length} server(s): follow it under Jobs.`;
    } catch (e) { note = `Client created, but the server(s) could not be started: ${e.message}`; }
  }
  location.hash = `client/${body.id}`;
  openModal(`${esc(made.name)} is ready`, `
    <p>${esc(note)}</p>
    ${made.portal_password ? `
      <p>The client signs in on <b>livestreamxk.com</b> with:</p>
      <div class="cred"><span class="dim">Client ID</span><b>${esc(made.id)}</b>
        <span class="dim">Password</span><b id="new-pw">${esc(made.portal_password)}</b></div>
      <p class="dim small">You can see it again (and the new one if the client changes it) under <b>Portal password</b> on the client's page.</p>
      <div class="actions"><button class="btn" onclick="copy('Client ID: ${esc(made.id)}\nPassword: ' + $('new-pw').textContent)">Copy ID and password</button>
        <button class="btn primary" onclick="closeModal()">Done</button></div>`
    : `<p class="warn">No password could be made (AWS did not answer). Set one under <b>Portal password</b>.</p>
       <div class="actions"><button class="btn primary" onclick="closeModal()">Done</button></div>`}`);
}

function provision(cid) {
  const rec = PAGE.recommended.map(r => `${r.instance_type} (${r.cameras} cam)`).join(' + ');
  if (!confirm(`Create ${rec} for ${PAGE.name}? AWS bills while they run.`)) return;
  act(() => api(`/clients/${enc(cid)}/provision`, 'POST', {}), 'Creating. Follow it under Jobs.');
}

function openAddServer(cid) {
  openModal(`Add a server to ${PAGE.name}`, `
    <p class="dim">For more cameras, or to replace a server that failed to start. New cameras continue the numbering.</p>
    <div class="form-grid">
      <label>Size<select id="as-type">${SERVER_TYPES.map(t => `<option ${t === (PAGE.plan === 'ai' ? 'g4dn.xlarge' : 't3.medium') ? 'selected' : ''}>${t}</option>`).join('')}</select></label>
      <label>Kind<select id="as-role"><option value="${esc(PAGE.plan)}">${PAGE.plan === 'ai' ? 'AI' : 'Live'}</option>
        <option value="${PAGE.plan === 'ai' ? 'live' : 'ai'}">${PAGE.plan === 'ai' ? 'Live' : 'AI'}</option></select></label>
      <label>New cameras on it<input id="as-cams" type="number" min="1" max="10" value="1"></label>
    </div><div class="err" id="as-err"></div>
    <div><button class="btn primary" onclick="addServer('${esc(cid)}')">Create server</button></div>`);
}
async function addServer(cid) {
  try {
    await api(`/clients/${enc(cid)}/provision`, 'POST',
      {servers: [{instance_type: $('as-type').value, role: $('as-role').value, cameras: +$('as-cams').value || 1}]});
    closeModal(); toast('Creating. Follow it under Jobs.'); refresh();
  } catch (e) { $('as-err').textContent = e.message; }
}

// ------------------------------------------------------------------ server size
// When AWS has none of a server's usual size left in its zone, Start fails ("no spare ...").
// Switch the stopped server to a bigger size for the day, start it, and afterwards (stopped
// again) go back to its usual size. Same disk and everything on it; only the machine changes.
function serverById(id) { return (PAGE.servers || []).find(s => s.id === id); }
function openSize(id) {
  const s = serverById(id);
  if (!s) return;
  const usual = s.usual_type || s.instance_type;
  const vcpus = s.vcpus || {}, limit = s.vcpu_limit;
  const over = t => limit != null && vcpus[t] > limit;   // AWS would refuse to start it
  openModal(`Size of ${s.instance_id}`, `
    <p>Now: <b>${esc(s.instance_type || '?')}</b> · usual: <b>${esc(usual || '?')}</b></p>
    <p class="dim">Use this when Start says AWS has no spare servers of this size: pick a bigger one and press Start.
      A bigger size costs more for every hour it runs. After stopping, press <b>Back to usual size</b>.</p>
    <p class="dim">${limit != null ? `This AWS account may run <b>${limit} vCPUs</b> of these servers at once: bigger sizes are greyed out (AWS Console &gt; Service Quotas to ask for more).`
      : 'The account\'s vCPU limit could not be read: a size over it is refused by AWS at Start.'}</p>
    <div class="form-grid">
      <label>New size<select id="sz-type">${(s.sizes || []).map(t =>
        `<option value="${esc(t)}" ${t === s.instance_type ? 'selected' : ''} ${over(t) && t !== s.instance_type ? 'disabled' : ''}>${esc(t)}${vcpus[t] ? ` · ${vcpus[t]} vCPU` : ''}${t === usual ? ' (usual)' : ''}${over(t) ? ` (over the limit of ${limit})` : ''}${t.startsWith('g5') ? ' (other GPU, not yet tried here)' : ''}</option>`).join('')}</select></label>
      <label class="check"><input type="checkbox" id="sz-usual"> Make this its usual size</label>
    </div><div class="err" id="sz-err"></div>
    <div class="actions">
      <button class="btn primary" onclick="setSize(${id})">Change size</button>
      ${usual && usual !== s.instance_type ? `<button class="btn" onclick="sizeBack(${id})">Back to usual size (${esc(usual)})</button>` : ''}
    </div>`);
}
async function setSize(id) {
  const t = $('sz-type').value, makeUsual = $('sz-usual').checked;
  $('sz-err').textContent = 'Changing… (a few seconds)';
  try {
    await api(`/servers/${id}/size`, 'POST', {instance_type: t, make_usual: makeUsual});
    closeModal(); toast(`Size is now ${t}. Press Start.`); refresh();
  } catch (e) { $('sz-err').textContent = e.message; }
}
function sizeBack(id) {
  closeModal();
  act(() => api(`/servers/${id}/size`, 'POST', {usual: true}), 'Back to its usual size');
}

function serverAction(id, action) { act(() => api(`/servers/${id}/${action}`, 'POST'), `${action} sent`); }
function confirmStop(id, iid) {
  const s = serverById(id);
  const kept = s && s.reservation ? '\n\nIts reservation stays, and is billed, until you press Cancel reservation.' : '';
  if (confirm(`Stop ${iid}? Live video for this client ends until it is started again.${kept}`)) serverAction(id, 'stop');
}

// ------------------------------------------------------------------ capacity reservation
// When AWS has no spare GPU servers, no size or zone is sure to start. A reservation is:
// AWS holds one machine of the server's size in its zone, so Start always works, and bills it
// by the hour (running or not) until it is cancelled. Book it when AWS has machines (e.g. the
// evening before a flight), cancel it after.
function reservationLine(s) {
  const r = s.reservation;
  if (!r) return '';
  const hours = r.since ? ` for ${((Date.now() / 1000 - r.since) / 3600).toFixed(1)} h` : '';
  const other = r.instance_type && s.instance_type && r.instance_type !== s.instance_type
    ? `<div class="small warn">reserved ${esc(r.instance_type)}, but the server is ${esc(s.instance_type)}: Start won't use it</div>` : '';
  return `<div class="small ok">machine reserved (${esc(r.instance_type || '')})${hours} · billed until cancelled</div>${other}`;
}
function reserveServer(id) {
  const s = serverById(id);
  if (!s) return;
  if (!confirm(`Reserve one ${s.instance_type} for this server?\n\nFrom now on Start always works. AWS bills it at the server's normal hourly price for every hour it is reserved, running or not, until you press Cancel reservation.`)) return;
  act(() => api(`/servers/${id}/reserve`, 'POST'), 'Reserved: Start will work. Cancel it when you are done flying.');
}
function unreserveServer(id) {
  if (!confirm('Cancel the reservation? Its billing stops. A running server keeps running; the next Start may fail again if AWS has no spare servers.')) return;
  act(() => api(`/servers/${id}/unreserve`, 'POST'), 'Reservation cancelled');
}
function deployServer(id) { act(() => api(`/servers/${id}/deploy`, 'POST', {}), 'Deploy started. Follow it under Jobs.'); }
function deployAll() {
  if (confirm('Deploy to every running server of every client (each gets its own client\'s version)?'))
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
    const r = await api(`/servers/${id}/logs?unit=${enc($('lg-unit').value)}&lines=${$('lg-lines').value}`);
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

function openAttach(cid) {
  openModal(`Attach an existing EC2 server to ${PAGE.name}`, `
    <p class="dim">For a server you already have. It gets tagged as Agrocast's, so central may start/stop it.</p>
    <div class="form-grid">
      <label>Instance ID<input id="at-iid" placeholder="i-0123456789abcdef0"></label>
      <label>Kind<select id="at-role"><option value="${esc(PAGE.plan)}">${esc(PAGE.plan)}</option>
        <option value="${PAGE.plan === 'ai' ? 'live' : 'ai'}">${PAGE.plan === 'ai' ? 'live' : 'ai'}</option></select></label>
    </div><div class="err" id="at-err"></div>
    <div><button class="btn primary" onclick="attachServer('${esc(cid)}')">Attach</button></div>`);
}
async function attachServer(cid) {
  try {
    await api(`/clients/${enc(cid)}/servers`, 'POST', {instance_id: $('at-iid').value.trim(), role: $('at-role').value});
    closeModal(); toast('Server attached'); refresh();
  } catch (e) { $('at-err').textContent = e.message; }
}

// ------------------------------------------------------------------ cameras and devices
function openCamera(cid) {
  if (!PAGE.servers.length) return toast('Create or attach a server first', true);
  const n = PAGE.cameras.length + 1;
  openModal(`Add a camera to ${PAGE.name}`, `
    <div class="form-grid">
      <label>Name<input id="cm-name" value="Drone ${n}"></label>
      <label>Stream name<input id="cm-stream" value="${n === 1 ? 'drone' : 'drone' + n}"></label>
      <label>Server<select id="cm-server">${PAGE.servers.map(s => `<option value="${s.id}">${esc(s.instance_id)} (${esc(s.role)})</option>`).join('')}</select></label>
    </div>
    <p class="dim small">Then press Deploy so the server knows the new camera.</p>
    <div class="err" id="cm-err"></div>
    <div><button class="btn primary" onclick="addCamera('${esc(cid)}')">Add</button></div>`);
}
async function addCamera(cid) {
  const stream = $('cm-stream').value.trim();
  try {
    await api(`/clients/${enc(cid)}/cameras`, 'POST',
      {camera_id: 'cam_' + stream, name: $('cm-name').value.trim(), stream, server_id: +$('cm-server').value});
    closeModal(); toast('Camera added'); refresh();
  } catch (e) { $('cm-err').textContent = e.message; }
}

function openDevice(cid) {
  if (!PAGE.cameras.length) return toast('Add a camera first', true);
  openModal(`New device for ${PAGE.name}`, `
    <div class="form-grid">
      <label>Device<select id="dv-kind"><option value="remote">MK15 remote (gimbal control)</option>
        <option value="launcher">OBS laptop (fallback only)</option></select></label>
      <label>Camera<select id="dv-cam">${PAGE.cameras.map(k => `<option value="${esc(k.camera_id)}">${esc(k.name)} (${esc(k.stream)})</option>`).join('')}</select></label>
      <label>Label<input id="dv-label" placeholder="e.g. RC #2"></label>
    </div>
    <div class="err" id="dv-err"></div>
    <div><button class="btn primary" onclick="addDevice('${esc(cid)}')">Create</button></div>
    <div id="dv-out"></div>`);
}
async function addDevice(cid) {
  try {
    const d = await api(`/clients/${enc(cid)}/devices`, 'POST',
      {kind: $('dv-kind').value, camera_id: $('dv-cam').value, label: $('dv-label').value.trim()});
    let html = `<p>Done. Set it up here before it goes to the client: clients don't set up devices themselves.</p>`;
    if (d.kind === 'remote') {
      html += `<div class="actions"><button class="btn primary" onclick="adminPairingCode(${d.id})">Get a pairing code now</button></div>`;
    } else {
      html += `<div class="actions"><a class="btn primary" href="${API}/devices/${d.id}/setup.exe">Download the drone PC setup file</a></div>`;
    }
    $('dv-out').innerHTML = html;
    refresh();
  } catch (e) { $('dv-err').textContent = e.message; }
}
async function adminPairingCode(id) {
  try {
    const r = await api(`/devices/${id}/pairing-code`, 'POST');
    openModal('MK15 pairing code', `<div style="font-size:30px;font-weight:700;letter-spacing:3px">${esc(r.code)}</div>
      <p>Before the MK15 goes to the client: install the <b>Agrocast Remote</b> app on it
      (<a href="${API}/remote-app.apk">download</a>), open it and type this code. It works once, for
      ${Number(r.valid_minutes) || 30} minutes. After that the MK15 starts by itself at every power-on and takes its
      updates from the control room (Publish the remote code): the client only switches it on.</p>`);
  } catch (e) { toast(e.message, true); }
}

// What the MK15 reported about itself: camera model, zoom answers, temperature readings...
async function showDeviceLog(id) {
  try {
    const r = await api(`/devices/${id}/log`);
    const text = r.lines.length ? r.lines.map(l => l.line).join('\n') : 'Nothing reported yet (it sends every few seconds while running).';
    openModal('MK15 log (newest last)', `<pre style="max-height:60vh;overflow:auto;white-space:pre-wrap;font-size:11px">${esc(text)}</pre>
      <div class="actions"><button class="btn small" onclick="showDeviceLog(${id})">Refresh</button></div>`);
  } catch (e) { toast(e.message, true); }
}

function setVideoSource(cid, camId, sel) {
  const to = sel.value;
  const msg = to === 'remote'
    ? "Send this drone's video from its MK15 remote?\n\nClose OBS on this drone's laptop first: laptops with the older launcher keep streaming and would fight the MK15 for the video."
    : "Send this drone's video from the laptop (OBS) again? The MK15 stops sending within about 30 s; then start the launcher.";
  if (!confirm(msg)) { sel.value = to === 'remote' ? 'laptop' : 'remote'; return; }
  act(() => api(`/clients/${enc(cid)}/cameras/${enc(camId)}/video-source`, 'POST', {source: to}),
      to === 'remote' ? 'Video now from the MK15' : 'Video now from the laptop');
}

function revokeDevice(id) {
  if (confirm('Revoke this device? It stops working immediately.'))
    act(() => api(`/devices/${id}/revoke`, 'POST'), 'Revoked');
}

// ------------------------------------------------------------------ client settings
// The client's current website password (also the one they changed it to), new ones
// generated as <client id>@<digits>, or one typed here. Every look is in the activity log.
async function openPortalPassword(cid) {
  openModal(`Portal password for ${esc(cid)}`, '<div class="dim">Loading…</div>');
  let cur = null;
  try { cur = await api(`/clients/${enc(cid)}/portal-password`); }
  catch (e) { $('modal-body').innerHTML = `<div class="err">${esc(e.message)}</div>`; return; }
  const now = cur.password
    ? `<div class="cred"><span class="dim">Client ID</span><b>${esc(cid)}</b>
         <span class="dim">Password</span><b id="pp-now">${esc(cur.password)}</b></div>
       <div class="actions"><button class="btn" onclick="copy('Client ID: ${esc(cid)}\nPassword: ' + $('pp-now').textContent)">Copy ID and password</button></div>`
    : `<p class="warn">${cur.set ? 'This password was set before passwords were kept, so it can\'t be shown. Generate a new one and give it to the client.'
                                  : 'No password yet: the client can\'t sign in.'}</p>`;
  $('modal-body').innerHTML = `
    <p class="dim">The client signs in on livestreamxk.com with client ID <b>${esc(cid)}</b> and this password.
      If they change it, the new one shows here.</p>
    ${now}
    <h4 style="margin:18px 0 6px">Give a new password</h4>
    <div class="actions"><button class="btn primary" onclick="setPortalPassword('${esc(cid)}', true)">Generate new (${esc(cid)}@digits)</button></div>
    <label>Or type one (10+ characters)<input id="pp-pass" type="text" autocomplete="off"></label>
    <div class="actions"><button class="btn" onclick="setPortalPassword('${esc(cid)}', false)">Save this one</button></div>
    <p class="dim small">The old password stops working at once.</p>
    <div class="err" id="pp-err"></div>`;
}
function randomPassword() {             // for admin passwords (Admins window)
  const a = new Uint8Array(12); crypto.getRandomValues(a);
  return Array.from(a, b => 'abcdefghjkmnpqrstuvwxyz23456789'[b % 31]).join('').replace(/(.{4})(?=.)/g, '$1-');
}
async function setPortalPassword(cid, generate) {
  try {
    await api(`/clients/${enc(cid)}/portal-password`, 'POST', generate ? {generate: true} : {password: $('pp-pass').value});
    toast('New password saved');
    openPortalPassword(cid);
    refresh();
  } catch (e) { $('pp-err').textContent = e.message; }
}

async function revealKey(cid) {
  if (!confirm('Show this client\'s API key? (This is logged.)')) return;
  try {
    const r = await api(`/clients/${enc(cid)}/api-key`);
    openModal(`API key for ${cid}`, `<div class="secret" id="key-out">${esc(r.api_key)}</div>
      <p class="dim small">Made by central when the client's first server was created: 32 random bytes, stored only in AWS
      Parameter Store as ${esc(r.parameter)}. This client's servers get it during deploy and its remotes from central.
      No other client has it.</p>
      <div class="actions"><button class="btn" onclick="copy($('key-out').textContent)">Copy</button></div>`);
  } catch (e) { toast(e.message, true); }
}

function openAutoStop(cid, minutes) {
  openModal(`Auto-stop for ${cid}`, `
    <p class="dim">Stop the server(s) when no camera sends video and no remote is connected for this long.
      Never stops a server it can't check.</p>
    <label>Minutes (empty = off)<input id="as-min" type="number" min="5" max="1440" value="${minutes || ''}"></label>
    <div class="err" id="as-min-err"></div>
    <div><button class="btn primary" onclick="setAutoStop('${esc(cid)}')">Save</button></div>`);
}
async function setAutoStop(cid) {
  const v = $('as-min').value.trim();
  try { await api(`/clients/${enc(cid)}/auto-stop`, 'POST', {minutes: v ? +v : null}); closeModal(); refresh(); }
  catch (e) { $('as-min-err').textContent = e.message; }
}

// ------------------------------------------------------------------ shared versions (top bar)
function publish(kind) {
  const what = kind === 'edge' ? 'server code' : 'remote code';
  if (!confirm(`Package the ${what} on this machine as a new SHARED version? Clients with their own version are not affected.`)) return;
  act(() => api(`/${kind === 'edge' ? 'edge' : 'agent'}/publish`, 'POST'), 'Published');
}

async function openReleases(kind) {
  const base = kind === 'edge' ? 'edge' : 'agent';
  try {
    const list = (await api(`/${base}/releases`)).releases.filter(r => !r.client_id);
    openModal(kind === 'edge' ? 'Shared server code versions' : 'Shared remote code versions', list.length ? `<table>
      <tr><th>Version</th><th>Published</th><th>By</th><th></th></tr>
      ${list.map(r => `<tr><td>${esc(r.version)}${r.is_current ? ' <span class="tag live">current</span>' : ''}</td>
        <td>${esc(ago(r.created_at))}</td><td>${esc(r.created_by || '')}</td>
        <td>${r.is_current ? '' : `<button class="btn small" onclick="setCurrent('${base}','${esc(r.version)}')">Make current (roll back)</button>`}</td></tr>`).join('')}
      </table>` : '<p class="dim">Nothing published yet.</p>');
  } catch (e) { toast(e.message, true); }
}
function setCurrent(base, version) {
  act(() => api(`/${base}/current`, 'POST', {version}), `Shared version is now ${version}`).then(() => closeModal());
}

// ------------------------------------------------------------------ admins (who can sign in here)
async function openAdmins() {
  try {
    const r = await api('/admins');
    openModal('Admins', `<table>
      <tr><th>Username</th><th>Added</th><th></th></tr>
      ${r.admins.map(a => `<tr><td>${esc(a.username)}${a.username === r.you ? ' <span class="tag">you</span>' : ''}</td>
        <td>${esc(when(a.created_at))}</td>
        <td><button class="btn small" data-name="${esc(a.username)}" onclick="editAdmin(this.dataset.name)">Reset password</button>
          ${a.username === r.you || r.admins.length < 2 ? '' :
            `<button class="btn small danger" data-name="${esc(a.username)}" onclick="removeAdmin(this.dataset.name)">Remove</button>`}</td></tr>`).join('')}
      </table>
      <h3 id="adm-heading" style="margin-top:18px">Add an admin</h3>
      <p class="dim small">Admins sign in on the website with this username and password, and can do everything here.
        To change your own password, use "Change password" on the website's sign-in screen.</p>
      <label>Username<input id="adm-user" autocomplete="off"></label>
      <label>Password (12+ characters)<input id="adm-pass" type="text" autocomplete="off"></label>
      <div class="actions"><button class="btn" onclick="$('adm-pass').value=randomPassword()">Generate</button>
        <button class="btn primary" onclick="saveAdmin()">Save</button></div>
      <div class="err" id="adm-err"></div><div id="adm-done"></div>`);
  } catch (e) { toast(e.message, true); }
}
function editAdmin(name) {
  $('adm-heading').textContent = `New password for ${name}`;
  $('adm-user').value = name;
  $('adm-pass').value = '';
  $('adm-pass').focus();
}
async function saveAdmin() {
  const username = $('adm-user').value.trim(), password = $('adm-pass').value;
  try {
    const r = await api('/admins', 'POST', {username, password});
    toast(r.status === 'added' ? `${username} added` : `New password saved for ${username}`);
    await openAdmins();
    if ($('adm-done')) $('adm-done').innerHTML = `<p class="dim small">Give ${esc(username)} this password now (it isn't shown again):</p>
      <div class="secret">${esc(password)}</div>
      <div class="actions"><button class="btn small" data-pw="${esc(password)}" onclick="copy(this.dataset.pw)">Copy</button></div>`;
    refresh();
  } catch (e) { $('adm-err').textContent = e.message; }
}
async function removeAdmin(name) {
  if (!confirm(`Remove admin ${name}? They are signed out and can't sign in again.`)) return;
  await act(() => api(`/admins/${enc(name)}/remove`, 'POST'), `${name} removed`);
  openAdmins();
}

start();
