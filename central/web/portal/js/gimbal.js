// ── GIMBAL CONTROL ──
const GIMBAL_SPEED=60; // -100..100
const GIMBAL_MIN_PULSE_MS=250; // guarantee quick taps hold long enough for the poll loop to see them
const GIMBAL_DRAG_MAX_PX=100; // px of drag needed to reach full speed
const GIMBAL_DRAG_DEADZONE_PX=22; // was 6 - far too tight for touch: a finger tap's contact
  // patch normally shifts more than 6px on its own, so real taps-to-focus were being
  // misclassified as drags (sending a small pan/tilt nudge and skipping focus entirely).
  // 22px comfortably absorbs normal touch jitter while still leaving 78px of travel to
  // reach full drag speed (GIMBAL_DRAG_MAX_PX=100).
let gimbalPressed=new Set();
let gimbalPressStart={};
let gimbalInterval=null;
let gimbalDragActive=false, gimbalDragPan=0, gimbalDragTilt=0;

function gimbalRecompute(){
  if(gimbalDragActive){
    let zoom=0;
    if(gimbalPressed.has('zoomin'))zoom=1;
    if(gimbalPressed.has('zoomout'))zoom=-1;
    return{pan:gimbalDragPan,tilt:gimbalDragTilt,zoom};
  }
  let pan=0,tilt=0,zoom=0;
  if(gimbalPressed.has('left'))pan-=GIMBAL_SPEED;
  if(gimbalPressed.has('right'))pan+=GIMBAL_SPEED;
  if(gimbalPressed.has('up'))tilt+=GIMBAL_SPEED;
  if(gimbalPressed.has('down'))tilt-=GIMBAL_SPEED;
  if(gimbalPressed.has('zoomin'))zoom=1;
  if(gimbalPressed.has('zoomout'))zoom=-1;
  return{pan,tilt,zoom};
}

// ── DRAG-TO-MOVE (press and drag on the video, like the RC's own touchscreen) ──
function attachGimbalDrag(camId){
  const video=document.getElementById('video-'+camId);
  const wrap=video?video.parentElement:null;
  const indicator=document.getElementById('gimbal-drag-'+camId);
  if(!video||!wrap||video.dataset.gimbalDragAttached)return;
  video.dataset.gimbalDragAttached='1';
  video.style.touchAction='none';
  video.style.cursor='grab';

  let dragging=false,startX=0,startY=0,pointerId=null,maxMoveDist=0;

  function setIndicator(x,y,dx,dy){
    if(!indicator)return;
    indicator.style.left=(x-50)+'px';
    indicator.style.top=(y-50)+'px';
    indicator.style.display='block';
    const thumb=indicator.querySelector('.gimbal-drag-thumb');
    const cx=Math.max(-50,Math.min(50,dx));
    const cy=Math.max(-50,Math.min(50,dy));
    thumb.style.transform=`translate(calc(-50% + ${cx}px), calc(-50% + ${cy}px))`;
  }
  function hideIndicator(){ if(indicator)indicator.style.display='none'; }

  video.addEventListener('pointerdown',(e)=>{
    if(!selectedCamId){alert('Select a camera first.');return;}
    if(camId!==selectedCamId)return;
    dragging=true; pointerId=e.pointerId; maxMoveDist=0;
    const rect=wrap.getBoundingClientRect();
    startX=e.clientX-rect.left; startY=e.clientY-rect.top;
    gimbalDragActive=true; gimbalDragPan=0; gimbalDragTilt=0;
    video.setPointerCapture(e.pointerId);
    video.style.cursor='grabbing';
    setIndicator(startX,startY,0,0);
    gimbalSend();
    if(!gimbalInterval)gimbalInterval=setInterval(gimbalSend,150);
  });
  video.addEventListener('pointermove',(e)=>{
    if(!dragging||e.pointerId!==pointerId)return;
    const rect=wrap.getBoundingClientRect();
    const curX=e.clientX-rect.left, curY=e.clientY-rect.top;
    const dx=curX-startX, dy=curY-startY;
    maxMoveDist=Math.max(maxMoveDist,Math.hypot(dx,dy));
    if(maxMoveDist>=GIMBAL_DRAG_DEADZONE_PX)cancelFollowOnManual(); // a real manual drag takes over from follow
    let pan=(dx/GIMBAL_DRAG_MAX_PX)*100;
    let tilt=-(dy/GIMBAL_DRAG_MAX_PX)*100; // drag up = tilt up, matches D-pad "up"
    if(Math.abs(dx)<GIMBAL_DRAG_DEADZONE_PX)pan=0;
    if(Math.abs(dy)<GIMBAL_DRAG_DEADZONE_PX)tilt=0;
    gimbalDragPan=Math.max(-100,Math.min(100,pan));
    gimbalDragTilt=Math.max(-100,Math.min(100,tilt));
    setIndicator(startX,startY,dx,dy);
  });
  function endDrag(e){
    if(!dragging||(e&&e.pointerId!==pointerId))return;
    dragging=false;
    const wasTap=maxMoveDist<GIMBAL_DRAG_DEADZONE_PX;
    const tapX=startX, tapY=startY;
    gimbalDragActive=false; gimbalDragPan=0; gimbalDragTilt=0;
    video.style.cursor='grab';
    hideIndicator();
    gimbalSend();
    if(gimbalPressed.size===0&&gimbalInterval){clearInterval(gimbalInterval);gimbalInterval=null;}
    if(wasTap)gimbalFocusAt(camId,video,tapX,tapY);
  }
  video.addEventListener('pointerup',endDrag);
  video.addEventListener('pointercancel',endDrag);
}
function showFocusRing(wrap,x,y){
  const ring=document.createElement('div');
  ring.className='gimbal-focus-ring';
  ring.style.left=(x-30)+'px';
  ring.style.top=(y-30)+'px';
  wrap.appendChild(ring);
  setTimeout(()=>ring.remove(),700);
}
async function gimbalFocusAt(camId,video,cssX,cssY){
  if(!currentIP||!currentKey||camId!==selectedCamId)return;
  const vw=video.videoWidth||1920, vh=video.videoHeight||1080;
  const rect=video.getBoundingClientRect();
  // video uses object-fit:contain — map click within the letterboxed video area to native pixel coords
  const scale=Math.min(rect.width/vw,rect.height/vh);
  const offsetX=(rect.width-vw*scale)/2, offsetY=(rect.height-vh*scale)/2;
  const touchX=Math.round((cssX-offsetX)/scale);
  const touchY=Math.round((cssY-offsetY)/scale);
  if(touchX<0||touchY<0||touchX>vw||touchY>vh)return; // tapped in the letterbox padding, not the actual frame
  showFocusRing(video.parentElement,cssX,cssY);
  try{
    await fetch(edgeUrl(`gimbal_focus`),{
      method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({camera_id:camId,touch_x:touchX,touch_y:touchY})
    });
  }catch(e){}
}
async function gimbalAutoFocus(){
  if(!currentIP||!currentKey||!selectedCamId){alert('Select a camera first.');return;}
  const video=document.getElementById('video-'+selectedCamId);
  const vw=(video&&video.videoWidth)||1920, vh=(video&&video.videoHeight)||1080;
  if(video)showFocusRing(video.parentElement,video.clientWidth/2,video.clientHeight/2);
  try{
    await fetch(edgeUrl(`gimbal_focus`),{
      method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({camera_id:selectedCamId,touch_x:Math.round(vw/2),touch_y:Math.round(vh/2)})
    });
  }catch(e){}
}

// ── ZOOM SLIDER ──
let gimbalZoomSlideTimer=null;
let gimbalZoomUserActive=false;
function onGimbalZoomSlide(val){
  document.getElementById('gimbal-zoom-readout').textContent=parseFloat(val).toFixed(1)+'x';
  gimbalZoomUserActive=true;
  if(gimbalZoomSlideTimer)clearTimeout(gimbalZoomSlideTimer);
  gimbalZoomSlideTimer=setTimeout(()=>sendGimbalZoomTarget(val),150);
}
function onGimbalZoomCommit(val){
  if(gimbalZoomSlideTimer)clearTimeout(gimbalZoomSlideTimer);
  sendGimbalZoomTarget(val);
  setTimeout(()=>{gimbalZoomUserActive=false;},1000);
}
async function sendGimbalZoomTarget(val){
  if(!currentIP||!currentKey||!selectedCamId)return;
  try{
    await fetch(edgeUrl(`set_gimbal_zoom_target`),{
      method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({camera_id:selectedCamId,zoom:parseFloat(val)})
    });
  }catch(e){}
}
async function fetchGimbalStatus(){
  if(!currentIP||!currentKey||!selectedCamId)return;
  try{
    const r=await fetch(edgeUrl(`get_gimbal_status&camera_id=${selectedCamId}`));
    if(!r.ok)return;
    const st=await r.json();
    if(st.zoom!=null&&!gimbalZoomUserActive){
      document.getElementById('gimbal-zoom-slider').value=st.zoom;
      document.getElementById('gimbal-zoom-readout').textContent=parseFloat(st.zoom).toFixed(1)+'x';
    }
  }catch(e){}
}

// ── PRESETS ──
async function gimbalSaveCurrentPreset(){
  if(!currentIP||!currentKey||!selectedCamId){alert('Select a camera first.');return;}
  const name=prompt('Name this preset (e.g. "Front Gate"):');
  if(!name)return;
  const presetId='preset_'+Date.now();
  try{
    await fetch(edgeUrl(`gimbal_request_save_preset`),{
      method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({camera_id:selectedCamId,preset_id:presetId,name})
    });
    setTimeout(fetchGimbalPresets,1200); // give gimbal_control.py time to query+report the angle
  }catch(e){}
}
async function gimbalRecallPreset(presetId){
  if(!currentIP||!currentKey||!selectedCamId)return;
  try{
    await fetch(edgeUrl(`gimbal_recall_preset`),{
      method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({camera_id:selectedCamId,preset_id:presetId})
    });
  }catch(e){}
}
async function gimbalRemovePreset(presetId){
  if(!currentIP||!currentKey||!selectedCamId)return;
  if(!confirm('Delete this preset?'))return;
  try{
    await fetch(edgeUrl(`remove_gimbal_preset`),{
      method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({camera_id:selectedCamId,preset_id:presetId})
    });
  }catch(e){}
  fetchGimbalPresets();
}
async function fetchGimbalPresets(){
  const list=document.getElementById('gimbal-presets-list');
  if(!currentIP||!currentKey||!selectedCamId||!list)return;
  try{
    const r=await fetch(edgeUrl(`get_gimbal_presets&camera_id=${selectedCamId}`));
    if(!r.ok)return;
    const presets=await r.json();
    const ids=Object.keys(presets);
    if(!ids.length){
      list.innerHTML='<div style="font-size:11px;color:var(--dim);text-align:center;padding:6px;">No presets saved yet</div>';
      return;
    }
    list.innerHTML=ids.map(id=>{
      const p=presets[id];
      return `<div class="camera-item" data-preset="${esc(id)}">
        <div class="cam-info"><div class="cam-name">${esc(p.name)}</div></div>
        <div class="cam-actions">
          <button class="cam-btn" title="Go to preset" onclick="gimbalRecallPreset(this.closest('[data-preset]').dataset.preset)"><svg viewBox="0 0 24 24"><polygon points="5 3 19 12 5 21 5 3"/></svg></button>
          <button class="cam-btn" title="Delete preset" onclick="gimbalRemovePreset(this.closest('[data-preset]').dataset.preset)"><svg viewBox="0 0 24 24"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14H6L5 6"/></svg></button>
        </div>
      </div>`;
    }).join('');
  }catch(e){}
}
