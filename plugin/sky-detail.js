const host=require('./host.js');
const fs=require('uxp').storage.localFileSystem;
const $=id=>document.getElementById(id);

function setup({run,api,job,status,report,selectedLayer,isBusy,refresh,ensureService}) {
  const {app,constants}=host;
  const hint=$('detailSummary').textContent;
  const modes=['siril','milkyway','nebula','airglow-green','airglow-red'];
  const names=['云气增强','银河细节','发射星云候选','绿色气辉候选','红色气辉候选'];
  const applied=new Map();
  const duplicateMessage='此底图已有同类增强。请调整对应增强层的不透明度，或选择其他模式。';
  $('detailMode').selectedIndex=1;
  const mode=()=>modes[$('detailMode').selectedIndex];
  const instructions=()=>mode()==='siril'?hint:mode()==='milkyway'?'只提取局部明暗。可选中地景或亮星加以保护。':
    '按局部颜色筛选，不能区分所有灯光与真实信号。可选中地景或灯光加以保护。';
  let preview=null,task=null,canceled=false,adjusting=null,revision=0;
  const contains=id=>app.documents.some(d=>d.id===id);
  const remove=key=>key?api('/images/'+key,undefined,false,'DELETE').catch(()=>{}):Promise.resolve();

  function amount() {
    const value=$('detailAmount').value;
    if(value==='' || !Number.isFinite(Number(value)) || value<0 || value>100)
      throw new Error('请输入 0 到 100 的增强强度。');
    return Number(value);
  }
  function source() {
    const {doc,layer}=selectedLayer('backgroundSource');
    if(doc.mode!==constants.DocumentMode.RGB || doc.bitsPerChannel!==constants.BitsPerChannelType.SIXTEEN)
      throw new Error('云气增强需要 16 位 RGB 无星底图。');
    if(!layer.visible || layer.opacity!==100 || layer.fillOpacity!==100 ||
       layer.blendMode!==constants.BlendMode.NORMAL || layer.isClippingMask)
      throw new Error('请选择可见、正常混合、100% 不透明且未剪贴的无星底图。');
    const parents=[];
    for(let group=layer.parent;group;group=group.parent) {
      if(!group.visible || group.opacity===0)
        throw Error('「'+group.name+'」不参与合成。请选择可见组里的无星底图或「背景副本」，无需拆组。');
      parents.push(group.id);
    }
    const siblings=layer.parent?.layers || doc.layers;
    if(!siblings.some(l=>l.id===layer.id)) throw Error('无星底图已移动，请重新选择。');
    const stack=host.skyLayers(doc,layer);
    if(applied.has(doc.id+':'+layer.id))
      throw new Error('请选原无星底图，避免重复处理增强结果。');
    if(siblings.some(l=>applied.get(doc.id+':'+l.id)?.base===layer.id && !stack.some(s=>s.id===l.id)))
      throw new Error('已有增强层未剪贴到此底图。请先在普通无星图层上处理，并保留剪贴关系。');
    for(const item of stack.slice(0,-1)) {
      const prior=applied.get(doc.id+':'+item.id);
      if(!prior || prior.base!==layer.id || item.blendMode!==prior.blend)
        throw new Error('底图上方存在其他剪贴调整。请先在无星副本上处理，保留原剪贴关系。');
      if(prior.mode===mode()) throw new Error(duplicateMessage);
    }
    return {doc,docID:doc.id,layer,parents:parents.join('/'),history:doc.activeHistoryState.id,top:stack[0],sky:host.skyVisibility(doc,layer)};
  }
  function current(input) {
    if(!contains(input.docID) || input.doc.activeHistoryState.id!==input.history) return false;
    try {
      const now=source();
      return now.doc.id===input.doc.id && now.layer.id===input.layer.id && now.parents===input.parents && now.sky===input.sky;
    } catch(_) {return false;}
  }
  function owned(p) {
    const i=p?.weights?1:0;
    return !!p && contains(p.tabID) && !p.tab.path && p.tab.activeHistoryState.id===p.history &&
      p.tab.layers.length===2+i && p.tab.layers[i].id===p.effect.id && p.effect.visible &&
      p.tab.layers[i+1].visible && (!p.prior || p.prior.every(([l,visible])=>l.visible===visible)) &&
      (!p.weights || p.tab.layers[0].id===p.weights.id && p.weights.visible);
  }
  function validate(p) {
    if(!owned(p) || !current(p.input) || ![p.input.docID,p.tabID].includes(app.activeDocument?.id))
      throw new Error('底图、文档或预览已变化。请回到原工程重新生成预览。');
  }
  function clearPreview() {
    preview=null;
    $('detailBefore').checked=false;
    $('detailWeights').checked=false;
    $('detailSummary').textContent=instructions();
  }
  function updateActions(busy=isBusy()) {
    if(preview && !contains(preview.tabID)) clearPreview();
    let selected=false;
    try {selected=!!selectedLayer('backgroundSource').layer;} catch(_) {}
    $('detailChoose').disabled=busy || !selected;
    $('detailMode').disabled=busy || !!preview;
    const scope=$('detailWeights').checked;
    let reason=!selected?'请先选择无星底图。':!preview?'请先生成增强预览。':scope?'关闭「查看作用范围」后可应用。':'';
    if(!busy && !reason) {
      try {validate(preview);} catch(_) {reason='文档或预览已变化，请重新生成增强预览。';}
    }
    const applyButton=$('detailApply');
    applyButton.disabled=busy || !!reason;
    applyButton.classList.toggle('unavailable',applyButton.disabled);
    $('detailApplyHint').textContent=busy?'':reason;
    if(!busy && $('status').textContent===duplicateMessage) {
      if(!selected)status('请先选择无星底图。');
      else {
        try {source();status(names[$('detailMode').selectedIndex]+' · 可以生成预览。');}
        catch(error) {if(error.message!==duplicateMessage)status(error.message,true);}
      }
    }
    $('detailAuto').disabled=busy || !!preview;
    $('detailProtect').disabled=busy || !!preview;
    $('detailWeights').disabled=busy || !preview?.weights;
    $('detailCancel').disabled=!task && (busy || !preview);
    $('detailBefore').disabled=busy || !preview || $('detailWeights').checked;
  }
  async function discard() {
    await adjusting;
    const p=preview;
    if(!p) return;
    if(owned(p)) await host.core.executeAsModal(async()=>{
      if(owned(p)) {
        const active=app.activeDocument;
        const restore=active?.id===p.tabID?p.input.docID:active?.id;
        await p.tab.closeWithoutSaving();
        if(contains(restore)) app.activeDocument=restore===p.input.docID?p.input.doc:active;
      }
    },{commandName:'关闭云气预览'});
    clearPreview();
  }

  async function create(input,meta,result) {
    const {doc}=input;
    const valid=()=>!canceled && app.activeDocument?.id===doc.id && current(input);
    const bands=await host.readPackedResult(result,meta,api,valid);
    return host.core.executeAsModal(async context=>{
      if(!valid()) throw new Error('底图或当前文档已变化，已停止创建云气预览。');
      const tab=await doc.duplicate('云气增强预览 · '+meta.name,true);
      try {
        const check=()=>{
          if(canceled || context.isCancelled || doc.activeHistoryState.id!==input.history)
            throw new Error('已停止创建云气预览。');
        };
        const copied=Array.from(tab.layers);
        let base,prior;
        if(input.sky) {
          base=await host.copySky(doc,input.layer,tab,'已有云气增强');
          prior=Array.from(base.layers,l=>[l,l.visible]);
        } else {
          base=await tab.createLayer({name:'原无星底图'});
          await host.copyOpaquePixels(tab,base,meta,check);
        }
        for(const layer of copied) await layer.delete();
        base.visible=true;base.opacity=100;base.blendMode=constants.BlendMode.NORMAL;
        if(prior) tab.activeLayers=[base];
        const effect=await host.write(tab,result.image,meta,'云气细节',api,report,context,null,bands);
        check();
        if(prior) base.sendToBack();
        else effect.move(base,constants.ElementPlacement.PLACEBEFORE);
        effect.visible=true;effect.blendMode=prior?constants.BlendMode.LINEARLIGHT:constants.BlendMode.NORMAL;
        effect.opacity=amount();
        let weights;
        if(result.weightImage) {
          weights=await host.write(tab,result.weightImage,{...meta,components:3,weights:true},'作用范围',api,report,context);
          check();
          weights.move(effect,constants.ElementPlacement.PLACEBEFORE);
          weights.visible=true;weights.blendMode=constants.BlendMode.NORMAL;weights.opacity=0;
        }
        app.activeDocument=tab;
        return {tab,tabID:tab.id,input,effect,weights,prior,history:tab.activeHistoryState.id,anchor:tab.activeHistoryState};
      } catch(e) {
        await tab.closeWithoutSaving();
        if(contains(doc.id)) app.activeDocument=doc;
        throw e;
      }
    },{commandName:'预览云气增强'});
  }
  async function choose() {
    const input=source();
    amount();
    const external=mode()==='siril';
    const file=external?await fs.getFileForOpening({types:['tif','tiff'],allowMultiple:false}):null;
    if(external && !file) return;
    await discard();
    await ensureService();
    if(!current(input) || app.activeDocument?.id!==input.doc.id)
      throw new Error('请回到无星底图所在的原工程再生成预览。');
    let meta,result,protection;
    canceled=false;
    try {
      status('正在读取无星底图…');
      if(!external && $('detailProtect').checked) {
        protection=await host.core.executeAsModal(()=>host.uploadSelection(input.doc,api,report),
          {commandName:'读取云气保护选区'});
      }
      meta=await host.upload(input.doc,input.layer,api,report,{history:input.history,
        commandName:'读取无星底图',current:()=>current(input) && app.activeDocument?.id===input.doc.id});
      result=await job({op:'enhance',image:meta.id,mode:mode(),source:file?.nativePath,strength:1,
        autoAlign:$('detailAuto').checked,protection,difference:!!input.sky},id=>{task=id;updateActions(true);});
      task=null;
      updateActions(true);
      if(canceled) return;
      const stats=result.alignment;
      if(!result.packed16 || !!result.difference!==!!input.sky || (external?!stats:!result.weightImage || result.signal?.mode!==mode()))
        throw new Error('请使用配套的云气增强后台。');
      preview=await create(input,meta,result);
      $('detailSummary').textContent=external?file.name+' · '+(stats.alignment==='verified'?'原位核对通过':'已自动配准')+
        ' · '+stats.verifiedRegions+'/'+stats.totalRegions+' 区域 · 中位偏差 '+stats.medianResidualPx+
        ' 像素。未确认区域保留底图。'+(stats.sourceICC?'':'参考图无 ICC，仅取明暗。'):
        '作用范围约 '+(100*result.signal.coverage).toFixed(1)+'%'+(protection?' · 已保护选区。':'。')+
        '请检查灯光、地景和残星。取消预览后可切换模式。';
      status('云气预览已生成。调整强度后可在原工程创建独立图层。');
    } finally {
      task=null;
      await remove(result?.image);await remove(meta?.id);await remove(protection);
    }
  }

  function adjust() {
    ++revision;
    if(!preview || isBusy() || adjusting) return adjusting;
    const p=preview;
    adjusting=(async()=>{
      let applied;
      do {
        applied=revision;
        validate(p);
        await host.core.executeAsModal(async context=>{
          validate(p);
          if(context.isCancelled) throw new Error('已取消云气预览。');
          if(p.history!==p.anchor.id) p.tab.activeHistoryState=p.anchor;
          p.effect.opacity=$('detailBefore').checked?0:amount();
          if(p.weights) p.weights.opacity=$('detailWeights').checked?100:0;
          p.history=p.tab.activeHistoryState.id;
        },{commandName:'调整云气强度'});
      } while(applied!==revision && preview===p);
    })().catch(e=>status(e.message,true)).finally(()=>{adjusting=null;});
    return adjusting;
  }

  async function apply() {
    await adjusting;
    if(!preview) throw new Error('请先生成增强预览。');
    if($('detailWeights').checked) throw new Error('请先关闭查看作用范围。');
    const p=preview;
    validate(p);
    const {doc,layer,top}=p.input,opacity=amount();
    const added=await host.transaction(doc,'云气增强',async context=>{
      validate(p);
      const output=await p.effect.duplicate(doc);
      output.name=layer.name+'_'+names[$('detailMode').selectedIndex];
      output.blendMode=p.effect.blendMode;output.opacity=opacity;output.visible=true;
      output.move(top,constants.ElementPlacement.PLACEBEFORE);
      if(!layer.isBackgroundLayer && !output.isClippingMask) output.isClippingMask=true;
      const siblings=layer.parent?.layers || doc.layers;
      const index=siblings.findIndex(item=>item.id===output.id);
      if(index<0 || siblings[index+1]?.id!==top.id || !layer.isBackgroundLayer &&
         (host.skyLayers(doc,layer)[0].id!==output.id || !output.isClippingMask))
        throw new Error('无法在无星底图上方保留原蒙版范围，已停止应用。');
      if(context.isCancelled) throw new Error('已取消云气增强。');
      app.activeDocument=doc;
      return output;
    });
    applied.set(doc.id+':'+added.id,{base:layer.id,mode:mode(),blend:added.blendMode});
    await discard();
    refresh();status('云气增强已应用，保留原无星底图。可调整新图层不透明度或一次撤销。');
  }

  $('detailOptions').addEventListener('click',()=>{
    const opened=!$('detailSettings').classList.contains('expanded');
    $('detailSettings').classList.toggle('expanded',opened);
    $('detailOptions').setAttribute('aria-expanded',String(opened));
    $('detailOptions').textContent='云气增强 '+(opened?'▴':'▾');
  });
  function showMode() {
    const external=mode()==='siril';
    $('detailAutoRow').classList.toggle('collapsed',!external);
    for(const id of ['detailProtectRow','detailWeightsRow']) $(id).classList.toggle('collapsed',external);
    $('detailChoose').textContent=external?'选择无星 TIFF 并预览':'生成增强预览';
    $('detailSummary').textContent=instructions();
  }
  showMode();
  $('detailMode').addEventListener('change',()=>{showMode();updateActions();});
  $('detailWeights').addEventListener('change',()=>{
    if($('detailWeights').checked) $('detailBefore').checked=false;
    updateActions();return adjust();
  });
  $('detailChoose').addEventListener('click',()=>run(choose));
  function slide() {
    const value=$('detailRange').value;
    if(Number($('detailAmount').value)===Number(value))return;
    $('detailAmount').value=value;return adjust();
  }
  $('detailRange').addEventListener('input',slide);
  $('detailRange').addEventListener('change',slide);
  $('detailAmount').addEventListener('change',()=>{
    try {$('detailRange').value=amount();return adjust();} catch(e) {status(e.message,true);}
  });
  $('detailBefore').addEventListener('change',adjust);
  $('detailApply').addEventListener('click',()=>run(apply));
  $('detailCancel').addEventListener('click',async()=>{
    if(task) {
      canceled=true;
      try {await api('/jobs/'+task,undefined,false,'DELETE');} catch(e) {status(e.message,true);}
    } else if(!isBusy()) {
      try {await discard();updateActions();status('已退出云气预览，原工程未修改。');}
      catch(e) {status(e.message,true);}
    }
  });
  return {updateActions,previewDocumentID:()=>preview?.tabID ?? null,previewSourceID:()=>preview?.input.docID};
}
module.exports={setup};
