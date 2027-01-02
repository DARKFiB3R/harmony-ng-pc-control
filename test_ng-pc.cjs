// Exercise the real LCD handlers against a stub window without building the card.
const fs = require('node:fs');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const src = fs.readFileSync('web/app.js','utf8').replace(/^import .*$/gm, '');
const nodes = new Map(), listeners = {}, sent=[], timers = new Map();
const noop=()=>{};
let now=0, next=0;
function el(id) {
  if (!nodes.has(id)) nodes.set(id,{id, append:noop, classList:{toggle:noop,remove:noop,add:noop}, setAttribute:noop, textContent:'', dataset:{},
    parentElement:{querySelector:()=>null,classList:{toggle:noop,remove:noop,add:noop}}, getContext:()=>({clearRect:noop,putImageData:noop}),getBoundingClientRect:()=>({left:80,top:70,right:320,bottom:390,width:240,height:320})});
  return nodes.get(id);
}
const w={
  mapEvent:noop,
  location:{search:'?t=trial'}, URLSearchParams,
  document:{getElementById:el,createElement:el},
  ImageData:class {constructor(){this.data=new Uint8Array(240*320*4)}},
  performance:{now:()=>now},setTimeout:(fn,ms)=>{timers.set(++next,{fn,ms});return next},
  clearTimeout:id=>timers.delete(id),setInterval:noop,
  addEventListener:(type,f,opts)=>{listeners[type]={f,opts}},
  fetch:async (url,options)=>{
    sent.push([url,JSON.parse(options.body)]);
    return {ok:true,json:async()=>({}),headers:{get:k=>k==='X-Page'?'t|devices/list0':'Devices'},arrayBuffer:async()=>new ArrayBuffer(240*320*2)}
  }
};
w.window=w;
vm.createContext(w);
const run=code=>vm.runInContext(code,w);
const start=src.indexOf('const TOKEN');
const end=src.indexOf('const controls =');
assert.ok(start>0 && end>start);
run(src.slice(start,end).replace(/^fitWindow\(\);.*$/gm,'').replace(/^setTimeout\(fitWindow,.*$/gm,'')+'\nconst kbDown=new Map();screenCanvas=$("lcd");badge=$("badge");ui.state={view:"devices",screen_on:true};ui.status="online";ui.inputOn=true;');
function wheel(deltaY,deltaMode=0,y=100,extras={}){
 let blocked=false;
 listeners.wheel.f({deltaY,deltaMode,clientX:132,clientY:y,composedPath:()=>[el('overlay'),el('remote')],preventDefault:()=>blocked=true,stopPropagation:noop,...extras});
 return blocked;
}
function flush() {
  const entries=[...timers.entries()];
  assert.equal(entries.length,1);
  const [id,t]=entries[0];
  timers.delete(id); now+=t.ms;t.fn();
}
(async()=>{
 assert.equal(listeners.wheel.opts.capture,true);
 assert.equal(listeners.wheel.opts.passive,false);
 assert(!wheel(100,0,69));assert(!wheel(100,0,390));
 assert(!wheel(100,0,200,{ctrlKey:true}));
 assert(!wheel(120,0,150,{composedPath:()=>[el('modal')]}));
 for (const [delta,unit,y] of [[1,0,71],[-3,1,388],[1,2,193],[-120,0,210]]){
   assert(wheel(delta,unit,y));flush();
   const [url,body]=sent.at(-1);
   assert.equal(url,'/api/act');assert.equal(body.kind,'path');
   const [a,b,last]=body.points;
   assert.equal(Math.sign(a[1]-b[1]),Math.sign(delta));
   assert(Math.abs(a[1]-b[1])>=108 && a[1]>=80 && a[1]<=240);
   assert.equal(b[1],last[1]);assert(last[2]>60);
 }
 for(let j=0;j<30;j++)wheel(1);
 assert.equal(timers.size,1);flush();
 assert.equal(sent.length,5);
 wheel(120);
 run("ui.inputOn=false;changeView(true)");
 await run('browseQueue');
 assert.equal(timers.size,0);
 assert.equal(el('badge').textContent,'CACHED');
 assert.equal(el('m-screen').textContent,'Cached');
 assert.equal(el('saved-view').textContent,'Watch live');
 wheel(120);assert.equal(timers.size,0);
 run("sendKey(['Volume',115],60);act({kind:'go',dest:'devices'});act({kind:'tap',x:30,y:40});onPredictEnd({id:0})");
 await run('browseQueue');
 assert.equal(sent.length,10);
 assert(sent.slice(5).every(([url])=>url==='/api/map/browse'));
 run("changeView(false);act({kind:'wake'})");
 wheel(-3,1);
 assert.equal(sent.length,10);
 assert.equal(el('saved-view').textContent,'Navigate cached UI');
 run("ui.inputOn=true;changeView(false);startPred({id:3,kind:'drag'});onPredictEnd({id:0})");
 assert.equal(run('ui.pred'),null);
 assert.equal(el('m-screen').textContent,'Live');
 // A stale asynchronous browse must never paint over a restored live screen.
 run('ui.inputOn=false;changeView(true);ui.inputOn=true;changeView(false)');
 await run('browseQueue');
 assert.equal(run('savedPixels'),null);
 assert.equal(sent.length,10);
 console.log('PASS wheel modes, bounds, overlapping layers, coalescing, saved routing, return to live and immediate preview end');
 // Exercise the LCD listeners with a sleeping live screen and PC input off.
 const root = {addEventListener(type, fn) { listeners[type] = {f:fn}; }};
 const lcd = el('lcd');
 w.root = root;
 w.fetch = async (url, options) => {
   assert.equal(url, '/api/map/browse');
   sent.push([url, JSON.parse(options.body)]);
   const headers = {'X-Page':'local%7Csim/activities', 'X-Label':'activities', 'Content-Type':'application/octet-stream'};
   return {ok:true, headers:{get:key=>headers[key]}, arrayBuffer:async()=>new ArrayBuffer(240*320*2)};
 };
 run("ui.inputOn=false;ui.screenOn=false;ui.settings.trail='off';trailCanvas=$('trail');attachTouch(root,screenCanvas);changeView(true)");
 await run('browseQueue');
 function pointer(type,x,y) {
   listeners[type].f({button:0,pointerId:1,composedPath:()=>[lcd,el('remote')],
     clientX:x+80.5,clientY:y+70.5,timeStamp:now,preventDefault:noop,stopPropagation:noop});
 }
 async function contact(x,y,end=x,steps=0) {
   pointer('pointerdown',x,y);
   for(let i=1;i<=steps;i++) {
     now+=10;
     pointer('pointermove',x+(end-x)*i/steps,y);
   }
   now+=steps?5:55;
   pointer('pointerup',end,y);
   await run('browseQueue');
   flush(); // trail timeout
   return sent.at(-1)[1].action;
 }
 async function turnPage(delta) {
   assert(wheel(delta));
   assert.equal(timers.size,0);
   await run('browseQueue');
   const move=sent.at(-1)[1].action;
   assert.equal(move.kind,'path');
   assert.equal(Math.sign(move.points[0][1]-move.points.at(-1)[1]),Math.sign(delta));
 }
 for (let page=0;page<2;page++) {
   if(page) await turnPage(120);
   for(const y of [72,159,250]) for(const x of [55,175]) {
     const tap=await contact(x,y);
     assert.deepEqual([tap.kind,tap.x,tap.y],['tap',x,y]);
     const back=await contact(32,160,210,page?16:0);
     assert.equal(back.kind,'path');
     assert.equal(back.points.at(-1)[0],210);
   }
 }
 await turnPage(-120);
 assert.equal(sent.length,37);
 const burst = [120, 120, -120, 1, -1];
 for (const delta of burst) assert(wheel(delta));
 assert.equal(timers.size,0);
 await run('browseQueue');
 assert.deepEqual(sent.slice(37).map(([,body])=>{
   const points=body.action.points;
   return points[0][1]-points.at(-1)[1];
 }),[120,120,-120,40,-40]);
 assert(sent.slice(11).every(([,body])=>body.src==='local|sim/activities'));
 console.log('PASS offline tile taps, sparse and continuous right swipes, immediate wheel bursts and reversals');
 w.document.body={dataset:{tab:'remote'}};
 for(const id of ['controls-keys','jump-menu','shot']) el(id).matches=()=>false;
 const keyboard=src.slice(src.indexOf('const KB ='),src.indexOf("document.addEventListener('visibilitychange'"));
 run("const pendingService=null, shotMenu=$('shot');"+keyboard.replace('const kbDown = new Map();',''));
 const arrow={key:'ArrowDown',target:{},preventDefault:noop};
 listeners.keydown.f(arrow);
 await run('browseQueue');
 assert.equal(sent.at(-1)[1].action.code,108);
 listeners.keydown.f({...arrow,repeat:true});
 await run('browseQueue');
 assert.equal(sent.length,44);
 listeners.keyup.f(arrow);
 await run('browseQueue');
 assert.equal(sent.length,44);
 w.fetch=async (url,options)=>{
   sent.push([url,JSON.parse(options.body)]);
   return {ok:true,json:async()=>({})};
 };
 run('ui.inputOn=true;changeView(false)');
 listeners.keydown.f(arrow);
 listeners.keydown.f({...arrow,repeat:true});
 assert.equal(sent.length,44);
 listeners.keyup.f(arrow);
 assert.equal(sent.length,45);
 assert.equal(sent.at(-1)[0],'/api/act');
 console.log('PASS cached arrow keydown and repeat, live keyup');
 const loader = {hidden:true};
 lcd.parentElement.querySelector = selector => selector === '.map-loader' ? loader : null;
 run("ui.inputReady=true;ui.inputEpoch=3;ui.mapCounts={running:false,input_epoch:3,theme_pages:1}");
 listeners.keydown.f(arrow);
 pointer('pointerdown',30,50);
 assert(wheel(120));
 run("updateMap({running:true,input_epoch:4,theme_pages:1})");
 assert.equal(loader.hidden,false);
 assert.equal(el('pred-text').textContent,'Mapping in progress');
 assert.equal(el('m-screen').textContent,'Mapping');
 for (const id of ['sw-input','b-wake','sw-awake','b-go']) assert.equal(el(id).disabled,true);
 assert.equal(run('ui.inputOn'),true);
 assert.equal(timers.size,0);
 run("act({kind:'wake'});showState({view:'devices',screen_on:false})");
 assert.equal(loader.hidden,false);
 assert(wheel(120));
 pointer('pointerdown',30,50);
 run("updateMap({running:false,input_epoch:5,theme_pages:1})");
 assert.equal(loader.hidden,false);
 run("act({kind:'wake'})");
 pointer('pointerup',30,50);
 listeners.keyup.f(arrow);
 assert.equal(sent.length,45);
 run("completeRemapLoop()");
 assert.equal(loader.hidden,true);
 assert.equal(el('m-screen').textContent,'off');
 for (const id of ['sw-input','b-wake','sw-awake','b-go']) assert.equal(el(id).disabled,false);
 run("act({kind:'wake'})");
 assert.equal(sent.at(-1)[1]._epoch,5);
 run("ui.inputOn=false;changeView(false);updateMap({running:true,input_epoch:6,theme_pages:1});completeRemapLoop()");
 assert.equal(loader.hidden,false);
 run("updateMap({running:false,input_epoch:7,theme_pages:1})");
 assert.equal(loader.hidden,true);
 assert.equal(run('saved'),false);
 assert.equal(el('pred-text').textContent,'Safe · Watch live');
 run("changeView(true);updateMap({running:true,input_epoch:8,theme_pages:1})");
 await run('browseQueue');
 assert.equal(run('saved'),false);
 assert.equal(loader.hidden,false);
 w.fetch = async () => ({
   ok: true, headers: {get: key => key === 'X-Page' ? 't|devices/list0' : 'Devices'},
   arrayBuffer: async () => new ArrayBuffer(240 * 320 * 2)
 });
 run("updateMap({running:false,input_epoch:9,theme_pages:1});updateMap({running:true,input_epoch:8,theme_pages:1})");
 assert.equal(loader.hidden,false);
 run("completeRemapLoop()");
 await run('browseQueue');
 assert.equal(loader.hidden,true);
 assert.equal(run('saved'),true);
 assert.equal(el('m-screen').textContent,'Cached');
 console.log('PASS Remap loader, stale pointer/key/wheel cancellation, and Active and Safe view restoration');
})().catch(e=>{console.error(e);process.exitCode=1});
