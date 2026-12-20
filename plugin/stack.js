const host=require('./host.js');
const fs=require('uxp').storage.localFileSystem;
const $=id=>document.getElementById(id);
const rawExtensions=['arw','cr2','cr3','nef','nrw','raf','orf','rw2','pef','srw','dng','raw'];
const calibrationExtensions=[...rawExtensions,'tif','tiff'];
const extensions=[...calibrationExtensions,'png','jpg','jpeg'];

function photos(entries,folder) {
  const extension=e=>e.name.split('.').pop().toLowerCase();
  const files=entries.filter(e=>e.isFile && extensions.includes(extension(e)));
  const stem=e=>e.name.slice(0,e.name.lastIndexOf('.')).toLowerCase();
  const raw=new Set(folder?files.filter(e=>rawExtensions.includes(extension(e))).map(stem):[]);
  const paths=files.filter(e=>!(/\.jpe?g$/i.test(e.name) && raw.has(stem(e)))).map(e=>e.nativePath);
  const skipped=files.length-paths.length;
  return {paths,note:skipped?'已跳过 '+skipped+' 张与 RAW 同名的 JPEG。':''};
}

function setup({run,api,job,status,onSaved=()=>{},onLayeredOpened=()=>{}}) {
  let selection=null, strokes=[], drawing=null, activeJob=null, quality=null;
  let groundSelection=null,groundView=false;
  let originalPaths=[],failedFile=null,reportResult=null;
  const calibration={dark:[],flat:[],bias:[],darkflat:[]};
  const modes=['mean','median','sigma','maximum','minimum'], formats=['dng','tiff16','tiff32','fits16','fits32'];
  const intents=[['stackMeanIntent',0],['stackRejectIntent',2]], outputs=[['stackRawGoal',0],['stackPluginGoal',2],['stackAstroGoal',4]];
  for(const id of ['stackMode','stackScene','stackTarget','groundMode']) $(id).selectedIndex=0;
  $('stackFormat').selectedIndex=0;
  const target=()=>['sky','ground','both'][$('stackTarget').selectedIndex];
  const adjusting=()=>target()!=='sky' && $('groundAlign').checked;
  const showGround=()=>target()==='ground' || (target()==='both' && adjusting() && groundView);
  function showReference(open) {
    $('stackViewSettings').classList.toggle('expanded',open);
    $('stackViewOptions').setAttribute('aria-expanded',String(open));
    $('stackViewOptions').textContent='基准帧与蒙版 '+(open?'▴':'▾');
    if(!open)drawing=null;
  }
  $('stackViewOptions').addEventListener('click',()=>showReference(!$('stackViewSettings').classList.contains('expanded')));
  function showTarget() {
    const both=target()==='both',terrain=target()==='ground';
    drawing=null;
    $('groundSettings').classList.toggle('expanded',terrain || both);
    $('groundSeparate').classList.toggle('stackHidden',!both);
    $('groundAdjust').classList.toggle('stackHidden',!adjusting());
    $('groundView').classList.toggle('stackHidden',!both);
    $('groundView').textContent=showGround()?'返回天空蒙版':'查看地景范围';
    $('groundStartValue').textContent=$('groundStart').value+'%';
    $('groundHint').textContent=(adjusting()?'只校正小幅偏移。':'固定机位按原位置叠加。')+
      (both?'两组共用校准场。另存 32 位地景并在 PS 隐藏，添加蒙版后显示。':'天空随时间移动，地景结果中的星点可能拖花。');
    $('groundSummary').textContent=groundSelection?groundSelection.paths.length+' 张独立地景 · 基准 '+groundSelection.name:'默认共用天空素材与基准帧。';
    $('stackFiles').textContent=both?'选择天空照片…':'选择照片…';
    $('stackPurposeLabel').textContent=both?'天空堆栈目的':'堆栈目的';
    $('stackAstroGoal').textContent=terrain?'32 位 FITS':'Siril / FITS';
    $('skyScene').classList.toggle('stackHidden',terrain);
    $('skyMaskTools').classList.toggle('stackHidden',showGround());
    $('referenceGroundOptions').classList.toggle('stackHidden',both || terrain);
    if(selection)$('stackReference').src=(both && showGround() && groundSelection || selection).preview;
    if(adjusting() && showGround())showReference(true);
    overlay();modeHint();formatHint();
  }
  $('stackTarget').addEventListener('change',()=>{groundView=adjusting();showTarget();});
  $('groundAlign').addEventListener('change',()=>{groundView=adjusting();showTarget();});
  $('groundView').addEventListener('click',()=>{groundView=!groundView;showTarget();showReference(true);});
  $('groundStart').addEventListener('input',()=>{
    showReference(true);
    $('groundStartValue').textContent=$('groundStart').value+'%';
    if(!showGround()){groundView=true;showTarget();}else overlay();
  });
  async function selectGround(entries,folder=false) {
    if(!folder && !entries?.length)return;
    const {paths,note}=photos(entries,folder);
    if(paths.length<2)throw new Error(note+'请选择至少两张地景照片。');
    const next=await job({op:'stackInspect',paths});
    if(selection && (next.width!==selection.width || next.height!==selection.height))
      throw new Error('天空和地景尺寸不同，请分别堆栈后再调整构图。');
    groundSelection=next;$('stackLinearTiff').checked=false;groundView=adjusting();showTarget();
    status(note+'已选择 '+next.paths.length+' 张独立地景照片。');
  }
  $('groundFiles').addEventListener('click',()=>run(async()=>selectGround(await fs.getFileForOpening({allowMultiple:true,types:extensions}))));
  $('groundFolder').addEventListener('click',()=>run(async()=>{
    const folder=await fs.getFolder();if(folder)await selectGround(await folder.getEntries(),true);
  }));
  $('groundReset').addEventListener('click',()=>{groundSelection=null;showTarget();});
  function updateActions(busy=false) {
    $('stackExecute').disabled=busy || !selection;
    $('stackCancel').disabled=!activeJob || activeJob.canceled && !activeJob.retry;
    $('stackCancel').textContent=activeJob?.retry?'重试取消':'取消';
    $('stackCoverageSave').disabled=busy || !quality;
    const cropReady=quality?.crop && quality.sourceSHA256 && reportResult?.recordSHA256;
    $('stackCoverageView').disabled=busy || !reportResult?.compositionPreview;
    $('stackCropConfirmed').disabled=busy || !cropReady;
    $('stackCropSave').disabled=busy || !cropReady || !$('stackCropConfirmed').checked;
    $('stackExcludeFailed').disabled=busy || !failedFile || !selection || selection.paths.length<3;
    $('stackRestoreFrames').disabled=busy || !selection || originalPaths.length===selection.paths.length;
    $('stackReferenceChoice').disabled=busy || !selection;
    for(const id of ['stackTarget','groundFiles','groundFolder','groundAlign','groundMode','groundStart','groundView','groundReset'])
      $(id).disabled=busy || (!selection && (id==='groundFiles' || id==='groundFolder'));
    for(const id of ['stackFiles','stackFolder','stackMode','stackAdvancedOptions','stackScene','stackFormat','stackSiril','stackLinearTiff','stackReferenceGround',...intents.map(x=>x[0]),...outputs.map(x=>x[0])]) $(id).disabled=busy;
    for(const kind of Object.keys(calibration)) {
      const prefix='stack'+kind[0].toUpperCase()+kind.slice(1);
      for(const action of ['Files','Folder','Clear']) $(prefix+action).disabled=busy || (action==='Clear' && !calibration[kind].length);
    }
  }
  function records(rows) {
    return (rows || []).map(row=>row.file.split(/[\\/]/).pop()+
      ' · '+row.matches+' 匹配 · RMS '+row.rms.toFixed(3)+' 像素').join('\n');
  }
  function clearFailure() {failedFile=null;$('stackFailedHint').textContent='';}
  function clearQuality() {
    quality=null;reportResult=null;
    $('stackCropConfirmed').checked=false;$('stackCropHint').textContent='';$('stackCropSaved').textContent='';
    $('stackQualitySummary').textContent='堆栈完成后查看逐帧配准与覆盖情况；不会自动丢帧或裁剪。';
    $('stackQualityRows').textContent='';$('stackCoverageHint').textContent='';
    $('stackCoveragePreview').removeAttribute('src');updateActions(true);
  }
  function showQuality(result) {
    reportResult=result;
    quality=result.quality || null;
    $('stackQualitySummary').textContent='基准：'+result.reference+(result.resampling==='none'?' · 固定像素，无重采样。':'；基准帧RMS=0只表示自身对齐，不代表最佳质量。');
    $('stackQualityRows').textContent=(result.resampling==='none'?'地景 · '+result.frames+' 帧':records(result.alignment))+
      (result.ground?'\n地景 · '+result.ground.frames+' 帧，重采样 '+result.ground.resampledFrames+' 帧'+
        (result.ground.alignGround?'\n'+records(result.ground.alignment):''):'');
    if(!quality) {
      $('stackCoverageHint').textContent='当前组件没有返回完整覆盖报告；已保存的堆栈不受影响，请更新后台组件。';return;
    }
    $('stackCoverageView').selectedIndex=result.compositionPreview?1:0;
    $('stackCoveragePreview').src=result.compositionPreview || quality.preview;
    const crop=quality.crop;
    $('stackCoverageHint').textContent='几何覆盖 '+quality.minimum+'–'+quality.maximum+' / '+quality.frames+' 帧；全部帧共同覆盖 '+
      (100*quality.fullPixels/quality.totalPixels).toFixed(1)+'%。覆盖图亮度表示覆盖比例，青框为共同覆盖裁剪建议。'+
      (crop?'范围 ['+crop.left+', '+crop.top+') 至 ['+crop.right+', '+crop.bottom+')，'+(crop.right-crop.left)+' × '+(crop.bottom-crop.top)+' 像素；尚未裁剪。':'没有全部帧共同覆盖的矩形，不建议自动裁剪。')+
      ' 此计数在Sigma剔除之前累计，不是信噪比或剔除后的样本数。母版保持完整尺寸。';
    $('stackCropHint').textContent=!crop?'没有全部帧共同覆盖的矩形，不能保存建议裁剪副本。':quality.sourceSHA256 && result.recordSHA256
      ? '检查构图后可另存同格式裁剪副本；逐像素复制，原母版保留。16位母版已有的量化不会恢复。'
      : '此报告缺少母版来源校验，不能直接裁剪；请更新组件后重新堆栈。';
  }
  $('stackCoverageView').addEventListener('change',()=>{
    if(quality)$('stackCoveragePreview').src=$('stackCoverageView').selectedIndex===1?reportResult.compositionPreview || quality.preview:quality.preview;
  });
  $('stackCropConfirmed').addEventListener('change',()=>updateActions());
  $('stackCropSave').addEventListener('click',()=>run(async()=>{
    if(!quality?.crop || !quality.sourceSHA256 || !reportResult?.recordSHA256)throw new Error('请先生成带来源校验的覆盖报告。');
    if(!$('stackCropConfirmed').checked)throw new Error('请先查看并确认裁剪范围。');
    const extension=reportResult.output.split('.').pop().toLowerCase();
    const file=await fs.getFileForSaving('StarStudio_stack_crop.'+extension,{types:[extension]});if(!file)return;
    let result;
    try {
      result=await job({op:'stackCrop',source:reportResult.output,output:file.nativePath,confirmed:true,crop:quality.crop,
        sourceSHA256:quality.sourceSHA256,recordSHA256:reportResult.recordSHA256},started);
    } finally {activeJob=null;updateActions(true);}
    onSaved(file,result.format);$('stackCropConfirmed').checked=false;
    $('stackCropSaved').textContent='已保存 '+result.shape[1]+' × '+result.shape[0]+' 裁剪副本：'+file.nativePath+'。完整母版和原报告保留。';
    status($('stackCropSaved').textContent);
  }));
  $('stackQualityOptions').addEventListener('click',()=>{
    $('stackQualitySettings').classList.toggle('expanded');
    $('stackQualityOptions').textContent='配准与覆盖报告 '+($('stackQualitySettings').classList.contains('expanded')?'▴':'▾');
  });
  $('stackCoverageSave').addEventListener('click',()=>run(async()=>{
    if(!quality)throw new Error('请先完成堆栈并生成覆盖报告。');
    const file=await fs.getFileForSaving('StarStudio_coverage.png',{types:['png']});if(!file)return;
    const bytes=Uint8Array.from(atob(quality.png.split(',')[1]),c=>c.charCodeAt(0));
    await file.write(bytes.buffer,{format:require('uxp').storage.formats.binary});
    status('已导出完整16位覆盖计数图（每个像素为覆盖帧数）：'+file.nativePath+'；照片母版未修改。');
  }));
  function calibrationHint() {
    const count=Object.values(calibration).reduce((n,paths)=>n+paths.length,0);
    $('stackCalibrationOptions').textContent='校准场（'+(count?count+' 张':'可选')+'） '+($('stackCalibrationSettings').classList.contains('expanded')?'▴':'▾');
    const notes=[];
    if(calibration.darkflat.length && !calibration.flat.length) notes.push('平暗场需同时选择平场。');
    if(calibration.flat.length && !calibration.bias.length && !calibration.darkflat.length) notes.push('未选偏置/平暗场：RAW 使用自带黑电平；线性 TIFF 需确认已去黑电平。');
    if(calibration.dark.length) notes.push('暗场不自动缩放，请匹配亮场曝光、ISO/增益和温度。');
    $('stackCalibrationHint').textContent='没有校准场也可继续；未用对应暗场/平场时，热像素、暗电流、暗角或灰尘印迹可能残留。'+(notes.length?' '+notes.join(' '):' 主校准场在处理时合成，不会打开到Photoshop。')+(calibration.dark.length?' 温度由用户核对，不宣称自动匹配。':'');
  }
  $('stackCalibrationOptions').addEventListener('click',()=>{
    $('stackCalibrationSettings').classList.toggle('expanded');calibrationHint();
  });
  for(const kind of Object.keys(calibration)) {
    const prefix='stack'+kind[0].toUpperCase()+kind.slice(1);
    function showSelection() {
      $(prefix+'Summary').textContent=calibration[kind].length?calibration[kind].length+' 张':'未使用';
      $(prefix+'Summary').title=calibration[kind].map(p=>p.split(/[\\/]/).pop()).join('\n');
      calibrationHint();
    }
    function selectCalibration(entries) {
      const paths=entries.filter(e=>e.isFile && calibrationExtensions.includes(e.name.split('.').pop().toLowerCase())).map(e=>e.nativePath);
      if(!paths.length) throw new Error('本层没有校准文件，请选择原始 Bayer RAW 或线性 TIFF。');
      calibration[kind]=paths;$('stackLinearTiff').checked=false;showSelection();
      status('已选择 '+paths.length+' 张校准场；执行堆栈时合成主校准场。');
    }
    $(prefix+'Files').addEventListener('click',()=>run(async()=>{
      const entries=await fs.getFileForOpening({allowMultiple:true,types:calibrationExtensions});
      if(entries?.length) selectCalibration(entries);
    }));
    $(prefix+'Folder').addEventListener('click',()=>run(async()=>{
      const folder=await fs.getFolder();
      if(folder) selectCalibration(await folder.getEntries());
    }));
    $(prefix+'Clear').addEventListener('click',()=>{calibration[kind]=[];showSelection();updateActions();});
  }
  function formatHint() {
    const selected=$('stackFormat').selectedIndex;
    const hidden=target()==='ground' || selected===3;
    $('stackSirilOption').classList.toggle('stackHidden',hidden);
    $('stackSirilLabel').textContent=selected===4?'按 Siril 方向保存（导出与 PS 同向）':'同时保存 Siril 母版（32 位 FITS）';
    for(const [id,index] of outputs){$(id).classList.toggle('selected',selected===index);$(id).setAttribute('aria-pressed',String(selected===index));}
    const hints=[
      '实际输出：32 位线性浮点 DNG（已去马赛克）。保留母版；Camera Raw 打开后的阶段和位深由显影设置决定。',
      '实际输出：16 位 TIFF（高级格式）。会量化并将负值截为 0；超范围高光统一缩放。保留完整校准浮点结果请选 DNG 或 32 位格式。',
      '实际输出：32 位线性浮点 TIFF 母版，保留负值和超范围高光，带线性 ProPhoto RGB ICC。尚未拉伸；继续插件流程时先在「母版准备」创建独立后期副本。',
      '实际输出：16 位 FITS（高级格式），BSCALE/BZERO保留正负范围但仍量化；Siril 1.4.2不能完整读取此缩放，请选32位FITS。PS打开未量化的临时32位TIFF。',
      '实际输出：32 位浮点 FITS 科学母版，保留负值、超范围高光及色彩/校准元数据。仍未拉伸；PS通过临时32位TIFF打开结果，后续编辑另存副本，勿覆盖母版。'
    ];
    $('stackFormatHint').textContent=hints[selected];
  }
  function chooseFormat() {
    $('stackSiril').checked=$('stackFormat').selectedIndex===4;
    formatHint();
  }
  $('stackFormat').addEventListener('change',chooseFormat);
  for(const [id,index] of outputs)$(id).addEventListener('click',()=>{$('stackFormat').selectedIndex=index;chooseFormat();});
  $('stackAdvancedOptions').addEventListener('click',()=>{
    $('stackAdvancedSettings').classList.toggle('expanded');
    $('stackAdvancedOptions').textContent='高级模式与格式 '+($('stackAdvancedSettings').classList.contains('expanded')?'▴':'▾');
  });
  $('stackReferenceGround').addEventListener('change',()=>{
    $('stackReferenceGroundHint').textContent=$('stackReferenceGround').checked
      ? '执行时选择结果文件夹。保留所选主格式，另存32位天空/参考TIFF；PS打开两层，单帧参考地景默认隐藏。显示后用蒙版融合，参考层没有多帧降噪。'
      : '可选保留中间单帧供PS蒙版融合；参考地景没有多帧降噪，也不会自动融合地平线。';
  });
  function cacheHint() {
    const hint=$('stackCache');
    if(!selection){hint.textContent='';return;}
    const caches=id=>[1,2].includes($(id).selectedIndex);
    const groups=[];
    if(caches('stackMode')) groups.push((target()==='ground'?'地景':'天空')+'约 '+selection.cacheGB+' GB');
    if(target()==='both' && caches('groundMode')) groups.push('地景约 '+(groundSelection || selection).cacheGB+' GB');
    hint.textContent=groups.length?'逐帧缓存：'+groups.join('、')+'。'+(groups.length>1?'两组先后使用。':'')+'另需工作空间。'
      :'逐张累积，无需保存全部对齐帧。';
  }
  $('groundMode').addEventListener('change',cacheHint);
  function modeHint() {
    const selected=$('stackMode').selectedIndex;
    for(const [id,index] of intents){$(id).classList.toggle('selected',selected===index);$(id).setAttribute('aria-pressed',String(selected===index));}
    $('stackModeHint').textContent=[
      '实际模式：均值。逐张累积，用于普通降噪，不自动排除偶发亮线。',
      '当前高级模式：中位数。逐像素取中位数，使用磁盘缓存；可改回上方普通降噪。',
      '实际模式：Sigma 裁剪均值。可能同时排除飞机、卫星和想保留的流星；效果依赖帧数与内容，少量素材优先均值，不替你决定拍摄目标或静默丢帧。',
      target()==='ground'?'当前高级模式：逐像素取最大值。':'当前高级模式：最大值。仍先对齐星点，不是星轨合成；可改回上方普通降噪。',
      '当前高级模式：最小值。逐像素取最小值，用于特殊目标；普通降噪优先均值。'
    ][selected];
    cacheHint();
  }
  for(const [id,index] of intents)$(id).addEventListener('click',()=>{$('stackMode').selectedIndex=index;modeHint();});
  function overlay() {
    if(!selection) {$('stackMask').removeAttribute('src');return;}
    const w=selection.width,h=selection.height;
    if(showGround()){
      const y=h*Number($('groundStart').value)/100;
      if(!adjusting())$('stackMask').removeAttribute('src');
      else $('stackMask').src='data:image/svg+xml;base64,'+btoa('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 '+w+' '+h+'" width="1280" height="'+Math.round(1280*h/w)+'"><rect y="'+y+'" width="'+w+'" height="'+(h-y)+'" fill="#00c8dc" opacity=".18"/><path d="M0 '+y+' H'+w+'" stroke="#00e5fb" stroke-width="'+w/400+'"/></svg>');
      return;
    }
    const paths=strokes.map(s=>'<polyline points="'+s.points.map(p=>(p[0]*w).toFixed(1)+','+(p[1]*h).toFixed(1)).join(' ')+'" stroke-width="'+(s.radius*2*Math.max(w,h))+'"/>').join('');
    const dots=strokes.map(s=>s.points.length===1?'<circle cx="'+s.points[0][0]*w+'" cy="'+s.points[0][1]*h+'" r="'+s.radius*Math.max(w,h)+'" fill="#ff574b"/>':'').join('');
    $('stackMask').src='data:image/svg+xml;base64,'+btoa('<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="'+Math.round(1280*h/w)+'" viewBox="0 0 '+w+' '+h+'"><g opacity=".45" stroke="#ff574b" fill="none" stroke-linecap="round" stroke-linejoin="round">'+paths+dots+'</g></svg>');
  }
  async function inspectSelection(paths,reference,reset=false) {
    const next=await job({op:'stackInspect',paths,...(reference?{reference}:{})});
    if(reference && next.paths[next.reference]!==reference)throw new Error('后台未采用指定基准；请更新处理组件后重试，原输入保持不变。');
    const previous=selection?.paths[selection.reference];
    selection=next;
    if(reset){originalPaths=selection.paths.slice();groundSelection=null;$('stackLinearTiff').checked=false;}
    if(reset || previous!==selection.paths[selection.reference]){strokes=[];drawing=null;}
    clearQuality();
    clearFailure();overlay();
    $('stackReference').src=selection.preview;
    $('stackSummary').textContent=selection.paths.length+' 张 · '+selection.width+' × '+selection.height+' · 基准：第 '+(selection.reference+1)+' 张 '+selection.name;
    $('stackNames').textContent=selection.paths.map(p=>p.split(/[\\/]/).pop()).join('  ·  ');
    const menu=$('stackReferenceChoice').querySelector('sp-menu');menu.innerHTML='';
    for(const path of selection.paths){const item=document.createElement('sp-menu-item');item.textContent=path.split(/[\\/]/).pop();menu.appendChild(item);}
    $('stackReferenceChoice').selectedIndex=selection.reference;
    const excluded=originalPaths.filter(path=>!selection.paths.includes(path));
    $('stackExcludedHint').textContent=excluded.length?'已排除 '+excluded.length+' 张：'+excluded.map(p=>p.split(/[\\/]/).pop()).join('、')+'。原文件保留，可撤回。':'';
    showTarget();updateActions();
  }
  async function select(entries,folder=false) {
    const {paths,note}=photos(entries,folder);
    if(paths.length<2) throw new Error(note+'请选择至少两张支持的照片；文件夹只读取当前层级。');
    await inspectSelection(paths,undefined,true);
    status(note+'已读取中间基准帧。'+(Object.values(calibration).some(group=>group.length)?
      '保留了已选校准场，请核对是否适用于这组照片。':'已选模式与格式保留。'));
  }
  $('stackReferenceChoice').addEventListener('change',()=>{
    if(!selection || $('stackReferenceChoice').selectedIndex===selection.reference)return;
    const reference=selection.paths[$('stackReferenceChoice').selectedIndex];
    if(!reference)return;
    return run(async()=>{
      try {await inspectSelection(selection.paths,reference);status('已更换基准，旧画笔已清除。');}
      finally {$('stackReferenceChoice').selectedIndex=selection.reference;}
    });
  });
  $('stackExcludeFailed').addEventListener('click',()=>run(async()=>{
    if(!failedFile || !selection || !selection.paths.includes(failedFile))throw new Error('没有本组可排除的失败帧。');
    if(selection.paths.length<3)throw new Error('至少需要保留两张素材，不能继续排除；可撤回排除或重新选择素材。');
    const paths=selection.paths.filter(path=>path!==failedFile),reference=selection.paths[selection.reference];
    await inspectSelection(paths,paths.includes(reference)?reference:undefined);
    status('已显式排除失败帧；原文件保留。请检查基准和画笔后重新执行堆栈。');
  }));
  $('stackRestoreFrames').addEventListener('click',()=>run(async()=>{
    if(!selection || originalPaths.length===selection.paths.length)return;
    await inspectSelection(originalPaths,selection.paths[selection.reference]);
    status('已撤回全部排除；原始文件组恢复，请重新执行堆栈。');
  }));
  $('stackFiles').addEventListener('click',()=>run(async()=>{
    const entries=await fs.getFileForOpening({allowMultiple:true,types:extensions});
    if(entries?.length) await select(entries);
  }));
  $('stackFolder').addEventListener('click',()=>run(async()=>{
    const folder=await fs.getFolder();
    if(folder) await select(await folder.getEntries(),true);
  }));
  $('stackMode').addEventListener('change',modeHint);
  $('stackClearMask').addEventListener('click',()=>{strokes=[];drawing=null;overlay();});
  function position(event) {
    const rect=$('stackMask').getBoundingClientRect(), scale=Math.min(rect.width/selection.width,rect.height/selection.height);
    const width=selection.width*scale,height=selection.height*scale;
    return [(event.clientX-rect.left-(rect.width-width)/2)/width,(event.clientY-rect.top-(rect.height-height)/2)/height];
  }
  $('stackMask').addEventListener('mousedown',event=>{
    if(!selection || showGround() || !$('stackPaint').checked || activeJob) return;
    const p=position(event);
    if(p.some(v=>v<0 || v>1)) return;
    const rect=$('stackMask').getBoundingClientRect();
    const scale=Math.min(rect.width/selection.width,rect.height/selection.height);
    drawing={radius:Number($('stackBrush').value)/2/(scale*Math.max(selection.width,selection.height)),points:[p]};
    strokes.push(drawing);overlay();event.preventDefault();
  });
  $('stackMask').addEventListener('mousemove',event=>{
    if(!drawing) return;
    const p=position(event).map(v=>Math.min(1,Math.max(0,v))),last=drawing.points[drawing.points.length-1];
    if(Math.hypot(p[0]-last[0],p[1]-last[1])<.002) return;
    drawing.points.push(p);overlay();
  });
  document.addEventListener('mouseup',()=>{drawing=null;});
  $('stackMask').addEventListener('mouseleave',()=>{drawing=null;});
  function started(id) {activeJob={id,canceled:false};updateActions(true);}
  $('stackCancel').addEventListener('click',async()=>{
    const task=activeJob;
    if(!task || task.canceled && !task.retry)return;
    task.canceled=true;task.retry=false;updateActions(true);
    status('正在取消，完成当前读写后停止…');
    try {await api('/jobs/'+task.id,undefined,false,'DELETE');}
    catch(e) {
      if(task!==activeJob)return;
      task.retry=true;updateActions(true);
      status('未能通知后台，请重试取消。'+e.message,true);
    }
  });
  $('stackExecute').addEventListener('click',()=>run(async()=>{
    if(!selection) throw new Error('请先选择照片。');
    if(calibration.darkflat.length && !calibration.flat.length) throw new Error('平暗场用于校准平场；请选择平场或清除平暗场。');
    const format=formats[$('stackFormat').selectedIndex],extension=format==='dng'?'dng':format.startsWith('fits')?'fit':'tif';
    const both=target()==='both',terrain=target()==='ground';
    const groups=Object.values(calibration);
    if(groups.some(group=>group.length)) {
      const inputs=[selection.paths,...groups];
      if(both && groundSelection) inputs.push(groundSelection.paths);
      if(!$('stackLinearTiff').checked && inputs.some(group=>group.some(path=>/\.tiff?$/i.test(path)))) {
        $('stackCalibrationSettings').classList.toggle('expanded',true);calibrationHint();
        throw Error('使用校准场前，请核实本组 TIFF 已线性显影并去除黑电平，再勾选确认。');
      }
    }
    const layered=both || (!terrain && $('stackReferenceGround').checked);
    const siril=!terrain && format!=='fits16' && $('stackSiril').checked;
    const alignment=adjusting()?{alignGround:true,groundStart:Number($('groundStart').value)/100}:{};
    const fields=both?{target:'both',ground:{mode:modes[$('groundMode').selectedIndex],
      ...(groundSelection?{paths:groundSelection.paths}:{}),...alignment}}
      :terrain?{target:'ground',...alignment}:layered?{referenceGround:true}:{};
    let folder,file,opening,reference,result,canceled;
    try {
    if(layered) {
      status('选择结果文件夹，将创建独立子目录并保留主文件及32位分层素材。');
      const parent=await fs.getFolder();if(!parent)return;
      folder=await parent.createFolder('StarStudio_stack_'+Date.now());
      file=await folder.createFile('StarStudio_stack.'+extension,{overwrite:false});
      opening=format==='tiff32'?file:await folder.createFile('StarStudio_sky_PS.tif',{overwrite:false});
      reference=await folder.createFile(both?'StarStudio_ground_PS.tif':'StarStudio_reference_ground.tif',{overwrite:false});
    } else {
      file=await fs.getFileForSaving((terrain?'StarStudio_ground.':'StarStudio_stack.')+extension,{types:[extension]});
      if(!file)return;opening=file;
    }
    if(format.startsWith('fits') && !layered) {
      const temporary=await fs.getTemporaryFolder();
      opening=await temporary.createFile('StarStudio_stack_'+Date.now()+'.tif',{overwrite:false});
    }
      clearQuality();
      clearFailure();
      result=await job({op:'stack',paths:selection.paths,reference:selection.paths[selection.reference],mode:modes[$('stackMode').selectedIndex],qualityReport:true,
        landscape:!terrain && $('stackScene').selectedIndex===1,mask:terrain?[]:strokes,format,output:file.nativePath,
        ...(siril?{siril:true}:{}),
        calibration:{...calibration,linearTiff:$('stackLinearTiff').checked},
        photoshopOutput:opening.nativePath,...fields},started);
      // The worker may have saved the result just before the final poll.
      canceled=activeJob?.canceled;
    } catch(error) {
      if(error.failedFile && selection.paths.includes(error.failedFile)) {
        failedFile=error.failedFile;
        showReference(true);
        $('stackFailedHint').textContent='失败：'+failedFile.split(/[\\/]/).pop()+'。未自动丢帧；可更换基准或显式排除后重试。'+(selection.paths.length<3?' 当前仅剩两张，不能继续排除。':'');
        $('stackQualitySummary').textContent='本次堆栈未完成。以下仅是失败前已完成的配准记录，不是堆栈结果。';
        $('stackQualityRows').textContent=records(error.alignment);
      }
      if(folder) {
        let retained=true;
        try {if(!(await folder.getEntries()).length){await folder.delete();retained=false;}}catch(e){console.error(e);}
        if(retained)throw new Error(error.message+'；请检查已保留的本次目录：'+folder.nativePath);
      }
      throw error;
    } finally {activeJob=null;updateActions(true);}
    showQuality(result);
    if(siril && result.siril?.rowOrder!=='BOTTOM-UP')throw new Error('未能确认 Siril 母版，请检查保存目录和后台版本。');
    const sirilNote=siril?'Siril 母版：'+result.siril.file+'（已匹配 PS 方向）。\n':'';
    if(terrain && result.target!=='ground')throw new Error('后台没有确认地景堆栈，请确认后台版本与面板一致。');
    if(layered && (!result.layers || result.layers.depth!==32 || (both?
      result.target!=='both' || result.layers.referenceFrames!==(groundSelection || selection).paths.length || result.ground?.frames!==result.layers.referenceFrames
      :result.layers.referenceResampled!==false)))
      throw new Error('主文件可能已保存于 '+folder.nativePath+'；分层输出记录不完整，请重新打开面板并确认使用新版后台组件。');
    onSaved(layered?opening:file,layered?'tiff32':format);
    if(canceled) {
      status(sirilNote+'取消时堆栈已保存，未在 Photoshop 中打开：'+(layered?folder:file).nativePath);
      return;
    }
    status('堆栈已保存，正在 Photoshop 中打开…');
    if(layered) {
      let opened;
      try {opened=await host.openStackLayers(opening,reference,result);}
      catch(error){throw new Error('堆栈与分层素材已保存于 '+folder.nativePath+'；PS分层打开未完成：'+error.message);}
      try {onLayeredOpened(opened.doc);}
      catch(error){throw new Error('分层文档已创建，面板状态更新未完成；文件保留于 '+folder.nativePath+'：'+error.message);}
      const layers=both?'天空 '+result.frames+' 帧，隐藏的地景 '+result.ground.frames+' 帧。显示地景并添加蒙版融合。'
        :'PS已打开天空与隐藏的单帧参考地景。显示参考层并添加蒙版融合；参考层没有多帧降噪。';
      const warnings=[...new Set([...(result.calibration?.warnings || []),...(result.ground?.calibration?.warnings || [])])];
      status(sirilNote+'已保存 '+result.frames+' 帧堆栈与32位分层素材：'+folder.nativePath+'。\n'+layers+'请另存PSD以保留图层。'+(opened.cleanupWarning?'\n'+opened.cleanupWarning:'')+(warnings.length?'\n校准提示：'+warnings.join('\n'):''));
      return;
    }
    await host.core.executeAsModal(async()=>{
      const response=await require('photoshop').action.batchPlay([{_obj:'open',null:{_path:fs.createSessionToken(opening),_kind:'local'},_options:{dialogOptions:'dontDisplay'}}],{});
      if(response[0]?._obj==='error') throw new Error('堆栈已保存，但 Photoshop 打开失败：'+response[0].message);
    },{commandName:'打开 Star Studio 堆栈结果'});
    status(sirilNote+'已保存并打开 '+result.frames+' 帧堆栈 · '+result.seconds+' 秒。'+(format.startsWith('fits')?'\nFITS 已保存；Photoshop 通过临时 32 位 TIFF 打开完整浮点结果，后续编辑请另存 PSD/TIFF。':'')+(result.encoding.scale!==1?'\n16 位输出缩放比例：'+result.encoding.scale.toFixed(5)+'；见同名 JSON 记录。':'')+(result.encoding.clipped?'\n16 位 TIFF 将 '+result.encoding.clipped+' 个负通道值截为 0；保留完整浮点数据请使用 DNG 或 32 位格式。':'')+(result.calibration?.warnings?.length?'\n校准提示：'+result.calibration.warnings.join('\n'):'')+(result.encoding.quantizationStep?'\n16 位 FITS 量化步长：'+result.encoding.quantizationStep.toExponential(4)+'。':''));
  }));
  calibrationHint();showTarget();updateActions();
  return {updateActions};
}
module.exports={setup};
