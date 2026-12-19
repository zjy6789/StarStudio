const assert=require('node:assert/strict');
const test=require('node:test');
const setup=require('./star_canvas_host.js');

test('editable glow and reduced stars form one undoable output with or without a background',async()=>{
  for(const paired of [false,true]) {
    const h=setup(),doc=h.source;
    h.original.visible=true;h.backdrop.visible=true;
    const result={...h.result,glowImage:'halo',packed16:true,rgb16:true};
    const meta={...h.meta,starEncoding:'black'};
    const api=async path=>{
      assert.match(path,/^\/images\/(processed|halo)\?/);
      assert.ok(path.endsWith(path.includes('/halo?')?'format=u16':'format=rgb16'));
      return new Uint16Array(doc.width*doc.height*3).fill(path.includes('/halo?')?1000:4000).buffer;
    };
    const {layer,root}=await h.host.applyStarResult({doc,source:h.original,background:paired?h.backdrop:null,
      result,meta,blend:'screen',history:1},api,()=>{});
    assert.equal(root.layers.length,paired?3:2);assert.equal(root.layers[1],layer);
    assert.equal(root.blendMode,paired?'normal':'screen');
    assert.equal(root.layers[0].name,'stars_glow');assert.equal(root.layers[0].blendMode,'screen');
    assert.equal(root.layers[0].opacity,100);assert.equal(layer.opacity,100);
    assert.equal(h.writes[1].imageData.raw[0],1000);assert.equal(h.writes[0].imageData.raw[0],4000);
    assert.equal(h.writes[1].imageData.options.components,3);
    assert.equal(h.history.length,1);assert.equal(h.visible(h.original.id),false);
    assert.equal(h.visible(h.backdrop.id),!paired);
    assert.equal(h.operations.at(-1),'commit');
  }
});

test('gray stars keep the correction inside a Linear Light group with an additive glow',async()=>{
  for(const paired of [false,true]) {
    const h=setup(),doc=h.source;
    h.original.visible=h.backdrop.visible=true;
    const {root,layer}=await h.host.applyStarResult({doc,source:h.original,background:paired?h.backdrop:null,
      meta:{...h.meta,starEncoding:'gray'},result:{...h.result,packed16:true,glowImage:'halo'},blend:'linearLight'},
      async path=>new Uint16Array(doc.width*doc.height*(path.includes('halo')?3:4)).buffer,()=>{});
    const group=paired?root.layers[0]:root;
    assert.equal(group.blendMode,'linearLight');assert.equal(group.layers[1],layer);
    assert.equal(layer.blendMode,'normal');assert.equal(group.layers[0].blendMode,'linearDodge');
    // Reopening the PSD leaves the layer tree but no panel session records.
    const [light]=group.layers;
    layer.parent=light.parent=group;
    assert.equal(h.host.starEncoding(doc,layer),'gray');
    assert.equal(h.host.starEncoding(doc,light),'black');
    const mode=group.blendMode;
    group.blendMode='normal';
    assert.equal(h.host.starEncoding(doc,layer),'black');
    group.blendMode=mode;
    light.name='Unrelated lighting';
    assert.equal(h.host.starEncoding(doc,layer),'black');
    if(paired) {assert.equal(root.blendMode,'normal');assert.equal(root.layers[1].name,'背景副本');}
    assert.equal(h.history.length,1);assert.equal(h.visible(h.original.id),false);
  }
});

for(const gray of [false,true]) for(const paired of [false,true])
  test('a reopened split pair leaves no old halo on reapply, gray='+gray+', paired='+paired,async()=>{
    const h=setup(),doc=h.source,blend=gray?'linearLight':'screen';
    h.original.visible=h.backdrop.visible=true;
    const meta={...h.meta,starEncoding:gray?'gray':'black'};
    const first=await h.host.applyStarResult({doc,source:h.original,background:paired?h.backdrop:null,meta,
      result:{...h.result,packed16:true,glowImage:'halo'},blend},
      async path=>new Uint16Array(doc.width*doc.height*(path.includes('halo')?3:4)).buffer,()=>{});
    const pair=gray && paired?first.root.layers[0]:first.root;
    for(const layer of first.root.layers) layer.parent=first.root;
    for(const layer of pair.layers) layer.parent=pair;
    const [light,stars]=pair.layers;
    assert.equal(h.visible(light.id),true);
    // A new plugin session has no previous output IDs to archive.
    const next=await h.host.applyStarResult({doc,source:stars,background:first.background,
      meta,result:h.result,blend},h.api,()=>{});
    assert.equal(h.visible(light.id),false);
    assert.equal(h.visible(stars.id),false);
    assert.equal(h.visible(next.layer.id),true);
    assert.equal(h.visible(h.backdrop.id),!paired);
    assert.equal(h.history.length,2);
  });

for(const renamed of [false,true])
  test('reapplying split stars alone leaves the backdrop and unrelated lighting visible, renamed='+renamed,async()=>{
    const h=setup(),doc=h.source,meta={...h.meta,starEncoding:'black'};
    h.original.visible=h.backdrop.visible=true;
    const {root,layer,background}=await h.host.applyStarResult({doc,source:h.original,background:h.backdrop,
      meta,result:{...h.result,packed16:true,glowImage:'halo'},blend:'screen'},
      async path=>new Uint16Array(doc.width*doc.height*(path.includes('halo')?3:4)).buffer,()=>{});
    const [light]=root.layers;
    if(renamed) light.name='Hand-painted streaks';
    const custom=h.layer(doc,'Foreground illumination');
    custom.visible=true;
    root.layers.push(custom);
    for(const item of root.layers) item.parent=root;
    layer.opacity=0;
    const next=await h.host.applyStarResult({doc,source:layer,meta,result:h.result,blend:'screen'},h.api,()=>{});
    assert.equal(h.visible(light.id),renamed);
    assert.equal(h.visible(custom.id),true);
    assert.equal(h.visible(background.id),true);
    assert.equal(h.visible(next.layer.id),true);
  });

test('split output declines nonstandard gamma before modifying the project',async()=>{
  const h=setup();
  h.action.batchPlay=async()=>[{colorSettings:{RGBBlendGamma:true}}];
  await assert.rejects(h.host.applyStarResult({doc:h.source,source:h.original,blend:'screen',
    result:{...h.result,glowImage:'halo'},meta:{...h.meta,starEncoding:'black'}},h.api,()=>{}),/独立辉光/);
  assert.equal(h.history.length,0);assert.equal(h.writes.length,0);
});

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

test('editing, hiding layers or saving a float preview keeps that document on refresh or cleanup',async()=>{
  for(const change of ['history','visibility','path','modal']) {
    const h=setup(32);h.meta.id='input';
    const show=(state,id)=>h.host.canvasFloatPreview(state,id,h.meta,'result',h.api,()=>{});
    const first=await show(null,'corrected'),tab=h.app.activeDocument;
    if(change==='history') tab.activeHistoryState.id++;
    if(change==='visibility') tab.layers[0].visible=false;
    if(change==='path') tab.path='saved.psd';
    if(change==='modal') {
      const modal=h.host.core.executeAsModal;
      h.host.core.executeAsModal=action=>{tab.activeHistoryState.id++;return modal(action);};
    }
    const rows=h.writes.length;
    const next=await show(first,'another');
    assert.notEqual(next.docID,first.docID,change);
    assert.ok(h.writes.slice(rows).every(w=>w.documentID!==first.docID));
    await h.host.closeFloatPreview(first);
    assert.ok(h.app.documents.includes(tab));
    await h.host.closeFloatPreview(next);
    assert.deepEqual(h.app.documents,[h.source,tab]);
  }
});

test('float cleanup validates ownership again inside Photoshop before closing the tab',async()=>{
  const h=setup(32);h.meta.id='input';
  const first=await h.host.canvasFloatPreview(null,'result',h.meta,'preview',h.api,()=>{});
  const tab=h.app.activeDocument,modal=h.host.core.executeAsModal;
  h.host.core.executeAsModal=action=>{tab.path='edit.psd';return modal(action);};
  await h.host.closeFloatPreview(first);
  assert.ok(h.app.documents.includes(tab));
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
  assert.equal(first.background,first.root.layers[1]);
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

test('switching to another photo while receiving star pixels or entering the modal prevents writeback',async()=>{
  for(const during of ['download','modal']) {
    const h=setup(),doc=h.source,other=h.document('unrelated portrait');
    const result={...h.result,packed16:true},meta={...h.meta,starEncoding:'black'};
    const preview=await h.host.canvasStarPreview(null,null,meta,h.background,'screen',h.api,()=>{});
    const modal=h.host.core.executeAsModal;
    h.host.core.executeAsModal=async action=>{
      if(during==='modal') h.app.activeDocument=other;
      return modal(action);
    };
    const read=async()=>{
      if(during==='download') h.app.activeDocument=other;
      return new Uint16Array(meta.width*meta.height*4).buffer;
    };
    const written=h.writes.length;
    await assert.rejects(h.host.applyStarResult({doc,source:h.original,background:h.backdrop,blend:'screen',
      result,meta,history:doc.activeHistoryState.id,preview},read,()=>{}),/当前文档/);
    assert.equal(h.app.activeDocument,other);
    assert.equal(h.writes.length,written);
    assert.deepEqual(doc.layers,[h.original,h.backdrop]);
    assert.equal(other.layers.length,0);
  }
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
  h.source.title='first-title.psd';
  let state=await h.host.canvasStarPreview(null,h.result,h.meta,h.background,'lighten',h.api,()=>{});
  h.source.title='second-title.psd';
  const alternate=h.layer(h.source,'other background');h.source.layers.push(alternate);
  h.app.activeDocument=h.source;
  state=await h.host.canvasStarPreview(state,h.result,h.meta,{doc:h.source,layer:alternate,key:'history1'},'screen',h.api,()=>{});
  const doc=h.app.documents.find(d=>d.id===state.docID);
  assert.equal(h.reads(),1);assert.equal(h.writes.length,1);
  assert.equal(h.operations.filter(op=>op==='copyDocument').length,1);
  assert.equal(h.app.activeDocument,h.source);assert.equal(doc.layers.length,2);
  assert.match(doc.name,/星点加工预览/);assert.doesNotMatch(doc.name,/first-title/);
  assert.equal(doc.layers[0].blendMode,'screen');
  state=await h.host.canvasStarPreview(state,h.result,h.meta,null,'colorDodge',h.api,()=>{});
  assert.equal(doc.layers.length,1);assert.equal(h.reads(),1);
});

function skyWithAdjustments() {
  const h=setup(),doc=h.source;
  h.backdrop.visible=true;
  for(const visible of [false,true]){
    const item=h.layer(doc,'sky detail');
    item.isClippingMask=true;item.visible=visible;item.opacity=visible?37:56;
    doc.layers.splice(1,0,item);
  }
  return h;
}

test('a clipped sky stays editable and separate from stars, even when changing preview background',async()=>{
  const h=skyWithAdjustments(),doc=h.source;
  const preview=await h.host.canvasStarPreview(null,h.result,h.meta,h.background,'screen',h.api,()=>{});
  const tab=h.app.activeDocument;
  const check=group=>{
    assert.deepEqual(group.layers.map(l=>[l.opacity,l.visible,!!l.isClippingMask]),[[37,true,true],[56,false,true],[75,true,false]]);
  };
  check(tab.layers[1]);
  assert.equal(tab.layers[0].id,preview.effectID);
  await h.host.canvasStarPreview(preview,h.result,h.meta,null,'screen',h.api,()=>{});
  assert.equal(tab.layers.length,1);
  const output=await h.host.applyStarResult({doc,source:h.original,background:h.backdrop,blend:'screen',
    result:h.result,meta:h.meta,preview},h.api,()=>{});
  check(output.root.layers[1]);
  assert.equal(output.background,output.root.layers[1].layers[2]);
  const retained=doc.layers.find(g=>g.layers?.includes(h.backdrop));
  assert.equal(retained.opacity,0);check(retained);
  assert.equal(output.root.layers[0],output.layer);
});

test('a changed visibility inside a sky preview protects the edited document',async()=>{
  const h=skyWithAdjustments();
  const preview=await h.host.canvasStarPreview(null,h.result,h.meta,h.background,'screen',h.api,()=>{});
  const tab=h.app.activeDocument;
  assert.ok(h.host.ownsStarPreview(preview,tab));
  preview.backdrop.layers[0].visible=false;
  assert.ok(!h.host.ownsStarPreview(preview,tab));
});

test('missing sky adjustments or selecting the clipped effect instead of its base fails before publication',async()=>{
  const h=skyWithAdjustments(),doc=h.source;
  const first=doc.layers.slice();
  const apply=background=>h.host.applyStarResult({doc,source:h.original,background,blend:'screen',
    result:h.result,meta:h.meta},h.api,()=>{});
  await assert.rejects(apply(doc.layers[1]),/底图/);
  const duplicate=doc.duplicateLayers;
  doc.duplicateLayers=(items,target)=>duplicate(items.slice(1),target);
  await assert.rejects(apply(h.backdrop),/剪贴/);
  assert.equal(h.operations.at(-1),'rollback');
  assert.deepEqual(doc.layers,first);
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
  await h.host.applyStarResult({doc:h.source,source:h.original,result,meta:h.meta,blend:'screen',preview:state},api,()=>{});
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

test('verified RGB16 uses opaque bands on preview and Apply, keeping the source metadata and sparse reference',async()=>{
  const h=setup(),meta={...h.meta,starEncoding:'black'};
  const result={...h.result,packed16:true,rgb16:true,basisChanges:true};
  const read=async path=>{
    assert.match(path,/format=rgb16$/);
    const data=new Uint16Array(meta.width*meta.height*3).fill(314);
    data.set([1,2,65535]);
    return data.buffer;
  };
  let reference;
  const preview=await h.host.canvasStarPreview(null,result,meta,null,'screen',read,()=>{},()=>true,b=>{reference=b;});
  h.writes[0].imageData.raw.fill(0);
  const [,high]=await h.host.readStarBasis('id',meta,async()=>new Uint32Array([0]).buffer,()=>true,true,reference);
  await h.host.applyStarResult({doc:h.source,source:h.original,result,meta,blend:'screen',preview},read,()=>{});
  assert.equal(h.writes.length,2);
  assert.equal(meta.components,4);
  assert.ok(h.writes.every(b=>b.imageData.options.components===3 && b.imageData.options.fullRange));
  assert.deepEqual(Array.from(high[0].raw.subarray(0,4)),[1,2,65535,314]);
  assert.deepEqual(high[0].raw,h.writes[1].imageData.raw);
});

test('RGB16 refuses inconsistent sizes and never changes correction layers',async()=>{
  const h=setup(),result={...h.result,packed16:true,rgb16:true};
  const render=(starEncoding,api)=>h.host.canvasStarPreview(null,result,{...h.meta,starEncoding},null,'screen',api,()=>{});
  await assert.rejects(render('black',async()=>new ArrayBuffer(h.meta.width*h.meta.height*8)),/长度/);
  assert.equal(h.history.length,0);
  await render('gray',async path=>{
    assert.match(path,/format=u16$/);
    return new ArrayBuffer(h.meta.width*h.meta.height*8);
  });
  assert.equal(h.writes[0].imageData.options.components,4);
});

test('only two PS16 requests can overlap and reversed responses still write top to bottom',async()=>{
  const h=setup(),reads=[],pending=[];
  h.meta.width=h.source.width=8;
  h.meta.height=h.source.height=1025;
  const result={...h.result,width:8,height:1025,packed16:true};
  const api=path=>new Promise(resolve=>{
    const params=new URL('http://localhost'+path).searchParams;
    const y=Number(params.get('y')),rows=Number(params.get('rows'));
    reads.push(y);
    pending.push(()=>resolve(new Uint16Array(8*4*rows).fill(y+1).buffer));
  });
  const done=h.host.canvasStarPreview(null,result,h.meta,null,'screen',api,()=>{});
  await new Promise(setImmediate);
  assert.deepEqual(reads,[0,512]);
  pending[1]();
  await new Promise(setImmediate);
  assert.deepEqual(reads,[0,512,1024]);
  pending[2]();
  await new Promise(setImmediate);
  assert.equal(h.history.length,0);
  pending[0]();
  await done;
  assert.deepEqual(h.writes.map(w=>[w.targetBounds.top,w.imageData.raw[0]]),[[0,1],[512,513],[1024,1025]]);
});

test('a failed PS16 request drains its sibling without starting another read or opening a tab',async()=>{
  const h=setup();
  h.meta.height=h.source.height=1025;
  const result={...h.result,height:1025,packed16:true};
  let reads=0,complete,settled=false;
  const api=async()=>{
    if(++reads===1) throw Error('stripe unavailable');
    return new Promise(resolve=>{complete=resolve;});
  };
  const done=assert.rejects(h.host.canvasStarPreview(null,result,h.meta,null,'screen',api,()=>{}),
    /stripe unavailable/).then(()=>{settled=true;});
  await new Promise(setImmediate);
  assert.equal(reads,2);
  assert.equal(settled,false);
  complete(new Uint16Array(h.meta.width*512*4).buffer);
  await done;
  assert.equal(reads,2);assert.equal(h.app.documents.length,1);assert.equal(h.history.length,0);
});

test('Apply can duplicate only the exact owned PS16 star layer, never a quick composite or an edit',async()=>{
  for(const change of ['none','source','icc','untagged','layer','opacity','saved','history','quick','region','blend','result','closed','late']) {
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
    if(change==='untagged') Object.defineProperty(doc,'colorProfileName',{get(){throw Error('Unknown color profile');}});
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

test('a delayed first star preview never replaces a different photo selected before the modal starts',async()=>{
  for(const delayed of ['modal','pixels']) {
    const h=setup(),other=h.document('another photo'),modal=h.host.core.executeAsModal;
    h.host.core.executeAsModal=async action=>{
      if(delayed==='modal')h.app.activeDocument=other;
      return modal(action);
    };
    const read=async()=>{
      h.app.activeDocument=other;
      return new Uint16Array(h.meta.width*h.meta.height*4).buffer;
    };
    const result=delayed==='pixels'?{...h.result,packed16:true}:null;
    await assert.rejects(h.host.canvasStarPreview(null,result,h.meta,h.background,'screen',read,()=>{}),
      error=>error.stale===true,delayed);
    assert.equal(h.app.activeDocument,other);
    assert.equal(h.operations.includes('copyDocument'),false);
    assert.equal(h.history.length,0);
  }
});

test('an explicit start from the same photo cloud preview can open the first star preview',async()=>{
  const h=setup(),cloud=h.document('cloud');
  h.app.activeDocument=cloud;
  const state=await h.host.canvasStarPreview(null,null,h.meta,h.background,'screen',h.api,()=>{},undefined,null,cloud.id);
  assert.equal(h.app.activeDocument.id,state.docID);
  assert.equal(state.sourceDocID,h.source.id);
  assert.ok(h.app.documents.includes(cloud));
});

test('closing the preview during download does not recreate the tab when pixels arrive',async()=>{
  const h=setup(),meta={...h.meta,starEncoding:'black'};
  const state=await h.host.canvasStarPreview(null,null,meta,h.background,'screen',h.api,()=>{});
  const tab=h.app.activeDocument;
  const api=async()=>{
    await tab.closeWithoutSaving();
    return new ArrayBuffer(meta.width*meta.height*8);
  };
  await assert.rejects(h.host.canvasStarPreview(state,{...h.result,packed16:true},meta,h.background,'screen',
    api,()=>{}),e=>e.stale===true);
  assert.deepEqual(h.app.documents.map(d=>d.id),[h.source.id]);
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

test('gray star endpoints interpolate encoded data inside their own Linear Light group',async()=>{
  const h=setup(),meta={...h.meta,starEncoding:'gray'};
  const state=await h.host.canvasStarPreview(null,h.result,meta,h.background,'linearLight',h.api,()=>{});
  const bands=await h.host.readStarBasis('processed',meta,async()=>new Uint16Array(meta.width*8*3).buffer,()=>true);
  state.basis=await h.host.installStarBasis(state,'gray',bands,meta,()=>true);
  assert.equal(state.basis.group.blendMode,'linearLight');
  const doc=h.host.app.activeDocument;
  const {viewTransform,viewInfo}=fakeView(h,doc);
  viewTransform[4]=124;viewTransform[5]=0;viewInfo.activeView.globalBounds.right=252;
  const box=await h.host.starView(state);
  assert.deepEqual(Array.from(box),[76,0,372,8]);
  assert.ok(await h.host.showStarRegion(state,box,new Uint16Array(296*8*4),()=>true));
  assert.ok(state.basis.region.isClippingMask);
  assert.equal(await h.host.showStarBasis(state,.4,()=>true),true);
  assert.equal(state.basis.region,null);
  assert.ok(await h.host.showStarRegion(state,box,new Uint16Array(296*8*4),()=>true));
  assert.equal(state.basis.group.layers[0].id,state.basis.region.id);
  assert.equal(state.basis.high.opacity,40);assert.equal(state.basis.high.blendMode,'normal');
  assert.equal(state.basis.visible,true);
});

test('glow curvature maps only preview opacity while preserving exact endpoints',async()=>{
  const h=setup(),{state}=await warmBasis(h);
  state.basis.curve=.05;
  for(const value of [0,.5,.25,1]){
    assert.equal(await h.host.showStarBasis(state,value,()=>true),true);
    assert.equal(state.basis.high.opacity,100*(value+.05*value*(1-value)));
  }
});

test('gamma-corrected or unknown Normal blending keeps the exact result and skips endpoint downloads',async()=>{
  for(const value of [true,undefined,1,'false','error']) {
    const h=setup();
    h.action.batchPlay=async requests=>{
      assert.equal(requests.length,1);assert.equal(requests[0]._obj,'get');
      assert.equal(requests[0]._target[0]._property,'colorSettings');
      assert.equal(requests[0]._target[1]._ref,'application');
      if(value==='error') throw Error('no such property');
      return [{colorSettings:{RGBBlendGamma:value}}];
    };
    const read=await h.host.readStarBasis('test',h.meta,h.api,()=>true);
    assert.equal(read,null);assert.equal(h.reads(),0);
  }
});

test('a color-settings change after warm-up prevents a new gesture, with no edit or history step',async()=>{
  const h=setup(),{state}=await warmBasis(h),before=h.history.length;
  h.action.batchPlay=async()=>[{colorSettings:{RGBBlendGamma:true}}];
  assert.equal(await h.host.showStarBasis(state,.5,()=>true),false);
  assert.equal(h.history.length,before);assert.equal(state.basis.group.visible,false);
  assert.equal(state.basis.effect.visible,true);
});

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
  assert.equal(changed.basis.group,group);
  assert.ok(doc.layers.indexOf(group)<doc.layers.indexOf(changed.backdrop));
  const different=await h.host.canvasStarPreview(changed,h.result,h.meta,h.background,'normal',h.api,()=>{});
  assert.equal(different.basis,null);assert.equal(doc.layers.some(l=>l.id===group.id),false);
  assert.equal(doc.layers.some(l=>group.layers.includes(l)),false);
});

test('a star-only Screen preview can warm before choosing a backdrop and reuse it across A/B',async()=>{
  const h=setup();
  const show=(s,r,b)=>h.host.canvasStarPreview(s,r,h.meta,b,'screen',h.api,()=>{});
  let state=await show(null,h.result,null);
  const doc=h.app.activeDocument;
  const bands=await h.host.readStarBasis('processed',h.meta,async()=>new Uint16Array(h.meta.width*8*3).buffer,()=>true);
  state.basis=await h.host.installStarBasis(state,'only-stars',bands,h.meta,()=>true);
  const {group}=state.basis,reads=h.reads(),writes=h.writes.length;
  // After preparing a halo the host can insert the next duplicate in
  // the hidden group, directly above its active child.
  for(const source of [h.original,h.backdrop]) {
    const duplicate=source.duplicate;
    source.duplicate=async target=>{
      assert.equal(target,doc);
      assert.ok(doc.layers.includes(doc.activeLayers[0]));
      return duplicate(target);
    };
  }
  for(const bg of [null,h.background,null]) {
    doc.activeLayers=[state.basis.high];
    assert.ok(await h.host.showStarBasis(state,.45,()=>true));
    state=await show(state,null,bg);
    assert.equal(state.basis.group,group);
    assert.deepEqual(doc.layers.filter(l=>l.visible),[state.original,...(bg?[state.backdrop]:[])]);
    state=await show(state,h.result,bg);
    assert.ok(await h.host.showStarBasis(state,.61,()=>true));
    assert.deepEqual(doc.layers.filter(l=>l.visible),[group,...(bg?[state.backdrop]:[])]);
  }
  assert.equal(h.reads(),reads);assert.equal(h.writes.length,writes);
});

test('only an explicit return from original can display a compatible resident preview in one modal',async()=>{
  const h=setup(),{state,doc}=await warmBasis(h);
  const original=await h.host.canvasStarPreview(state,null,h.meta,h.background,'screen',h.api,()=>{});
  const before=h.history.length,reads=h.reads();
  assert.equal(await h.host.showStarBasis(original,.45,()=>true),false);
  assert.ok(await h.host.showStarBasis(original,.45,()=>true,undefined,true));
  assert.equal(h.history.length,before+1);
  assert.equal(original.original.visible,false);
  assert.equal(original.effect.visible,false);
  assert.equal(original.basis.group.visible,true);
  assert.ok(h.host.ownsStarPreview(original,doc));
  const exact=await h.host.canvasStarPreview(original,h.result,h.meta,h.background,'screen',h.api,()=>{});
  assert.equal(exact.effect.visible,true);
  assert.equal(h.reads(),reads);
});

test('PS inserting a hidden endpoint must not swap back to original stars during warm-up',async()=>{
  const h=setup();
  const show=(s,r)=>h.host.canvasStarPreview(s,r,h.meta,null,'screen',h.api,()=>{});
  const state=await show(await show(null,null),h.result);
  const doc=h.app.activeDocument,create=doc.createLayer;
  doc.createLayer=async options=>{
    state.original.visible=true;state.effect.visible=false;
    return create(options);
  };
  const bands=await h.host.readStarBasis('processed',h.meta,async()=>new Uint16Array(h.meta.width*8*3).buffer,()=>true);
  state.basis=await h.host.installStarBasis(state,'none',bands,h.meta,()=>true);
  assert.ok(state.basis && h.host.ownsStarPreview(state,doc));
  assert.deepEqual(doc.layers.filter(l=>l.visible),[state.effect]);
});

function fakeView(h,doc) {
  doc.zoom=100;
  const viewInfo={visible:true,tabGroupPartKind:'tabItem',activeView:{globalBounds:{left:52,top:116,right:2074,bottom:1379}}};
  const viewTransform=[1.25,0,0,1.25,2032.5,1400];
  const zoom={_value:1};
  h.action.batchPlay=async requests=>{
    if(requests[0]._target[0]._property==='colorSettings') return [{colorSettings:{RGBBlendGamma:false}}];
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

for(const kind of ['opacity','region']) test('a request superseded during '+kind+' commit skips redraw but keeps its cleanup state',async()=>{
  const h=setup(),{doc,state}=await warmBasis(h);
  const {viewTransform,viewInfo}=fakeView(h,doc);
  viewTransform[4]=124;viewTransform[5]=0;viewInfo.activeView.globalBounds.right=252;
  const box=await h.host.starView(state),raw=new Uint16Array(296*8*4);
  const modal=h.host.core.executeAsModal;
  let current=true,redraws=0;
  h.host.core.redrawDocument=async()=>{redraws++;};
  h.host.core.executeAsModal=action=>modal(context=>{
    const resume=context.hostControl.resumeHistory;
    context.hostControl.resumeHistory=async(...args)=>{await resume(...args);current=false;};
    return action(context);
  });
  const committed=kind==='opacity'?await h.host.showStarBasis(state,.3,()=>current):
    await h.host.showStarRegion(state,box,raw,()=>current);
  assert.equal(committed,true);
  assert.equal(current,false);
  assert.equal(redraws,0);
  assert.equal(h.host.ownsStarPreview(state,doc),true);
  h.host.core.executeAsModal=modal;
  if(kind==='region') assert.equal(await h.host.hideStarRegion(state),true);
  assert.equal(await h.host.showStarBasis(state,.7,()=>true),true);
  assert.equal(state.basis.high.opacity,70);
  assert.equal(redraws,1);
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

for(const quick of [false,true]) test('successive patches on '+(quick?'quick':'exact')+' stars replace one layer, including its faded edges',async()=>{
  const h=setup(),{doc,state}=await warmBasis(h),current=()=>true;
  if(quick) await h.host.showStarBasis(state,.45,current);
  doc.height=1024;
  const {viewTransform,viewInfo}=fakeView(h,doc);
  viewTransform[4]=124;viewTransform[5]=148;
  Object.assign(viewInfo.activeView.globalBounds,{right:252,bottom:216});
  const box=await h.host.starView(state),raw=new Uint16Array(296*196*4);
  assert.deepEqual(Array.from(box),[76,100,372,296]);
  assert.ok(await h.host.showStarRegion(state,box,raw,current));
  const first=state.basis.region,depth=doc.layers.length,steps=h.history.length;
  const second=raw.slice();second[0]=3072;
  assert.ok(await h.host.showStarRegion(state,box,second,current));
  const write=h.writes.at(-1);
  assert.equal(write.layerID,first.id);
  assert.equal(write.targetBounds.top,100);
  assert.equal(write.replace,true);
  assert.equal(write.imageData.raw,second);
  assert.equal(doc.layers.length,depth);
  assert.equal(h.history.length,steps+1);
  assert.equal(state.basis.region,first);
  const put=h.host.imaging.putPixels;
  let valid=true;
  h.host.imaging.putPixels=async()=>{valid=false;};
  await assert.rejects(h.host.showStarRegion(state,box,raw,()=>valid),/已停止局部更新/);
  h.host.imaging.putPixels=put;
  assert.equal(h.operations.at(-1),'rollback');
  assert.equal(state.basis.region,first);
  assert.equal(h.host.ownsStarPreview(state,doc),true);
  viewTransform[4]+=30;
  assert.equal(await h.host.showStarRegion(state,box,raw,current),false);
  assert.equal(await h.host.showStarRegion(state,await h.host.starView(state),raw,current),false);
  viewTransform[4]-=30;
  assert.equal(await h.host.showStarRegion(state,box,raw,()=>false),false);
  doc.activeHistoryState.id++;
  assert.equal(await h.host.showStarRegion(state,box,raw,current),false);
  assert.equal(h.writes.at(-1),write);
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

test('joint preview keeps the halo above the star pair and places a local patch over all three',async()=>{
  const h=setup(),current=()=>true;
  const state=await h.host.canvasStarPreview(null,h.result,h.meta,h.background,'screen',h.api,()=>{});
  h.host.imaging.getPixels=async options=>({level:0,sourceBounds:options.sourceBounds,
    imageData:{width:h.source.width,height:8,componentSize:16,dispose(){}}});
  const calls=[];
  const bands=await h.host.readStarBasis('processed',h.meta,async path=>{
    calls.push(path);return new Uint16Array(h.meta.width*8*3).buffer;
  },current,false,null,'joint');
  assert.equal(calls.length,2);assert.ok(calls.every(s=>s.endsWith('&mode=joint')));
  const basis=state.basis=await h.host.installStarBasis(state,'combo',bands,h.meta,current,'joint');
  const doc=h.app.activeDocument;
  const {group,low,high,light}=basis;
  assert.equal(group.layers.length,3);assert.equal(group.layers[0],light);
  assert.equal(group.layers[1],high);assert.equal(group.layers[2],low);
  assert.equal(light.blendMode,h.constants.BlendMode.SCREEN);
  const before=h.writes.length;
  const lighting=await h.host.readStarBasis('updated',h.meta,async path=>{
    assert.match(path,/end=1.*mode=joint/);
    return new Uint16Array(h.meta.width*8*3).buffer;
  },current,true,null,'joint');
  assert.equal(lighting[0],null);
  assert.equal(await h.host.installStarBasis(state,'different',lighting,h.meta,current,'joint'),null);
  const revised=await h.host.installStarBasis(state,'combo',lighting,h.meta,current,'joint');
  assert.equal(revised.light,light);assert.equal(revised.high,high);assert.equal(revised.low,low);
  assert.equal(h.writes.length,before+1);assert.equal(h.writes.at(-1).layerID,light.id);
  basis.history=revised.history;
  basis.curve=.05;
  assert.equal(await h.host.showStarBasis(state,.35,current),false);
  assert.ok(await h.host.showStarBasis(state,.35,current,.5));
  assert.equal(high.opacity,35);assert.equal(light.opacity,100*(.5+.05*.25));
  assert.ok(await h.host.showStarBasis(state,.6,current,.25));
  assert.equal(high.opacity,60);assert.equal(light.opacity,100*(.25+.05*.25*.75));
  const {viewInfo,viewTransform}=fakeView(h,doc);
  viewTransform[4]=124;viewTransform[5]=0;
  viewInfo.activeView.globalBounds.right=252;
  const box=await h.host.starView(state);
  const data=new Uint16Array((box[2]-box[0])*(box[3]-box[1])*4);
  assert.ok(await h.host.showStarRegion(state,box,data,current));
  assert.equal(group.layers[0],basis.region);assert.equal(group.layers[1],light);
  assert.ok(await h.host.hideStarRegion(state));
  light.visible=false;
  assert.equal(h.host.ownsStarPreview(state,doc),false);
  assert.equal(await h.host.showStarBasis(state,.5,current,.3),false);
});

test('joint drag writes only the opacities that differ after restoring the first visible frame',async()=>{
  const h=setup(),{state,doc,bands}=await warmBasis(h),current=()=>true;
  state.basis.unlitKey='bare';
  const basis=state.basis=await h.host.installStarBasis(state,'combo',[null,bands[1]],h.meta,current,'joint','bare');
  const writes=[];
  let active={id:basis.history},next=200;
  const op={high:100,light:100},anchors=new Map();
  Object.defineProperty(doc,'activeHistoryState',{get:()=>active,set:value=>{
    active=value;Object.assign(op,anchors.get(value.id));
  }});
  for(const name of ['high','light']) Object.defineProperty(basis[name],'opacity',{
    get:()=>op[name],set:value=>{writes.push(name);op[name]=value;active={id:next++};}
  });
  async function drag(r,g,expected) {
    writes.length=0;
    assert.ok(await h.host.showStarBasis(state,r,current,g));
    assert.deepEqual(op,{high:r*100,light:g*100});
    assert.deepEqual(writes,expected);
  }
  await drag(.35,.5,['high','light']);
  anchors.set(active.id,{...op});
  await drag(.6,.5,['high']);
  await drag(.7,.5,['high']);
  await drag(.35,.2,['light']);
  await drag(.7,.2,['high','light']);
  await drag(.35,.5,[]);
  await drag(.35,0,['light']);
});

test('enabling glow on a compatible pair writes only the new top Screen layer',async()=>{
  const h=setup(),{state,doc,bands}=await warmBasis(h),current=()=>true;
  const old=state.basis,existing=h.writes.length;
  old.unlitKey='bare';
  const add=key=>h.host.installStarBasis(state,'combo',[null,bands[1]],h.meta,current,'joint',key);
  assert.equal(await add('another'),null);
  const next=await add('bare');
  assert.equal(next.high,old.high);assert.equal(next.low,old.low);
  assert.equal(next.group,old.group);
  assert.equal(next.light.blendMode,'screen');assert.equal(next.group.layers[0],next.light);
  assert.equal(next.group.layers.length,3);assert.equal(doc.layers.length,3);
  assert.equal(next.group.visible,false);
  assert.equal(h.writes.length,existing+1);
  assert.equal(h.writes.at(-1).layerID,next.light.id);
  state.basis=next;
  assert.equal(await h.host.showStarBasis(state,.45,current,0),true);
  assert.equal(next.light.opacity,0);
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
  await assert.rejects(h.host.canvasStarPreview(state,h.result,h.meta,h.background,'screen',h.api,()=>{}),/预览.*已/);
  assert.equal(h.app.documents.length,2);
  assert.ok(h.app.documents.includes(doc));
  assert.ok(doc.layers.includes(state.basis.group));
  assert.ok(state.basis.effect.visible);assert.equal(state.basis.group.visible,false);
});

test('a manual A/B eye swap before a color update stays on the same preview and restores one visible result',async()=>{
  const h=setup();
  const show=(state,result)=>h.host.canvasStarPreview(state,result,h.meta,h.background,'screen',h.api,()=>{});
  let state=await show(null,null);
  state=await show(state,h.result);
  const doc=h.app.activeDocument,original=state.original,effect=state.effect;
  effect.visible=false;original.visible=true;
  assert.equal(h.host.ownsStarPreview(state,doc),false,'never discard a manually changed preview');
  state=await show(state,{...h.result,image:'color'});
  assert.equal(state.docID,doc.id);
  assert.equal(h.app.documents.length,2);
  assert.equal(state.original.visible,false);
  assert.equal(state.effect.visible,true);
  assert.equal(state.backdrop.visible,true);
  assert.equal(h.host.ownsStarPreview(state,doc),true);
});

for (const middle of ['图层可见性','Layer Visibility','画笔工具']) test('only pure eye history allows preview refresh: '+middle,async()=>{
  const h=setup(),show=(state,result)=>h.host.canvasStarPreview(state,result,h.meta,h.background,'screen',h.api,()=>{});
  let state=await show(null,null);
  state=await show(state,h.result);
  const doc=h.app.activeDocument,id=state.history;
  state.original.visible=true;state.effect.visible=false;
  doc.historyStates=[{id},{id:id+1,name:middle},{id:id+2,name:'图层可见性'}];
  doc.activeHistoryState=doc.historyStates[2];
  if(middle==='画笔工具') {
    await assert.rejects(show(state,{...h.result,image:'color'}),/预览.*已/);
    assert.equal(h.reads(),1);assert.equal(state.original.visible,true);
  } else {
    state=await show(state,{...h.result,image:'color'});
    assert.equal(state.docID,doc.id);assert.equal(state.effect.visible,true);assert.equal(state.original.visible,false);
  }
  assert.equal(h.app.documents.length,2);
});

test('a profile conversion on the source cannot render new pixels under the old preview profile',async()=>{
  const h=setup(),meta={...h.meta,sourceKey:'before'};
  h.source.colorProfileName='Display P3';
  const state=await h.host.canvasStarPreview(null,h.result,meta,h.background,'screen',h.api,()=>{});
  const tab=h.app.activeDocument,writes=h.writes.length;
  tab.colorProfileName=h.source.colorProfileName;
  h.source.colorProfileName='Adobe RGB (1998)';h.source.activeHistoryState.id++;
  await assert.rejects(h.host.canvasStarPreview(state,{...h.result,image:'after'},{...meta,sourceKey:'after'},
    h.background,'screen',h.api,()=>{}),error=>error.previewEdited && /配置|色彩/.test(error.message));
  assert.equal(h.writes.length,writes);assert.equal(h.app.documents.length,2);
  assert.equal(tab.colorProfileName,'Display P3');
});

test('an unqueryable profile still allows refreshing the native duplicate',async()=>{
  const h=setup(),meta={...h.meta,sourceKey:'before'};
  const state=await h.host.canvasStarPreview(null,h.result,meta,h.background,'screen',h.api,()=>{});
  const tab=h.app.activeDocument;
  for(const doc of [h.source,tab]) Object.defineProperty(doc,'colorProfileName',{get(){throw Error('Unknown color profile');}});
  h.source.activeHistoryState.id++;
  const next=await h.host.canvasStarPreview(state,{...h.result,image:'after'},{...meta,sourceKey:'after'},h.background,'screen',h.api,()=>{});
  assert.equal(next.docID,tab.id);assert.equal(h.writes.length,2);
});

test('a manually edited preview is never overwritten, closed or used as a cached A/B result',async()=>{
  const h=setup(),current=()=>true;
  const state=await h.host.canvasStarPreview(null,h.result,h.meta,h.background,'screen',h.api,()=>{});
  const doc=h.app.activeDocument,amount=h.operations.length;
  doc.activeHistoryState.id++;
  const before=doc.layers.slice();
  assert.equal(await h.host.installStarBasis(state,'changed',[[],[]],h.meta,current),null);
  assert.equal(h.operations.length,amount);
  await assert.rejects(h.host.canvasStarPreview(state,h.result,h.meta,h.background,'screen',h.api,()=>{}),/预览.*已/);
  assert.equal(h.reads(),1);
  assert.equal(h.app.documents.length,2);
  assert.deepEqual(doc.layers,before);
  assert.equal(h.operations.includes('closeDocument'),false);
  const other=h.document('another source');
  await assert.rejects(h.host.canvasStarPreview(state,h.result,{...h.meta,docID:other.id},null,'screen',h.api,()=>{}),/预览.*已/);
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
    await assert.rejects(h.host.canvasStarPreview(state,h.result,h.meta,h.background,'screen',h.api,()=>{}),/预览.*已/);
    assert.equal(h.app.documents.length,2);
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
  await assert.rejects(h.host.canvasStarPreview(state,h.result,h.meta,h.background,'screen',h.api,()=>{}),/预览.*已/);
  assert.equal(h.app.documents.length,2);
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
  assert.equal(doc.layers.length,3,'replacing a hidden group must not expose previous endpoints');
});

test('sparse endpoints restore the exact untouched RGB and both changed colors across stripes',async()=>{
  const h=setup(),meta={...h.meta,width:257,height:513},calls=[];
  const exact=[new Uint16Array(257*512*4).fill(11),new Uint16Array(257*4).fill(65535)];
  const api=async path=>{
    calls.push(path);
    if(path.endsWith('rows=1')) return new Uint32Array([0]).buffer;
    const buffer=new ArrayBuffer(4+16*2);
    new Uint32Array(buffer).set([2,0,0,0,0,257*512-1]);
    const values=new Uint16Array(buffer);
    values.set([12,13,14,15,16,17],4);values.set([18,19,20,21,22,23],12);
    return buffer;
  };
  const [low,high]=await h.host.readStarBasis('id',meta,api,()=>true,false,exact);
  assert.deepEqual(calls,['/star-basis/id?end=changes&y=0&rows=512','/star-basis/id?end=changes&y=512&rows=1']);
  assert.deepEqual(Array.from(low[0].raw.slice(0,4)),[12,13,14,11]);
  assert.deepEqual(Array.from(high[0].raw.slice(-4)),[11,21,22,23]);
  assert.ok(low[1].raw.every(v=>v===65535) && high[1].raw.every(v=>v===65535));
  assert.deepEqual(exact,[null,null]);
});

test('reduction-only changes keep a native zero endpoint and reconstruct just the high one',async()=>{
  const h=setup(),meta={...h.meta,width:4,height:1};
  const read=async api=>h.host.readStarBasis('id',meta,api,()=>true,true,[new Uint16Array(16).fill(123)]);
  const buffer=new ArrayBuffer(20);
  new Uint32Array(buffer).set([1,2]);
  new Uint16Array(buffer).set([333,444,555,1,2,3],4);
  const [low,high]=await read(async()=>buffer);
  assert.equal(low,null);
  assert.deepEqual(Array.from(high[0].raw),[123,123,123,123,123,123,1,2,3,123,123,123]);
  const fallback=await read(async path=>{
    if(path.includes('end=changes')) return new Uint32Array([0xffffffff]).buffer;
    assert.match(path,/end=1/);return new Uint16Array(12).fill(314).buffer;
  });
  assert.equal(fallback[0],null);
  assert.ok(fallback[1][0].raw.every(x=>x===314));
});

test('dense endpoints use ordinary full bands and bad sparse offsets never reach PS',async()=>{
  const h=setup(),meta={...h.meta,width:5,height:2};
  const read=(api,current=()=>true)=>h.host.readStarBasis('id',meta,api,current,false,[new Uint16Array(40)]);
  const normal=await read(async path=>path.includes('end=changes')?new Uint32Array([0xffffffff]).buffer:
    new Uint16Array(30).fill(path.includes('end=1')?191:34).buffer);
  assert.equal(normal[0][0].raw[0],34);assert.equal(normal[1][0].raw[0],191);
  for(const words of [[],[1],[0,1],[11],[1,10,0,0,0],[2,6,0,0,0,6,0,0,0],[2,6,0,0,0,3,0,0,0]]) {
    assert.equal(await read(async()=>new Uint32Array(words).buffer),null);
  }
  let valid=true;
  assert.equal(await read(async()=>{valid=false;return new Uint32Array([0]).buffer;},()=>valid),null);
  assert.equal(h.writes.length,0);
});

test('full RGB16 basis overlaps two reads per endpoint and keeps each stripe at its own row',async()=>{
  const h=setup(),meta={...h.meta,width:8,height:1025},pending=[],reads=[];
  const api=path=>new Promise(resolve=>{
    const params=new URL('http://localhost'+path).searchParams;
    const y=+params.get('y'),rows=+params.get('rows'),end=+params.get('end');
    reads.push([end,y]);
    pending.push(()=>resolve(new Uint16Array(8*3*rows).fill(end*2000+y).buffer));
  });
  const task=h.host.readStarBasis('id',meta,api,()=>true);
  for(const end of [0,1]) {
    await new Promise(setImmediate);
    assert.deepEqual(reads.splice(0),[[end,0],[end,512]]);
    pending[1]();
    await new Promise(setImmediate);
    assert.deepEqual(reads.splice(0),[[end,1024]]);
    pending[2]();pending[0]();pending.length=0;
  }
  const bands=await task;
  for(const end of [0,1]) {
    assert.deepEqual(Array.from(bands[end],b=>[b.y,b.rows,b.raw[0]]),
      [[0,512,end*2000],[512,512,end*2000+512],[1024,1,end*2000+1024]]);
  }
});

test('a truncated RGB16 basis drains the pending stripe before giving up',async()=>{
  const h=setup(),meta={...h.meta,width:8,height:1025};
  let calls=0,finish,settled=false;
  const api=async()=>++calls===1?new ArrayBuffer(4):new Promise(resolve=>{finish=resolve;});
  const task=h.host.readStarBasis('id',meta,api,()=>true,true).then(bands=>{settled=true;return bands;});
  await new Promise(setImmediate);
  assert.equal(calls,2);assert.equal(settled,false);
  finish(new Uint16Array(8*3*512).buffer);
  assert.equal(await task,null);
  assert.equal(calls,2);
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
