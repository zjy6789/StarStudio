// Geometry in source-document pixels. All Photoshop mutations are confined to an unsaved duplicate.
const {app,core,constants,action}=require('photoshop');

function bounds(layer) {
  const {left,top,right,bottom}=layer.boundsNoEffects;
  const width=right-left,height=bottom-top;
  if(![left,top,width,height].every(Number.isFinite) || width<=0 || height<=0)
    throw Error('图层为空或无法读取边界，请检查图层和蒙版。');
  return {left,top,width,height};
}

function plan({width,height,sky,land},options) {
  const {expand,ratio,extra,fit}=options;
  const sw=sky.width*options.scale/100,sh=sky.height*options.scale/100;
  const x=sky.left+(sky.width-sw)/2+width*options.x/100;
  const y=sky.top+(sky.height-sh)/2+height*options.y/100;
  const left=expand?Math.floor(Math.min(x,0)):0;
  const right=expand?Math.ceil(Math.max(width,x+sw)):width;
  const top=Math.min(-Math.round(height*extra/100),expand?Math.floor(y):0);
  const bottom=expand?Math.ceil(Math.max(height,y+sh)):height;
  let w=right-left,h=bottom-top;
  if(ratio) {
    const [a,b]=ratio;
    const k=expand?Math.ceil(Math.max(w/a,h/b)):Math.floor(Math.min(w/a,h/b));
    w=a*k;h=b*k;
  }
  if(!Number.isFinite(w*h) || Math.min(w,h)<1 || Math.max(w,h)>300000 || w*h>1e9)
    throw Error('构图尺寸过大或过小，请调整比例或缩放。');
  const origin=left+Math.floor((right-left-w)/2);
  const floor=bottom-h;
  const factor=options.landScale/100*(fit?Math.max(1,w/land.width):1);
  const landX=(fit?w/2:land.left+land.width/2-origin)-land.width*factor/2;
  const landY=(fit?h:land.top+land.height-floor)-land.height*factor;
  const skyLeft=Math.round(x-origin),skyTop=Math.round(y-floor);
  return {width:w,height:h,
    sky:{x:skyLeft,y:skyTop,scale:options.scale},
    land:{x:Math.round(landX+width*options.landX/100),y:Math.round(landY+height*options.landY/100),scale:factor*100},
    cropped:skyLeft<0 || skyTop<0 || skyLeft+Math.round(sw)>w || skyTop+Math.round(sh)>h};
}

function layers(doc) {
  return Array.from(doc.layers).filter(layer=>[constants.LayerKind.NORMAL,constants.LayerKind.SMARTOBJECT,
    constants.LayerKind.GROUP].includes(layer.kind) && !layer.isClippingMask);
}

function snapshot(doc) {
  const state=l=>[l.id,l.visible,l.opacity,l.name,l.layers?.length?Array.from(l.layers,state):null];
  return JSON.stringify([doc.width,doc.height,doc.activeHistoryState.id,
    Array.from(doc.layers,state)]);
}

function openDocument(id) {
  return app.documents.find(d=>d.id===id);
}

function owned(p) {
  const doc=openDocument(p.tabID);
  return !!doc && !doc.path && snapshot(doc)===p.snapshot;
}

function validate(p) {
  if(!owned(p)) throw Error('构图副本已被修改、关闭或保存，已停止自动更新并保留现状。');
  const source=openDocument(p.sourceID);
  if(!source || snapshot(source)!==p.source) throw Error('源文档有变化，请取消并从原工程重新开始。');
  if(![p.sourceID,p.tabID].includes(app.activeDocument?.id)) throw Error('请返回构图预览或源文档。');
}

async function editable(doc,layer) {
  layer.visible=true;
  if(layer.allLocked && !layer.isBackgroundLayer) layer.allLocked=false;
  if(layer.kind!==constants.LayerKind.SMARTOBJECT) {
    doc.activeLayers=[layer];
    if(doc.activeLayers.length!==1 || doc.activeLayers[0].id!==layer.id) throw Error('无法单独选择构图图层。');
    const [result]=await action.batchPlay([{_obj:'newPlacedLayer',_options:{dialogOptions:'dontDisplay'}}],{});
    if(result?._obj==='error') throw Error(result.message);
    layer=doc.activeLayers[0];
  }
  if(layer?.kind!==constants.LayerKind.SMARTOBJECT) throw Error('无法创建可编辑智能对象，已停止构图。');
  if(layer.allLocked) layer.allLocked=false;
  if(layer.linkedLayers?.length) throw Error('请先在副本中解除其他图层链接，避免带动无关图层。');
  layer.visible=true;
  return layer;
}

async function create(source,skyID,landID) {
  const ids=Array.from(source.layers,l=>l.id);
  const indices=[ids.indexOf(skyID),ids.indexOf(landID)];
  if(skyID===landID || indices.includes(-1) || ![skyID,landID].every(id=>layers(source).some(l=>l.id===id)))
    throw Error('请选择不同的顶层天空和地景图层或图层组。');
  if(indices.some(i=>i>0 && source.layers[i-1].isClippingMask))
    throw Error('选中图层带有剪贴调整，请先将相关图层收拢为一个组。');
  const expected=snapshot(source),sourceID=source.id;
  return core.executeAsModal(async context=>{
    if(app.activeDocument?.id!==sourceID || snapshot(source)!==expected)
      throw Error('源文档已切换或内容已变化，请重新选择。');
    const doc=await source.duplicate('天地构图 · '+source.title,false);
    if(!doc || doc.id===sourceID) throw Error('无法创建独立的构图副本。');
    try {
      app.activeDocument=doc;
      if(doc.layers.length!==ids.length || doc.width!==source.width || doc.height!==source.height ||
        doc.bitsPerChannel!==source.bitsPerChannel || doc.colorProfileName!==source.colorProfileName)
        throw Error('副本图层、尺寸、位深或颜色配置不匹配。');
      const input=indices.map(i=>doc.layers[i]);
      if(input.some((l,i)=>l.name!==source.layers[indices[i]].name || l.kind!==source.layers[indices[i]].kind))
        throw Error('副本的图层顺序不匹配。');
      const history=await context.hostControl.suspendHistory({documentID:doc.id,name:'准备天地构图'});
      let sky,land;
      try {
        if(doc.selection.bounds) await doc.selection.deselect();
        for(const layer of Array.from(doc.layers)) if(!input.some(i=>i.id===layer.id)) {
          if(layer.isBackgroundLayer) layer.allLocked=false;
          layer.visible=false;
        }
        sky=await editable(doc,input[0]);land=await editable(doc,input[1]);
        if(doc.layers.findIndex(l=>l.id===land.id)>doc.layers.findIndex(l=>l.id===sky.id))
          land.move(sky,constants.ElementPlacement.PLACEBEFORE);
        sky.name='天空 · '+source.layers[indices[0]].name;
        land.name='地景 · '+source.layers[indices[1]].name;
        if(context.isCancelled) throw Error('已取消构图。');
      } catch(e) {await context.hostControl.resumeHistory(history,false);throw e;}
      await context.hostControl.resumeHistory(history);
      return {sourceID,source:expected,tabID:doc.id,skyID:sky.id,landID:land.id,
        original:{width:source.width,height:source.height,sky:bounds(sky),land:bounds(land)},
        landOpacity:land.opacity,landVisible:source.layers[indices[1]].visible,
        anchor:doc.activeHistoryState,snapshot:snapshot(doc)};
    } catch(e) {
      await doc.closeWithoutSaving();
      if(openDocument(sourceID)) app.activeDocument=source;
      throw e;
    }
  },{commandName:'创建天地构图副本'});
}

async function place(doc,layer,position) {
  doc.activeLayers=[layer];
  if(doc.activeLayers.length!==1 || doc.activeLayers[0].id!==layer.id) throw Error('无法单独变换构图图层。');
  if(Math.abs(position.scale-100)>.0001)
    await layer.scale(position.scale,position.scale,constants.AnchorPosition.TOPLEFT);
  const current=bounds(layer);
  const dx=position.x-current.left,dy=position.y-current.top;
  if(dx || dy) await layer.translate(dx,dy);
  const moved=bounds(layer);
  if(Math.abs(moved.left-position.x)>1 || Math.abs(moved.top-position.y)>1)
    throw Error('图层位置与预期不符，已停止本次调整。');
}

async function render(p,options) {
  const layout=plan(p.original,options);
  return core.executeAsModal(async context=>{
    validate(p);
    const doc=openDocument(p.tabID);
    app.activeDocument=doc;
    // Reset only our previous transform. Never scale an already scaled preview.
    if(doc.activeHistoryState.id!==p.anchor.id) doc.activeHistoryState=p.anchor;
    const history=await context.hostControl.suspendHistory({documentID:doc.id,name:'调整天地构图'});
    try {
      const sky=doc.layers.find(l=>l.id===p.skyID),land=doc.layers.find(l=>l.id===p.landID);
      if(!sky || !land) throw Error('构图副本缺少对应智能对象。');
      if(layout.width!==doc.width || layout.height!==doc.height)
        await doc.resizeCanvas(layout.width,layout.height,constants.AnchorPosition.TOPLEFT);
      await place(doc,sky,layout.sky);
      await place(doc,land,layout.land);
      land.visible=!options.finish || p.landVisible;
      land.opacity=options.solo?0:options.ghost?p.landOpacity*.4:p.landOpacity;
      if(context.isCancelled) throw Error('已取消构图调整。');
    } catch(e) {
      await context.hostControl.resumeHistory(history,false);
      p.snapshot=snapshot(doc);throw e;
    }
    await context.hostControl.resumeHistory(history);
    p.snapshot=snapshot(doc);
    return layout;
  },{commandName:'预览天地构图'});
}

async function discard(p) {
  if(!openDocument(p.tabID)) return;
  await core.executeAsModal(async()=>{
    if(!owned(p)) throw Error('副本已被修改或保存，已保留该文档。');
    const previous=app.activeDocument?.id;
    await openDocument(p.tabID).closeWithoutSaving();
    const restore=openDocument(previous===p.tabID?p.sourceID:previous);
    if(restore)app.activeDocument=restore;
  },{commandName:'取消天地构图'});
}

module.exports={plan,layers,create,render,discard,owned};
