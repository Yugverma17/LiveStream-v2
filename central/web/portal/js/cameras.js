// ── CAMERAS ──
async function loadCameras(){
  try{
    const r=await portalCameras();
    if(r.ok){cameras=await r.json();setApiStatus(true);}
    else{setApiStatus(false);useFallback();}
  }catch(e){setApiStatus(false);useFallback();}
  cameras.forEach(c=>{if(!camStreamType[c.id])camStreamType[c.id]='raw';});
  renderCameraList();
  renderStreamGrid();
  updateConfigCamSelector();
}
function useFallback(){cameras=[];}

function renderCameraList(){
  document.getElementById('camera-list').innerHTML=cameras.map(c=>`
    <div class="camera-item" data-cam="${esc(c.id)}">
      <div class="cam-health ${streamPCs[c.id]?'live':''}" id="health-${esc(c.id)}"></div>
      <div class="cam-info"><div class="cam-name">${esc(c.name)}</div><div class="cam-path">${esc(c.stream)}/${esc(c.ai_stream)}</div></div>
      <div class="cam-actions">
        <button class="cam-btn" onclick="openRename(camOf(this))"><svg viewBox="0 0 24 24"><path d="M11 4H4a2 2 0 00-2 2v14a2 2 0 002 2h14a2 2 0 002-2v-7"/><path d="M18.5 2.5a2.121 2.121 0 013 3L12 15l-4 1 1-4 9.5-9.5z"/></svg></button>
        <button class="cam-btn" onclick="removeCamera(camOf(this))"><svg viewBox="0 0 24 24"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14H6L5 6"/></svg></button>
      </div>
    </div>`).join('');
}

// ── AUTO GRID ──
function getGridClass(n){
  if(n<=1)return'g1';if(n===2)return'g2';if(n===3)return'g3';
  if(n===4)return'g4';if(n===5)return'g5';if(n===6)return'g6';
  if(n===7)return'g7';if(n===8)return'g8';if(n===9)return'g9';
  return'g10';
}

// ── WHICH DRONES TO SHOW ── all by default; ticked off ones leave the grid and stop
// receiving video (saves bandwidth). Remembered in this browser only.
const HIDDEN_KEY='agrocast_hidden_cams';
let hiddenCams=(()=>{try{return JSON.parse(localStorage.getItem(HIDDEN_KEY)||'[]');}catch(e){return [];}})();
function saveHiddenCams(){try{localStorage.setItem(HIDDEN_KEY,JSON.stringify(hiddenCams));}catch(e){}}
function shownCameras(){
  const s=cameras.filter(c=>hiddenCams.indexOf(c.id)<0);
  return s.length?s:cameras;                       // never an empty grid
}
function renderShowPicker(){
  const menu=document.getElementById('show-picker-menu');
  const label=document.getElementById('show-picker-label');
  if(!menu||!label)return;
  const shown=shownCameras();
  label.textContent=shown.length===cameras.length?'Show: all drones'
    :shown.length===1?'Show: '+shown[0].name:`Show: ${shown.length} of ${cameras.length} drones`;
  menu.innerHTML=`<label class="show-all"><input type="checkbox" onchange="showAllCams()" ${shown.length===cameras.length?'checked':''}> All drones</label>`+
    cameras.map(c=>`<label data-cam="${esc(c.id)}"><input type="checkbox" onchange="toggleShownCam(camOf(this),this.checked)" ${shown.indexOf(c)>=0?'checked':''}> ${esc(c.name)}</label>`).join('');
}
function toggleShownCam(camId,on){
  if(on)hiddenCams=hiddenCams.filter(id=>id!==camId);
  else{
    if(shownCameras().length<=1){renderShowPicker();return;}   // keep at least one drone on screen
    if(hiddenCams.indexOf(camId)<0)hiddenCams.push(camId);
  }
  saveHiddenCams();renderStreamGrid();
}
function showAllCams(){hiddenCams=[];saveHiddenCams();renderStreamGrid();}

function renderStreamGrid(){
  const grid=document.getElementById('stream-grid');
  renderShowPicker();
  // drones taken off the screen: save any recording, stop their video
  Object.keys(streamPCs).forEach(id=>{
    if(shownCameras().some(c=>c.id===id))return;
    if(recorders[id])stopCamRecord(id);
    try{streamPCs[id].close();}catch(e){}
    delete streamPCs[id];
  });
  if(!cameras.length){
    grid.className='stream-grid g1';
    grid.innerHTML=`<div style="display:flex;flex-direction:column;align-items:center;justify-content:center;height:100%;color:var(--dim);gap:12px;">
      <svg width="48" height="48" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5"><path d="M15 10l4.553-2.277A1 1 0 0121 8.68v6.64a1 1 0 01-1.447.894L15 14M3 8a2 2 0 012-2h10a2 2 0 012 2v8a2 2 0 01-2 2H5a2 2 0 01-2-2V8z"/></svg>
      <div style="font-size:16px;font-weight:700;">No cameras added</div>
      <div style="font-size:13px;">Add a camera from the sidebar to get started</div>
    </div>`;
    return;
  }
  const shown=shownCameras();
  const n=shown.length||1;
  grid.className=`stream-grid ${getGridClass(n)}`;
  grid.innerHTML=shown.map(c=>{
    const isAI=camStreamType[c.id]==='ai';
    const id=esc(c.id);
    return`<div class="stream-card" id="card-${id}" data-cam="${id}">
      <div class="stream-card-header">
        <div class="stream-card-health" id="card-health-${id}"></div>
        <span class="stream-card-name">${esc(c.name)}</span>
        <div class="stream-type-sel">
          <button class="stream-type-btn ${!isAI?'active':''}" onclick="switchStream(camOf(this),'raw')">Live</button>
          <button class="stream-type-btn ${isAI?'active':''}" onclick="switchStream(camOf(this),'ai')">AI</button>
        </div>
        <div class="stream-card-actions">
          <button class="stream-action" onclick="toggleCamRecord(camOf(this))" id="rec-${id}" title="Record"><svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="8"/></svg></button>
          <button class="stream-action" onclick="snapshot(camOf(this))" title="Snapshot"><svg viewBox="0 0 24 24"><path d="M23 19a2 2 0 01-2 2H3a2 2 0 01-2-2V8a2 2 0 012-2h4l2-3h6l2 3h4a2 2 0 012 2z"/><circle cx="12" cy="13" r="4"/></svg></button>
          <button class="stream-action" onclick="toggleOverlay(camOf(this))" id="overlay-${id}" title="Toggle Overlay" style="font-size:10px;font-weight:700;color:var(--g4);">OSD</button>
          <button class="stream-action" onclick="fullscreen(camOf(this))" title="Fullscreen"><svg viewBox="0 0 24 24"><path d="M8 3H5a2 2 0 00-2 2v3m18 0V5a2 2 0 00-2-2h-3m0 18h3a2 2 0 002-2v-3M3 16v3a2 2 0 002 2h3"/></svg></button>
        </div>
      </div>
      <div class="video-wrap">
        <video id="video-${id}" autoplay muted playsinline></video>
        <div class="detect-overlay" id="detect-overlay-${id}"></div>
        <div class="follow-banner" id="follow-banner-${id}"><div class="fb-dot"></div><span class="fb-label">Following</span><button class="fb-stop" onclick="stopFollow(camOf(this))">Stop</button></div>
        <div class="gimbal-drag-indicator" id="gimbal-drag-${id}"><div class="gimbal-drag-thumb"></div></div>
        <div class="limit-edges" id="limit-edges-${id}">${LIMIT_SIDES.map(s=>`<div class="limit-edge ${s}"><span>Max ${s}</span></div>`).join('')}</div>
        <div class="video-offline" id="offline-${id}">
          <svg viewBox="0 0 24 24"><path d="M8.1 13.34l2.83-2.83L3.91 3.5 2.5 4.91l5.6 8.43zm9.07-4.21c1.09.73 1.97 1.7 2.57 2.84l-2 2c-.46-.82-1.07-1.53-1.8-2.09l1.23-2.75z"/></svg>
          <p id="offline-text-${id}">Stream offline</p>
        </div>
      </div>
    </div>`;
  }).join('');
  shown.forEach(c=>connectCamera(c));
  shown.forEach(c=>attachGimbalDrag(c.id));
}

// ── STREAM TYPE ──
function switchStream(camId,type){
  camStreamType[camId]=type;
  const card=document.getElementById('card-'+camId);
  if(card) card.querySelectorAll('.stream-type-btn').forEach(btn=>{
    btn.classList.toggle('active',(type==='raw'&&btn.textContent==='Live')||(type==='ai'&&btn.textContent==='AI'));
  });
  const cam=cameras.find(c=>c.id===camId);
  if(cam)connectCamera(cam);
}

// ── CONNECT ──
// Show each frame as soon as it can be decoded: the browser's own jitter buffer adds delay
// (worse for aiming the gimbal than an occasional rough frame). Older browsers have neither.
function lowLatencyReceiver(receiver){
  try{
    if(!receiver)return;
    if('jitterBufferTarget' in receiver)receiver.jitterBufferTarget=0;
    else if('playoutDelayHint' in receiver)receiver.playoutDelayHint=0;
  }catch(e){}
}
// A drone's stream restarts when its picture changes (ZT6 Thermal / Main / Both): reconnect
// soon, then less often (the server takes the new stream within a few seconds)
let camRetries={};
function retryCamera(cam,pc){
  if(streamPCs[cam.id]!==pc)return;              // already reconnected or closed
  const n=camRetries[cam.id]||0;camRetries[cam.id]=n+1;
  setTimeout(()=>{if(streamPCs[cam.id]===pc)connectCamera(cam);},[1000,2000,4000,6000][Math.min(n,3)]);
}
// A picture that stops moving (the stream restarted, the connection stays up) counts as offline
function watchPicture(cam,pc,video){
  let last=-1,still=0;
  const t=setInterval(()=>{
    if(streamPCs[cam.id]!==pc){clearInterval(t);return;}
    if(document.hidden){still=0;return;}          // (background tabs may not update the picture)
    const now=video.currentTime;
    if(now>0&&now===last){
      if(++still>=3){clearInterval(t);setStreamLive(cam.id,false);retryCamera(cam,pc);}
    }else{
      if(now>0&&now>last)camRetries[cam.id]=0;
      still=0;last=now;
    }
  },1000);
}
async function connectCamera(cam){
  const type=camStreamType[cam.id]||'raw';
  const path=type==='ai'?cam.ai_stream:cam.stream;
  const url=whepUrl(cam,path);
  const video=document.getElementById('video-'+cam.id);
  if(!video)return;
  if(recorders[cam.id])stopCamRecord(cam.id);    // save a recording before its stream goes away
  if(streamPCs[cam.id]){try{streamPCs[cam.id].close();}catch(e){}delete streamPCs[cam.id];}
  const offlineText=document.getElementById('offline-text-'+cam.id);
  if(offlineText&&!camSwitching[cam.id]){offlineText.textContent='Connecting…';offlineText.classList.add('connecting');}
  let pc=null;
  try{
    pc=new RTCPeerConnection({iceServers:[
      {urls:'stun:stun.l.google.com:19302'}
      // TURN server removed 2026-07-30: pointed at 13.233.127.84, the OLD/original
      // AWS account's server, which no longer exists post-migration. A dead TURN
      // candidate can add real ICE-negotiation delay on networks that need relay,
      // for zero benefit. No TURN is provisioned on the current infra - re-add here
      // if a coturn instance is stood up on the new streaming server.
    ]});
    streamPCs[cam.id]=pc;
    const ms=new MediaStream();video.srcObject=ms;
    let watched=false;
    pc.ontrack=evt=>{lowLatencyReceiver(evt.receiver);ms.addTrack(evt.track);video.play().catch(()=>{});setStreamLive(cam.id,true);
      if(!watched){watched=true;watchPicture(cam,pc,video);}};
    pc.oniceconnectionstatechange=()=>{
      if(pc.iceConnectionState==='disconnected'||pc.iceConnectionState==='failed'){
        setStreamLive(cam.id,false);retryCamera(cam,pc);
      }
    };
    pc.addTransceiver('video',{direction:'recvonly'});pc.addTransceiver('audio',{direction:'recvonly'});
    if(pc.getReceivers)pc.getReceivers().forEach(lowLatencyReceiver);
    const offer=await pc.createOffer();await pc.setLocalDescription(offer);
    await new Promise(res=>{
      if(pc.iceGatheringState==='complete'){res();return;}
      pc.onicegatheringstatechange=()=>{if(pc.iceGatheringState==='complete')res();};
      setTimeout(res,1000);   // the server has a public IP, so local candidates are enough to start
    });
    const resp=await fetch(url,{method:'POST',headers:{'Content-Type':'application/sdp'},body:pc.localDescription.sdp});
    if(!resp.ok)throw new Error('WHEP '+resp.status);
    await pc.setRemoteDescription({type:'answer',sdp:await resp.text()});
  }catch(e){
    setStreamLive(cam.id,false);
    if(pc&&streamPCs[cam.id]===pc)retryCamera(cam,pc);
    else if(!pc)setTimeout(()=>connectCamera(cam),6000);   // (no WebRTC at all: as before)
  }
}

// ── VIEW SWITCH (ZT6 Thermal / Main / Both) ── the camera changes its picture and the drone's
// stream restarts: "Switching to …" covers the video until the new picture moves, instead of a
// frozen frame, "offline" and a reconnect that look like a fault
// When the cover goes: Thermal (640x512 on a ZT6) <-> Main / Both (1280x720) changes the picture's
// size, so on the Live stream the cover waits for the new size: the old picture keeps playing for a
// few seconds, then stops, then the stream restarts (lifting earlier showed Thermal again, then
// "offline", then Main). Main <-> Both keeps the size and the stream; the AI stream always has one size.
const SWITCH_SAME_SIZE_MS=3500;  // no size change expected: the camera has switched by then
const SWITCH_AI_MS=6000;         // AI stream: the worker takes the new picture a little later
const SWITCH_NO_RESTART_MS=10000;// a size change expected but the stream never stopped: it didn't change
const SWITCH_GIVE_UP_MS=25000;   // the usual offline / reconnect handling takes over
let camSwitching={};             // camera id -> {since, w, h, last, stalled, resize}
function switchResizes(fromView,toView){
  if(!fromView||!toView)return null;               // not known
  return (fromView==='thermal')!==(toView==='thermal');
}
function showSwitching(camId,viewName,resize){
  const video=document.getElementById('video-'+camId);
  if(!video)return;
  const prev=camSwitching[camId];
  if(prev)clearInterval(prev.timer);
  const ai=camStreamType[camId]==='ai';
  const s={since:Date.now(),w:video.videoWidth,h:video.videoHeight,last:video.currentTime,stalled:false,
    resize:ai?false:resize};                         // true / false / null (not known)
  const waitMs=ai?SWITCH_AI_MS:SWITCH_SAME_SIZE_MS;
  camSwitching[camId]=s;
  const offline=document.getElementById('offline-'+camId), text=document.getElementById('offline-text-'+camId);
  if(offline){offline.style.display='flex';offline.classList.add('switching');}
  if(text){text.textContent='Switching to '+viewName+'…';text.classList.add('connecting');}
  s.timer=setInterval(()=>{
    if(camSwitching[camId]!==s){clearInterval(s.timer);return;}
    const now=video.currentTime, moving=now>0&&now!==s.last;
    s.last=now;
    if(!moving)s.stalled=true;                       // the old stream ended (a restart is under way)
    const age=Date.now()-s.since;
    const resized=video.videoWidth!==s.w||video.videoHeight!==s.h;
    const ready=s.resize===true?(resized||(age>=SWITCH_NO_RESTART_MS&&!s.stalled))
      :s.resize===false?(resized||age>=waitMs)
      :(resized||age>=SWITCH_NO_RESTART_MS);
    if(age>SWITCH_GIVE_UP_MS||(moving&&ready)){
      clearInterval(s.timer);delete camSwitching[camId];
      if(offline)offline.classList.remove('switching');
      setStreamLive(camId,!!streamPCs[camId]&&moving);
    }
  },300);
}

function setStreamLive(camId,live){
  const offline=document.getElementById('offline-'+camId);
  const offlineText=document.getElementById('offline-text-'+camId);
  const health=document.getElementById('card-health-'+camId);
  const listH=document.getElementById('health-'+camId);
  if(camSwitching[camId]){
    // switching view: the cover stays (with its text) until the new picture moves
    if(offline)offline.style.display='flex';
  }else{
    if(offline)offline.style.display=live?'none':'flex';
    if(offlineText&&!live){offlineText.textContent='Stream offline';offlineText.classList.remove('connecting');}
  }
  if(health)health.className='stream-card-health'+(live?' live':'');
  if(listH)listH.className='cam-health'+(live?' live':'');
  const anyLive=cameras.some(c=>{const o=document.getElementById('offline-'+c.id);return !!o&&o.style.display==='none';});
  document.getElementById('main-status-text').textContent=anyLive?'Live':'Offline';
  document.getElementById('main-status').className='live-pill'+(anyLive?' live':'');
}

let countInterval=null;let sessionInterval=null;let gimbalStatusInterval=null;let detectionsInterval=null;let followStatusInterval=null;
let measureInterval=null;
function connectAll(){
  // central knows the server and key; these two only mean "connected" to the code below
  currentIP='central';
  currentKey='session';
  if(PORTAL)document.getElementById('server-state').textContent=serverStateText();
  cameras=[];
  loadCameras();
  loadAllConfigs();
  // Start polling counts and sessions
  if(countInterval)clearInterval(countInterval);
  if(sessionInterval)clearInterval(sessionInterval);
  if(gimbalStatusInterval)clearInterval(gimbalStatusInterval);
  if(detectionsInterval)clearInterval(detectionsInterval);
  if(followStatusInterval)clearInterval(followStatusInterval);
  if(measureInterval)clearInterval(measureInterval);
  countInterval=setInterval(fetchCounts,2000);
  sessionInterval=setInterval(fetchSessions,10000);
  gimbalStatusInterval=setInterval(fetchGimbalStatus,1500);
  detectionsInterval=setInterval(fetchDetections,250);   // clickable box overlay (4Hz)
  followStatusInterval=setInterval(fetchFollowStatus,1500); // keep the "Following" banner in sync
  measureInterval=setInterval(fetchMeasure,2000);            // the Measure switch and what it's measuring with
  fetchCounts();
  fetchSessions();
  checkSessionStatus();
}
function reconnectAll(){shownCameras().forEach(c=>connectCamera(c));}
