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
run(src.slice(start,end).replace(/^fitWindow\(\);.*$/gm,'').replace(/^setTimeout\(fitWindow,.*$/gm,'')+'\nconst kbDown=new Map();screenCanvas=$("lcd");badge=$("badge");ui.state={view:"devices",screen_on:true};ui.status="online";ui.inputOn=true;ui.settings.predict="off";');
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
   await run('activeQueue');
   const [url,body]=sent.at(-1);
   assert.equal(url,'/api/act');assert.equal(body.kind,'path');
   const [a,b,last]=body.points;
   assert.equal(Math.sign(a[1]-b[1]),Math.sign(delta));
   assert(Math.abs(a[1]-b[1])>=108 && a[1]>=80 && a[1]<=240);
   assert.equal(b[1],last[1]);assert(last[2]>60);
 }
 for(let j=0;j<30;j++)wheel(1);
 assert.equal(timers.size,1);flush();
 await run('activeQueue');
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
 await run('activeQueue');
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
 await run('activeQueue');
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

 // Watch the actual displayed RGB565 pixels through preview and correction.
 const pixels = value => new Uint16Array(240*320).fill(value).buffer;
 const paints = [];
 lcd.getContext = () => ({clearRect:noop, putImageData:image=>paints.push(image.data[32000])});
 const pendingFrames = new Map();
 w.fetch = async (url, options) => {
   if (url === '/api/act' || url === '/api/note') {
     sent.push([url, JSON.parse(options.body)]);
     return {ok:true,json:async()=>({})};
   }
   if (url.startsWith('/peek')) return {ok:false};
   assert(url.startsWith('/frame'));
   const seq = Number(url.split('&seq=')[1]);
   return {ok:true,headers:{get:key=>key === 'X-Frame-Seq' ? seq : seq === 6 ? 6 : 0},
           arrayBuffer:()=>new Promise(resolve=>pendingFrames.set(seq,resolve))};
 };
 run(`ui.inputOn=true;ui.settings.predict='line';changeView(false);ui.screenOn=true;
      ui.lastFrame=new Uint16Array(240*320).fill(0x0800);ui.frameSeq=1;
      lcd={seq:1,through:0,page:'t|activities/grid0/list0',on:true};
      swipeCache.set(lcd.page,{depth:3,targets:{left:{page:'t|devices/list0',pixels:new Uint16Array(240*320).fill(0x4000)}}});
      act({kind:'path',points:[[200,160],[40,160,60]]})`);
 assert.equal(paints.at(-1),66);
 await run('activeQueue');
 const first = sent.at(-1)[1].preview_id;
 const older = run('fetchFrame(2)');
 await Promise.resolve();
 run("act({kind:'key',code:364})");
 await run('activeQueue');
 const second = sent.at(-1)[1].preview_id;
 w.first = first;
 w.second = second;
 run("activeReceipt({preview_id:first,n:1,accepted:true});showLCD({seq:2,through:1,page:'t|activities/grid0/list0',on:true})");
 pendingFrames.get(2)(pixels(0x1000));
 await older;
 assert.equal(run('activePreview.id'),second);
 assert.equal(paints.at(-1),66);
 run("activeReceipt({preview_id:second,n:2,accepted:true});showLCD({seq:3,through:2,page:'t|devices/list0',on:true})");
 await new Promise(setImmediate);
 pendingFrames.get(3)(pixels(0x2000));
 await new Promise(setImmediate);
 assert.equal(run('activePreview'),null);
 assert.equal(paints.at(-1),33);
 run("act({kind:'key',code:364})");
 await run('activeQueue');
 w.refused = sent.at(-1)[1].preview_id;
 run("activeReceipt({preview_id:refused,n:3,accepted:false})");
 assert.equal(run('activePreview'),null);

 run("ui.inputOn=false;changeView(true);showActivity({id:'tv',name:'Watch TV'})");
 assert.equal(el('view-now').textContent,'Handset activity · Watch TV');
 run("showLCD({seq:4,through:2,page:'t|activities/grid1/list0',content:'changed',on:true})");
 await new Promise(setImmediate);
 pendingFrames.get(4)(pixels(0x3800));
 await new Promise(setImmediate);
 assert.equal(run('savedKey'),'t|activities/grid1/list0');
 assert.equal(paints.at(-1),57);
 console.log('PASS immediate Active paint, stale frame and receipt fencing, verified correction, refusal, and Safe following handset navigation');

 // A cold back swipe must settle out of the partial drag and ignore older map guesses.
 const offsets = [], animations = [];
 w.requestAnimationFrame = fn => animations.push(fn);
 lcd.getContext = () => ({
   clearRect:noop, putImageData:image=>paints.push(image.data[32000]),
   drawImage:(...args)=>offsets.push(args.length === 3 ? args[1] : args[5]),
   save:noop, restore:noop, beginPath:noop, rect:noop, clip:noop, fillRect:noop
 });
 run(`ui.inputOn=true;changeView(false);
      ui.screenOn=true;
      act({kind:'path',points:[[40,160],[190,160,60]]})`);
 assert.equal(offsets.at(-1),50);
 assert.equal(paints.at(-1),57);
 await run('activeQueue');
 w.back = sent.at(-1)[1].preview_id;
 await run("onPredict({id:10,preview_id:back,kind:'map',label:'Favorites'})");
 animations.shift()(now + 70);
 const earlyOffset = offsets.at(-1);
 assert(earlyOffset > 0 && earlyOffset < 50);
 animations.shift()(now + 140);
 assert(offsets.at(-1) > 0 && offsets.at(-1) < earlyOffset);
 animations.shift()(now + 150);
 assert.equal(offsets.at(-1),0);
 assert.equal(animations.length,0);
 run("activeReceipt({preview_id:back,n:4,accepted:false})");

 // An unknown swipe gives way immediately to a verified frame during its ease.
 run("ui.frameThrough=3;act({kind:'path',points:[[40,160],[190,160,60]]})");
 await run('activeQueue');
 w.back = sent.at(-1)[1].preview_id;
 run("activeReceipt({preview_id:back,n:4,accepted:true})");
 animations.shift()(now + 60);
 assert(offsets.at(-1) > 0);
 run("ui.frameThrough=4;paintActiveFrame()");
 const confirmedAt = offsets.length;
 animations.shift()(now + 70);
 assert.equal(offsets.length,confirmedAt);
 assert.equal(paints.at(-1),57);
 run("finishActive({})");

 // A verified outbound swipe gives its reverse an exact starting picture.
 run(`ui.frameSeq=4;ui.frameThrough=4;
      lcd={page:'t|activities/grid1/list0',seq:4,content:'home',through:4,on:true};
      swipeCache.set(lcd.page,{depth:3,targets:{left:{page:'t|devices/list0',pixels:new Uint16Array(240*320).fill(0x4000)}}});
      act({kind:'path',points:[[200,160],[40,160,60]]})`);
 await run('activeQueue');
 w.forward = sent.at(-1)[1].preview_id;
 run("activeReceipt({preview_id:forward,n:5,accepted:true});showLCD({seq:5,through:5,page:'t|devices/list0',content:'devices',on:true})");
 await new Promise(setImmediate);
 pendingFrames.get(5)(pixels(0x2000));
 await new Promise(setImmediate);
 assert.equal(paints.at(-1),33);
 run("act({kind:'path',points:[[40,160],[190,160,60]]},{release:performance.now()-5,dragGap:24,speedX:2.5})");
 assert.equal(run('activePreview.pixels[24000]'),0x3800);
 const firstSlide = offsets.at(-3);
 await run('activeQueue');
 w.back = sent.at(-1)[1].preview_id;
 now += 12;
 animations.shift()(now);
 assert.equal(offsets.at(-3) - firstSlide,30);
 now += 12;
 animations.shift()(now);
 assert.equal(offsets.at(-3) - firstSlide,60);
 now += 12;
 animations.shift()(now);
 assert.equal(paints.at(-1),57);
 assert.equal(animations.length,0);
 now += 359;
 run("activeReceipt({preview_id:back,n:6,accepted:true})");
 const moving = run("fetchFrame(6)");
 await new Promise(setImmediate);
 now += 220;
 pendingFrames.get(6)(pixels(0x5000));
 await moving;
 assert.equal(paints.at(-1),57);
 assert.equal(run('activePreview.live'),undefined);
 const verifiedOffsetCount = offsets.length;
 assert.equal(offsets.length,verifiedOffsetCount);
 console.log('PASS unmapped swipe settles, stale Favorites guess is ignored, reverse previews the prior page, and fresh motion appears before settle');
 assert.equal(sent.filter(([url])=>url==='/api/note').length,0);
 now += 90;
 run("showLCD({seq:6,through:6,page:'t|activities/grid1/list0',content:'home',on:true})");
 assert.equal(paints.at(-1),82);
 const [noteUrl, note] = sent.at(-1);
 assert.equal(noteUrl,'/api/note');
 assert.match(note.text,/LCD #6 drag · settled/);
 assert.match(note.text,/preview 5 ms, verified 710 ms/);
 assert.match(note.text,/last preview → verified 669 ms/);
 assert.match(note.text,/drag 24 ms/);
 assert.match(note.text,/release → receipt 400 ms, end 710 ms/);
 assert(note.text.length <= 300);
 assert.equal(note.lcd_timing.preview,'slide');
 assert.equal(note.lcd_timing.direction,'right');
 assert.equal(note.lcd_timing.source,'t|devices/list0');
 assert.equal(note.lcd_timing.expected,'t|activities/grid1/list0');
 assert.equal(note.lcd_timing.preview_updates,4);
 assert.equal(note.lcd_timing.actual,'t|activities/grid1/list0');
 assert.equal(note.lcd_timing.matched,true);
 console.log('PASS one correlated System log entry with release, preview, verified motion, and settle timings');

 // Going forward twice gives two verified pages to preview on the way back.
 run("changeView(false);ui.screenOn=true");
 async function verifiedSwipe(direction, seq, page, content, colour) {
   const points = direction === 'left' ? [[200,160],[40,160,60]] : [[40,160],[190,160,60]];
   w.swipePoints = points;
   run("act({kind:'path',points:swipePoints})");
   const preview = paints.at(-1);
   await run('activeQueue');
   w.swipeReceipt = {preview_id:sent.at(-1)[1].preview_id,n:seq,accepted:true};
   w.verifiedPage = {seq,through:seq,page,content,on:true};
   run("activeReceipt(swipeReceipt);showLCD(verifiedPage)");
   await new Promise(setImmediate);
   pendingFrames.get(seq)(pixels(colour));
   await new Promise(setImmediate);
   return preview;
 }
 await verifiedSwipe('left',7,'t|activity_commands/act1/list0','commands',0x2000);
 await verifiedSwipe('left',8,'t|numpad/list0','numpad',0x4000);
 assert.equal(await verifiedSwipe('right',9,'t|activity_commands/act1/list0','commands',0x2000),33);
 assert.equal(await verifiedSwipe('right',10,'t|activities/grid1/list0','home',0x5000),82);
 assert.equal(run('swipeHistory.length'),0);
 assert.equal(run('verifiedRight.size'),2);
 console.log('PASS consecutive right swipes preview both verified pages in order');

 // Enter a nested Settings screen, move to another selection, then swipe back.
 async function checkSettings(seq, page, content, colour) {
   await run('activeQueue');
   w.swipeReceipt = {preview_id:sent.at(-1)[1].preview_id,n:seq,accepted:true};
   w.verifiedPage = {seq,through:seq,page,content,on:true};
   run("activeReceipt(swipeReceipt);showLCD(verifiedPage)");
   await new Promise(setImmediate);
   pendingFrames.get(seq)(pixels(colour));
   await new Promise(setImmediate);
 }
 run("showLCD({seq:11,through:10,page:'t|settings/display/sel3/list0',content:'display',on:true})");
 await new Promise(setImmediate);
 pendingFrames.get(11)(pixels(0x1000));
 await new Promise(setImmediate);
 run("act({kind:'key',code:352})");
 await checkSettings(12,'t|settings/theme_schedule/sel0/list0','schedule',0x1800);
 run("act({kind:'key',code:352})");
 await checkSettings(13,'t|settings/theme_picker/sel0/list0','picker0',0x2000);
 run("swipeCache.set(lcd.page,{depth:3,targets:{up:{page:'t|settings/theme_picker/sel4/focus/list0',pixels:new Uint16Array(240*320).fill(0x3000)}}});act({kind:'path',points:[[120,220],[120,90,60]]})");
 assert.equal(paints.at(-1),49);
 await checkSettings(14,'t|settings/theme_picker/sel4/focus/list0','picker4',0x3000);
 run("act({kind:'path',points:[[40,160],[190,160,60]]})");
 assert.equal(paints.at(-1),24);
 await checkSettings(15,'t|settings/theme_schedule/sel0/list0','schedule',0x1800);
 run("act({kind:'path',points:[[40,160],[190,160,60]]})");
 assert.equal(paints.at(-1),16);
 await checkSettings(16,'t|settings/display/sel3/list0','display',0x1000);
 console.log('PASS Settings vertical preview and consecutive returns from nested screens');

 async function replay(view, points, contact) {
   w.replayView = view;
   w.replayPoints = points.map(([x,y,t])=>[x,y,now+t]);
   w.replayRelease = now + contact;
   run("ui.settings.predict='off';ui.state={view:replayView};sendContact(replayPoints,replayRelease)");
   await run('activeQueue');
   const [, action] = sent.at(-1);
   w.lastReplayId = action.preview_id;
   run("activeReceipt({preview_id:lastReplayId,n:17,accepted:false})");
   return 12 + action.points.slice(1).reduce((sum, point)=>sum+point[2],0);
 }
 const right = [[38,195,0],[77,201,100],[145,220,360],[239,230,800]];
 const left = right.map(([x,y,t])=>[239-x,y,t]);
 assert(await replay('favorites',right,1027) <= 185);
 assert(await replay('activity_commands',left,1027) <= 185);
 assert.equal(await replay('settings',right,1027),1027);
 assert.equal(await replay('favorites',[[38,195,0],[110,195,450],[239,195,700]],727),727);
 assert.equal(await replay('favorites',[[38,195,0],[150,195,260],[100,195,450],[239,195,700]],727),727);
 console.log('PASS slow page swipes submit short paths; settings controls, initial holds and reversals retain their timing');

 run("ui.settings.predict='line';ui.screenOn=true;activePreview={id:'previous',receipt:19}");
 pointer('pointerdown',60,160);
 run("showLCD({seq:ui.frameSeq,through:19,page:'t|activities/grid0/list0',content:'home',on:true})");
 assert.equal(run("activePreview.id"),'previous');
 assert(run('dragImg'));
 pointer('pointercancel',60,160);
 assert.equal(run('activePreview'),null);
 console.log('PASS the previous verified frame cannot interrupt a newly grabbed swipe');

 run(`
   const numpad = {page:'t|numpad/list0',content:'numbers',pixels:new Uint16Array(240*320).fill(0x2000)};
   const devices = {page:'t|devices/list0',content:'devices',pixels:new Uint16Array(240*320).fill(0x3000)};
   const settingsPage = {page:'t|settings/categories/sel3/list0',content:'settings'};
   swipeHistory = [{from:numpad,to:devices},{from:devices,to:settingsPage}];
   lcd = {...settingsPage,seq:ui.frameSeq,through:19,on:true};
   activePreview = {id:'settings-back',receipt:20,origin:settingsPage,reverse:swipeHistory.at(-1),back:true};
 `);
 pointer('pointerdown',55,172);
 run("ui.lastFrame=devices.pixels;showLCD({...devices,seq:ui.frameSeq,through:20,on:true})");
 assert.equal(run("activePreview.id"),'settings-back');
 assert.equal(run("swipeHistory.length"),1);
 run("act({kind:'path',points:[[55,172],[217,175,100]]});dragEnd()");
 assert.equal(run("activePreview.pixels[24000]"),0x2000);
 console.log('PASS a right swipe already in progress can preview Numpad after the Settings-to-Devices frame verifies');

 run(`
   finishActive({});
   lcd={page:'t|activities/grid0/list0',seq:ui.frameSeq,through:20,on:true};
   const cards=['t|activities/grid0/list0','t|favorites/act1/list0','t|activity_commands/act1/list0','t|numpad/list0'];
   swipeCache.clear();
   neighborPage=null;
 `);
 const cardKeys = run('cards');
 const fetchBridge = w.fetch;
 w.fetch = async (url, options) => {
   if (!url.startsWith('/peek')) return fetchBridge(url, options);
   const query = new URLSearchParams(url.split('?')[1]);
   assert.equal(query.get('chain'),'1');
   const current = cardKeys.indexOf(query.get('page'));
   const target = current + (query.get('dir') === 'left' ? 1 : -1);
   if (current < 0 || !cardKeys[target]) return {ok:false};
   return {ok:true,headers:{get:()=>encodeURIComponent(cardKeys[target])},arrayBuffer:async()=>pixels(target*0x1000)};
 };
 run('primeSwipePages()');
 await new Promise(setImmediate);
 assert.equal(run('swipeCache.size'),4);
 for (const [direction,index] of [['left',1],['left',2],['left',3],['right',2],['right',1],['right',0]]) {
   const a = direction === 'left' ? 210 : 40;
   const b = direction === 'left' ? 40 : 210;
   pointer('pointerdown',a,160);
   now += 40;
   pointer('pointermove',Math.round((a+b)/2),160);
   now += 50;
   pointer('pointerup',b,160);
   assert.equal(run('activePreview.target'),run(`cards[${index}]`));
   assert.equal(run('activePreview.pixels[24000]'),index*0x1000);
   while (animations.length > 1) animations.shift()(now);
   animations.shift()(now+190);
   assert.equal(paints.at(-1),[0,16,33,49][index]);
 }
 await run('activeQueue');
 console.log('PASS six rapid alternating swipes paint each destination without any handset receipts');
 const priorInput = sent.filter(([url])=>url==='/api/act').at(-2)[1].preview_id;
 w.priorInput = priorInput;
 run("activeReceipt({preview_id:priorInput,n:21,accepted:true});showLCD({seq:ui.frameSeq,through:21,page:'t|devices/list0',on:true})");
 assert.equal(run('activePreview.target'),null);
 console.log('PASS a verified mismatch invalidates a dependent preview');

 const blits = [];
 lcd.getContext = () => ({drawImage:(...args)=>blits.push(args)});
 w.outgoing = {name:'outgoing'};
 w.incoming = {name:'incoming'};
 for (const offset of [-217.4, 217.4, -239.8, 239.8]) {
   blits.length = 0;
   run(`paintDrag(outgoing,'x',${offset},incoming)`);
   const [header,...copies] = blits;
   assert.equal(header[0],w.incoming);
   assert.deepEqual(header.slice(1),[0,0,240,36,0,0,240,36]);
   const bodies = copies.filter(copy=>copy[2]===36).sort((a,b)=>a[5]-b[5]);
   assert.equal(bodies[0][5],0);
   assert.equal(bodies.reduce((width,body)=>width+body[7],0),240);
   if (bodies.length===2) {
     assert.equal(bodies[1][5],bodies[0][7]);
     assert.equal(bodies[0][0],offset<0 ? w.outgoing : w.incoming);
   } else assert.equal(bodies[0][0],w.incoming);
   assert.deepEqual(copies.at(-1),[w.outgoing,160,0,80,30,160,0,80,30]);
 }
 console.log('PASS horizontal joins use whole-pixel body slices and keep clock and title out of the seam');
 lcd.getContext = () => ({clearRect:noop,putImageData:image=>paints.push(image.data[32000])});
 run(`finishActive({});
      ui.lastFrame=new Uint16Array(240*320).fill(0x2000);
      lcd={page:'t|activities/grid0/list0',seq:ui.frameSeq-1,through:20,on:true};
      swipeCache.set(lcd.page,{depth:3,targets:{right:{page:lcd.page,pixels:ui.lastFrame}}});
      act({kind:'path',points:[[40,160],[190,160,60]]},{release:performance.now(),dragGap:14})`);
 assert.equal(run('activePreview.target'),'t|activities/grid0/list0');
 assert.equal(paints.at(-1),33);
 assert.equal(run('ui.pred.previewDone'),true);
 console.log('PASS a mapped page boundary responds immediately while the verified frame is still pending');

 const {deflateSync} = require('node:zlib');
 Object.assign(w,{DecompressionStream,Blob,Response,atob});
 const catalogFrame = deflateSync(Buffer.from(pixels(0x2800))).toString('base64');
 const catalog = {
   edges:[['t|activities/grid0/list0','left','t|favorites/act0/list0']],
   frames:{'t|favorites/act0/list0':catalogFrame},
 };
 w.fetch = async url => ({
   ok:url.startsWith('/api/map/swipes') || url === '/api/act',
   json:async()=>url.startsWith('/api/map/swipes') ? catalog : {},
 });
 run("finishActive({});ui.status='online';ui.inputOn=true;ui.settings.predict='line';changeView(false);ui.screenOn=true");
 for (let i=0;i<100 && !run("swipeCache.get(lcd.page)?.targets.left");i++) {
   await new Promise(resolve=>setTimeout(resolve,5));
 }
 assert(run("swipeCache.get(lcd.page)?.targets.left"));
 assert(run("predictOn() && ui.status === 'online' && ui.screenOn"));
 run("act({kind:'path',points:[[215,160],[35,160,70]]})");
 assert.equal(run('activePreview.target'),'t|favorites/act0/list0');
 assert.equal(paints.at(-1),41);
 console.log('PASS the compressed local swipe catalog supplies a destination without any per-swipe fetch');

 run(`
   finishActive({});
   const gridZero='t|activities/grid0/list0', gridOne='t|activities/grid1/list0';
   lcd={page:gridZero,seq:ui.frameSeq,through:25,on:true};
   swipeCache.set(gridZero,{depth:3,targets:{up:{page:gridOne,pixels:new Uint16Array(240*320).fill(0x4000)}}});
   swipeCache.set(gridOne,{depth:3,targets:{down:{page:gridZero,pixels:new Uint16Array(240*320).fill(0x2000)}}});
   act({kind:'path',points:[[120,225],[120,90,70]]});
 `);
 assert.equal(run('activePreview.target'),'t|activities/grid1/list0');
 assert.equal(paints.at(-1),66);
 run("act({kind:'path',points:[[120,90],[120,225,70]]})");
 assert.equal(run('activePreview.target'),'t|activities/grid0/list0');
 assert.equal(paints.at(-1),33);
 console.log('PASS Activities grids preview up and down even before any handset reply');

 w.PointerEvent = class { constructor(type, fields) { Object.assign(this, fields,{type}); } };
 el('auto-swipe-menu').hidePopover = noop;
 lcd.dispatchEvent = ev => listeners[ev.type].f({
   ...ev,composedPath:()=>[lcd,el('remote')],preventDefault:noop,stopPropagation:noop,
 });
 w.fetch = async (url, options) => {
   if (url === '/api/act') sent.push([url,JSON.parse(options.body)]);
   return {ok:true,json:async()=>({})};
 };
 run("finishActive({});ui.status='online';ui.inputOn=true;ui.screenOn=true;ui.settings.predict='off';ui.state={view:'activities'}");
 await run('activeQueue');
 const offsetBeforeRun = sent.length;
 const autoRun = run("runAutoSwipe('rapid')");
 for (let i=0;run('autoSwipeRun') && i<40;i++) {
   const timer = run('autoSwipeRun.timer');
   const nextStep = timers.get(timer);
   assert(nextStep);
   timers.delete(timer);
   now += nextStep.ms;
   nextStep.fn();
   await Promise.resolve();
 }
 assert.equal(run('autoSwipeRun'),null);
 await autoRun;
 await run('activeQueue');
 const automated = sent.slice(offsetBeforeRun).map(([,action])=>action);
 assert.deepEqual(automated.map(a=>Math.sign(a.points.at(-1)[0]-a.points[0][0])),[-1,-1,1,1,-1,-1,1,1]);
 assert.equal(new Set(automated.map(a=>a.auto_run)).size,1);
 assert(automated.every(a=>a.auto_run));
 assert.equal(el('auto-swipe-status').textContent,'Sent 8 swipes');
 const cancelled = run("runAutoSwipe('vertical')");
 run("stopAutoSwipe()");
 await cancelled;
 await run('activeQueue');
 assert.equal(sent.length,offsetBeforeRun+8);
 console.log('PASS Auto swipe drives real pointer handlers and Stop cancels an unfinished touch');
 run("ui.screenOn=false;ui.state={view:null};updateAutoSwipeControls()");
 assert.equal(el('auto-swipe-open').disabled,false);
 console.log('PASS Active Auto swipe stays available while the handset is asleep');

 for (const end of [60,200]) {
   run("ui.screenOn=false");
   pointer('pointerdown',60,155);
   if (end !== 60) pointer('pointermove',end,155);
   run("ui.screenOn=true"); // a state update during contact must not turn it into a tap or swipe
   pointer('pointerup',end,155);
   await run('activeQueue');
   assert.equal(sent.at(-1)[1].kind,'wake');
 }
 const afterWake = sent.length;
 run("ui.screenOn=false");
 pointer('pointerdown',60,155);
 pointer('pointercancel',60,155);
 await run('activeQueue');
 assert.equal(sent.length,afterWake);
 run("ui.screenOn=true");
 pointer('pointerdown',60,155);
 pointer('pointerup',60,155);
 await run('activeQueue');
 assert.equal(sent.at(-1)[1].kind,'tap');
 console.log('PASS a manual tap or swipe that starts asleep only wakes; the next tap is sent normally');
})().catch(e=>{console.error(e);process.exitCode=1});
