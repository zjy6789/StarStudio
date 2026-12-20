const host=require('./host.js');
const fs=require('uxp').storage.localFileSystem;
const $=id=>document.getElementById(id);

function setup({run,api,job,status,report,selectedLayer,isBusy,refresh,ensureService,isStarPreview,onApplied=()=>{}}) {
  const {app,constants}=host;
  const hint=$('detailSummary').textContent;
  const modes=['milkyway','nebula','airglow-green','airglow-red'];
  const names=['银河细节','发射星云候选','绿色气辉候选','红色气辉候选'];
  const labels={structure:'银河明暗与暗带',texture:'云气细纹理',nebula:'红色星云候选',
    'airglow-green':'绿色气辉候选','airglow-red':'红色气辉候选'};
  const groupName=()=> '云气增强 · '+names[$('detailMode').selectedIndex];
  const applied=new Map();
  const detached=new Set();
  const duplicateMessage='此底图已有同类增强。请调整对应增强层的不透明度，或选择其他模式。';
  $('detailMode').selectedIndex=0;
  const mode=()=>modes[$('detailMode').selectedIndex];
  const useReference=()=>$('detailSiril').checked;
  const airglow=()=>mode().startsWith('airglow-');
  let airReference=false,deepReference=false;
  const instructions=()=>airglow()?(useReference()?'参考图若已做背景提取，建议取消勾选，改用当前底图。':
    '从当前底图提取气辉。可选中灯光和地景加以保护。'):
    useReference()?hint:mode()==='milkyway'?'只提取局部明暗。可选中地景或亮星加以保护。':
    '按局部颜色筛选，不能区分所有灯光与真实信号。可选中地景或灯光加以保护。';
  let preview=null,task=null,canceled=false,adjusting=null,revision=0,reference=null;
  const contains=id=>app.documents.some(d=>d.id===id);
  const remove=key=>key?api('/images/'+key,undefined,false,'DELETE').catch(()=>{}):Promise.resolve();

  function amount() {
    const value=$('detailAmount').value;
    if(!String(value).trim() || !Number.isFinite(Number(value)) || value<0 || value>100)
      throw new Error('请输入 0 到 100 的增强强度。');
    return Number(value);
  }
  function photoSettings() {
    let strength;
    try {strength=amount();} catch(_) {strength=Number($('detailRange').value);}
    return {mode:$('detailMode').selectedIndex,amount:strength,
      siril:useReference(),airReference,deepReference,reference,auto:$('detailAuto').checked,protect:$('detailProtect').checked};
  }
  const defaults=photoSettings();
  let photoID;
  const activePreview=()=>preview && (photoID===undefined || preview.input.docID===photoID)?preview:null;
  function changePhoto(id,saved=defaults) {
    // There is one preview tab. Its comparison state belongs to that tab
    // alone, not the next photo or a later preview of the same photo.
    const old=activePreview();
    if(old) {
      old.before=$('detailBefore').checked;old.scope=$('detailWeights').checked;
      old.summary=$('detailSummary').textContent;
    }
    photoID=id ?? null;
    const p=activePreview();
    $('detailMode').selectedIndex=p?.mode ?? saved.mode;
    airReference=saved.airReference;deepReference=saved.deepReference;
    $('detailSiril').checked=saved.siril;reference=saved.reference;
    $('detailAmount').value=saved.amount;$('detailRange').value=saved.amount;
    $('detailAuto').checked=saved.auto;$('detailProtect').checked=saved.protect;
    $('detailBefore').checked=!!p?.before;$('detailWeights').checked=!!p?.scope;
    showMode();
    if(p?.summary) $('detailSummary').textContent=p.summary;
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
      throw new Error('已有增强组被移动或改变了混合方式。请放回底图上方并使用穿透模式。');
    for(const item of stack.slice(0,-1)) {
      const prior=applied.get(doc.id+':'+item.id);
      if(item.isClippingMask) {
        if(prior) throw Error('增强组不应剪贴到底图，请恢复穿透模式。');
        continue;
      }
      if(prior && prior.base!==layer.id) throw new Error('此增强组来自其他底图，请核对图层顺序。');
      // Older PSDs retained Photoshop's localized suffix on a duplicated sky.
      const name=item.name.replace(/(?: (?:拷贝|copy)(?: \d+)?)+$/i,'');
      if(prior?prior.mode===mode():name===groupName() || mode()==='milkyway' && name==='云气增强 · Siril 细节')
        throw new Error(duplicateMessage);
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
      p.tab.layers[i+1].visible && host.visibilityOf(p.tab.layers)===p.visibility &&
      (!p.weights || p.tab.layers[0].id===p.weights.id && p.weights.visible);
  }
  function validate(p) {
    if(!owned(p) || !current(p.input) || ![p.input.docID,p.tabID].includes(app.activeDocument?.id))
      throw new Error('底图、文档或预览已变化。请回到原工程重新生成预览。');
  }
  function checkedStrength(p) {
    const value=amount();
    if(p.adjustError || p.strength!==value) throw Error('预览尚未更新，请重新调整强度后应用。');
    return value;
  }
  function clearPreview() {
    preview=null;
    $('detailBefore').checked=false;
    $('detailWeights').checked=false;
    $('detailSummary').textContent=instructions();
  }
  function updateActions(busy=isBusy()) {
    for(const id of detached) if(!contains(id)) detached.delete(id);
    if(preview && !contains(preview.tabID)) clearPreview();
    const p=activePreview();
    let selected=false;
    try {selected=!!selectedLayer('backgroundSource').layer;} catch(_) {}
    $('detailChoose').disabled=busy || !selected;
    $('detailMode').disabled=busy || !!p;
    $('detailSiril').disabled=busy || !!p;
    $('detailReplace').disabled=busy || !!p;
    const scope=$('detailWeights').checked;
    let reason=!selected?'请先选择无星底图。':!p?'请先生成增强预览。':scope?'关闭「查看作用范围」后可应用。':'';
    if(!busy && !reason) {
      try {validate(preview);} catch(_) {reason='文档或预览已变化，请取消后重新生成。可在应用后的增强组上画蒙版。';}
      if(!reason) try {checkedStrength(preview);} catch(e) {reason=e.message;}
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
    $('detailAuto').disabled=busy || !!p;
    $('detailProtect').disabled=busy || !!p;
    $('detailWeights').disabled=busy || !p?.weights;
    $('detailCancel').disabled=!task && (busy || !p);
    $('detailBefore').disabled=busy || !p || $('detailWeights').checked;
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
    const kept=contains(p.tabID);
    if(kept) detached.add(p.tabID);
    clearPreview();
    return kept;
  }

  async function create(input,meta,result) {
    const {doc}=input;
    const valid=()=>!canceled && app.activeDocument?.id===doc.id && current(input);
    const rgb={...meta,components:3,packed16:true};
    const bands=await host.readPackedResult(result,rgb,api,valid);
    return host.core.executeAsModal(async context=>{
      if(!valid()) throw new Error('底图或当前文档已变化，已停止创建云气预览。');
      const tab=await doc.duplicate('云气增强预览 · '+meta.name,true);
      try {
        const check=()=>{
          if(canceled || context.isCancelled || doc.activeHistoryState.id!==input.history)
            throw new Error('已停止创建云气预览。');
        };
        const copied=Array.from(tab.layers);
        let base;
        if(input.sky) {
          base=await host.copySky(doc,input.layer,tab,'已有云气增强');
        } else {
          base=await tab.createLayer({name:'原无星底图'});
          await host.copyOpaquePixels(tab,base,meta,check);
        }
        for(const layer of copied) await layer.delete();
        base.visible=true;base.opacity=100;base.blendMode=constants.BlendMode.NORMAL;
        const parts=[];
        for(const {role,image} of result.layers) {
          tab.activeLayers=[parts[0] || base];
          const part=await host.write(tab,image,rgb,labels[role],api,report,context,null,parts.length?null:bands);
          check();
          if(!parts.length && input.sky) base.sendToBack();
          else if(tab.layers[0].id!==part.id) part.move(parts[0] || base,constants.ElementPlacement.PLACEBEFORE);
          part.visible=true;part.opacity=100;part.blendMode=constants.BlendMode.LINEARLIGHT;
          parts.unshift(part);
        }
        const effect=await tab.createLayerGroup({name:groupName(),fromLayers:parts,blendMode:constants.BlendMode.PASSTHROUGH});
        if(!effect || effect.layers.length!==parts.length || effect.layers.some((l,i)=>l.id!==parts[i].id))
          throw Error('无法保留云气分层，已停止预览。');
        effect.visible=true;effect.blendMode=constants.BlendMode.PASSTHROUGH;
        const strength=amount();
        effect.opacity=strength;
        let weights;
        if(result.weightImage) {
          tab.activeLayers=[effect];
          weights=await host.write(tab,result.weightImage,rgb,'作用范围',api,report,context);
          check();
          if(tab.layers[0].id!==weights.id) weights.move(effect,constants.ElementPlacement.PLACEBEFORE);
          weights.visible=true;weights.blendMode=constants.BlendMode.NORMAL;weights.opacity=0;
        }
        app.activeDocument=tab;
        if(tab.layers.length!==(weights?3:2) || tab.layers[tab.layers.length-1].id!==base.id ||
           tab.layers[weights?1:0].id!==effect.id || effect.blendMode!==constants.BlendMode.PASSTHROUGH)
          throw Error('无法将增强组与底图分开，已停止预览。');
        return {tab,tabID:tab.id,input,effect,weights,strength,mode:$('detailMode').selectedIndex,visibility:host.visibilityOf(tab.layers),
          history:tab.activeHistoryState.id,anchor:tab.activeHistoryState};
      } catch(e) {
        await tab.closeWithoutSaving();
        if(contains(doc.id)) app.activeDocument=doc;
        throw e;
      }
    },{commandName:'预览云气增强'});
  }
  async function pickReference() {
    const owner=photoID;
    const file=await fs.getFileForOpening({types:['tif','tiff'],allowMultiple:false});
    if(!file) return null;
    if(owner!==photoID) throw Error('照片已切换，请重新选择参考图。');
    if(!file.nativePath) throw Error('请从本地选择 Siril 无星 TIFF。');
    reference={name:file.name,nativePath:file.nativePath};
    showMode();
    return reference;
  }
  async function choose() {
    if(activePreview() && contains(preview.tabID) && !owned(preview))
      throw Error('云气预览已改动或另存。请先取消，保留修改后回到源照片。');
    const input=source();
    const startID=app.activeDocument?.id;
    const fromStars=()=>app.activeDocument?.id===startID && current(input) && isStarPreview?.(app.activeDocument,input.doc);
    if(startID!==input.docID && startID!==activePreview()?.tabID && !fromStars())
      throw Error('请回到无星底图所在的原工程再生成预览。');
    amount();
    await host.checkCloudBase(input.doc,input.layer);
    const external=useReference();
    const file=external?(reference || await pickReference()):null;
    if(external && !file) return;
    const samePhoto=preview?.input.docID===input.docID;
    if(await discard() && samePhoto) throw Error('已保留改动的预览，请回到源照片重新生成。');
    await ensureService();
    // Come back only from the exact star preview that requested the new view.
    // Read pixels and the optional protection selection from the source.
    if(startID!==input.docID && fromStars()) {
      await host.core.executeAsModal(async context=>{
        if(!context.isCancelled && fromStars()) app.activeDocument=input.doc;
      },{commandName:'切回无星底图所在工程'});
    }
    if(!current(input) || app.activeDocument?.id!==input.doc.id)
      throw new Error('请回到无星底图所在的原工程再生成预览。');
    let meta,result,protection;
    canceled=false;
    try {
      status('正在读取无星底图…');
      if($('detailProtect').checked) {
        protection=await host.core.executeAsModal(()=>host.uploadSelection(input.doc,api,report),
          {commandName:'读取云气保护选区'});
      }
      meta=await host.upload(input.doc,input.layer,api,report,{history:input.history,
        commandName:'读取无星底图',current:()=>current(input) && app.activeDocument?.id===input.doc.id});
      result=await job({op:'enhance',image:meta.id,mode:mode(),source:file?.nativePath,strength:1,
        autoAlign:$('detailAuto').checked,protection,layers:true},id=>{task=id;updateActions(true);});
      task=null;
      updateActions(true);
      if(canceled) return;
      const stats=result.alignment;
      const luminance=mode()==='milkyway';
      const roles=luminance?['structure','texture']:[mode()];
      const scope=!external || !luminance;
      if(!result.packed16 || !Array.isArray(result.layers) || result.layers.length!==roles.length ||
         result.layers.some((l,i)=>l.role!==roles[i] || !l.image) || result.layers[0].image!==result.image ||
         external!==!!stats || (external && !['verified','registered'].includes(stats.alignment)) ||
         scope!==!!result.weightImage || (scope && result.signal?.mode!==mode()))
        throw new Error('请使用配套的云气增强后台。');
      preview=await create(input,meta,result);
      const alignment=external?(stats.alignment==='verified'?'原位核对通过':'已自动配准')+
        (stats.starSuppressed?'（仅配准时抑制星点）':'')+
        ' · '+stats.verifiedRegions+'/'+stats.totalRegions+' 区域 · 中位偏差 '+stats.medianResidualPx+
        ' 像素。'+(stats.sourceICC?'':'参考图无 ICC，')+(luminance?'仅取明暗。':'仅参考局部色差。'):'';
      $('detailSummary').textContent=alignment+(result.signal?'作用范围约 '+(100*result.signal.coverage).toFixed(1)+
        '%。请检查地景和灯光。':'')+(protection?'已保护选区。':'');
      status('云气预览已生成。应用后可调整整组强度，单独开关或复制线性光层。');
    } finally {
      task=null;
      await remove(result?.image);await remove(meta?.id);await remove(protection);
    }
  }

  function adjust() {
    const p=activePreview();
    if(!p || isBusy()) return;
    ++revision;
    if(adjusting) return adjusting;
    adjusting=(async()=>{
      let applied;
      do {
        validate(p);
        await host.core.executeAsModal(async context=>{
          validate(p);
          if(context.isCancelled) throw new Error('已取消云气预览。');
          // Several slider events may have arrived while Photoshop was busy.
          applied=revision;
          const strength=amount();
          if(p.history!==p.anchor.id) p.tab.activeHistoryState=p.anchor;
          p.effect.opacity=$('detailBefore').checked?0:strength;
          if(p.weights) p.weights.opacity=$('detailWeights').checked?100:0;
          p.history=p.tab.activeHistoryState.id;
          p.strength=strength;
        },{commandName:'调整云气强度'});
        if(p.adjustError && $('status').textContent===p.adjustError) status('云气预览已更新。');
        p.adjustError=null;
      } while(applied!==revision && activePreview()===p);
    })().catch(e=>{
      p.adjustError=e.message || String(e);
      if(activePreview()===p) status(p.adjustError,true);
    }).finally(()=>{
      adjusting=null;
      if(preview===p && (p.adjustError || $('detailApply').disabled)) updateActions();
    });
    return adjusting;
  }

  async function apply() {
    await adjusting;
    if(!activePreview()) throw new Error('请先生成增强预览。');
    if($('detailWeights').checked) throw new Error('请先关闭查看作用范围。');
    const p=preview;
    validate(p);
    const {doc,layer,top}=p.input,opacity=checkedStrength(p);
    const added=await host.transaction(doc,'云气增强',async context=>{
      validate(p);
      const output=await p.effect.duplicate(doc);
      output.name=groupName();
      output.move(top,constants.ElementPlacement.PLACEBEFORE);
      output.blendMode=constants.BlendMode.PASSTHROUGH;output.opacity=opacity;output.visible=true;
      const siblings=layer.parent?.layers || doc.layers;
      const index=siblings.findIndex(item=>item.id===output.id);
      if(index<0 || siblings[index+1]?.id!==top.id || host.skyLayers(doc,layer)[0].id!==output.id ||
         output.layers.length!==p.effect.layers.length || output.layers.some((l,i)=>!l.visible || l.name!==p.effect.layers[i].name))
        throw new Error('无法在无星底图上方保留云气分层，已停止应用。');
      if(context.isCancelled) throw new Error('已取消云气增强。');
      app.activeDocument=doc;
      return output;
    });
    applied.set(doc.id+':'+added.id,{base:layer.id,mode:mode()});
    await discard();
    onApplied(doc,layer);
    refresh();status('已保留无星底图。可调整云气组不透明度、复制分层或一次撤销。');
  }

  $('detailOptions').addEventListener('click',()=>{
    const opened=!$('detailSettings').classList.contains('expanded');
    $('detailSettings').classList.toggle('expanded',opened);
    $('detailOptions').setAttribute('aria-expanded',String(opened));
    $('detailOptions').textContent='云气增强 '+(opened?'▴':'▾');
  });
  function showMode() {
    const external=useReference();
    $('detailAutoRow').classList.toggle('collapsed',!external);
    $('detailReference').classList.toggle('collapsed',!external || !reference);
    $('detailReferenceName').textContent=external && reference?reference.nativePath.split(/[\\/]/).slice(-2).join(' / '):'';
    $('detailWeightsRow').classList.toggle('collapsed',external && mode()==='milkyway');
    $('detailChoose').textContent=external && !reference?'选择无星 TIFF 并预览':'生成增强预览';
    $('detailSummary').textContent=instructions();
  }
  showMode();
  $('detailMode').addEventListener('change',()=>{
    $('detailSiril').checked=airglow()?airReference:deepReference;
    showMode();updateActions();
  });
  $('detailSiril').addEventListener('change',()=>{
    if(airglow()) airReference=useReference(); else deepReference=useReference();
    showMode();updateActions();
  });
  $('detailReplace').addEventListener('click',()=>run(pickReference,false,true));
  $('detailWeights').addEventListener('change',()=>{
    if($('detailWeights').checked) $('detailBefore').checked=false;
    updateActions();return adjust();
  });
  $('detailChoose').addEventListener('click',()=>run(choose));
  function slide() {
    const value=$('detailRange').value;
    if(!activePreview()?.adjustError && String($('detailAmount').value).trim() && Number($('detailAmount').value)===Number(value))return;
    $('detailAmount').value=value;return adjust();
  }
  $('detailRange').addEventListener('input',slide);
  $('detailRange').addEventListener('change',slide);
  $('detailAmount').addEventListener('change',()=>{
    try {$('detailRange').value=amount();return adjust();} catch(e) {
      if(activePreview()) preview.adjustError=e.message;
      status(e.message,true);updateActions();
    }
  });
  $('detailBefore').addEventListener('change',adjust);
  $('detailApply').addEventListener('click',()=>run(apply));
  $('detailCancel').addEventListener('click',async()=>{
    if(task) {
      canceled=true;
      try {await api('/jobs/'+task,undefined,false,'DELETE');} catch(e) {status(e.message,true);}
    } else if(!isBusy() && activePreview()) {
      try {
        const kept=await discard();
        updateActions();
        status(kept?'已保留改动的预览。请回到源照片继续处理。':'已退出云气预览，原工程未修改。');
      }
      catch(e) {status(e.message,true);}
    }
  });
  return {updateActions,photoSettings,changePhoto,isDetachedPreview:id=>detached.has(id),
    ownsPreview:(tab,doc)=>!!tab && preview?.tabID===tab.id && preview.input.docID===doc.id &&
      !adjusting && owned(preview) && current(preview.input),
    previewDocumentID:()=>preview?.tabID ?? null,previewSourceID:()=>preview?.input.docID};
}
module.exports={setup};
