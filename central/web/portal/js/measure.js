// ── MEASURE: sizes of things in the picture ──
// A switch on the Gimbal tab, per drone, kept on its server (off by default). On: detection
// boxes show how wide and tall they are, and the ruler measures between two taps on the video.
// The sums are done on the server from the drone's height, the camera's angle and the zoom
// (edge: control_api/measure.py); every size comes with its likely error.
let measureInfo={};        // camera id -> last get_measure answer
let rulerKind=null;        // 'ground' / 'height' while the ruler waits for taps, else null
let rulerPoints=[];        // taps so far: {nx,ny,x,y}
let lastRuler=null;        // the last ruler measurement that worked: {camId,kind,a,b,w,h} (to calibrate)
const RULER_HINTS={ground:'Tap the two ends of the object, both where it touches the ground',
  height:'Tap where the object touches the ground, then tap its top',
  locate:'Tap where the object touches the ground: how far it is from the drone, and its lat/long'};
const RULER_MARKS_MS=30000;   // the camera moves on: marks don't stay on the picture for long
const MEASURE_GOOD_DOWN_DEG=10;  // looking down less than this: most of the picture is above the ground

function measureOn(camId){const m=measureInfo[camId];return !!(m&&m.on);}
function fmtMetres(v){v=Number(v);if(!Number.isFinite(v))return '';return (v<10?v.toFixed(2):v.toFixed(1))+' m';}
function fmtErr(v){v=Number(v);return Number.isFinite(v)?' ±'+v.toFixed(2):'';}
// " · W 1.80 m ±0.15 · H 1.72 m ±0.14" for a detection box the server could measure, else ''
// (numbers only: nothing from the server goes into the page as it came)
function sizeText(b){
  const s=b&&b.size;
  if(!s||!measureOn(selectedCamId))return '';
  const w=fmtMetres(s.across), h=fmtMetres(s.tall), d=Number(s.dist);
  const away=Number.isFinite(d)?` · ${d<10?d.toFixed(1):d.toFixed(0)} m away`:'';
  return w&&h?` · W ${w}${fmtErr(s.across_err)} · H ${h}${fmtErr(s.tall_err)}${away}`:'';
}

async function fetchMeasure(){
  if(!currentIP||!currentKey||!selectedCamId)return;
  const cam=selectedCamId;
  try{
    const r=await fetch(edgeUrl(`get_measure&camera_id=${cam}`));
    if(!r.ok)return;
    measureInfo[cam]=await r.json();
    showMeasure();
  }catch(e){}
}
function showMeasure(){
  const track=document.getElementById('measure-track');
  if(!track)return;
  const m=measureInfo[selectedCamId]||{};
  const on=!!m.on;
  if(!on&&rulerKind)stopRuler();
  track.classList.toggle('on',on);
  document.getElementById('measure-label').textContent=on?'Measuring objects: on':'Measure objects';
  document.getElementById('measure-body').style.display=on?'block':'none';
  const fromDrone=m.height_source==='drone';
  document.getElementById('measure-source').value=fromDrone?'drone':'manual';
  document.getElementById('measure-height-row').style.display=fromDrone?'none':'flex';
  document.getElementById('measure-drone-note').style.display=fromDrone?'block':'none';
  // the drone's own GPS position (comes with its height): where located points are worked out from
  const gps=document.getElementById('measure-gps');
  const p=m.drone_position;
  gps.style.display=fromDrone?'block':'none';
  document.getElementById('measure-gps-text').textContent=!p?'Drone GPS: no position yet'
    :`Drone GPS: ${fmtLatLon(p.lat,p.lon)}`+(p.heading!=null?` · nose ${fmtBearing(p.heading)}`:' · no compass heading');
  document.getElementById('measure-yaw-flip').checked=!!m.yaw_flipped;
  const h=document.getElementById('measure-height');
  if(document.activeElement!==h&&m.height!=null)h.value=m.height;
  const st=document.getElementById('measure-status');
  if(m.ready){
    const u=m.using||{};
    const down=-Number(u.pitch);                 // the gimbal's pitch: negative looks down
    const aim=down>=0?`${down.toFixed(0)}° down`:`${(-down).toFixed(0)}° UP`;
    st.textContent=`Ready · camera ${Number(u.height)<10?Number(u.height).toFixed(2):Number(u.height).toFixed(1)} m up · camera ${aim} · zoom ${Number(u.zoom).toFixed(1)}x`;
    st.style.color='var(--g4)';
    // looking level or up, only the bottom of the picture (if anything) reaches the ground: say so,
    // or objects just get no size and it looks broken
    if(down<MEASURE_GOOD_DOWN_DEG){
      st.textContent+=` · tilt the camera down (${MEASURE_GOOD_DOWN_DEG}°+): only things whose bottom is below the picture's middle can be measured`;
      st.style.color='var(--amber,#f5a623)';
    }
  }else{
    st.textContent=on?(m.reason||''):'';
    st.style.color='var(--amber,#f5a623)';
  }
  const lens=(m.using||{}).lens||{};
  const cal=document.getElementById('measure-lens');
  if(cal)cal.textContent=!m.ready?'':Number(lens.from)>0
    ?`Lens: calibrated ×${Number(lens.factor).toFixed(3)} (from ${Number(lens.from)} measurement${Number(lens.from)>1?'s':''})`
    :'Lens: not calibrated yet (SIYI\'s figure, ±5%)';
  document.getElementById('measure-cal-reset').style.display=Number(lens.from)>0?'inline-block':'none';
  document.getElementById('measure-cal-row').style.display=lastRuler&&lastRuler.camId===selectedCamId?'flex':'none';
  document.querySelectorAll('#measure-tools [data-ruler]').forEach(b=>b.classList.toggle('pressed',b.dataset.ruler===rulerKind));
  document.getElementById('measure-hint').textContent=rulerKind?RULER_HINTS[rulerKind]
    :'Sizes show on detected objects. For anything else, pick a ruler and tap the video.';
  renderDetectionOverlay();          // sizes on or off the boxes; boxes let taps through for the ruler
}
async function setMeasure(changes){
  if(!currentIP||!currentKey||!selectedCamId){alert('Select a camera first.');return;}
  const cam=selectedCamId;
  measureInfo[cam]=Object.assign({},measureInfo[cam],changes);   // shown at once
  showMeasure();
  try{
    const r=await fetch(edgeUrl(`set_measure`),{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify(Object.assign({camera_id:cam},changes))});
    if(!r.ok){const e=await r.json().catch(()=>({}));alert(e.error||'Could not save that');}
  }catch(e){}
  fetchMeasure();
}
function fmtLatLon(lat,lon){lat=Number(lat);lon=Number(lon);
  return Number.isFinite(lat)&&Number.isFinite(lon)?lat.toFixed(6)+', '+lon.toFixed(6):'';}
function fmtBearing(b){b=Number(b);if(!Number.isFinite(b))return '';
  return ['N','NE','E','SE','S','SW','W','NW'][Math.floor(((b%360)+360+22.5)%360/45)]+' '+b.toFixed(0)+'°';}
function onYawFlip(v){setMeasure({yaw_flipped:!!v});}
function toggleMeasure(){setMeasure({on:!measureOn(selectedCamId)});}
function onMeasureSource(v){setMeasure({height_source:v==='drone'?'drone':'manual'});}
function onMeasureHeight(v){
  const h=parseFloat(v);
  if(!Number.isFinite(h)||h<0.1||h>500){alert('Camera height: 0.1 to 500 m');return;}
  setMeasure({height:h});
}

// ── the ruler ──
function startRuler(kind){
  rulerKind=rulerKind===kind?null:kind;
  rulerPoints=[];
  clearRulerMarks(selectedCamId);
  showMeasure();
}
function stopRuler(){rulerKind=null;rulerPoints=[];}
function clearRulerMarks(camId){
  const v=document.getElementById('video-'+camId);
  if(v&&v.parentElement)v.parentElement.querySelectorAll('.ruler-mark').forEach(e=>e.remove());
}
function rulerMark(wrap,cls,x,y){
  const d=document.createElement('div');
  d.className='ruler-mark '+cls;
  d.style.left=x+'px';d.style.top=y+'px';
  wrap.appendChild(d);
  setTimeout(()=>d.remove(),RULER_MARKS_MS);
  return d;
}
// A tap on the video while a ruler is picked. true: the tap was the ruler's (no focus there)
function rulerTap(camId,video,cssX,cssY){
  if(!rulerKind||camId!==selectedCamId||!measureOn(camId))return false;
  const vw=video.videoWidth||1920, vh=video.videoHeight||1080;
  const rect=video.getBoundingClientRect();
  // same letterbox mapping as focus: the point as a fraction of the actual picture
  const scale=Math.min(rect.width/vw,rect.height/vh);
  const offX=(rect.width-vw*scale)/2, offY=(rect.height-vh*scale)/2;
  const nx=(cssX-offX)/(vw*scale), ny=(cssY-offY)/(vh*scale);
  if(nx<0||ny<0||nx>1||ny>1)return true;          // on the black bars: not a point of the picture
  const wrap=video.parentElement;
  if(rulerPoints.length===0)clearRulerMarks(camId);
  rulerPoints.push({nx:nx,ny:ny,x:cssX,y:cssY});
  rulerMark(wrap,'ruler-dot',cssX,cssY);
  if(rulerKind==='locate'){              // one tap is enough: where it stands
    const pt=rulerPoints[0];
    rulerPoints=[];
    sendLocate(camId,wrap,pt,vw,vh);
    return true;
  }
  if(rulerPoints.length===2){
    const pts=rulerPoints;
    rulerPoints=[];
    sendRuler(camId,wrap,rulerKind,pts,vw,vh);
  }
  return true;
}
async function sendRuler(camId,wrap,kind,pts,vw,vh){
  const a=pts[0], b=pts[1];
  const line=rulerMark(wrap,'ruler-line',a.x,a.y);
  line.style.width=Math.hypot(b.x-a.x,b.y-a.y)+'px';
  line.style.transform='rotate('+Math.atan2(b.y-a.y,b.x-a.x)+'rad)';
  const label=rulerMark(wrap,'ruler-label',(a.x+b.x)/2,(a.y+b.y)/2);
  label.textContent='measuring…';
  let text='no reading';
  try{
    const r=await fetch(edgeUrl(`measure_points`),{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({camera_id:camId,kind:kind,a:{x:a.nx,y:a.ny},b:{x:b.nx,y:b.ny},w:vw,h:vh})});
    const m=await r.json();
    if(r.ok&&m.ok){
      text=fmtMetres(m.value)+fmtErr(m.err);
      if(kind==='height'&&Number.isFinite(Number(m.top_below))){
        const below=Number(m.top_below);
        text+=` · its top is ${fmtMetres(Math.abs(below))} ${below>=0?'below':'ABOVE'} the drone, ${fmtMetres(m.horizontal)} away`;
      }
      lastRuler={camId:camId,kind:kind,a:{x:a.nx,y:a.ny},b:{x:b.nx,y:b.ny},w:vw,h:vh,value:m.value};
    }else if(m.reason)text=String(m.reason);
  }catch(e){}
  label.textContent=text;
  const last=document.getElementById('measure-last');
  if(last)last.textContent=(kind==='height'?'Height: ':'Length: ')+text;
  showMeasure();                      // the "real length" box for calibrating shows after a reading
}

// ── locate: one point on the ground -> how far from the drone, which way, its lat/long ──
async function sendLocate(camId,wrap,pt,vw,vh){
  const label=rulerMark(wrap,'ruler-label',pt.x,pt.y-18);
  label.textContent='locating…';
  const box=document.getElementById('measure-locate');
  box.replaceChildren();
  let short='no reading';
  try{
    const r=await fetch(edgeUrl(`measure_locate`),{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({camera_id:camId,point:{x:pt.nx,y:pt.ny},w:vw,h:vh})});
    const m=await r.json();
    if(r.ok&&m.ok){
      short=fmtMetres(m.horizontal)+' away';
      const line=t=>{const d=document.createElement('div');d.textContent=t;box.appendChild(d);return d;};
      line(`Horizontal: ${fmtMetres(m.horizontal)}${fmtErr(m.horizontal_err)} along the ground`);
      line(`Vertical: ${fmtMetres(m.vertical)}${fmtErr(m.vertical_err)} below the drone`);
      line(`Straight line: ${fmtMetres(m.straight)}${fmtErr(m.straight_err)}`);
      if(Number.isFinite(Number(m.lat))){
        line(`Direction: ${fmtBearing(m.bearing)} from the drone`);
        const obj=fmtLatLon(m.lat,m.lon);
        const row=line(`Object: ${obj} ±${Number(m.pos_err).toFixed(0)} m `);
        locateLinks(row,obj,Number(m.lat),Number(m.lon));
        if(m.drone){const dr=line(`Drone: ${fmtLatLon(m.drone.lat,m.drone.lon)} `);
          locateLinks(dr,fmtLatLon(m.drone.lat,m.drone.lon),Number(m.drone.lat),Number(m.drone.lon));}
      }else if(m.no_position){
        const d=line(String(m.no_position));d.style.color='var(--amber,#f5a623)';
      }
    }else if(m.reason){short=String(m.reason);box.textContent=short;}
  }catch(e){}
  label.textContent=short;
}
// "copy" and "map" after a lat/long (built from numbers only)
function locateLinks(row,text,lat,lon){
  if(!Number.isFinite(lat)||!Number.isFinite(lon))return;
  const copy=document.createElement('button');
  copy.className='gimbal-zoom-btn';copy.style.padding='0 6px';copy.textContent='copy';
  copy.onclick=()=>{navigator.clipboard&&navigator.clipboard.writeText(text);copy.textContent='copied';};
  const map=document.createElement('a');
  map.href=`https://www.google.com/maps?q=${lat.toFixed(7)},${lon.toFixed(7)}`;
  map.target='_blank';map.rel='noopener noreferrer';map.textContent='map';map.style.marginLeft='6px';map.style.color='inherit';
  row.append(copy,map);
}

// ── lens calibration ── measure something of known length with the ruler, type its real
// length: the server works out how far off the lens figure is on this camera and keeps it
async function calibrateLens(){
  const r0=lastRuler;
  const cam=selectedCamId;
  const input=document.getElementById('measure-cal-true');
  const msg=document.getElementById('measure-cal-msg');
  const trueM=parseFloat(input.value);
  if(!r0||r0.camId!==cam){msg.textContent='Measure something first with the ruler';return;}
  if(!Number.isFinite(trueM)||trueM<0.05||trueM>1000){msg.textContent='Type its real length in metres, e.g. 0.45';return;}
  msg.textContent='Calibrating…';
  try{
    const r=await fetch(edgeUrl(`measure_calibrate`),{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({camera_id:cam,kind:r0.kind,a:r0.a,b:r0.b,w:r0.w,h:r0.h,true_length:trueM})});
    const m=await r.json();
    if(r.ok&&m.ok){
      msg.textContent=`Saved: this one ×${Number(m.this).toFixed(3)}; the lens now uses ×${Number(m.factor).toFixed(3)} (from ${Number(m.from)}). Do 3-5 at different distances.`;
      input.value='';lastRuler=null;
    }else msg.textContent=String(m.reason||m.error||'Could not calibrate');
  }catch(e){msg.textContent='Could not calibrate';}
  fetchMeasure();
}
async function resetLensCalibration(){
  if(!confirm('Forget the lens calibration for this drone\'s camera?'))return;
  try{
    await fetch(edgeUrl(`measure_calibrate`),{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({camera_id:selectedCamId,reset:true})});
  }catch(e){}
  document.getElementById('measure-cal-msg').textContent='Calibration forgotten';
  fetchMeasure();
}
