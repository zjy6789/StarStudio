const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');

function load(file,env) {
  const context={module:{exports:{}},...env};
  vm.runInNewContext(fs.readFileSync('plugin/'+file,'utf8'),context);
  return context.module.exports;
}
const rect={width:6000,height:4000,left:0,top:0};
const original={width:6000,height:4000,sky:rect,land:rect};
const defaults={scale:100,landScale:100,x:0,y:0,landX:0,landY:0,extra:0,fit:true,expand:true};
const {plan}=load('framing.js',{require:()=>({})});

test('expands above rather than cropping the original sky or resizing the land twice',()=>{
  const p=plan(original,{...defaults,extra:25});
  assert.equal(p.width,6000);assert.equal(p.height,5000);assert.equal(p.sky.y,1000);
  assert.equal(p.land.y,1000);assert.equal(p.land.scale,100);
  const q=plan({...original,sky:{...rect,left:-1000,width:8300,top:-640}},defaults);
  assert.equal(q.width,8300);assert.equal(q.height,4640);assert.equal(q.sky.x,0);assert.equal(q.sky.y,0);
  assert.equal(q.land.x,0);assert.equal(q.cropped,false);
});
test('aspect ratio can either preserve all source bounds or crop deliberately',()=>{
  const a=plan(original,{...defaults,ratio:[4,5]}),b=plan(original,{...defaults,ratio:[4,5],expand:false});
  assert.equal(a.width,6000);assert.equal(a.height,7500);assert.equal(a.cropped,false);
  assert.equal(b.width,3200);assert.equal(b.height,4000);assert.equal(b.cropped,true);
  const c=plan(original,{...defaults,fit:false,landScale:120,landY:10,landX:-10});
  assert.deepEqual([c.land.scale,c.land.x,c.land.y],[120,-1200,-400]);
  assert.throws(()=>plan(original,{...defaults,scale:3000}),/尺寸/);
});

function panel(){
  const items=new Map(),timers=new Map();
  let uid=0,busy=false;
  function element() {
    const events={},classes=new Set();
    return {events,children:[],classList:{contains:key=>classes.has(key),toggle(key,on){on?classes.add(key):classes.delete(key);}},
      setAttribute(){},appendChild(c){this.children.push(c);},addEventListener(name,cb){events[name]=cb;}};
  }
  for(const match of fs.readFileSync('plugin/index.html','utf8').matchAll(/id="(frame[^"]+)"/g)) items.set(match[1],element());
  const get=id=>items.get(id),emit=(id,type='click')=>get(id).events[type]();
  const doc={id:4,layers:[{id:8,name:'地景 · 5帧独立堆栈'},{id:6,name:'天空 · 3帧对齐堆栈'}]};
  const values={},renders=[],h={doc,get,emit,renders,timers,owned:true,canceled:0};
  const frame={layers:d=>d.layers,owned:()=>h.owned,create:async(d,sky,land)=>{
    assert.equal(d,doc);assert.equal(sky,6);assert.equal(land,8);return {tabID:9,original};},
    discard:async()=>{h.canceled++;},render:async(p,o)=>{renders.push(o);await h.gate;return plan(p.original,o);}};
  const ui=load('frame-panel.js',{document:{getElementById:get,createElement:element},require:()=>frame,
    setTimeout(cb){timers.set(++uid,cb);return uid;},clearTimeout(id){timers.delete(id);}});
  h.tick=async()=>{const callbacks=[...timers.values()];timers.clear();for(const cb of callbacks)await cb();};
  h.ui=ui.setup({run:async fn=>{busy=true;try{await fn();}finally{busy=false;h.ui.updateActions();}},
    choose:(key,choices,id)=>{values[key]=id;},value:id=>values[id],workingDocument:()=>doc,
    isPreview:()=>false,isVisible:()=>true,refresh(){},isBusy:()=>busy,status:m=>{h.status=m;}});
  h.ui.updateLayers(doc);h.ui.updateActions();emit('frameReset');
  return h;
}
test('latest slider wins while rendering. Keep flushes parameters and removes preview overrides',async()=>{
  const h=panel();assert.equal(h.get('framePreview').disabled,false);
  await h.emit('framePreview');
  assert.equal(h.ui.previewDocumentID(),9);assert.equal(h.renders.length,1);
  const scale=h.get('frameControls').children[0].children[1];
  for(const n of [110,120,130]){scale.value=n;scale.events.input();}
  assert.equal(h.timers.size,1);
  let resume;h.gate=new Promise(done=>resume=done);
  const inFlight=h.tick();
  scale.value=140;scale.events.input();await h.tick();
  assert.equal(h.renders.length,2);
  resume();await inFlight;await h.tick();
  assert.equal(h.renders.at(-1).scale,140);
  h.get('frameSolo').checked=true;h.emit('frameSolo','change');
  await h.emit('frameKeep');
  const last=h.renders.at(-1);
  assert.equal(last.ghost,false);assert.equal(last.solo,false);assert.equal(last.finish,true);
  assert.equal(h.ui.previewDocumentID(),null);assert.equal(h.canceled,0);assert.equal(h.timers.size,0);
});
test('edited manual copy is detached and never discarded by the timer',async()=>{
  const h=panel();await h.emit('framePreview');h.owned=false;
  assert.ok(h.ui.checkPreview());assert.equal(h.ui.previewDocumentID(),null);
  assert.equal(h.canceled,0);assert.match(h.status,/停止更新/);
});
test('invalid values fail before a document is created. Cancel clears pending render',async()=>{
  const h=panel();const n=h.get('frameControls').children[0].children[2];
  n.value=0;await assert.rejects(h.emit('framePreview'),/范围/);assert.equal(h.renders.length,0);
  h.emit('frameReset');await h.emit('framePreview');h.emit('frameReset');await h.emit('frameCancel');
  assert.equal(h.canceled,1);assert.equal(h.timers.size,0);assert.equal(h.ui.previewDocumentID(),null);
});
