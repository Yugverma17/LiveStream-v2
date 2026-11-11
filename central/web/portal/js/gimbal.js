// ── GIMBAL CONTROL ──
const GIMBAL_SPEED=60; // -100..100
const GIMBAL_MIN_PULSE_MS=150; // guarantee quick taps hold long enough for the remote to see them
  // (was 250 while the remote polled every 0.1 s; it now hears each command at once)
const GIMBAL_KEEPALIVE_MS=300; // while held: the same command again, so it never goes stale (1 s)
const GIMBAL_MOVE_MIN_MS=80; // dragging: a changed speed goes out at once, at most this often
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
// Control delay: each command carries this page's id and a number; the server says when the
// MK15 applied it (its own clock), this page measures its half of the trip to the server
const GIMBAL_CLIENT='p'+Math.random().toString(36).slice(2,10);
let gimbalSeq=0, gimbalSent={}, gimbalLastSent=null, gimbalLastSentAt=0, gimbalTrailing=null;
let gimbalDelaySeq=null, gimbalDelayAt=0;
function gimbalSameAsSent(c){
  const s=gimbalLastSent;
  return !!s&&s.pan===c.pan&&s.tilt===c.tilt&&s.zoom===c.zoom&&s.cam===selectedCamId;
}
// a drag changed the speed: send it now (at most every GIMBAL_MOVE_MIN_MS), not at the next keep-alive
function gimbalSendChanged(){
  if(gimbalSameAsSent(gimbalRecompute()))return;
  const wait=GIMBAL_MOVE_MIN_MS-(Date.now()-gimbalLastSentAt);
  if(wait<=0){gimbalSend();return;}
  if(!gimbalTrailing)gimbalTrailing=setTimeout(()=>{gimbalTrailing=null;gimbalSendChanged();},wait);
}
// "Control delay: N ms" in the Gimbal tab, from the server's report (get_gimbal_status)
function showControlDelay(control){
  const el=document.getElementById('gimbal-delay');
  if(!el)return;
  const sent=control&&control.client===GIMBAL_CLIENT?gimbalSent[control.seq]:null;
  if(sent&&sent.half!=null&&control.delay_ms!=null){
    if(control.seq!==gimbalDelaySeq){
      gimbalDelaySeq=control.seq;gimbalDelayAt=Date.now();
      const toServer=Math.round(sent.half), toGimbal=Math.round(Number(control.delay_ms));
      el.textContent=`Control delay: ${toServer+toGimbal} ms`;
      el.title=`portal → server ${toServer} ms, server → gimbal ${toGimbal} ms`;
    }
  }else if(!gimbalDelaySeq||Date.now()-gimbalDelayAt>60000){
    el.textContent='Control delay: move the camera to measure';el.title='';
  }
}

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
    if(!gimbalInterval)gimbalInterval=setInterval(gimbalSend,GIMBAL_KEEPALIVE_MS);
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
    gimbalDragPan=Math.round(Math.max(-100,Math.min(100,pan)));
    gimbalDragTilt=Math.round(Math.max(-100,Math.min(100,tilt)));
    setIndicator(startX,startY,dx,dy);
    gimbalSendChanged();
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
    if(wasTap){
      if(rulerTap(camId,video,tapX,tapY))return;                    // a ruler is picked: the tap is its point
      gimbalFocusAt(camId,video,tapX,tapY);                         // focus there, on every camera
      if(tempMode&&camIsThermal(camId)&&viewHasThermal(camId))gimbalMeasureAt(camId,video,tapX,tapY);   // and read its temperature
    }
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
function zoomMax(){const i=camInfo[selectedCamId];return (i&&Number(i.zoom_max))||30;}
function onGimbalZoomSlide(val){
  val=Math.min(parseFloat(val),zoomMax());
  document.getElementById('gimbal-zoom-readout').textContent=val.toFixed(1)+'x';
  gimbalZoomUserActive=true;
  if(gimbalZoomSlideTimer)clearTimeout(gimbalZoomSlideTimer);
  gimbalZoomSlideTimer=setTimeout(()=>sendGimbalZoomTarget(val),150);
}
function onGimbalZoomCommit(val){
  val=Math.min(parseFloat(val),zoomMax());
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
let gimbalStatusAt=0;
async function fetchGimbalStatus(){
  if(!currentIP||!currentKey||!selectedCamId)return;
  gimbalStatusAt=Date.now();
  try{
    const r=await fetch(edgeUrl(`get_gimbal_status&camera_id=${selectedCamId}`));
    if(!r.ok)return;
    const st=await r.json();
    showCameraInfo(selectedCamId,st);
    showControlDelay(st.control);
    showLimitEdges(selectedCamId,st.at_limit);
    // a reading above the camera's maximum is not real (a ZT6 has reported 15.4x at 3.5x): skip it
    if(st.zoom!=null&&!gimbalZoomUserActive&&parseFloat(st.zoom)<=zoomMax()+0.05){
      const z=parseFloat(st.zoom);
      document.getElementById('gimbal-zoom-slider').value=z;
      document.getElementById('gimbal-zoom-readout').textContent=z.toFixed(1)+'x';
    }
  }catch(e){}
}

// ── END STOPS ──
// The gimbal turns only so far each way (ZR10 135-160° either side, ZT6 270°, pitch 90° down
// to 25° up). Its MK15 reports the sides it was pushed towards and didn't turn any further
// (at_limit); a red edge on that side of the video says "this is as far as it goes".
const LIMIT_SIDES=['left','right','up','down'];
function showLimitEdges(camId,sides){
  const at=Array.isArray(sides)?sides:[];
  document.querySelectorAll('.limit-edges').forEach(box=>{
    const mine=box.id==='limit-edges-'+camId;
    LIMIT_SIDES.forEach(s=>box.classList.toggle('at-'+s,mine&&at.indexOf(s)>=0));
  });
}
// while the gimbal is being turned, ask a bit more often, so the edge shows soon after it stops
function gimbalStatusWhileMoving(pan,tilt){
  if((pan||tilt)&&Date.now()-gimbalStatusAt>=250)fetchGimbalStatus();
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

// ── CAMERA MODEL AND THERMAL (ZT6 / ZT30) ──
// The camera on each drone is picked under "Camera on this drone" (saved with that drone's
// settings, and passed to its MK15), or left on Auto to use what the camera reports. The
// controls follow it: zoom range (ZT6 6x digital, ZR10 30x) and the thermal tools.
// The two cameras Agrocast flies. ZR10: 30x zoom, autofocus. ZT6: thermal + a normal camera,
// views Thermal / Main / Both, 6x digital zoom that works in Main view only, no autofocus.
const CAMERA_MODELS={'ZR10':{zoom_max:30,thermal:false,autofocus:true},
  'ZT6':{zoom_max:6,thermal:true,autofocus:false}};
let camView={};          // camera id -> last view chosen here (thermal / wide=Main / split=Both)
let camInfo={};          // camera id -> {model, zoom_max, thermal} actually in use
let camReported={};      // camera id -> last readout from its MK15
let tempMode=false;      // tap on the video measures temperature instead of focusing
let camViewAt={};        // camera id -> when the view was picked here (the MK15 reports it ~1 s later)
function camIsThermal(camId){return !!(camInfo[camId]&&camInfo[camId].thermal);}
// The view the camera is in: the one just picked here, else what its MK15 reports (also when
// it was picked in another browser), else '' (not known: treated like Thermal, as before)
function currentView(camId){
  const rep=(camReported[camId]||{}).view;
  if(camView[camId]&&(!rep||Date.now()-(camViewAt[camId]||0)<4000))return camView[camId];
  return rep||camView[camId]||'';
}
// Temperatures belong to the thermal picture only: none in Main ('wide'); in Both ('split')
// only on the thermal part of the picture (see thermalPoint)
function viewHasThermal(camId){return currentView(camId)!=='wide';}
function chosenModel(camId){const c=camConfigs[camId];return (c&&c.camera_model)||'auto';}
function showCameraInfo(camId,st){
  if(st)camReported[camId]=st;
  const rep=camReported[camId]||{};
  const chosen=chosenModel(camId);
  // on Auto, what the camera itself says wins: a model picked here earlier (ZT6) could stay in
  // the readout after switching back to Auto, and put thermal tools up for a ZR10
  const detected=rep.detected_model&&CAMERA_MODELS[rep.detected_model]?rep.detected_model:null;
  if(chosen!=='auto'&&CAMERA_MODELS[chosen])camInfo[camId]=Object.assign({model:chosen},CAMERA_MODELS[chosen]);
  else if(detected)camInfo[camId]=Object.assign({model:detected},CAMERA_MODELS[detected]);
  else if(rep.model!==undefined||rep.zoom_max!==undefined)camInfo[camId]={model:rep.model,zoom_max:rep.zoom_max,thermal:!!rep.thermal,
    autofocus:CAMERA_MODELS[rep.model]?CAMERA_MODELS[rep.model].autofocus:true};
  else delete camInfo[camId];
  const info=camInfo[camId];
  const msel=document.getElementById('gimbal-model-selector');
  if(msel&&camId===selectedCamId){
    msel.value=CAMERA_MODELS[chosen]?chosen:'auto';
    const seen=rep.detected_model||(chosen==='auto'?rep.model:null);
    msel.options[0].textContent=seen?`Auto (detected: ${seen})`:'Auto (detect)';
  }
  if(camId!==selectedCamId)return;
  const slider=document.getElementById('gimbal-zoom-slider');
  const max=(info&&Number(info.zoom_max))||30;
  if(slider){
    if(String(slider.max)!==String(max))slider.max=max;
    if(Number(slider.value)>max)slider.value=max;
    const ro=document.getElementById('gimbal-zoom-readout');
    if(ro&&parseFloat(ro.textContent)>max)ro.textContent=max.toFixed(1)+'x';
  }
  const line=document.getElementById('gimbal-camera-info');
  if(line)line.textContent=info?`Camera: ${info.model||'unknown model'} · zoom up to ${max}x`:'';
  const thermal=camIsThermal(camId);
  const sec=document.getElementById('thermal-section');
  if(sec)sec.style.display=thermal?'block':'none';
  if(!thermal&&tempMode)toggleTempMode(true);
  // thermal camera (ZT6): a tap focuses AND reads the temperature, so measuring starts on
  if(thermal&&!tempMode&&!tempModeSetByUser)toggleTempMode(true);
  showViewState(camId);
  const scene=document.getElementById('thermal-scene');
  if(scene)scene.textContent=(thermal&&viewHasThermal(camId)&&rep.scene_max!=null&&rep.scene_min!=null)
    ?`Hottest ${Number(rep.scene_max).toFixed(1)} °C · Coldest ${Number(rep.scene_min).toFixed(1)} °C`
    :(thermal&&!viewHasThermal(camId)?'Temperatures: switch to Thermal or Both':'');
}
async function onCameraModelChange(){
  if(!selectedCamId)return;
  const v=document.getElementById('gimbal-model-selector').value;
  if(!camConfigs[selectedCamId])camConfigs[selectedCamId]={conf:0.25,model:'yolov8s.pt',classes:{}};
  camConfigs[selectedCamId].camera_model=v;
  showCameraInfo(selectedCamId);
  try{
    await fetch(edgeUrl(`set_config`),{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({camera_id:selectedCamId,camera_model:v})});
  }catch(e){}
}
let tempModeSetByUser=false;   // once the switch is used by hand, keep the user's choice
function toggleTempMode(auto){
  tempMode=!tempMode;
  if(!auto)tempModeSetByUser=true;
  document.getElementById('temp-mode-track').classList.toggle('on',tempMode);
  document.getElementById('tap-hint').textContent=tempMode?'Tap the video to focus there and read its temperature':'Tap the video to focus on that point';
}
// The active view button lit; on a ZT6 the zoom controls only work in Main view
function showViewState(camId){
  const view=currentView(camId);
  document.querySelectorAll('#thermal-views [data-view]').forEach(b=>b.classList.toggle('pressed',b.dataset.view===view));
  const info=camInfo[camId];
  const zoomBlocked=!!(info&&info.model==='ZT6'&&view&&view!=='wide');
  ['gimbal-zoom-slider'].forEach(id=>{const el=document.getElementById(id);if(el)el.disabled=zoomBlocked;});
  document.querySelectorAll('.gimbal-zoom .gimbal-zoom-btn').forEach(b=>{b.disabled=zoomBlocked;b.style.opacity=zoomBlocked?'0.4':'';});
  const note=document.getElementById('zoom-view-note');
  if(note)note.style.display=zoomBlocked?'block':'none';
}
const VIEW_LABELS={thermal:'Thermal',wide:'Main',split:'Both'};
async function setThermalView(name){
  if(!currentIP||!currentKey||!selectedCamId){alert('Select a camera first.');return;}
  const from=currentView(selectedCamId);
  if(from!==name)showSwitching(selectedCamId,VIEW_LABELS[name]||name,switchResizes(from,name));   // until the new picture shows
  camView[selectedCamId]=name;
  camViewAt[selectedCamId]=Date.now();
  showCameraInfo(selectedCamId);                 // view buttons, and temperatures only where thermal
  try{
    await fetch(edgeUrl(`gimbal_set_image_type`),{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({camera_id:selectedCamId,image_type:name})});
  }catch(e){}
}
function tempMarker(wrap,x,y,text){
  const m=document.createElement('div');
  m.style.cssText='position:absolute;z-index:62;pointer-events:none;transform:translate(-50%,-120%);'+
    'background:rgba(0,0,0,.75);color:#fff;font:600 13px JetBrains Mono,monospace;padding:3px 7px;border-radius:6px;white-space:nowrap;';
  m.style.left=x+'px';m.style.top=y+'px';m.textContent=text;
  const dot=document.createElement('div');
  dot.style.cssText='position:absolute;z-index:62;pointer-events:none;width:10px;height:10px;margin:-5px 0 0 -5px;border:2px solid #fff;border-radius:50%;';
  dot.style.left=x+'px';dot.style.top=y+'px';
  wrap.appendChild(dot);wrap.appendChild(m);
  setTimeout(()=>{m.remove();dot.remove();},10000);
  return m;
}
// Where the thermal picture sits in the ZT6's "Both" view, as fractions of the whole picture
// (x0,y0 top-left, x1,y1 bottom-right). null = not known yet: no tap readings in Both.
const SPLIT_THERMAL_AREA=null;
// A point of the video (0..1 of the picture) as a point of the THERMAL picture, or null if
// the tap isn't on it: Main has none, Both only its thermal part, Thermal all of it.
function thermalPoint(camId,nx,ny){
  if(nx<0||ny<0||nx>1||ny>1)return null;
  const view=currentView(camId);
  if(view==='wide')return null;
  if(view!=='split')return {nx:nx,ny:ny};
  const a=SPLIT_THERMAL_AREA;
  if(!a||nx<a.x0||nx>a.x1||ny<a.y0||ny>a.y1)return null;
  return {nx:(nx-a.x0)/(a.x1-a.x0),ny:(ny-a.y0)/(a.y1-a.y0)};
}
async function gimbalMeasureAt(camId,video,cssX,cssY){
  if(!currentIP||!currentKey||camId!==selectedCamId)return;
  const vw=video.videoWidth||1920, vh=video.videoHeight||1080;
  const rect=video.getBoundingClientRect();
  // same letterbox mapping as focus: the point as a fraction of the actual picture
  const scale=Math.min(rect.width/vw,rect.height/vh);
  const offX=(rect.width-vw*scale)/2, offY=(rect.height-vh*scale)/2;
  const p=thermalPoint(camId,(cssX-offX)/(vw*scale),(cssY-offY)/(vh*scale));
  if(!p)return;                                   // not on the thermal picture: no temperature
  const nx=p.nx, ny=p.ny;
  const marker=tempMarker(video.parentElement,cssX,cssY,'measuring…');
  const last=document.getElementById('thermal-last');
  try{
    const r=await fetch(edgeUrl(`gimbal_measure_temp`),{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({camera_id:camId,x:nx,y:ny})});
    if(!r.ok){marker.textContent='no reading';return;}
    const req=(await r.json()).request_id;
    const until=Date.now()+5000;
    while(Date.now()<until){
      await new Promise(res=>setTimeout(res,300));
      const t=await fetch(edgeUrl(`get_temperature&camera_id=${camId}`)).then(x=>x.json()).catch(()=>({}));
      if(t.request_id===req){
        const text=t.ok&&t.temp!=null?`${Number(t.temp).toFixed(1)} °C`:'no reading';
        marker.textContent=text;
        if(last)last.textContent=t.ok?`Last reading: ${text}`:'The camera gave no reading (is the main picture Thermal?)';
        return;
      }
    }
    marker.textContent='no reading';
  }catch(e){marker.textContent='no reading';}
}
