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
    nodes.set(tag[1],{events,value:tag[0].match(/ value="([^"]+)"/)?.[1]??'',checked:tag[0].includes(' checked'),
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
      assert.match(path,/^\/images\/(result|texture)\?.*format=rgb16/);
      return new Uint16Array(h.meta.width*h.meta.height*3).fill(path.includes('texture')?32900:32500).buffer;
    },
    job:async(request,started)=>{
      requests.push(request);started('testing');if(h.wait)await h.wait;
      if(h.error)throw h.error;
      const roles=request.mode==='milkyway'?['structure','texture']:[request.mode];
      const layers=h.legacy?undefined:roles.map((role,i)=>({role,image:i?role:'result'}));
      const result={image:'result',packed16:true,layers};
      if(request.source && !h.noAlignment)result.alignment={alignment:'registered',verifiedRegions:18,totalRegions:20,
        medianResidualPx:.13,sourceICC:null,starSuppressed:h.retry};
      if(!request.source || request.mode!=='milkyway')Object.assign(result,{weightImage:'weights',
        signal:{mode:request.mode,coverage:.08}});
      return result;
    },
    report(){},status:(message,error)=>{messages.push({message,error});get('status').textContent=message;},refresh(){},
    onApplied:(doc,layer)=>{h.applied={doc,layer};},
    ensureService:async()=>{h.rechecked=true;h.onReady?.();},
    isStarPreview:(tab,doc)=>tab?.id===h.starTab?.id && doc.id===h.source.id && !tab.edited,
    isBusy:()=>busy,selectedLayer:()=>({doc:h.source,layer:selected})
  });
  Object.assign(h,{ui,get,requests,deleted,messages,send:(id,event='click')=>get(id).events[event]()});
  if(external){get('detailSiril').checked=true;get('detailSiril').events.change();}
  ui.updateActions();
  return h;
}

test('cloud page starts with local Milky Way processing without a TIFF picker',async()=>{
  const h=harness(false);
  assert.equal(h.get('detailChoose').textContent,'生成增强预览');
  await h.send('detailChoose');
  assert.equal(h.requests[0].mode,'milkyway');assert.ok(!h.opened);
});

test('switching to airglow defaults to the current photo and keeps the Siril file for returning',async()=>{
  const h=harness();
  await h.send('detailChoose');await h.send('detailCancel');
  h.get('detailMode').selectedIndex=2;await h.send('detailMode','change');
  assert.equal(h.get('detailSiril').checked,false);
  assert.match(h.get('detailSummary').textContent,/当前底图/);
  await h.send('detailChoose');assert.equal(h.requests.at(-1).source,undefined);
  await h.send('detailCancel');
  h.get('detailMode').selectedIndex=0;await h.send('detailMode','change');
  assert.equal(h.get('detailSiril').checked,true);
  assert.match(h.get('detailReferenceName').textContent,/tif/i);
});

test('all four subjects accept the same optional TIFF and scope cannot be applied',async()=>{
  const h=harness();
  for(const [i,mode] of ['milkyway','nebula','airglow-green','airglow-red'].entries()) {
    h.get('detailMode').selectedIndex=i;await h.send('detailMode','change');
    if(i===2) {h.get('detailSiril').checked=true;await h.send('detailSiril','change');}
    h.opened=false;
    await h.send('detailChoose');
    assert.equal(h.opened,i===0);
    assert.equal(h.requests[i].mode,mode);
    assert.equal(h.requests[i].source,h.file.nativePath);
    assert.equal(h.get('detailSiril').disabled,true);
    assert.equal(h.get('detailReplace').disabled,true);
    assert.match(h.get('detailSummary').textContent,/18\/20/);
    if(i) {
      assert.match(h.get('detailSummary').textContent,/色差/);
      assert.doesNotMatch(h.get('detailSummary').textContent,/仅取明暗/);
      h.get('detailWeights').checked=true;await h.send('detailWeights','change');
      await assert.rejects(h.send('detailApply'),/作用范围/);
      h.get('detailWeights').checked=false;await h.send('detailWeights','change');
    }
    await h.send('detailApply');
    assert.equal(h.get('detailSiril').disabled,false);
    assert.equal(h.source.layers[0].layers.length,i?1:2);
    assert.equal(h.source.layers.at(-2),h.original);
  }
  assert.equal(h.history.length,4);
});

test('reference reuse stays in its document, opt out skips the file and cancellation keeps the previous choice',async()=>{
  const h=harness(),file=h.file;
  h.ui.changePhoto(h.source.id,h.ui.photoSettings());
  h.file=null;await h.send('detailChoose');
  assert.equal(h.requests.length,0);
  h.file=file;await h.send('detailChoose');await h.send('detailCancel');
  const saved=h.ui.photoSettings();
  h.ui.changePhoto(88);assert.equal(h.get('detailSiril').checked,false);
  assert.doesNotMatch(h.get('detailReferenceName').textContent,/starless/);
  h.ui.changePhoto(h.source.id,saved);
  assert.match(h.get('detailReferenceName').textContent,/starless_result/);
  h.file=null;await h.send('detailReplace');
  await h.send('detailChoose');assert.equal(h.requests.at(-1).source,file.nativePath);
  await h.send('detailCancel');
  h.file={name:'新.tif',nativePath:'G:/新.tif'};await h.send('detailReplace');
  await h.send('detailChoose');assert.equal(h.requests.at(-1).source,h.file.nativePath);
  await h.send('detailCancel');
  h.get('detailSiril').checked=false;await h.send('detailSiril','change');
  h.opened=false;await h.send('detailChoose');
  assert.equal(h.opened,false);assert.equal(h.requests.at(-1).source,undefined);
});

test('a reference color result without alignment never opens a preview',async()=>{
  const h=harness();h.noAlignment=true;
  h.get('detailMode').selectedIndex=1;await h.send('detailMode','change');
  await assert.rejects(h.send('detailChoose'),/配套/);
  assert.equal(h.ui.previewDocumentID(),null);assert.equal(h.history.length,0);
});

test('Siril distinguishes same-name files and explains a star-suppressed retry without changing the source',async()=>{
  const h=harness();
  h.file={name:'starless_result.tif',nativePath:'D:\\photos\\猎户座方向\\starless_result.tif'};
  h.retry=true;
  await h.send('detailChoose');
  assert.equal(h.get('detailReferenceName').textContent,'猎户座方向 / starless_result.tif');
  assert.match(h.get('detailSummary').textContent,/仅配准时抑制星点/);
  assert.equal(h.requests[0].source,h.file.nativePath);
  await h.send('detailCancel');
  h.file={name:'starless_result.tif',nativePath:'D:/photos/北极星方向/starless_result.tif'};
  await h.send('detailReplace');
  assert.equal(h.get('detailReferenceName').textContent,'北极星方向 / starless_result.tif');
  h.retry=false;
  await h.send('detailChoose');
  assert.doesNotMatch(h.get('detailSummary').textContent,/抑制星点/);
  assert.equal(h.requests[1].source,h.file.nativePath);
});

test('a reopened legacy Siril detail group counts as Milky Way regardless of the chosen input',async()=>{
  const h=harness(false),doc=h.source;
  const layer=h.layer(doc,'银河明暗与暗带');
  layer.blendMode='linearLight';
  const group=h.layer(doc,'云气增强 · Siril 细节 拷贝');
  Object.assign(group,{layers:[layer],visible:true,opacity:40,blendMode:'passThrough'});
  doc.layers.unshift(group);
  await assert.rejects(h.send('detailChoose'),/同类增强/);
  h.get('detailSiril').checked=true;await h.send('detailSiril','change');
  await assert.rejects(h.send('detailChoose'),/同类增强/);
  assert.equal(h.requests.length,0);assert.ok(!h.opened);
  h.get('detailMode').selectedIndex=1;await h.send('detailMode','change');
  await h.send('detailChoose');assert.equal(h.requests[0].mode,'nebula');
  assert.equal(h.requests[0].source,h.file.nativePath);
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
  h.get('detailMode').selectedIndex=1;await h.send('detailMode','change');
  assert.doesNotMatch(label.textContent,/同类增强|撤销/);
  assert.match(label.textContent,/发射星云/);
  h.get('detailMode').selectedIndex=0;await h.send('detailMode','change');
  await assert.rejects(h.send('detailChoose'),/同类增强/);
  h.select(h.backdrop);h.ui.updateActions();assert.doesNotMatch(label.textContent,/同类增强/);
  label.textContent='其他错误';h.get('detailMode').selectedIndex=1;await h.send('detailMode','change');
  assert.equal(label.textContent,'其他错误');
  assert.equal(h.requests.length,1);assert.equal(h.source.layers.length,3);
});

test('switching photos restores mode, strength, auto alignment and protection without opening a file',async()=>{
  const h=harness();
  h.get('detailAuto').checked=false;h.get('detailProtect').checked=true;
  h.get('detailAmount').value='52';await h.send('detailAmount','change');
  const first=h.ui.photoSettings();
  h.ui.changePhoto(81);h.ui.updateActions();
  assert.equal(h.get('detailMode').selectedIndex,0);
  assert.equal(h.get('detailSiril').checked,false);
  assert.equal(h.get('detailAuto').checked,true);
  assert.equal(h.get('detailProtect').checked,false);
  assert.equal(Number(h.get('detailAmount').value),35);
  h.get('detailMode').selectedIndex=2;await h.send('detailMode','change');
  h.get('detailRange').value=0;await h.send('detailRange','input');
  const second=h.ui.photoSettings();
  h.ui.changePhoto(h.source.id,first);
  assert.equal(h.get('detailMode').selectedIndex,0);
  assert.equal(h.get('detailSiril').checked,true);
  assert.equal(h.get('detailAuto').checked,false);
  assert.equal(h.get('detailProtect').checked,true);
  assert.equal(Number(h.get('detailRange').value),52);
  assert.match(h.get('detailChoose').textContent,/TIFF/);
  h.ui.changePhoto(81,second);
  assert.equal(h.get('detailMode').selectedIndex,2);
  assert.equal(Number(h.get('detailAmount').value),0);
  assert.equal(h.requests.length,0);assert.ok(!h.opened);
});

test('an open cloud preview stays attached to its owner while another photo changes mode and strength',async()=>{
  const h=harness(false);
  h.ui.changePhoto(h.source.id);
  h.get('detailMode').selectedIndex=1;await h.send('detailMode','change');
  await h.send('detailChoose');
  const tab=h.app.activeDocument,summary=h.get('detailSummary').textContent;
  h.get('detailWeights').checked=true;await h.send('detailWeights','change');
  const saved=h.ui.photoSettings();
  const other=h.document('Another');h.app.activeDocument=other;
  h.ui.changePhoto(other.id);h.ui.updateActions();
  assert.equal(h.ui.previewSourceID(),h.source.id);
  assert.equal(h.get('detailApply').disabled,true);assert.equal(h.get('detailCancel').disabled,true);
  assert.equal(h.get('detailMode').disabled,false);assert.equal(h.get('detailWeights').checked,false);
  h.get('detailMode').selectedIndex=3;await h.send('detailMode','change');
  h.get('detailAmount').value=76;await h.send('detailAmount','change');
  assert.equal(tab.layers[1].opacity,35);assert.equal(tab.layers[0].opacity,100);
  assert.equal(h.messages.at(-1).error,undefined);
  h.app.activeDocument=tab;h.ui.changePhoto(h.source.id,saved);h.ui.updateActions();
  assert.equal(h.get('detailMode').selectedIndex,1);
  assert.equal(h.get('detailWeights').checked,true);
  assert.equal(h.get('detailSummary').textContent,summary);
  assert.equal(h.get('detailApply').disabled,true);
  h.get('detailWeights').checked=false;await h.send('detailWeights','change');
  await h.send('detailApply');
  assert.equal(h.requests.length,1);assert.equal(h.source.layers[0].opacity,35);
  assert.match(h.source.layers[0].name,/发射星云/);
});

for(const edit of ['none','saved','edited']) test('creating a preview for a second project leaves manual work alone: '+edit,async()=>{
  const h=harness(false);
  h.ui.changePhoto(h.source.id);await h.send('detailChoose');
  const previous=h.app.activeDocument;
  if(edit==='edited') previous.activeHistoryState.id++;
  if(edit==='saved') previous.path='D:/QA';
  const next=h.document('next'),sky=h.layer(next,'background');
  next.mode='rgb';sky.visible=true;sky.opacity=sky.fillOpacity=100;
  next.layers=[sky];h.source=next;h.select(sky);
  h.app.activeDocument=next;h.ui.changePhoto(next.id);h.ui.updateActions();
  h.get('detailMode').selectedIndex=2;await h.send('detailMode','change');
  h.get('detailRange').value=47;await h.send('detailRange','input');
  await h.send('detailCancel');
  assert.ok(h.app.documents.includes(previous));
  await h.send('detailChoose');
  assert.equal(h.app.documents.includes(previous),edit!=='none');
  assert.equal(h.ui.isDetachedPreview(previous.id),edit!=='none');
  assert.equal(h.ui.previewSourceID(),next.id);
  assert.equal(h.app.activeDocument.layers[1].opacity,47);
  assert.equal(h.requests[1].mode,'airglow-green');
  await h.send('detailApply');
  assert.equal(h.history[0].doc,next);
  assert.match(next.layers[0].name,/绿色气辉/);
});

test('Siril preview changes only group opacity, then commits editable gray layers in one action',async()=>{
  const h=harness();
  await h.send('detailChoose');
  assert.equal(h.requests.length,1);
  assert.equal(h.requests[0].op,'enhance');assert.equal(h.requests[0].source,h.file.nativePath);
  assert.equal(h.requests[0].strength,1);assert.equal(h.requests[0].autoAlign,true);
  assert.equal(h.requests[0].layers,true);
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
  const effect=h.source.layers[0];
  assert.ok(!effect.isClippingMask);
  assert.equal(effect.opacity,46);assert.equal(effect.blendMode,'passThrough');
  assert.deepEqual(effect.layers.map(l=>[l.name,l.visible,l.blendMode,l.opacity]),
    [['云气细纹理',true,'linearLight',100],['银河明暗与暗带',true,'linearLight',100]]);
  assert.deepEqual(h.writes.map(w=>w.imageData.raw[0]),[32500,32900]);
  assert.equal(h.history.filter(x=>x.doc===h.source).length,1);
  assert.equal(h.ui.previewDocumentID(),null);
});

for(const control of ['detailRange','detailWeights']) test('a failed '+control+' update cannot commit stale clouds, then recovers without rereading the photo',async()=>{
  const h=harness(false);await h.send('detailChoose');
  const tab=h.app.activeDocument,apply=h.get('detailApply'),modal=h.host.core.executeAsModal;
  const scope=control==='detailWeights';
  if(scope) {h.get('detailWeights').checked=true;await h.send('detailWeights','change');}
  h.host.core.executeAsModal=async()=>{throw Error('Photoshop busy');};
  if(scope) h.get(control).checked=false;
  else h.get(control).value=62;
  await h.send(control,'change');
  h.host.core.executeAsModal=modal;
  assert.equal(tab.layers[0].opacity,scope?100:0);
  assert.equal(tab.layers[1].opacity,35);
  await assert.rejects(h.send('detailApply'),/请.*调整/);
  assert.equal(apply.disabled,true);assert.match(h.get('detailApplyHint').textContent,/请.*调整/);
  assert.equal(h.history.length,0);assert.equal(h.app.activeDocument,tab);
  h.get('detailRange').value=56;await h.send('detailRange','input');
  assert.equal(tab.layers[0].opacity,0);assert.equal(tab.layers[1].opacity,56);
  assert.equal(apply.disabled,false);
  await h.send('detailApply');
  assert.equal(h.source.layers[0].opacity,56);assert.equal(h.history.length,1);
  assert.equal(h.requests.length,1);
});

test('an empty cloud intensity cannot be applied and the 0% slider restores a valid preview',async()=>{
  const h=harness();await h.send('detailChoose');
  h.get('detailAmount').value='';await h.send('detailAmount','change');
  assert.equal(h.get('detailApply').disabled,true);
  await assert.rejects(h.send('detailApply'),/0 到 100/);
  h.get('detailRange').value=0;await h.send('detailRange','input');
  assert.equal(String(h.get('detailAmount').value),'0');
  assert.equal(h.app.activeDocument.layers[0].opacity,0);
  assert.equal(h.get('detailApply').disabled,false);
});

test('cloud Apply while Photoshop is busy waits for the final slider value and never flashes the queued strength',async()=>{
  const h=harness();await h.send('detailChoose');
  const modal=h.host.core.executeAsModal,group=h.app.activeDocument.layers[0],shown=[];
  let release;
  const wait=new Promise(resolve=>{release=resolve;});
  h.host.core.executeAsModal=async(action,options)=>{
    if(options.commandName!=='调整云气强度')return modal(action,options);
    await wait;
    const result=await modal(action,options);shown.push(group.opacity);return result;
  };
  for(const value of [42,53,88,55]) {
    h.get('detailRange').value=value;h.send('detailRange','input');
  }
  const done=h.send('detailApply');
  assert.equal(h.source.layers.length,2);release();await done;
  assert.deepEqual(shown,[55]);
  assert.equal(h.source.layers[0].opacity,55);assert.equal(h.history.length,1);
  assert.equal(h.requests.length,1);
});

test('direct modes reuse the original sky, protect the selection and never apply the weight view',async()=>{
  for(const [index,mode] of ['milkyway','nebula','airglow-green','airglow-red'].entries()) {
    const h=harness(false);h.get('detailMode').selectedIndex=index;await h.send('detailMode','change');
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

for(const external of [false,true]) test('cloud preview requested from the matching star tab reads only the source and keeps the star view: '+external,async()=>{
  const h=harness(external),tab=h.starTab=h.document('星点加工预览');
  h.app.activeDocument=tab;tab.zoom=200;
  h.get('detailProtect').checked=true;
  h.host.uploadSelection=async doc=>{
    assert.equal(doc,h.source);assert.equal(h.app.activeDocument,h.source);
    return 'source-selection';
  };
  await h.send('detailChoose');
  assert.equal(h.requests[0].protection,'source-selection');
  assert.equal(h.app.activeDocument.id,h.ui.previewDocumentID());
  assert.equal(h.app.documents.length,3);
  await h.send('detailApply');
  assert.equal(h.app.activeDocument,h.source);
  assert.equal(tab.zoom,200);assert.ok(h.app.documents.includes(tab));
  assert.equal(h.history.length,1);
});

test('a switch while starting cloud preview must not bring back the source over another project or an edited star tab',async()=>{
  for(const mode of ['switch','edited','closed','unrelated','changed']) {
    const h=harness(false),tab=h.starTab=h.document('星点加工预览');
    const other=h.document('unrelated');
    h.app.activeDocument=tab;
    h.onReady=()=>{
      if(mode==='switch') h.app.activeDocument=other;
      if(mode==='edited') tab.edited=true;
      if(mode==='closed') h.app.documents.splice(h.app.documents.indexOf(h.source),1);
      if(mode==='unrelated') h.starTab=null;
      if(mode==='changed') h.source.activeHistoryState.id++;
    };
    await assert.rejects(h.send('detailChoose'));
    assert.equal(h.app.activeDocument,mode==='switch'?other:tab);
    assert.equal(h.requests.length,0);
    assert.equal(h.history.length,0);
  }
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
  assert.equal(h.applied,undefined);
  await h.send('detailApply');
  assert.equal(h.applied.doc,h.source);assert.equal(h.applied.layer,h.original);
  assert.equal(h.source.layers.length,2);
  assert.equal(h.source.layers[0],group);
  assert.equal(group.layers[0],stars);
  assert.equal(group.layers[2],h.original);
  assert.equal(group.layers[1].opacity,35);
  assert.equal(group.layers[1].blendMode,'passThrough');
  assert.deepEqual(group.layers[1].layers.map(l=>l.blendMode),['linearLight','linearLight']);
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

test('Siril preserves the existing clipped chain between the base and the new group',async()=>{
  const h=harness(),upper=h.layer(h.source,'局部曲线');
  upper.isClippingMask=true;h.source.layers.unshift(upper);
  await h.send('detailChoose');
  const copy=h.app.activeDocument.layers[1].layers[0];
  assert.equal(copy.name,upper.name);assert.equal(copy.visible,false);assert.equal(copy.isClippingMask,true);
  await h.send('detailApply');
  assert.equal(h.source.layers[1],upper);assert.equal(h.source.layers[2],h.original);
  assert.equal(upper.isClippingMask,true);assert.equal(upper.visible,false);
  assert.equal(h.source.layers[0].blendMode,'passThrough');
  assert.equal(h.history.length,1);
});

test('a broken copy of a clipping chain aborts the preview and never edits its source',async()=>{
  const h=harness(false),upper=h.layer(h.source,'局部曲线');
  upper.isClippingMask=true;h.source.layers.unshift(upper);
  const before=h.source.layers.slice(),dup=h.source.duplicateLayers;
  h.source.duplicateLayers=(items,target)=>dup(items.slice(1),target);
  await assert.rejects(h.send('detailChoose'),/剪贴/);
  assert.equal(h.app.documents.length,1);assert.equal(h.history.length,0);
  assert.deepEqual(h.source.layers,before);
});

test('Siril accepts a protection selection, but refuses to spill through a masked sky',async()=>{
  const h=harness();
  for(const key of ['hasUserMask','hasVectorMask']) {
    h.action.batchPlay=async()=>[{[key]:true}];
    await assert.rejects(h.send('detailChoose'),/蒙版/);
    assert.ok(!h.opened && !h.requests.length);
  }
  h.action.batchPlay=async()=>[{hasUserMask:true,userMaskEnabled:false}];
  h.get('detailProtect').checked=true;
  await h.send('detailChoose');
  assert.equal(h.requests[0].protection,'protection');
  assert.ok(h.deleted.includes('/images/protection'));
});

test('only a current intact cloud preview can switch with its source star preview',async()=>{
  const h=harness(false);await h.send('detailChoose');
  const tab=h.app.activeDocument,other=h.document('Other');
  assert.equal(h.ui.ownsPreview(tab,h.source),true);
  assert.equal(h.ui.ownsPreview(other,h.source),false);
  assert.equal(h.ui.ownsPreview(tab,other),false);
  h.source.activeHistoryState.id++;
  assert.equal(h.ui.ownsPreview(tab,h.source),false);
  h.source.activeHistoryState.id--;
  tab.layers[1].layers[0].visible=false;
  assert.equal(h.ui.ownsPreview(tab,h.source),false);
});

test('an eye toggle inside a detail group without history protects the modified preview',async()=>{
  const h=harness();await h.send('detailChoose');
  const tab=h.app.activeDocument;
  tab.layers[0].layers[0].visible=false;
  await assert.rejects(h.send('detailApply'),/变化/);
  await h.send('detailCancel');
  assert.ok(h.app.documents.includes(tab));assert.equal(h.history.length,0);
});

test('changed cloud previews cannot be regenerated or exposed as new inputs after cancel',async()=>{
  const h=harness(false);
  await h.send('detailChoose');
  const tab=h.app.activeDocument;
  tab.layers[1].layers[0].visible=false;
  h.app.activeDocument=h.source;
  await assert.rejects(h.send('detailChoose'),/已改动|预览.*变化/);
  assert.equal(h.requests.length,1);
  h.app.activeDocument=tab;
  await h.send('detailCancel');
  assert.equal(h.app.activeDocument,tab);
  assert.equal(h.ui.previewDocumentID(),null);
  assert.equal(h.ui.isDetachedPreview(tab.id),true);
  assert.match(h.get('status').textContent,/保留.*源照片/);
  h.app.activeDocument=h.source;
  await h.send('detailChoose');
  assert.equal(h.ui.isDetachedPreview(tab.id),true);
  assert.notEqual(h.ui.previewDocumentID(),tab.id);
  await tab.closeWithoutSaving();
  h.ui.updateActions();
  assert.equal(h.ui.isDetachedPreview(tab.id),false);
});

test('copied cloud bands survive star processing with opacity and eye state intact',async()=>{
  const h=harness(false);
  h.select(h.backdrop);
  h.backdrop.visible=true;h.backdrop.opacity=h.backdrop.fillOpacity=100;
  await h.send('detailChoose');await h.send('detailApply');
  const group=h.source.layers[1];
  group.layers[0].visible=false;
  const copy=h.layer(h.source,'银河明暗与暗带 拷贝');
  copy.visible=true;copy.blendMode='linearLight';copy.opacity=65;
  group.layers.unshift(copy);
  const check=g=>{
    assert.equal(g.blendMode,'passThrough');assert.equal(g.opacity,35);
    assert.deepEqual(g.layers.map(l=>[l.name,l.visible,l.opacity]),[
      [copy.name,true,65],['云气细纹理',false,100],['银河明暗与暗带',true,100]]);
  };
  const preview=await h.host.canvasStarPreview(null,h.result,h.meta,h.background,'screen',h.api,()=>{});
  check(preview.backdrop.layers[0]);
  const {root}=await h.host.applyStarResult({doc:h.source,source:h.original,background:h.backdrop,
    blend:'screen',result:h.result,meta:h.meta,preview},h.api,()=>{});
  check(root.layers[1].layers[0]);check(group);
  assert.equal(h.visible(h.backdrop.id),false);assert.equal(h.visible(group.id),false);
});

test('reapplying stars after a cloud edit keeps the edited sky in the new and the archived composition',async()=>{
  const h=harness(false),doc=h.source;
  h.backdrop.visible=true;h.backdrop.opacity=100;
  const apply=(background,previous=[])=>h.host.applyStarResult({doc,source:h.original,background,previous,
    blend:'screen',result:h.result,meta:h.meta},h.api,()=>{});
  const first=await apply(h.backdrop);
  const sky=first.background;
  sky.parent=first.root;sky.fillOpacity=100;
  h.select(sky);
  await h.send('detailChoose');await h.send('detailApply');
  const clouds=first.root.layers[1];
  clouds.opacity=52;clouds.layers[0].visible=false;
  const preview=await h.host.canvasStarPreview(null,h.result,h.meta,{doc,layer:sky,key:'edited'},'screen',h.api,()=>{});
  assert.equal(preview.backdrop.layers[0].opacity,52);
  h.app.activeDocument=doc;
  const second=await apply(sky,[first.root.id]);
  assert.deepEqual(first.root.layers.map(l=>l.id),[first.layer.id,clouds.id,sky.id]);
  assert.equal(h.visible(first.root.id),false);
  assert.equal(h.visible(second.root.id),true);
  const updated=second.root.layers[1].layers;
  assert.equal(updated[0].opacity,52);
  assert.equal(updated[0].layers[0].visible,false);
  assert.equal(updated[1],second.background);
  assert.notEqual(second.background.id,sky.id);
  assert.ok(h.visible(second.background.id));
});

test('a Photoshop copy suffix on the output sky does not allow duplicate enhancement after reprocessing stars',async()=>{
  const h=harness(false),doc=h.source;
  h.backdrop.visible=true;h.backdrop.opacity=h.backdrop.fillOpacity=100;
  h.select(h.backdrop);
  await h.send('detailChoose');await h.send('detailApply');
  const group=doc.layers[1],name=group.name;
  const duplicate=doc.duplicateLayers;
  doc.duplicateLayers=async(layers,target)=>{
    const ids=new Set(doc.layers.map(l=>l.id));
    const result=await duplicate(layers,target);
    for(const layer of doc.layers) if(!ids.has(layer.id)) layer.name+=' 拷贝';
    return result;
  };
  const {root,background}=await h.host.applyStarResult({doc,source:h.original,background:h.backdrop,
    blend:'screen',result:h.result,meta:h.meta},h.api,()=>{});
  const sky=root.layers[1];
  for(const item of sky.layers)item.parent=sky;
  h.select(background);background.fillOpacity=100;
  await assert.rejects(h.send('detailChoose'),/同类增强/);
  assert.equal(sky.layers[0].name,name);
  assert.equal(group.name,name);
  assert.equal(h.requests.length,1);
  h.get('detailMode').selectedIndex=2;await h.send('detailMode','change');
  await h.send('detailChoose');
  assert.equal(h.requests.length,2);
});

test('reopened cloud groups with an old Photoshop copy suffix still block only their own mode',async()=>{
  for(const suffix of [' 拷贝',' 拷贝 2',' copy',' copy 3',' 拷贝 拷贝 2']) {
    const h=harness(false),doc=h.source;
    const parts=['云气细纹理','银河明暗与暗带'].map(name=>h.layer(doc,name));
    parts.forEach(l=>l.blendMode='linearLight');
    const group=h.layer(doc,'云气增强 · 银河细节'+suffix);
    Object.assign(group,{layers:parts,visible:true,opacity:52,blendMode:'passThrough'});
    parts[0].visible=false;
    doc.layers.unshift(group);
    await assert.rejects(h.send('detailChoose'),/同类增强/);
    assert.equal(h.requests.length,0);
    h.get('detailMode').selectedIndex=1;await h.send('detailMode','change');
    await h.send('detailChoose');
    assert.equal(h.requests.length,1);
    assert.equal(group.name,'云气增强 · 银河细节'+suffix);
    assert.equal(group.opacity,52);assert.equal(parts[0].visible,false);
  }
});

test('a lost Linear Light band in a copied sky stops star application without archiving the original',async()=>{
  const h=harness(false),doc=h.source;
  h.backdrop.visible=true;h.backdrop.opacity=h.backdrop.fillOpacity=100;
  h.select(h.backdrop);
  await h.send('detailChoose');await h.send('detailApply');
  const group=doc.layers[1],before=doc.layers.slice();
  const duplicate=doc.duplicateLayers;
  doc.duplicateLayers=async(layers,target)=>{
    const result=await duplicate(layers,target);
    assert.notEqual(doc.layers[0].id,group.id);
    doc.layers[0].layers.pop();
    return result;
  };
  await assert.rejects(h.host.applyStarResult({doc,source:h.original,background:h.backdrop,
    blend:'screen',result:h.result,meta:h.meta},h.api,()=>{}),/云气增强组/);
  assert.equal(h.operations.at(-1),'rollback');
  assert.deepEqual(doc.layers,before);
  assert.equal(group.layers.length,2);
});

test('a true Background can keep separate nebula and Siril groups without being unlocked',async()=>{
  const h=harness();
  h.original.isBackgroundLayer=true;
  await h.send('detailChoose');await h.send('detailApply');
  h.get('detailMode').selectedIndex=1;await h.send('detailMode','change');
  await h.send('detailChoose');await h.send('detailApply');
  assert.ok(h.original.isBackgroundLayer);
  assert.deepEqual(h.source.layers.slice(0,2).map(x=>x.layers.length),[1,2]);
  assert.equal(h.source.layers[2],h.original);
});

test('airglow adds its own change above existing Milky Way detail, retaining both strengths',async()=>{
  const h=harness(false);
  h.get('detailAmount').value=40;
  await h.send('detailChoose');await h.send('detailApply');
  const first=h.source.layers[0];
  h.get('detailMode').selectedIndex=2;await h.send('detailMode','change');
  h.get('detailAmount').value=25;
  await h.send('detailChoose');
  assert.equal(h.requests.at(-1).layers,true);
  const tab=h.app.activeDocument;
  assert.equal(tab.layers[1].blendMode,'passThrough');
  assert.equal(tab.layers[2].layers[0].opacity,40);
  await h.send('detailApply');
  const [second,prior,base]=h.source.layers;
  assert.equal(second.opacity,25);assert.equal(second.blendMode,'passThrough');
  assert.equal(second.layers[0].blendMode,'linearLight');
  assert.ok(!second.isClippingMask && !prior.isClippingMask);
  assert.equal(prior,first);assert.equal(first.opacity,40);assert.equal(base,h.original);
  assert.equal(h.history.length,2);
  await assert.rejects(h.send('detailChoose'),/同类增强/);
});

test('a second enhancement stops if the first group was detached or a full image is returned',async()=>{
  for(const reason of ['detached','modified','oldBridge']) {
    const h=harness();
    await h.send('detailChoose');await h.send('detailApply');
    h.get('detailMode').selectedIndex=2;await h.send('detailMode','change');
    if(reason==='detached') h.source.layers.push(h.source.layers.shift());
    if(reason==='modified') h.source.layers[0].blendMode='normal';
    h.legacy=reason==='oldBridge';
    await assert.rejects(h.send('detailChoose'),h.legacy?/配套/:/增强组/);
    assert.equal(h.app.documents.length,1);
    assert.equal(h.source.layers.length,3);
    assert.equal(h.history.length,1);
  }
});

test('a changed prior layer in an additional preview prevents writeback and closing user work',async()=>{
  const h=harness();
  await h.send('detailChoose');await h.send('detailApply');
  h.get('detailMode').selectedIndex=2;await h.send('detailMode','change');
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
