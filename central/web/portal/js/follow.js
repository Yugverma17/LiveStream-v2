// ── AUTO-FOLLOW ──
let followState={following:false,targetId:null};
let currentDetections={boxes:[],w:1920,h:1080};

async function fetchDetections(){
  if(!currentIP||!currentKey||!selectedCamId)return;
  try{
    const r=await fetch(edgeUrl(`get_detections&camera_id=${selectedCamId}`));
    if(!r.ok)return;
    currentDetections=await r.json();
    renderDetectionOverlay();
  }catch(e){}
}
async function fetchFollowStatus(){
  if(!currentIP||!currentKey||!selectedCamId)return;
  try{
    const r=await fetch(edgeUrl(`get_follow_status&camera_id=${selectedCamId}`));
    if(!r.ok)return;
    const st=await r.json();
    followState.following=!!st.following;
    followState.targetId=st.target?st.target.track_id:null;
    updateFollowBanner();
    renderDetectionOverlay();
  }catch(e){}
}
function renderDetectionOverlay(){
  const overlay=document.getElementById('detect-overlay-'+selectedCamId);
  const video=document.getElementById('video-'+selectedCamId);
  if(!overlay||!video)return;
  // clear overlays on every OTHER camera card (only the selected one gets boxes)
  cameras.forEach(c=>{if(c.id!==selectedCamId){const o=document.getElementById('detect-overlay-'+c.id);if(o)o.innerHTML='';}});
  const boxes=currentDetections.boxes||[];
  const vw=currentDetections.w||1920, vh=currentDetections.h||1080;
  const dispW=video.clientWidth, dispH=video.clientHeight;
  if(!dispW||!dispH){overlay.innerHTML='';return;}
  const scale=Math.min(dispW/vw,dispH/vh);
  const offX=(dispW-vw*scale)/2, offY=(dispH-vh*scale)/2;
  overlay.innerHTML=boxes.map(b=>{
    const left=offX+b.x*vw*scale;
    const top=offY+b.y*vh*scale;
    const w=b.w*vw*scale;
    const h=b.h*vh*scale;
    const isFollowed=followState.following&&followState.targetId===b.id;
    return `<div class="detect-box ${isFollowed?'followed':''}" style="left:${left}px;top:${top}px;width:${w}px;height:${h}px;" onclick="onDetectBoxClick(${b.id},${b.cls})">
      <span class="detect-label">${b.label}${isFollowed?' • following':''}</span></div>`;
  }).join('');
}
async function onDetectBoxClick(trackId,classId){
  if(!currentIP||!currentKey||!selectedCamId)return;
  if(!followEnabled)return;  // hard OFF — clicking a box does nothing while auto-follow is disabled
  followState.following=true;followState.targetId=trackId;
  updateFollowBanner();renderDetectionOverlay();
  try{
    await fetch(edgeUrl(`set_follow_target`),{
      method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({camera_id:selectedCamId,track_id:trackId,class_id:classId})
    });
  }catch(e){}
}
async function stopFollow(camId){
  const cam=camId||selectedCamId;
  followState.following=false;followState.targetId=null;
  updateFollowBanner();renderDetectionOverlay();
  if(!currentIP||!currentKey||!cam)return;
  try{
    await fetch(edgeUrl(`stop_follow`),{
      method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({camera_id:cam})
    });
  }catch(e){}
}
// any manual gimbal input cancels follow (operator takes over)
function cancelFollowOnManual(){ if(followState.following) stopFollow(); }
function updateFollowBanner(){
  cameras.forEach(c=>{
    const banner=document.getElementById('follow-banner-'+c.id);
    if(!banner)return;
    const show=followState.following&&c.id===selectedCamId;
    banner.style.display=show?'flex':'none';
    if(show){
      const label=banner.querySelector('.fb-label');
      if(label)label.textContent='Following object #'+(followState.targetId!=null?followState.targetId:'');
    }
  });
}

function gimbalSend(){
  if(!currentIP||!currentKey||!selectedCamId)return;
  const{pan,tilt,zoom}=gimbalRecompute();
  fetch(edgeUrl(`set_gimbal_cmd`),{
    method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({camera_id:selectedCamId,pan,tilt,zoom})
  }).catch(()=>{});
}
function gimbalPress(dir,btn){
  if(!selectedCamId){alert('Select a camera first.');return;}
  if(dir==='left'||dir==='right'||dir==='up'||dir==='down')cancelFollowOnManual();
  gimbalPressed.add(dir);
  gimbalPressStart[dir]=Date.now();
  if(btn)btn.classList.add('pressed');
  gimbalSend();
  if(!gimbalInterval)gimbalInterval=setInterval(gimbalSend,150);
}
function gimbalRelease(dir,btn){
  if(!gimbalPressed.has(dir))return; // avoid duplicate stop-sends from leave+up firing together
  const pressedAt=gimbalPressStart[dir]||0;
  const elapsed=Date.now()-pressedAt;
  const doRelease=()=>{
    if(gimbalPressStart[dir]!==pressedAt)return; // a new press for this dir started before this delayed release fired
    gimbalPressed.delete(dir);
    if(btn)btn.classList.remove('pressed');
    gimbalSend();
    if(gimbalPressed.size===0&&gimbalInterval){clearInterval(gimbalInterval);gimbalInterval=null;}
  };
  if(elapsed<GIMBAL_MIN_PULSE_MS)setTimeout(doRelease,GIMBAL_MIN_PULSE_MS-elapsed);
  else doRelease();
}
async function gimbalCenter(){
  if(!currentIP||!currentKey||!selectedCamId){alert('Select a camera first.');return;}
  try{
    await fetch(edgeUrl(`gimbal_center`),{
      method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({camera_id:selectedCamId})
    });
  }catch(e){}
}
// Safety: if the tab loses focus while a button is held (alt-tab, etc.), release everything
window.addEventListener('blur',()=>{
  if(gimbalPressed.size){
    gimbalPressed.clear();
    document.querySelectorAll('.gimbal-btn.pressed,.gimbal-zoom-btn.pressed').forEach(b=>b.classList.remove('pressed'));
    gimbalSend();
    if(gimbalInterval){clearInterval(gimbalInterval);gimbalInterval=null;}
  }
});
