// ── CAMERA CONFIG SELECTOR ──
function updateConfigCamSelector(){
  // Update config camera selector
  const sel=document.getElementById('config-cam-selector');
  sel.innerHTML=cameras.map(c=>`<option value="${esc(c.id)}">${esc(c.name)}</option>`).join('');
  // Auto select first camera if none selected
  if(!selectedCamId || !cameras.find(c=>c.id===selectedCamId)){
    selectedCamId=cameras.length?cameras[0].id:'';
  }
  sel.value=selectedCamId;
  // the Gimbal tab's own picker: same cameras, same selection
  const gsel=document.getElementById('gimbal-cam-selector');
  if(gsel){gsel.innerHTML=sel.innerHTML;gsel.value=selectedCamId;}
  loadConfigForCamera(selectedCamId);
  fetchGimbalPresets();

  // Update counts camera selector
  const countsSel=document.getElementById('counts-cam-selector');
  if(countsSel){
    const cur=countsSel.value;
    countsSel.innerHTML=`<option value="all">All Cameras (combined)</option>`+cameras.map(c=>`<option value="${esc(c.id)}">${esc(c.name)}</option>`).join('');
    countsSel.value=cameras.find(c=>c.id===cur)?cur:'all';
  }

  // Update sessions camera selector
  const sessSel=document.getElementById('sessions-cam-selector');
  if(sessSel){
    const cur2=sessSel.value;
    sessSel.innerHTML=`<option value="all">All Cameras</option>`+cameras.map(c=>`<option value="${esc(c.id)}">${esc(c.name)}</option>`).join('');
    sessSel.value=cameras.find(c=>c.id===cur2)?cur2:'all';
  }
}

// Gimbal tab picker: choose the drone there, and everything else follows it too
function onGimbalCamChange(){
  document.getElementById('config-cam-selector').value=document.getElementById('gimbal-cam-selector').value;
  onConfigCamChange();
}

function onConfigCamChange(){
  selectedCamId=document.getElementById('config-cam-selector').value;
  const gsel=document.getElementById('gimbal-cam-selector');
  if(gsel)gsel.value=selectedCamId;
  loadConfigForCamera(selectedCamId);
  showCameraInfo(selectedCamId);
  fetchGimbalPresets();
  fetchGimbalStatus();
  stopRuler();
  showMeasure();
  fetchMeasure();
  followState={following:false,targetId:null};
  updateFollowBanner();
  fetchFollowStatus();
  fetchDetections();
}

function loadConfigForCamera(camId){
  const cfg=camConfigs[camId]||{conf:0.25,model:'yolov8s.pt',classes:{"0":"person","56":"chair","63":"laptop"}};
  // Update confidence slider
  document.getElementById('conf-slider').value=cfg.conf;
  document.getElementById('conf-display').textContent=parseFloat(cfg.conf).toFixed(2);
  // Update follow-speed slider (defaults to 12 if the camera has no saved value yet)
  const fs=cfg.follow_speed||12;
  document.getElementById('follow-speed-slider').value=fs;
  document.getElementById('follow-speed-display').textContent=parseInt(fs);
  // Update auto-follow enabled toggle (defaults to enabled if the camera has no saved value yet)
  followEnabled=cfg.follow_enabled!==false;
  renderFollowEnabledToggle();
  // Update model
  document.querySelectorAll('.model-opt').forEach(m=>m.classList.remove('active'));
  const modelKey=cfg.model.replace('yolov8','').replace('.pt','');
  const modelEl=document.getElementById('model-opt-'+modelKey);
  if(modelEl)modelEl.classList.add('active');
  // Update classes checkboxes
  document.querySelectorAll('.class-item input[type=checkbox]').forEach(cb=>{
    const id=parseInt(cb.id.replace('cls-',''));
    cb.checked=cfg.classes&&cfg.classes[id]!==undefined;
  });
}

async function loadAllConfigs(){
  try{
    const r=await fetch(edgeUrl(`get_all_configs`));
    if(r.ok){camConfigs=await r.json();loadConfigForCamera(selectedCamId);}
  }catch(e){}
}

// ── CLASSES ──
function buildClassesList(){
  const list=document.getElementById('classes-list');
  list.innerHTML='';
  Object.entries(COCO_GROUPS).forEach(([group,items])=>{
    const gl=document.createElement('div');gl.className='cls-group-label';gl.textContent=group;list.appendChild(gl);
    items.forEach(item=>{
      const div=document.createElement('div');div.className='class-item';div.dataset.name=item.name;div.dataset.id=item.id;
      const cfg=camConfigs[selectedCamId]||{};
      const chk=cfg.classes&&cfg.classes[item.id]!==undefined?'checked':'';
      div.innerHTML=`<input type="checkbox" id="cls-${item.id}" ${chk} onchange="toggleClass(${item.id},'${item.name}')"><label for="cls-${item.id}" class="cls-name">${item.name}</label><span class="cls-id">#${item.id}</span>`;
      list.appendChild(div);
    });
  });
}
function filterClasses(){
  const q=document.getElementById('cls-search').value.toLowerCase();
  document.querySelectorAll('.class-item').forEach(el=>{el.style.display=el.dataset.name.includes(q)?'flex':'none';});
}
function toggleClass(id,name){
  if(!camConfigs[selectedCamId])camConfigs[selectedCamId]={conf:0.25,model:'yolov8s.pt',classes:{}};
  if(camConfigs[selectedCamId].classes[id])delete camConfigs[selectedCamId].classes[id];
  else camConfigs[selectedCamId].classes[id]=name;
}
function selectAllClasses(){
  if(!camConfigs[selectedCamId])camConfigs[selectedCamId]={conf:0.25,model:'yolov8s.pt',classes:{}};
  allCocoClasses().forEach(item=>{camConfigs[selectedCamId].classes[item.id]=item.name;});
  document.querySelectorAll('.class-item input').forEach(cb=>cb.checked=true);
}
function clearAllClasses(){
  if(!camConfigs[selectedCamId])camConfigs[selectedCamId]={conf:0.25,model:'yolov8s.pt',classes:{}};
  camConfigs[selectedCamId].classes={};
  document.querySelectorAll('.class-item input').forEach(cb=>cb.checked=false);
}
async function applyClasses(){
  if(!selectedCamId){alert('Please select a camera first.');return;}
  // Read directly from checkboxes — most reliable source of truth
  const classes={};
  document.querySelectorAll('.class-item input[type=checkbox]:checked').forEach(cb=>{
    const id=parseInt(cb.id.replace('cls-',''));
    const found=allCocoClasses().find(i=>i.id===id);
    const name=found?found.name:String(id);
    classes[id]=name;
  });
  if(!camConfigs[selectedCamId])camConfigs[selectedCamId]={conf:0.25,model:'yolov8s.pt',classes:{}};
  camConfigs[selectedCamId].classes=classes;
  try{
    await fetch(edgeUrl(`set_config`),{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({camera_id:selectedCamId,classes:classes})});
    setApiStatus(true);
    alert(`Applied ${Object.keys(classes).length} classes to ${selectedCamId}`);
  }catch(e){setApiStatus(false);}
}

// ── MODEL ──
async function setModel(m,el){
  document.querySelectorAll('.model-opt').forEach(x=>x.classList.remove('active'));
  el.classList.add('active');
  if(!camConfigs[selectedCamId])camConfigs[selectedCamId]={conf:0.25,model:m,classes:{}};
  camConfigs[selectedCamId].model=m;
  try{
    await fetch(edgeUrl(`set_config`),{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({camera_id:selectedCamId,model:m})});
    setApiStatus(true);
  }catch(e){setApiStatus(false);}
}

// ── CONFIDENCE ──
function updateConf(val){
  document.getElementById('conf-display').textContent=parseFloat(val).toFixed(2);
  if(!camConfigs[selectedCamId])camConfigs[selectedCamId]={conf:parseFloat(val),model:'yolov8s.pt',classes:{}};
  camConfigs[selectedCamId].conf=parseFloat(val);
}
async function pushConf(){
  try{
    await fetch(edgeUrl(`set_config`),{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({camera_id:selectedCamId,conf:(camConfigs[selectedCamId]&&camConfigs[selectedCamId].conf)||0.25})});
    setApiStatus(true);
  }catch(e){setApiStatus(false);}
}

// ── AUTO-FOLLOW SPEED (live operator control) ──
function updateFollowSpeed(val){
  document.getElementById('follow-speed-display').textContent=parseInt(val);
}
async function pushFollowSpeed(){
  const val=parseInt(document.getElementById('follow-speed-slider').value);
  try{
    await fetch(edgeUrl(`set_config`),{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({camera_id:selectedCamId,follow_speed:val})});
    setApiStatus(true);
  }catch(e){setApiStatus(false);}
}

// ── AUTO-FOLLOW ON/OFF (hard switch — off means clicking a box does nothing, and
// detection.py independently refuses to act on any target while this is off) ──
let followEnabled=true;
function renderFollowEnabledToggle(){
  document.getElementById('follow-enabled-track').classList.toggle('on',followEnabled);
  document.getElementById('follow-enabled-label').textContent=followEnabled?'Enabled':'Disabled';
}
async function toggleFollowEnabled(){
  followEnabled=!followEnabled;
  renderFollowEnabledToggle();
  if(!followEnabled&&followState.following){
    await stopFollow();  // turning off while actively following -> cleanly release the target
  }
  try{
    await fetch(edgeUrl(`set_config`),{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({camera_id:selectedCamId,follow_enabled:followEnabled})});
    setApiStatus(true);
  }catch(e){setApiStatus(false);}
}
