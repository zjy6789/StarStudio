const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const test=require('node:test');

function setup(size=16) {
  let nextID=10;
  const operations=[],writes=[],history=[];
  const constants={BitsPerChannelType:{EIGHT:8,SIXTEEN:16,THIRTYTWO:32},
    LayerKind:{NORMAL:'pixel',SMARTOBJECT:'smartObject'},
    BlendMode:{NORMAL:'normal',LIGHTEN:'lighten',SCREEN:'screen',COLORDODGE:'colorDodge',LINEARDODGE:'linearDodge',LIGHTERCOLOR:'lighterColor',LINEARLIGHT:'linearLight'},
    ElementPlacement:{PLACEBEFORE:'placeBefore'}};
  const app={documents:[],activeDocument:null},action={};
  function layer(doc,name,kind='pixel') {
    const item={id:nextID++,name,kind,visible:false,opacity:75,blendMode:'normal',
      delete:async()=>{
        assert.ok(doc.layers.length>1,'Photoshop refuses to delete the last layer');operations.push('delete');
        const layers=doc.layers.find(group=>group.layers?.includes(item))?.layers || doc.layers;
        layers.splice(layers.indexOf(item),1);
      },
      duplicate:async target=>{
        operations.push('copyLayer');
        const copy=layer(target,item.name,item.kind);copy.opacity=item.opacity;
        target.layers.unshift(copy);app.activeDocument=target;return copy;
      },
      move:(relative,where)=>{
        operations.push('move');assert.equal(where,'placeBefore');doc.layers.splice(doc.layers.indexOf(item),1);
        const layers=doc.layers.find(group=>group.layers?.includes(relative))?.layers || doc.layers;
        layers.splice(layers.indexOf(relative),0,item);
      }};
    return item;
  }
  function document(name) {
    const doc={id:nextID++,name,width:2048,height:8,bitsPerChannel:size,profile:'Unregistered embedded ICC',layers:[],activeHistoryState:{id:1},
      createLayer:async options=>{const fresh=layer(doc,options.name);doc.layers.unshift(fresh);app.activeDocument=doc;return fresh;},
      createLayerGroup:async options=>{
        const group=layer(doc,options.name,'group');group.layers=Array.from(options.fromLayers);
        const where=Math.min(...group.layers.map(item=>doc.layers.indexOf(item)));
        for(const item of group.layers)doc.layers.splice(doc.layers.indexOf(item),1);
        group.blendMode=options.blendMode;group.visible=true;group.opacity=options.opacity??100;doc.layers.splice(where,0,group);return group;
      },
      duplicate:async(name,merged)=>{
        operations.push('copyDocument');assert.equal(merged,true);
        const copy=document(name);copy.width=doc.width;copy.height=doc.height;
        copy.layers.push(layer(copy,'copied composite'));app.activeDocument=copy;return copy;
      },
      closeWithoutSaving:async()=>{operations.push('closeDocument');app.documents.splice(app.documents.indexOf(doc),1);}};
    app.documents.push(doc);return doc;
  }
  const source=document('source'),original=layer(source,'stars','smartObject'),backdrop=layer(source,'background');
  source.layers.push(original,backdrop);app.activeDocument=source;
  const core={executeAsModal:async action=>action({isCancelled:false,hostControl:{
    suspendHistory:async({documentID})=>{
      const doc=app.documents.find(d=>d.id===documentID);
      const snapshot={doc,layers:doc.layers.slice(),properties:doc.layers.map(l=>({...l}))};history.push(snapshot);return snapshot;
    },
    resumeHistory:async(snapshot,commit)=>{
      operations.push(commit===false?'rollback':'commit');
      if(commit!==false) snapshot.doc.activeHistoryState.id++;
      if(commit===false){snapshot.doc.layers=snapshot.layers;for(let i=0;i<snapshot.layers.length;i++)Object.assign(snapshot.layers[i],snapshot.properties[i]);}
    }
  }})};
  const imaging={getPixels:async()=>{throw new Error('Native composition must not read pixels.');},
    createImageDataFromBuffer:async(raw,options)=>{
      assert.equal(options.colorProfile,'');assert.equal(options.fullRange,true);
      return {raw,options,dispose:()=>{operations.push('dispose');}};
    },putPixels:async options=>{writes.push(options);}};
  const context={require:()=>({app,core,imaging,constants,action}),module:{exports:{}},Float32Array,Uint8Array,Uint16Array};
  vm.runInNewContext(fs.readFileSync('plugin/host.js','utf8'),context);
  const host=context.module.exports;
  let reads=0;
  const api=async(path)=>{
    reads++;
    const rows=Number(new URL('http://localhost'+path).searchParams.get('rows'));
    const buffer=new Float32Array(source.width*rows*4);
    buffer.set(size===32?[-.125,.375,1.5,.5]:[.125,.375,.75,.5]);
    return buffer.buffer;
  };
  const meta={docID:source.id,layerID:original.id,width:source.width,height:source.height,size,components:4,colorSpace:'RGB',profile:source.profile};
  const background={doc:source,layer:backdrop,key:'history0'};
  const result={image:'processed',width:source.width,height:source.height,components:4};
  function visible(id,items=source.layers,shown=true) {
    for(const item of items) {const active=shown&&item.visible&&item.opacity!==0;if(item.id===id)return active;
      if(item.layers){const found=visible(id,item.layers,active);if(found!==undefined)return found;}}
  }
  return {host,app,action,source,original,backdrop,document,layer,meta,background,result,api,operations,writes,history,visible,reads:()=>reads};
}

test('original preview opens at source resolution with native stars/background and embedded ICC',async()=>{
  const h=setup(32),sourceLayers=h.source.layers.slice();
  const state=await h.host.canvasStarPreview(null,null,h.meta,h.background,'linearDodge',h.api,()=>{});
  const doc=h.app.documents.find(d=>d.id===state.docID);
  assert.equal(doc.width,2048);assert.equal(doc.height,8);assert.equal(doc.bitsPerChannel,32);
  assert.equal(doc.profile,h.source.profile);assert.equal(h.app.activeDocument,doc);
  assert.equal(doc.layers.length,2);assert.equal(doc.layers[0].blendMode,'linearDodge');
  assert.equal(doc.layers[1].blendMode,'normal');assert.ok(doc.layers.every(l=>l.visible));
  assert.deepEqual(h.source.layers,sourceLayers);assert.equal(h.original.visible,false);
  assert.equal(h.original.blendMode,'normal');assert.equal(state.sourceDocID,h.source.id);
  assert.equal(h.reads(),0);assert.equal(h.writes.length,0);
});

for(const size of [8,16,32]) test(`${size}-bit background preview and output use native float copies without touching the source`,async()=>{
  const h=setup(size);h.meta.size=32;h.meta.id='input';h.original.visible=true;
  const sourceLayers=h.source.layers.slice(),originalOpacity=h.original.opacity;
  const state=await h.host.canvasBackgroundPreview(null,'corrected',h.meta,'result',h.api,()=>{});
  const preview=h.app.documents.find(d=>d.id===state.docID);
  assert.equal(preview.bitsPerChannel,32);assert.equal(preview.profile,h.source.profile);
  assert.equal(preview.layers.length,2);assert.equal(preview.layers.find(l=>l.id===state.originalID).visible,false);
  assert.ok(h.writes.every(w=>w.imageData.raw instanceof Float32Array));
  const original=await h.host.canvasBackgroundPreview(state,null,h.meta,'original',h.api,()=>{});
  assert.equal(original.docID,state.docID);assert.equal(preview.layers.find(l=>l.id===state.originalID).visible,true);
  const doc=await h.host.applyBackgroundResult(h.meta,'corrected',h.api,()=>{});
  assert.equal(doc.bitsPerChannel,32);assert.equal(doc.layers.length,2);
  const archive=doc.layers.find(item=>item.layers);
  assert.equal(archive.layers[0].name,'原输入 · 32位读取副本');assert.equal(archive.opacity,0);
  assert.deepEqual(h.source.layers,sourceLayers);assert.equal(h.source.bitsPerChannel,size);assert.equal(h.original.opacity,originalOpacity);assert.equal(h.original.visible,true);
});

for(const size of [8,16,32]) test(`${size}-bit editable color preview/output keep a visible base and clipped opaque effect`,async()=>{
  const h=setup(size);h.meta.size=32;h.meta.id='input';const sourceLayers=h.source.layers.slice();
  const state=await h.host.canvasFloatPreview(null,'color',h.meta,'result',h.api,()=>{},'天空校色',true);
  const preview=h.app.documents.find(d=>d.id===state.docID),base=preview.layers.find(l=>l.id===state.originalID),effect=preview.layers.find(l=>l.id===state.layerID);
  assert.equal(base.visible,true);assert.equal(base.opacity,100);assert.equal(effect.isClippingMask,true);assert.equal(effect.opacity,100);
  assert.deepEqual(preview.layers,[effect,base]);assert.equal(h.writes.at(-1).imageData.raw[3],1);
  await h.host.canvasFloatPreview(state,null,h.meta,'original',h.api,()=>{},'天空校色',true);
  assert.equal(effect.visible,false);assert.equal(base.visible,true);
  const output=await h.host.applyFloatResult(h.meta,'color',h.api,()=>{},{label:'天空校色',suffix:'_sky_color',editableBase:true});
  assert.equal(output.layers.length,2);assert.equal(output.layers[0].isClippingMask,true);assert.equal(output.layers[1].visible,true);
  assert.equal(output.layers[0].opacity,100);assert.equal(output.layers[1].opacity,100);
  assert.deepEqual(h.source.layers,sourceLayers);assert.equal(h.source.bitsPerChannel,size);assert.equal(output.profile,h.source.profile);
});

test('a rejected clipping relationship rolls the result back and closes only its own copy',async()=>{
  const h=setup(32);h.meta.id='input';const duplicate=h.source.duplicate;
  h.source.duplicate=async(...args)=>{
    const copy=await duplicate(...args),create=copy.createLayer;
    copy.createLayer=async options=>{
      const layer=await create(options);
      if(options.name.endsWith('_sky_color'))Object.defineProperty(layer,'isClippingMask',{set(){throw new Error('clipping rejected');}});
      return layer;
    };return copy;
  };
  await assert.rejects(h.host.applyFloatResult(h.meta,'color',h.api,()=>{},{suffix:'_sky_color',editableBase:true}),/clipping rejected/);
  assert.equal(h.app.documents.length,1);assert.equal(h.app.documents[0],h.source);assert.ok(h.operations.includes('rollback'));
});

for(const size of [8,16,32]) test(`${size}-bit application isolates the chosen pair and replaces only related prior outputs`,async()=>{
  const h=setup(size),unrelated=h.layer(h.source,'unrelated user content');unrelated.visible=true;
  h.source.layers.push(unrelated);h.original.visible=true;h.backdrop.visible=true;
  const apply=previous=>h.host.applyStarResult({doc:h.source,source:h.original,background:h.backdrop,
    blend:size===32?'linearDodge':'screen',result:h.result,meta:h.meta,previous},h.api,()=>{});
  const first=await apply([]);
  assert.equal(h.source.layers[0],first.root);assert.equal(first.root.blendMode,'normal');
  assert.equal(first.root.layers[0],first.layer);assert.equal(first.root.layers[1].name,'背景副本');
  assert.equal(first.root.layers[1].opacity,h.backdrop.opacity);assert.equal(first.root.layers[1].visible,true);
  assert.equal(h.original.visible,true);assert.equal(h.backdrop.visible,true);assert.equal(h.visible(h.original.id),false);assert.equal(h.visible(h.backdrop.id),false);assert.equal(unrelated.visible,true);
  assert.equal(h.original.opacity,75);assert.equal(h.backdrop.opacity,75);
  assert.equal(h.original.name,'stars');assert.equal(h.backdrop.name,'background');
  const second=await apply([first.root.id]);
  assert.equal(h.visible(first.root.id),false);assert.equal(h.visible(second.root.id),true);assert.equal(unrelated.visible,true);
  assert.deepEqual(h.history.map(state=>state.doc.id),[h.source.id,h.source.id]);
  assert.equal(h.operations.filter(op=>op==='commit').length,2);
  if(size===32)assert.deepEqual(Array.from(h.writes[0].imageData.raw.slice(0,4)),[-.125,.375,1.5,.5]);
});

test('application without a selected background still emits only a star layer',async()=>{
  const h=setup();h.original.visible=true;h.backdrop.visible=true;
  const output=await h.host.applyStarResult({doc:h.source,source:h.original,blend:'screen'},h.api,()=>{});
  assert.equal(output.root,output.layer);assert.equal(output.layer.kind,'smartObject');assert.equal(output.layer.visible,true);
  assert.equal(h.visible(h.original.id),false);assert.equal(h.backdrop.visible,true);assert.equal(h.writes.length,0);
});

for(const pair of [true,false]) test('processing below overlays preserves the layers above it, selected pair: '+pair,async()=>{
  const h=setup(),doc=h.source;
  const upper=['curve','meteor','clipped','foreground'].map(name=>h.layer(doc,name));
  for(const layer of upper) layer.visible=true;
  upper[2].isClippingMask=true;
  doc.layers.unshift(...upper);
  h.original.visible=true;h.backdrop.visible=true;
  const apply=previous=>h.host.applyStarResult({doc,source:h.original,background:pair?h.backdrop:undefined,
    blend:'screen',result:h.result,meta:h.meta,previous},h.api,()=>{});
  const first=await apply([]);
  const order=()=>doc.layers.filter(item=>h.visible(item.id)).map(item=>item.id);
  assert.deepEqual(order().slice(0,5),[...upper,first.root].map(item=>item.id));
  const again=await apply([first.root.id]);
  assert.deepEqual(order().slice(0,5),[...upper,again.root].map(item=>item.id));
  assert.equal(upper[2].isClippingMask,true);
  assert.equal(h.visible(first.root.id),false);
  assert.equal(h.visible(again.root.id),true);
  assert.equal(h.visible(h.backdrop.id),!pair);
});

test('an unsupported placement rolls back the whole operation instead of hiding a foreground',async()=>{
  const h=setup(),doc=h.source;
  h.original.visible=h.backdrop.visible=true;
  const foreground=h.layer(doc,'foreground');foreground.visible=true;
  doc.layers.unshift(foreground);
  const original=doc.layers.slice();
  const create=doc.createLayer;
  doc.createLayer=async options=>{const layer=await create(options);layer.move=()=>{};return layer;};
  await assert.rejects(h.host.applyStarResult({doc,source:h.original,blend:'screen',result:h.result,meta:h.meta},
    h.api,()=>{}),/图层顺序/);
  assert.equal(h.operations.at(-1),'rollback');
  assert.deepEqual(doc.layers,original);
});

test('apply validates the source revision and layer IDs after entering the modal scope',async()=>{
  const h=setup();
  h.source.activeHistoryState={id:2};
  const apply=history=>h.host.applyStarResult({doc:h.source,source:h.original,background:h.backdrop,
    blend:'screen',result:h.result,meta:h.meta,history},h.api,()=>{});
  await assert.rejects(apply(1),/已变化/);
  h.source.layers.pop();
  await assert.rejects(apply(2),/已变化/);
  assert.equal(h.writes.length,0);
  assert.equal(h.operations.filter(item=>item==='rollback').length,2);
});

test('a true Photoshop Background stays locked and visible underneath its opaque copy',async()=>{
  const h=setup();h.original.visible=h.backdrop.visible=true;
  Object.assign(h.backdrop,{isBackgroundLayer:true,opacity:100,allLocked:true});
  const create=h.source.createLayerGroup;
  h.source.createLayerGroup=options=>options.fromLayers.includes(h.backdrop)?null:create(options);
  const output=await h.host.applyStarResult({doc:h.source,source:h.original,background:h.backdrop,
    blend:'screen',result:h.result,meta:h.meta},h.api,()=>{});
  assert.equal(h.source.layers.at(-1),h.backdrop);assert.equal(h.backdrop.visible,true);
  assert.equal(h.backdrop.allLocked,true);assert.equal(output.root.layers[1].opacity,100);
  assert.equal(h.visible(h.original.id),false);
  await assert.rejects(h.host.applyStarResult({doc:h.source,source:h.backdrop,blend:'screen',
    result:h.result,meta:h.meta},h.api,()=>{}),/普通图层/);
  assert.equal(h.writes.length,1);
});

test('failed grouping rolls back the new output and all input visibility in the same history transaction',async()=>{
  const h=setup();h.original.visible=true;h.backdrop.visible=false;const before=h.source.layers.slice();
  h.source.createLayerGroup=async()=>{throw new Error('Photoshop grouping failed');};
  await assert.rejects(h.host.applyStarResult({doc:h.source,source:h.original,background:h.backdrop,blend:'screen'},h.api,()=>{}),/grouping failed/);
  assert.deepEqual(h.source.layers,before);assert.equal(h.original.visible,true);assert.equal(h.backdrop.visible,false);
  assert.equal(h.operations.at(-1),'rollback');assert.equal(h.operations.includes('commit'),false);
});

test('failure after archiving one input restores the original layer structure',async()=>{
  const h=setup();h.original.visible=true;h.backdrop.visible=true;const before=h.source.layers.slice();
  const create=h.source.createLayerGroup;let count=0;
  h.source.createLayerGroup=async options=>{if(++count===3)throw new Error('Cannot archive second input');return create(options);};
  await assert.rejects(h.host.applyStarResult({doc:h.source,source:h.original,background:h.backdrop,blend:'screen'},h.api,()=>{}),/second input/);
  assert.equal(count,3);assert.deepEqual(h.source.layers,before);
  assert.equal(h.original.visible,true);assert.equal(h.backdrop.visible,true);assert.equal(h.operations.at(-1),'rollback');
});

for(const size of [8,16,32]) test(`${size}-bit processed preview retains depth and writes full-resolution pixels`,async()=>{
  const h=setup(size);
  const state=await h.host.canvasStarPreview(null,h.result,h.meta,h.background,'lighten',h.api,()=>{});
  const doc=h.app.documents.find(d=>d.id===state.docID);
  assert.equal(doc.bitsPerChannel,size);assert.equal(doc.width,h.source.width);
  assert.equal(doc.layers[0].kind,'pixel');assert.equal(h.writes.length,1);
  const written=h.writes[0].imageData;
  assert.equal(written.options.width,2048);assert.equal(written.options.height,8);
  assert.equal(written.raw.constructor,size===8?Uint8Array:size===16?Uint16Array:Float32Array);
  if(size===32)assert.deepEqual(Array.from(written.raw.slice(0,4)),[-.125,.375,1.5,.5]);
  assert.equal(h.source.layers.length,2);assert.equal(state.image,'processed');
});

test('background and blend switches reuse processed pixels and keep the active source tab',async()=>{
  const h=setup();
  let state=await h.host.canvasStarPreview(null,h.result,h.meta,h.background,'lighten',h.api,()=>{});
  const alternate=h.layer(h.source,'other background');h.source.layers.push(alternate);
  h.app.activeDocument=h.source;
  state=await h.host.canvasStarPreview(state,h.result,h.meta,{doc:h.source,layer:alternate,key:'history1'},'screen',h.api,()=>{});
  const doc=h.app.documents.find(d=>d.id===state.docID);
  assert.equal(h.reads(),1);assert.equal(h.writes.length,1);
  assert.equal(h.operations.filter(op=>op==='copyDocument').length,1);
  assert.equal(h.app.activeDocument,h.source);assert.equal(doc.layers.length,2);
  assert.equal(doc.layers[0].blendMode,'screen');
  state=await h.host.canvasStarPreview(state,h.result,h.meta,null,'colorDodge',h.api,()=>{});
  assert.equal(doc.layers.length,1);assert.equal(h.reads(),1);
});

test('switching to original or another star layer uses native duplication without backend reads',async()=>{
  const h=setup();
  let state=await h.host.canvasStarPreview(null,h.result,h.meta,null,'screen',h.api,()=>{});
  state=await h.host.canvasStarPreview(state,null,h.meta,null,'screen',h.api,()=>{});
  const doc=h.app.documents.find(d=>d.id===state.docID),firstID=state.starLayerID;
  const alternate=h.layer(h.source,'other stars');h.source.layers.push(alternate);
  state=await h.host.canvasStarPreview(state,null,{...h.meta,layerID:alternate.id},null,'lighten',h.api,()=>{});
  assert.equal(h.reads(),1);assert.equal(doc.layers.length,1);
  assert.notEqual(state.starLayerID,firstID);assert.equal(state.image,null);
  assert.equal(h.operations.filter(op=>op==='copyDocument').length,1);
});

test('repeated original comparison toggles two resident layers without another transfer or duplication',async()=>{
  const h=setup();
  const show=(state,result,meta=h.meta)=>h.host.canvasStarPreview(state,result,meta,h.background,'screen',h.api,()=>{});
  let state=await show(null,null);
  const preview=h.app.documents.find(d=>d.id===state.docID);
  const originalID=state.starLayerID;
  state=await show(state,h.result);
  const effectID=state.starLayerID;
  const initialOperations=h.operations.length;
  for(const result of [null,h.result,null,h.result]) {
    state=await show(state,result);
    const shown=preview.layers.filter(l=>l.visible).map(l=>l.id);
    assert.deepEqual(shown,[result?effectID:originalID,state.backgroundLayerID]);
    assert.equal(state.starLayerID,shown[0]);
  }
  assert.equal(h.reads(),1);
  assert.equal(h.writes.length,1);
  assert.deepEqual(h.operations.slice(initialOperations).filter(op=>['delete','copyLayer','createLayer','move'].includes(op)),[]);
  const replacement=h.layer(h.source,'other stars');h.source.layers.push(replacement);
  state=await show(state,null,{...h.meta,layerID:replacement.id});
  assert.equal(preview.layers.length,2);
  assert.equal(preview.layers.some(l=>[originalID,effectID].includes(l.id)),false);
});

test('comparison invalidates a deleted effect and a changed source revision',async()=>{
  const h=setup();
  let state;
  const show=async(result,key)=>state=await h.host.canvasStarPreview(state,result,{...h.meta,sourceKey:key},null,'screen',h.api,()=>{});
  await show(h.result,'a');
  const preview=h.app.documents.find(d=>d.id===state.docID),effect=preview.layers[0];
  await show(null,'a');await effect.delete();
  await show(h.result,'a');
  assert.equal(h.reads(),2);
  const id=state.starLayerID;
  await show(null,'b');
  assert.equal(preview.layers.some(l=>l.id===id),false);
  assert.equal(preview.layers.length,1);
});

test('a stale asynchronous pixel update rolls back only preview changes',async()=>{
  const h=setup();
  const state=await h.host.canvasStarPreview(null,null,h.meta,h.background,'lighten',h.api,()=>{});
  const doc=h.app.documents.find(d=>d.id===state.docID),originalPreviewLayers=doc.layers.slice();
  let current=true;
  await assert.rejects(h.host.canvasStarPreview(state,h.result,h.meta,h.background,'screen',async path=>{
    const response=await h.api(path);current=false;return response;
  },()=>{},()=>current),error=>error.stale===true);
  assert.deepEqual(doc.layers,originalPreviewLayers);
  assert.equal(state.image,null);assert.equal(h.source.layers.length,2);
  assert.ok(h.operations.includes('rollback'));
});

test('PS16 result bytes arrive before the modal, are reused for A/B, and have the same layout on apply',async()=>{
  const h=setup();
  const result={...h.result,packed16:true};
  h.meta.width=h.source.width=result.width=32;
  h.meta.height=h.source.height=result.height=513;
  let modal=false;
  const execute=h.host.core.executeAsModal;
  h.host.core.executeAsModal=async action=>{
    modal=true;
    try {return await execute(action);} finally {modal=false;}
  };
  const chunks=[];
  const api=async(path,body,binary)=>{
    assert.equal(modal,false);assert.equal(binary,true);
    const query=new URL('http://localhost'+path).searchParams;
    assert.equal(query.get('format'),'u16');
    const y=Number(query.get('y')),rows=Number(query.get('rows'));
    chunks.push([y,rows]);
    const band=new Uint16Array(rows*32*4).fill(y+1);
    band.set([0,1,65535,32768]);
    return band.buffer;
  };
  const show=(state,item)=>h.host.canvasStarPreview(state,item,h.meta,h.background,'screen',api,()=>{});
  let state=await show(null,result);
  state=await show(state,null);
  await show(state,result);
  await h.host.applyStarResult({doc:h.source,source:h.original,result,meta:h.meta,blend:'screen'},api,()=>{});
  assert.deepEqual(chunks,[[0,512],[512,1],[0,512],[512,1]]);
  assert.equal(h.writes.length,4);
  for(const [i,write] of h.writes.entries()) {
    assert.ok(write.imageData.raw instanceof Uint16Array);
    assert.deepEqual(Array.from(write.imageData.raw.slice(0,4)),[0,1,65535,32768]);
    assert.equal(write.imageData.raw.at(-1),i%2===0?1:513);
    assert.equal(write.targetBounds.top,i%2===0?0:512);
    assert.equal(write.replace,i%2===0);
  }
});

test('Apply can duplicate only the exact owned PS16 star layer, never a quick composite or an edit',async()=>{
  for(const change of ['none','source','icc','layer','opacity','saved','history','quick','region','blend','result','closed','late']) {
    const h=setup(),doc=h.source,meta={...h.meta,starEncoding:'black',sourceKey:'source-v1'};
    const result={...h.result,packed16:true};
    const api=async path=>{
      const bytes=path.includes('format=u16')?2:4;
      return new ArrayBuffer(meta.width*meta.height*4*bytes);
    };
    const preview=await h.host.canvasStarPreview(null,result,meta,h.background,'screen',api,()=>{});
    const tab=h.app.activeDocument;
    tab.colorProfileName=doc.colorProfileName='Display P3';
    preview.effect.opacity=preview.effect.fillOpacity=100;
    let copied=0;
    const duplicate=preview.effect.duplicate;
    preview.effect.duplicate=async target=>{copied++;assert.equal(target.id,doc.id);return duplicate(target);};
    if(change==='source') meta.sourceKey='source-v2';
    if(change==='icc') tab.colorProfileName='sRGB';
    if(change==='layer') preview.effectID=h.original.id;
    if(change==='opacity') preview.effect.opacity=75;
    if(change==='saved') tab.path='kept.psd';
    if(change==='history') tab.activeHistoryState.id++;
    if(change==='quick') preview.basis={visible:true};
    if(change==='region') preview.basis={region:{visible:true}};
    if(change==='blend') preview.effect.blendMode='normal';
    if(change==='result') result.image='other';
    if(change==='closed') await tab.closeWithoutSaving();
    if(change==='late') {
      const modal=h.host.core.executeAsModal;
      h.host.core.executeAsModal=async action=>{tab.activeHistoryState.id++;return modal(action);};
    }
    const before=h.writes.length;
    const output=await h.host.applyStarResult({doc,source:h.original,background:h.backdrop,preview,
      result,meta,blend:'screen',history:doc.activeHistoryState.id},api,()=>{});
    assert.equal(copied,change==='none'?1:0,change);
    assert.equal(h.writes.length-before,change==='none'?0:1,change);
    assert.notEqual(output.layer.id,preview.effect.id);
    assert.equal(output.layer.blendMode,'screen');
  }
});

test('interrupted or invalid packed result cannot create a preview tab or start a write',async()=>{
  const h=setup();
  let current=true;
  h.meta.height=h.source.height=513;
  const result={...h.result,height:513,packed16:true};
  const show=api=>h.host.canvasStarPreview(null,result,h.meta,null,'screen',api,()=>{},()=>current);
  await assert.rejects(show(async()=>new ArrayBuffer(32)),/长度/);
  let reads=0;
  await assert.rejects(show(async()=>{
    current=false;reads++;
    return new Uint16Array(512*h.meta.width*4).buffer;
  }),e=>e.stale===true);
  assert.equal(reads,1);assert.equal(h.history.length,0);
  assert.equal(h.app.documents.length,1);assert.equal(h.writes.length,0);
});

async function warmBasis(h) {
  const state=await h.host.canvasStarPreview(null,h.result,h.meta,h.background,'screen',h.api,()=>{});
  const doc=h.app.activeDocument;
  const bands=await h.host.readStarBasis('processed',h.meta,async(path,body,binary)=>{
    assert.match(path,/^\/star-basis\/processed\?end=[01]&y=0&rows=8$/);
    assert.equal(body,undefined);assert.equal(binary,true);
    return new Uint16Array(h.meta.width*8*3).fill(path.includes('end=1')?65535:0).buffer;
  },()=>true);
  state.basis=await h.host.installStarBasis(state,'r1',bands,h.meta,()=>true);
  return {state,doc,bands};
}

test('warm RGB16 reduction only adjusts one native opacity, keeps A/B and returns to exact pixels',async()=>{
  const h=setup(),{state,doc}=await warmBasis(h);
  const {group,high,effect}=state.basis;
  assert.equal(group.visible,false);assert.equal(group.blendMode,'screen');
  assert.deepEqual(group.layers.map(l=>l.blendMode),['normal','normal']);
  assert.equal(h.writes.length,3);
  assert.deepEqual(h.writes.slice(1).map(w=>w.imageData.raw[0]),[0,65535]);
  for(const w of h.writes.slice(1)) {
    assert.equal(w.documentID,doc.id);assert.equal(w.imageData.options.components,3);
    assert.equal(w.imageData.options.colorSpace,'RGB');assert.equal(w.replace,true);
  }
  for(const amount of [.05,.65,.42,1,0]) {
    assert.equal(await h.host.showStarBasis(state,amount,()=>true),true);
    assert.equal(high.opacity,100*amount);
    assert.equal(effect.visible,false);assert.equal(group.visible,true);
  }
  assert.equal(h.writes.length,3);assert.equal(h.reads(),1);
  assert.equal(h.source.layers.length,2);assert.equal(doc.layers.length,3);
  const show=(s,r,b=h.background)=>h.host.canvasStarPreview(s,r,h.meta,b,'screen',h.api,()=>{});
  const original=await show(state,null);
  assert.equal(group.visible,false);assert.equal(effect.visible,false);
  const again=await show(original,h.result);
  assert.equal(h.reads(),1);assert.equal(group.visible,false);assert.equal(effect.visible,true);
  assert.equal(await h.host.showStarBasis(again,.4,()=>true),true);
  const exact=await show(again,{...h.result,image:'newer'});
  assert.equal(group.visible,false);assert.equal(effect.visible,true);assert.equal(h.reads(),2);
  assert.equal(doc.layers.filter(l=>l.kind==='group').length,1);
  const changed=await show(exact,h.result,{...h.background,key:'newRevision'});
  assert.equal(changed.basis,null);assert.equal(doc.layers.some(l=>l.id===group.id),false);
});

function fakeView(h,doc) {
  doc.zoom=100;
  const viewInfo={visible:true,tabGroupPartKind:'tabItem',activeView:{globalBounds:{left:52,top:116,right:2074,bottom:1379}}};
  const viewTransform=[1.25,0,0,1.25,2032.5,1400];
  const zoom={_value:1};
  h.action.batchPlay=async requests=>{
    assert.deepEqual(Array.from(requests,r=>r._target[0]._property),['viewInfo','viewTransform','zoom']);
    assert.ok(requests.every(r=>r._target[1]._id===doc.id));
    return [{viewInfo},{viewTransform},{zoom}];
  };
  return {viewInfo,viewTransform,zoom};
}

test('an active unrotated Photoshop view covers the full native rectangle including a transition margin',async()=>{
  const h=setup(),{doc,state}=await warmBasis(h);
  doc.width=6064;doc.height=4040;
  const {viewTransform,zoom}=fakeView(h,doc);
  assert.deepEqual(Array.from(await h.host.starView(state)),[1984,1352,4103,2711]);
  state.basis.effect.visible=false;
  assert.equal(await h.host.starView(state),null);
  state.basis.effect.visible=true;
  await h.host.showStarBasis(state,.55,()=>true);
  assert.deepEqual(Array.from(await h.host.starView(state)),[1984,1352,4103,2711]);
  viewTransform.splice(0,6,.625,0,0,.625,-100,3800.4);
  zoom._value=2;doc.zoom=200;
  assert.deepEqual(Array.from(await h.host.starView(state)),[0,3752,959,4040]);
});

test('missing, ambiguous, rotated, offscreen or oversized views automatically decline a region',async()=>{
  const h=setup(),{doc,state}=await warmBasis(h);
  await h.host.showStarBasis(state,.6,()=>true);
  doc.width=6064;doc.height=4040;
  const changes=[
    v=>v.viewInfo.visible=false,v=>v.viewInfo.activeView=null,v=>v.viewInfo.tabGroupPartKind='floating',
    v=>v.viewTransform[1]=.07,v=>v.viewTransform[0]=-1.25,v=>v.viewTransform[4]=NaN,
    v=>v.viewTransform[4]=-5000,v=>v.viewInfo.activeView.globalBounds.right=4500,
    v=>v.zoom._value=.5,v=>doc.zoom=undefined,v=>doc.zoom=125,v=>v.viewInfo.activeView.globalBounds.right=Infinity,
    v=>h.action.batchPlay=async()=>{throw Error('unsupported');},
    v=>doc.activeHistoryState.id++
  ];
  for(const change of changes) {
    change(fakeView(h,doc));
    assert.equal(await h.host.starView(state),null,String(change));
  }
});

test('an exact region replaces stars inside the quick group and never survives A/B or a new view',async()=>{
  const h=setup(),{doc,state}=await warmBasis(h),current=()=>true;
  await h.host.showStarBasis(state,.45,current);
  const {viewTransform,viewInfo}=fakeView(h,doc);
  viewTransform[4]=124;viewTransform[5]=0;
  viewInfo.activeView.globalBounds.right=252;
  const box=await h.host.starView(state),raw=new Uint16Array(296*8*4);
  assert.deepEqual(Array.from(box),[76,0,372,8]);
  assert.equal(await h.host.showStarRegion(state,box,raw.slice(4),current),false);
  viewTransform[4]+=200;
  assert.equal(await h.host.showStarRegion(state,box,raw,current),false);
  viewTransform[4]-=200;
  h.host.core.redrawDocument=async()=>{throw Error('timeout');};
  assert.equal(await h.host.showStarRegion(state,box,raw,current),true);
  delete h.host.core.redrawDocument;
  const {group}=state.basis,write=h.writes.at(-1);
  assert.equal(group.layers.length,3);assert.equal(group.layers[0].id,write.layerID);
  assert.equal(group.layers[0].opacity,100);assert.equal(group.layers[0].blendMode,'normal');
  assert.equal(write.documentID,doc.id);assert.equal(write.targetBounds.left,76);
  assert.equal(write.imageData.options.components,4);assert.equal(write.imageData.raw,raw);
  assert.equal(h.source.layers.length,2);
  assert.equal(await h.host.hideStarRegion(state),true);
  assert.equal(group.layers.length,2);
  assert.equal(await h.host.showStarRegion(state,box,raw,current),true);
  const original=await h.host.canvasStarPreview(state,null,h.meta,h.background,'screen',h.api,()=>{});
  assert.equal(group.visible,false);assert.equal(group.layers.length,2);
  assert.equal(await h.host.showStarBasis(original,.25,current),false);
  const next=await h.host.canvasStarPreview(original,h.result,h.meta,h.background,'screen',h.api,()=>{});
  assert.equal(await h.host.showStarBasis(next,.25,current),true);
  assert.equal(await h.host.showStarRegion(next,box,raw,current),true);
  doc.activeHistoryState.id++;
  assert.equal(await h.host.hideStarRegion(next),false);
});

test('non-affine edits clip only a preview patch onto the prior full star result and release it on a drag',async()=>{
  const h=setup(),{doc,state}=await warmBasis(h),current=()=>true;
  const {viewTransform,viewInfo}=fakeView(h,doc);
  viewTransform[4]=124;viewTransform[5]=0;
  viewInfo.activeView.globalBounds.right=252;
  const box=await h.host.starView(state),raw=new Uint16Array(296*8*4);
  assert.equal(await h.host.showStarRegion(state,box,raw,current),true);
  const patch=state.basis.region;
  assert.equal(patch.isClippingMask,true);
  assert.equal(doc.layers[doc.layers.indexOf(patch)+1].id,state.effectID);
  assert.equal(state.basis.group.visible,false);
  assert.equal(await h.host.showStarBasis(state,.2,current),true);
  assert.equal(doc.layers.includes(patch),false);assert.equal(state.basis.region,null);
  assert.equal(state.basis.high.opacity,20);assert.equal(state.basis.effect.visible,false);
});

test('a neutral low endpoint copies the same source pixels directly without a second download',async()=>{
  const h=setup(),current=()=>true;
  const state=await h.host.canvasStarPreview(null,h.result,h.meta,h.background,'screen',h.api,()=>{});
  const seen=[],disposed=[];
  h.host.imaging.getPixels=async options=>{
    seen.push(options);
    return {level:0,sourceBounds:options.sourceBounds,imageData:{width:h.source.width,height:8,components:4,
      componentSize:16,hasAlpha:true,dispose(){disposed.push(options.layerID);}}};
  };
  const reads=[];
  const bands=await h.host.readStarBasis('processed',h.meta,async path=>{
    reads.push(path);return new Uint16Array(h.meta.width*8*3).buffer;
  },current,true);
  assert.equal(reads.length,1);assert.match(reads[0],/end=1/);
  assert.equal(seen.length,0);
  const basis=await h.host.installStarBasis(state,'neutral',bands,h.meta,current);
  state.basis=basis;
  assert.ok(basis);assert.equal(seen.length,1);
  assert.equal(seen[0].layerID,h.original.id);assert.equal(seen[0].documentID,h.source.id);
  assert.equal(seen[0].componentSize,16);assert.equal(seen[0].applyAlpha,false);
  assert.deepEqual(disposed,[h.original.id]);
  assert.equal(h.writes[1].documentID,state.docID);assert.equal(h.writes[1].replace,true);
  assert.equal(h.writes[1].layerID,basis.group.layers[1].id);
  assert.equal(h.writes[2].layerID,basis.high.id);
  h.host.imaging.getPixels=async options=>({level:0,sourceBounds:{...options.sourceBounds,left:1},
    imageData:{width:h.source.width-1,height:8,componentSize:16,dispose(){disposed.push('invalid');}}});
  await assert.rejects(h.host.installStarBasis(state,'changed',bands,h.meta,current),/星点/);
  assert.equal(disposed.at(-1),'invalid');assert.equal(h.operations.at(-1),'rollback');
});

test('no late or out-of-session opacity updates and no deletion of edited layers',async()=>{
  const h=setup(),{state,doc}=await warmBasis(h);
  const show=()=>h.host.showStarBasis(state,.4,()=>true);
  assert.equal(await h.host.showStarBasis(state,.4,()=>false),false);
  assert.equal(await h.host.showStarBasis(state,1.01,()=>true),false);
  h.app.activeDocument=h.source;assert.equal(await show(),false);
  h.app.activeDocument=doc;doc.activeHistoryState.id++;
  assert.equal(await show(),false);
  assert.equal(state.basis.high.opacity,100);
  const next=await h.host.canvasStarPreview(state,h.result,h.meta,h.background,'screen',h.api,()=>{});
  assert.notEqual(next.docID,state.docID);
  assert.ok(h.app.documents.includes(doc));
  assert.ok(doc.layers.includes(state.basis.group));
  assert.ok(state.basis.effect.visible);assert.equal(state.basis.group.visible,false);
});

test('a manually edited preview is never overwritten, closed or used as a cached A/B result',async()=>{
  const h=setup(),current=()=>true;
  const state=await h.host.canvasStarPreview(null,h.result,h.meta,h.background,'screen',h.api,()=>{});
  const doc=h.app.activeDocument,amount=h.operations.length;
  doc.activeHistoryState.id++;
  const before=doc.layers.slice();
  assert.equal(await h.host.installStarBasis(state,'changed',[[],[]],h.meta,current),null);
  assert.equal(h.operations.length,amount);
  const next=await h.host.canvasStarPreview(state,h.result,h.meta,h.background,'screen',h.api,()=>{});
  assert.notEqual(next.docID,doc.id);
  assert.equal(h.reads(),2);
  assert.deepEqual(doc.layers,before);
  assert.equal(h.operations.includes('closeDocument'),false);
  const other=h.document('another source');
  const changed=await h.host.canvasStarPreview(state,h.result,{...h.meta,docID:other.id},null,'screen',h.api,()=>{});
  assert.notEqual(changed.docID,doc.id);
  assert.ok(h.app.documents.includes(doc));
  assert.equal(h.operations.includes('closeDocument'),false);
});

for(const role of ['effect','background','group','high','low','original']) {
  test('a visibility edit outside history detaches the preview: '+role,async()=>{
    const h=setup(),warm=await warmBasis(h),doc=warm.doc;
    let state=warm.state;
    if(role==='high'||role==='low') await h.host.showStarBasis(state,.7,()=>true);
    if(role==='original') state=await h.host.canvasStarPreview(state,null,h.meta,h.background,'screen',h.api,()=>{});
    assert.ok(h.host.ownsStarPreview(state,doc));
    const layer={effect:state.basis.effect,group:state.basis.group,high:state.basis.high,low:state.basis.group.layers[1],
      background:doc.layers.find(l=>l.id===state.backgroundLayerID),original:doc.layers.find(l=>l.id===state.originalID)}[role];
    const before=layer.visible,history=doc.activeHistoryState.id;
    layer.visible=!before;
    assert.equal(h.host.ownsStarPreview(state,doc),false);
    assert.equal(await h.host.showStarBasis(state,.35,()=>true),false);
    const next=await h.host.canvasStarPreview(state,h.result,h.meta,h.background,'screen',h.api,()=>{});
    assert.notEqual(next.docID,doc.id);
    assert.ok(h.app.documents.includes(doc));
    assert.equal(doc.activeHistoryState.id,history);
    assert.equal(layer.visible,!before);
  });
}

test('a saved preview loses all ownership even if Photoshop keeps the same history id',async()=>{
  const h=setup(),{state,doc}=await warmBasis(h);
  assert.equal(h.host.ownsStarPreview(state,doc),true);
  doc.path='D:/photo/test.psd';
  assert.equal(h.host.ownsStarPreview(state,doc),false);
  assert.equal(await h.host.showStarBasis(state,.55,()=>true),false);
  assert.equal(await h.host.starView(state),null);
  const next=await h.host.canvasStarPreview(state,h.result,h.meta,h.background,'screen',h.api,()=>{});
  assert.notEqual(next.docID,doc.id);
  assert.ok(h.app.documents.includes(doc));
});

test('only a matching preview history may replace the last drag step',async()=>{
  const h=setup(),{state,doc}=await warmBasis(h);
  const restored=[];
  let active={id:doc.activeHistoryState.id},counter=200;
  Object.defineProperty(doc,'activeHistoryState',{get:()=>active,set:value=>{restored.push(value.id);active=value;}});
  Object.defineProperty(state.basis.high,'opacity',{set:()=>{active={id:counter+=2};}});
  const show=strength=>h.host.showStarBasis(state,strength,()=>true);
  await show(.1);const anchor=active.id;
  await show(.3);await show(.6);await show(.2);
  assert.deepEqual(restored,[anchor,anchor]);
  const external=active={id:500};
  assert.equal(await show(.8),false);
  assert.equal(doc.activeHistoryState,external);
  assert.deepEqual(restored,[anchor,anchor]);
  assert.equal(h.source.activeHistoryState.id,1);
});

test('Photoshop grouping can preserve the reverse stack order of hidden inputs',async()=>{
  const h=setup(),{state,doc,bands}=await warmBasis(h);
  const create=doc.createLayerGroup;
  doc.createLayerGroup=async options=>{
    const group=await create(options),[high,low]=group.layers;
    group.layers.reverse();
    high.move=(other,place)=>{
      assert.equal(other,low);assert.equal(place,'placeBefore');group.layers.reverse();
    };
    return group;
  };
  const basis=await h.host.installStarBasis(state,'r2',bands,h.meta,()=>true);
  assert.equal(basis.group.layers[0].id,basis.high.id);
  assert.equal(doc.layers.filter(layer=>layer.kind==='group').length,1);
});

test('partial, stale or oversized preview downloads cannot start an installation',async()=>{
  const h=setup();let reads=0,current=true;
  const read=(meta,api)=>h.host.readStarBasis('id',meta,api,()=>current);
  const expired=async()=>{reads++;current=false;return new ArrayBuffer(h.meta.width*8*6);};
  assert.equal(await read({...h.meta,size:32},expired),null);
  assert.equal(await read({...h.meta,width:7000,height:5000},expired),null);
  assert.equal(await read(h.meta,async()=>new ArrayBuffer(20)),null);
  assert.equal(await read(h.meta,expired),null);
  assert.equal(reads,1);assert.equal(h.history.length,0);
});

test('canceling while installing restores the preview and releases image data',async()=>{
  const h=setup(),{state,doc,bands}=await warmBasis(h);
  const before=doc.layers.slice(),writes=h.writes.length;
  await assert.rejects(h.host.installStarBasis(state,'r2',bands,h.meta,()=>h.writes.length===writes),/停止/);
  assert.deepEqual(doc.layers,before);
  assert.equal(h.operations.at(-1),'rollback');assert.equal(h.operations.at(-2),'dispose');
  assert.equal(h.source.layers.length,2);
});

test('32-bit unsupported blend modes reject without converting either document',async()=>{
  const h=setup(32);
  assert.deepEqual(Array.from(h.host.starBlendModes(h.source)),['normal','lighten','linearDodge','lighterColor']);
  await assert.rejects(h.host.canvasStarPreview(null,null,h.meta,h.background,'screen',h.api,()=>{}),/32 位/);
  assert.equal(h.app.documents.length,1);assert.equal(h.source.bitsPerChannel,32);
  assert.equal(h.original.blendMode,'normal');assert.equal(h.reads(),0);
});

test('scaled results reject before creating or changing any Photoshop document',async()=>{
  const h=setup();
  await assert.rejects(h.host.canvasStarPreview(null,{...h.result,width:1600},h.meta,null,'lighten',h.api,()=>{}),/完整分辨率/);
  assert.equal(h.app.documents.length,1);assert.equal(h.operations.length,0);
});

test('gray corrected stars keep Linear Light and remain recognizable after a rename',async()=>{
  const h=setup(16);h.original.blendMode='linearLight';h.original.name='User renamed stars';
  assert.equal(h.host.starEncoding(h.source,h.original),'gray');
  const state=await h.host.canvasStarPreview(null,null,h.meta,h.background,'linearLight',h.api,()=>{});
  const preview=h.app.documents.find(doc=>doc.id===state.docID);
  assert.equal(preview.layers.find(layer=>layer.id===state.starLayerID).blendMode,'linearLight');
  assert.equal(h.host.starEncoding(h.source,h.backdrop),'black');
  const float=setup(32);assert.equal(float.host.starEncoding(float.source,float.original),'signed');
});
