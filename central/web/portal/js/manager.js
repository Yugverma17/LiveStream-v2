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
  stopCamRecord(id);                              // save a recording first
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
// Records the video exactly as it arrives (the camera's WebRTC stream). It used to paint every
// frame onto a 1920x1080 canvas and record that as MP4: the painting stopped whenever the tab
// was in the background (frozen, near-empty files) and Chrome's MP4 recorder could crash the
// tab ("Aw, Snap!"). WebM first (Chrome, Edge, Firefox), MP4 only where WebM isn't available
// (Safari). Long recordings are saved in 10-minute parts so the browser's memory stays small.
const REC_PART_MS=10*60*1000;
const REC_TYPES=['video/webm;codecs=vp9','video/webm;codecs=vp8','video/webm','video/mp4'];
function recType(){return REC_TYPES.find(t=>MediaRecorder.isTypeSupported(t))||'';}
function toggleCamRecord(camId){if(recorders[camId])stopCamRecord(camId);else startCamRecord(camId);}
function startCamRecord(camId){
  if(!window.MediaRecorder){alert("This browser can't record video. Use Chrome, Edge or Firefox.");return;}
  const video=document.getElementById('video-'+camId);
  const src=video&&video.srcObject;
  const tracks=src&&src.getVideoTracks?src.getVideoTracks().filter(t=>t.readyState==='live'):[];
  if(!tracks.length){alert('No video from this camera yet. Wait until it shows the live picture, then record.');return;}
  const r={camId,part:0,stopping:false};
  recorders[camId]=r;
  recordPart(r,new MediaStream(tracks));
  const btn=document.getElementById('rec-'+camId);if(btn)btn.classList.add('recording');
}
function recordPart(r,stream){
  const type=recType();
  let mr;
  try{mr=new MediaRecorder(stream,Object.assign({videoBitsPerSecond:4000000},type?{mimeType:type}:{}));}
  catch(e){finishRecording(r);alert('Recording could not start in this browser ('+e.message+').');return;}
  const chunks=[];
  r.mr=mr;r.part++;
  mr.ondataavailable=e=>{if(e.data&&e.data.size>0)chunks.push(e.data);};
  mr.onerror=()=>{if(mr.state!=='inactive')mr.stop();};
  mr.onstop=()=>{
    clearTimeout(r.timer);
    saveRecording(r,chunks,mr.mimeType||type);
    const live=stream.getVideoTracks().some(t=>t.readyState==='live');
    if(!r.stopping&&live)recordPart(r,stream);           // next 10-minute part
    else finishRecording(r);
  };
  mr.start(1000);
  r.timer=setTimeout(()=>{if(mr.state!=='inactive')mr.stop();},REC_PART_MS);
}
function saveRecording(r,chunks,type){
  if(!chunks.length)return;
  const blob=new Blob(chunks,{type:type||'video/webm'});
  const cam=cameras.find(c=>c.id===r.camId);
  const ext=(type||'').indexOf('mp4')>=0?'mp4':'webm';
  const a=document.createElement('a');a.href=URL.createObjectURL(blob);
  a.download=`${(cam&&cam.name)||r.camId}_${Date.now()}${r.part>1?'_part'+r.part:''}.${ext}`;a.click();
  setTimeout(()=>URL.revokeObjectURL(a.href),60000);
}
function finishRecording(r){
  if(recorders[r.camId]===r)delete recorders[r.camId];
  const btn=document.getElementById('rec-'+r.camId);if(btn)btn.classList.remove('recording');
}
// Stop and save. Also called when the camera's stream is about to be replaced (Live/AI
// switch, reconnect, sign-out), so a recording always ends with a playable file.
function stopCamRecord(camId){
  const r=recorders[camId];if(!r)return;
  r.stopping=true;
  if(r.mr&&r.mr.state!=='inactive')r.mr.stop();else finishRecording(r);
}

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
  if(!v)return;
  const c=document.createElement('canvas');c.width=v.videoWidth||1920;c.height=v.videoHeight||1080;
  c.getContext('2d').drawImage(v,0,0);
  const cam=cameras.find(x=>x.id===camId);
  const a=document.createElement('a');a.href=c.toDataURL('image/png');a.download=`${(cam&&cam.name)||camId}_${Date.now()}.png`;a.click();
}
function snapshotAll(){shownCameras().forEach(c=>snapshot(c.id));}   // the drones on screen
