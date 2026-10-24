// login is checked by central now (the password used to be written here, readable by anyone)
let currentIP='';
let currentKey='';
let cameras=[];
let streamPCs={};
let camStreamType={};
let recorders={};
let sessions=[];
let renameCamId=null;
let isLightTheme=false;
let selectedCamId=''; // set after cameras load

// Per-camera config state
let camConfigs={};  // {cam_id: {conf, model, classes}}

// Anything that came from the server (camera and preset names, ids, labels) goes into HTML
// only through esc(): those values can be set by anyone with this server's API key.
const esc=s=>String(s==null?'':s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
// Buttons carry their camera id in data-cam (escaped) instead of inside onclick="...('id')"
const camOf=el=>el.closest('[data-cam]').dataset.cam;

const COCO_GROUPS={
  "People & Vehicles":[{id:0,name:"person"},{id:1,name:"bicycle"},{id:2,name:"car"},{id:3,name:"motorcycle"},{id:4,name:"airplane"},{id:5,name:"bus"},{id:6,name:"train"},{id:7,name:"truck"},{id:8,name:"boat"}],
  "Animals":[{id:14,name:"bird"},{id:15,name:"cat"},{id:16,name:"dog"},{id:17,name:"horse"},{id:18,name:"sheep"},{id:19,name:"cow"},{id:20,name:"elephant"},{id:21,name:"bear"},{id:22,name:"zebra"},{id:23,name:"giraffe"}],
  "Electronics":[{id:62,name:"tv"},{id:63,name:"laptop"},{id:64,name:"mouse"},{id:65,name:"remote"},{id:66,name:"keyboard"},{id:67,name:"cell phone"},{id:68,name:"microwave"},{id:69,name:"oven"}],
  "Furniture":[{id:56,name:"chair"},{id:57,name:"couch"},{id:58,name:"potted plant"},{id:59,name:"bed"},{id:60,name:"dining table"},{id:61,name:"toilet"},{id:72,name:"refrigerator"}],
  "Accessories":[{id:24,name:"backpack"},{id:25,name:"umbrella"},{id:26,name:"handbag"},{id:27,name:"tie"},{id:28,name:"suitcase"},{id:39,name:"bottle"},{id:75,name:"vase"}],
  "Sports & Outdoor":[{id:29,name:"frisbee"},{id:30,name:"skis"},{id:32,name:"sports ball"},{id:33,name:"kite"},{id:34,name:"baseball bat"},{id:36,name:"skateboard"},{id:37,name:"surfboard"},{id:38,name:"tennis racket"}],
  "Kitchen & Food":[{id:40,name:"wine glass"},{id:41,name:"cup"},{id:42,name:"fork"},{id:43,name:"knife"},{id:44,name:"spoon"},{id:45,name:"bowl"},{id:46,name:"banana"},{id:47,name:"apple"},{id:55,name:"cake"}],
  "Other":[{id:9,name:"traffic light"},{id:10,name:"fire hydrant"},{id:11,name:"stop sign"},{id:13,name:"bench"},{id:73,name:"book"},{id:74,name:"clock"},{id:76,name:"scissors"},{id:77,name:"teddy bear"}]
};

// every COCO class in one list (instead of Array.flat(), which old browsers lack)
function allCocoClasses(){return [].concat.apply([],Object.values(COCO_GROUPS));}
