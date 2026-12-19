const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const test=require('node:test');

function tickFor(id,value) {
  const [,name,key]=id.split('_');
  const p=require('../plugin/star-parameters.json').tools[name].parameters[key];
  return Math.round((value-p.min)/p.step);
}

test('initialization and reset restore valid, neutral star-processing defaults',()=>{
  const elements=new Map();
  function element() {
    return {value:'',checked:false,disabled:false,children:[],listeners:{},
      classList:{toggle(){},contains(){return false;}},setAttribute(){},
      appendChild(child){this.children.push(child);if(child.id)elements.set(child.id,child);},
      addEventListener(name,action){this.listeners[name]=action;},
      set innerHTML(html){
        for(const match of html.matchAll(/<[^>]+id="([^"]+)"[^>]*>/g)) {
          const child=element();
          child.value=match[0].match(/value="([^"]+)"/)?.[1]??'';
          elements.set(match[1],child);
        }
      }};
  }
  const document={createElement:element,getElementById(id){
    if(!elements.has(id))elements.set(id,element());return elements.get(id);
  }};
  const context={document,require:path=>path.endsWith('.json')?require('../plugin/star-parameters.json'):{app:{documents:[]}},module:{exports:{}},
    btoa:s=>Buffer.from(s).toString('base64'),clearTimeout(){},setTimeout(){throw Error('No source selected');}};
  vm.runInNewContext(fs.readFileSync('plugin/star-processing.js','utf8'),context);
  context.module.exports.setup({value:()=>null,currentPage:()=>'process'});
  const defaults={curve:{exposure:0,shadows:.25,midtones:.5,highlights:.75},
    coma:{strength:.5,sigma:2,radius:8,roundness:.9},
    reduction:{strength:.35,dim:.6,bright:.75,radius:1,threshold:.01,protect:.8},
    glow:{selection:.78,strength:1,radius:12,color:1,lower:.2,upper:1,softness:.1,spread:.35},
    color:{saturation:1,protect:.85}};
  function check() {
    assert.equal(elements.get('process_glow_adaptive').checked,true);
    for(const [name,params] of Object.entries(defaults)) {
      assert.equal(elements.get(name+'Enabled').checked,false);
      for(const [key,expected] of Object.entries(params))for(const suffix of ['', '_range'])
        assert.equal(Number(elements.get('process_'+name+'_'+key+suffix).value),
          suffix?tickFor('process_'+name+'_'+key,expected):expected,name+'.'+key+suffix);
    }
  }
  check();
  for(const [id,node] of elements)if(id.startsWith('process_'))node.value=999;
  elements.get('glowEnabled').checked=true;
  elements.get('processReset').listeners.click();check();
});

function deferred() {
  let resolve;
  const promise=new Promise(done=>{resolve=done;});
  return {promise,resolve};
}

function processingHarness(setupOverrides={}) {
  const elements=new Map(),timers=new Map(),calls={uploads:[],jobs:[],native:[],deleted:[],unsafeDeletes:[],outputs:[],status:[]};
  const values={processSource:null,processBackground:null,processBlend:'screen'};
  const jobs=new Map(),images=new Set();
  let timerID=0,imageID=0,busy=false,ui;
  function connect(node) {node.connected=true;for(const child of node.children)connect(child);}
  function element() {
    const classes=new Set();
    return {value:'',checked:false,disabled:false,listeners:{},children:[],connected:false,
      set id(id){this._id=id;elements.set(id,this);},get id(){return this._id;},
      classList:{toggle(name,enabled){if(enabled===undefined)enabled=!classes.has(name);enabled?classes.add(name):classes.delete(name);},contains:name=>classes.has(name)},
      setAttribute(){},appendChild(child){this.children.push(child);if(this.connected)connect(child);},
      addEventListener(name,action){this.listeners[name]=action;},
      set innerHTML(html){for(const match of html.matchAll(/<[^>]+id="([^"]+)"[^>]*>/g)){const child=element();child.id=match[1];child.type=match[0].match(/\btype="([^"]+)"/)?.[1];child.value=match[0].match(/value="([^"]+)"/)?.[1]??'';this.appendChild(child);}}};
  }
  for(const match of fs.readFileSync('plugin/index.html','utf8').matchAll(/id="([^"]+)"/g)) {const node=element();node.id=match[1];connect(node);}
  const document={createElement:element,getElementById:id=>elements.get(id)?.connected?elements.get(id):null};
  const doc={id:7,width:6000,height:4000,bitsPerChannel:'sixteen',mode:'rgb',activeHistoryState:{id:1}};
  function outputLayer() {
    const output={id:100+calls.outputs.length,allLocked:false,duplicate:async()=>outputLayer(),move(layer,placement){this.placedBefore=layer.id;this.placement=placement;}};
    calls.outputs.push(output);doc.activeHistoryState.id++;return output;
  }
  const layers=new Map([11,12,13].map(id=>[id,{id,name:'Layer '+id,duplicate:async()=>outputLayer()}]));
  const host={constants:{BitsPerChannelType:{EIGHT:'eight',SIXTEEN:'sixteen'},DocumentMode:{RGB:'rgb'},ElementPlacement:{PLACEBEFORE:'before'}},
    skyVisibility:()=>'',ownsStarPreview:(state,preview)=>state.docID===preview.id && !preview.edited,
    app:{documents:[doc]},core:{executeAsModal:async action=>action({})},
    upload:async(source,layer)=>{
      const meta={id:'input'+(++imageID),width:source.width,height:source.height,components:4,size:16,colorSpace:'RGB',profile:'Display P3',docID:source.id,layerID:layer.id,name:layer.name};
      calls.uploads.push(meta);images.add(meta.id);return meta;
    },
    canvasStarPreview:async(state,result,meta,backdrop,blend,api,report,isCurrent)=>{
      assert.equal(isCurrent(),true);
      if(result){assert.equal(result.width,doc.width);assert.equal(result.height,doc.height);assert.equal(result.components,4);assert.equal(images.has(result.image),true);}
      calls.native.push({result,meta:{...meta},background:backdrop?.layer.id??null,blend});
      if(!state){const preview={id:90,closeWithoutSaving:async()=>{host.app.documents=host.app.documents.filter(d=>d.id!==90);}};host.app.documents.push(preview);state={docID:preview.id,sourceDocID:doc.id};}
      return state;
    },
    transaction:async(source,name,action)=>action({}),write:async(source,key,meta)=>{assert.equal(images.has(key),true);return outputLayer();},
    starEncoding(source,layer){return source.bitsPerChannel==='thirtytwo'?'signed':layer.blendMode==='linearLight'?'gray':'black';},
    setStarBlendMode(layer,blend){layer.blendMode=blend;}};
  host.applyStarResult=async({doc,source,background,blend,result,meta,previous})=>{
    const layer=result?await host.write(doc,result.image,meta):await source.duplicate(doc);
    layer.name=source.name+'_processed';layer.visible=true;host.setStarBlendMode(layer,blend);
    if(background)layer.move(background,host.constants.ElementPlacement.PLACEBEFORE);
    calls.applied??=[];calls.applied.push({source:source.id,background:background?.id,previous});
    return {layer,root:layer};
  };
  const harness={elements,timers,calls,values,jobs,images,doc,host,layers,api,cancelDelayed:false,createGate:null,pollGate:null};
  async function api(path,body,binary,method='GET') {
    calls.api??=[];calls.api.push({path,method:body!==undefined?'POST':method});
    if(path==='/images' || path==='/star-sources') {const id='input'+(++imageID);images.add(id);return {id};}
    if(path==='/jobs') {
      const id='job'+(calls.jobs.length+1),entry={id,state:'running',progress:.25,request:body};
      calls.jobs.push(entry);jobs.set(id,entry);
      const gate=harness.createGate;harness.createGate=null;if(gate)await gate.promise;
      return {id,waitForPreview:!!harness.waitForPreview,deferFull:harness.deferFull && body.deferFull};
    }
    if(path.endsWith('/finish')) return {ok:true};
    if(path.startsWith('/jobs/') && path.endsWith('/region')) {
      assert.equal(binary,true);
      if(harness.regionGate) await harness.regionGate.promise;
      if(harness.regionExpired) throw Error('Region expired');
      return new Uint16Array(16*8*4).buffer;
    }
    if(path.startsWith('/jobs/')) {
      const entry=jobs.get(path.slice(6).split('?')[0]);assert.ok(entry,path);
      if(method==='DELETE'){entry.cancel=true;if(!harness.cancelDelayed && !['done','error'].includes(entry.state))entry.state='canceled';return entry;}
      const gate=harness.pollGate;harness.pollGate=null;if(gate)await gate.promise;
      return {state:entry.state,progress:entry.progress,result:entry.result,error:entry.error,region:entry.region,
        cataloging:entry.cataloging,message:entry.message};
    }
    if((path.startsWith('/images/') || path.startsWith('/star-sources/')) && method==='DELETE') {
      const key=path.split('/')[2];
      if(calls.jobs.some(j=>j.request.image===key && ['running','queued'].includes(j.state)))calls.unsafeDeletes.push(key);
      images.delete(key);calls.deleted.push(key);return {ok:true};
    }
    throw new Error('Unexpected API '+method+' '+path);
  }
  const selectedLayer=id=>{const layer=layers.get(values[id]);if(!layer)throw new Error('No selected layer');return {doc,layer};};
  const context={document,require:path=>path.endsWith('.json')?require('../plugin/star-parameters.json'):host,module:{exports:{}},btoa:s=>Buffer.from(s).toString('base64'),
    Date:{now:()=>harness.now??0},
    setTimeout(action,delay){const id=++timerID;timers.set(id,{action,delay});return id;},clearTimeout:id=>timers.delete(id)};
  vm.runInNewContext(fs.readFileSync('plugin/star-processing.js','utf8'),context);
  const options={api,status:(message,error)=>{
      calls.status.push({message,error});const label=elements.get('status');
      label.textContent=message;label.className=error?'error':'';
    },report(){},selectedLayer,
    useActive:id=>{values[id]=11;},value:id=>values[id],refresh(){},currentPage:()=>'process',ensureService:async()=>{},isBusy:()=>busy,
    job:async request=>{const {id}=await api('/jobs',request);harness.finish(id);return jobs.get(id).result;},
    run:async (action,applyStars)=>{
      busy=true;for(const el of elements.values())el.disabled=true;
      try{const snapshot=await ui.pause(applyStars);await options.ensureService();await action(snapshot);}finally{busy=false;for(const el of elements.values())el.disabled=false;ui.updateActions();ui.resume();}
    },...setupOverrides};
  ui=context.module.exports.setup(options);harness.ui=ui;
  harness.emit=(id,event,value)=>{
    if(value!==undefined) {
      if(id in values)values[id]=value;
      else document.getElementById(id).value=id.endsWith('_range')?tickFor(id,value):value;
    }
    return document.getElementById(id).listeners[event]?.();
  };
  harness.flush=async()=>{await new Promise(setImmediate);};
  harness.tick=async delay=>{
    for(const [id,timer] of [...timers])if(timer.delay===delay){timers.delete(id);timer.action();}
    await harness.flush();
  };
  harness.finish=(id,state='done')=>{
    const entry=jobs.get(id);entry.state=state;
    if(state==='done'){entry.result={image:'result'+id,curve:[0,.5,1],reconstructedStars:0};images.add(entry.result.image);
      if(entry.request.splitGlow)entry.result.glowImage='halo'+id;}
  };
  harness.start=(id=11)=>{harness.emit('processSource','change',id);harness.emit('processStart','click');};
  harness.enableGlow=async()=>{
    harness.start();elements.get('glowEnabled').checked=true;harness.emit('glowEnabled','change');await harness.tick(180);
  };
  return harness;
}

test('Spectrum thumb steps preserve min, max, negative and fractional parameter values',()=>{
  const h=processingHarness();
  for(const [tool,spec] of Object.entries(require('../plugin/star-parameters.json').tools)) {
    for(const [key,p] of Object.entries(spec.parameters)) {
      if(key==='adaptive')continue;
      const id='process_'+tool+'_'+key,slider=h.elements.get(id+'_range');
      for(const value of [p.min,p.max,p.default]) {
        slider.value=tickFor(id,value);slider.listeners.input();
        assert.equal(Number(h.elements.get(id).value),value,id);
      }
    }
  }
  const color=h.elements.get('process_glow_color_range');
  color.value=150;color.listeners.change();
  assert.equal(Number(h.elements.get('process_glow_color').value),1.5);
});

test('photo recipes keep exact effect values and output choices but leave previews unconfirmed',async()=>{
  const h=processingHarness();
  h.emit('processNatural','click');
  h.emit('process_reduction_strength','blur','0.3275');
  h.emit('process_reduction_dim','change','0.67');
  h.elements.get('processSplitGlow').checked=true;
  h.elements.get('process_glow_adaptive').checked=false;
  h.emit('process_glow_adaptive','change');
  h.emit('process_glow_radius','change','25');
  const recipe=h.ui.photoSettings();
  h.ui.changePhoto();
  assert.equal(h.elements.get('reductionEnabled').checked,false);
  assert.equal(h.elements.get('processSplitGlow').checked,false);
  assert.equal(h.elements.get('process_glow_adaptive').checked,true);
  h.emit('processSoft','click');
  h.elements.get('processOriginal').checked=true;
  h.elements.get('processSelection').checked=true;
  h.ui.changePhoto(recipe);await h.tick(180);
  assert.deepEqual(h.ui.photoSettings(),recipe);
  assert.equal(h.elements.get('process_reduction_strength').value,'0.3275');
  assert.equal(h.elements.get('process_reduction_dim').value,'0.67');
  assert.equal(h.elements.get('process_glow_radius').value,'25');
  assert.equal(h.elements.get('rowGlow_selection').classList.contains('collapsed'),true);
  for(const id of ['glowEnabled','processSelection','processOriginal'])assert.equal(h.elements.get(id).checked,false,id);
  assert.match(h.elements.get('processSettingsHint').textContent,/缩星 0.3275/);
  assert.equal(h.calls.native.length,0);assert.equal(h.calls.uploads.length,0);
  h.emit('process_reduction_strength_range','change');
  h.start();await h.tick(180);
  assert.equal(h.calls.jobs[0].request.settings.reduction.strength,.3275);
});

test('changing photos cancels old pixels even on another page but preserves an edited tab',async()=>{
  for(const edited of [false,true]){
    let page='process';
    const h=processingHarness({currentPage:()=>page});
    h.cancelDelayed=true;await h.enableGlow();
    const tab=h.host.app.documents.find(d=>d.id===90);
    tab.edited=edited;
    const recipe=h.ui.photoSettings();
    page='background';h.ui.pageChanged();
    h.host.app.activeDocument={id:91};
    h.host.app.documents.push(h.host.app.activeDocument);
    h.ui.changePhoto();await h.flush();
    assert.equal(h.ui.confirmedInputs(7),null);
    assert.equal(h.ui.previewDocumentID(),undefined);
    assert.equal(h.host.app.documents.includes(tab),edited);
    assert.equal(h.host.app.activeDocument.id,91);
    if(edited) assert.equal(h.ui.previewSourceFor(tab.id),7);
    assert.equal(h.jobs.get('job1').cancel,true);
    h.finish('job1');await h.tick(150);
    assert.deepEqual(h.calls.unsafeDeletes,[]);assert.equal(h.images.size,0);
    h.ui.changePhoto(recipe);
    page='process';h.ui.pageChanged();await h.tick(180);
    assert.equal(h.calls.jobs.length,1);
    assert.equal(h.elements.get('processExecute').disabled,true);
    assert.equal(h.elements.get('processStart').disabled,false);
    assert.equal(h.ui.confirmedInputs(7),null);
  }
});

test('disposing the old photo preview cannot take focus from the new project or discard a late edit',async()=>{
  for(const change of ['close','late edit','canceled','third photo']){
    const h=processingHarness();h.start();await h.flush();
    const app=h.host.app,tab=app.documents.find(d=>d.id===90),next={id:32},third={id:33};
    app.documents.push(next,third);app.activeDocument=next;
    const close=tab.closeWithoutSaving;
    tab.closeWithoutSaving=async()=>{
      await close();
      app.activeDocument=change==='third photo'?third:h.doc;
    };
    h.host.core.executeAsModal=async action=>{
      if(change==='late edit')tab.edited=true;
      await action({isCancelled:change==='canceled'});
    };
    h.ui.changePhoto();await h.flush();
    assert.equal(app.activeDocument,change==='third photo'?third:next,change);
    assert.equal(app.documents.includes(tab),change==='late edit'||change==='canceled',change);
    assert.equal(h.ui.previewDocumentID(),undefined);
    assert.equal(h.ui.confirmedInputs(7),null);
  }
});

test('a typed off-step value survives focus loss, preview, document switches and a split-layer apply',async()=>{
  let page='process';
  const h=processingHarness({currentPage:()=>page}),id='process_reduction_strength';
  h.layers.get(11).blendMode='linearLight';h.values.processBlend='linearLight';
  h.start();h.emit('processNatural','click');
  // PS 27.1 rounds a number input with step=.01 before the change handler sees it.
  assert.equal(h.elements.get(id).type,'text');
  h.emit(id,'blur','0.3275');h.emit(id,'change');h.emit(id+'_range','change');
  await h.tick(180);
  assert.equal(h.calls.jobs[0].request.settings.reduction.strength,.3275);
  h.finish('job1');await h.tick(150);
  page='stack';h.ui.pageChanged();await h.flush();
  h.doc.id=8;h.doc.activeHistoryState.id++;
  page='process';h.ui.pageChanged();
  h.elements.get('glowEnabled').checked=true;h.emit('glowEnabled','change');
  h.elements.get('processSplitGlow').checked=true;
  await h.emit('processExecute','click');
  assert.equal(h.calls.jobs.at(-1).request.splitGlow,true);
  assert.equal(h.calls.jobs.at(-1).request.settings.reduction.strength,.3275);
  assert.equal(h.elements.get(id).value,'0.3275');
  assert.equal(h.calls.applied.length,1);
});

test('blank or out-of-range edits keep the last exact star setting without a false zero or a new job',async()=>{
  const h=processingHarness();
  h.start();
  h.emit('processNatural','click');
  const id='process_reduction_strength';
  h.emit(id,'change','0.3275');
  await h.tick(180);
  assert.equal(h.calls.jobs[0].request.settings.reduction.strength,.3275);
  h.finish('job1');await h.tick(150);
  // Native range controls may quantize an exact number to their slider step.
  assert.equal(Number(h.elements.get(id+'_range').value),33);
  h.emit(id+'_range','change');
  assert.equal(Number(h.elements.get(id).value),.3275);
  for(const bad of ['', '  ', 'abc', '-0.5', '1.5', '0x1', '0.4.1']) {
    h.emit(id,'change',bad);
    assert.equal(Number(h.elements.get(id).value),.3275);
    assert.match(h.calls.status.at(-1).message,/缩星强度.*0.*1/);
    await h.tick(180);
    assert.equal(h.calls.jobs.length,1);
  }
  h.emit(id,'change','0');await h.tick(180);
  assert.equal(h.calls.jobs.at(-1).request.settings.reduction.strength,0);
});

test('invalid star edits restore the slider, active preset or reset value even before a source is chosen',()=>{
  const h=processingHarness(),id='process_glow_strength';
  for(const [edit,expected] of [[()=>h.emit(id+'_range','input',1.5),1.5],
      [()=>h.emit('processSoft','click'),.6],[()=>h.emit('processReset','click'),1]]) {
    edit();h.emit(id,'change','');
    assert.equal(Number(h.elements.get(id).value),expected);
    assert.equal(Number(h.elements.get(id+'_range').value),tickFor(id,expected));
  }
});

test('Apply while a number is temporarily blank keeps the valid value even before change fires',async()=>{
  const h=processingHarness();
  h.start();
  h.emit('processSoft','click');
  h.elements.get('process_glow_color').value='';
  await h.emit('processExecute','click');
  assert.equal(h.calls.jobs[0].request.settings.glow.color,1);
  assert.equal(h.calls.outputs.length,1);
});

test('isolated selection suppresses Apply and quick layers, then resumes the real star and background pair',async()=>{
  const h=processingHarness();
  h.values.processBackground=12;
  await h.enableGlow();h.finish('job1');await h.tick(150);
  const view=h.elements.get('processSelection');
  view.checked=true;h.emit('processSelection','change');await h.tick(180);
  assert.equal(h.elements.get('processExecute').disabled,true);
  assert.equal(h.calls.jobs[1].request.selectionOnly,true);
  assert.equal(h.calls.jobs[1].request.glowBasis,undefined);
  h.finish('job2');await h.tick(150);
  assert.equal(h.calls.native.at(-1).background,null);
  assert.equal(h.calls.native.at(-1).blend,'normal');
  await assert.rejects(h.emit('processExecute','click'),/筛选/);
  assert.equal(h.calls.outputs.length,0);
  h.emit('process_glow_strength_range','input',1.6);await h.tick(180);
  assert.equal(h.calls.jobs.length,2);
  view.checked=false;h.emit('processSelection','change');await h.tick(180);
  assert.equal(h.elements.get('processExecute').disabled,false);
  assert.equal(h.calls.jobs[2].request.selectionOnly,undefined);
  h.finish('job3');await h.tick(150);
  assert.equal(h.calls.native.at(-1).background,12);
  assert.equal(h.calls.native.at(-1).blend,'screen');
  assert.equal(h.calls.uploads.length,1);
  await h.emit('processExecute','click');
  assert.equal(h.calls.applied.length,1);
});

test('split glow is apply-only and never replaces the combined cached preview',async()=>{
  const h=processingHarness();
  await h.enableGlow();h.finish('job1');await h.tick(150);
  const combined=h.calls.jobs[0].result.image;
  h.elements.get('processSplitGlow').checked=true;
  assert.equal(h.calls.jobs.length,1);
  await h.emit('processExecute','click');await h.flush();
  assert.equal(h.calls.jobs.length,2);assert.equal(h.calls.jobs[1].request.splitGlow,true);
  assert.equal(h.calls.uploads.length,1);assert.equal(h.calls.applied.length,1);
  assert.deepEqual(h.calls.deleted,['resultjob2']);assert.ok(h.images.has(combined));
  assert.ok(h.calls.native.every(call=>!call.result?.glowImage));
  h.emit('processReset','click');assert.equal(h.elements.get('processSplitGlow').checked,false);
});

test('reconnecting to another worker forgets old image handles before preview or direct Apply',async()=>{
  for(const apply of [true,false]) {
    let session='first';
    const h=processingHarness({ensureService:async()=>h.ui.serviceSession(session)});
    await h.enableGlow();h.finish('job1');await h.tick(150);
    await h.ui.pause();h.ui.serviceSession(session);h.ui.resume();await h.tick(180);
    assert.equal(h.calls.uploads.length,1);assert.equal(h.calls.jobs.length,1);
    h.images.clear();session='next';
    if(apply) await h.emit('processExecute','click');
    else {
      await h.ui.pause();h.ui.serviceSession(session);h.ui.resume();await h.tick(180);
      h.finish('job2');await h.tick(150);
    }
    assert.equal(h.calls.uploads.length,2);assert.equal(h.calls.jobs.length,2);
    assert.equal(h.calls.jobs[1].request.image,h.calls.uploads[1].id);
    assert.deepEqual(h.calls.deleted,[]);
    if(apply) assert.equal(h.calls.applied.length,1);
    else assert.equal(h.calls.native.at(-1).result.image,'resultjob2');
  }
});

test('gray correction layers send their encoding and retain Linear Light in preview and output',async()=>{
  const h=processingHarness();h.layers.get(11).blendMode='linearLight';h.values.processBlend='linearLight';
  await h.enableGlow();
  assert.equal(h.calls.jobs[0].request.starEncoding,'gray');
  assert.equal(h.elements.get('processBlend').disabled,true);
  h.finish(h.calls.jobs[0].id);await h.tick(150);await h.flush();
  assert.equal(h.calls.native.at(-1).blend,'linearLight');
  await h.emit('processExecute','click');await h.flush();
  assert.equal(h.calls.outputs.at(-1).blendMode,'linearLight');
});

test('signed star input uses its dedicated upload and cleanup route in preview and direct apply',async()=>{
  for(const direct of [false,true]) {
    const h=processingHarness();
    h.doc.bitsPerChannel='thirtytwo';
    let input;
    h.host.upload=async(doc,layer,api)=>{const {id}=await api('/images',{width:1,height:1,components:4});input=id;return {id,size:32};};
    h.values.processSource=11;h.elements.get('glowEnabled').checked=true;
    if(direct) await h.emit('processExecute','click');
    else {h.emit('glowEnabled','change');h.emit('processStart','click');await h.tick(180);}
    assert.equal(h.calls.api[0].path,'/star-sources');
    if(!direct){h.finish(h.calls.jobs[0].id);await h.tick(150);await h.ui.pause();}
    h.values.processSource=null;h.ui.resume();await h.tick(180);await h.flush();
    assert.ok(h.calls.api.some(r=>r.path==='/star-sources/'+input&&r.method==='DELETE'));
  }
});

for(const first of ['tools','layers']) test('wait for confirmation and keep one source across tools, focus changes and comparison: '+first,async()=>{
  const h=processingHarness();
  h.host.app.activeDocument=h.doc;
  if(first==='tools')h.emit('processNatural','click');
  h.emit('processSource','change',11);h.emit('processBackground','change',12);
  if(first==='layers')h.emit('processNatural','click');
  h.ui.pageChanged();await h.tick(180);
  assert.equal(h.calls.native.length,0);assert.equal(h.calls.jobs.length,0);assert.equal(h.calls.uploads.length,0);
  h.emit('processStart','click');await h.tick(180);h.finish('job1');await h.tick(150);
  const id=h.ui.previewDocumentID(),before=h.calls.native.length;
  const snap={id:7,front:id,history:1};
  h.ui.sync({...snap,front:7},snap);h.ui.sync(snap,{...snap,front:7});await h.tick(180);
  assert.equal(h.calls.native.length,before);
  for(const [i,name] of ['glow','color'].entries()){
    h.elements.get(name+'Enabled').checked=true;h.emit(name+'Enabled','change');await h.tick(180);
    h.finish('job'+(i+2));await h.tick(150);
  }
  for(const on of [true,false,true,false]) {
    h.elements.get('processOriginal').checked=on;await h.emit('processOriginal','change');await h.flush();
    assert.equal(h.calls.native.at(-1).result?.image,on?undefined:'resultjob3');
    assert.equal(h.ui.previewDocumentID(),id);assert.equal(h.ui.previewSourceID(),7);
  }
  assert.equal(h.host.app.documents.length,2);
  assert.ok(h.calls.native.every(c=>c.meta.layerID===11 && c.background===12 && c.meta.docID===7));
  assert.equal(h.calls.jobs.length,3);assert.equal(h.calls.uploads.length,1);
});

test('confirming stars opens original native full-resolution preview without reading pixels or running the backend',async()=>{
  const h=processingHarness();h.start();await h.flush();
  assert.equal(h.calls.native.length,1);
  assert.equal(h.calls.native[0].result,null);
  assert.equal(h.calls.native[0].meta.width,6000);assert.equal(h.calls.native[0].meta.height,4000);assert.equal(h.calls.native[0].meta.size,16);
  assert.equal(h.ui.previewDocumentID(),90);assert.equal(h.calls.uploads.length,0);assert.equal(h.calls.jobs.length,0);
});

test('coalesced edits render full pixels; background and blend changes reuse the result; reset immediately shows original',async()=>{
  const h=processingHarness();h.start();h.elements.get('glowEnabled').checked=true;h.emit('glowEnabled','change');
  for(const strength of [1.1,1.2,1.3])h.emit('process_glow_strength_range','input',strength);
  await h.tick(180);
  assert.equal(h.calls.jobs.length,1);assert.equal(h.calls.uploads.length,1);
  const request=h.calls.jobs[0].request;assert.equal(request.preview,false);assert.equal(request.scale,1);assert.equal(request.settings.glow.strength,1.3);
  for(const id of ['processSource','processBackground','processBlend','process_glow_strength_range'])assert.equal(h.elements.get(id).disabled,false,id);
  h.finish('job1');await h.tick(150);
  assert.equal(h.calls.native.at(-1).result.image,'resultjob1');
  h.emit('processBackground','change',12);h.emit('processBlend','change','linearDodge');await h.flush();
  assert.equal(h.calls.native.at(-1).background,12);assert.equal(h.calls.native.at(-1).blend,'linearDodge');
  assert.equal(h.calls.jobs.length,1);assert.equal(h.calls.uploads.length,1);
  h.emit('processReset','click');await h.flush();assert.equal(h.calls.native.at(-1).result,null);
  await h.tick(180);assert.equal(h.images.size,0);assert.deepEqual(h.calls.unsafeDeletes,[]);
});

test('changing edits during processing cancels old work and retains its input until terminal; only latest settings render',async()=>{
  const h=processingHarness();h.cancelDelayed=true;await h.enableGlow();
  h.emit('process_glow_strength_range','input',1.5);h.emit('process_glow_strength_range','input',2);await h.tick(180);
  assert.equal(h.jobs.get('job1').cancel,true);assert.equal(h.calls.jobs.length,1);assert.equal(h.images.has('input1'),true);
  assert.equal(h.calls.deleted.includes('input1'),false);
  h.finish('job1','canceled');await h.tick(150);
  assert.equal(h.calls.jobs.length,2);assert.equal(h.calls.jobs[1].request.settings.glow.strength,2);assert.equal(h.calls.uploads.length,1);
  h.finish('job2');await h.tick(150);
  assert.equal(h.calls.native.at(-1).result.image,'resultjob2');assert.deepEqual(h.calls.unsafeDeletes,[]);
  assert.equal(h.calls.native.some(call=>call.result?.image==='resultjob1'),false);
});

test('a first star catalog survives same-source edits, then only the latest settings render',async()=>{
  const h=processingHarness();h.cancelDelayed=true;await h.enableGlow();
  const first=h.jobs.get('job1');first.cataloging=true;await h.tick(150);
  h.emit('process_glow_strength_range','input',1.5);
  h.elements.get('colorEnabled').checked=true;h.emit('colorEnabled','change');
  h.emit('process_glow_strength_range','input',2);
  await h.tick(180);await h.tick(150);
  assert.equal(first.cancel,undefined);assert.equal(h.calls.jobs.length,1);
  assert.match(h.elements.get('processPreviewHint').textContent,/识别星点/);
  first.cataloging=false;await h.tick(150);
  assert.equal(first.cancel,true);
  h.finish('job1','canceled');await h.tick(150);
  assert.equal(h.calls.jobs.length,2);assert.equal(h.calls.uploads.length,1);
  assert.equal(h.calls.jobs[1].request.settings.glow.strength,2);
  assert.equal(h.calls.jobs[1].request.settings.color.enabled,true);
  h.finish('job2');await h.tick(150);
  assert.equal(h.calls.native.at(-1).result.image,'resultjob2');
  assert.equal(h.calls.native.some(call=>call.result?.image==='resultjob1'),false);
});

test('detected tile counts keep advancing through slider edits and Apply, and clear on the final frame',async()=>{
  const h=processingHarness();await h.enableGlow();
  const first=h.jobs.get('job1');first.cataloging=true;first.message='正在识别星点 · 3/21 块';
  const hint=()=>h.elements.get('processPreviewHint').textContent;
  await h.tick(150);assert.match(hint(),/3\/21/);
  h.emit('process_glow_strength_range','input',1.75);
  first.message='正在识别星点 · 5/21 块';await h.tick(150);
  assert.match(hint(),/5\/21/);assert.match(h.calls.status.at(-1).message,/5\/21/);
  const applying=h.emit('processExecute','click');await h.flush();
  first.message='正在识别星点 · 8/21 块';await h.tick(150);
  assert.match(h.calls.status.at(-1).message,/8\/21/);
  first.cataloging=false;await h.tick(150);
  assert.doesNotMatch(h.calls.status.at(-1).message,/\/21/);
  await h.tick(150);await applying;
  assert.doesNotMatch(hint(),/识别星点|\/21/);
  assert.equal(h.calls.outputs.length,1);
});

test('Apply after a slider edit keeps the first catalog but never writes its outdated render',async()=>{
  const h=processingHarness();await h.enableGlow();
  const first=h.jobs.get('job1');first.cataloging=true;await h.tick(150);
  h.emit('process_glow_strength_range','input',2);
  const applying=h.emit('processExecute','click');await h.flush();
  assert.equal(first.cancel,undefined);assert.equal(h.calls.outputs.length,0);
  first.cataloging=false;await h.tick(150);await h.tick(150);await applying;
  assert.equal(first.cancel,true);assert.equal(h.calls.uploads.length,1);
  assert.equal(h.calls.jobs[1].request.settings.glow.strength,2);
  assert.equal(h.calls.outputs.length,1);
  assert.equal(h.calls.native.some(call=>call.result?.image==='resultjob1'),false);
});

test('a first star catalog is canceled when its actual input or need changes',async()=>{
  for(const change of ['layer','revision','glowEnabled','process_glow_adaptive','reset']) {
    const h=processingHarness();h.cancelDelayed=true;await h.enableGlow();
    const first=h.jobs.get('job1');first.cataloging=true;await h.tick(150);
    h.emit('process_glow_strength_range','input',2);
    assert.equal(first.cancel,undefined,change);
    if(change==='layer') h.emit('processSource','change',13);
    else if(change==='revision') {h.doc.activeHistoryState.id++;h.emit('processSource','change',11);}
    else if(change==='reset') h.emit('processReset','click');
    else {h.elements.get(change).checked=false;h.emit(change,'change');}
    assert.equal(first.cancel,true,change);
    h.finish('job1','canceled');await h.tick(150);
    assert.deepEqual(h.calls.unsafeDeletes,[]);
  }
});

test('a slider burst does not walk the layer tree, repopulate blend modes, or flood cancellation',async()=>{
  let refreshes=0;
  const h=processingHarness({refreshBlendModes(){refreshes++;}});
  h.values.processBackground=12;
  await h.enableGlow();
  h.cancelDelayed=true;
  const initial=refreshes;
  for(let i=1;i<=40;i++) h.emit('process_glow_strength_range','input',1+i/20);
  assert.equal(refreshes,initial);
  assert.equal(h.calls.api.filter(r=>r.path==='/jobs/job1' && r.method==='DELETE').length,1);
  assert.equal(h.calls.native.length,1);
  await h.tick(180);
  h.finish('job1','canceled');await h.tick(150);
  assert.equal(h.calls.jobs.length,2);
  assert.equal(h.calls.jobs[1].request.settings.glow.strength,3);
  h.finish('job2');await h.tick(150);
  assert.equal(h.calls.native.at(-1).result.image,'resultjob2');
});

test('a parameter change supersedes an in-flight native write even if the image handle is unchanged',async()=>{
  const h=processingHarness(),original=h.host.canvasStarPreview,gate=deferred();
  let current;
  h.host.canvasStarPreview=async(...args)=>{
    if(args[1]?.image==='resultjob1'){
      await gate.promise;
      current=args[7]();
      if(!current)throw Object.assign(Error('old frame'),{stale:true});
    }
    return original(...args);
  };
  await h.enableGlow();h.finish('job1');await h.tick(150);
  h.emit('process_glow_strength_range','input',2);
  gate.resolve();await h.flush();
  assert.equal(current,false);
  assert.equal(h.calls.native.some(frame=>frame.result?.image==='resultjob1'),false);
  await h.tick(180);h.finish('job2');await h.tick(150);
  assert.equal(h.calls.native.at(-1).result.image,'resultjob2');
});

async function reductionHarness({glow=false,overrides={},held,configure=()=>{},limit=1,alternate=false,joint=false}={}) {
  const h=processingHarness(overrides);
  Object.assign(h.calls,{warm:[],quick:[],installed:[]});
  const preview=h.host.canvasStarPreview;
  h.host.canvasStarPreview=async(...args)=>({...await preview(...args),image:args[1]?.image});
  h.host.readStarBasis=async(image,meta,api,current,neutral,exact,mode)=>{
    h.calls.warm.push({image,meta,current,neutral,mode});
    if(held) await held.promise;
    return [image];
  };
  h.host.installStarBasis=async(state,key,bands,meta,current,mode)=>{
    assert.ok(current());h.calls.installed.push(bands[0]);
    h.lowLayer={visible:true};
    return {key,low:h.lowLayer,light:mode==='joint'?{}:null};
  };
  h.host.showStarBasis=async(state,strength,current,light)=>{
    h.lastLow=state.basis.low;
    h.calls.quick.push({strength,current,image:state.basis.image,light});return current();
  };
  h.values.processBackground=12;
  configure(h);
  h.start();
  if(glow) h.elements.get('glowEnabled').checked=true;
  h.elements.get('reductionEnabled').checked=true;h.emit('reductionEnabled','change');
  h.drag=x=>h.emit('process_reduction_strength_range','input',x);
  h.hint=()=>h.elements.get('processPreviewHint').textContent;
  h.complete=async id=>{
    h.finish(id);
    if(h.jobs.get(id).request.reductionBasis) h.jobs.get(id).result.reductionBasis=true;
    if(glow) h.jobs.get(id).result.haloReuseLimit=limit;
    if(h.jobs.get(id).request.glowBasis) {
      const t=h.jobs.get(id).request.settings.glow.strength;
      h.jobs.get(id).result.glowBasis=[Math.max(0,t-1),Math.min(5,t+1)];
    }
    if(alternate && h.jobs.get(id).request.alternateBasis)
      Object.assign(h.jobs.get(id).result,{alternateBasis:h.jobs.get(id).request.glowBasis?'reduction':'glow',
        glowBasis:[0,2],glowCurve:.02,reductionBasis:true});
    if(joint && h.jobs.get(id).request.jointBasis)
      Object.assign(h.jobs.get(id).result,{jointBasis:2,jointCurve:.0588,jointLimit:.2});
    await h.tick(150);
  };
  await h.tick(180);
  await h.complete('job1');
  return h;
}

test('subpixel radii reuse the same native drop while keeping the original exact request',async()=>{
  const h=await reductionHarness();
  const before=h.calls.api.length;
  for(const r of [.7,.5,.1]) {
    h.emit('process_reduction_radius_range','input',r);await h.flush();
    assert.equal(h.calls.quick.at(-1).strength,.35*r);
  }
  assert.equal(h.calls.api.length,before);
  h.drag(.67);await h.flush();
  assert.equal(h.calls.quick.at(-1).strength,.67*.1);
  await h.tick(180);
  const reduction=h.jobs.get('job2').request.settings.reduction;
  assert.equal(reduction.radius,.1);
  assert.equal(reduction.strength,.67);
  await h.complete('job2');
  assert.equal(h.calls.native.at(-1).result.image,'resultjob2');
  const n=h.calls.quick.length;
  h.emit('process_reduction_radius_range','input',1);await h.flush();
  h.emit('process_reduction_radius_range','input',1.1);await h.flush();
  assert.equal(h.calls.quick.length,n);
});

test('radius changes cannot bypass protection, fractional range, or the halo bound',async()=>{
  const h=await reductionHarness({glow:true,limit:.1});
  h.emit('process_reduction_radius_range','input',.9);await h.flush();
  assert.equal(h.calls.quick.at(-1).strength,.35*.9);
  h.emit('process_reduction_radius_range','input',.5);await h.flush();
  h.emit('process_reduction_radius_range','input',1.1);await h.flush();
  h.emit('process_reduction_radius_range','input',0);await h.flush();
  h.emit('process_reduction_threshold_range','input',.2);
  h.emit('process_reduction_radius_range','input',.9);await h.flush();
  assert.equal(h.calls.quick.length,1);
});

test('fractional shrink uses its prepared radius as the denominator and keeps joint light independent',async()=>{
  const h=await reductionHarness({glow:true,joint:true,configure(h){
    h.elements.get('process_reduction_radius').value=.4;
  }});
  h.emit('process_reduction_radius_range','input',.6);await h.flush();
  assert.equal(h.calls.quick.at(-1).strength,.35*.6/.4);
  assert.equal(h.calls.quick.at(-1).light,.5);
  h.drag(1);await h.flush();
  assert.equal(h.calls.quick.length,1);
  h.emit('process_reduction_radius_range','input',.4);await h.flush();
  assert.equal(h.calls.quick.length,1);
});

test('a burst has one native opacity operation and one replaceable latest value, with no image traffic',async()=>{
  const h=await reductionHarness(),gate=deferred(),show=h.host.showStarBasis;
  assert.equal(h.jobs.get('job1').request.reductionBasis,true);
  assert.equal(h.jobs.get('job1').request.basisChanges,true);
  assert.equal(h.jobs.get('job1').request.packed16,true);
  assert.equal(h.jobs.get('job1').request.resident,true);
  assert.equal(h.calls.warm[0].neutral,true);
  assert.deepEqual(h.calls.installed,['resultjob1']);assert.match(h.hint(),/已就绪/);
  const before=h.calls.api.length,normal=h.calls.native.length;
  h.host.showStarBasis=async(...args)=>{await show(...args);await gate.promise;return true;};
  h.drag(.15);await h.flush();
  for(let i=16;i<=95;i++) h.drag(i/100);
  await h.flush();
  assert.equal(h.calls.quick.length,1);assert.equal(h.calls.quick[0].current(),false);
  gate.resolve();await h.flush();
  assert.deepEqual(h.calls.quick.map(q=>q.strength),[.15,.95]);
  assert.equal(h.lastLow,h.lowLayer);
  assert.equal(h.calls.api.length,before);assert.equal(h.calls.native.length,normal);
  assert.match(h.hint(),/快速预览.*精算/);
  await h.tick(180);
  assert.equal(h.jobs.get('job2').request.settings.reduction.strength,.95);
  assert.equal(h.jobs.get('job2').request.basisChanges,undefined);
  await h.complete('job2');
  assert.match(h.hint(),/已更新.*已就绪/);
  assert.equal(h.calls.native.at(-1).result.image,'resultjob2');
  assert.equal(h.calls.warm.length,1);
  h.drag(.86);await h.flush();assert.equal(h.calls.quick.length,3);
  h.drag(.95);await h.flush();await h.tick(180);
  assert.equal(h.calls.jobs.length,2);assert.equal(h.calls.native.at(-1).result.image,'resultjob2');
  assert.match(h.hint(),/已更新/);
});

test('crossing a prepared shrink strength stays on the live layers until release',async()=>{
  const h=await reductionHarness({glow:true,alternate:true,joint:true});
  const normal=h.calls.native.length,before=h.calls.api.length;
  for(const r of [.34,.35,.36,.35]) {h.drag(r);await h.flush();}
  assert.deepEqual(h.calls.quick.map(q=>q.strength),[.34,.35,.36,.35]);
  assert.equal(h.calls.native.length,normal);
  h.emit('process_reduction_strength_range','pointerup');await h.flush();await h.tick(180);
  assert.equal(h.calls.native.length,normal+1);
  assert.equal(h.calls.native.at(-1).result.image,'resultjob1');
  assert.equal(h.calls.api.length,before);
  assert.match(h.hint(),/全分辨率预览已更新/);
});

test('the quiet timer restores exact light at the end of a slider crossing without recomputing',async()=>{
  const h=await reductionHarness({glow:true,alternate:true,joint:true});
  const normal=h.calls.native.length,before=h.calls.api.length;
  for(const g of [.95,1,1.05,1]) {h.emit('process_glow_strength_range','input',g);await h.flush();}
  assert.deepEqual(h.calls.quick.map(q=>q.light),[.475,.5,.525,.5]);
  assert.equal(h.calls.native.length,normal);
  await h.tick(180);
  assert.equal(h.calls.native.length,normal+1);
  assert.equal(h.calls.native.at(-1).result.image,'resultjob1');
  assert.equal(h.calls.api.length,before);
});

test('release at the prepared value discards queued opacity and a numeric change restores immediately',async()=>{
  const h=await reductionHarness(),before=h.calls.api.length;
  h.drag(.34);h.drag(.35);h.emit('process_reduction_strength_range','pointerup');await h.flush();
  assert.equal(h.calls.quick.length,0);
  h.drag(.36);await h.flush();
  h.emit('process_reduction_strength','change',.35);await h.flush();
  assert.equal(h.calls.quick.length,1);
  assert.match(h.hint(),/全分辨率预览已更新/);
  assert.equal(h.calls.api.length,before);
});

test('resync with a queued crossing keeps the exact layer when the quiet timer has cleared',async()=>{
  const h=await reductionHarness();
  h.drag(.34);h.drag(.35);
  h.emit('processSource','change',11);await h.flush();await h.tick(180);
  assert.equal(h.calls.quick.length,0);
  assert.match(h.hint(),/全分辨率预览已更新/);
});

test('an opacity write still running at release cannot cover the saved exact frame',async()=>{
  const h=await reductionHarness(),gate=deferred(),show=h.host.showStarBasis;
  const before=h.calls.api.length,normal=h.calls.native.length;
  h.drag(.34);await h.flush();
  h.host.showStarBasis=async(...args)=>{await show(...args);await gate.promise;return true;};
  h.drag(.35);await h.flush();
  const frame=h.calls.quick.at(-1);
  assert.equal(frame.strength,.35);assert.equal(frame.current(),true);
  h.emit('process_reduction_strength_range','pointerup');await h.flush();
  assert.equal(frame.current(),false);
  gate.resolve();await h.flush();
  assert.equal(h.calls.native.length,normal+1);
  assert.equal(h.calls.native.at(-1).result.image,'resultjob1');
  assert.match(h.hint(),/全分辨率预览已更新/);
  assert.equal(h.calls.api.length,before);
});

test('A/B during refinement returns to the requested fast value without flashing the previous result',async()=>{
  const h=await reductionHarness({glow:true,joint:true,alternate:true});
  const compare=async checked=>{
    h.elements.get('processOriginal').checked=checked;
    h.emit('processOriginal','change');await h.flush();
  };
  h.drag(.54);await h.flush();await h.tick(180);
  const before=h.calls.api.length;
  await compare(true);
  assert.equal(h.calls.native.at(-1).result,null);
  const frames=h.calls.native.length;
  await compare(false);
  assert.equal(h.calls.api.length,before);
  assert.equal(h.calls.native.length,frames);
  assert.deepEqual(h.calls.quick.map(q=>q.strength),[.54,.54]);
  assert.match(h.hint(),/快速预览.*辉光待更新/);
  await h.complete('job2');
  assert.equal(h.calls.native.at(-1).result.image,'resultjob2');
  assert.match(h.hint(),/已更新/);
  await compare(true);await compare(false);
  assert.equal(h.calls.quick.length,2);
});

test('changing strength while viewing the original restores the latest value or safely falls back',async()=>{
  for(const blocked of [false,true]) {
    const h=await reductionHarness();
    h.elements.get('processOriginal').checked=true;h.emit('processOriginal','change');await h.flush();
    h.drag(.58);h.drag(.7);await h.flush();
    assert.equal(h.calls.quick.length,0);
    if(blocked) h.host.showStarBasis=async()=>false;
    h.elements.get('processOriginal').checked=false;h.emit('processOriginal','change');await h.flush();
    if(blocked) {
      assert.equal(h.calls.native.at(-1).result.image,'resultjob1');
      assert.match(h.hint(),/上次/);
    } else {
      assert.equal(h.calls.quick.at(-1).strength,.7);
      assert.match(h.hint(),/快速预览/);
    }
    await h.tick(180);await h.complete('job2');
    assert.match(h.hint(),/已更新/);
  }
});

test('reusing the halo is limited by distance from the exact value, never the previous drag event',async()=>{
  const h=await reductionHarness({glow:true,limit:.065});
  h.drag(.39);await h.flush();h.drag(.44);await h.flush();
  assert.deepEqual(h.calls.quick.map(frame=>frame.strength),[.39]);
  assert.match(h.hint(),/辉光变化较大/);
  await h.tick(180);await h.complete('job2');
  h.drag(.49);await h.flush();
  assert.deepEqual(h.calls.quick.map(frame=>frame.strength),[.39,.49]);
  h.drag(.36);await h.flush();
  assert.equal(h.calls.quick.length,2);
});

test('invalid halo error information cannot enable an old halo after a large jump',async()=>{
  for(const limit of [null,-1,3,NaN,'1']) {
    const h=await reductionHarness({glow:true,limit});
    h.drag(.94);await h.flush();assert.equal(h.calls.quick.length,0);
    await h.tick(180);await h.complete('job2');
    assert.equal(h.calls.native.at(-1).result.image,'resultjob2');
  }
});

test('reduction changes only reuse the last exact halo and refresh both endpoints after settling',async()=>{
  const h=await reductionHarness({glow:true});
  assert.equal(h.calls.warm[0].neutral,false);
  h.drag(.29);await h.flush();
  assert.match(h.hint(),/辉光待更新/);
  await h.tick(180);await h.complete('job2');
  assert.deepEqual(h.calls.installed,['resultjob1','resultjob2']);
  assert.doesNotMatch(h.hint(),/辉光待更新/);
  h.drag(.25);await h.flush();assert.equal(h.calls.quick.at(-1).image,'resultjob2');
  h.emit('process_glow_radius_range','input',20);h.drag(.2);await h.flush();
  assert.equal(h.calls.quick.length,2);
  await h.tick(180);await h.complete('job3');
  assert.equal(h.calls.installed.at(-1),'resultjob3');
  h.emit('process_reduction_protect_range','input',.55);await h.flush();
  assert.equal(h.calls.quick.length,2);
});

async function regionHarness(change=h=>h.drag(.62)) {
  const h=await reductionHarness({glow:true});
  h.view=[112,40,128,48];h.shown=[];h.removed=[];
  h.host.starView=async()=>h.view;
  h.host.showStarRegion=async(state,box,raw,current)=>{
    assert.equal(current(),true);assert.equal(raw.length,16*8*4);
    h.shown.push(box);state.basis.region={};return true;
  };
  h.host.hideStarRegion=async state=>{h.removed.push(state.docID);state.basis.region=null;return true;};
  change(h);await h.flush();await h.tick(180);
  const entry=h.jobs.get('job2');
  assert.deepEqual(entry.request.previewRegion,h.view);
  entry.region=h.view;
  return h;
}

for(const final of ['pending','returning','view','download','canceled','ready']) {
  test('release during native opacity accepts only the matching refinement: '+final,async()=>{
    const h=await reductionHarness({glow:true,alternate:true,joint:true});
    const gate=deferred(),show=h.host.showStarBasis,view=deferred(),box=[112,40,128,48];
    let shown=0;
    h.host.showStarBasis=async(...args)=>{await show(...args);await gate.promise;return true;};
    h.host.starView=async()=>final==='view'?view.promise:box;
    h.host.showStarRegion=async(state,rect,raw,current)=>{
      assert.ok(current());shown++;state.basis.region={};return true;
    };
    if(final==='pending') {h.drag(.42);await h.flush();}
    h.drag(.46);await h.flush();
    h.emit('process_reduction_strength_range','pointerup');await h.flush();
    if(final==='view') {gate.resolve();await h.flush();view.resolve(box);await h.flush();}
    const entry=h.jobs.get('job2');
    assert.deepEqual(entry.request.previewRegion,box);
    entry.region=box;
    if(final==='returning') {gate.resolve();await h.flush();}
    if(final==='download') h.regionGate=deferred();
    await h.tick(50);
    if(final==='canceled') h.drag(.53);
    if(final==='ready') await h.complete('job2');
    gate.resolve();await h.flush();h.regionGate?.resolve();await h.flush();
    const wanted=!['ready','canceled'].includes(final);
    assert.equal(shown,wanted?1:0);
    if(wanted) {
      assert.match(h.hint(),/原像素局部预览/);
      await h.complete('job2');
    }
    if(final!=='canceled') assert.equal(h.calls.native.at(-1).result.image,'resultjob2');
    assert.equal(h.calls.jobs.length,2);
  });
}

test('a capable bridge wakes the panel for one region and for the exact result without a polling delay',async()=>{
  const h=await reductionHarness(),first=deferred(),second=deferred();
  h.waitForPreview=true;h.pollGate=first;
  const box=[112,40,128,48];
  h.host.starView=async()=>box;
  let shown=0;
  h.host.showStarRegion=async()=>{shown++;return true;};
  h.drag(.4);await h.flush();await h.tick(180);
  const job=h.jobs.get('job2');
  assert.equal(job.request.waitForPreview,true);
  assert.equal(h.calls.api.at(-1).path,'/jobs/job2?wait=region');
  job.region=box;
  h.pollGate=second;first.resolve();await h.flush();
  assert.equal(shown,1);
  assert.equal(h.calls.api.filter(a=>a.path==='/jobs/job2?wait=done').length,1);
  h.finish('job2');second.resolve();await h.flush();
  assert.equal(h.calls.native.at(-1).result.image,'resultjob2');
  assert.equal([...h.timers.values()].some(t=>[50,150].includes(t.delay)),false);
});

test('pointer release starts the last precise frame without waiting or double submission',async()=>{
  const h=await reductionHarness();
  h.drag(.4);h.drag(.5);h.drag(.8);
  h.emit('process_reduction_strength_range','pointerup');
  await h.flush();
  assert.equal(h.calls.jobs.length,2);
  assert.equal(h.calls.jobs[1].request.settings.reduction.strength,.8);
  assert.equal([...h.timers.values()].some(t=>t.delay===180),false);
  h.emit('process_reduction_strength_range','pointerup');
  await h.tick(180);await h.complete('job2');
  assert.equal(h.calls.jobs.length,2);
  assert.equal(h.calls.native.at(-1).result.image,'resultjob2');
});

test('color and curve reuse a warm viewport without claiming opacity endpoints or writing cropped results',async()=>{
  for(const [tool,param,amount] of [['color','saturation',1.51],['curve','exposure',.35]]) {
    const h=await regionHarness(h=>{
      h.elements.get(tool+'Enabled').checked=true;h.emit(tool+'Enabled','change');
      h.emit('process_'+tool+'_'+param+'_range','input',amount);
    });
    const request=h.jobs.get('job2').request;
    assert.equal(request.settings[tool][param],amount);
    assert.equal(request.glowBasis,undefined);assert.equal(request.reductionBasis,undefined);
    await h.tick(50);assert.deepEqual(h.shown,[h.view]);assert.match(h.hint(),/原像素局部/);
    const applying=h.emit('processExecute','click');await h.flush();
    assert.equal(h.calls.outputs.length,0);
    await h.complete('job2');await applying;
    assert.equal(h.calls.outputs.length,1);assert.equal(h.calls.jobs.length,2);
  }
});

test('an unavailable region stops fast polling and still publishes the full image',async()=>{
  const h=await regionHarness();
  h.jobs.get('job2').region=null;
  for(let i=0;i<16;i++) await h.tick(50);
  const polls=()=>h.calls.api.filter(r=>r.path==='/jobs/job2').length;
  assert.equal(polls(),17);
  await h.tick(50);assert.equal(polls(),17);
  await h.complete('job2');
  assert.equal(h.calls.native.at(-1).result.image,'resultjob2');
  assert.deepEqual(h.shown,[]);
});

test('a brief pause on radius starts one viewport refinement, release adopts it',async()=>{
  const h=await reductionHarness({glow:true});
  const box=[112,40,128,48],radius=v=>h.emit('process_glow_radius_range','input',v);
  let checks=0;
  h.host.starView=async()=>{checks++;return box;};
  for(const r of [13,14,15]) radius(r);
  await h.flush();
  assert.equal(checks,0);
  await h.tick(80);
  const job=h.jobs.get('job2');
  assert.ok(job);
  assert.deepEqual(job.request.previewRegion,box);
  assert.equal(job.request.settings.glow.radius,15);
  assert.equal(h.calls.uploads.length,1);
  h.emit('process_glow_radius_range','pointerup');
  await h.tick(180);h.finish('job2');await h.tick(50);
  assert.equal(h.calls.jobs.length,2);
  assert.equal(h.calls.native.at(-1).result.image,'resultjob2');
});

test('radius cadence avoids wasted jobs, refines deliberate moves early and resets on release',async()=>{
  const h=await reductionHarness({glow:true});
  const box=[112,40,128,48];
  h.host.starView=async()=>box;
  const radius=(t,v)=>{h.now=t;h.emit('process_glow_radius_range','input',v);};
  radius(0,13);radius(100,14);
  await h.tick(80);
  assert.equal(h.calls.jobs.length,1);
  radius(250,15);await h.tick(12);
  assert.equal(h.calls.jobs.length,2);
  assert.deepEqual(h.jobs.get('job2').request.previewRegion,box);
  h.emit('process_glow_radius_range','pointerup');
  h.finish('job2');await h.tick(50);
  radius(400,16);await h.tick(12);
  assert.equal(h.calls.jobs.length,2);
  h.emit('process_glow_radius_range','pointerup');await h.flush();
  assert.equal(h.jobs.get('job3').request.settings.glow.radius,16);
});

for(const end of ['release','apply','early release','early apply','obsolete','legacy','idle']) {
  test('only a matching drag bypasses the full-frame delay on '+end,async()=>{
    const h=await reductionHarness({glow:true});
    h.host.starView=async()=>[112,40,128,48];
    h.deferFull=end!=='legacy';
    const create=h.createGate=deferred();
    h.emit('process_glow_radius_range','input',13);
    await h.tick(end==='idle'?180:80);
    assert.equal(!!h.jobs.get('job2').request.deferFull,end!=='idle');
    if(!end.startsWith('early')) {create.resolve();await h.flush();}
    let apply;
    if(end.endsWith('apply')) apply=h.emit('processExecute','click');
    else if(end==='obsolete') h.emit('process_glow_radius_range','input',14);
    else if(end!=='idle') {
      h.emit('process_glow_radius_range','pointerup');
      h.emit('process_glow_radius_range','pointerup');
    }
    create.resolve();await h.flush();
    const finished=h.calls.api.filter(a=>a.path.endsWith('/finish'));
    if(['legacy','obsolete','idle'].includes(end)) assert.deepEqual(finished,[]);
    else assert.deepEqual(finished,[{path:'/jobs/job2/finish',method:'POST'}]);
    assert.equal(h.calls.jobs.length,2);
    if(end==='obsolete') assert.equal(h.jobs.get('job2').cancel,true);
    else {
      h.finish('job2');await h.tick(50);await h.tick(150);
      if(apply) {await apply;assert.equal(h.calls.outputs.length,1);}
      else assert.equal(h.calls.native.at(-1).result.image,'resultjob2');
      assert.equal(h.calls.jobs.length,2);
    }
  });
}

test('a deliberate move can refine after the preceding canceled job releases its input',async()=>{
  const h=await reductionHarness({glow:true});
  h.host.starView=async()=>[112,40,128,48];
  h.emit('process_glow_radius_range','input',13);await h.tick(80);
  h.now=155;
  h.emit('process_glow_radius_range','input',14);await h.tick(12);
  assert.equal(h.jobs.get('job2').cancel,true);
  assert.equal(h.calls.jobs.length,2);
  await h.tick(50);
  assert.equal(h.jobs.get('job3').request.settings.glow.radius,14);
  assert.equal(h.calls.uploads.length,1);
});

for(const exit of [false,true]) test('an early radius probe waiting for cancellation drops '+(exit?'a closed page':'a superseded value'),async()=>{
  let page='process';
  const h=await reductionHarness({glow:true,overrides:{currentPage:()=>page}});
  h.host.starView=async()=>[112,40,128,48];
  h.emit('process_glow_radius_range','input',13);await h.tick(80);
  h.now=145;
  h.emit('process_glow_radius_range','input',14);await h.tick(12);
  if(exit) {page='stack';h.ui.pageChanged();}
  else {h.now=285;h.emit('process_glow_radius_range','input',15);}
  await h.tick(50);
  assert.equal(h.calls.jobs.length,2);
  await h.tick(12);
  if(exit) assert.equal(h.calls.jobs.length,2);
  else assert.equal(h.jobs.get('job3').request.settings.glow.radius,15);
});

test('a radius gesture backs off after the submitted region misses the next input',async()=>{
  const h=await reductionHarness({glow:true});
  h.host.starView=async()=>[112,40,128,48];
  const radius=(t,v)=>{h.now=t;h.emit('process_glow_radius_range','input',v);};
  radius(0,13);radius(150,14);await h.tick(12);
  assert.equal(h.calls.jobs.length,2);
  radius(300,15);await h.tick(50);await h.tick(12);await h.tick(80);
  assert.equal(h.jobs.get('job2').cancel,true);
  assert.equal(h.calls.jobs.length,2);
  radius(450,16);await h.tick(12);
  assert.equal(h.calls.jobs.length,2);
  h.emit('process_glow_radius_range','pointerup');await h.flush();
  assert.equal(h.jobs.get('job3').request.settings.glow.radius,16);
});

test('a missed radius frame recovers when the next gap reaches the ordinary render delay',async()=>{
  const h=await reductionHarness({glow:true});
  h.host.starView=async()=>[112,40,128,48];
  const radius=(t,v)=>{h.now=t;h.emit('process_glow_radius_range','input',v);};
  radius(0,13);radius(230,14);await h.tick(12);
  radius(409,15);await h.tick(50);await h.tick(12);
  assert.equal(h.jobs.get('job2').cancel,true);
  assert.equal(h.calls.jobs.length,2);
  radius(589,16);await h.tick(12);
  assert.equal(h.calls.jobs.length,3);
  assert.equal(h.jobs.get('job3').request.settings.glow.radius,16);
  assert.equal(h.jobs.get('job3').request.deferFull,true);
  h.emit('process_glow_radius_range','pointerup');await h.tick(180);
  assert.equal(h.calls.jobs.length,3);
  assert.equal(h.calls.uploads.length,1);
});

test('an early region job cannot delay the last release or publish an abandoned setting',async()=>{
  const h=await reductionHarness({glow:true}),box=[112,40,128,48];
  h.host.starView=async()=>box;
  h.emit('process_glow_lower_range','input',.32);
  await h.tick(80);
  assert.ok(h.jobs.has('job2'));
  h.emit('process_glow_lower_range','input',.22);
  h.emit('process_glow_lower_range','pointerup');
  h.finish('job2');await h.tick(50);
  assert.equal(h.jobs.get('job2').cancel,true);
  assert.equal(h.calls.native.some(x=>x.result?.image==='resultjob2'),false);
  assert.equal(h.jobs.get('job3').request.settings.glow.lower,.22);
  await h.complete('job3');
  assert.equal(h.calls.jobs.length,3);
});

test('uncertain views and warm opacity changes keep the ordinary quiet interval',async()=>{
  for(const mode of ['unknown','original','quick','error','hidden','edited']) {
    const h=await reductionHarness({glow:true});
    h.host.starView=async()=>{
      if(mode==='error') throw Error('view unavailable');
      return mode==='unknown'?null:[112,40,128,48];
    };
    if(mode==='original') {
      h.elements.get('processOriginal').checked=true;
      await h.emit('processOriginal','change');
    }
    if(mode==='quick') h.drag(.4);
    else h.emit('process_reduction_threshold_range','input',.025);
    if(mode==='hidden') await h.ui.pause();
    if(mode==='edited') h.doc.activeHistoryState.id++;
    await h.tick(80);
    assert.equal(h.calls.jobs.length,1,mode);
    if(['unknown','quick','original'].includes(mode)) {
      await h.tick(180);
      assert.equal(h.calls.jobs.length,2,mode);
    }
  }
});

test('adaptive star selection follows the source and applies the exact color and protection settings',async()=>{
  const h=await reductionHarness({glow:true});
  const initial=h.jobs.get('job1').request.settings;
  assert.equal(initial.glow.adaptive,1);
  assert.equal(initial.glow.selection,.78);
  assert.equal(initial.reduction.dim,.6);
  assert.equal(initial.reduction.bright,.75);
  assert.ok(h.elements.get('rowGlow_lower').classList.contains('collapsed'));
  h.emit('process_glow_selection_range','input',.91);
  h.emit('process_glow_color','change',1.7);
  await h.tick(180);
  const request=h.jobs.get('job2').request;
  assert.equal(request.settings.glow.selection,.91);
  assert.equal(request.settings.glow.color,1.7);
  assert.equal(h.calls.uploads.length,1);
  await h.complete('job2');
  await h.emit('processExecute','click');
  assert.equal(h.calls.outputs.length,1);
  assert.equal(h.calls.jobs.length,2);
  h.elements.get('process_glow_adaptive').checked=false;
  h.emit('process_glow_adaptive','change');
  assert.ok(!h.elements.get('rowGlow_lower').classList.contains('collapsed'));
  assert.ok(h.elements.get('rowGlow_color').classList.contains('collapsed'));
});

test('a delayed view lookup never releases the timer for a newer edit',async()=>{
  const h=await reductionHarness({glow:true}),view=deferred();
  let reads=0;
  h.host.starView=async()=>{reads++;return view.promise;};
  h.emit('process_reduction_protect_range','input',.6);
  await h.tick(80);assert.equal(reads,1);
  h.emit('process_reduction_protect_range','input',.7);
  view.resolve([112,40,128,48]);await h.flush();
  assert.equal(h.calls.jobs.length,1);
  await h.tick(80);
  assert.equal(h.jobs.get('job2').request.settings.reduction.protect,.7);
});

test('non-affine radius and threshold changes can refine a previous exact frame before the full one',async()=>{
  for(const [id,value] of [['glow_radius',19],['glow_lower',.6],['reduction_threshold',.17]]) {
    const h=await regionHarness(h=>h.emit('process_'+id+'_range','input',value));
    assert.equal(h.calls.quick.length,0);
    await h.tick(50);
    assert.deepEqual(h.shown,[h.view]);assert.match(h.hint(),/原像素局部预览/);
    await h.complete('job2');
    assert.equal(h.calls.native.at(-1).result.image,'resultjob2');
    assert.doesNotMatch(h.hint(),/原像素局部预览/);
  }
});

async function movePastPatch() {
  const h=await regionHarness(h=>h.emit('process_glow_radius_range','input',13));
  await h.tick(50);
  assert.deepEqual(h.shown,[h.view]);
  h.now=150;
  h.emit('process_glow_radius_range','input',14);
  await h.tick(12);
  await h.tick(150);
  return h;
}

test('a radius drag keeps the previous local frame until the next one is actually ready',async()=>{
  const h=await movePastPatch();
  assert.equal(h.jobs.get('job2').cancel,true);
  assert.deepEqual(h.removed,[]);
  assert.match(h.hint(),/上次局部/);
  assert.equal(h.calls.api.filter(a=>a.path.endsWith('/region')).length,1);
  const next=h.jobs.get('job3');
  assert.equal(next.request.settings.glow.radius,14);
  next.region=h.view;await h.tick(50);
  assert.deepEqual(h.shown,[h.view,h.view]);assert.deepEqual(h.removed,[]);
  assert.match(h.hint(),/原像素局部预览/);
  await h.complete('job3');
  assert.equal(h.calls.native.at(-1).result.image,'resultjob3');
  assert.match(h.hint(),/与当前参数一致/);
});

for(const change of ['pan','exact','other','error','pause']) test('a held radius frame is cleared on '+change,async()=>{
  const h=await movePastPatch();
  assert.deepEqual(h.removed,[]);
  if(change==='pan') {h.view=[127,40,143,48];await h.tick(50);}
  if(change==='exact') h.emit('process_glow_radius_range','input',12);
  if(change==='other') h.drag(.5);
  if(change==='error') {h.finish('job3','error');await h.tick(50);}
  if(change==='pause') {const p=h.ui.pause();await h.tick(50);await p;}
  await h.flush();
  assert.deepEqual(h.removed,[90]);
  assert.doesNotMatch(h.hint(),/上次局部/);
  assert.equal(h.shown.length,1);
});

test('a new region arriving during a held view check is fetched exactly once',async()=>{
  const h=await movePastPatch(),view=deferred();
  h.host.starView=()=>view.promise;
  await h.tick(50);
  h.jobs.get('job3').region=h.view;
  await h.tick(50);
  assert.equal(h.shown.length,1);
  view.resolve(h.view);await h.flush();await h.tick(150);
  assert.equal(h.shown.length,2);
  assert.equal(h.calls.api.filter(a=>a.path==='/jobs/job3/region').length,1);
  assert.deepEqual(h.removed,[]);
});

test('a pan while the next patch downloads drops the previous patch as well',async()=>{
  const h=await movePastPatch(),gate=h.regionGate=deferred();
  h.jobs.get('job3').region=h.view;
  await h.tick(50);
  h.view=[127,40,143,48];gate.resolve();await h.flush();
  assert.deepEqual(h.removed,[90]);
  assert.equal(h.shown.length,1);
  await h.complete('job3');
  assert.equal(h.calls.native.at(-1).result.image,'resultjob3');
});

test('switching views while a radius edit is pending starts a fresh local patch',async()=>{
  const h=await regionHarness(h=>h.emit('process_glow_radius_range','input',13));
  await h.tick(50);
  h.now=150;
  h.emit('process_glow_radius_range','input',14);
  h.view=[127,40,143,48];await h.tick(12);await h.tick(150);
  assert.deepEqual(h.removed,[90]);
  const next=h.jobs.get('job3');
  assert.deepEqual(next.request.previewRegion,h.view);
  next.region=h.view;await h.tick(50);
  assert.equal(h.shown.length,2);
});

test('a new visible area removes local refinement without canceling or restarting the full job',async()=>{
  const h=await regionHarness();
  await h.tick(50);await h.tick(150);
  assert.deepEqual(h.shown,[h.view]);assert.match(h.hint(),/原像素局部预览/);
  assert.equal(h.calls.api.filter(r=>r.path.endsWith('/region')).length,1);
  h.view=[96,60,112,68];await h.tick(150);
  assert.deepEqual(h.removed,[90]);assert.doesNotMatch(h.hint(),/原像素局部预览/);
  assert.match(h.hint(),/辉光待更新/);
  h.view=[80,68,96,76];await h.tick(150);await h.tick(150);
  assert.equal(h.jobs.get('job2').cancel,undefined);assert.equal(h.calls.jobs.length,2);
  assert.equal(h.shown.length,1);
  await h.complete('job2');assert.equal(h.calls.native.at(-1).result.image,'resultjob2');
});

for(const change of ['missing','pan','expired','exact','source','drag','original','history','error']) {
  test('region publication is subordinate to the view, request and full render: '+change,async()=>{
    const h=await regionHarness(),gate=h.regionGate=deferred();
    if(change==='missing') h.view=null;
    await h.tick(50);
    if(change==='pan') h.view=[127,40,143,48];
    if(change==='expired') h.regionExpired=true;
    if(change==='exact') await h.complete('job2');
    if(change==='source') h.emit('processSource','change',13);
    if(change==='drag') h.drag(.31);
    if(change==='original') {h.elements.get('processOriginal').checked=true;h.emit('processOriginal','change');}
    if(change==='history') h.doc.activeHistoryState.id++;
    if(change==='error') {h.finish('job2','error');await h.tick(150);}
    gate.resolve();await h.flush();
    assert.equal(h.shown.length,0);
    assert.doesNotMatch(h.hint(),/原像素局部预览/);
    if(['expired','missing','pan'].includes(change)) {
      await h.complete('job2');assert.equal(h.calls.native.at(-1).result.image,'resultjob2');
    }
  });
}

test('a failed full render never leaves a partial frame on screen',async()=>{
  const h=await regionHarness();
  await h.tick(50);assert.equal(h.shown.length,1);
  h.finish('job2','error');await h.tick(150);
  assert.deepEqual(h.removed,[90]);
  assert.doesNotMatch(h.hint(),/原像素局部预览/);assert.match(h.hint(),/全图计算失败/);
});

test('apply while a region is showing waits for the matching full job without recomputing',async()=>{
  const h=await regionHarness();
  await h.tick(50);assert.equal(h.shown.length,1);
  const results=[],applyStar=h.host.applyStarResult;
  h.host.applyStarResult=async(...args)=>{results.push(args[0].result.image);return applyStar(...args);};
  const apply=h.emit('processExecute','click');
  await h.flush();await h.tick(150);
  assert.equal(h.jobs.get('job2').cancel,undefined);
  assert.equal(h.calls.outputs.length,0);
  await h.complete('job2');await apply;
  assert.equal(h.calls.jobs.length,2);
  assert.deepEqual(results,['resultjob2']);
  assert.deepEqual(h.removed,[90]);
  assert.equal(h.images.has('resultjob2'),true);
  assert.equal(h.images.has('resultjob1'),false);
  assert.deepEqual(h.calls.unsafeDeletes,[]);
});

for(const change of ['none','settings','source','history','error']) test('Apply during job creation: '+change,async()=>{
  const h=processingHarness(),gate=deferred();h.createGate=gate;
  await h.enableGlow();
  if(change==='settings')h.emit('process_glow_strength_range','input',2);
  if(change==='source')h.emit('processSource','change',13);
  const applying=h.emit('processExecute','click');
  await h.flush();
  if(change==='history') h.doc.activeHistoryState.id++;
  if(change==='error') h.jobs.get('job1').error='Rejected frame';
  const done=['history','error'].includes(change)?
    assert.rejects(applying,change==='history'?/已变化/:/Rejected frame/):applying;
  gate.resolve();await h.flush();
  const stale=['settings','source'].includes(change);
  assert.equal(!!h.jobs.get('job1').cancel,stale);
  if(!stale) {
    h.finish('job1',change==='error'?'error':'done');await h.tick(150);
  }
  await done;
  assert.equal(h.calls.jobs.length,stale?2:1);
  assert.equal(h.calls.outputs.length,['history','error'].includes(change)?0:1);
  if(stale) {
    assert.equal(h.calls.jobs[1].request.settings.glow.strength,change==='settings'?2:1);
    assert.equal(h.calls.uploads.at(-1).layerID,change==='source'?13:11);
  }
  assert.deepEqual(h.calls.unsafeDeletes,[]);
});

for(const change of ['none','settings','source','history']) test('Apply during input upload: '+change,async()=>{
  const h=processingHarness(),gate=deferred(),upload=h.host.upload,reads=[];
  h.host.upload=async(...args)=>{
    reads.push(args[1].id);
    await gate.promise;
    if(!args[4].current() || args[4].history!==h.doc.activeHistoryState.id)
      throw Object.assign(Error('stale'),{stale:true});
    return upload(...args);
  };
  await h.enableGlow();
  if(change==='settings')h.emit('process_glow_strength_range','input',2);
  if(change==='source')h.emit('processSource','change',13);
  const applying=h.emit('processExecute','click');
  const done=change==='history'?assert.rejects(applying,/已变化/):applying;
  if(change==='history')h.doc.activeHistoryState.id++;
  gate.resolve();await done;
  assert.deepEqual(reads,change==='source'?[11,13]:[11]);
  assert.equal(h.calls.jobs.length,change==='history'?0:1);
  assert.equal(h.calls.outputs.length,change==='history'?0:1);
  if(change!=='history') {
    assert.equal(h.calls.jobs[0].request.settings.glow.strength,change==='settings'?2:1);
    assert.equal(h.calls.uploads[0].layerID,change==='source'?13:11);
  }
});

test('hiding the panel while Apply awaits its exact frame neither cancels nor re-runs the job',async()=>{
  let page='process';
  const h=processingHarness({currentPage:()=>page});
  await h.enableGlow();
  const apply=h.emit('processExecute','click');await h.flush();
  page=null;
  h.finish('job1');await h.tick(150);await apply;
  assert.equal(h.calls.jobs.length,1);assert.equal(h.calls.outputs.length,1);
  assert.equal(h.calls.native.at(-1).result,null);
});

for(const mode of ['source','history','background','blend','error','cancel']) test('never apply across a changed or failed in-flight job: '+mode,async()=>{
  const h=await regionHarness();
  const apply=h.emit('processExecute','click');
  const rejected=assert.rejects(apply,mode==='error'?/Broken frame/:mode==='cancel'?/取消/:/已变化/);
  await h.flush();
  if(mode==='source') h.values.processSource=13;
  if(mode==='history') h.doc.activeHistoryState.id++;
  if(mode==='background') h.values.processBackground=13;
  if(mode==='blend') h.values.processBlend='lighten';
  if(mode==='error') h.jobs.get('job2').error='Broken frame';
  h.finish('job2',mode==='error'?'error':mode==='cancel'?'canceled':'done');
  await h.tick(50);await rejected;
  assert.equal(h.calls.outputs.length,0);
  assert.equal(h.calls.jobs.length,2);
  assert.deepEqual(h.calls.unsafeDeletes,[]);
});

test('resuming a gesture while refining waits for the latest quiet interval before restarting',async()=>{
  const h=await reductionHarness({glow:true});
  h.drag(.51);await h.tick(180);
  assert.equal(h.calls.jobs.length,2);
  h.drag(.52);await h.tick(150);
  assert.equal(h.jobs.get('job2').cancel,true);
  assert.equal(h.calls.jobs.length,2);
  for(const strength of [.62,.67,.72,.77]) {
    h.drag(strength);await h.tick(150);
    assert.equal(h.calls.jobs.length,2);
    assert.equal(h.calls.quick.at(-1).strength,strength);
  }
  assert.equal([...h.timers.values()].filter(t=>t.delay===180).length,1);
  await h.tick(180);
  assert.equal(h.jobs.get('job3').request.settings.reduction.strength,.77);
  await h.complete('job3');
  assert.equal(h.calls.native.at(-1).result.image,'resultjob3');
  assert.deepEqual(h.calls.installed,['resultjob1','resultjob3']);
});

test('clearing the source while the previous exact result is being shown releases the preview',async()=>{
  const h=processingHarness(),gate=deferred(),show=h.host.canvasStarPreview;
  h.host.canvasStarPreview=async(...args)=>{
    if(args[1]) {
      await gate.promise;
      if(!args[7]())throw Object.assign(Error('stale'),{stale:true});
    }
    return show(...args);
  };
  await h.enableGlow();h.finish('job1');await h.tick(150);
  h.emit('processSource','change',null);await h.tick(180);
  gate.resolve();await h.flush();await h.tick(180);
  assert.equal(h.ui.previewDocumentID(),undefined);
  assert.equal(h.images.size,0);
});

test('apply during a fast frame computes the exact selected settings and never writes an endpoint',async()=>{
  const h=await reductionHarness({glow:true});let applied;
  const apply=h.host.applyStarResult;
  h.host.applyStarResult=async(...args)=>{applied=args[0].result;return apply(...args);};
  h.drag(.7);await h.flush();assert.match(h.hint(),/辉光待更新/);
  await h.emit('processExecute','click');
  assert.equal(h.jobs.get('job2').request.reductionBasis,undefined);
  assert.equal(h.jobs.get('job2').request.settings.glow.enabled,true);
  assert.equal(h.jobs.get('job2').request.settings.reduction.strength,.7);
  assert.equal(applied.image,'resultjob2');assert.equal(h.calls.outputs.length,1);
  assert.equal(h.calls.quick[0].current(),false);
});

test('glow interpolates only inside its validated interval and switches back to reduction after an exact job',async()=>{
  const h=await reductionHarness({glow:true});
  const drag=strength=>h.emit('process_glow_strength_range','input',strength);
  drag(2);await h.tick(180);assert.equal(h.calls.quick.length,0);
  assert.equal(h.jobs.get('job2').request.glowBasis,true);
  assert.equal(h.jobs.get('job2').request.glowCurve,true);
  assert.equal(h.jobs.get('job2').request.reductionBasis,undefined);
  await h.complete('job2');
  assert.match(h.hint(),/辉光快速预览已就绪/);
  drag(1.5);await h.flush();
  assert.equal(h.calls.quick.at(-1).strength,.25);
  assert.equal(h.lastLow,h.lowLayer);
  assert.match(h.hint(),/快速预览.*精算/);assert.doesNotMatch(h.hint(),/辉光待更新/);
  await h.tick(180);await h.complete('job3');
  assert.equal(h.calls.installed.length,2);
  drag(4);await h.flush();assert.equal(h.calls.quick.length,1);
  await h.tick(180);await h.complete('job4');
  assert.equal(h.calls.installed.length,3);
  drag(4.5);await h.flush();assert.equal(h.calls.quick.at(-1).strength,.75);
  h.drag(.5);await h.tick(180);assert.equal(h.calls.quick.length,2);
  assert.equal(h.jobs.get('job5').request.reductionBasis,true);
  await h.complete('job5');h.drag(.6);await h.flush();
  assert.equal(h.calls.quick.at(-1).strength,.6);assert.match(h.hint(),/辉光待更新/);
});

test('glow alone opts in without any reduction tool or original upload duplication',async()=>{
  const h=await reductionHarness({glow:true});
  h.elements.get('reductionEnabled').checked=false;
  h.emit('reductionEnabled','change');await h.tick(180);
  assert.equal(h.jobs.get('job2').request.glowBasis,true);
  await h.complete('job2');
  assert.equal(h.calls.warm[1].neutral,true);
  h.emit('process_glow_strength_range','input',1.5);await h.flush();
  assert.equal(h.calls.quick.at(-1).strength,.75);assert.equal(h.calls.uploads.length,1);
});

test('enabling a second tool prewarms the newly opened slider before its first drag',async()=>{
  const h=await reductionHarness();
  h.elements.get('glowEnabled').checked=true;h.emit('glowEnabled','change');await h.tick(180);
  assert.equal(h.jobs.get('job2').request.glowBasis,true);
  h.finish('job2');
  Object.assign(h.jobs.get('job2').result,{glowBasis:[0,2],glowCurve:.042});
  await h.tick(150);
  const requests=h.calls.api.length;
  h.emit('process_glow_strength_range','input',1.25);await h.flush();
  assert.equal(h.calls.quick.at(-1).strength,.625);
  assert.equal(h.calls.api.length,requests);
  assert.equal(h.calls.uploads.length,1);
  await h.tick(180);await h.complete('job3');
  const count=h.calls.api.length;
  h.emit('reductionDisclosure','click');await h.tick(180);
  assert.equal(h.calls.api.length,count);
  h.emit('process_reduction_radius_range','input',1.5);await h.tick(180);
  assert.equal(h.jobs.get('job4').request.reductionBasis,true);
});

test('opening the other enabled card uses the same exact result and never resubmits it',async()=>{
  const h=await reductionHarness({glow:true,alternate:true});
  const initial=h.calls.native.length;
  assert.equal(h.jobs.get('job1').request.alternateBasis,true);
  h.emit('glowDisclosure','click');await h.flush();
  assert.equal(h.calls.warm.at(-1).mode,'glow');
  assert.equal(h.calls.warm.at(-1).image,'resultjob1');
  assert.match(h.hint(),/辉光快速预览已就绪/);
  h.emit('glowDisclosure','click');await h.flush();
  assert.equal(h.calls.installed.length,2);
  h.emit('reductionDisclosure','click');await h.flush();
  assert.match(h.hint(),/缩星快速预览已就绪/);
  assert.equal(h.calls.installed.length,3);
  assert.equal(h.calls.native.length,initial);
  h.emit('glowDisclosure','click');await h.flush();
  h.emit('process_glow_strength_range','input',1.25);await h.flush();
  assert.equal(h.calls.quick.at(-1).strength,.625);
  assert.equal(h.jobs.size,1);assert.equal(h.calls.uploads.length,1);
});

test('shared layers change both strengths without a second warm-up, never exceeding the halo guard',async()=>{
  const h=await reductionHarness({glow:true,alternate:true,joint:true});
  assert.equal(h.calls.warm[0].mode,'joint');
  const reads=h.calls.api.length;
  h.emit('glowDisclosure','click');await h.flush();
  h.emit('process_glow_strength_range','input',1.5);await h.flush();
  assert.equal(h.calls.quick.at(-1).light,.75);assert.equal(h.calls.quick.at(-1).strength,.35);
  assert.doesNotMatch(h.hint(),/辉光待更新/);
  h.emit('reductionDisclosure','click');await h.flush();
  h.drag(.5);await h.flush();
  assert.equal(h.calls.quick.at(-1).strength,.5);assert.equal(h.calls.quick.at(-1).light,.75);
  assert.match(h.hint(),/辉光待更新/);
  h.drag(.8);await h.flush();
  assert.equal(h.calls.quick.length,2);
  h.drag(.4);await h.flush();
  h.emit('process_glow_strength_range','input',3);await h.flush();
  assert.equal(h.calls.quick.length,3);assert.equal(h.calls.api.length,reads);
  assert.equal(h.calls.installed.length,1);
  await h.tick(180);
  assert.equal(h.jobs.get('job2').request.settings.glow.strength,3);
  assert.equal(h.jobs.get('job2').request.settings.reduction.strength,.4);
});

test('dragging again during an exact download keeps the visible halo and its original error bound',async()=>{
  for(const joint of [false,true]) {
    const h=await reductionHarness({glow:true,joint,alternate:joint,limit:.2});
    const ready=deferred(),show=h.host.canvasStarPreview;
    let current;
    h.host.canvasStarPreview=async(...args)=>{
      if(args[1]?.image==='resultjob2') {
        current=args[7];
        await ready.promise;
        if(!current()) throw Object.assign(Error('superseded'),{stale:true});
      }
      return show(...args);
    };
    h.drag(.5);await h.flush();await h.tick(180);await h.complete('job2');
    assert.equal(current(),true);
    h.drag(.44);h.drag(.45);
    assert.equal(current(),false);
    ready.resolve();await h.flush();
    assert.deepEqual(h.calls.quick.map(q=>[q.strength,q.image]),[[.5,'resultjob1'],[.45,'resultjob1']]);
    assert.match(h.hint(),/快速预览.*辉光待更新/);
    assert.equal(h.calls.native.some(c=>c.result?.image==='resultjob2'),false);
    h.drag(joint ? .82 : .61);await h.flush();
    assert.equal(h.calls.quick.length,2);
    assert.match(h.hint(),/辉光变化较大/);
    h.drag(.41);await h.flush();await h.tick(180);await h.complete('job3');
    assert.equal(h.calls.quick.at(-1).strength,.41);
    assert.deepEqual(h.calls.installed,['resultjob1','resultjob3']);
    assert.equal(h.calls.native.at(-1).result.image,'resultjob3');
    assert.deepEqual(h.calls.deleted,['resultjob1','resultjob2']);
    assert.equal(h.calls.uploads.length,1);
  }
});

test('a shared preview survives a glow-only settle but not a radius change',async()=>{
  const h=await reductionHarness({glow:true,alternate:true,joint:true});
  h.emit('process_glow_strength_range','input',1.4);await h.tick(180);
  await h.complete('job2');
  assert.equal(h.calls.warm.length,1);
  h.drag(.41);await h.flush();
  assert.equal(h.calls.quick.at(-1).light,.7);
  h.emit('process_glow_radius_range','input',8);await h.flush();
  assert.equal(h.calls.quick.length,2);
  await h.tick(180);await h.complete('job3');
  assert.equal(h.calls.warm.length,2);
  assert.equal(h.calls.warm.at(-1).neutral,true,'only the light depends on glow radius');
});

test('the glow switch immediately mutes and restores a prepared light while keeping reduction',async()=>{
  const h=await reductionHarness({glow:true,joint:true,alternate:true});
  const toggle=async enabled=>{
    h.elements.get('glowEnabled').checked=enabled;
    h.emit('glowEnabled','change');await h.flush();
  };
  h.drag(.43);await h.flush();
  const reads=h.calls.api.length,normal=h.calls.native.length;
  await toggle(false);
  assert.equal(h.calls.quick.at(-1).light,0);
  assert.equal(h.calls.quick.at(-1).strength,.43);
  assert.doesNotMatch(h.hint(),/辉光待更新/);
  await toggle(true);
  assert.equal(h.calls.quick.at(-1).light,.5);
  assert.equal(h.calls.quick.at(-1).strength,.43);
  assert.equal(h.calls.native.length,normal);
  assert.equal(h.calls.api.length,reads);
  await h.tick(180);await h.complete('job2');
  assert.equal(h.calls.jobs.length,2);
  assert.equal(h.jobs.get('job2').request.settings.glow.enabled,true);
});

test('rapid light comparisons drop the superseded switch and return to the exact layer without work',async()=>{
  const h=await reductionHarness({glow:true,joint:true,alternate:true}),gate=deferred();
  const show=h.host.showStarBasis,reads=h.calls.api.length;
  h.host.showStarBasis=async(...args)=>{await show(...args);await gate.promise;return true;};
  const toggle=enabled=>{
    h.elements.get('glowEnabled').checked=enabled;
    h.emit('glowEnabled','change');
  };
  toggle(false);await h.flush();
  assert.equal(h.calls.quick.at(-1)?.light,0);
  toggle(true);toggle(false);toggle(true);await h.flush();
  assert.equal(h.calls.quick[0].current(),false);
  gate.resolve();await h.flush();await h.tick(180);
  assert.equal(h.calls.api.length,reads);
  assert.equal(h.calls.quick.length,1);
  assert.equal(h.calls.native.at(-1).result.image,'resultjob1');
  assert.match(h.hint(),/全分辨率预览已更新/);
});

test('after the unlit exact result, turning glow back on still checks its saved parameters',async()=>{
  for(const change of ['none','radius','history','limit','original']) {
    const h=await reductionHarness({glow:true,joint:true,alternate:true});
    h.elements.get('glowEnabled').checked=false;
    h.emit('glowEnabled','change');await h.flush();
    assert.equal(h.calls.quick.at(-1)?.light,0);
    await h.tick(180);await h.complete('job2');
    assert.equal(h.jobs.get('job2').request.settings.glow.enabled,false);
    if(change==='radius') h.emit('process_glow_radius_range','input',22);
    if(change==='history') h.doc.activeHistoryState.id++;
    if(change==='limit') {h.drag(.95);await h.flush();}
    if(change==='original') {
      h.elements.get('processOriginal').checked=true;
      h.emit('processOriginal','change');await h.flush();
    }
    const reads=h.calls.api.length,frames=h.calls.quick.length;
    h.elements.get('glowEnabled').checked=true;
    h.emit('glowEnabled','change');await h.flush();
    assert.equal(h.calls.quick.length,frames+(change==='none'?1:0),change);
    if(change==='none') assert.equal(h.calls.quick.at(-1).light,.5);
    assert.equal(h.calls.api.length,reads);
    await h.tick(180);
    if(change!=='history') assert.equal(h.jobs.get('job3').request.settings.glow.enabled,true);
  }
});

test('switching from reduction to joint keeps only compatible unlit targets and avoids extra traffic',async()=>{
  for(const change of ['none','source','radius','protect','threshold']) {
    const h=await reductionHarness({glow:false,alternate:true,joint:true});
    if(change==='source') h.emit('processSource','change',13);
    else if(change!=='none') h.emit('process_reduction_'+change+'_range','input',change==='radius'?2:.33);
    h.elements.get('glowEnabled').checked=true;h.emit('glowEnabled','change');
    await h.tick(180);await h.complete('job2');
    assert.equal(h.calls.warm.at(-1).mode,'joint');
    assert.equal(h.calls.warm.at(-1).neutral,change==='none',change);
    const before=h.calls.warm.length;
    h.elements.get('glowEnabled').checked=false;h.emit('glowEnabled','change');
    await h.tick(180);
    h.finish('job3');h.jobs.get('job3').result.reductionBasis=true;await h.tick(150);
    assert.equal(h.calls.warm.length,before,'the pair already exists');
    h.drag(.4);await h.flush();
    assert.equal(h.calls.quick.at(-1).strength,.4);
  }
});

test('late alternate endpoints cannot replace a selected card or a revised source',async()=>{
  for(const back of [true,false]){
    const h=await reductionHarness({glow:true,alternate:true});
    const gate=deferred(),read=h.host.readStarBasis;
    h.host.readStarBasis=async(...args)=>{const r=await read(...args);await gate.promise;return r;};
    h.emit('glowDisclosure','click');await h.flush();
    assert.equal(h.calls.warm.length,2);
    if(back) h.emit('reductionDisclosure','click');
    else h.doc.activeHistoryState.id++;
    gate.resolve();await h.flush();
    assert.equal(h.calls.installed.length,1);
    if(back) {h.drag(.4);await h.flush();assert.equal(h.calls.quick.length,1);}
  }
});

test('the negotiated preview curve travels with its own image and never changes formal strength',async()=>{
  for(const curve of [.0588, -1, .1, '0', Infinity]){
    const h=await reductionHarness({glow:true});
    let last;
    const show=h.host.showStarBasis;
    h.host.showStarBasis=(state,...args)=>{last=state.basis;return show(state,...args);};
    h.emit('process_glow_strength_range','input',2);await h.tick(180);
    h.finish('job2');
    Object.assign(h.jobs.get('job2').result,{glowBasis:[1,3],glowCurve:curve});
    await h.tick(150);
    h.emit('process_glow_strength_range','input',1.5);await h.flush();
    if(curve===.0588) {assert.equal(last.curve,curve);assert.equal(h.calls.quick[0].strength,.25);}
    else assert.equal(h.calls.quick.length,0);
    await h.tick(180);assert.equal(h.jobs.get('job3').request.settings.glow.strength,1.5);
  }
});

for(const change of ['page','source','background','blend','original','reset','history','exact']) {
  test('a queued quick frame loses publication rights on '+change,async()=>{
    let page='process';
    const h=await reductionHarness({overrides:{currentPage:()=>page}}),gate=deferred();
    const show=h.host.showStarBasis;
    h.host.showStarBasis=async(...args)=>{await show(...args);await gate.promise;return true;};
    h.drag(.5);await h.flush();
    if(change==='page') {page='stack';h.ui.pageChanged();}
    if(change==='source') h.emit('processSource','change',13);
    if(change==='background') h.emit('processBackground','change',13);
    if(change==='blend') h.emit('processBlend','change','normal');
    if(change==='original') {h.elements.get('processOriginal').checked=true;h.emit('processOriginal','change');}
    if(change==='reset') h.emit('processReset','click');
    if(change==='history') h.doc.activeHistoryState.id++;
    if(change==='exact') {await h.tick(180);await h.complete('job2');}
    assert.equal(h.calls.quick[0].current(),false);
    gate.resolve();await h.flush();
    assert.doesNotMatch(h.hint(),/快速预览.*精算/);
    if(change==='exact') assert.equal(h.calls.native.at(-1).result.image,'resultjob2');
  });
}

test('moving strength during preparation reuses compatible endpoints for the latest value only',async()=>{
  for(const glow of [false,true]) {
    const held=deferred(),h=await reductionHarness({held,glow});
    h.drag(.15);h.drag(.82);await h.flush();
    assert.equal(h.calls.quick.length,0);
    held.resolve();await h.flush();
    assert.deepEqual(h.calls.installed,['resultjob1']);
    assert.deepEqual(h.calls.quick.map(frame=>frame.strength),[.82]);
    await h.tick(180);await h.complete('job2');
    assert.equal(h.calls.native.at(-1).result.image,'resultjob2');
  }
});

test('preparation cannot survive a change to a fixed parameter or a newer exact result',async()=>{
  for(const change of ['fixed','exact','mode']) {
    const held=deferred(),h=await reductionHarness({held,glow:true});
    h.drag(.84);
    if(change==='fixed') h.emit('process_glow_radius_range','input',20);
    if(change==='mode') h.emit('process_glow_strength_range','input',2);
    if(change==='exact') {await h.tick(180);await h.complete('job2');}
    held.resolve();await h.flush();
    assert.equal(h.calls.installed.includes('resultjob1'),false);
    assert.equal(h.calls.quick.length,0);
  }
});

test('slow or failed prewarming is optional, does not block switching photos or the normal renderer',async()=>{
  const held=deferred(),h=await reductionHarness({held});
  assert.equal(h.calls.warm.length,1);assert.equal(h.calls.installed.length,0);
  h.emit('processSource','change',13);await h.tick(180);
  assert.equal(h.calls.uploads.length,2);assert.equal(h.calls.warm[0].current(),false);
  h.host.readStarBasis=async()=>{throw Error('old bridge');};
  held.resolve();await h.complete('job2');
  assert.equal(h.calls.installed.length,0);assert.match(h.hint(),/已更新/);
  h.drag(.51);await h.tick(180);await h.complete('job3');
  assert.equal(h.calls.quick.length,0);
  assert.equal(h.calls.native.at(-1).result.image,'resultjob3');
});

test('Screen keeps the same opaque star group when adding a first background, changing it or removing it',async()=>{
  for(const joint of [true,false]) {
    const h=await reductionHarness({glow:joint,joint,alternate:joint,configure:h=>{h.values.processBackground=null;}});
    assert.equal(h.jobs.get('job1').request.reductionBasis,true);
    const before=h.calls.native.length;
    for(const id of [12,13,null]) {
      h.emit('processBackground','change',id);await h.flush();
      assert.equal(h.calls.native.at(-1).background,id);
      assert.match(h.hint(),/快速预览已就绪/);
    }
    assert.equal(h.calls.native.length,before+3);
    assert.equal(h.calls.warm.length,1);
    assert.equal(h.calls.installed.length,1);
    h.drag(.43);await h.flush();
    assert.equal(h.calls.quick.at(-1).strength,.43);
    assert.equal(h.jobs.size,1);
  }
});

test('16-bit gray Linear Light edits warm individual endpoints without requesting joint screen or sparse patches',async()=>{
  const h=await reductionHarness({glow:true,alternate:true,configure:h=>{
    h.layers.get(11).blendMode='linearLight';h.values.processBlend='linearLight';
  }});
  const first=h.jobs.get('job1').request;
  assert.equal(first.starEncoding,'gray');assert.equal(first.reductionBasis,true);assert.equal(first.alternateBasis,true);
  assert.ok(!first.jointBasis && !first.basisChanges);
  const view=[112,40,128,48];
  h.host.starView=async()=>view;
  h.drag(.49);await h.flush();assert.equal(h.calls.quick.at(-1).strength,.49);
  await h.tick(180);
  assert.deepEqual(h.jobs.get('job2').request.previewRegion,view);
  h.finish('job2');await h.tick(50);
  h.elements.get('processSplitGlow').checked=true;
  await h.emit('processExecute','click');assert.equal(h.calls.jobs.at(-1).request.splitGlow,true);
});

test('unsupported star and composition combinations bypass basis generation',async()=>{
  for(const configure of [
    h=>h.doc.bitsPerChannel='thirtytwo',h=>h.doc.mode='gray',h=>h.values.processBlend='lighten',
    h=>h.layers.get(11).blendMode='linearLight',h=>h.doc.width=9000,
    h=>h.elements.get('curveEnabled').checked=true,h=>h.elements.get('colorEnabled').checked=true,
    h=>h.elements.get('comaEnabled').checked=true
  ]) {
    const h=await reductionHarness({configure});
    assert.equal(h.jobs.get('job1').request.reductionBasis,undefined);
    assert.equal(h.calls.warm.length,0);
  }
});

test('invisible controls of a disabled effect do not schedule another image job',async()=>{
  const h=processingHarness();await h.enableGlow();h.finish('job1');await h.tick(150);
  h.emit('process_reduction_strength_range','input',.8);
  await h.tick(180);
  assert.equal(h.calls.jobs.length,1);
  h.elements.get('reductionEnabled').checked=true;h.emit('reductionEnabled','change');await h.tick(180);
  assert.equal(h.calls.jobs.length,2);
  assert.equal(h.calls.jobs[1].request.settings.reduction.strength,.8);
});

test('a toggle in the clipped sky refreshes composition only, and invalidates an in-flight apply',async()=>{
  let visible=true;
  const h=processingHarness({job:async()=>{
    visible=false;
    h.images.add('obsolete');return {image:'obsolete',curve:[0,1]};
  }});
  h.host.skyVisibility=()=>String(visible);
  h.values.processBackground=12;
  await h.enableGlow();h.finish('job1');await h.tick(150);
  const prior=h.calls.native.length;
  visible=false;
  h.ui.sync({id:7,history:1,sky:'false'},{id:7,history:1,sky:'true'});
  await h.flush();
  assert.equal(h.calls.native.length,prior+1);assert.equal(h.calls.jobs.length,1);
  visible=true;
  h.emit('process_glow_strength_range','input',.23);
  await assert.rejects(h.emit('processExecute','click'),/已变化/);
  assert.equal(h.calls.outputs.length,0);
  assert.equal(h.images.has('obsolete'),false);
});

test('an edit between the parameter event and apply prevents writing to stale layers',async()=>{
  const h=processingHarness({job:async()=>{
    h.doc.activeHistoryState.id++;
    h.images.add('obsolete');return {image:'obsolete',curve:[0,1]};
  }});
  h.values.processSource=11;h.elements.get('glowEnabled').checked=true;
  await assert.rejects(h.emit('processExecute','click'),/已变化/);
  assert.equal(h.calls.outputs.length,0);
  assert.equal(h.images.has('obsolete'),false);
});

test('source switch shows new original immediately and deletes stale result and input before uploading the next source',async()=>{
  const h=processingHarness();await h.enableGlow();h.finish('job1');await h.tick(150);
  h.emit('processSource','change',13);await h.flush();
  assert.equal(h.calls.native.at(-1).result,null);assert.equal(h.calls.native.at(-1).meta.layerID,13);
  await h.tick(180);
  assert.deepEqual(h.calls.deleted,['resultjob1','input1']);assert.equal(h.calls.uploads[1].layerID,13);
  h.finish('job2');await h.tick(150);assert.deepEqual(h.calls.unsafeDeletes,[]);
});

for(const page of ['process','background']) test('closing a finished preview frees both full frames without another edit on '+page,async()=>{
  let current='process';
  const h=processingHarness({currentPage:()=>current});
  await h.enableGlow();h.finish('job1');await h.tick(150);
  assert.equal(h.images.size,2);
  if(page!==current) {current=page;h.ui.pageChanged();await h.flush();}
  assert.equal(h.images.size,2,'page switches alone should preserve the preview');
  await h.host.app.documents.find(d=>d.id===90).closeWithoutSaving();
  h.ui.forgetClosedPreview();await h.flush();
  assert.deepEqual(h.calls.deleted,['resultjob1','input1']);
  assert.equal(h.images.size,0);assert.equal(h.ui.previewDocumentID(),undefined);
  assert.equal(h.calls.jobs.length,1);
  assert.deepEqual(h.calls.unsafeDeletes,[]);
});

test('late cleanup after a tab closes cannot release the next session or force its upload to wait',async()=>{
  const gate=deferred();
  const h=processingHarness({api:async(path,body,binary,method)=>{
    if(path==='/images/resultjob1' && method==='DELETE') await gate.promise;
    return h.api(path,body,binary,method);
  }});
  await h.enableGlow();h.finish('job1');await h.tick(150);
  await h.host.app.documents.find(d=>d.id===90).closeWithoutSaving();
  h.ui.forgetClosedPreview();
  h.start(13);await h.tick(180);
  assert.equal(h.calls.jobs[1].request.image,'input2');
  gate.resolve();await h.flush();
  assert.deepEqual(h.calls.deleted,['resultjob1','input1']);
  assert.deepEqual(h.calls.unsafeDeletes,[]);
  h.finish('job2');await h.tick(150);
  assert.equal(h.calls.native.at(-1).result.image,'resultjob2');
  assert.deepEqual([...h.images],['input2','resultjob2']);
});

test('returning from the cloud page needs no Photoshop redraw of a finished and unchanged star view',async()=>{
  for(const change of ['none','cloud visibility','edited preview','original','pause','disabled']) {
    let page='process',sky='texture on';
    const h=processingHarness({currentPage:()=>page});
    h.values.processBackground=12;h.host.skyVisibility=()=>sky;
    if(change==='disabled'){h.start();await h.flush();}
    else {await h.enableGlow();h.finish('job1');await h.tick(150);}
    if(change==='original') {
      h.elements.get('processOriginal').checked=true;await h.emit('processOriginal','change');await h.flush();
    }
    const draws=h.calls.native.length;
    page='background';h.ui.pageChanged();
    if(change==='cloud visibility') sky='texture off';
    if(change==='edited preview') {
      h.host.app.documents.at(-1).edited=true;
      h.host.canvasStarPreview=async()=>{throw Object.assign(Error('预览已被编辑'),{previewEdited:true});};
    }
    if(change==='pause'){await h.ui.pause();h.ui.resume();}
    page='process';h.ui.pageChanged();await h.flush();await h.tick(180);
    if(change==='edited preview') assert.match(h.elements.get('processPreviewHint').textContent,/已被编辑/);
    else assert.equal(h.calls.native.length,draws+Number(['cloud visibility','original'].includes(change)),change);
    assert.equal(h.calls.uploads.length,change==='disabled'?0:1);
    assert.equal(h.calls.jobs.length,change==='disabled'?0:1);
    assert.equal(h.ui.previewDocumentID(),90);
  }
});

test('returning to an intact warmed canvas preserves its fast layers and a later gesture still refines',async()=>{
  let page='process';
  const h=await reductionHarness({overrides:{currentPage:()=>page}});
  const draws=h.calls.native.length;
  page='background';h.ui.pageChanged();await h.ui.pause();h.ui.resume();
  page='process';h.ui.pageChanged();await h.flush();await h.tick(180);
  assert.equal(h.calls.native.length,draws);
  assert.equal(h.calls.warm.length,1);assert.equal(h.calls.installed.length,1);
  h.drag(.52);await h.flush();
  assert.equal(h.calls.quick.at(-1).strength,.52);
  await h.tick(180);await h.complete('job2');
  assert.equal(h.calls.native.at(-1).result.image,'resultjob2');
  assert.equal(h.calls.uploads.length,1);
});

test('closing a preview drops a late job even before the next document poll and only explicit confirmation reopens it',async()=>{
  for(const polled of [true,false]) {
    const h=processingHarness();await h.enableGlow();
    const count=h.calls.native.length;
    h.cancelDelayed=true;
    await h.host.app.documents.find(d=>d.id===90).closeWithoutSaving();
    if(polled) {
      h.ui.updateActions();
      assert.equal(h.jobs.get('job1').cancel,true);
    }
    h.finish('job1');await h.tick(150);await h.tick(180);
    assert.equal(h.calls.native.length,count);assert.equal(h.ui.previewDocumentID(),undefined);
    assert.equal(h.images.has('resultjob1'),false);
    assert.equal(h.images.has('input1'),false);
    assert.deepEqual(h.calls.unsafeDeletes,[]);
    assert.equal(h.calls.jobs.length,1);
    h.emit('process_glow_strength_range','input',.7);await h.tick(180);
    assert.equal(h.ui.previewDocumentID(),undefined);assert.equal(h.calls.jobs.length,1);
    h.emit('processStart','click');await h.tick(180);
    assert.equal(h.ui.previewDocumentID(),90);assert.equal(h.calls.jobs.length,2);
    h.finish('job2');await h.tick(150);
    assert.equal(h.calls.native.at(-1).result.image,'resultjob2');
    assert.equal(h.calls.uploads.length,2,'closed sessions release the old source');
  }
});

test('clearing selection waits for canceled worker before freeing input and closing preview',async()=>{
  const h=processingHarness();h.cancelDelayed=true;await h.enableGlow();
  h.emit('processSource','change',null);await h.tick(180);
  assert.equal(h.jobs.get('job1').cancel,true);assert.equal(h.images.has('input1'),true);assert.equal(h.ui.previewDocumentID(),90);
  h.finish('job1','canceled');await h.tick(150);
  assert.equal(h.images.size,0);assert.equal(h.ui.previewDocumentID(),undefined);assert.deepEqual(h.calls.unsafeDeletes,[]);
});

test('clearing the source leaves an edited preview open and stops using it',async()=>{
  const h=processingHarness();await h.enableGlow();
  const doc=h.host.app.documents.find(item=>item.id===h.ui.previewDocumentID());
  doc.edited=true;
  h.emit('processSource','change',null);await h.tick(180);await h.tick(150);
  assert.equal(h.ui.previewDocumentID(),undefined);
  assert.ok(h.host.app.documents.includes(doc));
  assert.equal(h.ui.previewSourceFor(doc.id),h.doc.id);
});

test('changes while creating a job cancel the returned old job rather than publishing stale work',async()=>{
  const h=processingHarness();h.createGate=deferred();const gate=h.createGate;await h.enableGlow();
  h.emit('process_glow_strength_range','input',2);gate.resolve();await h.flush();
  assert.equal(h.jobs.get('job1').cancel,true);assert.equal(h.calls.jobs.length,1);
  await h.tick(180);assert.equal(h.calls.jobs.length,2);assert.equal(h.calls.jobs[1].request.settings.glow.strength,2);
  h.finish('job2');await h.tick(150);assert.equal(h.calls.native.at(-1).result.image,'resultjob2');assert.deepEqual(h.calls.unsafeDeletes,[]);
});

test('an old job error does not suppress newer settings, and current failures do not retry endlessly',async()=>{
  const h=processingHarness();h.cancelDelayed=true;h.pollGate=deferred();const gate=h.pollGate;await h.enableGlow();
  h.jobs.get('job1').state='error';h.jobs.get('job1').error='old invalid settings';h.emit('process_glow_strength_range','input',2);
  gate.resolve();await h.flush();await h.tick(180);
  assert.equal(h.calls.jobs.length,2);assert.equal(h.calls.jobs[1].request.settings.glow.strength,2);
  h.jobs.get('job2').state='error';h.jobs.get('job2').error='current failed';await h.tick(150);await h.tick(180);await h.tick(180);
  assert.equal(h.calls.jobs.length,2);assert.equal(h.calls.status.at(-1).message,'current failed');
});

test('final processed layer reuses matching full result and inherits chosen native blend and background placement',async()=>{
  const h=processingHarness();await h.enableGlow();h.finish('job1');await h.tick(150);
  h.emit('processBackground','change',12);h.emit('processBlend','change','lighten');await h.flush();
  await h.emit('processExecute','click');await h.flush();
  assert.equal(h.calls.jobs.length,1);assert.equal(h.calls.uploads.length,1);assert.equal(h.calls.outputs.length,1);
  const output=h.calls.outputs[0];assert.equal(output.blendMode,'lighten');assert.equal(output.placedBefore,12);assert.equal(output.visible,true);assert.equal(output.name,'Layer 11_processed');
  await h.tick(180);assert.equal(h.calls.jobs.length,1,'Output creation must not invalidate unchanged source pixels');assert.deepEqual(h.calls.unsafeDeletes,[]);
});

test('source history changes invalidate uploaded pixels even when layer selection remains the same',async()=>{
  const h=processingHarness();await h.enableGlow();h.finish('job1');await h.tick(150);
  h.doc.activeHistoryState.id=2;h.ui.sync({id:7,history:2},{id:7,history:1});await h.flush();
  assert.equal(h.calls.native.at(-1).result,null);assert.equal(h.calls.native.at(-1).meta.sourceKey,'7:11:2');
  await h.tick(180);assert.equal(h.calls.uploads.length,2);assert.equal(h.calls.jobs[1].request.image,'input2');
  assert.deepEqual(h.calls.deleted,['resultjob1','input1']);h.finish('job2');await h.tick(150);
});

test('native readers finish or cancel before stale image buffers are deleted',async()=>{
  const h=processingHarness(),native=h.host.canvasStarPreview,gate=deferred();
  h.host.canvasStarPreview=async(...args)=>{
    if(args[1]?.image==='resultjob1'){
      await gate.promise;
      if(!args[7]()){const error=new Error('Native preview superseded');error.stale=true;throw error;}
    }
    return native(...args);
  };
  await h.enableGlow();h.finish('job1');await h.tick(150);
  h.emit('processSource','change',13);await h.tick(180);
  assert.equal(h.images.has('input1'),true);assert.equal(h.images.has('resultjob1'),true);assert.deepEqual(h.calls.deleted,[]);
  gate.resolve();await h.flush();await h.tick(180);
  assert.deepEqual(h.calls.deleted,['resultjob1','input1']);assert.equal(h.calls.uploads[1].layerID,13);assert.deepEqual(h.calls.unsafeDeletes,[]);
  h.finish('job2');await h.tick(150);
});

test('delayed duplicate picker changes do not cancel an unchanged pending native preview',async()=>{
  const h=processingHarness(),native=h.host.canvasStarPreview,gate=deferred();let callbacks=0;
  h.host.canvasStarPreview=async(...args)=>{callbacks++;await gate.promise;assert.equal(args[7](),true,'An unchanged composition must remain current');return native(...args);};
  h.start();await h.flush();
  h.emit('processSource','change',11);h.emit('processBlend','change','screen');h.emit('processBackground','change',null);await h.flush();
  gate.resolve();await h.flush();
  assert.equal(callbacks,1);assert.equal(h.calls.native.length,1);assert.equal(h.ui.previewDocumentID(),90);assert.equal(h.calls.status.some(x=>x.error),false);
});

test('changing advanced blend still refreshes its summary and native preview without recomputing pixels',async()=>{
  const seen=[];
  const h=processingHarness({refreshBlendModes:()=>seen.push(h.values.processBlend)});
  h.start();await h.flush();
  h.emit('processBlend','change','lighten');await h.flush();
  assert.equal(seen.at(-1),'lighten');assert.equal(h.calls.native.at(-1).blend,'lighten');
  assert.equal(h.values.processSource,11);assert.equal(h.calls.jobs.length,0);assert.equal(h.calls.uploads.length,0);
});

test('executing before the changed-settings preview completes adopts the actual final result in the preview cache',async()=>{
  const h=processingHarness();await h.enableGlow();h.finish('job1');await h.tick(150);
  h.emit('process_glow_strength_range','input',2);
  await h.emit('processExecute','click');await h.flush();
  assert.equal(h.calls.jobs.length,2);assert.equal(h.calls.jobs[1].request.settings.glow.strength,2);
  assert.equal(h.calls.native.at(-1).result.image,'resultjob2');assert.equal(h.images.has('resultjob2'),true);assert.equal(h.images.has('resultjob1'),false);
  await h.tick(180);assert.equal(h.calls.jobs.length,2);assert.deepEqual(h.calls.unsafeDeletes,[]);
});

test('the new preview tab is never selected as the source while native creation is pending or after creation',()=>{
  const source={id:7},preview={id:90},other={id:8};
  const host={app:{activeDocument:preview,documents:[source,preview,other]},documentInfo:doc=>doc};
  const context={require:name=>name==='./host.js'?host:{url:'http://127.0.0.1:8765'},document:{},module:{exports:{}}};
  const code=fs.readFileSync('plugin/main.js','utf8').split("for (const id of ['decomposition','stride'])")[0];
  vm.runInNewContext(code,context);
  vm.runInNewContext('docID=7;processUI={isModalBusy:()=>true,previewDocumentID:()=>undefined};',context);
  assert.equal(vm.runInNewContext('workingDocument()',context).id,7);
  vm.runInNewContext('processUI={isModalBusy:()=>false,previewDocumentID:()=>90,previewSourceID:()=>7};',context);
  assert.equal(vm.runInNewContext('workingDocument()',context).id,7);
  host.app.activeDocument=other;
  assert.equal(vm.runInNewContext('workingDocument()',context).id,8);
  host.app.activeDocument=preview;host.app.documents=[preview];
  assert.equal(vm.runInNewContext('snapshot()',context),null);
});

test('Save As updates the visible write target and switching back to the preview reuses the existing pixels',async()=>{
  const h=processingHarness();h.host.app.activeDocument=h.doc;h.doc.title='old.psd';
  await h.enableGlow();h.finish('job1');await h.tick(150);
  const before={id:h.doc.id,history:1,title:h.doc.title,front:h.doc.id};
  h.doc.title='after-undo.psd';h.ui.sync({...before,title:h.doc.title},before);
  assert.match(h.elements.get('processTarget').textContent,/after-undo.psd/);
  const button=h.elements.get('processShowPreview');
  assert.equal(button.classList.contains('collapsed'),false);
  await h.emit('processShowPreview','click');await h.flush();
  assert.equal(h.host.app.activeDocument.id,90);
  assert.equal(button.classList.contains('collapsed'),true);
  assert.equal(h.calls.jobs.length,1);assert.equal(h.calls.uploads.length,1);assert.equal(h.calls.outputs.length,0);
});

test('one compare checkbox after apply brings the same preview forward without a second job or altering the project',async()=>{
  const h=processingHarness();h.host.app.activeDocument=h.doc;h.values.processBackground=12;
  await h.enableGlow();h.finish('job1');await h.tick(150);
  const id=h.ui.previewDocumentID(),tab=h.host.app.documents.find(d=>d.id===id);
  tab.zoom=200;
  await h.emit('processExecute','click');await h.flush();
  assert.equal(h.host.app.activeDocument,h.doc);
  for(const checked of [true,false,true,false]) {
    h.elements.get('processOriginal').checked=checked;
    await h.emit('processOriginal','change');await h.flush();
    assert.equal(h.host.app.activeDocument,tab);assert.equal(tab.zoom,200);
    assert.equal(h.calls.native.at(-1).background,12);
    assert.equal(h.calls.native.at(-1).result?.image,checked?undefined:'resultjob1');
  }
  assert.equal(h.calls.jobs.length,1);assert.equal(h.calls.uploads.length,1);
  assert.equal(h.calls.applied.length,1);assert.equal(h.ui.previewDocumentID(),id);
});

test('a front photo change before layer sync cannot redirect an active selection or Apply',async()=>{
  const h=processingHarness();await h.enableGlow();h.finish('job1');await h.tick(150);
  h.doc.id=8;
  await assert.rejects(h.emit('processExecute','click'),/重新确认/);
  assert.equal(h.calls.outputs.length,0);
});

test('a first preview interrupted by a photo switch drops its queued work until a new Start',async()=>{
  const h=processingHarness(),render=h.host.canvasStarPreview,cloud={id:92};
  h.host.app.activeDocument=cloud;
  h.host.app.documents.push(cloud);
  h.host.canvasStarPreview=async(...args)=>{
    assert.equal(args[9],cloud.id);
    throw Object.assign(Error('已切换工程'),{stale:true,previewSwitched:true});
  };
  h.elements.get('glowEnabled').checked=true;
  h.start();await h.flush();await h.tick(180);
  assert.equal(h.ui.confirmedInputs(7),null);
  assert.equal(h.calls.jobs.length,0);
  assert.equal(h.calls.uploads.length,0);
  assert.equal(h.elements.get('processExecute').disabled,true);
  assert.equal(h.elements.get('processStart').disabled,false);
  assert.match(h.elements.get('status').textContent,/已切换工程/);
  h.host.canvasStarPreview=render;h.host.app.activeDocument=h.doc;
  h.emit('processStart','click');await h.tick(180);
  assert.equal(h.calls.native.length,1);assert.equal(h.calls.jobs.length,1);
});

test('the preview shortcut never steals focus from another photo or reopens a detached copy',async()=>{
  for(const change of ['other','closed','edited','history']) {
    const h=processingHarness();h.host.app.activeDocument=h.doc;
    h.start();await h.flush();
    const pending=h.emit('processShowPreview','click');
    if(change==='other')h.host.app.activeDocument={id:18};
    if(change==='closed')h.host.app.documents.pop();
    if(change==='edited')h.host.app.documents.at(-1).edited=true;
    if(change==='history')h.doc.activeHistoryState.id++;
    await pending;await h.flush();
    assert.equal(h.host.app.activeDocument.id,change==='other'?18:h.doc.id);
    assert.equal(h.calls.outputs.length,0);
  }
});

test('only the current intact star tab can hand back its own source to cloud processing',async()=>{
  const h=processingHarness();h.start();await h.flush();
  const tab=h.host.app.documents.at(-1);
  assert.equal(h.ui.ownsPreview(tab,h.doc),true);
  assert.equal(h.ui.ownsPreview(tab,{id:8}),false);
  assert.equal(h.ui.ownsPreview({id:91},h.doc),false);
  tab.edited=true;
  assert.equal(h.ui.ownsPreview(tab,h.doc),false);
  await tab.closeWithoutSaving();h.ui.forgetClosedPreview();
  tab.edited=false;
  assert.equal(h.ui.ownsPreview(tab,h.doc),false);
});

test('a new source does not inherit an isolated glow selection or original bypass',async()=>{
  const h=processingHarness();await h.enableGlow();
  h.elements.get('processSelection').checked=true;h.emit('processSelection','change');
  h.emit('processSource','change',13);await h.tick(180);await h.tick(150);
  assert.equal(h.elements.get('processSelection').checked,false);
  assert.equal(h.calls.native.at(-1).meta.layerID,13);
  assert.equal(h.calls.native.at(-1).blend,'screen');
  h.elements.get('processOriginal').checked=true;h.emit('processOriginal','change');
  h.emit('processSource','change',11);await h.flush();
  assert.equal(h.elements.get('processOriginal').checked,false);
});

test('cloud edits of the paired output follow the original stars back to the same preview',async()=>{
  const h=processingHarness();
  const apply=h.host.applyStarResult,copy={id:52,name:'背景副本'};
  h.host.applyStarResult=async args=>({...await apply(args),background:copy});
  h.values.processBackground=12;h.start();await h.flush();
  const tab=h.ui.previewDocumentID();
  await h.emit('processExecute','click');await h.flush();
  h.layers.set(copy.id,copy);
  assert.equal(h.values.processBackground,12);
  for(const [doc,layer] of [[{id:8},copy],[h.doc,h.layers.get(13)]]) {
    h.ui.cloudApplied(doc,layer);
    assert.equal(h.ui.confirmedInputs(7).processBackground,12);
  }
  h.emit('processBackground','change',13);
  h.ui.cloudApplied(h.doc,copy);
  assert.equal(h.ui.confirmedInputs(7).processBackground,13);
  h.emit('processBackground','change',12);await h.flush();
  h.doc.activeHistoryState.id++;
  h.ui.cloudApplied(h.doc,copy);
  h.values.processBackground=h.ui.confirmedInputs(7).processBackground;
  h.ui.pageChanged();await h.flush();
  assert.equal(h.calls.native.at(-1).background,52);
  assert.equal(h.ui.previewDocumentID(),tab);
  await h.emit('processExecute','click');
  assert.equal(h.calls.applied.at(-1).background,52);
  assert.equal(h.calls.applied.at(-1).source,11);
});

test('later star edits carry the visible cloud copy with manual opacity and texture edits',async()=>{
  const h=processingHarness({refresh:()=>{
    h.values.processBackground=h.ui.confirmedInputs(7,Array.from(h.layers.values())).processBackground;
  }});
  h.host.skyVisibility=(_doc,sky)=>sky.cloud?sky.id+':'+sky.cloud.texture:'';
  const apply=h.host.applyStarResult;
  h.host.applyStarResult=async args=>{
    const result=await apply(args);
    const copy={id:50+h.calls.applied.length,name:'背景副本'};
    if(args.background?.cloud) copy.cloud={...args.background.cloud};
    h.layers.set(copy.id,copy);
    return {...result,background:copy};
  };
  h.values.processBackground=12;h.start();await h.flush();
  const tab=h.ui.previewDocumentID();
  await h.emit('processExecute','click');await h.flush();
  assert.equal(h.values.processBackground,12);
  const first=h.layers.get(51);first.cloud={strength:52,texture:false};
  assert.equal(h.ui.cloudApplied(h.doc,first),true);
  h.values.processBackground=h.ui.confirmedInputs(7).processBackground;
  h.ui.pageChanged();await h.flush();
  await h.emit('processExecute','click');await h.flush();
  const visible=h.layers.get(52);
  assert.deepEqual(visible.cloud,{strength:52,texture:false});
  visible.cloud={strength:36,texture:true};
  h.doc.activeHistoryState.id++;
  h.ui.pageChanged();await h.flush();
  assert.equal(h.calls.native.at(-1).background,52);
  await h.emit('processExecute','click');await h.flush();
  assert.equal(h.calls.applied.at(-1).background,52);
  assert.deepEqual(h.layers.get(53).cloud,{strength:36,texture:true});
  assert.deepEqual(first.cloud,{strength:52,texture:false});
  assert.equal(h.ui.previewDocumentID(),tab);
  assert.equal(h.values.processSource,11);
  const last=h.layers.get(53);
  async function history(restore) {
    if(restore) h.layers.set(last.id,last);else h.layers.delete(last.id);
    h.doc.activeHistoryState.id++;
    h.values.processBackground=h.ui.confirmedInputs(7,Array.from(h.layers.values())).processBackground;
    h.ui.pageChanged();await h.flush();
  }
  await history(false);assert.equal(h.calls.native.at(-1).background,52);
  await history(true);assert.equal(h.calls.native.at(-1).background,53);
  await history(false);
  h.emit('processBackground','change',13);await h.flush();
  await history(true);
  assert.equal(h.ui.confirmedInputs(7).processBackground,13);
});

test('a repeated application identifies previous copies only for the selected sky and star',async()=>{
  let prior;
  const h=processingHarness({refresh:(_doc,_sky,_copy,ids)=>{prior=Array.from(ids);}});
  const apply=h.host.applyStarResult;
  h.host.applyStarResult=async args=>({...await apply(args),background:{id:50+h.calls.applied.length}});
  h.values.processBackground=12;h.start();await h.flush();
  for(const [id,ids] of [[12,[]],[12,[51]],[13,[]],[12,[51,52]]]) {
    h.emit('processBackground','change',id);await h.flush();
    await h.emit('processExecute','click');await h.flush();
    assert.deepEqual(prior,ids);
  }
});

test('a cloud edit after closing the star preview offers a new sky without reopening or uploading',async()=>{
  const h=processingHarness(),copy={id:52,name:'背景副本'};
  const apply=h.host.applyStarResult;
  h.host.applyStarResult=async args=>({...await apply(args),background:copy});
  h.values.processBackground=12;h.start();await h.flush();
  await h.emit('processExecute','click');await h.flush();
  await h.host.app.documents.find(d=>d.id===90).closeWithoutSaving();
  h.ui.forgetClosedPreview();
  const count=h.calls.native.length;
  assert.equal(h.ui.cloudApplied(h.doc,copy),true);
  assert.equal(h.ui.confirmedInputs(7),null);
  h.values.processBackground=13;
  assert.equal(h.ui.cloudApplied(h.doc,copy),false);
  await h.tick(180);
  assert.equal(h.calls.native.length,count);
  assert.equal(h.calls.uploads.length,0);
});

test('undoing a paired star output recovers its surviving sky without guessing from titles',async()=>{
  const h=processingHarness();
  const apply=h.host.applyStarResult;
  const copies=[{id:52,name:'背景副本'},{id:53,name:'背景副本'}];
  h.host.applyStarResult=async args=>({...await apply(args),background:copies[h.calls.applied.length-1]});
  h.values.processBackground=12;h.start();await h.flush();
  for (const copy of copies) {
    await h.emit('processExecute','click');await h.flush();
    h.layers.set(copy.id,copy);h.ui.cloudApplied(h.doc,copy);
    h.values.processBackground=h.ui.confirmedInputs(7).processBackground;
    h.ui.pageChanged();await h.flush();
  }
  assert.equal(h.values.processBackground,53);
  const pair=()=>h.ui.confirmedInputs(7,Array.from(h.layers.values()));
  h.layers.delete(53);
  assert.equal(pair().processBackground,52);
  h.layers.delete(52);
  assert.equal(pair().processBackground,12);
  assert.equal(h.ui.confirmedInputs(8,Array.from(h.layers.values())),null);
});

test('repeated applications replace their own earlier results even after switching background or selecting an earlier output',async()=>{
  const h=processingHarness();await h.enableGlow();h.finish('job1');await h.tick(150);
  await h.emit('processExecute','click');await h.flush();
  const first=h.calls.outputs[0];h.layers.set(first.id,first);
  h.emit('processBackground','change',12);await h.flush();await h.emit('processExecute','click');await h.flush();
  const second=h.calls.outputs[1];
  assert.deepEqual(Array.from(h.calls.applied[1].previous),[first.id]);
  h.emit('processSource','change',first.id);await h.flush();
  // Neutral application avoids another worker while still testing output lineage.
  h.emit('processReset','click');await h.flush();await h.emit('processExecute','click');await h.flush();
  assert.deepEqual(Array.from(h.calls.applied[2].previous),[first.id,second.id]);
});

test('opening basic and advanced controls never enables effects or submits a job',async()=>{
  const h=processingHarness();h.start();await h.flush();
  h.emit('reductionDisclosure','click');h.emit('reductionAdvancedToggle','click');
  assert.equal(h.elements.get('reductionDetails').classList.contains('expanded'),true);
  assert.equal(h.elements.get('reductionAdvanced').classList.contains('expanded'),true);
  assert.equal(h.elements.get('reductionEnabled').checked,false);
  await h.tick(180);assert.equal(h.calls.jobs.length,0);
  h.elements.get('reductionEnabled').checked=true;h.emit('reductionEnabled','change');
  h.emit('process_reduction_strength_range','input',.6);h.emit('process_reduction_radius','change',1.7);
  await h.tick(180);
  assert.equal(h.calls.jobs[0].request.settings.reduction.strength,.6);
  assert.equal(h.calls.jobs[0].request.settings.reduction.radius,1.7);
  assert.equal(Number(h.elements.get('process_reduction_strength').value),.6);
  assert.equal(Number(h.elements.get('process_reduction_radius_range').value),16);
  h.finish('job1');await h.tick(150);
});

test('presets replace settings explicitly, expose their pixel radii and reset returns to the original',async()=>{
  const h=processingHarness();h.start();await h.flush();
  h.emit('processNatural','click');await h.tick(180);
  const natural=h.calls.jobs[0].request.settings;
  assert.deepEqual(Object.entries(natural).filter(([,s])=>s.enabled).map(([k])=>k),['reduction']);
  assert.equal(natural.reduction.strength,.25);assert.equal(natural.reduction.radius,1);
  assert.match(h.elements.get('processSettingsHint').textContent,/缩星.*1.*像素/);
  h.finish('job1');await h.tick(150);
  h.emit('processSoft','click');await h.tick(180);
  const soft=h.calls.jobs[1].request.settings;
  assert.deepEqual(Object.entries(soft).filter(([,s])=>s.enabled).map(([k])=>k),['glow']);
  assert.equal(soft.glow.strength,.6);assert.equal(soft.glow.radius,12);
  assert.match(h.elements.get('processSettingsHint').textContent,/辉光.*12.*像素/);
  h.finish('job2');await h.tick(150);
  h.emit('processReset','click');await h.flush();
  assert.equal(h.calls.native.at(-1).result,null);
  assert.match(h.elements.get('processSettingsHint').textContent,/未启用/);
  assert.equal(h.elements.get('processOriginal').checked,false);
});

test('comparison stays legible and glow hue invalidates the ready indication before the next poll',async()=>{
  const h=processingHarness(),label=h.elements.get('processCompareLabel');
  assert.equal(label.classList.contains('unavailable'),true);
  h.emit('processBackground','change',12);await h.enableGlow();h.finish('job1');await h.tick(150);
  const hint=h.elements.get('processPreviewHint');
  assert.equal(label.classList.contains('unavailable'),false);
  assert.equal(hint.classList.contains('ready'),true);
  for(const color of [2,0,1]) {
    h.emit('process_glow_color_range','input',color);
    assert.equal(hint.classList.contains('ready'),false);
    assert.match(hint.textContent,/正在|更新中/);
    await h.tick(180);h.finish(h.calls.jobs.at(-1).id);await h.tick(150);
    assert.equal(hint.classList.contains('ready'),true);
  }
  h.elements.get('processOriginal').checked=true;h.emit('processOriginal','change');await h.flush();
  assert.equal(hint.classList.contains('ready'),false);
  assert.equal(label.classList.contains('comparing'),true);
  h.emit('processBackground','change',11);
  assert.equal(label.classList.contains('unavailable'),true);
  assert.equal(hint.classList.contains('issue'),true);
});

test('comparison retains the same backdrop and blend, reuses pixels and labels a pending result honestly',async()=>{
  const h=processingHarness();h.emit('processBackground','change',12);await h.enableGlow();
  h.finish('job1');await h.tick(150);
  assert.match(h.elements.get('processPreviewHint').textContent,/已更新/);
  assert.equal(h.elements.get('processCompareLabel').textContent,'查看原合成');
  assert.match(h.elements.get('processPreviewHint').textContent,/仅星点与所选背景/);
  h.emit('process_glow_strength_range','input',2);await h.flush();
  assert.match(h.elements.get('processPreviewHint').textContent,/上次/);
  h.elements.get('processOriginal').checked=true;h.emit('processOriginal','change');await h.flush();
  assert.equal(h.calls.native.at(-1).result,null);
  assert.equal(h.calls.native.at(-1).background,12);assert.equal(h.calls.native.at(-1).blend,'screen');
  assert.match(h.elements.get('processPreviewHint').textContent,/原合成/);
  h.elements.get('processOriginal').checked=false;h.emit('processOriginal','change');await h.flush();
  assert.equal(h.calls.native.at(-1).result.image,'resultjob1');
  assert.match(h.elements.get('processPreviewHint').textContent,/上次/);
  await h.tick(180);h.finish('job2');await h.tick(150);
  assert.match(h.elements.get('processPreviewHint').textContent,/已更新/);
  assert.equal(h.calls.jobs.length,2);assert.equal(h.calls.uploads.length,1);
});

test('a superseded native render cannot announce that the latest parameters are ready',async()=>{
  const h=processingHarness(),native=h.host.canvasStarPreview,gate=deferred();
  h.host.canvasStarPreview=async(...args)=>{
    if(args[1]?.image==='resultjob1') {
      await gate.promise;
      if(!args[7]()){const error=new Error('Superseded');error.stale=true;throw error;}
    }
    return native(...args);
  };
  await h.enableGlow();h.finish('job1');await h.tick(150);
  h.emit('process_glow_strength_range','input',2);await h.flush();
  gate.resolve();await h.flush();
  assert.doesNotMatch(h.calls.status.at(-1).message,/已更新/);
  assert.doesNotMatch(h.elements.get('processPreviewHint').textContent,/已更新/);
  await h.tick(180);h.finish('job2');await h.tick(150);
  assert.match(h.elements.get('processPreviewHint').textContent,/已更新/);
});

test('failed native preview updates keep the previous picture labeled as failed and can retry',async()=>{
  const h=processingHarness(),native=h.host.canvasStarPreview;
  h.start();await h.flush();
  h.host.canvasStarPreview=async()=>{throw new Error('Native write failed');};
  h.emit('processBlend','change','linearDodge');await h.flush();
  assert.match(h.elements.get('processPreviewHint').textContent,/更新失败.*Native write failed/);
  assert.equal(h.calls.status.at(-1).error,true);
  h.host.canvasStarPreview=native;h.emit('processBlend','change','linearDodge');await h.flush();
  assert.match(h.elements.get('processPreviewHint').textContent,/未启用加工/);
  assert.doesNotMatch(h.elements.get('status').textContent,/Native write failed/);
});

for(const stage of ['canvas','worker']) test('a failed '+stage+' preview cannot write unseen settings and retries in the same tab',async()=>{
  const h=processingHarness(),render=h.host.canvasStarPreview;
  await h.enableGlow();h.finish('job1');await h.tick(150);
  const preview=h.ui.previewDocumentID();
  if(stage==='canvas') h.host.canvasStarPreview=async()=>{throw Error('Native write failed');};
  h.emit('process_glow_strength_range','input',1.6);await h.tick(180);
  h.jobs.get('job2').error='Failed to render';
  h.finish('job2',stage==='canvas'?'done':'error');await h.tick(150);
  const start=h.elements.get('processStart'),apply=h.elements.get('processExecute');
  assert.equal(apply.disabled,true);assert.equal(start.classList.contains('collapsed'),false);
  assert.equal(start.textContent,'重试预览');
  await assert.rejects(h.emit('processExecute','click'),/重试预览/);
  await h.flush();assert.equal(h.calls.outputs.length,0);assert.equal(h.calls.jobs.length,2);
  h.host.canvasStarPreview=render;
  h.emit('processStart','click');await h.tick(180);
  if(stage==='worker') {h.finish('job3');await h.tick(150);}
  assert.equal(h.calls.uploads.length,1);assert.equal(h.calls.jobs.length,stage==='canvas'?2:3);
  assert.equal(h.calls.native.at(-1).result.image,stage==='canvas'?'resultjob2':'resultjob3');
  assert.equal(h.ui.previewDocumentID(),preview);assert.equal(apply.disabled,false);
  assert.equal(start.classList.contains('collapsed'),true);
  assert.equal(h.elements.get('processPreviewHint').classList.contains('ready'),true);
  assert.equal(h.calls.outputs.length,0);
  await h.emit('processExecute','click');assert.equal(h.calls.outputs.length,1);
});

test('retrying a failed glow selection keeps the selected stars isolated and cannot apply the mask',async()=>{
  const h=processingHarness();
  h.values.processBackground=12;
  await h.enableGlow();h.finish('job1');await h.tick(150);
  const selection=h.elements.get('processSelection'),apply=h.elements.get('processExecute');
  selection.checked=true;h.emit('processSelection','change');await h.tick(180);
  h.jobs.get('job2').error='Failed selection';h.finish('job2','error');await h.tick(150);
  assert.match(h.elements.get('processPreviewHint').textContent,/失败/);
  h.emit('processStart','click');await h.tick(180);
  assert.equal(h.calls.jobs[2].request.selectionOnly,true);
  h.finish('job3');await h.tick(150);
  assert.equal(h.calls.native.at(-1).background,null);assert.equal(selection.checked,true);
  assert.equal(apply.disabled,true);assert.equal(h.calls.outputs.length,0);
  selection.checked=false;h.emit('processSelection','change');await h.tick(180);
  h.finish('job4');await h.tick(150);
  assert.equal(h.calls.native.at(-1).background,12);assert.equal(apply.disabled,false);
});

test('a new slider value recovers from a failed job without automatically retrying the old value',async()=>{
  const h=processingHarness();await h.enableGlow();
  h.jobs.get('job1').error='Render failed';h.finish('job1','error');await h.tick(150);
  assert.equal(h.elements.get('processExecute').disabled,true);
  h.emit('process_glow_strength_range','input',1.2);await h.tick(180);
  assert.equal(h.calls.jobs.length,2);assert.equal(h.calls.jobs[1].request.settings.glow.strength,1.2);
  h.finish('job2');await h.tick(150);
  assert.equal(h.elements.get('processExecute').disabled,false);
  assert.equal(h.elements.get('processStart').classList.contains('collapsed'),true);
  assert.equal(h.elements.get('processPreviewHint').classList.contains('ready'),true);
});

for(const [picker,layer,expected] of [['processBackground',12,'合成'],['processSource',12,'合成'],
  ['processBackground',null,'星点'],['processSource',null,'选择星点']])
test('resolving a same-layer error via '+picker+' '+layer+' updates the top status without a pixel job',async()=>{
  const h=processingHarness();
  h.start();await h.flush();
  h.emit('processBackground','change',11);await h.flush();
  const label=h.elements.get('status');
  assert.match(label.textContent,/不同图层/);assert.equal(label.className,'error');
  h.emit(picker,'change',layer);await h.flush();
  assert.ok(label.textContent.includes(expected),label.textContent);
  assert.equal(label.className,'');assert.equal(h.calls.jobs.length,0);
  assert.equal(h.elements.get('processExecute').disabled,picker==='processSource' && !layer);
});

test('a corrected selection does not overwrite a newer unrelated error or a failed replacement preview',async()=>{
  const h=processingHarness();
  h.start();await h.flush();
  const label=h.elements.get('status');
  h.emit('processBackground','change',11);
  label.textContent='Newer unrelated error';
  h.emit('processBackground','change',12);await h.flush();
  assert.equal(label.textContent,'Newer unrelated error');
  h.emit('processBackground','change',11);
  h.host.canvasStarPreview=async()=>{throw Error('Replacement failed');};
  h.emit('processBackground','change',13);await h.flush();
  assert.equal(label.textContent,'Replacement failed');assert.equal(label.className,'error');
});

test('an invalid background stops pixel work and cannot be applied before the selection is corrected',async()=>{
  const h=processingHarness();
  h.start();await h.flush();
  h.emit('processBackground','change',11);
  h.elements.get('glowEnabled').checked=true;h.emit('glowEnabled','change');await h.tick(180);
  assert.match(h.elements.get('processPreviewHint').textContent,/选择无效.*背景与星点/);
  assert.equal(h.elements.get('processExecute').disabled,true);
  assert.equal(h.elements.get('processOriginal').disabled,true);
  assert.equal(h.calls.uploads.length,0);assert.equal(h.calls.jobs.length,0);
  await assert.rejects(h.emit('processExecute','click'),/背景与星点请选择不同图层/);
  assert.equal(h.calls.uploads.length,0);assert.equal(h.calls.jobs.length,0);assert.equal(h.calls.outputs.length,0);
});

test('an invalid background cancels pending processing without restarting or deleting its live source',async()=>{
  const h=processingHarness();h.cancelDelayed=true;await h.enableGlow();
  h.emit('processBackground','change',11);await h.flush();
  assert.equal(h.jobs.get('job1').cancel,true);
  await h.tick(180);assert.equal(h.calls.jobs.length,1);assert.equal(h.images.has('input1'),true);
  h.finish('job1','canceled');await h.tick(150);await h.tick(180);
  assert.equal(h.calls.jobs.length,1);assert.deepEqual(h.calls.unsafeDeletes,[]);
  h.emit('processBackground','change',12);await h.flush();await h.tick(180);
  assert.equal(h.calls.jobs.length,2);assert.equal(h.calls.jobs[1].request.image,'input1');
  assert.equal(h.calls.uploads.length,1);h.finish('job2');await h.tick(150);
  assert.match(h.elements.get('processPreviewHint').textContent,/已更新/);
  assert.equal(h.elements.get('processExecute').disabled,false);
});

test('correcting an invalid background restores the cached result and never publishes a superseded composition',async()=>{
  const h=processingHarness(),native=h.host.canvasStarPreview,gate=deferred();
  await h.enableGlow();h.finish('job1');await h.tick(150);
  h.host.canvasStarPreview=async(...args)=>{
    if(args[3]?.layer.id===13) {
      await gate.promise;
      if(!args[7]()){const error=new Error('Superseded');error.stale=true;throw error;}
    }
    return native(...args);
  };
  h.emit('processBackground','change',13);await h.flush();
  h.emit('processBackground','change',11);await h.flush();gate.resolve();await h.flush();
  assert.match(h.elements.get('processPreviewHint').textContent,/选择无效/);
  assert.doesNotMatch(h.elements.get('processPreviewHint').textContent,/已更新/);
  h.emit('processBackground','change',12);await h.flush();await h.tick(180);
  assert.equal(h.calls.native.at(-1).result.image,'resultjob1');
  assert.equal(h.calls.native.at(-1).background,12);
  assert.equal(h.calls.jobs.length,1);assert.equal(h.calls.uploads.length,1);
  assert.match(h.elements.get('processPreviewHint').textContent,/已更新/);
  assert.doesNotMatch(h.elements.get('status').textContent,/不同图层/);
  assert.equal(h.elements.get('status').className,'');
});

test('invalid selection while a job is being created cancels that job as soon as its id arrives',async()=>{
  const h=processingHarness(),gate=deferred();h.createGate=gate;h.cancelDelayed=true;
  await h.enableGlow();h.emit('processBackground','change',11);await h.flush();
  gate.resolve();await h.flush();assert.equal(h.jobs.get('job1').cancel,true);
  h.finish('job1','canceled');await h.tick(150);await h.tick(180);
  assert.equal(h.calls.jobs.length,1);assert.deepEqual(h.calls.unsafeDeletes,[]);
  assert.match(h.elements.get('processPreviewHint').textContent,/选择无效/);
});

test('a result completing before cancellation is discarded when the background selection is invalid',async()=>{
  const h=processingHarness(),gate=deferred();h.pollGate=gate;
  await h.enableGlow();h.finish('job1');h.emit('processBackground','change',11);await h.flush();
  gate.resolve();await h.flush();await h.tick(180);
  assert.equal(h.images.has('resultjob1'),false);assert.equal(h.images.has('input1'),true);
  assert.equal(h.calls.jobs.length,1);assert.deepEqual(h.calls.unsafeDeletes,[]);
  assert.match(h.elements.get('processPreviewHint').textContent,/选择无效/);
  h.emit('processBackground','change',12);await h.flush();await h.tick(180);
  assert.equal(h.calls.jobs.length,2);assert.equal(h.calls.uploads.length,1);
});

test('execution rechecks background after processing and releases its unused result if that layer disappeared',async()=>{
  let h;
  h=processingHarness({job:async()=>{
    h.layers.delete(12);h.images.add('finished');return {image:'finished',curve:[0,1]};
  }});
  h.values.processSource=11;h.values.processBackground=12;h.elements.get('glowEnabled').checked=true;
  await assert.rejects(h.emit('processExecute','click'),/No selected layer/);
  assert.equal(h.calls.outputs.length,0);assert.equal(h.images.has('finished'),false);
  assert.equal(h.images.has('input1'),true);assert.ok(h.calls.deleted.includes('finished'));
});

test('leaving the processing page while starting the service skips uploads until returning',async()=>{
  let page='process';const gate=deferred();
  const h=processingHarness({currentPage:()=>page,ensureService:()=>gate.promise});
  await h.enableGlow();page='stack';h.ui.pageChanged();gate.resolve();await h.flush();
  assert.equal(h.calls.uploads.length,0);assert.equal(h.calls.jobs.length,0);
  page='process';h.ui.pageChanged();await h.tick(180);
  assert.equal(h.calls.uploads.length,1);assert.equal(h.calls.jobs.length,1);
  h.finish('job1');await h.tick(150);
  assert.match(h.elements.get('processPreviewHint').textContent,/已更新/);
});

test('a full layer upload finishing after page exit stays reusable without starting obsolete work',async()=>{
  let page='process';const h=processingHarness({currentPage:()=>page}),gate=deferred(),upload=h.host.upload;
  h.host.upload=async(...args)=>{const result=await upload(...args);await gate.promise;return result;};
  await h.enableGlow();page='stack';h.ui.pageChanged();gate.resolve();await h.flush();
  assert.equal(h.calls.jobs.length,0);assert.equal(h.images.has('input1'),true);
  assert.deepEqual(h.calls.deleted,[]);
  page='process';h.ui.pageChanged();await h.tick(180);
  assert.equal(h.calls.uploads.length,1);assert.equal(h.calls.jobs[0].request.image,'input1');
  h.finish('job1');await h.tick(150);assert.deepEqual(h.calls.unsafeDeletes,[]);
});

test('a layer upload completing off-page does not overwrite another tool progress',async()=>{
  let page='process';const progress=[],gate=deferred();
  const h=processingHarness({currentPage:()=>page,report:x=>progress.push(x)}),upload=h.host.upload;
  h.host.upload=async(...args)=>{args[3](.1);const result=await upload(...args);await gate.promise;args[3](1);return result;};
  await h.enableGlow();assert.deepEqual(progress,[.1]);
  page='stack';h.ui.pageChanged();gate.resolve();await h.flush();
  assert.deepEqual(progress,[.1]);assert.equal(h.calls.jobs.length,0);assert.equal(h.images.has('input1'),true);
  page='process';h.ui.pageChanged();await h.tick(180);
  assert.equal(h.calls.uploads.length,1);h.finish('job1');await h.tick(150);
  assert.ok(progress.includes(.25),'Current processing still reports progress');
});

test('a superseded native preview write does not report progress on another page',async()=>{
  let page='process';const progress=[],gate=deferred();
  const h=processingHarness({currentPage:()=>page,report:x=>progress.push(x)});
  h.start();await h.flush();const native=h.host.canvasStarPreview;
  h.host.canvasStarPreview=async(...args)=>{
    args[6](.1);await gate.promise;args[6](1);
    if(!args[7]()){const error=new Error('Superseded');error.stale=true;throw error;}
    return native(...args);
  };
  h.emit('processBlend','change','lighten');await h.flush();assert.deepEqual(progress,[.1]);
  page='stack';h.ui.pageChanged();gate.resolve();await h.flush();
  assert.deepEqual(progress,[.1]);
  page='process';h.ui.pageChanged();await h.flush();assert.deepEqual(progress,[.1,.1,1]);
});

test('direct execution still reports upload progress while automatic preview is paused',async()=>{
  const progress=[],h=processingHarness({report:x=>progress.push(x)}),upload=h.host.upload;
  h.host.upload=async(...args)=>{args[3](.5);return upload(...args);};
  h.start();h.elements.get('glowEnabled').checked=true;
  await h.emit('processExecute','click');assert.ok(progress.includes(.5));assert.equal(h.calls.outputs.length,1);
});

test('a task id arriving after page exit is canceled without reporting progress on another page',async()=>{
  let page='process';const h=processingHarness({currentPage:()=>page}),gate=deferred();
  h.createGate=gate;h.cancelDelayed=true;await h.enableGlow();
  page='stack';h.ui.pageChanged();const statusCount=h.calls.status.length;
  gate.resolve();await h.flush();
  assert.equal(h.jobs.get('job1').cancel,true);
  assert.equal(h.calls.status.length,statusCount);assert.equal(h.images.has('input1'),true);
  assert.equal(h.calls.jobs.length,1);
  h.finish('job1','canceled');await h.tick(150);await h.tick(180);
  assert.equal(h.calls.jobs.length,1);assert.deepEqual(h.calls.unsafeDeletes,[]);
  page='process';h.ui.pageChanged();await h.tick(180);
  assert.equal(h.calls.jobs.length,2);assert.equal(h.calls.uploads.length,1);
  h.finish('job2');await h.tick(150);
});

test('a task completing before page-exit cancellation is discarded and returning restarts automatically',async()=>{
  let page='process';const h=processingHarness({currentPage:()=>page}),gate=deferred();
  h.pollGate=gate;await h.enableGlow();h.finish('job1');
  page='stack';h.ui.pageChanged();const displayed=h.calls.native.length,statusCount=h.calls.status.length;
  gate.resolve();await h.flush();await h.tick(180);
  assert.equal(h.images.has('resultjob1'),false);assert.equal(h.images.has('input1'),true);
  assert.equal(h.calls.native.length,displayed);assert.equal(h.calls.status.length,statusCount);
  page='process';h.ui.pageChanged();await h.tick(180);
  assert.equal(h.calls.jobs.length,2);assert.equal(h.calls.uploads.length,1);
  h.finish('job2');await h.tick(150);
  assert.match(h.elements.get('processPreviewHint').textContent,/已更新/);
});

test('an old processing error arriving after page exit does not overwrite another tool status',async()=>{
  let page='process';const h=processingHarness({currentPage:()=>page}),gate=deferred();
  h.pollGate=gate;await h.enableGlow();
  page='stack';h.ui.pageChanged();
  h.jobs.get('job1').state='error';h.jobs.get('job1').error='Old page failure';
  const statusCount=h.calls.status.length;
  gate.resolve();await h.flush();
  assert.equal(h.calls.status.length,statusCount);assert.deepEqual(h.calls.unsafeDeletes,[]);
  page='process';h.ui.pageChanged();h.emit('process_glow_strength_range','input',2);await h.tick(180);
  assert.equal(h.calls.jobs.length,2);assert.equal(h.calls.uploads.length,1);
  h.finish('job2');await h.tick(150);
  assert.match(h.elements.get('processPreviewHint').textContent,/已更新/);
});

test('page exit while old native readers finish skips the next source upload',async()=>{
  let page='process';const h=processingHarness({currentPage:()=>page}),gate=deferred(),native=h.host.canvasStarPreview;
  await h.enableGlow();h.finish('job1');await h.tick(150);
  h.host.canvasStarPreview=async(...args)=>{
    await gate.promise;
    if(!args[7]()){const error=new Error('Superseded');error.stale=true;throw error;}
    return native(...args);
  };
  h.emit('processBackground','change',13);await h.flush();
  h.emit('processSource','change',12);await h.tick(180);
  page='stack';h.ui.pageChanged();gate.resolve();await h.flush();
  assert.equal(h.calls.uploads.length,1);assert.equal(h.calls.jobs.length,1);
  assert.deepEqual(h.calls.deleted,['resultjob1','input1']);assert.deepEqual(h.calls.unsafeDeletes,[]);
  page='process';h.ui.pageChanged();await h.tick(180);
  assert.equal(h.calls.uploads.length,2);assert.equal(h.calls.uploads[1].layerID,12);
  h.finish('job2');await h.tick(150);
});

test('an upload waiting to enter the modal callback checks the page before reading pixels',async()=>{
  let page='process';const h=processingHarness({currentPage:()=>page}),gate=deferred();
  h.host.core.executeAsModal=async action=>{await gate.promise;return action({});};
  const upload=h.host.upload;
  h.host.upload=async(...args)=>h.host.core.executeAsModal(()=>{
    if(!args[4].current()) throw Object.assign(Error('stale'),{stale:true});
    return upload(...args);
  });
  await h.enableGlow();page='stack';h.ui.pageChanged();gate.resolve();await h.flush();
  assert.equal(h.calls.uploads.length,0);assert.equal(h.calls.jobs.length,0);
  page='process';h.ui.pageChanged();await h.tick(180);
  assert.equal(h.calls.uploads.length,1);assert.equal(h.calls.jobs.length,1);
  h.finish('job1');await h.tick(150);
  assert.match(h.elements.get('processPreviewHint').textContent,/已更新/);
});

test('star reads continue across slider changes but drop a different source before submitting',async()=>{
  for(const change of ['strength','source','history']) {
    const h=processingHarness(),gate=deferred(),upload=h.host.upload;
    h.host.upload=async(...args)=>{
      const snapshot=args[4];
      await gate.promise;
      if(!snapshot.current() || snapshot.history!==h.doc.activeHistoryState.id)
        throw Object.assign(Error('stale'),{stale:true});
      return upload(...args);
    };
    await h.enableGlow();
    if(change==='strength')h.emit('process_glow_strength_range','input',2);
    if(change==='source')h.emit('processSource','change',13);
    if(change==='history')h.doc.activeHistoryState.id++;
    gate.resolve();await h.flush();
    assert.equal(h.calls.jobs.length,0);
    assert.equal(h.calls.uploads.length,change==='strength'?1:0);
    await h.tick(180);assert.equal(h.calls.jobs.length,1);assert.equal(h.calls.uploads.length,1);
    assert.equal(h.calls.uploads[0].layerID,change==='source'?13:11);
    if(change==='strength')assert.equal(h.calls.jobs[0].request.settings.glow.strength,2);
    h.finish('job1');await h.tick(150);
    assert.match(h.elements.get('processPreviewHint').textContent,/已更新/);
  }
});
