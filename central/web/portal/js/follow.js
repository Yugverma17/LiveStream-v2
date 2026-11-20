// ── AUTO-FOLLOW ──
let followState={following:false,targetId:null,state:null,lostUntil:0,lostId:null};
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
    const wasFollowing=followState.following, wasId=followState.targetId;
    followState.following=!!st.following;
    followState.targetId=st.target?st.target.track_id:null;
    followState.state=st.state||null;
    // the worker gave up (target gone too long): say so for a few seconds instead of just
    // dropping the banner, so the operator knows to click the object again
    if(wasFollowing&&!followState.following&&st.state==='lost'){
      followState.lostUntil=Date.now()+5000;followState.lostId=wasId;
    }
    updateFollowBanner();
    renderDetectionOverlay();
  }catch(e){}
}
function renderDetectionOverlay(){
  const overlay=document.getElementById('detect-overlay-'+selectedCamId);
  const video=document.getElementById('video-'+selectedCamId);
  if(!overlay||!video)return;
  // clear overlays on every OTHER camera card (only the selected one gets boxes)
  cameras.forEach(c=>{if(c.id!==selectedCamId){const o=document.getElementById('detect-overlay-'+c.id);if(o&&o._html){o.innerHTML='';o._html='';}}});
  const boxes=currentDetections.boxes||[];
  const vw=currentDetections.w||1920, vh=currentDetections.h||1080;
  const dispW=video.clientWidth, dispH=video.clientHeight;
  if(!dispW||!dispH){if(overlay._html){overlay.innerHTML='';overlay._html='';}return;}
  overlay.classList.toggle('ruler',!!rulerKind);   // a ruler is picked: taps go through the boxes to it
  const scale=Math.min(dispW/vw,dispH/vh);
  const offX=(dispW-vw*scale)/2, offY=(dispH-vh*scale)/2;
  const html=boxes.map(b=>{
    // boxes come from the server: only numbers go into style/onclick, the label is escaped
    const id=Number(b.id), cls=Number(b.cls);
    const left=offX+Number(b.x)*vw*scale;
    const top=offY+Number(b.y)*vh*scale;
    const w=Number(b.w)*vw*scale;
    const h=Number(b.h)*vh*scale;
    if(![id,cls,left,top,w,h].every(Number.isFinite))return '';
    const isFollowed=followState.following&&followState.targetId===id;
    const size=sizeText(b);                         // measuring on: how wide and tall it is
    return `<div class="detect-box ${isFollowed?'followed':''}${size?' sized':''}" style="left:${left}px;top:${top}px;width:${w}px;height:${h}px;" onclick="onDetectBoxClick(${id},${cls})">
      <span class="detect-label">${esc(b.label)}${size}${isFollowed?' • following':''}</span></div>`;
  }).join('');
  // 4 times a second: rebuild the boxes only when they changed (an unchanged rebuild still made
  // the browser redo the page, and a hovered box flickered)
  if(overlay._html!==html){overlay.innerHTML=html;overlay._html=html;}
}
async function onDetectBoxClick(trackId,classId){
  if(!currentIP||!currentKey||!selectedCamId)return;
  if(!followEnabled)return;  // hard OFF — clicking a box does nothing while auto-follow is disabled
  followState.following=true;followState.targetId=trackId;followState.state='tracking';followState.lostUntil=0;
  updateFollowBanner();renderDetectionOverlay();
  // where the clicked box was: the worker uses it if the track id changed in the meantime
  const b=(currentDetections.boxes||[]).find(x=>Number(x.id)===trackId);
  const box=b&&[b.x,b.y,b.w,b.h].every(v=>Number.isFinite(Number(v)))
    ?{x:Number(b.x),y:Number(b.y),w:Number(b.w),h:Number(b.h)}:undefined;
  try{
    await fetch(edgeUrl(`set_follow_target`),{
      method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({camera_id:selectedCamId,track_id:trackId,class_id:classId,box})
    });
  }catch(e){}
}
async function stopFollow(camId){
  const cam=camId||selectedCamId;
  followState.following=false;followState.targetId=null;followState.state=null;followState.lostUntil=0;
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
function followBannerText(){
  const id=followState.targetId!=null?followState.targetId:'';
  if(!followState.following)return 'Lost object #'+(followState.lostId!=null?followState.lostId:'')+' - click it again';
  if(followState.state==='searching')return 'Searching for object #'+id+'...';
  if(followState.state==='holding')return 'Video paused - camera held';
  return 'Following object #'+id;
}
function updateFollowBanner(){
  const lostMsg=!followState.following&&Date.now()<followState.lostUntil;
  cameras.forEach(c=>{
    const banner=document.getElementById('follow-banner-'+c.id);
    if(!banner)return;
    const show=(followState.following||lostMsg)&&c.id===selectedCamId;
    banner.style.display=show?'flex':'none';
    if(show){
      const label=banner.querySelector('.fb-label');
      if(label)label.textContent=followBannerText();
    }
  });
  if(lostMsg)setTimeout(updateFollowBanner,Math.max(0,followState.lostUntil-Date.now())+50);
}

function gimbalSend(){
  if(!currentIP||!currentKey||!selectedCamId)return;
  const{pan,tilt,zoom}=gimbalRecompute();
  const seq=++gimbalSeq, t0=performance.now();
  gimbalSent[seq]={half:null};
  delete gimbalSent[seq-100];
  gimbalLastSent={pan,tilt,zoom,cam:selectedCamId};gimbalLastSentAt=Date.now();
  fetch(edgeUrl(`set_gimbal_cmd`),{
    method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({camera_id:selectedCamId,pan,tilt,zoom,client:GIMBAL_CLIENT,seq})
  }).then(r=>{if(r.ok&&gimbalSent[seq])gimbalSent[seq].half=(performance.now()-t0)/2;}).catch(()=>{});
  gimbalStatusWhileMoving(pan,tilt);
}
function gimbalPress(dir,btn){
  if(!selectedCamId){alert('Select a camera first.');return;}
  if(dir==='left'||dir==='right'||dir==='up'||dir==='down')cancelFollowOnManual();
  gimbalPressed.add(dir);
  gimbalPressStart[dir]=Date.now();
  if(btn)btn.classList.add('pressed');
  gimbalSend();                                   // at once on press, then a keep-alive while held
  if(!gimbalInterval)gimbalInterval=setInterval(gimbalSend,GIMBAL_KEEPALIVE_MS);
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
