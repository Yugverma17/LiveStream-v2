// ── COUNTS ──
let latestCounts={};

async function fetchCounts(){
  try{
    const r=await fetch(edgeUrl(`get_counts`));
    if(!r.ok){setApiStatus(false);return;}
    setApiStatus(true);
    latestCounts=await r.json();
    renderCountsForCamera();
  }catch(e){setApiStatus(false);}
}

function renderCountsForCamera(){
  const sel=document.getElementById('counts-cam-selector');
  const selectedCam=sel?sel.value:'all';
  const grid=document.getElementById('counts-grid');
  const colors={0:'#e63946',56:'#f4a261',63:'#4895ef'};

  // Filter data by selected camera
  let filteredData={};
  if(selectedCam==='all'){
    filteredData=latestCounts;
  } else {
    if(latestCounts[selectedCam]) filteredData={[selectedCam]:latestCounts[selectedCam]};
  }

  const allCids=new Set();
  Object.values(filteredData).forEach(d=>Object.keys(d).forEach(k=>allCids.add(k)));
  if(!allCids.size){grid.innerHTML='<div style="font-size:12px;color:var(--dim);text-align:center;padding:10px;">No active detections</div>';return;}
  let html='';
  allCids.forEach(cid=>{
    const first=Object.values(filteredData)[0];
    const label=(first&&first[cid]&&first[cid].label)||`class ${cid}`;
    const color=colors[cid]||'#74c69d';
    let inFrame=0,total=0,unique=0;
    // Number(): counts come from the server; a string here would otherwise be pasted into the HTML
    Object.values(filteredData).forEach(d=>{if(d[cid]){inFrame+=Number(d[cid].in_frame)||0;total+=Number(d[cid].total)||0;unique+=Number(d[cid].unique)||0;}});
    html+=`<div class="count-card"><div class="count-card-hd"><div class="count-dot" style="background:${color}"></div><span class="count-label" style="color:${color}">${esc(label)}</span></div><div class="count-rows"><div class="count-row"><span class="count-key">In frame</span><span class="count-num">${inFrame}</span></div><div class="count-row"><span class="count-key">Total</span><span class="count-num">${total}</span></div><div class="count-row"><span class="count-key">Unique</span><span class="count-num" style="color:var(--cy);text-shadow:0 0 12px rgba(34,211,238,.4);">${unique}</span></div></div></div>`;
  });
  grid.innerHTML=html;
}

// ── SESSIONS ──
async function fetchSessions(){
  try{const r=await fetch(edgeUrl(`get_sessions`));if(r.ok){sessions=await r.json();renderSessions();}}catch(e){}
}
function renderSessions(){
  const tbody=document.getElementById('sessions-body');
  const sel=document.getElementById('sessions-cam-selector');
  const selectedCam=sel?sel.value:'all';
  const filtered=selectedCam==='all'?sessions:sessions.filter(s=>s.camera_id===selectedCam);
  if(!filtered.length){tbody.innerHTML='<tr><td colspan="3" style="color:var(--dim);text-align:center;padding:10px;">No sessions yet</td></tr>';return;}
  tbody.innerHTML=filtered.slice(0,20).map(s=>{
    const t=new Date(s.start*1000).toLocaleTimeString([],{hour:'2-digit',minute:'2-digit'});
    return`<tr><td>${esc(s.camera||'—')}</td><td>${t}</td><td style="font-family:'JetBrains Mono',monospace">${esc(String(s.model||'').replace('yolov8','v8').replace('.pt',''))}</td></tr>`;
  }).join('');
}
// ── SESSION CONTROL ──
let sessionRunning = false;
let sessionStartTime = 0;
let sessionTimer = null;

async function startSession(){
  if(!currentIP||!currentKey){alert('Connect to a server first.');return;}
  try{
    const r = await fetch(edgeUrl(`start_session`),{
      method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({})
    });
    if(r.ok){
      sessionRunning = true;
      sessionStartTime = Date.now();
      document.getElementById('start-session-btn').style.display='none';
      document.getElementById('stop-session-btn').style.display='block';
      document.getElementById('session-status-badge').style.display='inline';
      // Reset local counts display
      latestCounts={};
      renderCountsForCamera();
    }
  }catch(e){alert('Failed to start session.');}
}

async function stopSession(){
  if(!currentIP||!currentKey)return;
  // Gather current config
  const cam = cameras[0];
  const cfg = cam ? camConfigs[cam.id]||{} : {};
  try{
    const r = await fetch(edgeUrl(`stop_session`),{
      method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({
        camera: (cam&&cam.name)||'All Cameras',
        camera_id: (cam&&cam.id)||'',
        model: cfg.model||'yolov8s.pt',
        conf: cfg.conf||0.25,
        classes: Object.values(cfg.classes||{})
      })
    });
    if(r.ok){
      sessionRunning = false;
      document.getElementById('start-session-btn').style.display='block';
      document.getElementById('stop-session-btn').style.display='none';
      document.getElementById('session-status-badge').style.display='none';
      fetchSessions();
      alert('Session saved!');
    }
  }catch(e){alert('Failed to stop session.');}
}

async function clearAllSessions(){
  if(!confirm('Delete all saved sessions?'))return;
  try{
    await fetch(edgeUrl(`clear_sessions`),{
      method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({})
    });
    sessions=[];
    renderSessions();
  }catch(e){}
}

// Check session status on connect
async function checkSessionStatus(){
  try{
    const r=await fetch(edgeUrl(`get_session_status`));
    if(r.ok){
      const d=await r.json();
      if(d.active){
        sessionRunning=true;
        document.getElementById('start-session-btn').style.display='none';
        document.getElementById('stop-session-btn').style.display='block';
        document.getElementById('session-status-badge').style.display='inline';
      }
    }
  }catch(e){}
}

function downloadCSV(){
  const sel=document.getElementById('sessions-cam-selector');
  const selectedCam=sel?sel.value:'all';
  const filtered=selectedCam==='all'?sessions:sessions.filter(s=>s.camera_id===selectedCam);
  if(!filtered.length){alert('No sessions to download.');return;}
  const selCam=cameras.find(c=>c.id===selectedCam);
  const camLabel=selectedCam==='all'?'all':(selCam&&selCam.name)||selectedCam;
  const h=['Session ID','Camera','Start','End','Model','Conf','Classes','Counts'];
  const rows=filtered.map(s=>[s.id,s.camera,new Date(s.start*1000).toLocaleString(),new Date(s.end*1000).toLocaleString(),s.model,s.conf,(s.classes||[]).join('; '),JSON.stringify(s.counts||{})]);
  const csv=[h,...rows].map(r=>r.map(v=>`"${String(v).replace(/"/g,'""')}"`).join(',')).join('\n');
  const a=document.createElement('a');a.href='data:text/csv;charset=utf-8,'+encodeURIComponent(csv);
  a.download=`agrocast_${camLabel}_sessions_${Date.now()}.csv`;a.click();
}
