const test=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const manifest=require('../plugin/manifest.json');

const plain=value=>JSON.parse(JSON.stringify(value));
function panel(options={}) {
  const elements=new Map(),events=new Map(),intervals=new Map(),timeouts=new Map();
  const calls={requests:[],launch:[],external:[],writes:[],errors:[],uploads:0,pause:0,resume:0,pages:0,sync:[]};
  function element(tag='') {
    const classes=new Set((tag.match(/class="([^"]*)"/)?.[1]||'').split(' '));
    const listeners=new Map(),attributes=new Map(),menu={children:[],appendChild(child){this.children.push(child);},set innerHTML(value){this.children=[];}};
    return {value:tag.match(/ value="([^"]+)"/)?.[1]??'',checked:tag.includes(' checked'),selectedIndex:0,disabled:false,tag:tag.match(/^<([^\s>]+)/)?.[1],
      set id(id){elements.set(id,this);},appendChild(){},set innerHTML(source){parse(source);},
      classList:{add:name=>classes.add(name),remove:name=>classes.delete(name),contains:name=>classes.has(name),
        toggle(name,on){if(on===undefined)on=!classes.has(name);on?classes.add(name):classes.delete(name);}},
      parentElement:{style:{}},setAttribute:(name,value)=>attributes.set(name,value),attributes,menu,
      querySelector:()=>menu,addEventListener(name,action){if(!listeners.has(name))listeners.set(name,[]);listeners.get(name).push(action);},listeners};
  }
  function parse(source) {
    for(const match of source.matchAll(/<[^>]+id="([^"]+)"[^>]*>/g)) elements.set(match[1],element(match[0]));
  }
  parse(fs.readFileSync('plugin/index.html','utf8'));
  const get=id=>{assert.ok(elements.has(id),'HTML element '+id);return elements.get(id);};
  const layer={id:11,name:'Original',blendMode:'normal'};
  const doc={id:7,width:6000,height:4000,bitsPerChannel:options.bits||16,title:'Test',layers:[layer],activeLayers:[layer],activeHistoryState:{id:1}};
  const h={get,calls,doc,healthFailures:options.healthFailures||0,online:options.online!==false,
    launchError:options.launchError||'',chosenFile:null,fileGate:null,previewID:null,modalBusy:false,
    modelError:options.modelError,modelInfo:options.modelInfo||{modern:true,license:'Terms',license_sha256:'revision-1',installation:{ready:true,modelPath:'model'}},
    candidate:options.candidate||{executable:null}};
  const host={app:{documents:options.noDocument?[]:[doc],activeDocument:options.noDocument?null:doc},constants:{BitsPerChannelType:{EIGHT:8,SIXTEEN:16,THIRTYTWO:32},BlendMode:{LINEARDODGE:'linearDodge',LINEARLIGHT:'linearLight'}},
    documentInfo:doc=>doc,layers:doc=>doc.layers.map(layer=>({id:layer.id,name:layer.name,layer})),
    closeFloatPreview:async()=>{},
    skyVisibility:()=>'',starEncoding:(doc,layer)=>doc.bitsPerChannel===32?'signed':layer?.blendMode==='linearLight'?'gray':'black',
    starBlendModes:doc=>doc.bitsPerChannel===32?['normal','lighten','linearDodge']:['normal','lighten','screen','linearDodge','linearLight'],
    core:{executeAsModal:async action=>action({})},transaction:async(doc,name,action)=>action({}),
    upload:async(doc,layer)=>{calls.uploads++;return {id:'input',width:doc.width,height:doc.height,size:doc.bitsPerChannel,components:4,name:layer.name,docID:doc.id,layerID:layer.id};},
    write:async(doc,key,meta,name)=>{const layer={id:20+doc.layers.length,name,visible:true};doc.layers.unshift(layer);doc.activeHistoryState.id++;return layer;},
    setStarBlendMode:(layer,mode)=>{layer.blendMode=mode;}};
  h.host=host;
  h.health=options.health || {ok:true,version:manifest.version,session:'worker1'};
  const settings={name:'model-settings.json',read:async()=>JSON.stringify(options.saved||{executable:'D:\\engine\\starnet2.exe',stride:1,decomposition:0}),
    write:async value=>calls.writes.push(JSON.parse(value))};
  const storage={getDataFolder:async()=>({getEntries:async()=>options.fresh?[]:[settings],createFile:async()=>settings}),
    getFileForOpening:async()=>{if(h.fileGate)await h.fileGate;return h.chosenFile;}};
  const processUI={updateActions(){},serviceSession:id=>{h.session=id;},pause:async()=>{calls.pause++;},resume:()=>{calls.resume++;},
    photoSettings:()=>h.starSettings,changePhoto:saved=>{h.starSettings=saved;},
    ownsPreview:(tab,doc)=>tab?.id===h.previewID && doc.id===(h.previewSource??h.doc.id) && !tab.changed,
    cloudApplied:(doc,layer)=>doc.id===h.doc.id && layer.id===h.skyCopyID,
    confirmedInputs:id=>id===h.pair?.docID?h.pair:null,previewSourceFor:id=>h.previewSources?.get(id),
    isModalBusy:()=>h.modalBusy,previewDocumentID:()=>h.previewID,previewSourceID:()=>h.previewSource??h.doc.id,pageChanged:()=>{calls.pages++;},
    forgetClosedPreview(){h.previewChecks=(h.previewChecks||0)+1;},
    sync:(next,old)=>calls.sync.push({next:plain(next),old:plain(old)})};
  let stackSetups=0,processSetups=0,prepareSetups=0;
  const context={module:{exports:{}},ArrayBuffer,btoa,
    console:{log(){},error:(...args)=>calls.errors.push(args)},
    document:{getElementById:get,createElement:()=>element(),
      querySelectorAll:()=>[...elements.values()].filter(e=>['button','input','sp-picker'].includes(e.tag)),
      addEventListener:(name,action)=>events.set(name,action)},
    setInterval:(action,delay)=>{intervals.set(delay,action);return delay;},
    setTimeout:(action,delay)=>{timeouts.set(delay,action);return delay;},
    clearTimeout:delay=>timeouts.delete(delay),
    fetch:async(url,requestOptions)=>{
      const route=new URL(url).pathname;
      calls.requests.push({route,options:plain(requestOptions)});
      if(route==='/health' && (!h.online || h.healthFailures-->0))throw new Error('connection refused');
      if(route==='/health')return {ok:h.health.ok,status:h.health.ok?200:403,json:async()=>h.health};
      if(route==='/starnet-info' && h.modelError)throw new Error(h.modelError);
      if(route==='/starnet-discover' && h.discoveryGate)await h.discoveryGate;
      if(route==='/jobs')h.jobRequest=JSON.parse(requestOptions.body);
      const data=route==='/starnet-info'?(options.infoByPath?.[JSON.parse(requestOptions.body).executable]||h.modelInfo):route==='/starnet-discover'?h.candidate:{ok:true};
      return {ok:true,json:async()=>route==='/jobs'?{id:'extract-job'}:route==='/jobs/extract-job'?(h.jobState || {state:'done',progress:1,result:{background:'bg',stars:'stars',provider:'test',starEncoding:h.jobRequest.preserveModelBackground?h.jobRequest.starEncoding:'black'}}):data};
    },
    require:name=>{
      if(options.livePages && ['./star-processing.js','./sky-detail.js','./background.js','./background-denoise.js','./sky-color.js'].includes(name)) {
        const page={...context,module:{exports:{}}};
        vm.runInNewContext(fs.readFileSync('plugin/'+name,'utf8'),page);
        return {setup:args=>{
          if(name==='./star-processing.js')h.processOptions=args;
          return page.module.exports.setup(args);
        }};
      }
      if(name==='./star-parameters.json')return require('../plugin/star-parameters.json');
      if(name==='./host.js')return host;
      if(name==='./manifest.json')return manifest;
      if(name==='./bridge.json')return {url:'http://127.0.0.1:8765',token:'test-token',launcher:'D:\\StarStudio\\Start.exe',starnet:'D:\\engine\\starnet2.exe'};
      if(name==='uxp')return {storage:{localFileSystem:storage},shell:{openPath:async(...args)=>{calls.launch.push(args);
        if(options.launchGate)await options.launchGate;
        return h.launchError;},
        openExternal:async(...args)=>{calls.external.push(args);return h.externalError||'';}}};
      if(name==='./stack.js')return {setup:options=>{stackSetups++;h.stackOptions=options;return {updateActions(){}};}};
      if(name==='./frame-panel.js')return {setup:options=>{h.frameOptions=options;return {updateLayers(){},updateActions(){},isRendering:()=>false,checkPreview(){},previewSourceID:()=>h.doc.id,previewDocumentID:()=>h.framePreviewID};}};
      if(name==='./linear-preparation.js')return {setup:options=>{prepareSetups++;h.prepareOptions=options;return {updateActions(){},setLastMaster:(file,format)=>{h.lastMaster={file,format};}};}};
      if(name==='./background.js')return {setup:options=>{h.backgroundOptions=options;return {updateActions(){},sync(){},previewSourceID:()=>h.doc.id,previewDocumentID:()=>h.backgroundPreviewID};}};
      if(name==='./sky-detail.js')return {setup:options=>{h.detailOptions=options;return {
        photoSettings:()=>h.detailSettings,changePhoto:(id,saved)=>{h.detailOwner=id;h.detailSettings=saved;},
        isDetachedPreview:id=>h.detachedCloud===id,
        ownsPreview:(tab,doc)=>tab?.id===h.detailPreviewID && doc.id===h.doc.id && !tab.changed,
        updateActions(){h.detailChecks=(h.detailChecks||0)+1;},previewSourceID:()=>h.doc.id,previewDocumentID:()=>h.detailPreviewID};}};
      if(name==='./protected-stretch.js')return {setup:options=>{h.stretchOptions=options;return {updateActions(){},previewSourceID:()=>h.doc.id,previewDocumentID:()=>h.stretchPreviewID,setLastPrepared:file=>{h.lastPrepared=file;}};}};
      if(name==='./star-processing.js')return {setup:options=>{processSetups++;h.processOptions=options;return processUI;}};
      if(name==='./protection-masks.js')return {setup:options=>{h.maskOptions=options;return {updateActions(){},sync(){}};}};
      if(name==='./sky-color.js')return {setup:options=>{h.colorOptions=options;return {updateActions(){},sourceChanged(){},sync(){},previewSourceID:()=>h.doc.id,previewDocumentID:()=>h.colorPreviewID};}};
      if(name==='./background-denoise.js')return {setup:options=>{h.denoiseOptions=options;return {updateActions(){},sourceChanged(){},sync(){},previewSourceID:()=>h.doc.id,previewDocumentID:()=>h.denoisePreviewID};}};
      if(name==='./residual-compare.js')return {setup:options=>{h.residualOptions=options;return {updateActions(){},sync(){},previewSourceID:id=>id===h.residualPreviewID?h.doc.id:undefined,isPreview:id=>id===h.residualPreviewID};}};
      throw new Error('Unexpected require '+name);
    }
  };
  // Execute the complete entry point, including setup, event bindings and timers.
  vm.runInNewContext(fs.readFileSync('plugin/main.js','utf8'),context);
  h.api=context.module.exports.api;
  h.setups=()=>({stack:stackSetups,process:processSetups,prepare:prepareSetups});
  h.settle=()=>new Promise(setImmediate);
  h.emit=async(id,event='click')=>{for(const listener of get(id).listeners.get(event)||[])await listener();};
  h.command=async commandId=>{events.get('uxpcommand')({commandId});await h.settle();};
  h.tick=async delay=>{assert.ok(intervals.has(delay));intervals.get(delay)();await h.settle();};
  h.timeout=async delay=>{assert.ok(timeouts.has(delay));const action=timeouts.get(delay);timeouts.delete(delay);action();await h.settle();};
  return h;
}

test('job error keeps the exact failed stack file and partial alignment records',async()=>{
  const h=panel();await h.settle();
  h.jobState={state:'error',progress:.4,error:'matching failed',failedFile:'D:\\input\\bad.NEF',
    alignment:[{file:'D:\\input\\ok.NEF',matches:14,rms:.2}]};
  await assert.rejects(h.stackOptions.job({op:'stack'}),error=>{
    assert.equal(error.message,'matching failed');assert.equal(error.failedFile,h.jobState.failedFile);
    assert.deepEqual(plain(error.alignment),h.jobState.alignment);return true;
  });
});

for(const op of ['stackInspect','stack','stackCrop','backgroundFit','denoiseFit','colorFit','maskGenerate'])test(op+' releases a complete report only after receiving it',async()=>{
  const h=panel();await h.settle();
  h.jobState={state:'running',progress:.3};
  const pending=h.stackOptions.job({op});await h.settle();
  const releases=()=>h.calls.requests.filter(r=>r.route==='/jobs/extract-job/release');
  assert.equal(releases().length,0);
  h.jobState={state:'done',progress:1,result:op.endsWith('Fit')?{samplingPreview:'samples'}:{image:'keep',preview:'full preview',quality:{png:'coverage'}}};
  await h.timeout(700);
  assert.deepEqual(await pending,h.jobState.result);
  assert.equal(releases().length,1);assert.equal(releases()[0].options.method,'POST');
  assert.equal(h.calls.requests.some(r=>r.route==='/images/keep'),false);
});

test('ongoing stack cancellation remains visible while a running read finishes',async()=>{
  const h=panel();await h.settle();
  h.jobState={state:'running',progress:.4,cancel:true,message:'正在读取'};
  const pending=assert.rejects(h.stackOptions.job({op:'stack'}),error=>error.jobState==='canceled');await h.settle();
  assert.match(h.get('status').textContent,/正在取消/);
  h.jobState={state:'canceled',progress:.4};
  await h.timeout(700);
  await pending;
});

test('explicit star and cloud tab clicks show the existing matching canvas without taking focus from the source',async()=>{
  const h=panel();await h.settle();
  const stars={id:h.previewID=90,zoom:200},cloud={id:h.detailPreviewID=91,zoom:50};
  h.host.app.documents.push(stars,cloud);
  h.host.app.activeDocument=cloud;
  for(const page of ['processTab','backgroundTab','processTab']) {
    await h.emit(page);
    assert.equal(h.host.app.activeDocument,page==='processTab'?stars:cloud);
  }
  h.host.app.activeDocument=h.doc;await h.tick(800);await h.emit('backgroundTab');
  assert.equal(h.host.app.activeDocument,h.doc);
  assert.equal(stars.zoom,200);assert.equal(cloud.zoom,50);
  assert.equal(h.calls.uploads,0);assert.equal(h.host.app.documents.length,3);
});

test('a preview switch cannot cross projects, edited or closed tabs, or a newer Photoshop selection',async()=>{
  for(const change of ['other','edited','saved','source','closed','switched','canceled','hidden','rejected']) {
    const h=panel();await h.settle();
    const stars={id:h.previewID=90},cloud={id:h.detailPreviewID=91},other={...h.doc,id:9};
    h.host.app.documents.push(stars,cloud,other);h.host.app.activeDocument=cloud;
    if(change==='other') h.previewSource=other.id;
    if(change==='edited') cloud.changed=true;
    if(change==='saved') stars.changed=true;
    if(change==='source') h.host.app.documents.shift();
    h.host.core.executeAsModal=async action=>{
      if(change==='rejected') throw Error('Photoshop 正忙');
      if(change==='closed') h.host.app.documents.splice(1,1);
      if(change==='switched') h.host.app.activeDocument=other;
      if(change==='hidden') await h.command('uxphidepanel');
      return action({isCancelled:change==='canceled'});
    };
    await h.emit('processTab');
    assert.equal(h.host.app.activeDocument,change==='switched'?other:cloud,change);
    if(change==='rejected') assert.match(h.get('status').textContent,/手动切到.*正忙/);
    if(change==='edited') assert.match(h.get('status').textContent,/未切换/);
    assert.equal(h.calls.uploads,0);
  }
});

test('the existing document timer notices a closed star preview from the cloud page too',async()=>{
  const h=panel();await h.settle();await h.emit('backgroundTab');
  h.previewID=90;
  const checks=h.previewChecks || 0;
  await h.tick(800);
  assert.equal(h.previewChecks,checks+1);
});

test('manual focus between the star and cloud previews refreshes cloud apply state, without switching back',async()=>{
  const h=panel();await h.settle();
  const stars={id:h.previewID=90},cloud={id:h.detailPreviewID=91};
  h.host.app.documents.push(stars,cloud);h.host.app.activeDocument=cloud;
  await h.emit('backgroundTab');
  let expected=h.detailChecks;
  for(const front of [stars,cloud]) {
    h.host.app.activeDocument=front;await h.tick(800);
    assert.equal(h.detailChecks,++expected);
    assert.equal(h.host.app.activeDocument,front);
    await h.tick(800);assert.equal(h.detailChecks,expected);
  }
  assert.equal(h.calls.uploads,0);
});

test('hiding the panel leaves processing and ignores document changes until shown again',async()=>{
  const h=panel();await h.settle();await h.emit('processTab');
  await h.tick(800);
  assert.ok(h.previewChecks);
  const checks=h.previewChecks;
  const changes=h.calls.pages,sync=h.calls.sync.length;
  await h.command('uxphidepanel');
  assert.equal(h.processOptions.currentPage(),null);
  assert.equal(h.calls.pages,changes+1);
  h.doc.activeHistoryState.id++;
  await h.tick(800);
  assert.equal(h.previewChecks,checks);
  assert.equal(h.calls.sync.length,sync);
  await h.command('uxpshowpanel');
  assert.equal(h.processOptions.currentPage(),'process');
  assert.equal(h.calls.sync.length,sync+1);
});

test('closing a detail tab refreshes its controls even when the original history is unchanged',async()=>{
  const h=panel();await h.settle();await h.emit('backgroundTab');
  assert.equal(typeof h.detailOptions.ensureService,'function');
  h.detailPreviewID=77;h.host.app.documents.push({id:77});h.host.app.activeDocument=h.host.app.documents[1];
  await h.tick(800);
  const before=h.detailChecks;
  h.host.app.documents.pop();h.host.app.activeDocument=h.doc;
  await h.tick(800);
  assert.equal(h.detailChecks,before+1);
});

test('the full panel starts on stack, restores model settings, and leaves star/background selection to the user',async()=>{
  const h=panel();await h.settle();
  assert.deepEqual(h.setups(),{stack:1,process:1,prepare:1});assert.equal(h.calls.launch.length,0);
  assert.equal(h.get('stackPage').classList.contains('active'),true);
  assert.equal(h.get('processSource').selectedIndex,0);assert.equal(h.get('processBackground').selectedIndex,0);
  assert.equal(h.processOptions.value('processSource'),null);assert.equal(h.processOptions.value('processBackground'),null);
  assert.equal(h.get('stride').selectedIndex,1);assert.equal(h.get('executable').value,'D:\\engine\\starnet2.exe');
  assert.equal(h.get('extract').disabled,false);assert.match(h.get('documentName').textContent,/6000 × 4000/);
  assert.equal(h.calls.pause,h.calls.resume);assert.equal(h.calls.requests[0].options.headers['X-Star-Token'],'test-token');
  for(const page of ['separate','process','prepare','stack']) {
    await h.emit(page+'Tab');
    for(const name of ['stack','prepare','separate','process','background']) {
      assert.equal(h.get(name+'Page').classList.contains('active'),name===page);
      if(name!=='prepare')assert.equal(h.get(name+'Tab').attributes.get('aria-selected'),String(name===(page==='prepare'?'stack':page)));
    }
  }
  assert.equal(h.calls.pages,4);
  assert.ok(h.calls.requests.every(request=>['/health','/starnet-info'].includes(request.route)));
});

test('four main tabs retain secondary tools and keep the stage selector near developed inputs',async()=>{
  const h=panel();await h.settle();
  const html=fs.readFileSync('plugin/index.html','utf8');
  assert.deepEqual([...html.matchAll(/<button id="(\w+)"[^>]*role="tab"/g)].map(m=>m[1]),
    ['stackTab','separateTab','processTab','backgroundTab']);
  const ids=[...html.matchAll(/ id="([^"]+)"/g)].map(m=>m[1]);assert.equal(ids.length,new Set(ids).size);
  const open=id=>h.get(id).classList.contains('expanded');
  assert.ok(!open('photoStageRow') && !open('linearSettings') && !open('startSettings'));
  await h.emit('linearOptions');assert.ok(open('linearSettings'));
  for(const page of ['prepare','stretch']){
    await h.emit(page+'Tab');assert.ok(h.get(page+'Page').classList.contains('active'));
    await h.emit(page+'Back');assert.ok(h.get('stackPage').classList.contains('active'));
  }
  await h.emit('backgroundTab');assert.ok(open('photoStageRow') && open('detailSettings'));
  assert.ok(!open('backgroundAdvancedSettings'));
  await h.emit('backgroundAdvancedOptions');assert.ok(open('backgroundAdvancedSettings'));
  await h.emit('processTab');assert.ok(!open('photoStageRow'));
  assert.ok(h.get('panelLayout').classList.contains('withProcessBar'));
  const controls=html.slice(html.indexOf('id="processBar"'),html.indexOf('<script'));
  for(const id of ['processPreviewHint','processOriginal','processExecute'])assert.ok(controls.includes('id="'+id+'"'));
  assert.ok(html.indexOf('id="processBar"')>html.indexOf('id="startSettings"'));
  await h.emit('separateTab');assert.ok(open('photoStageRow'));
  assert.ok(!h.get('panelLayout').classList.contains('withProcessBar'));
});

test('background preview remains associated with its source and an applied copy is marked developed',async()=>{
  const h=panel();await h.settle();await h.emit('backgroundTab');
  assert.equal(h.get('backgroundPage').classList.contains('active'),true);
  assert.equal(h.backgroundOptions.stage(h.doc),'unknown');
  const source=h.doc;h.backgroundPreviewID=88;h.host.app.documents.push({id:88});h.host.app.activeDocument=h.host.app.documents[1];
  await h.tick(800);assert.match(h.get('documentName').textContent,/Test/);
  const result={...source,id:99,title:'corrected'};h.host.app.documents.push(result);h.host.app.activeDocument=result;
  h.backgroundOptions.onApplied(result);assert.equal(h.backgroundOptions.stage(result),'developed');
  assert.match(h.get('documentName').textContent,/corrected/);
});

test('residual snapshots remain excluded as sources and repair output retains its source stage',async()=>{
  const h=panel();await h.settle();h.get('photoStage').selectedIndex=1;await h.emit('photoStage','change');
  h.residualPreviewID=88;h.host.app.documents.push({id:88});h.host.app.activeDocument=h.host.app.documents.at(-1);
  await h.tick(800);assert.match(h.get('documentName').textContent,/Test/);
  const repair={...h.doc,id:99,title:'Repair'};h.host.app.documents.push(repair);h.host.app.activeDocument=repair;
  h.residualOptions.onOpened(repair,h.doc);assert.equal(h.get('photoStage').selectedIndex,1);assert.match(h.get('documentName').textContent,/Repair/);
});

test('T4 hands the saved copy to T6 explicitly and stretch output stages distinguish identity from nonlinear',async()=>{
  const h=panel();await h.settle();await h.emit('stretchTab');assert.equal(h.get('stretchPage').classList.contains('active'),true);
  const file={name:'prepared.tif'};h.prepareOptions.onPrepared(file);assert.equal(h.lastPrepared,file);
  const source={...h.doc,id:80,title:'Temporary prepared source',bitsPerChannel:32};h.host.app.documents.push(source);h.host.app.activeDocument=source;
  h.stretchOptions.onSource(source);assert.equal(h.get('photoStage').selectedIndex,2);
  const result={...source,id:81,title:'Stretched result'};h.host.app.documents.push(result);h.host.app.activeDocument=result;
  h.stretchOptions.onApplied(result,true);assert.equal(h.get('photoStage').selectedIndex,1);
  h.stretchOptions.onApplied(result,false);assert.equal(h.get('photoStage').selectedIndex,2);
});

test('display-only T6 preview cannot enter the developed-photo extraction route',async()=>{
  const h=panel({saved:{executable:'D:\\engine\\starnet2.exe',acceptedLicenses:['revision-1'],stride:0,decomposition:0}});await h.settle();
  h.stretchOptions.onSource(h.doc);h.stretchPreviewID=88;const preview={id:88};h.host.app.documents.push(preview);h.host.app.activeDocument=preview;
  await h.tick(800);await h.emit('extract');assert.match(h.get('status').textContent,/线性堆栈母版/);
  assert.ok(!h.calls.requests.some(r=>r.route==='/jobs'));assert.equal(h.get('photoStage').selectedIndex,2);
});

test('start guidance offers a current-photo path without forcing a stack and works without a document',async()=>{
  const h=panel({noDocument:true,saved:{executable:'',stride:0,decomposition:0}});await h.settle();
  assert.equal(h.get('startCurrent').disabled,true);assert.equal(h.get('photoStage').disabled,true);
  assert.match(h.get('inputHint').textContent,/尚未打开照片/);
  await h.emit('startStack');assert.equal(h.get('stackPage').classList.contains('active'),true);
  h.host.app.documents=[h.doc];h.host.app.activeDocument=h.doc;await h.tick(800);
  assert.equal(h.get('startCurrent').disabled,false);await h.emit('startCurrent');
  assert.equal(h.get('separatePage').classList.contains('active'),true);
  assert.equal(h.get('photoStage').selectedIndex,0);
  await h.emit('startOptions');assert.equal(h.get('startSettings').classList.contains('expanded'),true);
  await h.emit('startOptions');assert.equal(h.get('startSettings').classList.contains('expanded'),false);
});

test('linear preparation has a file workflow without a document and successful copies retain the linear stage',async()=>{
  const h=panel({noDocument:true});await h.settle();await h.emit('prepareTab');
  assert.equal(h.get('preparePage').classList.contains('active'),true);
  assert.match(h.get('status').textContent,/线性TIFF母版/);
  const file={name:'stack.tif',nativePath:'D:\\stack.tif'};
  h.stackOptions.onSaved(file,'tiff32');assert.equal(h.lastMaster.file,file);assert.equal(h.lastMaster.format,'tiff32');
  const prepared={...h.doc,id:9,title:'Prepared linear',bitsPerChannel:32};
  h.host.app.documents.push(prepared);h.host.app.activeDocument=prepared;
  h.prepareOptions.onOpened(prepared);
  assert.equal(h.get('photoStage').selectedIndex,2);
  assert.equal(h.get('processSource').selectedIndex,0);
  assert.equal(h.get('processBackground').selectedIndex,0);
});

test('stage confirmation belongs to the source document and is never inferred from bit depth or a preview',async()=>{
  const h=panel();await h.settle();h.get('photoStage').selectedIndex=1;await h.emit('photoStage','change');
  const other={...h.doc,id:8,title:'Linear master',bitsPerChannel:32};h.host.app.documents.push(other);h.host.app.activeDocument=other;
  await h.tick(800);assert.equal(h.get('photoStage').selectedIndex,0);
  h.get('photoStage').selectedIndex=2;await h.emit('photoStage','change');
  h.previewID=90;h.host.app.documents.push({id:90});h.previewSource=other.id;h.host.app.activeDocument={id:90};await h.tick(800);
  assert.equal(h.get('photoStage').selectedIndex,2);assert.match(h.get('inputHint').textContent,/来源：Linear master.*临时预览/);
  h.host.app.activeDocument=h.doc;await h.tick(800);assert.equal(h.get('photoStage').selectedIndex,1);
});

for(const preferred of [0,1]) test('visiting a 32-bit master preserves the regular separation choice '+preferred,async()=>{
  const h=panel({saved:{executable:'engine.exe',acceptedLicenses:['revision-1'],stride:0,decomposition:1-preferred}});
  await h.settle();await h.emit('separateTab');
  h.get('decomposition').selectedIndex=preferred;await h.emit('decomposition','change');
  const master={...h.doc,id:8,bitsPerChannel:32};h.host.app.documents.push(master);
  h.host.app.activeDocument=master;await h.tick(800);
  assert.equal(h.get('decomposition').selectedIndex,1);assert.equal(h.get('decomposition').disabled,true);
  h.get('stride').selectedIndex=2;await h.emit('stride','change');await h.settle();
  assert.equal(h.calls.writes.at(-1).decomposition,preferred);
  h.host.app.activeDocument=h.doc;await h.tick(800);
  assert.equal(h.get('decomposition').selectedIndex,preferred);assert.equal(h.get('decomposition').disabled,false);
  h.get('photoStage').selectedIndex=1;await h.emit('photoStage','change');await h.emit('extract');
  assert.equal(h.jobRequest.mode,preferred?'add':'screen');
});

for(const preferred of [0,1]) test('starting with a float document keeps the saved regular separation choice '+preferred,async()=>{
  const h=panel({bits:32,saved:{executable:'engine.exe',stride:0,decomposition:preferred}});
  await h.settle();
  assert.equal(h.get('decomposition').disabled,true);
  assert.equal(h.get('decomposition').selectedIndex,1);
  h.get('stride').selectedIndex=1;await h.emit('stride','change');await h.settle();
  assert.equal(h.calls.writes.at(-1).decomposition,preferred);
  h.doc.bitsPerChannel=16;await h.tick(800);
  assert.equal(h.get('decomposition').disabled,false);
  assert.equal(h.get('decomposition').selectedIndex,preferred);
});

test('unconfirmed and linear inputs stop extraction before image upload with concrete next steps',async()=>{
  const h=panel({saved:{executable:'D:\\engine\\starnet2.exe',acceptedLicenses:['revision-1']}});await h.settle();
  await h.emit('separateTab');
  assert.match(h.get('stageHint').textContent,/DNG.*Camera Raw.*已显影照片/);
  await h.emit('extract');assert.match(h.get('status').textContent,/照片阶段.*已显影/);
  h.get('photoStage').selectedIndex=2;await h.emit('photoStage','change');
  assert.match(h.get('stageHint').textContent,/母版.*副本/);
  await h.emit('extract');
  assert.match(h.get('status').textContent,/保留母版.*副本/);
  h.get('photoStage').selectedIndex=1;await h.emit('photoStage','change');
  assert.doesNotMatch(h.get('status').textContent,/保留母版/);
  assert.match(h.get('stageHint').textContent,/原图层/);
  h.get('status').textContent='StarNet 路径无效';
  h.get('photoStage').selectedIndex=0;await h.emit('photoStage','change');
  assert.equal(h.get('status').textContent,'StarNet 路径无效');
  assert.ok(h.calls.requests.every(request=>['/health','/starnet-info'].includes(request.route)));
  assert.equal(h.get('extract').disabled,false);
});

test('optional engine failures explain the next step without blocking stack or existing stars',async()=>{
  const h=panel({modelError:'找不到 StarNet'});await h.settle();
  assert.match(h.get('modelState').textContent,/缺少程序.*其他工具仍可使用/);
  await h.emit('startStack');assert.equal(h.get('stackPage').classList.contains('active'),true);
  await h.emit('processTab');assert.equal(h.get('processPage').classList.contains('active'),true);
  assert.equal(h.get('stackFiles').disabled,false);
  h.get('executable').value='';await h.emit('executable','change');assert.match(h.get('modelState').textContent,/未配置/);
  h.get('photoScene').selectedIndex=1;await h.emit('photoScene','change');await h.settle();
  assert.equal(h.calls.writes.at(-1).photoScene,1);assert.match(h.get('sceneHint').textContent,/保留线性母版/);
});

test('model controls save their state, clear stale license UI, and persist the explicitly accepted license',async()=>{
  const h=panel();await h.settle();
  await h.emit('modelOptions');assert.equal(h.get('modelSettings').classList.contains('expanded'),true);
  h.get('preserveModelBackground').checked=true;await h.emit('preserveModelBackground','change');await h.settle();
  assert.equal(h.get('decomposition').disabled,true);assert.equal(h.calls.writes.at(-1).preserveModelBackground,true);
  h.get('stride').selectedIndex=3;await h.emit('stride','change');await h.settle();assert.equal(h.calls.writes.at(-1).stride,3);
  h.chosenFile={nativePath:'E:\\CPU\\starnet++.exe'};await h.emit('chooseExecutable');
  assert.equal(h.calls.writes.at(-1).executable,h.chosenFile.nativePath);
  assert.equal('engineMode' in h.calls.writes.at(-1),false);
  await h.emit('readModelLicense');assert.equal(h.get('modelLicense').classList.contains('expanded'),true);
  assert.equal(h.get('acceptModelLicense').checked,false);assert.equal(h.get('licenseText').textContent,'Terms');
  h.get('acceptModelLicense').checked=true;await h.emit('acceptModelLicense','change');await h.settle();
  assert.deepEqual(h.calls.writes.at(-1).acceptedLicenses,['revision-1']);
  h.get('executable').value='D:\\new\\starnet2.exe';await h.emit('executable','change');await h.settle();
  assert.equal(h.get('modelLicense').classList.contains('expanded'),false);
  h.chosenFile=null;await h.emit('chooseExecutable');assert.equal(h.get('executable').value,'D:\\new\\starnet2.exe');
});

test('a fresh installation discovers a complete candidate without accepting its license or opening help',async()=>{
  const candidate={executable:'E:\\new\\starnet2.exe',installation:{ready:true}};
  const h=panel({fresh:true,modelInfo:{modern:true,installation:{ready:false,modelPath:null}},candidate,
    infoByPath:{[candidate.executable]:{modern:true,license:'Terms',license_sha256:'revision-1',installation:{ready:true,modelPath:'new-model'}}}});await h.settle();
  assert.equal(h.calls.requests.filter(r=>r.route==='/starnet-discover').length,1);
  assert.equal(h.get('executable').value,candidate.executable);assert.equal(h.calls.writes.at(-1).executable,candidate.executable);
  assert.deepEqual(h.calls.writes.at(-1).acceptedLicenses,[]);
  assert.match(h.get('modelState').textContent,/许可待确认/);
  assert.equal(h.get('modelLicense').classList.contains('expanded'),false);assert.equal(h.calls.external.length,0);
});

test('a fresh installation keeps a complete installer default without searching or accepting terms',async()=>{
  const h=panel({fresh:true});await h.settle();
  assert.ok(!h.calls.requests.some(r=>r.route==='/starnet-discover'));
  assert.equal(h.get('executable').value,'D:\\engine\\starnet2.exe');
  assert.deepEqual(h.calls.writes.at(-1).acceptedLicenses,[]);assert.match(h.get('modelState').textContent,/许可待确认/);
});

test('saved paths are never automatically replaced and explicit discovery preserves a valid CPU choice',async()=>{
  const cpu='E:\\CPU\\starnet++.exe';
  const h=panel({saved:{executable:cpu},modelInfo:{modern:false,installation:{ready:true,modelPath:'cpu-model'}},
    candidate:{executable:cpu,preserved:true,installation:{ready:true}}});await h.settle();
  assert.ok(!h.calls.requests.some(r=>r.route==='/starnet-discover'));
  await h.emit('findExecutable');assert.equal(h.get('executable').value,cpu);
  assert.match(h.get('modelState').textContent,/CPU兼容版.*实际推理反馈/);
  assert.match(h.get('status').textContent,/保留当前程序路径/);assert.equal(h.get('acceptModelLicense').disabled,true);
  h.modelError='找不到 StarNet';await h.emit('executable','change');
  assert.equal(h.calls.requests.filter(r=>r.route==='/starnet-discover').length,1,'an invalid saved path requires an explicit search');
});

test('discovery leaves the path intact when no complete candidate exists or the user changed it during the request',async()=>{
  const h=panel();await h.settle();const before=h.get('executable').value;
  await h.emit('findExecutable');assert.equal(h.get('executable').value,before);assert.match(h.get('status').textContent,/没有通过.*文件检查/);
  let finish;h.discoveryGate=new Promise(resolve=>{finish=resolve;});
  h.candidate={executable:'E:\\candidate\\starnet2.exe',installation:{ready:true}};
  const pending=h.emit('findExecutable');await h.settle();h.get('executable').value='F:\\manual\\starnet++.exe';
  finish();await pending;assert.equal(h.get('executable').value,'F:\\manual\\starnet++.exe');
  assert.ok(!h.calls.writes.some(s=>s.executable===h.candidate.executable));
});

test('discovery rejects unchecked results and never replaces a path with them',async()=>{
  const h=panel({candidate:{executable:'E:\\incomplete\\starnet2.exe',installation:{ready:false}}});await h.settle();
  const before=h.get('executable').value;await h.emit('findExecutable');
  assert.equal(h.get('executable').value,before);assert.match(h.get('status').textContent,/未返回已通过文件检查/);
});

for(const [info,diagnostic] of [
  [{modern:true,installation:{ready:false,modelPath:null}},/缺少模型文件.*StarNet2_weights.onnx/],
  [{modern:false,installation:{ready:false,modelPath:null}},/缺少模型文件.*starnet2_weights.pb/],
  [{modern:true,installation:{ready:false,modelPath:'model'},license_sha256:null},/缺少许可文件/],
  [{modern:true,license_sha256:'revision-1'},/更新处理组件/]
]) test('incomplete model files or an old backend stop before upload: '+diagnostic,async()=>{
  const h=panel({modelInfo:info,saved:{executable:'D:\\engine\\starnet2.exe',acceptedLicenses:['revision-1']}});await h.settle();
  assert.match(h.get('modelState').textContent,diagnostic);
  h.get('photoStage').selectedIndex=1;await h.emit('photoStage','change');await h.emit('extract');
  assert.match(h.get('status').textContent,diagnostic);assert.equal(h.calls.uploads,0);
  assert.ok(!h.calls.requests.some(r=>r.route==='/jobs'));assert.equal(h.get('stackFiles').disabled,false);
  await h.emit('processTab');assert.equal(h.get('processPage').classList.contains('active'),true);
});

test('missing modern license cannot be accepted and official help opens only after an explicit click',async()=>{
  const h=panel({modelInfo:{modern:true,installation:{ready:false,modelPath:'model'},license_sha256:null}});await h.settle();
  assert.equal(h.get('acceptModelLicense').disabled,true);await h.emit('readModelLicense');
  assert.match(h.get('status').textContent,/缺少可读.*许可文件/);assert.equal(h.calls.external.length,0);
  await h.emit('modelOfficialHelp');assert.equal(h.calls.external.length,1);
  assert.equal(h.calls.external[0][0],'https://starnetastro.com/cli-tools/starnet/');
  const manifest=JSON.parse(fs.readFileSync('plugin/manifest.json','utf8'));
  assert.ok(manifest.requiredPermissions.launchProcess.schemes.includes('https'));
  h.externalError='permission denied';await h.emit('modelOfficialHelp');
  assert.match(h.get('status').textContent,/打开官方说明未完成.*permission denied/);
  assert.equal(h.get('stackFiles').disabled,false);
});

test('the extraction button enforces the license before image work and restores controls on failure',async()=>{
  const h=panel();await h.settle();await h.emit('extract');
  assert.match(h.get('status').textContent,/阅读引擎许可.*勾选同意/);
  assert.equal(h.get('modelSettings').classList.contains('expanded'),true);
  assert.equal(h.get('licenseText').textContent,'Terms');
  assert.ok(h.calls.requests.every(request=>['/health','/starnet-info'].includes(request.route)));
  assert.equal(h.get('extract').disabled,false);assert.equal(h.calls.pause,h.calls.resume);
  h.get('executable').value='';await h.emit('extract');
  assert.match(h.get('status').textContent,/填写当前引擎程序路径/);
  assert.equal(h.get('chooseExecutable').disabled,false);
});

test('Save As refreshes the source title without a history change even when the preview gets focus',async()=>{
  const h=panel();await h.settle();await h.emit('processTab');
  h.processOptions.useActive('processSource');
  const history=h.doc.activeHistoryState.id;
  h.doc.title='QA-A-result.psd';await h.tick(800);
  assert.match(h.get('documentName').textContent,/QA-A-result/);
  h.doc.title='QA-A-after-undo.psd';await h.tick(800);
  assert.match(h.get('documentName').textContent,/QA-A-after-undo/);
  const preview={id:90};h.previewID=90;h.host.app.documents.push(preview);h.host.app.activeDocument=preview;
  await h.tick(800);
  const snapshot=h.calls.sync.at(-1).next;
  assert.equal(snapshot.title,h.doc.title);assert.equal(snapshot.front,preview.id);
  assert.equal(snapshot.history,history);
  assert.equal(h.processOptions.selectedLayer('processSource').doc,h.doc);
});

test('a leftover preview from an earlier panel session must not become a new photo',async()=>{
  const h=panel();await h.settle();await h.emit('processTab');
  const tab={...h.doc,id:91,title:'星点加工预览 · night.tif',
    layers:[{id:11,name:'星点预览'},{id:12,name:'背景预览'}]};
  h.host.app.documents.push(tab);h.host.app.activeDocument=tab;await h.tick(800);
  assert.equal(h.get('processSource').menu.children.length,0);
  assert.throws(()=>h.processOptions.selectedLayer('processSource'),/源照片/);
  h.host.app.activeDocument=h.doc;await h.tick(800);
  assert.equal(h.get('processSource').menu.children.length,2);
});

test('detached or leftover cloud previews cannot supply a temporary layer to any tool',async()=>{
  const h=panel();await h.settle();await h.emit('backgroundTab');
  const tab={...h.doc,id:91,title:'云气增强预览 · night',
    layers:[{id:11,name:'云气增强 · 银河细节'},{id:12,name:'原无星底图'}]};
  h.host.app.documents.push(tab);h.host.app.activeDocument=tab;await h.tick(800);
  assert.throws(()=>h.processOptions.selectedLayer('source'),/源照片/);
  tab.title='另存的草稿.psd';tab.path='D:/work';h.detachedCloud=tab.id;
  await h.tick(800);
  for(const id of ['source','backgroundSource','processSource','processBackground'])
    assert.equal(h.get(id).menu.children.length,0);
  assert.throws(()=>h.processOptions.selectedLayer('source'),/源照片/);
  h.host.app.activeDocument=h.doc;await h.tick(800);
  assert.equal(h.processOptions.selectedLayer('source').doc,h.doc);
  h.host.app.activeDocument=tab;h.detachedCloud=null;await h.tick(800);
  assert.equal(h.processOptions.selectedLayer('source').doc,tab);
});

test('narrow pickers lead with the layer name and distinguish archived and identically named skies by ID',async()=>{
  const h=panel();await h.settle();
  const root='图层 1_starmask_processed · 星点加工合成 / ';
  const pixel=(id,name)=>({id,name,kind:'pixel'});
  const group=(name,...layers)=>({name,layers});
  const first=pixel(61,'背景副本 拷贝');
  h.doc.layers=[group(root.slice(0,-3),group('背景副本',first),
    {...group('背景副本 · 保留原层（不参与合成）',group('天空',pixel(62,'背景副本'))),opacity:0}),
    group('左',pixel(63,'北方')),group('右',pixel(64,'北方')),group('左',pixel(65,'北方')),
    pixel(66,'独立 / 名字')];
  h.doc.activeLayers=[first];
  h.host.layers=require('./star_canvas_host.js')().host.layers;
  h.doc.activeHistoryState.id++;await h.tick(800);
  for(const id of ['processSource','processBackground','backgroundSource']) {
    const entries=h.get(id).menu.children.slice(1),labels=entries.map(x=>x.textContent);
    assert.match(labels[0],/^背景副本 拷贝/);
    assert.match(labels[1],/保留.*背景副本/);
    assert.equal(labels[2],'#63 北方 · 左');assert.equal(labels[3],'北方 · 右');
    assert.equal(labels[4],'#65 北方 · 左');
    assert.equal(new Set(labels).size,6);
    assert.equal(labels[5],'独立 / 名字');
    assert.equal(entries[0].title,root+'背景副本 / 背景副本 拷贝');
    h.get(id).selectedIndex=5;
    assert.equal(h.processOptions.selectedLayer(id).layer.id,65);
  }
  h.doc.activeHistoryState.id++;await h.tick(800);
  assert.equal(h.processOptions.value('backgroundSource'),65);
  assert.equal(h.calls.uploads,0);
});

test('cloud controls follow the actual visible star output copy only when blank or still on its original',async()=>{
  for(const selected of [null,12,13]) {
    const h=panel();await h.settle();
    const sky={id:12,name:'无星'},other={id:13,name:'背景副本'},copy={id:14,name:'背景副本'};
    h.doc.layers.push(sky,other);h.doc.activeHistoryState.id++;await h.tick(800);
    h.get('backgroundSource').selectedIndex=selected==null?0:selected-10;
    h.doc.layers.unshift(copy);h.doc.activeHistoryState.id++;
    h.processOptions.refresh(h.doc,sky,copy);
    assert.equal(h.processOptions.value('backgroundSource'),selected===13?13:14);
    assert.equal(h.processOptions.value('processBackground'),null);
    assert.equal(h.calls.uploads,0);
  }
});

test('the cloud picker follows a second star output only along the same sky lineage',async()=>{
  const h=panel();await h.settle();
  const sky={id:12,name:'无星'},first={id:13,name:'背景副本'},second={id:14,name:'背景副本'};
  h.doc.layers.unshift(first,sky);h.doc.activeHistoryState.id++;
  h.processOptions.refresh(h.doc,sky,first);
  assert.equal(h.processOptions.value('backgroundSource'),13);
  h.doc.layers.unshift(second);h.doc.activeHistoryState.id++;
  h.processOptions.refresh(h.doc,sky,second,[13]);
  assert.equal(h.processOptions.value('backgroundSource'),14);
  assert.equal(h.calls.uploads,0);
});

test('a change of sky follows a newly archived automatic choice, never a manual or still active copy',async()=>{
  for(const state of ['auto','manual','visible','restored','already archived']) {
    const h=panel();await h.settle();
    const [old,first,sky,copy]=[12,13,14,15].map(id=>({id,kind:'pixel',name:'天空',visible:true,opacity:100}));
    const archived={name:'上一组合 · 保留原层（不参与合成）',visible:true,opacity:state==='restored'?100:0,layers:[first]};
    h.host.layers=require('./star_canvas_host.js')().host.layers;
    h.doc.layers=[first,old,sky];h.doc.activeLayers=[first];
    h.processOptions.refresh(h.doc,old,first);
    const selected=()=>h.processOptions.value('backgroundSource');
    assert.equal(selected(),first.id);
    if(state==='manual') await h.emit('backgroundSource','change');
    if(state!=='visible') h.doc.layers[0]=archived;
    if(state==='already archived') {h.doc.activeHistoryState.id++;await h.tick(800);}
    h.doc.layers.unshift(copy);h.doc.activeHistoryState.id++;
    h.processOptions.refresh(h.doc,sky,copy);
    assert.equal(selected(),state==='auto'?copy.id:first.id,state);
    if(state!=='auto') continue;
    h.doc.layers=[first,old,sky];h.doc.activeHistoryState.id++;await h.tick(800);
    assert.equal(selected(),first.id);
    h.doc.layers=[copy,archived,old,sky];h.doc.activeHistoryState.id++;await h.tick(800);
    assert.equal(selected(),copy.id);
    assert.equal(h.calls.uploads,0);
  }
});

test('cloud undo and redo follow only the visible sky copies created for that photo',async()=>{
  const h=panel();await h.settle();
  const [sky,first,last,other]=[12,13,14,15].map(id=>({id,name:'背景副本',visible:true,opacity:100}));
  h.doc.layers.push(sky,other);h.doc.activeHistoryState.id++;await h.tick(800);
  const change=async(added,removed)=>{
    if(added)h.doc.layers.unshift(added);
    if(removed)h.doc.layers.splice(h.doc.layers.indexOf(removed),1);
    h.doc.activeHistoryState.id++;await h.tick(800);
  };
  const selected=()=>h.processOptions.value('backgroundSource');
  await change(first);h.processOptions.refresh(h.doc,sky,first);
  await change(last);h.processOptions.refresh(h.doc,first,last);
  assert.equal(selected(),14);
  await change(null,last);assert.equal(selected(),13);
  await change(null,first);assert.equal(selected(),12);
  await change(first);assert.equal(selected(),13);
  await change(last);assert.equal(selected(),14);
  await change(null,last);
  h.get('backgroundSource').selectedIndex=h.doc.layers.indexOf(other)+1;
  await h.emit('backgroundSource','change');
  await change(last);assert.equal(selected(),15);
  assert.equal(h.calls.uploads,0);
});

test('undoing a star result never auto-selects an archived sky or a layer with the same name',async()=>{
  const h=panel();await h.settle();
  const sky={id:12,name:'无星',visible:true,parent:{visible:true,opacity:0}};
  const copy={id:13,name:'背景副本',visible:true};
  h.doc.layers.push(sky,copy,{id:14,name:'背景副本',visible:true});
  h.processOptions.refresh(h.doc,sky,copy);
  assert.equal(h.processOptions.value('backgroundSource'),13);
  h.doc.layers.splice(h.doc.layers.indexOf(copy),1);h.doc.activeHistoryState.id++;await h.tick(800);
  assert.equal(h.processOptions.value('backgroundSource'),null);
});

test('a manual choice stops cloud tracking and a later automatic choice stays with its own photo',async()=>{
  const h=panel();await h.settle();
  const sky={id:12,name:'无星',visible:true},copy={id:13,name:'背景副本',visible:true};
  h.doc.layers.push(sky,copy);
  h.processOptions.refresh(h.doc,sky,copy);
  h.doc.layers.pop();h.doc.activeHistoryState.id++;await h.tick(800);
  h.get('backgroundSource').selectedIndex=2;
  await h.emit('backgroundSource','change');
  h.doc.layers.push(copy);h.doc.activeHistoryState.id++;await h.tick(800);
  assert.equal(h.processOptions.value('backgroundSource'),sky.id);
  h.processOptions.refresh(h.doc,sky,copy);
  const other={...h.doc,id:8,title:'Other',layers:[{...sky},{...copy}]};
  h.host.app.documents.push(other);h.host.app.activeDocument=other;await h.tick(800);
  assert.equal(h.processOptions.value('backgroundSource'),null);
  h.host.app.activeDocument=h.doc;await h.tick(800);
  assert.equal(h.processOptions.value('backgroundSource'),copy.id);
  h.doc.layers.pop();h.doc.activeHistoryState.id++;await h.tick(800);
  assert.equal(h.processOptions.value('backgroundSource'),sky.id);
});

test('returning to an open project restores star, sky and blend by ID, not document name or picker index',async()=>{
  const h=panel();await h.settle();await h.emit('processTab');
  const sky={id:12,name:'背景副本',visible:true},copy={...sky,id:13};
  h.doc.layers.push(sky,copy);h.doc.activeHistoryState.id++;await h.tick(800);
  const second={...h.doc,id:8,layers:h.doc.layers.map(l=>({...l}))};
  h.host.app.documents.push(second);
  const pick=h.processOptions.value;
  const inputs=()=>[pick('processSource'),pick('processBackground'),pick('backgroundSource'),
    h.get('processRelation').selectedIndex,pick('processBlend')];
  h.get('processSource').selectedIndex=1;h.get('processBackground').selectedIndex=2;
  h.processOptions.refreshBlendModes();
  h.get('processRelation').selectedIndex=3;await h.emit('processRelation','change');
  h.processOptions.refresh(h.doc,sky,copy);
  const first=inputs();
  h.starSettings={strength:.35,glow:false};
  h.detailSettings={mode:1,amount:52};
  assert.deepEqual(first,[11,12,13,3,'linearLight']);
  const reads=h.calls.requests.length;
  h.host.app.activeDocument=second;await h.tick(800);
  assert.deepEqual(inputs(),[null,null,null,0,'screen']);
  assert.equal(h.starSettings,undefined);
  assert.equal(h.detailOwner,second.id);
  assert.equal(h.detailSettings,undefined);
  h.starSettings={strength:0,glow:true};
  h.get('processSource').selectedIndex=3;h.get('processBackground').selectedIndex=1;
  h.get('backgroundSource').selectedIndex=2;await h.emit('backgroundSource','change');
  h.processOptions.refreshBlendModes();
  h.get('processRelation').selectedIndex=2;await h.emit('processRelation','change');
  h.get('processBlend').selectedIndex=1;await h.emit('processBlend','change');
  const other=inputs();
  h.doc.layers.reverse();h.doc.title='另存.psd';
  h.host.app.activeDocument=h.doc;await h.tick(800);
  assert.deepEqual(inputs(),first);
  assert.deepEqual(h.starSettings,{strength:.35,glow:false});
  assert.equal(h.detailOwner,h.doc.id);
  assert.deepEqual(h.detailSettings,{mode:1,amount:52});
  h.host.app.activeDocument=second;await h.tick(800);
  assert.deepEqual(inputs(),other);
  assert.deepEqual(h.starSettings,{strength:0,glow:true});
  assert.equal(h.calls.requests.length,reads);assert.equal(h.calls.uploads,0);
});

test('live star and sky pages recall different processing choices without a preview or a file request',async()=>{
  const h=panel({livePages:true});await h.settle();
  h.host.constants.DocumentMode={RGB:'rgb'};h.doc.mode='rgb';
  h.doc.layers.push({id:12,name:'星点_processed'},{id:13,name:'背景副本',visible:true},{id:14,name:'背景副本',visible:true});
  h.doc.activeHistoryState.id++;await h.tick(800);
  const b={...h.doc,id:8,layers:h.doc.layers.map(l=>({...l}))};
  h.host.app.documents.push(b);
  const count=h.calls.requests.length;
  const pick=async(id,i)=>{h.get(id).selectedIndex=i;await h.emit(id,'change');};
  const amount=async(id,v)=>{h.get(id).value=v;await h.emit(id,'change');};
  const check=async(id,yes)=>{h.get(id).checked=yes;await h.emit(id,'change');};
  for(const second of [false,true]){
    if(second){h.host.app.activeDocument=b;await h.tick(800);}
    await h.emit('processTab');
    await pick('processSource',second?1:2);await pick('processBackground',second?4:3);
    await pick('processRelation',second?2:3);
    await check('reductionEnabled',true);
    await amount('process_reduction_strength',second?'0':'0.3275');
    await check('glowEnabled',second);await check('processSplitGlow',second);
    await h.emit('backgroundTab');await pick('backgroundSource',second?3:4);
    await pick('detailMode',second?0:2);await amount('detailAmount',second?'35':'52');
    await check('detailProtect',!second);await check('detailSiril',second);
  }
  for(const second of [false,true,false]){
    h.host.app.activeDocument=second?b:h.doc;await h.tick(800);
    const value=h.processOptions.value;
    assert.match(h.get('status').textContent,/已恢复.*云气/);
    assert.equal(value('backgroundSource'),second?13:14);
    assert.equal(Number(h.get('detailRange').value),second?35:52);
    assert.equal(h.get('detailMode').selectedIndex,second?0:2);
    assert.equal(h.get('detailProtect').checked,!second);
    assert.equal(h.get('detailSiril').checked,second);
    await h.emit('processTab');
    assert.equal(value('processSource'),second?11:12);
    assert.equal(value('processBackground'),second?14:13);
    assert.equal(value('processBlend'),second?'linearDodge':'linearLight');
    assert.equal(h.get('processBlend').disabled,!second);
    assert.equal(h.get('process_reduction_strength').value,second?'0':'0.3275');
    assert.equal(h.get('glowEnabled').checked,second);
    assert.equal(h.get('processSplitGlow').checked,second);
    assert.equal(h.get('processExecute').disabled,true);
    assert.equal(h.get('processStart').disabled,false,h.get('processPreviewHint').textContent);
    await h.emit('backgroundTab');
  }
  assert.deepEqual(h.calls.errors,[]);assert.equal(h.calls.requests.length,count);
  assert.equal(h.calls.uploads,0);
});

test('losing the chosen background on the live photo requires an explicit stars-only choice or recovery',async()=>{
  const h=panel({livePages:true});await h.settle();
  h.host.constants.DocumentMode={RGB:'rgb'};h.doc.mode='rgb';
  const sky={id:12,name:'无星底图',visible:true};
  h.doc.layers.push(sky,{...sky,id:13});h.doc.activeHistoryState.id++;await h.tick(800);
  const draws=[];
  h.host.canvasStarPreview=async(state,result,meta,background)=>{
    draws.push(background?.layer.id);
    if(!state)h.host.app.documents.push({id:38,closeWithoutSaving:async()=>{}});
    return {docID:38,sourceDocID:h.doc.id};
  };
  h.host.ownsStarPreview=()=>true;
  await h.emit('processTab');
  h.get('processSource').selectedIndex=1;await h.emit('processSource','change');
  h.get('processBackground').selectedIndex=2;await h.emit('processBackground','change');
  await h.emit('processStart');await h.settle();
  assert.deepEqual(draws,[12]);
  assert.equal(h.get('processExecute').disabled,false);
  h.doc.layers.splice(1,1);h.doc.activeHistoryState.id++;await h.tick(800);
  assert.equal(h.processOptions.value('processSource'),11);
  const picker=h.get('processBackground');
  assert.match(picker.menu.children[picker.selectedIndex].textContent,/背景.*失效/);
  assert.throws(()=>h.processOptions.selectedLayer('processBackground'),/背景.*失效/);
  assert.equal(h.get('processExecute').disabled,true,'lost sky must not authorize a different output');
  assert.match(h.get('processPreviewHint').textContent,/背景.*失效/);
  assert.deepEqual(draws,[12]);
  await h.emit('backgroundTab');await h.emit('processTab');
  assert.equal(h.get('processExecute').disabled,true);
  h.doc.layers.splice(1,0,sky);h.doc.activeHistoryState.id++;await h.tick(800);
  assert.equal(h.processOptions.value('processBackground'),12);
  assert.equal(h.get('processExecute').disabled,false);
  assert.deepEqual(draws,[12,12]);
  h.doc.layers.splice(1,1);h.doc.activeHistoryState.id++;await h.tick(800);
  assert.equal(h.get('processExecute').disabled,true);
  picker.selectedIndex=0;await h.emit('processBackground','change');await h.settle();
  assert.equal(h.get('processExecute').disabled,false);
  assert.deepEqual(draws,[12,12,undefined]);
  picker.selectedIndex=2;await h.emit('processBackground','change');await h.settle();
  picker.selectedIndex=0;await h.emit('processBackground','change');await h.settle();
  assert.equal(h.get('processExecute').disabled,false);
  assert.deepEqual(draws,[12,12,undefined,13,undefined]);
  assert.equal(h.host.app.documents.length,2);
  assert.equal(h.calls.uploads,0);
});

test('layer recall reports missing inputs and does not call an incomplete pair ready',async()=>{
  const h=panel();await h.settle();await h.emit('processTab');
  const sky={id:12,name:'Sky',visible:true};
  h.doc.layers.push(sky);h.doc.activeHistoryState.id++;await h.tick(800);
  h.get('processSource').selectedIndex=1;h.get('processBackground').selectedIndex=2;
  h.get('backgroundSource').selectedIndex=2;
  const other={...h.doc,id:8};h.host.app.documents.push(other);
  h.host.app.activeDocument=other;await h.tick(800);
  h.host.app.activeDocument=h.doc;await h.tick(800);
  assert.match(h.get('status').textContent,/已恢复.*星点.*开始预览/);
  h.host.app.activeDocument=other;await h.tick(800);
  h.doc.layers.pop();h.host.app.activeDocument=h.doc;await h.tick(800);
  assert.match(h.get('status').textContent,/背景.*重新选择/);
  assert.equal(h.processOptions.value('processBackground'),null);
  assert.equal(h.processOptions.value('processSource'),11);
  h.doc.layers.push(sky);h.doc.activeHistoryState.id++;await h.tick(800);
  await h.emit('backgroundTab');h.get('backgroundSource').selectedIndex=2;
  h.host.app.activeDocument=other;await h.tick(800);
  sky.visible=false;h.host.app.activeDocument=h.doc;await h.tick(800);
  assert.match(h.get('status').textContent,/重新选择.*可见.*底图/);
  assert.equal(h.processOptions.value('backgroundSource'),null);
});

for(const [field,value] of [['bitsPerChannel',32],['width',4096],['mode','gray']])
  test('a change of '+field+' in the active document invalidates the old star relation and sky inputs',async()=>{
    const h=panel({livePages:true});await h.settle();
    h.host.constants.DocumentMode={RGB:'rgb'};h.doc.mode='rgb';
    h.doc.layers.push({id:12,name:'背景副本',visible:true});h.doc.activeHistoryState.id++;
    await h.tick(800);await h.emit('processTab');
    h.get('processSource').selectedIndex=1;await h.emit('processSource','change');
    h.get('processRelation').selectedIndex=3;await h.emit('processRelation','change');
    h.get('processBackground').selectedIndex=2;await h.emit('processBackground','change');
    h.get('backgroundSource').selectedIndex=2;
    assert.equal(h.processOptions.value('processBlend'),'linearLight');
    const count=h.calls.requests.length;
    h.doc[field]=value;
    assert.throws(()=>h.processOptions.selectedLayer('processSource'),/尺寸|位深|格式/);
    h.doc.activeHistoryState.id++;await h.tick(800);
    for(const id of ['processSource','processBackground','backgroundSource'])
      assert.equal(h.processOptions.value(id),null);
    assert.equal(h.get('processRelation').selectedIndex,0);
    assert.equal(h.get('processStart').disabled,true);
    assert.equal(h.get('processExecute').disabled,true);
    assert.match(h.get('status').textContent,/核对|重选|重新选择/);
    assert.equal(h.calls.requests.length,count);assert.equal(h.calls.uploads,0);
  });

test('an RGB separation suggestion cannot automatically come back on a grayscale conversion',async()=>{
  const h=panel({saved:{executable:'engine.exe',acceptedLicenses:['revision-1'],stride:0,decomposition:0}});
  await h.settle();h.doc.mode='rgb';await h.tick(800);
  h.get('photoStage').selectedIndex=1;await h.emit('photoStage','change');
  await h.emit('extract');await h.emit('processTab');
  assert.ok(h.processOptions.value('processSource'));
  h.doc.mode='gray';h.doc.activeHistoryState.id++;await h.tick(800);
  assert.equal(h.processOptions.value('processSource'),null);
  await h.emit('separateTab');await h.emit('processTab');
  assert.equal(h.processOptions.value('processBackground'),null);
});

test('a stale panel click cannot use matching IDs from another photo before the layer tick',async()=>{
  const h=panel();await h.settle();
  const second={...h.doc,id:8,layers:h.doc.layers.map(l=>({...l}))};
  h.host.app.documents.push(second);
  for(const doc of [second,h.doc]) {
    h.host.app.activeDocument=doc;await h.tick(800);
    h.get('processSource').selectedIndex=1;h.get('backgroundSource').selectedIndex=1;
  }
  h.host.app.activeDocument=second;
  for(const id of ['processSource','backgroundSource'])
    assert.throws(()=>h.processOptions.selectedLayer(id),/文档已切换/);
  await h.tick(800);
  assert.equal(h.processOptions.selectedLayer('backgroundSource').doc,second);
  assert.equal(h.calls.uploads,0);
});

test('redo in another tab restores only a known visible sky and never chooses an unrelated namesake',async()=>{
  const h=panel();await h.settle();
  const [sky,copy,other]=[12,13,14].map(id=>({id,name:'背景副本',visible:true}));
  h.doc.layers.push(sky,copy,other);
  h.processOptions.refresh(h.doc,sky,copy);
  h.doc.layers.splice(2,1);h.doc.activeHistoryState.id++;await h.tick(800);
  assert.equal(h.processOptions.value('backgroundSource'),12);
  const second={...h.doc,id:8};h.host.app.documents.push(second);
  h.host.app.activeDocument=second;await h.tick(800);
  sky.parent={visible:true,opacity:0};h.doc.layers.push(copy);
  h.host.app.activeDocument=h.doc;await h.tick(800);
  assert.equal(h.processOptions.value('backgroundSource'),13);
  h.host.app.activeDocument=second;await h.tick(800);
  copy.visible=false;h.host.app.activeDocument=h.doc;await h.tick(800);
  assert.equal(h.processOptions.value('backgroundSource'),null);
});

for(const change of ['deleted','depth','size','closed','archive','hidden','clipped'])
  test('recall rechecks the actual document and editable cloud source after '+change,async()=>{
    const h=panel();await h.settle();
    const sky={id:12,name:'背景副本',visible:true};
    h.doc.layers.push(sky,{...sky,id:13});h.doc.activeHistoryState.id++;await h.tick(800);
    h.get('processSource').selectedIndex=1;h.get('backgroundSource').selectedIndex=2;
    h.processOptions.refreshBlendModes();h.get('processRelation').selectedIndex=3;
    const second={...h.doc,id:8};h.host.app.documents.push(second);
    h.host.app.activeDocument=second;await h.tick(800);
    if(change==='deleted') h.doc.layers=h.doc.layers.slice(-1);
    if(change==='archive') sky.parent={visible:true,opacity:0};
    if(change==='hidden') sky.visible=false;
    if(change==='clipped') sky.isClippingMask=true;
    if(change==='depth') h.doc.bitsPerChannel=32;
    if(change==='size') h.doc.width--;
    if(change==='closed') {
      h.host.app.documents=[second];await h.tick(800);
      h.host.app.documents.push(h.doc);
    }
    h.host.app.activeDocument=h.doc;await h.tick(800);
    assert.equal(h.processOptions.value('backgroundSource'),null);
    const valid=['archive','hidden','clipped'].includes(change);
    assert.equal(h.processOptions.value('processSource'),valid?11:null);
    assert.equal(h.get('processRelation').selectedIndex,valid?3:0);
    assert.equal(h.calls.uploads,0);
  });

test('an enhanced sky copy can prefill the closed star page without starting image work',async()=>{
  const h=panel();await h.settle();
  const sky={id:12,name:'无星'},copy={id:13,name:'背景副本'};
  h.doc.layers.push(sky,copy);h.doc.activeHistoryState.id++;await h.tick(800);
  h.get('processBackground').selectedIndex=2;h.skyCopyID=copy.id;
  h.detailOptions.onApplied(h.doc,copy);h.detailOptions.refresh();
  assert.equal(h.processOptions.value('processBackground'),copy.id);
  assert.equal(h.calls.uploads,0);
});

test('returning to an edited preview never offers its internal fast layers as sources',async()=>{
  const h=panel();await h.settle();
  h.doc.layers.push({id:12,name:'Sky'});h.doc.activeHistoryState.id++;
  h.pair={docID:7,processSource:11,processBackground:12};
  await h.emit('processTab');await h.tick(800);
  const old={...h.doc,id:88,title:'previous preview',layers:[{id:11,name:'缩星快速预览 / 缩星 · 强'}]};
  h.host.app.documents.push(old);h.previewID=89;h.previewSources=new Map([[88,7]]);
  h.get('processSource').selectedIndex=0;h.get('processBackground').selectedIndex=0;
  h.host.app.activeDocument=old;await h.tick(800);
  assert.equal(h.processOptions.selectedLayer('processSource').doc,h.doc);
  assert.equal(h.processOptions.selectedLayer('processBackground').layer.name,'Sky');
  assert.ok(!h.get('processSource').menu.children.some(item=>item.textContent.includes('快速预览')));
});

test('Use current layer in a preview cannot silently pick a different layer from the source',async()=>{
  const h=panel();await h.settle();
  const sky={id:12,name:'无星底图'};
  h.doc.layers.push(sky);h.doc.activeHistoryState.id++;await h.tick(800);
  const tab={...h.doc,id:91,activeLayers:[{id:12,name:'星点预览'}]};
  h.host.app.documents.push(tab);
  for(const id of ['processSource','processBackground','backgroundSource']) {
    h.get(id).selectedIndex=2;
    h.previewID=id==='backgroundSource'?null:tab.id;
    h.detailPreviewID=h.previewID?null:tab.id;
    h.host.app.activeDocument=tab;await h.tick(800);
    assert.throws(()=>h.processOptions.useActive(id),/预览.*源照片/);
    assert.equal(h.processOptions.value(id),12);
    h.host.app.activeDocument=h.doc;await h.tick(800);
    h.processOptions.useActive(id);assert.equal(h.processOptions.value(id),11);
  }
  assert.equal(h.calls.uploads,0);
});

test('Use current layer explains nested backgrounds and keeps the last successful choice on a group',async()=>{
  const h=panel();await h.settle();
  const sky={id:21,kind:'pixel',name:'背景副本 拷贝'},group={id:22,name:'背景副本',layers:[sky]};
  h.host.layers=require('./star_canvas_host.js')().host.layers;
  h.doc.layers=[group];h.doc.activeLayers=[sky];h.doc.activeHistoryState.id++;await h.tick(800);
  h.processOptions.useActive('backgroundSource');
  h.doc.activeLayers=[group];
  assert.throws(()=>h.processOptions.useActive('backgroundSource'),/展开.*无星底图/);
  assert.equal(h.processOptions.value('backgroundSource'),sky.id);
});

test('choosing an active background stays local and a rejected group does not invalidate other controls',async()=>{
  const h=panel({livePages:true});await h.settle();
  h.host.constants.DocumentMode={RGB:'rgb'};h.doc.mode='rgb';
  const sky={id:13,kind:'pixel',name:'背景副本 拷贝',visible:true},group={id:21,name:'背景副本',layers:[sky]};
  h.host.layers=require('./star_canvas_host.js')().host.layers;
  h.doc.layers=[group];h.doc.activeLayers=[group];h.doc.activeHistoryState.id++;await h.tick(800);
  await h.emit('backgroundTab');
  const traffic=h.calls.requests.length;
  h.get('denoiseCorrelated').checked=true;
  await h.emit('backgroundUseActive');await h.settle();
  assert.match(h.get('status').textContent,/展开.*无星底图/);
  assert.equal(h.get('denoiseCorrelated').checked,true);
  assert.equal(h.processOptions.value('backgroundSource'),null);
  h.doc.activeLayers=[sky];
  await h.emit('backgroundUseActive');await h.settle();
  assert.equal(h.processOptions.value('backgroundSource'),sky.id);
  assert.equal(h.get('denoiseCorrelated').checked,false);
  assert.match(h.get('status').textContent,/已选择.*背景副本 拷贝/);
  assert.equal(h.calls.requests.length,traffic);
});

for(const [page,pick,button] of [['background','backgroundSource','backgroundUseActive'],['process','processSource','processUseActive']])
  test('a manual '+page+' selection clears the active-group error without erasing newer status',async()=>{
    const h=panel({livePages:true});await h.settle();
    h.host.constants.DocumentMode={RGB:'rgb'};h.doc.mode='rgb';
    const pixel={id:13,kind:'pixel',name:'背景副本 拷贝',visible:true},group={id:21,name:'背景副本',layers:[pixel]};
    h.host.layers=require('./star_canvas_host.js')().host.layers;
    h.doc.layers=[group];h.doc.activeLayers=[group];h.doc.activeHistoryState.id++;await h.tick(800);
    await h.emit(page+'Tab');
    const traffic=h.calls.requests.length;
    for(const newer of [false,true]) {
      await h.emit(button);await h.settle();
      assert.match(h.get('status').textContent,/展开.*图层组/);
      if(newer) h.processOptions.status('后来任务的消息');
      h.get(pick).selectedIndex=1;await h.emit(pick,'change');await h.settle();
      assert.doesNotMatch(h.get('status').textContent,/展开.*图层组/);
      if(newer) assert.equal(h.get('status').textContent,'后来任务的消息');
      h.get(pick).selectedIndex=0;await h.emit(pick,'change');await h.settle();
    }
    assert.equal(h.calls.requests.length,traffic);
  });

test('the layer timer follows source edits while an active preview keeps the source document selected',async()=>{
  const h=panel();await h.settle();
  const added={id:12,name:'New stars'};h.doc.layers.push(added);h.doc.activeLayers=[added];h.doc.activeHistoryState.id++;
  await h.tick(800);assert.equal(h.processOptions.value('source'),12);
  assert.equal(h.processOptions.value('processSource'),null);
  h.processOptions.useActive('processSource');assert.equal(h.processOptions.selectedLayer('processSource').layer,added);
  const preview={id:90};h.previewID=90;h.host.app.documents.push(preview);h.host.app.activeDocument=preview;
  await h.tick(800);assert.equal(h.processOptions.selectedLayer('processSource').doc,h.doc);
  const count=h.calls.sync.length;h.modalBusy=true;h.doc.activeHistoryState.id++;
  await h.tick(800);assert.equal(h.calls.sync.length,count);
  h.modalBusy=false;await h.tick(800);assert.equal(h.calls.sync.length,count+1);
  h.host.app.documents=[];h.host.app.activeDocument=null;await h.tick(800);
  assert.equal(h.get('extract').disabled,true);assert.equal(h.get('documentName').textContent,'未打开照片');
  assert.equal(h.get('processSource').menu.children.length,0);
});

for(const id of ['previewID','detailPreviewID','backgroundPreviewID','colorPreviewID','denoisePreviewID',
  'stretchPreviewID','framePreviewID','residualPreviewID']) {
  test('returning to '+id+' keeps its real source after viewing another photo',async()=>{
    const h=panel();await h.settle();
    const other={...h.doc,id:8,title:'Another sky'},preview={id:77};
    h[id]=preview.id;
    h.host.app.documents.push(other,preview);
    h.host.app.activeDocument=other;await h.tick(800);
    assert.match(h.get('documentName').textContent,/Another sky/);
    h.host.app.activeDocument=preview;await h.tick(800);
    assert.equal(h.processOptions.selectedLayer('source').doc,h.doc);
    assert.match(h.get('documentName').textContent,/Test/);
    h.host.app.documents=[preview,other];await h.tick(800);
    assert.equal(h.get('extract').disabled,true);
    assert.equal(h.get('source').menu.children.length,0);
    assert.throws(()=>h.processOptions.selectedLayer('source'),/源照片/);
    h.host.app.activeDocument=other;await h.tick(800);
    assert.equal(h.processOptions.selectedLayer('source').doc,other);
  });
}

for(const [health,reason] of [
  [{ok:false,error:'本地服务认证失败'},/认证.*关闭.*重开/],
  [{ok:true,version:'0.0.1',session:'old'},/版本.*0\.0\.1.*关闭.*重开/]
]) test('a conflicting worker fails immediately, preserves local settings and can recover: '+reason,async()=>{
  const saved={executable:'E:\\Photos\\starnet++.exe',stride:2,decomposition:0};
  const h=panel({health,saved});await h.settle();
  assert.equal(h.calls.launch.length,0);
  assert.equal(h.calls.requests.length,1);
  assert.match(h.get('status').textContent,reason);
  assert.equal(h.session,undefined);
  assert.equal(h.get('executable').value,saved.executable);
  assert.equal(h.get('stride').selectedIndex,2);
  h.health={ok:true,version:manifest.version,session:'correct'};
  await h.command('uxpshowpanel');
  assert.equal(h.session,'correct');
  h.chosenFile={nativePath:'D:\\test\\starnet2.exe'};await h.emit('chooseExecutable');
  assert.equal(h.calls.writes.at(-1).executable,h.chosenFile.nativePath);
});

test('the running panel shows its own version and only confirms a matched live worker',async()=>{
  const h=panel();await h.settle();
  const badge=h.get('runtimeVersion');
  assert.equal(badge.textContent,'面板与后台 '+manifest.version);
  h.health={ok:true,version:'0.0.1',session:'wrong'};await h.tick(20000);
  assert.equal(badge.textContent,'面板 '+manifest.version+' · 后台未匹配');
  h.health={ok:true,version:manifest.version,session:'correct'};await h.emit('findExecutable');
  assert.equal(badge.textContent,'面板与后台 '+manifest.version);
});

test('the heartbeat stops on a version conflict and a later job cannot use the stale backend',async()=>{
  const h=panel();await h.settle();
  h.health={ok:true,version:'0.0.1',session:'wrong'};
  await h.tick(20000);
  assert.match(h.get('status').textContent,/版本.*0\.0\.1/);
  const count=h.calls.requests.length;
  await h.tick(20000);assert.equal(h.calls.requests.length,count);
  await assert.rejects(h.stackOptions.job({op:'stack'}),/版本/);
  assert.equal(h.calls.launch.length,0);
  assert.equal(h.session,'worker1');
  assert.ok(!h.calls.requests.some(r=>r.route==='/jobs'));
});

test('a conflict after launching fails without waiting for a false startup timeout',async()=>{
  const h=panel({healthFailures:1,health:{ok:false,error:'本地服务认证失败'}});await h.settle();
  assert.equal(h.calls.launch.length,1);assert.equal(h.calls.requests.length,2);
  assert.match(h.get('status').textContent,/认证/);
  assert.equal(h.calls.pause,h.calls.resume);
});

test('startup launches on demand and waits for health before enabling actions',async()=>{
  const h=panel({healthFailures:2});await h.settle();
  assert.equal(h.calls.launch.length,1);assert.equal(h.calls.launch[0][0],'D:\\StarStudio\\Start.exe');
  assert.equal(h.get('extract').disabled,true);assert.equal(h.calls.resume,0);
  assert.equal(h.get('runtimeVersion').textContent,'面板 '+manifest.version+' · 后台启动中');
  await h.timeout(500);
  assert.equal(h.get('extract').disabled,false);assert.equal(h.calls.resume,1);
  assert.equal(h.session,'worker1');
  assert.equal(h.get('stride').selectedIndex,1);assert.equal(h.calls.errors.length,0);
});

test('a pending launch permission or a stopped worker is not a version mismatch',async()=>{
  let approve;
  const launchGate=new Promise(resolve=>{approve=resolve;});
  const h=panel({healthFailures:1,launchGate});await h.settle();
  const badge=h.get('runtimeVersion');
  assert.equal(h.calls.launch.length,1);
  assert.equal(badge.textContent,'面板 '+manifest.version+' · 后台启动中');
  approve();await h.settle();
  assert.equal(badge.textContent,'面板与后台 '+manifest.version);
  h.online=false;await h.tick(20000);
  assert.equal(badge.textContent,'面板 '+manifest.version+' · 后台未连接');
});

test('a launch error restores controls and showing the panel can retry successfully',async()=>{
  const h=panel({healthFailures:1,launchError:'launch denied'});await h.settle();
  assert.equal(h.get('runtimeVersion').textContent,'面板 '+manifest.version+' · 后台未连接');
  assert.match(h.get('status').textContent,/未能启动.*launch denied/);assert.equal(h.get('status').className,'error');
  assert.equal(h.get('chooseExecutable').disabled,false);assert.equal(h.calls.pause,h.calls.resume);
  h.launchError='';h.healthFailures=1;await h.command('uxpshowpanel');
  assert.equal(h.calls.launch.length,2);assert.equal(h.calls.pause,h.calls.resume);
  await h.tick(20000);assert.equal(h.calls.requests.at(-1).route,'/health');
});

test('health polling stops while the panel is hidden, busy, or disconnected and resumes on show',async()=>{
  const h=panel();await h.settle();
  let count=h.calls.requests.length;await h.tick(20000);assert.equal(h.calls.requests.length,count+1);
  await h.command('uxphidepanel');count=h.calls.requests.length;await h.tick(20000);assert.equal(h.calls.requests.length,count);
  await h.command('uxpshowpanel');await h.tick(20000);assert.ok(h.calls.requests.length>count);
  let finish;h.fileGate=new Promise(resolve=>{finish=resolve;});
  const pending=h.emit('chooseExecutable');await h.settle();
  count=h.calls.requests.length;await h.tick(20000);assert.equal(h.calls.requests.length,count);
  finish();await pending;h.fileGate=null;
  h.online=false;await h.tick(20000);count=h.calls.requests.length;
  await h.tick(20000);assert.equal(h.calls.requests.length,count);
  h.online=true;await h.command('uxpshowpanel');count=h.calls.requests.length;
  await h.tick(20000);assert.equal(h.calls.requests.length,count+1);
});

test('switching developed documents during startup cannot redirect extraction',async()=>{
  const h=panel({saved:{executable:'D:\\engine\\starnet2.exe',acceptedLicenses:['revision-1']}});await h.settle();
  const other={...h.doc,id:8,title:'Also developed'};
  h.host.app.documents.push(other);
  for(const doc of [other,h.doc]) {
    h.host.app.activeDocument=doc;await h.tick(800);
    h.get('photoStage').selectedIndex=1;await h.emit('photoStage','change');
  }
  const pending=h.emit('extract');h.host.app.activeDocument=other;await pending;
  assert.equal(h.calls.uploads,0);assert.match(h.get('status').textContent,/分离来源/);
});

test('separation pre-fills only its own verified pair on tab entry, without another action or background copy',async()=>{
  const h=panel({saved:{executable:'D:\\engine\\starnet2.exe',acceptedLicenses:['revision-1']}});await h.settle();
  const other={...h.doc,id:8,title:'Night two',layers:h.doc.layers.slice(),activeHistoryState:{id:1}};
  h.host.app.documents.push(other);
  h.get('photoStage').selectedIndex=1;await h.emit('photoStage','change');await h.emit('extract');
  const requests=h.calls.requests.length;
  assert.doesNotMatch(fs.readFileSync('plugin/index.html','utf8'),/viewStarless|useSeparation|useLastSeparation/);
  assert.equal(h.processOptions.value('processSource'),null);
  await h.emit('processTab');
  assert.equal(h.processOptions.value('processSource'),h.doc.layers[0].id);
  assert.equal(h.processOptions.value('processBackground'),h.doc.layers[1].id);
  assert.equal(h.doc.layers.length,3);
  h.host.app.activeDocument=other;await h.tick(800);
  assert.equal(h.processOptions.value('processSource'),null);
  assert.equal(h.processOptions.value('processBackground'),null);
  h.host.app.activeDocument=h.doc;await h.tick(800);
  assert.equal(h.processOptions.value('processSource'),h.doc.layers[0].id);
  assert.equal(h.calls.requests.length,requests);
});

test('redoing separation updates only the untouched automatic suggestion on the next processing visit',async()=>{
  for(const choice of ['auto','manual','no sky','custom blend','open preview','manual pair','closed preview']) {
    const h=panel({saved:{executable:'D:/engine/starnet2.exe',acceptedLicenses:['revision-1']}});await h.settle();
    const pick=h.processOptions.value;
    h.get('photoStage').selectedIndex=1;await h.emit('photoStage','change');
    await h.emit('extract');await h.emit('processTab');
    if(choice==='manual')h.processOptions.useActive('processSource');
    if(choice==='no sky')h.get('processBackground').selectedIndex=0;
    if(choice==='custom blend')h.get('processBlend').selectedIndex=0;
    if(choice==='open preview') {h.previewID=91;h.host.app.documents.push({id:91});}
    if(choice==='manual pair')await h.emit('processSource','change');
    if(choice==='closed preview')await h.emit('processStart');
    const original=[pick('processSource'),pick('processBackground'),pick('processBlend')];
    await h.emit('separateTab');h.get('preserveModelBackground').checked=true;
    await h.emit('extract');assert.equal(h.doc.layers.length,5);
    const reads=h.calls.requests.length;
    await h.emit('processTab');await h.tick(800);
    assert.deepEqual([pick('processSource'),pick('processBackground'),pick('processBlend')],
      choice==='auto'?[h.doc.layers[0].id,h.doc.layers[1].id,'linearLight']:original,choice);
    assert.equal(h.calls.requests.length,reads);assert.equal(h.calls.uploads,2);
  }
});

for(const done of [false,true])test('cancel extraction before Photoshop writes even if engine '+(done?'just finished':'is running'),async()=>{
  const h=panel({saved:{executable:'D:\\engine\\starnet2.exe',acceptedLicenses:['revision-1']}});await h.settle();
  h.get('photoStage').selectedIndex=1;await h.emit('photoStage','change');
  h.jobState={state:'running',progress:.45};
  const pending=h.emit('extract');await h.settle();
  assert.equal(h.get('extract').textContent,'取消星点分离');
  assert.equal(h.get('extract').disabled,false);
  await h.emit('extract');assert.equal(h.get('extract').disabled,true);
  h.jobState=done?null:{state:'canceled',progress:.45};
  await h.timeout(700);await pending;
  const deleted=h.calls.requests.filter(r=>r.options.method==='DELETE').map(r=>r.route);
  assert.deepEqual(deleted,['/jobs/extract-job','/images/input',...(done?['/images/bg','/images/stars']:[])]);
  assert.equal(h.doc.layers.length,1);assert.match(h.get('status').textContent,/已取消/);
  assert.equal(h.get('extract').textContent,'执行星点分离');assert.equal(h.get('extract').disabled,false);
  assert.equal(h.processOptions.value('processSource'),null);
  h.jobState=null;await h.emit('extract');
  assert.equal(h.doc.layers.length,3);assert.match(h.get('status').textContent,/分离完成/);
});

test('startup timeout reports the failure and releases the panel',async()=>{
  const h=panel({online:false});await h.settle();
  for(let retry=0;retry<29;retry++)await h.timeout(500);
  assert.match(h.get('status').textContent,/组件启动失败/);
  assert.equal(h.calls.launch.length,1);assert.equal(h.calls.pause,h.calls.resume);
  assert.equal(h.get('chooseExecutable').disabled,false);
});

for(const [size,preserve,add,blend,encoding] of [[16,false,false,'screen','black'],[16,false,true,'linearDodge','black'],[16,true,false,'linearLight','gray'],[32,false,false,'linearDodge','signed'],[32,true,false,'linearDodge','signed']]) {
  test(`${size}-bit ${preserve?'model correction':add?'additive':'default'} pairs pre-fill on the processing tab and restore their actual relation after renaming`,async()=>{
    const h=panel({saved:{executable:'D:\\engine\\starnet2.exe',acceptedLicenses:['revision-1']}});await h.settle();
    h.doc.bitsPerChannel=size;h.doc.activeHistoryState.id++;await h.tick(800);
    h.get('photoStage').selectedIndex=1;await h.emit('photoStage','change');
    h.get('preserveModelBackground').checked=preserve;h.get('decomposition').selectedIndex=add?1:0;
    await h.emit('extract');
    assert.match(h.get('status').textContent,/分离完成/);
    assert.equal(h.processOptions.value('processSource'),null);
    const stars=h.doc.layers.find(layer=>layer.name.endsWith('_starmask')),background=h.doc.layers.find(layer=>layer.name.endsWith('_starless'));
    assert.equal(stars.blendMode,blend);
    stars.name='Renamed editable stars';background.name='Renamed background';await h.tick(800);
    await h.emit('processTab');
    assert.equal(h.processOptions.value('processSource'),stars.id);assert.equal(h.processOptions.value('processBackground'),background.id);
    assert.equal(h.processOptions.value('processBlend'),blend);assert.equal(h.processOptions.starEncoding(h.doc,stars),encoding);
    assert.match(h.get('processBlendHint').textContent,/与分离关系匹配/);
    assert.equal(h.get('processPage').classList.contains('active'),true);
    if(size===32)assert.equal(h.jobRequest.mode,'add');
    if(encoding==='gray')stars.blendMode='screen'; // Known encoding is independent of a user-changed blend mode.
    assert.equal(h.processOptions.starEncoding(h.doc,stars),encoding);
    h.get('processBlend').selectedIndex=0;h.processOptions.refreshBlendModes();
    assert.match(h.get('processBlendHint').textContent,encoding==='gray'?/与分离关系匹配/:/当前自定义混合.*正常.*关系匹配模式/);
    await h.emit('restoreMatchedBlend');assert.equal(h.processOptions.value('processBlend'),blend);
    assert.match(h.get('processBlendHint').textContent,/与分离关系匹配/);
    h.processOptions.useActive('processSource');await h.tick(800);
    assert.equal(h.processOptions.value('processSource'),11,'Synchronization must preserve a manual source choice');
    h.doc.layers=h.doc.layers.filter(layer=>layer.id!==background.id);h.doc.activeHistoryState.id++;await h.tick(800);
    assert.equal(h.processOptions.value('processBackground'),null);
    assert.equal(h.processOptions.starEncoding(h.doc,stars),encoding,'Deleting the partner must not erase a known star encoding');
    await h.emit('separateTab');await h.emit('processTab');
    assert.equal(h.processOptions.value('processSource'),11);
  });
}

test('manual relation restores its blend and encoding without pretending an unknown 32-bit Screen pair is valid',async()=>{
  const h=panel();await h.settle();h.processOptions.useActive('processSource');
  h.processOptions.refreshBlendModes();
  assert.match(h.get('processBlendHint').textContent,/当前混合.*分离关系未知/);
  await h.emit('restoreMatchedBlend');assert.match(h.get('status').textContent,/分离关系未知.*确认/);
  h.get('processRelation').selectedIndex=2;await h.emit('processRelation','change');
  assert.equal(h.processOptions.value('processBlend'),'linearDodge');
  assert.match(h.get('processBlendHint').textContent,/与分离关系匹配.*线性减淡/);
  h.get('processRelation').selectedIndex=3;await h.emit('processRelation','change');
  assert.equal(h.processOptions.value('processBlend'),'linearLight');assert.equal(h.processOptions.starEncoding(h.doc,h.doc.layers[0]),'gray');
  h.doc.bitsPerChannel=32;h.doc.activeHistoryState.id++;await h.tick(800);
  h.get('processRelation').selectedIndex=1;await h.emit('processRelation','change');
  assert.match(h.get('status').textContent,/32 位不提供滤色/);assert.equal(h.doc.bitsPerChannel,32);
  h.get('processRelation').selectedIndex=2;await h.emit('processRelation','change');
  assert.equal(h.processOptions.value('processBlend'),'linearDodge');
});

test('advanced blend disclosure preserves all selections and does not trigger image work',async()=>{
  const h=panel();await h.settle();h.doc.layers.push({id:12,name:'Background'});h.doc.activeHistoryState.id++;await h.tick(800);
  h.processOptions.useActive('processSource');h.processOptions.refreshBlendModes();h.get('processBackground').selectedIndex=2;
  h.get('processRelation').selectedIndex=2;await h.emit('processRelation','change');
  h.get('processBlend').selectedIndex=0;h.processOptions.refreshBlendModes();
  assert.match(h.get('processBlendHint').textContent,/当前自定义混合.*正常.*线性减淡/);
  const before={source:h.processOptions.value('processSource'),background:h.processOptions.value('processBackground'),
    mode:h.processOptions.value('processBlend'),relation:h.get('processRelation').selectedIndex,requests:h.calls.requests.length,pages:h.calls.pages};
  assert.equal(h.get('processRelationSettings').classList.contains('expanded'),false);
  for(const opened of [true,false]) {
    await h.emit('processRelationOptions');
    assert.equal(h.get('processRelationSettings').classList.contains('expanded'),opened);
    assert.equal(h.get('processRelationOptions').attributes.get('aria-expanded'),String(opened));
    assert.deepEqual({source:h.processOptions.value('processSource'),background:h.processOptions.value('processBackground'),
      mode:h.processOptions.value('processBlend'),relation:h.get('processRelation').selectedIndex,requests:h.calls.requests.length,pages:h.calls.pages},before);
  }
  assert.equal(h.calls.uploads,0);assert.match(h.get('processBlendHint').textContent,/当前自定义混合/);
});

test('blend summary does not retain a confirmed relation after deleting the source or closing documents',async()=>{
  const h=panel();await h.settle();h.processOptions.useActive('processSource');h.processOptions.refreshBlendModes();
  h.get('processRelation').selectedIndex=2;await h.emit('processRelation','change');
  assert.match(h.get('processBlendHint').textContent,/与分离关系匹配/);
  h.doc.layers=[];h.doc.activeLayers=[];h.doc.activeHistoryState.id++;await h.tick(800);
  assert.match(h.get('processBlendHint').textContent,/请选择星点图层/);
  assert.equal(h.processOptions.value('processSource'),null);
  h.host.app.documents=[];h.host.app.activeDocument=null;await h.tick(800);
  assert.match(h.get('processBlendHint').textContent,/请选择星点图层/);
});
