// ── LOGIN ──
document.getElementById('password').addEventListener('keydown',e=>{if(e.key==='Enter')doLogin();});
function togglePwd(){const i=document.getElementById('password');i.type=i.type==='password'?'text':'password';}
async function doLogin(){
  const client=document.getElementById('client-id').value.trim();
  const pw=document.getElementById('password').value;
  try{
    enterApp(await portalLogin(client,pw));
  }catch(err){
    const e=document.getElementById('login-err');e.textContent=err.message;e.style.display='block';setTimeout(()=>e.style.display='none',3000);
  }
}
function enterApp(session){
  if(!session)return;
  document.getElementById('login-screen').style.display='none';
  document.getElementById('main-app').style.display='flex';
  window.scrollTo(0,0);
  document.getElementById('client-name').textContent=session.name+' ('+session.client+')';
  document.getElementById('server-state').textContent=serverStateText();
  initApp();
  connectAll();
  renderSetup();
}
function showLoginAgain(){
  if(document.getElementById('main-app').style.display==='none')return;
  logout(true);
}
// already logged in (page reload)? go straight in
window.addEventListener('load',()=>portalSession().then(s=>{if(s)enterApp(s);}));
function logout(expired){
  if(!expired)portalLogout();
  [countInterval,sessionInterval,gimbalStatusInterval,detectionsInterval,followStatusInterval].forEach(i=>{if(i)clearInterval(i);});
  Object.keys(recorders).forEach(stopCamRecord);   // save any recording first
  Object.values(streamPCs).forEach(pc=>{try{pc.close();}catch(e){}});
  document.getElementById('login-screen').style.display='flex';
  document.getElementById('main-app').style.display='none';
  document.getElementById('password').value='';
}

// ── INIT ──
function initApp(){
  
  buildClassesList();
  renderStreamGrid(); // show empty state
  // DO NOT load cameras on startup — wait for user to enter IP and click Connect
}
function updateClock(){document.getElementById('clock').textContent=new Date().toUTCString().slice(17,25)+' UTC';}

// ── MOBILE ──
function toggleSidebar(){document.getElementById('sidebar').classList.toggle('open');document.getElementById('sidebar-overlay').classList.toggle('show');}
function closeSidebar(){document.getElementById('sidebar').classList.remove('open');document.getElementById('sidebar-overlay').classList.remove('show');}
