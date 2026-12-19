const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const setup=require('./star_canvas_host.js');

function harness(external=true) {
  const h=setup(),nodes=new Map(),requests=[],deleted=[],messages=[];
  h.source.mode='rgb';h.constants.DocumentMode={RGB:'rgb'};
  h.original.visible=true;h.original.opacity=h.original.fillOpacity=100;
  let selected=h.original,busy=false;
  h.select=layer=>{selected=layer;};
  h.file={nativePath:'D:/例子/starless_result.tif',name:'starless_result.tif'};
  for(const tag of fs.readFileSync('plugin/index.html','utf8').matchAll(/<[^>]+id="(detail[^"]+|status)"[^>]*>/g)) {
    const events={},classes=new Set();
    nodes.set(tag[1],{events,value:tag[0].match(/value="([^"]+)"/)?.[1]??'',checked:tag[0].includes(' checked'),
      classList:{toggle:(k,v)=>v?classes.add(k):classes.delete(k),contains:k=>classes.has(k)},
      setAttribute(){},addEventListener:(name,action)=>{events[name]=action;}});
  }
  const get=id=>nodes.get(id);
  const context={module:{exports:{}},document:{getElementById:get},console,require:name=>name==='uxp'?
    {storage:{localFileSystem:{getFileForOpening:async()=>{h.opened=true;return h.file;}}}}:h.host};
  vm.runInNewContext(fs.readFileSync('plugin/sky-detail.js','utf8'),context);
  h.host.upload=async(doc,layer,api,report,snapshot)=>{
    assert.ok(snapshot.current());return {...h.meta,id:'input'};
  };
  h.host.copyOpaquePixels=async(doc,layer,meta,check)=>check();
  h.host.uploadSelection=async()=> 'protection';
  h.host.readPackedResult=async()=>null;
  const ui=context.module.exports.setup({
    run:async action=>{if(busy)return;busy=true;try{return await action();}
      catch(e){get('status').textContent=e.message;throw e;}finally{busy=false;ui.updateActions();}},
    api:async(path,data,raw,method)=>{
      if(method==='DELETE'){deleted.push(path);return;}
      if(path.startsWith('/images/weights?')) {
        assert.match(path,/format=rgb16/);
        return new Uint16Array(h.meta.width*h.meta.height*3).fill(26700).buffer;
      }
      assert.match(path,/^\/images\/result\?/);
      return new Float32Array(h.meta.width*h.meta.height*4).buffer;
    },
    job:async(request,started)=>{
      requests.push(request);started('testing');if(h.wait)await h.wait;
      if(h.error)throw h.error;
      if(request.mode!=='siril')return {image:'result',packed16:true,difference:!h.legacy && request.difference,weightImage:'weights',
        signal:{mode:request.mode,coverage:.08}};
      return {image:'result',packed16:true,difference:request.difference,alignment:{alignment:'registered',verifiedRegions:18,totalRegions:20,
        medianResidualPx:.13,sourceICC:null}};
    },
    report(){},status:(message,error)=>{messages.push({message,error});get('status').textContent=message;},refresh(){},
    ensureService:async()=>{h.rechecked=true;},
    isBusy:()=>busy,selectedLayer:()=>({doc:h.source,layer:selected})
  });
  Object.assign(h,{ui,get,requests,deleted,messages,send:(id,event='click')=>get(id).events[event]()});
  if(external){get('detailMode').selectedIndex=0;get('detailMode').events.change();}
  ui.updateActions();
  return h;
}

test('cloud page starts with local Milky Way processing without a TIFF picker',async()=>{
  const h=harness(false);
  assert.equal(h.get('detailChoose').textContent,'生成增强预览');
  await h.send('detailChoose');
  assert.equal(h.requests[0].mode,'milkyway');assert.ok(!h.opened);
});

test('the cloud apply button states how to proceed when disabled and tracks scope, cancel and manual edits',async()=>{
  const h=harness(false),hint=h.get('detailApplyHint'),button=h.get('detailApply');
  function check(disabled,reason) {
    assert.equal(button.disabled,disabled);
    assert.equal(button.classList.contains('unavailable'),disabled);
    assert.match(hint.textContent,reason);
  }
  check(true,/生成.*预览/);
  await h.send('detailChoose');check(false,/^$/);
  h.get('detailWeights').checked=true;await h.send('detailWeights','change');
  check(true,/关闭.*作用范围/);
  h.get('detailWeights').checked=false;await h.send('detailWeights','change');
  check(false,/^$/);
  h.app.activeDocument.activeHistoryState.id++;h.ui.updateActions();check(true,/重新生成/);
  await h.send('detailCancel');check(true,/生成.*预览/);
  h.select(null);h.ui.updateActions();check(true,/选择.*底图/);
});

test('a repeated cloud correction only labels the matching mode and layer, preserving unrelated errors',async()=>{
  const h=harness(false),label=h.get('status');
  await h.send('detailChoose');await h.send('detailApply');
  await assert.rejects(h.send('detailChoose'),/同类增强/);
  assert.match(label.textContent,/同类增强/);
  h.get('detailMode').selectedIndex=2;await h.send('detailMode','change');
  assert.doesNotMatch(label.textContent,/同类增强|撤销/);
  assert.match(label.textContent,/发射星云/);
  h.get('detailMode').selectedIndex=1;await h.send('detailMode','change');
  await assert.rejects(h.send('detailChoose'),/同类增强/);
  h.select(h.backdrop);h.ui.updateActions();assert.doesNotMatch(label.textContent,/同类增强/);
  label.textContent='其他错误';h.get('detailMode').selectedIndex=2;await h.send('detailMode','change');
  assert.equal(label.textContent,'其他错误');
  assert.equal(h.requests.length,1);assert.equal(h.source.layers.length,3);
});

test('Siril import uses an independent PS preview, changes only opacity, then commits one separate layer',async()=>{
  const h=harness();
  await h.send('detailChoose');
  assert.equal(h.requests.length,1);
  assert.equal(h.requests[0].op,'enhance');assert.equal(h.requests[0].source,h.file.nativePath);
  assert.equal(h.requests[0].strength,1);assert.equal(h.requests[0].autoAlign,true);
  const tab=h.app.activeDocument;
  assert.notEqual(tab,h.source);assert.equal(tab.id,h.ui.previewDocumentID());
  assert.equal(tab.layers.length,2);assert.equal(tab.layers[0].opacity,35);
  assert.equal(h.source.layers.length,2);assert.ok(h.original.visible);
  assert.deepEqual(h.deleted.sort(),['/images/input','/images/result']);
  h.get('detailRange').value=46;await h.send('detailRange','input');
  assert.equal(tab.layers[0].opacity,46);
  h.get('detailBefore').checked=true;await h.send('detailBefore','change');
  assert.equal(tab.layers[0].opacity,0);
  assert.equal(h.requests.length,1);
  await h.send('detailApply');
  assert.equal(h.app.documents.length,1);assert.equal(h.app.activeDocument,h.source);
  assert.equal(h.source.layers[1],h.original);assert.ok(h.original.visible);
  assert.equal(h.source.layers[0].isClippingMask,true);
  assert.equal(h.source.layers[0].opacity,46);assert.equal(h.source.layers[0].blendMode,'normal');
  assert.equal(h.history.filter(x=>x.doc===h.source).length,1);
  assert.equal(h.ui.previewDocumentID(),null);
});

test('direct modes reuse the original sky, protect the selection and never apply the weight view',async()=>{
  for(const [index,mode] of ['milkyway','nebula','airglow-green','airglow-red'].entries()) {
    const h=harness();h.get('detailMode').selectedIndex=index+1;await h.send('detailMode','change');
    h.get('detailProtect').checked=true;
    await h.send('detailChoose');
    assert.equal(h.requests[0].mode,mode);assert.equal(h.requests[0].protection,'protection');
    assert.equal(h.requests[0].source,undefined);assert.ok(!h.opened);
    assert.ok(h.deleted.includes('/images/protection'));assert.equal(h.get('detailMode').disabled,true);
    const tab=h.app.activeDocument;
    assert.equal(tab.layers.length,3);assert.equal(tab.layers[0].opacity,0);
    assert.equal(h.writes.at(-1).imageData.raw[0],26700);
    h.get('detailWeights').checked=true;await h.send('detailWeights','change');
    assert.equal(tab.layers[0].opacity,100);assert.equal(h.get('detailApply').disabled,true);
    await assert.rejects(h.send('detailApply'),/作用范围/);
    assert.equal(h.source.layers.length,2);
    h.get('detailWeights').checked=false;await h.send('detailWeights','change');
    h.get('detailRange').value=40;await h.send('detailRange','input');
    assert.equal(h.requests.length,1);
    await h.send('detailApply');
    assert.equal(h.source.layers.length,3);assert.equal(h.source.layers[0].opacity,40);
    assert.equal(h.source.layers[1],h.original);assert.equal(h.history.length,1);
    assert.equal(h.get('detailMode').disabled,false);
  }
});

test('closing the PS tab manually clears comparison controls before reopening a reference',async()=>{
  const h=harness(),hint=h.get('detailSummary').textContent;
  await h.send('detailChoose');
  const tab=h.app.activeDocument;
  h.get('detailBefore').checked=true;await h.send('detailBefore','change');
  await tab.closeWithoutSaving();h.app.activeDocument=h.source;
  Object.defineProperty(tab,'id',{get(){throw Error('Document no longer exists');}});
  h.ui.updateActions();
  assert.equal(h.ui.previewDocumentID(),null);
  assert.equal(h.get('detailBefore').checked,false);
  assert.equal(h.get('detailSummary').textContent,hint);
  assert.equal(h.get('detailApply').disabled,true);
  assert.equal(h.get('detailAuto').disabled,false);
  await h.send('detailChoose');
  assert.equal(h.app.activeDocument.layers[0].opacity,35);
  assert.equal(h.rechecked,true);
});

test('canceling an inactive preview does not switch back to a different project',async()=>{
  const h=harness();await h.send('detailChoose');
  const current=h.document('another');h.app.activeDocument=current;
  await h.send('detailCancel');
  assert.equal(h.app.activeDocument,current);
  assert.equal(h.app.documents.length,2);
});

test('Siril cannot overwrite a stale original, or discard a modified or saved preview',async()=>{
  for(const edit of ['source','selection','preview','saved','switch']) {
    const h=harness();await h.send('detailChoose');const tab=h.app.activeDocument;
    if(edit==='source')h.source.activeHistoryState.id++;
    if(edit==='selection')h.select(h.backdrop);
    if(edit==='preview')tab.activeHistoryState.id++;
    if(edit==='saved')tab.path='D:/my-docs';
    if(edit==='switch')h.app.activeDocument=h.document('another');
    await assert.rejects(h.send('detailApply'));
    assert.equal(h.source.layers.length,2);
    await h.send('detailCancel');
    assert.equal(h.app.documents.includes(tab),edit==='preview'||edit==='saved');
  }
});

test('Siril refuses incompatible inputs and releases bridge storage on processing failure',async()=>{
  const h=harness();h.source.bitsPerChannel=32;
  await assert.rejects(h.send('detailChoose'),/16/);
  h.source.bitsPerChannel=16;h.original.visible=false;
  await assert.rejects(h.send('detailChoose'),/可见/);
  assert.equal(h.requests.length,0);h.original.visible=true;
  h.error=new Error('无法配准');h.get('detailAuto').checked=false;
  await assert.rejects(h.send('detailChoose'),/无法配准/);
  assert.equal(h.requests[0].autoAlign,false);assert.deepEqual(h.deleted,['/images/input']);
  assert.equal(h.source.layers.length,2);assert.equal(h.ui.previewDocumentID(),null);
});

async function nested(h) {
  const group=await h.source.createLayerGroup({name:'天空与星点',fromLayers:[h.original],blendMode:'normal'});
  h.original.parent=group;
  const stars=h.layer(h.source,'processed');
  group.layers.unshift(stars);stars.parent=group;
  return group;
}

for(const external of [true,false]) test('cloud detail stays inside a visible source group, below the stars: '+external,async()=>{
  const h=harness(external),group=await nested(h),stars=group.layers[0];
  await h.send('detailChoose');
  assert.equal(h.requests.length,1);
  assert.deepEqual(group.layers,[stars,h.original]);
  await h.send('detailApply');
  assert.equal(h.source.layers.length,2);
  assert.equal(h.source.layers[0],group);
  assert.equal(group.layers[0],stars);
  assert.equal(group.layers[2],h.original);
  assert.equal(group.layers[1].opacity,35);
  assert.ok(group.layers[1].isClippingMask);
  assert.equal(h.history.length,1);
  await assert.rejects(h.send('detailChoose'),/同类增强/);
});

test('a hidden ancestor or zero-opacity archive never accepts edits or opens a reference picker',async()=>{
  for(const reason of ['opacity','visible']) {
    const h=harness(),group=await nested(h);
    const outer=await h.source.createLayerGroup({name:'保留原层',fromLayers:[group],blendMode:'normal'});
    group.parent=outer;
    outer[reason]=reason==='opacity'?0:false;
    await assert.rejects(h.send('detailChoose'),/保留原层.*可见/);
    assert.ok(!h.opened);assert.equal(h.requests.length,0);assert.equal(h.history.length,0);
  }
});

test('reparenting or hiding an ancestor while the preview is open prevents any write',async()=>{
  for(const change of ['parent','visible','opacity']) {
    const h=harness(false),group=await nested(h);
    await h.send('detailChoose');
    if(change==='parent') h.original.parent={...group,id:700};
    else group[change]=change==='visible'?false:0;
    await assert.rejects(h.send('detailApply'),/已变化/);
    assert.equal(h.history.length,0);
    assert.equal(group.layers.length,2);
  }
});

test('Siril leaves an unconfirmed stack of clipped adjustments in place',async()=>{
  const h=harness(),upper=h.layer(h.source,'局部曲线');
  upper.isClippingMask=true;h.source.layers.unshift(upper);
  await assert.rejects(h.send('detailChoose'),/剪贴/);
  assert.equal(h.requests.length,0);
  assert.equal(h.source.layers[0],upper);
});

test('airglow adds its own change above existing Milky Way detail, retaining both strengths',async()=>{
  const h=harness(false);
  h.get('detailAmount').value=40;
  await h.send('detailChoose');await h.send('detailApply');
  const first=h.source.layers[0];
  h.get('detailMode').selectedIndex=3;await h.send('detailMode','change');
  h.get('detailAmount').value=25;
  await h.send('detailChoose');
  assert.equal(h.requests.at(-1).difference,true);
  const tab=h.app.activeDocument;
  assert.equal(tab.layers[1].blendMode,'linearLight');
  assert.equal(tab.layers[2].layers[0].opacity,40);
  await h.send('detailApply');
  const [second,prior,base]=h.source.layers;
  assert.equal(second.opacity,25);assert.equal(second.blendMode,'linearLight');
  assert.ok(second.isClippingMask && prior.isClippingMask);
  assert.equal(prior,first);assert.equal(first.opacity,40);assert.equal(base,h.original);
  assert.equal(h.history.length,2);
  await assert.rejects(h.send('detailChoose'),/同类增强/);
});

test('a second enhancement stops if the first is unclipped or the bridge returns a full image',async()=>{
  for(const reason of ['background','unclipped','oldBridge']) {
    const h=harness();
    h.original.isBackgroundLayer=reason==='background';
    await h.send('detailChoose');await h.send('detailApply');
    h.get('detailMode').selectedIndex=3;await h.send('detailMode','change');
    if(reason==='unclipped') h.source.layers[0].isClippingMask=false;
    h.legacy=reason==='oldBridge';
    await assert.rejects(h.send('detailChoose'),h.legacy?/配套/:/剪贴/);
    assert.equal(h.app.documents.length,1);
    assert.equal(h.source.layers.length,3);
    assert.equal(h.history.length,1);
  }
});

test('a changed prior layer in an additional preview prevents writeback and closing user work',async()=>{
  const h=harness();
  await h.send('detailChoose');await h.send('detailApply');
  h.get('detailMode').selectedIndex=3;await h.send('detailMode','change');
  await h.send('detailChoose');
  const tab=h.app.activeDocument;
  tab.layers[2].layers[0].visible=false;
  await assert.rejects(h.send('detailApply'),/已变化/);
  await h.send('detailCancel');
  assert.ok(h.app.documents.includes(tab));
  assert.equal(h.history.length,1);
});

test('cancellation during registration cannot publish its late result',async()=>{
  const h=harness();let release;
  h.wait=new Promise(done=>{release=done;});
  const pending=h.send('detailChoose');await new Promise(setImmediate);
  assert.equal(h.get('detailCancel').disabled,false);
  await h.send('detailCancel');release();await pending;
  assert.equal(h.app.documents.length,1);assert.equal(h.ui.previewDocumentID(),null);
  assert.ok(h.deleted.includes('/jobs/testing') && h.deleted.includes('/images/result'));
});
