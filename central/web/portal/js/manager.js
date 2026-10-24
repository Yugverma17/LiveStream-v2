// ── CAMERA MANAGER ──
function toggleAddCam(){document.getElementById('add-cam-form').classList.toggle('open');}
async function addCamera(){
  const name=document.getElementById('cam-name').value.trim();
  const stream=document.getElementById('cam-stream').value.trim();
  const ai=document.getElementById('cam-ai').value.trim()||stream+'_ai';
  if(!name||!stream){alert('Name and stream path required.');return;}
  // Server computes the authoritative id as "cam_"+stream — use that, don't invent a local one
  const camId='cam_'+stream;
  const newCam={id:camId,name,stream,ai_stream:ai,added_at:Date.now()/1000};
  cameras.push(newCam);
  CAM_SERVER[newCam.id]=currentServerId();
  camStreamType[newCam.id]='raw';
  camConfigs[newCam.id]={conf:0.25,model:'yolov8s.pt',classes:{}};
  try{
    const r=await fetch(edgeUrl(`add_camera`),{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name,stream,ai_stream:ai})});
    if(r.ok){
      const data=await r.json();
      if(data.camera&&data.camera.id&&data.camera.id!==camId){
        // Defensive: if server ever disagrees, adopt its id as truth
        const idx=cameras.findIndex(c=>c.id===camId);
        if(idx>=0)cameras[idx].id=data.camera.id;
        camStreamType[data.camera.id]=camStreamType[camId];
        camConfigs[data.camera.id]=camConfigs[camId];
      }
    }
  }catch(e){}
  document.getElementById('cam-name').value='';document.getElementById('cam-stream').value='';document.getElementById('cam-ai').value='';
  document.getElementById('add-cam-form').classList.remove('open');
  renderCameraList();renderStreamGrid();updateConfigCamSelector();
}
async function removeCamera(id){
  if(!confirm('Remove this camera?'))return;
  cameras=cameras.filter(c=>c.id!==id);
  try{await fetch(edgeUrl(`remove_camera`),{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id})});}catch(e){}
  if(streamPCs[id]){try{streamPCs[id].close();}catch(e){}delete streamPCs[id];}
  renderCameraList();renderStreamGrid();updateConfigCamSelector();
}
function openRename(id){const cam=cameras.find(c=>c.id===id);renameCamId=id;document.getElementById('rename-input').value=cam?cam.name:'';document.getElementById('rename-modal').classList.add('open');}
function closeRename(){renameCamId=null;document.getElementById('rename-modal').classList.remove('open');}
async function saveRename(){
  const name=document.getElementById('rename-input').value.trim();
  if(!name||!renameCamId)return;
  const cam=cameras.find(c=>c.id===renameCamId);if(cam)cam.name=name;
  try{await fetch(edgeUrl(`rename_camera`),{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id:renameCamId,name})});}catch(e){}
  closeRename();renderCameraList();renderStreamGrid();updateConfigCamSelector();
}

// ── RECORDING ──
function toggleCamRecord(camId){if(recorders[camId])stopCamRecord(camId);else startCamRecord(camId);}
function startCamRecord(camId){
  const video=document.getElementById('video-'+camId);if(!video)return;
  const canvas=document.createElement('canvas');canvas.width=1920;canvas.height=1080;
  const ctx=canvas.getContext('2d');let active=true;
  const draw=()=>{if(!active)return;ctx.drawImage(video,0,0,1920,1080);requestAnimationFrame(draw);};
  const mimes=['video/mp4;codecs=h264,aac','video/mp4','video/webm;codecs=vp8','video/webm',''];
  const mime=mimes.find(m=>m===''||MediaRecorder.isTypeSupported(m))||'';
  const mr=new MediaRecorder(canvas.captureStream(30),mime?{mimeType:mime}:{});
  const chunks=[];
  mr.ondataavailable=e=>{if(e.data.size>0)chunks.push(e.data);};
  mr.onstop=()=>{
    active=false;
    const blob=new Blob(chunks,{type:mime||'video/webm'});
    const cam=cameras.find(c=>c.id===camId);
    const ext=mime.includes('mp4')?'mp4':'webm';
    const a=document.createElement('a');a.href=URL.createObjectURL(blob);a.download=`${(cam&&cam.name)||camId}_${Date.now()}.${ext}`;a.click();
    delete recorders[camId];
    const btn=document.getElementById('rec-'+camId);if(btn)btn.classList.remove('recording');
  };
  mr.start(1000);draw();recorders[camId]={mr,chunks};
  const btn=document.getElementById('rec-'+camId);if(btn)btn.classList.add('recording');
}
function stopCamRecord(camId){const r=recorders[camId];if(r&&r.mr&&r.mr.state!=='inactive')r.mr.stop();}

// ── SNAPSHOT ──


// ── OVERLAY TOGGLE ──
let overlayHidden={};
async function toggleOverlay(camId){
  overlayHidden[camId]=!overlayHidden[camId];
  const hidden=overlayHidden[camId];
  const btn=document.getElementById('overlay-'+camId);
  if(btn){
    btn.style.color=hidden?'var(--dim)':'var(--g4)';
    btn.style.textDecoration=hidden?'line-through':'none';
  }
  // Tell detection.py to show/hide overlay via API
  try{
    await fetch(edgeUrl(`set_overlay`),{
      method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({camera_id:camId, overlay:!hidden})
    });
  }catch(e){}
}

function snapshot(camId){
  const v=document.getElementById('video-'+camId);
  const c=document.createElement('canvas');c.width=v.videoWidth||1920;c.height=v.videoHeight||1080;
  c.getContext('2d').drawImage(v,0,0);
  const cam=cameras.find(x=>x.id===camId);
  const a=document.createElement('a');a.href=c.toDataURL('image/png');a.download=`${(cam&&cam.name)||camId}_${Date.now()}.png`;a.click();
}
function snapshotAll(){cameras.forEach(c=>snapshot(c.id));}
