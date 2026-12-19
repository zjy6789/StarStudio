const host=require('./host.js');
const $=id=>document.getElementById(id);
const spec=require('./star-parameters.json');
const tools=Object.entries(spec.tools).map(([name,tool])=>[
  name,tool.title,tool.hint,Object.entries(tool.parameters).map(([key,p])=>[key,p.label,p.min,p.max,p.step,p.initial ?? p.default])
]);

function setup({run,api,job,status,report,selectedLayer,useActive,value,refresh,currentPage,
  refreshBlendModes=()=>{},starEncoding=(doc,layer)=>host.starEncoding(doc,layer),ensureService=async()=>{},isBusy=()=>false,isUpdatingPickers=()=>false}) {
  let meta=null,last=null,desired=null,timer=null,previewState=null,worker=null,jobID=null;
  let paused=false,modalBusy=false,compositionVersion=0,compositionKey=null,nativeQueue=Promise.resolve(),failedKey=null,runningKey=null;
  let displayed=null,compositionError=null,selectionError=null,canceling=null,pendingResultKey=null;
  let previewErrorStatus=null,confirmed=null;
  // Even a preview kept open after an edit belongs to its original photo.
  const previewSources=new Map();
  let warming=null,quickPending=null,quickRunning=false,settled=false,viewTimer=null;
  let radiusDrag=null,deferredJob=null,catalogSource=null;
  const settleMs=180;
  let strengthControl='reduction';
  let adoptingJob=false,applyTarget=null,session=null;
  const applied=[];
  function related(doc,source) {
    const parent=applied.find(record=>record.docID===doc.id && record.layerID===source.id);
    const origin=parent?.originID || source.id;
    return {origin,records:applied.filter(record=>record.docID===doc.id && record.originID===origin)};
  }
  const committed={},sliderTick={};
  function setNumber(id,value,fromSlider=false) {
    committed[id]=Number(value);
    $(id).value=String(value);
    if(!fromSlider) $(id+'_range').value=sliderTick[id](value);
  }
  function readNumber(id,min,max) {
    const raw=String($(id).value).trim(),n=Number(raw);
    return /^[+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?$/i.test(raw) && n>=min && n<=max?n:null;
  }
  function settings() {
    const result={};
    for(const [name,,,specs] of tools) {
      result[name]={enabled:$(name+'Enabled').checked};
      for(const [key,,min,max] of specs) {
        const id='process_'+name+'_'+key;
        result[name][key]=key==='adaptive'?Number($(id).checked):readNumber(id,min,max) ?? committed[id];
      }
    }
    return result;
  }
  function curvePlot(values) {
    const points=values.map((v,i)=>(i*300/(values.length-1)).toFixed(2)+','+(75-v*75).toFixed(2)).join(' ');
    $('processCurve').src='data:image/svg+xml;base64,'+btoa('<svg xmlns="http://www.w3.org/2000/svg" width="300" height="75"><path d="M0 75L300 0" stroke="#555"/><polyline points="'+points+'" fill="none" stroke="#8fd2ff" stroke-width="2"/></svg>');
  }
  function native(action) {
    const work=nativeQueue.then(async()=>{
      modalBusy=true;
      try {return await action();} finally {modalBusy=false;}
    });
    nativeQueue=work.catch(()=>{});return work;
  }
  const remove=(key,path='/images')=>key?api(path+'/'+key,undefined,false,'DELETE').catch(()=>{}):Promise.resolve();
  const processingReport=progress=>{if(currentPage()==='process') report(progress);};
  async function uploadSource(target,applying=false) {
    const path=target.info.starEncoding==='signed'?'/star-sources':'/images';
    const uploadAPI=(url,...args)=>api(url.replace(/^\/images(?=\/|$)/,path),...args);
    const current=()=>{
      if(applying) return true;
      const next=paused?applyTarget:currentPage()==='process' && desired;
      return !selectionError && next?.enabled && next.info.sourceKey===target.info.sourceKey &&
        next.info.starEncoding===target.info.starEncoding;
    };
    if(!current()) return null;
    try {
      const data=await host.upload(target.doc,target.layer,uploadAPI,processingReport,{history:target.history,current});
      return {...data,path,starEncoding:target.info.starEncoding};
    } catch(e) {
      if(applying || !e.stale) throw e;
      if(!paused && !selectionError && currentPage()==='process') schedule();
      return null;
    }
  }
  function selection() {
    const {doc,layer}=selectedLayer('processSource');
    refreshBlendModes();
    const history=doc.activeHistoryState.id,sourceKey=doc.id+':'+layer.id+':'+history;
    const size=doc.bitsPerChannel===host.constants.BitsPerChannelType.EIGHT?8:doc.bitsPerChannel===host.constants.BitsPerChannelType.SIXTEEN?16:32;
    const info={docID:doc.id,layerID:layer.id,name:layer.name,width:doc.width,height:doc.height,
      size,components:doc.mode===host.constants.DocumentMode.RGB?4:2,sourceKey,starEncoding:starEncoding(doc,layer)};
    return withSettings({doc,layer,info,history},settings());
  }
  function withSettings(source,options) {
    const selectionOnly=!!(options.glow.enabled && options.glow.adaptive && $('processSelection').checked);
    const active=selectionOnly?['selection',options.glow.selection,options.glow.color]:
      Object.entries(options).filter(([,tool])=>tool.enabled);
    const key=source.info.sourceKey+':'+source.info.starEncoding+':'+JSON.stringify(active);
    return {...source,options,key,enabled:active.length>0,selectionOnly};
  }
  function basisMode(target) {
    const {reduction,glow}=target.options;
    return glow.enabled && (!reduction.enabled || strengthControl==='glow')?'glow':'reduction';
  }
  function previewMode(target) {
    return last?.result.jointBasis && target.options.reduction.enabled && target.options.glow.enabled?'joint':basisMode(target);
  }
  function editableStars(info,blend) {
    return info.size===16 && info.components===4 &&
      ((info.starEncoding==='black' && blend==='screen') || (info.starEncoding==='gray' && blend==='linearLight'));
  }
  function basisKey(target,mode,unlit=false) {
    if(!target || target.selectionOnly || !host.readStarBasis) return null;
    mode=mode || previewMode(target);
    const {info,options}=target;
    if(!editableStars(info,value('processBlend')) || info.width*info.height*12>300*1024*1024 ||
       (mode!=='joint' && !options[mode].enabled) || options.coma.enabled || options.color.enabled || options.curve.enabled ||
       (mode==='joint' && info.starEncoding!=='black')) return null;
    // Only opaque star pixels live in the group. The backdrop affects
    // compositionVersion and the displayed result, never these pixels.
    if(mode==='joint') {
      const {strength:r,...reduction}=options.reduction,{strength:g,...glow}=options.glow;
      return JSON.stringify([info.sourceKey,info.starEncoding,mode,reduction,glow]);
    }
    const {strength,...fixed}=options[mode];
    const other=mode==='glow'?options.reduction:options.glow;
    return JSON.stringify([info.sourceKey,info.starEncoding,mode,fixed,!unlit && other.enabled?other:null]);
  }
  function usableBasis(target,key) {
    const basis=previewState?.basis;
    if(!key) return false;
    if(!target.options.glow.enabled && basis?.unlitKey===key) return true;
    if(basis?.key!==key) return false;
    // A new exact image may have finished computing without reaching PS.
    // The currently installed halo still has its own reference and limit.
    const pending=last && !last.presented;
    if(basis.mode==='glow' || basis.mode==='joint') {
      const amount=target.options.glow.strength;
      if(amount<basis.lowValue || amount>basis.highValue) return false;
      if(basis.mode==='glow') return true;
      return (pending || basis.reference===last?.reduction) && !haloOutOfRange(target,key);
    }
    return !target.options.glow.enabled || (pending || basis.image===last?.result.image) && !haloOutOfRange(target,key);
  }
  function haloOutOfRange(target,key) {
    const basis=previewState?.basis;
    if(!key || basis?.key!==key || basis.mode==='glow' || !target.options.glow.enabled) return false;
    const factor=basis.mode==='joint'?target.options.glow.strength/basis.highValue:1;
    return Math.abs(target.options.reduction.strength-basis.reference)*factor>basis.haloLimit;
  }
  function warm(target,result,exact) {
    const mode=previewMode(target),key=basisKey(target,mode),state=previewState,version=compositionVersion;
    const joint=mode==='joint';
    if(!key || !result?.[mode+'Basis'] || !state || state.image!==result.image ||
       (warming?.image===result.image && warming.key===key && warming.state===state) ||
       usableBasis(target,key) || $('processOriginal').checked) return;
    const interval=joint?[0,result.jointBasis]:mode==='glow'?result.glowBasis:[0,1];
    if(!Array.isArray(interval) || !(interval[0]>=0 && interval[0]<interval[1] && interval[1]<=5)) return;
    const curve=joint?result.jointCurve:mode==='glow'?(result.glowCurve ?? 0):0;
    if(!Number.isFinite(curve) || curve<0 || curve>.059) return;
    const reference=target.options.reduction.strength,haloLimit=joint?result.jointLimit:result.haloReuseLimit;
    if(mode!=='glow' && target.options.glow.enabled &&
       !(Number.isFinite(haloLimit) && haloLimit>0 && haloLimit<=1)) return;
    const ticket=warming={image:result.image,key,state};
    const current=()=>warming===ticket && state===previewState && version===compositionVersion &&
      !paused && !selectionError && !isBusy() && currentPage()==='process' && last?.result.image===result.image &&
      desired && !$('processOriginal').checked && basisKey(desired)===key &&
      desired.options[joint?'glow':mode].strength>=interval[0] && desired.options[joint?'glow':mode].strength<=interval[1];
    const data=meta;
    // An older bridge or a failed warm-up only disables the shortcut.
    // No download or wait for idle input holds a Photoshop modal.
    const unlitKey=joint?basisKey(target,'reduction',true):mode==='reduction' && !target.options.glow.enabled?key:null;
    const neutral=joint?state.basis?.unlitKey===unlitKey:
      interval[0]===0 && !(mode==='glow'?target.options.reduction.enabled:target.options.glow.enabled);
    const alternate=joint || result.alternateBasis===mode?mode:null;
    host.readStarBasis(result.image,data,api,current,neutral,mode==='reduction' && data.starEncoding==='black'?exact:null,alternate).then(bands=>{
      if(!bands || !current()) return;
      return native(async()=>{
        const valid=()=>current() && target.doc.activeHistoryState.id===target.history;
        if(!valid()) return;
        const basis=await host.installStarBasis(state,key,bands,data,valid,mode,unlitKey);
        if(basis && state===previewState) {
          state.basis={...basis,unlitKey,image:result.image,mode,lowValue:interval[0],highValue:interval[1],curve,reference,haloLimit,
            radius:target.options.reduction.radius};
          if(current()) {
            previewHint();
            if(desired.key!==target.key) quickPreview(desired);
          }
        }
      });
    }).catch(()=>{}).finally(()=>{if(warming===ticket) warming=null;});
  }
  function quickPreview(target) {
    // Below one pixel erosion interpolates between the source and radius 1.
    // Only the native opacity can use that equivalence. Preserve the real
    // key and settings for cancellation, exact rendering and Apply.
    const basis=previewState?.basis,tool=target.options.reduction;
    if(tool.enabled && basis?.radius<=1 && basis.mode!=='glow' && tool.radius!==basis.radius &&
       tool.radius>=spec.tools.reduction.parameters.radius.min && tool.radius<=1 &&
       tool.strength>=0 && tool.strength<=1) {
      const strength=tool.strength*tool.radius/basis.radius;
      if(strength>1) return;
      const reduction={...tool,radius:basis.radius,strength};
      target={...target,options:{...target.options,reduction}};
    }
    // An exact reduction-only result has no joint descriptor, but its
    // preview tab may still contain the light from before it was muted.
    const joint=basis?.mode==='joint' && tool.enabled && target.options.glow.enabled;
    const key=basisKey(target,joint?'joint':undefined);
    if(!usableBasis(target,key) || $('processOriginal').checked || displayed?.sourceKey!==target.info.sourceKey ||
       displayed.composition!==compositionKey) return;
    quickPending={target,key,version:compositionVersion};
    if(quickRunning) return true;
    function drain() {
      quickRunning=true;
      native(async()=>{
        const frame=quickPending;
        quickPending=null;
        if(!frame) return;
        const {target,key,version}=frame;
        const current=()=>version===compositionVersion && !paused && !isBusy() && !selectionError &&
          currentPage()==='process' && !$('processOriginal').checked && desired?.key===target.key &&
          displayed?.region?.key!==target.key &&
          (last?.key!==target.key || (timer!==null && last.presented)) &&
          usableBasis(target,key) && target.doc.activeHistoryState.id===target.history;
        if(!current()) return;
        // Invalidate the exact composition before a gesture can return to it.
        compositionKey=null;
        // Release can start downloading a native-scale region during redraw.
        // Both frames belong to the same composition until compose() replaces it.
        displayed.composition=null;
        const {mode,lowValue,highValue,reference}=previewState.basis;
        const joint=mode==='joint',reduction=target.options.reduction.strength;
        const amount=joint?reduction:(target.options[mode].strength-lowValue)/(highValue-lowValue);
        const light=joint?(target.options.glow.enabled?target.options.glow.strength/highValue:0):undefined;
        const fromOriginal=!previewState.image;
        let shown=false;
        try {
          shown=await host.showStarBasis(previewState,amount,current,light,fromOriginal);
        } finally {
          // If the tab is no longer eligible for fast preview, still
          // honor the request to leave the original comparison.
          if(fromOriginal && !shown && current()) compose();
        }
        if(shown && current()) {
          const changed=joint?(reduction!==reference?'reduction':'glow'):mode;
          Object.assign(displayed,{key:null,quick:target.key,mode:changed});
          previewHint();
        }
      }).catch(()=>{}).finally(()=>{
        quickRunning=false;
        if(quickPending) drain();
      });
    }
    drain();
    return true;
  }
  function background() {
    if(value('processBackground')==null) return null;
    const selected=selectedLayer('processBackground');
    if(selected.layer.id===value('processSource')) throw new Error('背景与星点请选择不同图层。');
    const skyState=host.skyVisibility(selected.doc,selected.layer);
    if(skyState==='clipped') throw Error('请选择剪贴组底部的无星底图，插件会带上它的剪贴调整。');
    return {...selected,skyState,key:selected.doc.activeHistoryState.id+':'+skyState};
  }
  function previewLocation() {
    const doc=desired?.doc;
    const available=doc && !selectionError && previewState?.sourceDocID===doc.id;
    const behind=available && host.app.activeDocument?.id===doc.id;
    $('processShowPreview').classList.toggle('collapsed',!behind);
    $('processTarget').textContent=doc && !selectionError?
      (behind?'预览在另一标签 · ':'')+'写回至 '+doc.title:'';
  }
  function showPreview() {
    const state=previewState,target=desired;
    if(!target || !state || paused || isBusy() || selectionError)return;
    return native(()=>host.core.executeAsModal(async()=>{
      const tab=host.app.documents.find(d=>d.id===state.docID);
      if(!tab || state!==previewState || target!==desired || paused || isBusy() || selectionError ||
         currentPage()!=='process' || state.sourceDocID!==target.doc.id ||
         host.app.activeDocument?.id!==target.doc.id || target.doc.activeHistoryState.id!==target.history ||
         !host.ownsStarPreview(state,tab))throw Error('预览或来源已变化，请重新确认图层。');
      host.app.activeDocument=tab;
    },{commandName:'查看星点加工预览'})).then(previewLocation,e=>status(e.message,true));
  }
  $('processShowPreview').addEventListener('click',showPreview);
  function previewHint() {
    const originalName=value('processBackground')==null?'原星点':'原合成';
    $('processCompareLabel').textContent='查看'+originalName;
    $('processCompareLabel').classList.toggle('comparing',$('processOriginal').checked);
    let message;
    if(selectionError) message='图层选择无效；'+(displayed?'当前仍为上次完成画面。':'尚未生成预览。')+selectionError;
    else if(!desired) message=value('processSource')==null?'请选择星点和可选背景。':'确认图层后点击「开始预览」，可先调整参数。';
    else if(compositionError) message='预览更新失败；'+(displayed?'当前仍为上次完成画面。':'尚未生成预览。')+compositionError;
    else if(failedKey===desired.key) message=desired.selectionOnly?'筛选计算失败，请重试预览。':
      (displayed?.quick===desired.key?'快速预览 · 全图计算失败':'当前参数计算失败，画面尚未更新。');
    else if(displayed?.sourceKey!==desired.info.sourceKey) message='正在切换来源；当前预览尚未显示所选图层。';
    else if(displayed.composition!==compositionKey) message='正在更新背景与混合；当前仍为上次完成画面。';
    else if($('processOriginal').checked) message='正在查看'+originalName+'：仅绕过星点加工，背景、混合与预览文档保持不变。此勾选只比较，不改变执行参数。';
    else if(!desired.enabled) message='未启用加工，当前显示'+originalName+'。';
    else if(needsCatalog(desired)) message=catalogSource.message+'，完成后使用最新参数。';
    else if(desired.selectionOnly) message=displayed.key===desired.key?'仅显示将产生辉光的星点。取消勾选可返回合成预览。':'正在更新筛选结果…';
    else if(displayed.key===desired.key) message='全分辨率预览已更新，与当前参数一致。'+(usableBasis(desired,basisKey(desired))?
        (previewState.basis.mode==='joint' && desired.options.glow.enabled?' 缩星与辉光':previewState.basis.mode==='glow'?' 辉光':' 缩星')+'快速预览已就绪。':'');
    else if(displayed.region?.key===desired.key) message='原像素局部预览 · 正在精算全图';
    else if(displayed.region) message='显示上次局部预览 · 正在更新';
    else if(haloOutOfRange(desired,basisKey(desired)))
      message='辉光变化较大，暂时保留上次画面，停手后自动精算。';
    else if(displayed.quick===desired.key) message='快速预览'+(displayed.mode==='reduction' && desired.options.glow.enabled?' · 辉光待更新':'')+' · 正在精算全图';
    else if(displayed.quick) message='当前显示上次快速预览，正在更新。';
    else message='正在计算新参数；'+(displayed.key?'当前显示上次完成结果。':'当前显示'+originalName+'。');
    const scope=desired && !selectionError && !desired.selectionOnly?(value('processBackground')==null?'仅星点 · ':'仅星点与所选背景 · '):'';
    if(last?.key===desired?.key && last?.result.selectedStars!=null && displayed?.key===desired.key && !$('processOriginal').checked)
      message+=' 辉光选中约 '+last.result.selectedStars+' / '+last.result.detectedStars+' 颗。';
    const hint=$('processPreviewHint');
    const issue=!!selectionError || previewFailed();
    const ready=!!(!issue && desired?.enabled && !$('processOriginal').checked &&
      displayed?.key===desired.key && displayed.composition===compositionKey);
    hint.classList.toggle('ready',ready);
    hint.classList.toggle('issue',issue);
    hint.textContent=scope+message;
  }
  function showPreviewError(message) {
    previewErrorStatus=message;status(message,true);
  }
  function previewRecovered(message) {
    // Other operations share the header. Never erase a newer status.
    if(previewErrorStatus && $('status').textContent===previewErrorStatus) status(message);
    previewErrorStatus=null;
  }
  function invalidateSelection(error) {
    selectionError=error.message || String(error);compositionError=null;
    ++compositionVersion;compositionKey=null;clearPending();cancel();
    updateActions();previewLocation();previewHint();showPreviewError(selectionError);
  }
  function settingsHint(options=settings()) {
    const enabled=[];
    if(options.curve.enabled) enabled.push('星点亮度 '+options.curve.exposure+' EV（含高级曲线）');
    if(options.reduction.enabled) enabled.push('缩星 '+options.reduction.strength+'，半径 '+options.reduction.radius+' 像素');
    if(options.color.enabled) enabled.push('星点颜色 '+options.color.saturation);
    if(options.glow.enabled) enabled.push('辉光 '+options.glow.strength+'，半径 '+options.glow.radius+' 像素');
    if(options.coma.enabled) enabled.push('拉长星点修整 '+options.coma.strength);
    $('processSettingsHint').textContent=enabled.length?'已启用：'+enabled.join('；')+'。':'未启用加工；展开卡片只查看参数。';
  }
  function compose() {
    if(paused || isBusy() || selectionError || !desired || currentPage()!=='process') return Promise.resolve();
    const selected=desired,original=$('processOriginal').checked;
    const result=original || !selected.enabled?null:last?.sourceKey===selected.info.sourceKey && last.encoding===selected.info.starEncoding &&
      (last.key===selected.key || last.presented && last.selectionOnly===selected.selectionOnly)?
      {...last.result,width:selected.info.width,height:selected.info.height,components:selected.info.components}:null;
    let backdrop;
    try {backdrop=selected.selectionOnly?null:background();} catch(e) {invalidateSelection(e);return Promise.resolve();}
    const blend=selected.selectionOnly?'normal':value('processBlend'),key=JSON.stringify([selected.info.sourceKey,result?.image,backdrop?.layer.id,backdrop?.key,blend]);
    if(key===compositionKey) {previewHint();return nativeQueue;}
    // Leaving a page cancels queued work, but not the exact picture already
    // on the canvas. Only reuse the native state that finished that render.
    if(!compositionKey && !compositionError && !previewErrorStatus && previewState && displayed?.composition===key && displayed.state===previewState &&
       !modalBusy && !previewState.basis?.visible && !previewState.basis?.region) {
      const tab=host.app.documents.find(d=>d.id===previewState.docID);
      if(tab && host.ownsStarPreview(previewState,tab)) {
        compositionKey=key;
        if(result && last.key===selected.key) warm(selected,result);
        previewHint();return nativeQueue;
      }
    }
    compositionKey=key;
    if(compositionError) {compositionError=null;updateActions();}
    const version=++compositionVersion;
    const shownKey=result?last.key:null;
    pendingResultKey=shownKey;
    previewHint();
    return native(async()=>{
      if(version!==compositionVersion || paused) return;
      try {
        let exact;
        previewState=await host.canvasStarPreview(previewState,result,meta?.sourceKey===selected.info.sourceKey?meta:selected.info,
          backdrop,blend,api,processingReport,()=>version===compositionVersion && !paused && selected.doc.activeHistoryState.id===selected.history,
          bands=>{exact=bands;},confirmed?.startTabID);
        previewSources.set(previewState.docID,selected.doc.id);
        if(version===compositionVersion && !paused) {
          if(result && last?.result.image===result.image) last.presented=true;
          displayed={sourceKey:selected.info.sourceKey,key:shownKey,composition:key,state:previewState};previewLocation();previewHint();
          previewRecovered(backdrop?'当前预览星点与背景合成。':'当前仅预览星点。');
          if(shownKey===desired?.key) warm(selected,result,exact);
        }
      } catch(e) {
        if(version===compositionVersion) compositionKey=null;
        if(e.previewSwitched && version===compositionVersion) {
          endPreview();showPreviewError(e.message);return;
        }
        if(!e.stale && version===compositionVersion && !paused) {
          if(e.previewEdited) {invalidateSelection(e);return;}
          compositionError=e.message || String(e);showPreviewError(compositionError);previewHint();updateActions();
        }
      } finally {if(version===compositionVersion) pendingResultKey=null;}
    });
  }
  function needsCatalog(next) {
    return catalogSource && next?.options.glow.enabled && next.options.glow.adaptive &&
      next.info.sourceKey===catalogSource.sourceKey && next.info.starEncoding===catalogSource.starEncoding;
  }
  function cancel(hold=false,next=null) {
    if(hold && displayed?.region) displayed.region.held=true;
    else clearRegion();
    if(!jobID || jobID===canceling || needsCatalog(next)) return;
    catalogSource=null;
    deferredJob=null;
    const id=canceling=jobID;
    api('/jobs/'+id,undefined,false,'DELETE').catch(()=>{if(canceling===id) canceling=null;});
  }
  function clearPending() {
    radiusDrag=null;
    clearTimeout(viewTimer);viewTimer=null;
    clearTimeout(timer);timer=null;settled=false;
  }
  function onSettled() {
    // The last quiet interval can finish while a canceled job is still
    // releasing its input. A newer gesture invalidates this flag immediately.
    clearTimeout(viewTimer);viewTimer=null;
    timer=null;
    if(desired?.enabled && last?.key===desired.key) {compose();return;}
    settled=true;
    startWorker();
  }
  function finishDrag() {
    if(!deferredJob) return;
    const id=deferredJob;
    deferredJob=null;
    // A bounded server timeout also covers a missed release or a lost POST.
    api('/jobs/'+id+'/finish',{}).catch(()=>{});
  }
  function released() {
    finishDrag();
    radiusDrag=null;
    // A missed pointerup (including keyboard changes) still has the quiet timer.
    if(timer===null) return;
    clearTimeout(timer);onSettled();
  }
  function toneView(target) {
    const {color,curve,coma}=target.options;
    return (color.enabled || curve.enabled) && !coma.enabled && !target.selectionOnly &&
      editableStars(target.info,value('processBlend'));
  }
  function checkEarlyView(target,previousRadius) {
    // Nonlinear edits have no live opacity frame. During a short pause,
    // start the same job as release, only if Photoshop has a usable view.
    if(!host.starView || !previewState?.basis || !(basisKey(target) || toneView(target)) || !meta ||
       meta.sourceKey!==target.info.sourceKey || displayed?.composition!==compositionKey ||
       !(displayed?.quick || displayed?.key) || $('processOriginal').checked) return;
    let delay=80;
    if(previousRadius!==undefined) {
      const now=Date.now(),gap=previousRadius?now-previousRadius.time:0;
      radiusDrag={time:now};
      // At intermediate rates a normal debounce starts work just before
      // the next input cancels it. Try an earlier frame on deliberate moves,
      // then wait for release or a real pause if it could not keep up.
      if(gap>=75 && gap<=320) {
        // After a gap this long the quiet timer already starts a full job.
        // Retry the viewport first so one slow frame cannot stall the drag.
        if(previousRadius.awaitingFrame && gap<settleMs) {radiusDrag.awaitingFrame=true;return;}
        delay=gap<130?140:12;
      }
    }
    const early=delay===12,pending=timer,version=compositionVersion,preview=previewState;
    const current=()=>timer===pending && version===compositionVersion && preview===previewState &&
      !worker && !modalBusy && !isBusy() && currentPage()==='process' && !$('processOriginal').checked &&
      target.doc.activeHistoryState.id===target.history;
    viewTimer=setTimeout(async()=>{
      try {
        // The short probe can overlap the previous job's cancellation.
        if(early && worker) await worker;
        if(early && modalBusy) await nativeQueue;
        if(current() && await host.starView(preview) && current()) {
          if(radiusDrag) radiusDrag.probing=true;
          if(early) radiusDrag.awaitingFrame=true;
          clearTimeout(timer);onSettled();
        }
      } catch(_) {} // The ordinary timer and pointerup still handle this edit.
    },delay);
  }
  function parameterChanged(dragging=false) {
    // A slider never changes a layer selection. Revalidate the revision before
    // processing and publishing, not by rebuilding every picker per input.
    if(!desired || selectionError || previewFailed() || paused || isBusy() ||
       isUpdatingPickers() || currentPage()!=='process' || value('processSource')!==desired.info.layerID) {
      schedule();return;
    }
    const next=withSettings(desired,settings());
    settingsHint(next.options);
    if(next.key===desired.key) {desired=next;return;}
    for(const name of ['reduction','glow'])
      if(next.options[name].enabled && next.options[name].strength!==desired.options[name].strength) strengthControl=name;
    const radius=dragging && next.options.glow.enabled && next.options.glow.radius!==desired.options.glow.radius;
    const previousRadius=radius?radiusDrag:undefined;
    // Hold a completed patch across radius ticks, never an in-flight write.
    const hold=previousRadius && Date.now()-previousRadius.time<=320 &&
      last?.key!==next.key && displayed?.composition===compositionKey && !$('processOriginal').checked;
    desired=next;failedKey=null;cancel(hold,next);clearPending();
    if(pendingResultKey && !last?.presented) {
      ++compositionVersion;compositionKey=displayed?.composition ?? null;
      pendingResultKey=null;
    }
    if(last?.key===next.key) {
      // Keep live layers through the previous exact value. Switching layers
      // twice mid-gesture can block the frames immediately after the crossing.
      if(dragging && last.presented && (displayed?.quick || quickRunning) && quickPreview(next)) {
        timer=setTimeout(onSettled,settleMs);
        previewHint();
      } else compose();
      return;
    }
    const quick=quickPreview(next);
    if(quick) clearRegion();
    previewHint();
    timer=setTimeout(onSettled,settleMs);
    if(!quick) checkEarlyView(next,previousRadius);
  }
  function schedule(changedTool) {
    settingsHint();
    if(isUpdatingPickers() || paused || isBusy() || currentPage()!=='process') return;
    forgetClosedPreview();
    clearPending();
    try {
      const star=value('processSource'),sky=value('processBackground');
      if(changedTool==='start' || star!==confirmed?.processSource) {
        $('processOriginal').checked=false;
        $('processSelection').checked=false;
      }
      const candidate=star==null?null:selection();
      if(candidate) background();
      if(!candidate || confirmed?.docID!==candidate.doc.id) confirmed=null;
      if(candidate && (confirmed || changedTool==='start')) {
        if(previewSources.has(candidate.doc.id)) throw Error('临时预览不能作为来源，请回到源照片。');
        if(confirmed?.processSource!==star || confirmed.processBackground!==sky)
          confirmed={docID:candidate.doc.id,processSource:star,processBackground:sky,startTabID:host.app.activeDocument?.id};
      }
      const next=confirmed?candidate:null;
      if(next?.key!==desired?.key) {
        desired=next;failedKey=null;cancel(false,next);
        if(!next) {++compositionVersion;compositionKey=null;pendingResultKey=null;}
        if(next?.enabled) status('参数已变化，正在准备全分辨率预览；当前画面仍为原合成或上次结果。');
      }
      else desired=next;
      if(selectionError || changedTool==='retry') failedKey=null;
      selectionError=null;
      previewLocation();
      if(!desired) previewRecovered('选择星点和可选背景，确认后开始预览。');
      if(changedTool!=='glow' || !desired?.options.reduction.enabled || last?.key===desired.key ||
         !quickPreview(desired)) compose();
      updateActions();previewHint();
      if(desired && (desired.enabled && last?.key!==desired.key || !desired.enabled && (meta || last)))
        if(desired.key!==failedKey) timer=setTimeout(onSettled,settleMs);
      if(!desired && (meta || last || previewState || worker)) timer=setTimeout(onSettled,settleMs);
    } catch(e) {invalidateSelection(e);}
  }
  function glowMode() {
    const adaptive=$('process_glow_adaptive').checked;
    if(!adaptive) $('processSelection').checked=false;
    $('processSelectionRow').classList.toggle('collapsed',!adaptive);
    for(const key of ['selection','color','lower','upper','softness'])
      $('rowGlow_'+key).classList.toggle('collapsed',['selection','color'].includes(key)!==adaptive);
  }
  function defaults(saved) {
    for(const [name,,,specs] of tools) {
      const tool=saved?.options[name];
      $(name+'Enabled').checked=!!tool?.enabled;
      for(const [key,,,,,defaultValue] of specs) {
        const value=tool?.[key] ?? defaultValue;
        if(key==='adaptive') $('process_glow_adaptive').checked=!!value;
        else setNumber('process_'+name+'_'+key,value);
      }
    }
    glowMode();
    curvePlot([0,1]);$('processOriginal').checked=false;$('processSplitGlow').checked=!!saved?.splitGlow;$('processSelection').checked=false;
  }
  function reset() {defaults();schedule();}
  function preset(name) {
    defaults();
    $(name+'Enabled').checked=true;
    const amount=name==='reduction'?.25:.6;
    setNumber('process_'+name+'_strength',amount);
    expand(name);schedule();
  }
  function expand(name) {
    // Prime the slider the photographer just revealed on the next exact
    // result. Merely opening a card must not submit another job.
    if(name==='glow' || name==='reduction') strengthControl=name;
    for(const [other,title] of tools) {
      const opened=other===name;
      $(other+'Details').classList.toggle('expanded',opened);
      $(other+'Disclosure').setAttribute('aria-expanded',String(opened));
      $(other+'Disclosure').textContent=title+(opened?' ▴':' ▾');
    }
  }
  for(const name of ['reduction','glow','curve','color','coma']) {
    const [,title,hint,specs]=tools.find(t=>t[0]===name);
    const box=document.createElement('div');box.className='processTool';
    box.innerHTML='<div class="processToolHeader"><input type="checkbox" id="'+name+'Enabled" aria-label="启用'+title+'"><button id="'+name+'Disclosure" aria-expanded="false">'+title+' ▾</button></div><div id="'+name+'Details" class="processToolBody"><div class="hint">'+hint+'</div></div>';
    $('processTools').appendChild(box);
    const body=$(name+'Details');
    const basic=document.createElement('div');
    const advanced=document.createElement('div');advanced.id=name+'Advanced';advanced.className='processAdvanced';
    const toggle=document.createElement('button');toggle.id=name+'AdvancedToggle';toggle.className='processAdvancedToggle';
    toggle.textContent='高级参数 ▾';toggle.setAttribute('aria-expanded','false');
    body.appendChild(basic);body.appendChild(toggle);body.appendChild(advanced);
    const primary={curve:['exposure'],coma:['strength'],reduction:['strength','dim','bright'],
      glow:['selection','strength','radius','color'],color:['saturation']}[name];
    if(name==='curve') {const img=document.createElement('img');img.id='processCurve';advanced.appendChild(img);}
    for(const [key,label,min,max,step,defaultValue] of specs) {
      const id='process_'+name+'_'+key;
      const el=document.createElement('div');el.className='param';
      if(name==='glow') el.id='rowGlow_'+key;
      if(key==='adaptive') {
        el.innerHTML='<label class="processCompare"><input type="checkbox" id="'+id+'">'+label+'</label>';
        advanced.appendChild(el);
        $(id).addEventListener('change',()=>{glowMode();schedule();});
        continue;
      }
      // UXP rounds number inputs to their step on blur. Keep typed precision independent of the thumb.
      const tick=sliderTick[id]=value=>Math.round((value-min)/step);
      el.innerHTML='<div class="row"><label>'+label+'</label><input id="'+id+'" type="text" class="numeric" aria-label="'+label+'" value="'+defaultValue+'"></div><sp-slider id="'+id+'_range" variant="filled" fill-offset="left" show-value="false" aria-label="'+label+'" min="0" max="'+tick(max)+'" step="1" value="'+tick(defaultValue)+'"></sp-slider>';
      (primary.includes(key)?basic:advanced).appendChild(el);
      function commitNumber() {
        const n=readNumber(id,min,max);
        if(n===null) {
          setNumber(id,committed[id]);
          status(label+'范围为 '+min+' 到 '+max+'，已恢复为 '+committed[id]+'。',true);
          return;
        }
        if(n===committed[id])return;
        setNumber(id,n);parameterChanged();
      }
      $(id).addEventListener('change',commitNumber);
      $(id).addEventListener('blur',commitNumber);
      const slider=$(id+'_range');
      function slide() {
        const position=Math.round(Number(slider.value));
        if(!Number.isFinite(position) || position<0 || position>tick(max))return;
        const value=Number((min+position*step).toFixed(6));
        setNumber(id,value,true);parameterChanged(true);
      }
      slider.addEventListener('input',slide);
      slider.addEventListener('change',()=>{
        if(Number(slider.value)!==tick(committed[id]))slide();
        released();
      });
      slider.addEventListener('pointerup',released);
    }
    if(name==='glow') {
      const view=document.createElement('div');view.id='processSelectionRow';
      view.innerHTML='<label class="processCompare"><input id="processSelection" type="checkbox">查看筛选结果</label>';
      basic.appendChild(view);
      $('processSelection').addEventListener('change',()=>{
        if($('processSelection').checked) $('processOriginal').checked=false;
        schedule();
      });
      const split=document.createElement('div');
      split.innerHTML='<label class="processCompare"><input id="processSplitGlow" type="checkbox">辉光单独成层</label><div class="muted">适用于不透明的 16 位 RGB 星点，支持黑底滤色和灰底线性光。</div>';
      advanced.appendChild(split);
    }
    toggle.addEventListener('click',()=>{
      const opened=!advanced.classList.contains('expanded');
      advanced.classList.toggle('expanded',opened);toggle.setAttribute('aria-expanded',String(opened));
      toggle.textContent='高级参数'+(opened?' ▴':' ▾');
    });
    $(name+'Disclosure').addEventListener('click',()=>{
      const opening=!body.classList.contains('expanded');
      expand(opening?name:null);
      if(opening && (name==='glow' || name==='reduction') && desired && desired.options[name].enabled &&
         last?.result.alternateBasis && desired.key===last.key && displayed?.key===desired.key &&
         displayed.composition===compositionKey && !paused && !isBusy() && !selectionError &&
         currentPage()==='process' && desired.doc.activeHistoryState.id===desired.history) {
        warm(desired,last.result);
        previewHint();
      }
    });
    $(name+'Enabled').addEventListener('change',()=>{
      if(name==='glow' && !$('glowEnabled').checked) $('processSelection').checked=false;
      if($(name+'Enabled').checked) expand(name);
      if(name!=='glow') $('processSelection').checked=false;
      schedule(name);
    });
  }
  function forgetClosedPreview() {
    if(!modalBusy) for(const id of previewSources.keys())
      if(!host.app.documents.some(d=>d.id===id))previewSources.delete(id);
    if(!previewState || modalBusy || adoptingJob || host.app.documents.some(d=>d.id===previewState.docID)) return;
    endPreview();
  }
  function endPreview() {
    ++compositionVersion;compositionKey=null;pendingResultKey=null;
    previewState=null;confirmed=null;displayed=null;desired=null;warming=null;quickPending=null;
    selectionError=null;compositionError=null;
    clearPending();cancel();previewLocation();previewHint();updateActions();
    // No slider or page change may follow a closed tab. Release the worker's
    // full frames once its last reader exits, unless a new session needs them.
    const release=()=>{if(!desired && !applyTarget && !worker) clearImages();};
    if(worker) worker.then(release,release);
    else release();
  }
  function changePhoto(saved) {
    // Recall controls only. Jobs, comparison toggles and permission to write
    // always belong to the previous preview, even when layer IDs coincide.
    const old=previewState;
    if(old || desired || confirmed || selectionError || meta || worker) {
      endPreview();
      if(old) native(()=>closeOwned(old)).catch(()=>{});
    }
    defaults(saved);
    settingsHint();previewHint();
  }
  async function closeOwned(state) {
    const doc=host.app.documents.find(d=>d.id===state.docID);
    if(doc) await host.core.executeAsModal(async context=>{
      if(context.isCancelled || (desired && previewState===state) || !host.ownsStarPreview(state,doc)) return;
      const front=host.app.activeDocument;
      await doc.closeWithoutSaving();
      if(front && front.id!==state.docID && front.id!==state.sourceDocID &&
         host.app.activeDocument?.id===state.sourceDocID && host.app.documents.some(d=>d.id===front.id))
        host.app.activeDocument=front;
    },{commandName:'关闭星点加工预览'});
  }
  function previewFailed() {
    return !!(desired && !selectionError && (compositionError || failedKey===desired.key));
  }
  function updateActions(busy=false) {
    const selected=value('processSource')!=null,active=!!confirmed,retry=previewFailed();
    $('processStart').textContent=retry?'重试预览':'开始预览';
    $('processStart').disabled=busy || !selected || !!selectionError;
    $('processStart').classList.toggle('collapsed',active && !retry);
    $('processCompare').classList.toggle('collapsed',!active);
    $('processExecute').classList.toggle('collapsed',!active || retry);
    $('processSelection').disabled=busy || !active || !$('glowEnabled').checked;
    $('processExecute').disabled=busy || !active || !selected || !!selectionError || retry || !!desired?.selectionOnly;
    $('processOriginal').disabled=busy || !active || !selected || !!selectionError || !!desired?.selectionOnly;
    $('processCompareLabel').classList.toggle('unavailable',$('processOriginal').disabled);
    $('processBlend').disabled=busy || value('processBlend')==='linearLight';
    forgetClosedPreview();
  }
  async function clearImages() {
    const input=meta,output=last;
    meta=null;last=null;
    await nativeQueue;
    await remove(output?.result.image);await remove(input?.id,input?.path);
  }
  function starRequest(target) {
    const request={op:'processStars',image:meta.id,settings:target.options,preview:false,scale:1,starEncoding:target.info.starEncoding,resident:true};
    if(target.selectionOnly) request.preview=request.selectionOnly=true;
    if(meta.size===16 && target.info.starEncoding!=='signed' && meta.width*meta.height*meta.components*2<=200*1024*1024)
      request.packed16=true;
    return request;
  }
  function clearRegion(frame=displayed,state=previewState) {
    if(!frame?.region || !state?.basis?.region) return;
    const patch=state.basis.region;
    frame.region=null;
    native(async()=>{
      if(state===previewState && state.basis?.region===patch) await host.hideStarRegion(state);
      if(displayed===frame) previewHint();
    }).catch(()=>{});
  }
  async function process(request,target) {
    const {key}=target,frame=displayed,preview=previewState,version=compositionVersion;
    const current=()=>frame===displayed && preview===previewState && version===compositionVersion &&
      !paused && !selectionError && !isBusy() && currentPage()==='process' && !$('processOriginal').checked &&
      desired?.key===key && target.doc.activeHistoryState.id===target.history;
    if(host.starView && request.packed16 && (request.reductionBasis || request.glowBasis || toneView(target)) &&
       preview?.basis && frame?.sourceKey===target.info.sourceKey && frame.composition===compositionKey &&
       (frame.quick || frame.key) && current()) {
      const box=await host.starView(preview);
      if(paused || selectionError || currentPage()!=='process' || desired?.key!==key) return null;
      if(box && current()) request.previewRegion=box;
    }
    const box=request.previewRegion;
    const same=other=>Array.isArray(other) && other.length===4 && box.every((v,i)=>v===other[i]);
    if(frame?.region && current()) {
      if(!box || !same(frame.region.box)) clearRegion(frame,preview);
      else frame.region.held=false;
    }
    request.waitForPreview=true;
    if(box && radiusDrag?.probing && !adoptingJob) request.deferFull=true;
    const created=await api('/jobs',request);jobID=created.id;
    if(!adoptingJob && (paused || selectionError || currentPage()!=='process' || desired?.key!==key)) cancel(frame?.region?.held);
    else if(request.deferFull && created.deferFull===true) {
      deferredJob=created.id;
      if(!radiusDrag || adoptingJob) finishDrag();
    }
    // Optional display only. Keep polling the full job even when a late
    // region is still in transit or Photoshop is busy.
    let ready=false,attempted=false,checking=false,done=false,earlyPolls=0;
    const canPublish=()=>jobID===created.id && canceling!==created.id && current();
    async function sameView() {
      if(!canPublish()) return false;
      const view=await host.starView(preview);
      if(!canPublish()) return false;
      if(same(view)) return true;
      clearRegion(frame,preview);attempted=true;return false;
    }
    async function refine() {
      if(!await sameView() || !canPublish() || attempted || !ready) return;
      attempted=true;
      const bytes=await api('/jobs/'+created.id+'/region',undefined,true);
      if(!await sameView()) return;
      await native(async()=>{
        if(!canPublish()) return;
        if(await host.showStarRegion(preview,box,new Uint16Array(bytes),canPublish)) {
          frame.region={key,box};
          if(canPublish()) {
            if(radiusDrag) radiusDrag.awaitingFrame=false;
            previewHint();
          }
          else clearRegion(frame,preview);
        } else if(canPublish()) clearRegion(frame,preview);
      });
    }
    try {
      while(true) {
        const wait=created.waitForPreview===true?(box && !ready && !attempted?'?wait=region':'?wait=done'):'';
        const state=await api('/jobs/'+created.id+wait);
        if(state.state==='done') {done=true;return state.result;}
        if(state.state==='canceled') {
          if(adoptingJob) throw new Error('星点加工已取消。');
          return null;
        }
        if(state.state==='error') throw new Error(state.error);
        // Detection depends on the uploaded layer, not the sliders. As soon as
        // that cache is complete, stop the obsolete render and run the latest.
        const scan=state.cataloging?(state.message || '正在识别星点'):null;
        if(!canceling && (catalogSource?.message || null)!==scan) {
          catalogSource=scan?{...target.info,message:scan}:null;
          const next=paused?applyTarget:desired;
          if(!adoptingJob && next?.key!==key) cancel(false,next);
          if(needsCatalog(next)) {report(state.progress);status(scan);}
          else if(next && (paused || next.key!==key)) status('正在按最新参数加工星点…');
          if(!paused || applyTarget) previewHint();
        }
        // A view check on a held patch may overlap the next region notice.
        if(box && state.region && !attempted) {
          ready=same(state.region);
          if(!ready) attempted=true;
        }
        if(box && !checking && (frame.region || (!attempted && ready))) {
          checking=true;
          refine().catch(()=>{attempted=true;}).finally(()=>{checking=false;});
        }
        if(!scan && adoptingJob) report(state.progress);
        else if(!scan && !paused && !selectionError && currentPage()==='process' && desired?.key===key) {report(state.progress);status(state.message || '正在更新全分辨率预览…');}
        // A negotiated wait already slept up to 150 ms in the bridge.
        // Older versions ignore the option and need client-side throttling.
        if(wait) continue;
        const early=box && !attempted && !ready && !paused && canceling!==created.id && earlyPolls++<16;
        await new Promise(resolve=>setTimeout(resolve,early?50:150));
      }
    } finally {
      jobID=null;canceling=null;deferredJob=null;catalogSource=null;
      if(box && (!done || !current()) && !frame.region?.held) clearRegion(frame,preview);
    }
  }
  function startWorker() {
    if(worker || !settled || paused || selectionError || isBusy() || currentPage()!=='process') return;
    settled=false;
    worker=render().catch(e=>{
      failedKey=runningKey;
      if(desired?.key===runningKey) clearRegion();
      if(adoptingJob) throw e;
      if(!selectionError && currentPage()==='process' && desired?.key===runningKey) {
        showPreviewError(e.message || String(e));previewHint();updateActions(isBusy());
      }
    }).finally(()=>{
      worker=null;
      if(settled && (!desired || desired.key!==failedKey)) startWorker();
    });
  }
  async function render() {
    if(desired) {
      forgetClosedPreview();
      if(!desired) return;
      const target=desired;
      runningKey=target.key;
      if(target.doc.activeHistoryState.id!==target.history) {schedule();return;}
      if(!target.enabled) {await clearImages();return;}
      if(last?.key===target.key) return;
      await ensureService();
      if(paused || selectionError || currentPage()!=='process' || desired?.key!==target.key) return;
      if(meta?.sourceKey!==target.info.sourceKey || meta.starEncoding!==target.info.starEncoding) {
        await clearImages();
        if(paused || selectionError || currentPage()!=='process' || desired?.key!==target.key) return;
        status('正在读取完整星点图层…');
        meta=await native(()=>uploadSource(target));
        if(meta===null) return;
        meta.sourceKey=target.info.sourceKey;
      }
      if(paused || selectionError || currentPage()!=='process' || desired?.key!==target.key) return;
      const request=starRequest(target);
      const key=basisKey(target);
      if(key) request[basisMode(target)+'Basis']=true;
      if(key && request.packed16 && target.options.glow.enabled && target.options.reduction.enabled) {
        request.alternateBasis=true;
        if(request.starEncoding==='black') request.jointBasis=true;
      }
      if(request.glowBasis || request.alternateBasis) request.glowCurve=true;
      if(request.starEncoding==='black' && request.packed16 && request.reductionBasis && (target.options.glow.enabled || !usableBasis(target,key)))
        request.basisChanges=true;
      const result=await process(request,target);
      if(!result) return;
      forgetClosedPreview();
      if((!adoptingJob && (paused || currentPage()!=='process')) || selectionError || desired?.key!==target.key) {await remove(result.image);return;}
      if(target.doc.activeHistoryState.id!==target.history) {await remove(result.image);schedule();return;}
      const previous=last;
      last={key:target.key,sourceKey:target.info.sourceKey,encoding:target.info.starEncoding,result,selectionOnly:target.selectionOnly,
        reduction:target.options.reduction.strength};
      await compose();await remove(previous?.result.image);
      if(desired?.key===target.key && !paused && !selectionError) {
        curvePlot(result.curve);
        if(displayed?.key===target.key && displayed.composition===compositionKey) status('全分辨率预览已更新。'+(result.reconstructedStars?' 重建 '+result.reconstructedStars+' 个星点。':''));
      }
      return;
    }
    if(!desired) {
      await clearImages();
      await native(async()=>{
        if(desired || !previewState) return;
        await closeOwned(previewState);
        previewState=null;compositionKey=null;displayed=null;previewHint();
      });
    }
  }
  $('processStart').addEventListener('click',()=>schedule(previewFailed()?'retry':'start'));
  for(const id of ['processSource','processBackground','processBlend']) $(id).addEventListener('change',schedule);
  for(const [button,picker] of [['processUseActive','processSource'],['processBackgroundUseActive','processBackground']])
    $(button).addEventListener('click',()=>{
      try {useActive(picker);schedule();} catch(e) {showPreviewError(e.message);}
    });
  $('processOriginal').addEventListener('change',async()=>{
    if(!desired) {schedule();return;}
    if(!$('processOriginal').checked && last?.key!==desired.key && quickPreview(desired)) return nativeQueue;
    await compose();
    if(!compositionError && desired && host.app.activeDocument?.id===desired.doc.id) await showPreview();
  });
  $('processReset').addEventListener('click',reset);
  $('processNatural').addEventListener('click',()=>preset('reduction'));
  $('processSoft').addEventListener('click',()=>preset('glow'));
  $('processExecute').addEventListener('click',()=>run(async({target,blend,initialBackground,splitGlow})=>{
    if(target.selectionOnly) throw new Error('请先退出「查看筛选结果」，再应用星点加工。');
    function checkedBackground() {
      const backdrop=background();
      if(selection().key!==target.key || backdrop?.layer.id!==initialBackground?.layer.id ||
         backdrop?.key!==initialBackground?.key || value('processBlend')!==blend)
        throw new Error('来源图层或参数已变化，请确认后重新应用。');
      return backdrop;
    }
    checkedBackground();
    if(splitGlow && !editableStars(target.info,blend))
      throw new Error('独立辉光需要 16 位 RGB 黑底滤色或灰底线性光星点，请调整输入或取消「辉光单独成层」。');
    let output,result,temporary=false;
    try {
      if(target.enabled) {
        if(meta?.sourceKey!==target.info.sourceKey || meta.starEncoding!==target.info.starEncoding) {
          await clearImages();
          meta=await native(()=>uploadSource(target,true));
          meta.sourceKey=target.info.sourceKey;
        }
        result=splitGlow?await job({...starRequest(target),splitGlow:true}):
          last?.key===target.key?last.result:await job(starRequest(target));
        temporary=result!==last?.result;
        if(splitGlow && !result.glowImage) throw new Error('后台没有返回独立辉光，请使用配套版本。');
      }
      const backdrop=checkedBackground();
      const family=related(target.doc,target.layer);
      const composition=await native(()=>host.applyStarResult({doc:target.doc,source:target.layer,background:backdrop?.layer,skyState:backdrop?.skyState,
        history:target.history,blend,result,meta,preview:previewState,previous:family.records.map(record=>record.rootID)},api,report));
      output=composition.layer;
      applied.push({docID:target.doc.id,originID:family.origin,layerID:output.id,rootID:composition.root.id,
        sourceID:target.layer.id,skyID:backdrop?.layer.id,copyID:composition.background?.id,
        encoding:target.info.starEncoding,mode:blend,depth:target.doc.bitsPerChannel});
      // Writing a separate output changes source history, but not input pixels.
      const revised=selection();
      // A copied sky with editable adjustments now lives in the visible
      // composite. Later opacity or eye edits happen there, not in its archive.
      const nextSky=backdrop?.skyState?composition.background:null;
      if(confirmed && nextSky) {confirmed.processBackground=nextSky.id;confirmed.restoreSky=null;}
      if(previewState?.originalKey===JSON.stringify([target.doc.id,target.layer.id,target.info.sourceKey])) {
        previewState.originalKey=JSON.stringify([target.doc.id,target.layer.id,revised.info.sourceKey]);
        if(backdrop && previewState.backgroundKey===target.doc.id+':'+backdrop.layer.id+':'+backdrop.key) {
          const sky=nextSky || backdrop.layer;
          previewState.backgroundKey=target.doc.id+':'+sky.id+':'+revised.history+':'+host.skyVisibility(target.doc,sky);
        }
      }
      if(meta) meta.sourceKey=revised.info.sourceKey;
      if(temporary && !splitGlow) {await remove(last?.result.image);last={key:revised.key,sourceKey:revised.info.sourceKey,encoding:target.info.starEncoding,result};temporary=false;}
      else if(last?.key===target.key) {last.key=revised.key;last.sourceKey=revised.info.sourceKey;}
      desired=revised;
      const priorCopies=family.records.filter(r=>r.sourceID===target.layer.id && r.skyID===backdrop?.layer.id);
      refresh(target.doc,backdrop?.layer,composition.background,priorCopies.map(r=>r.copyID));
      status('已创建 '+output.name+(splitGlow?' 和独立辉光层':backdrop?' 的独立合成组':' 星点层')+'。输入图层已保留，可在原文档一次撤销。'+(result?.reconstructedStars?' 重建 '+result.reconstructedStars+' 个星点。':''));
    } finally {
      if(temporary) await remove(result?.image);
    }
  },true));
  reset();updateActions();
  return {updateActions,forgetClosedPreview,previewDocumentID:()=>previewState?.docID,previewSourceID:()=>previewState?.sourceDocID,isModalBusy:()=>modalBusy,
    photoSettings:()=>({options:settings(),splitGlow:$('processSplitGlow').checked}),changePhoto,
    confirmedInputs(id,layers) {
      if(id!==confirmed?.docID) return null;
      const latest=confirmed.restoreSky ?? confirmed.processBackground;
      if(!layers || latest==null) return confirmed;
      // Keep the requested copy through undo/redo until an explicit change.
      // Do not infer relationships from duplicate names or other documents.
      let sky=latest;
      if(!layers.some(l=>l.id===sky)) {
        for(let i=applied.length-1;i>=0;i--) {
          const r=applied[i];
          if(r.docID!==id || r.sourceID!==confirmed.processSource || r.copyID!==sky) continue;
          sky=r.skyID;
          if(layers.some(l=>l.id===sky)) break;
        }
      }
      if(sky!==confirmed.processBackground && layers.some(l=>l.id===sky)) {
        confirmed.processBackground=sky;
        confirmed.restoreSky=sky===latest?null:latest;
      }
      return confirmed;
    },
    cloudApplied(doc,layer) {
      // Carry the edited sky back only to the pair that created this copy.
      if(confirmed && confirmed.docID!==doc.id) return false;
      const stars=value('processSource'),sky=value('processBackground');
      if(!applied.some(r=>r.docID===doc.id && r.copyID===layer.id && r.sourceID===stars && r.skyID===sky))
        return false;
      if(confirmed) {confirmed.processBackground=layer.id;confirmed.restoreSky=null;}
      return true;
    },
    previewSourceFor:id=>previewSources.get(id),
    ownsPreview(tab,doc) {
      return !!tab && previewState?.sourceDocID===doc.id && previewState.docID===tab.id &&
        host.ownsStarPreview(previewState,tab);
    },
    serviceSession(id) {
      if(!id || id===session) return;
      if(session) {
        // A restarted worker has an empty store. Forget its handles, but
        // retain ownership of the Photoshop document for the next render.
        ++compositionVersion;compositionKey=null;pendingResultKey=null;
        warming=null;quickPending=null;failedKey=null;meta=null;last=null;
        if(previewState?.basis) previewState.basis.key=previewState.basis.unlitKey=null;
        clearRegion();
      }
      session=id;
    },
    relationFor(doc,layer) {
      const record=applied.find(item=>item.docID===doc.id && item.layerID===layer.id && item.depth===doc.bitsPerChannel);
      return record?{encoding:record.encoding,mode:record.mode}:null;
    },
    pageChanged(){
      if(currentPage()!=='process') {
        clearPending();++compositionVersion;compositionKey=null;cancel();
        $('processOriginal').checked=false;$('processSelection').checked=false;
      } else schedule();
    },
    sync(next,old){
      if(next?.id!==old?.id || next?.history!==old?.history || next?.sky!==old?.sky) schedule();
      else if(currentPage()==='process' && (next?.title!==old?.title || next?.front!==old?.front)) previewLocation();
    },
    async pause(applyStars=false){
      if(applyStars && previewFailed()) throw Error('当前参数预览失败，请先点「重试预览」。');
      const snapshot=applyStars?{target:selection(),blend:value('processBlend'),initialBackground:background()}:null;
      if(snapshot && (previewSources.has(snapshot.target.doc.id) || confirmed &&
        (confirmed.docID!==snapshot.target.doc.id || confirmed.processSource!==snapshot.target.layer.id ||
        confirmed.processBackground!==(snapshot.initialBackground?.layer.id ?? null))))
        throw Error('当前文档或图层已变化，请重新确认预览来源。');
      if(snapshot) snapshot.splitGlow=snapshot.target.options.glow.enabled && $('processSplitGlow').checked;
      paused=true;clearPending();++compositionVersion;compositionKey=null;
      // The single preview worker may still be awaiting its job ID. Match
      // the exact request by revision and settings, uploads by source alone.
      applyTarget=snapshot?.target;
      if(applyTarget?.enabled && worker && !canceling && runningKey===applyTarget.key && desired?.key===runningKey) {
        adoptingJob=true;finishDrag();clearRegion();status('正在完成本次全分辨率计算…');
      } else cancel(false,applyTarget);
      try {await worker;}
      finally {adoptingJob=false;applyTarget=null;await nativeQueue;}
      return snapshot;
    },
    resume(){paused=false;schedule();}};
}
module.exports={setup};
