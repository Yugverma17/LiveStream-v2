// ── FULLSCREEN ──
// Fullscreen the video's tile, not the <video> itself: a fullscreen <video> gets the browser's
// player bar (timer, pause, menu), which means nothing for a live stream. The tile keeps our
// own overlays too (detection boxes, temperature readings, follow banner).
function fullscreen(camId){
  const v=document.getElementById('video-'+camId);
  if(!v)return;
  const tile=v.parentElement;
  const fsEl=document.fullscreenElement||document.webkitFullscreenElement;
  if(fsEl){(document.exitFullscreen||document.webkitExitFullscreen).call(document);return;}
  const go=tile.requestFullscreen||tile.webkitRequestFullscreen;
  if(go){const r=go.call(tile);if(r&&r.catch)r.catch(()=>{});}
}

// ── THEME ──
function toggleTheme(){
  isLightTheme=!isLightTheme;
  document.documentElement.setAttribute('data-theme',isLightTheme?'light':'');
  document.getElementById('theme-track').className='toggle-track'+(isLightTheme?' on':'');
  document.getElementById('theme-label').textContent=isLightTheme?'Light mode':'Dark mode';
}

// ── API STATUS ──
function setApiStatus(ok){const dot=document.getElementById('api-dot');if(dot)dot.className='api-dot'+(ok?' ok':' err');}

// ── SIDEBAR TABS ──
function switchTab(name,btn){
  document.querySelectorAll('.tab-panel').forEach(p=>p.classList.remove('active'));
  document.querySelectorAll('.tab-btn').forEach(b=>b.classList.remove('active'));
  const panel=document.getElementById('tab-'+name);
  if(panel)panel.classList.add('active');
  if(btn)btn.classList.add('active');
}

// ── HEADER TELEMETRY ── (read-only: derives from existing state, drives nothing)
setInterval(()=>{
  const c=document.getElementById('telem-cams');
  const l=document.getElementById('telem-links');
  const k=document.getElementById('clock');
  if(c)c.textContent=cameras.length;
  if(l)l.textContent=cameras.filter(x=>{const o=document.getElementById('offline-'+x.id);return !!o&&o.style.display==='none';}).length;
  if(k)k.textContent=new Date().toUTCString().slice(17,25);
},1000);
