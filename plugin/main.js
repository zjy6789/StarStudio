const host = require('./host.js');
const config = require('./bridge.json');
if (config.url !== 'http://127.0.0.1:8765') throw new Error('服务地址必须为本机 127.0.0.1:8765。');
const $ = id => document.getElementById(id);
let docID = null, layerList = [], busy = false, updatingPickers=false;
let currentPage='stack', serviceReady=false, documentSnapshot=null, panelVisible=true;
let settingsFile=null, settingsWrite=Promise.resolve();
let regularDecomposition=null;
let modelInfo=null, acceptedLicenses=[];
let extraction=null;
let stackUI=null, processUI=null, prepareUI=null, backgroundUI=null, stretchUI=null, maskUI=null, colorUI=null, denoiseUI=null, residualUI=null;
const pickerValues = {};
let skyTrail=[];
let blendSourceKey=null;
const photoStages=new Map();
let detailUI=null,frameUI=null;
const stages=['unknown','developed','linear'];
const unknownStage='请先在「照片阶段」确认输入。DNG 经 Camera Raw 打开到 Photoshop，通常选「已显影照片」。';
const linearStage='当前是线性堆栈母版。请保留母版，在副本上完成显影，再选「已显影照片」。';
const layerPairs=new Map();
let suggestedPair=null;
const photoChoices=new Map();
let photoFormat=null;

function separationPair(doc,starID) {
  const pairs=layerPairs.get(doc.id) || [];
  const pair=starID==null?pairs[pairs.length-1]:pairs.find(p=>p.starID===starID);
  if(!pair || pair.format!==formatOf(doc)) return null;
  const items=host.layers(doc);
  // Losing the background invalidates pre-fill, not the surviving star encoding.
  return items.some(l=>l.id===pair.starID)&&(starID!=null || items.some(l=>l.id===pair.backgroundID))?pair:null;
}
function pairBlend(pair) {
  return pair.encoding==='gray'?'linearLight':pair.mode==='add'?'linearDodge':'screen';
}
function starRelation(doc,layer) {
  const index=$('processRelation').selectedIndex;
  if(index===1 && doc.bitsPerChannel===host.constants.BitsPerChannelType.THIRTYTWO)
    throw new Error('32 位不提供滤色混合；请使用实际以相加方式分离的星点，保留原文档位深。');
  if(index===3 && doc.bitsPerChannel===host.constants.BitsPerChannelType.THIRTYTWO)
    throw new Error('灰底修正仅用于 8/16 位；32 位请选择浮点相加关系。');
  if(index>0) return {encoding:index===3?'gray':doc.bitsPerChannel===host.constants.BitsPerChannelType.THIRTYTWO?'signed':'black',mode:index===1?'screen':index===3?'linearLight':'linearDodge',known:true};
  const pair=layer?separationPair(doc,layer.id):null;
  if(pair) return {encoding:pair.encoding,mode:pairBlend(pair),known:true};
  const processed=layer?processUI?.relationFor?.(doc,layer):null;
  if(processed) return {...processed,known:true};
  const encoding=host.starEncoding(doc,layer);
  return {encoding,mode:encoding==='gray'?'linearLight':doc.bitsPerChannel===host.constants.BitsPerChannelType.THIRTYTWO?'linearDodge':'screen',known:false};
}
function suggestPair(doc) {
  if(processUI?.previewDocumentID()!=null) return;
  const pair=separationPair(doc);
  if(!pair) return;
  const star=value('processSource'),sky=value('processBackground');
  // A second extraction may replace an untouched suggestion, never a
  // confirmed preview or a choice the photographer has already adjusted.
  if(star!=null || sky!=null) {
    if(suggestedPair?.docID!==doc.id || suggestedPair===pair || suggestedPair.starID!==star ||
       suggestedPair.backgroundID!==sky || $('processRelation').selectedIndex!==0 ||
       value('processBlend')!==pairBlend(suggestedPair)) return;
  }
  updatingPickers=true;
  try {
    for(const [id,layerID] of [['processSource',pair.starID],['processBackground',pair.backgroundID]])
      $(id).selectedIndex=pickerValues[id].findIndex(item=>item.value===layerID);
    $('processRelation').selectedIndex=0;
    suggestedPair=pair;
  } finally {updatingPickers=false;}
}

function inputState() {
  const doc=host.app.documents.find(d=>d.id===docID);
  $('startCurrent').disabled=busy || !doc;
  $('photoStage').disabled=busy || !doc;
  const stage=Math.max(0,stages.indexOf(photoStages.get(docID) || 'unknown'));
  $('photoStage').selectedIndex=stage;
  $('stageHint').textContent=[unknownStage,'分离后保留原图层。',linearStage][stage];
  $('inputHint').textContent=doc
    ? '来源：'+doc.title+'。'+(isPreview(host.app.activeDocument?.id)?'当前查看临时预览，来源仍为这张文档。':'去星前请确认照片阶段；已有星点可在加工页手动选择。')
    : '尚未打开照片。可先在 Photoshop 打开已显影照片，或从多张原片堆栈开始。';
  $('sceneHint').textContent=$('photoScene').selectedIndex===1
    ? '保留线性母版；去星前先在副本完成显影。已有星点和无星背景可直接手动带入加工。'
    : '天空对齐不保护地景清晰度；地景精修仍可使用 Photoshop 蒙版。';
}
function modelState(error='') {
  let message;
  if(!modelExecutable())message='StarNet 未配置；仍可堆栈和加工已有星点层。';
  else if(error)message=(error.startsWith('找不到 StarNet')?'StarNet 缺少程序：':'StarNet 无法就绪：')+error+'。请完整解压官方 CLI 并重新选择程序；其他工具仍可使用。';
  else if(!modelInfo)message='StarNet 尚未检查；选择程序后自动检查。';
  else if(!modelInfo.installation)message='后台未提供模型文件检查；请更新处理组件后重开面板。堆栈等功能仍可使用。';
  else if(!modelInfo.installation.modelPath)message='StarNet 缺少模型文件：'+(modelInfo.modern?'StarNet2_weights.onnx':'starnet2_weights.pb')+'。请完整解压官方包，不要仅复制EXE。';
  else if(!modelInfo.installation.ready)message='StarNet 缺少许可文件 LICENSE.txt；请保留原发行包许可，完整解压后重新检查。';
  else if(modelInfo.modern&&!acceptedLicenses.includes(modelInfo.license_sha256))message='StarNet 程序/模型文件已找到，许可待确认。展开模型设置，查看并同意许可。';
  else message='StarNet 程序/模型文件检查就绪'+(modelInfo.modern?'，许可已接受':'（CPU兼容版）')+'；运行库及GPU/CPU以实际推理反馈为准。';
  $('modelState').textContent=message;
}
async function checkModel() {
  const executable=modelExecutable();modelInfo=null;modelState();
  if(!executable) return;
  try {
    const info=await api('/starnet-info',{executable});
    if(modelExecutable()!==executable) return;
    modelInfo=info;modelState();
  } catch(e) {if(modelExecutable()===executable) modelState(e.message);}
}
async function findModel(automatic=false) {
  const before=modelExecutable();
  const candidate=await api('/starnet-discover',{current:before});
  if(modelExecutable()!==before)return;
  if(!candidate.executable) {
    if(!automatic)status('已知位置没有通过模型/许可文件检查的候选；可完整解压官方CLI后手动选择程序。');
    return;
  }
  if(candidate.installation?.ready!==true)throw new Error('后台未返回已通过文件检查的候选；未修改当前路径。');
  $('executable').value=candidate.executable;
  modelInfo=null;$('modelLicense').classList.remove('expanded');
  await checkModel();if(settingsFile)await saveModelSettings();
  if(!automatic)status((candidate.preserved?'已保留当前程序路径':'已填写通过文件检查的候选路径')+'；不代表已验证推理或GPU。新版许可仍需明确确认。');
}

function status(message, error=false) { $('status').textContent=message; $('status').className=error?'error':''; }
function report(x) { $('progress').value=x; }
function serviceConflict(reason) {
  return Object.assign(new Error(reason+'。请关闭旧面板，等后台空闲退出（约两分钟）后重开配套面板。'),{conflict:true});
}
async function api(path, body, binary=false, method='GET') {
  const options = {method,headers:{'X-Star-Token':config.token}};
  if (body!==undefined) {
    options.method='POST';
    options.headers['Content-Type']=body instanceof ArrayBuffer?'application/octet-stream':'application/json';
    options.body=body instanceof ArrayBuffer?body:JSON.stringify(body);
  }
  const r = await fetch(config.url+path, options);
  if(path==='/health' && r.status===403) throw serviceConflict('后台认证失败，可能仍在运行另一个安装目录的组件');
  if (!r.ok) { let e; try { e=await r.json(); } catch(_) { e={error:'HTTP '+r.status}; } throw new Error(e.error); }
  return binary?r.arrayBuffer():r.json();
}
function choose(id, values, selected) {
  const index=Math.max(0, values.findIndex(v=>v.value===selected));
  if(JSON.stringify(pickerValues[id])===JSON.stringify(values) && $(id).selectedIndex===index) return;
  updatingPickers=true;
  try {
  pickerValues[id]=values;
  const menu=$(id).querySelector('sp-menu');
  menu.innerHTML='';
  for (const value of values) {
    const item=document.createElement('sp-menu-item');
    item.textContent=value.label;
    if(value.path) item.title=value.path;
    menu.appendChild(item);
  }
  $(id).selectedIndex=index;
  } finally { updatingPickers=false; }
}
function value(id) { const values=pickerValues[id]; return values?values[$(id).selectedIndex]?.value:$(id).selectedIndex; }
function selectedLayer(id) {
  const doc=workingDocument();
  if(['processSource','processBackground','backgroundSource'].includes(id)) {
    if(doc.id!==docID) throw Error('当前文档已切换，请核对图层后再操作。');
    if(formatOf(doc)!==photoFormat) throw Error('照片格式已变化，请重新选择图层。');
  }
  if (doc.id!==docID) refresh();
  const layer=host.layers(doc).find(x=>x.id===value(id));
  if(!layer && id==='processBackground' && value(id)!=null)
    throw Error('原背景图层已失效，请重新选择背景或明确选择「不使用背景图层」。');
  if (!layer) throw new Error('请选择一个像素图层或智能对象。');
  return {doc, layer:layer.layer};
}
function previewSource(id) {
  if(id==null) return;
  const starSource=processUI?.previewSourceFor?.(id);
  if(starSource!=null) return starSource;
  for(const ui of [frameUI,processUI,detailUI,backgroundUI,stretchUI,colorUI,denoiseUI])
    if(ui?.previewDocumentID()===id) return ui.previewSourceID();
  return residualUI?.previewSourceID(id);
}
function isPreview(id) { return previewSource(id)!=null || !!detailUI?.isDetachedPreview?.(id); }
function sourceDocument() {
  const active=host.app.activeDocument;
  if(active && detailUI?.isDetachedPreview?.(active.id)) return null;
  const source=processUI?.isModalBusy()?docID:previewSource(active?.id);
  // A panel reload can leave behind an unsaved tab from a previous session.
  // A recognizable name can block unsafe input, never establish ownership.
  if(source==null && active && /^星点加工预览(?:$| · )/.test(active.title) && !active.path &&
     active.layers.some(l=>['原星点预览','星点预览','背景预览'].includes(l.name))) return null;
  if(source==null && active && /^云气增强预览 · /.test(active.title) && !active.path &&
     active.layers.some(l=>['原无星底图','已有云气增强','作用范围'].includes(l.name))) return null;
  return source==null?active:host.app.documents.find(d=>d.id===source);
}
function workingDocument() {
  const doc=sourceDocument();
  if(!doc) throw new Error('请打开源照片。');
  return host.documentInfo(doc);
}
function changePhoto(doc) {
  if(docID!=null && host.app.documents.some(d=>d.id===docID)) {
    photoChoices.set(docID,{format:photoFormat,processSource:value('processSource'),processBackground:value('processBackground'),
      backgroundSource:value('backgroundSource'),relation:$('processRelation').selectedIndex,blend:value('processBlend'),
      skyTrail,suggestedPair,stars:processUI?.photoSettings(),detail:detailUI?.photoSettings()});
  }
  const saved=photoChoices.get(doc?.id);
  photoChoices.delete(doc?.id);
  const choices=saved && saved.format===formatOf(doc)?saved:null;
  skyTrail=choices?.skyTrail || [];
  suggestedPair=choices?.suggestedPair || null;
  if(docID!=null || saved) processUI?.changePhoto(choices?.stars);
  detailUI?.changePhoto(doc?.id,choices?.detail);
  return choices;
}
function formatOf(doc) {return [doc.width,doc.height,doc.bitsPerChannel,doc.mode].join(':');}
function visibleSky(id) {
  const item=layerList.find(l=>l.id===id);
  if(!item || item.archived || item.layer.isClippingMask) return false;
  for(let layer=item.layer;layer;layer=layer.parent)
    if(layer.visible===false || layer.opacity===0) return false;
  return true;
}
function skyAfterHistory(selected,oldLayers) {
  // Undo removes the copy. Redo brings it back. Follow only the actual IDs
  // selected by the panel, never names or changes in visibility alone.
  const index=skyTrail.indexOf(selected);
  if(index<0) {skyTrail=[];return selected;}
  const restored=oldLayers?skyTrail.slice(index+1).some(key=>!oldLayers.some(l=>l.id===key) && layerList.some(l=>l.id===key)):!visibleSky(selected);
  if(!restored && layerList.some(l=>l.id===selected)) return selected;
  for(let i=skyTrail.length-1;i>=0;i--) if(visibleSky(skyTrail[i])) return skyTrail[i];
  return null;
}
function layerOptions(items) {
  // A narrow UXP picker truncates the end of a nested path. Keep its full
  // text for inspection, but lead with the actual source in the closed field.
  const seen=new Map();
  const options=items.map(({name:path,id,label=path})=>{
    seen.set(label,(seen.get(label)||0)+1);
    return {label,value:id,path};
  });
  for(const item of options) if(seen.get(item.label)>1) item.label='#'+item.value+' '+item.label;
  return options;
}
function refresh(followActive=false) {
  const doc=workingDocument();
  const previous=doc.id===docID && formatOf(doc)===photoFormat;
  const saved=previous?null:changePhoto(doc);
  const oldLayers=previous?layerList:null;
  layerList=host.layers(doc); docID=doc.id;
  photoFormat=formatOf(doc);
  const options=layerOptions(layerList);
  const inputs=processUI?.confirmedInputs?.(doc.id,layerList);
  for (const id of ['source','processSource','processBackground','backgroundSource','residualOriginal','residualModel']) {
    let old=inputs && (id==='processSource' || id==='processBackground')?inputs[id]:previous?value(id):saved?.[id];
    if(id==='backgroundSource' && skyTrail.length) old=skyAfterHistory(old,oldLayers);
    if(id==='backgroundSource' && saved && !visibleSky(old)) old=null;
    if(id==='source') {
      const active=doc.activeLayers[0]?.id;
      choose(id,options,followActive?active:options.some(x=>x.value===old)?old:active);
    } else if(id==='processBackground' && inputs && old!=null && !options.some(x=>x.value===old)) {
      // A deleted background must not turn a confirmed composite into a stars-only apply.
      choose(id,[{label:'不使用背景图层',value:null},...options,{label:'原背景图层已失效',value:old}],old);
    } else choose(id,[{label:id==='processBackground'?'不使用背景图层':id==='backgroundSource'?'选择照片或背景图层':id==='residualOriginal'?'选择分离前原图':id==='residualModel'?'未提供模型参考':'选择星点图层',value:null},...options],options.some(x=>x.value===old)?old:null);
  }
  if(currentPage==='process' && !previous) suggestPair(doc);
  refreshBlendModes(doc,false,saved);
  frameUI?.updateLayers(doc);
  $('documentName').textContent=doc.title+' · '+doc.width+' × '+doc.height;
  inputState();
  return saved;
}
function photoHint(saved) {
  if(currentPage==='process') {
    if(value('processSource')==null) return '请选择星点和可选背景。';
    if(saved?.processBackground!=null && value('processBackground')==null)
      return '原背景图层已失效，请重新选择或确认只加工星点。';
    return (saved?.processSource===value('processSource')?'已恢复此图的星点设置。':'')+'确认图层后点击「开始预览」。';
  }
  if(currentPage==='background') {
    if(saved?.backgroundSource!=null && value('backgroundSource')==null) return '请重新选择可见的无星底图。';
    if(saved && value('backgroundSource')!=null) return '已恢复此图的云气设置，请核对底图和选区。';
    return '选择可见的无星底图，预览后再应用。';
  }
  return '选择图层后即可处理。';
}
function refreshAfterStars(doc,sky,copy,priorCopies=[]) {
  const selected=value('backgroundSource');
  const tracked=doc.id===docID && skyTrail.includes(selected) && layerList.find(l=>l.id===selected)?.archived===false;
  refresh();
  // A different backdrop can retire the entire previous composition. Only
  // follow an automatic choice that entered an archive during this apply.
  const retired=tracked && layerList.find(l=>l.id===selected)?.archived;
  if(copy && docID===doc.id && (selected==null || selected===sky.id || priorCopies.includes(selected) || retired)) {
    const index=skyTrail.indexOf(selected);
    skyTrail=index<0?[sky.id,copy.id]:[...skyTrail.slice(0,index+1),copy.id];
    choose('backgroundSource',pickerValues.backgroundSource,copy.id);
  }
}
function refreshBlendModes(doc,restore=false,saved=null) {
  const source=host.layers(doc).find(x=>x.id===value('processSource'))?.layer;
  const key=doc.id+':'+(source?.id || '');
  const recall=saved && source && saved.processSource===source.id;
  if(recall) $('processRelation').selectedIndex=saved.relation;
  else if(key!==blendSourceKey) $('processRelation').selectedIndex=0;
  const relation=starRelation(doc,source),encoding=relation.encoding;
  const labels={normal:'正常',lighten:'变亮',screen:'滤色',colorDodge:'颜色减淡',linearDodge:'线性减淡（添加）',lighterColor:'浅色',linearLight:'线性光（灰底修正星点）'};
  const modes=encoding==='gray'?['linearLight']:host.starBlendModes(doc).filter(mode=>mode!=='linearLight');
  let selected=value('processBlend');
  if(recall) selected=saved.blend;
  else if(restore || key!==blendSourceKey) selected=relation.known?relation.mode:source?.blendMode===host.constants.BlendMode.LINEARDODGE?'linearDodge':relation.mode;
  blendSourceKey=key;
  choose('processBlend',modes.map(mode=>({label:labels[mode],value:mode})),modes.includes(selected)?selected:modes.includes('screen')?'screen':encoding==='gray'?'linearLight':'linearDodge');
  const current=value('processBlend');
  $('processBlendHint').textContent=!source
    ? '请选择星点图层；匹配混合依据本会话记录或手动确认的分离关系。'
    : !relation.known?'当前混合：'+labels[current]+'；分离关系未知，请在高级选项中手动确认。'
    : current===relation.mode?'与分离关系匹配：'+labels[current]+'。'
    : '当前自定义混合：'+labels[current]+'；关系匹配模式：'+labels[relation.mode]+'。可恢复匹配混合。';
  $('processBlend').disabled=busy || encoding==='gray';
  $('processEncodingHint').textContent=encoding==='gray'
    ? '灰底修正星点使用线性光。加工只调整正星点，负差值保留；请保留来源图层的线性光模式。'
    : encoding==='signed'?'32 位浮点保留负差值；修正星点建议使用线性减淡（添加）。':'';
  $('processPairHint').textContent=source?(relation.known?'已确认分离关系。':'外来星点请在这里确认分离关系。'):'可以只选星点，也可配合无星背景。';
}
function snapshot() {
  const source=sourceDocument();
  if(!source) return null;
  const doc=host.documentInfo(source);
  const items=host.layers(doc),id=currentPage==='process' && docID===doc.id?value('processBackground'):null;
  const sky=id==null?null:items.find(x=>x.id===id)?.layer;
  const trackFront=currentPage==='process' || (currentPage==='background' && detailUI?.previewDocumentID()!=null);
  return {id:doc.id, title:doc.title, front:trackFront?host.app.activeDocument?.id:null, history:doc.activeHistoryState.id,
    layers:JSON.stringify(items.map(x=>[x.id,x.name])),sky:sky?host.skyVisibility(doc,sky):null,
    active:doc.activeLayers.map(x=>x.id).join(','),format:formatOf(doc)};
}
function updateActions() {
  inputState();
  const doc=host.app.documents.find(d=>d.id===docID);
  $('restoreMatchedBlend').disabled=busy || value('processSource')==null;
  $('extract').disabled=extraction?extraction.canceled:busy || !layerList.length;
  $('acceptModelLicense').disabled=busy || !modelInfo?.license_sha256;
  const float=doc?.bitsPerChannel===host.constants.BitsPerChannelType.THIRTYTWO;
  if(float) {
    // Float documents require addition, but must not change the saved 8/16-bit choice.
    if(regularDecomposition==null) regularDecomposition=value('decomposition')===1?1:0;
    $('decomposition').selectedIndex=1;
  } else if(regularDecomposition!=null) {
    $('decomposition').selectedIndex=regularDecomposition;
    regularDecomposition=null;
  }
  $('decomposition').disabled=busy || $('preserveModelBackground').checked || float;
  $('decompositionHint').textContent=float?'32 位使用相加差值，与可用的线性减淡（添加）匹配；不降低位深。':'';
  if(stackUI) stackUI.updateActions(busy);
  frameUI?.updateActions(busy);
  if(processUI) processUI.updateActions(busy);
  if(prepareUI) prepareUI.updateActions(busy);
  if(backgroundUI) backgroundUI.updateActions(busy);
  if(detailUI) detailUI.updateActions(busy);
  if(stretchUI) stretchUI.updateActions(busy);
  if(maskUI) maskUI.updateActions(busy);
  if(colorUI) colorUI.updateActions(busy);
  if(denoiseUI) denoiseUI.updateActions(busy);
  if(residualUI) residualUI.updateActions(busy);
}
function syncLayers() {
  if (!panelVisible || busy || processUI?.isModalBusy() || frameUI?.isRendering()) return;
  try {
    if(frameUI?.checkPreview())documentSnapshot=null;
    if(currentPage==='process' || processUI?.previewDocumentID()!=null) processUI?.forgetClosedPreview();
    const detailTab=detailUI?.previewDocumentID();
    const next=snapshot(), old=documentSnapshot;
    if(photoChoices.size) {
      const open=new Set(host.app.documents.map(d=>d.id));
      for(const id of photoChoices.keys()) if(!open.has(id)) photoChoices.delete(id);
    }
    if ((next?.id ?? null)===docID && JSON.stringify(next)===JSON.stringify(old)) {
      if(detailTab!=null && !host.app.documents.some(d=>d.id===detailTab)) detailUI.updateActions();
      inputState();return;
    }
    documentSnapshot=next;
    if (!next) {
      changePhoto(null);
      docID=null; layerList=[];
      frameUI?.updateLayers(null);
      for (const id of ['source','processSource','processBackground','backgroundSource','residualOriginal','residualModel']) choose(id,[],null);
      const orphan=!!host.app.activeDocument;
      $('documentName').textContent=orphan?'请切回源照片':'未打开照片';
      if(!['stack','prepare','stretch'].includes(currentPage)) status(orphan?'此预览没有可用的源照片，请切回原文档。':'请先打开一张照片。');
      $('processBlendHint').textContent='请选择星点图层；匹配混合依据本会话记录或手动确认的分离关系。';
      if(processUI) processUI.sync(next,old);
      if(backgroundUI) backgroundUI.sync(next,old);
      if(maskUI) maskUI.sync(next,old);
      if(colorUI) colorUI.sync(next,old);
      if(denoiseUI) denoiseUI.sync(next,old);
      if(residualUI) residualUI.sync(next,old);
      updateActions(); return;
    }
    const changed=!old || old.id!==next.id;
    const saved=refresh(changed || old.active!==next.active);
    if (changed && !['stack','prepare','stretch'].includes(currentPage)) status(photoHint(saved));
    else if(!changed && next.format!==old.format && ['process','background'].includes(currentPage))
      status('照片尺寸、位深或模式已变化，请重新核对来源图层。');
    if(processUI) processUI.sync(next,old);
    if(backgroundUI) backgroundUI.sync(next,old);
    if(maskUI) maskUI.sync(next,old);
    if(colorUI) colorUI.sync(next,old);
    if(denoiseUI) denoiseUI.sync(next,old);
    if(residualUI) residualUI.sync(next,old);
    updateActions();
  } catch(e) { status(e.message,true); updateActions(); }
}
function useActive(id) {
  const doc=workingDocument();
  if(host.app.activeDocument?.id!==doc.id)
    throw Error('当前是预览，请切回源照片后选层，或直接使用图层下拉菜单。');
  const active=doc.activeLayers;
  if (active.length!==1) throw new Error('请只选中一个图层。');
  if(active[0].layers?.length) throw Error(id==='processSource'?
    '请展开图层组，选中里面的星点图层。':'请展开图层组，选中里面的无星底图。');
  refresh();
  const index=pickerValues[id].findIndex(x=>x.value===active[0].id);
  if (index<0) throw new Error('请选择像素图层或智能对象。');
  $(id).selectedIndex=index;
  if(id==='backgroundSource') {
    skyTrail=[];
    colorUI.sourceChanged();
    denoiseUI.sourceChanged();
  } else suggestedPair=null;
  status('已选择「'+active[0].name+'」。');
}
async function connectService() {
  const version=require('./manifest.json').version;
  const badge=$('runtimeVersion');
  const info=await api('/health');
  if(info.version!==version) throw serviceConflict('面板版本 '+version+' 与后台版本 '+(info.version || '未知')+' 不一致');
  processUI?.serviceSession(info.session);
  serviceReady=true;
  badge.textContent='面板与后台 '+version;
}
function serviceOffline(reason) {
  serviceReady=false;
  $('runtimeVersion').textContent='面板 '+require('./manifest.json').version+' · 后台'+reason;
}
async function ensureService() {
  if(!serviceReady) serviceOffline('连接中');
  try { await connectService(); return; }
  catch(e) { if(e.conflict) {serviceOffline('未匹配');throw e;} }
  serviceOffline('启动中');
  status('正在准备图像处理…');
  try {
    const error=await require('uxp').shell.openPath(config.launcher,'启动星点处理组件，仅在使用插件期间后台运行，不会设置开机自启。');
    if(error) throw new Error('未能启动图像处理组件：'+error);
  } catch(error) {serviceOffline('未连接');throw error;}
  for(let i=0;i<30;i++) {
    try { await connectService(); return; }
    catch(e) {
      if(e.conflict || i===29) serviceOffline(e.conflict?'未匹配':'未连接');
      if(e.conflict) throw e;
      if(i===29) throw new Error('图像处理组件启动失败，请检查 artifacts/bridge-background.log。');
    }
    await new Promise(resolve=>setTimeout(resolve,500));
  }
}
async function showPage(page) {
  let switchHint;
  currentPage=page;
  $('panelLayout').classList.toggle('withProcessBar',page==='process');
  const linear=page==='prepare' || page==='stretch';
  for(const name of ['stack','prepare','stretch','background','separate','process']) {
    $(name+'Page').classList.toggle('active',name===page);
    if(name==='prepare' || name==='stretch') continue;
    const selected=name===page || (name==='stack' && linear);
    $(name+'Tab').classList.toggle('selected',selected);
    $(name+'Tab').setAttribute('aria-selected',String(selected));
  }
  $('photoStageRow').classList.toggle('expanded',page==='separate' || page==='background');
  document.body?.scrollTo?.(0,0);
  $('panelScroll').scrollTo?.(0,0);
  // Only an explicit page click may switch between two intact previews.
  // Keep the source, unrelated work and modified tabs in front.
  if(page==='process' || page==='background') {
    const from=page==='process'?detailUI:processUI,to=page==='process'?processUI:detailUI;
    const front=from.previewDocumentID(),target=to.previewDocumentID(),source=docID;
    if(front!=null && target!=null && front===host.app.activeDocument?.id && !busy && !processUI.isModalBusy()) {
      try {
        await host.core.executeAsModal(async context=>{
          if(context.isCancelled || busy || !panelVisible || currentPage!==page || source!==docID ||
             host.app.activeDocument?.id!==front) return;
          const doc=host.app.documents.find(d=>d.id===source),tab=host.app.documents.find(d=>d.id===target);
          if(doc && tab && from.ownsPreview(host.app.activeDocument,doc) && to.ownsPreview(tab,doc))
            host.app.activeDocument=tab;
        },{commandName:'切换已打开的预览'});
      } catch(e) {switchHint='请手动切到对应的预览标签。'+e.message;}
      if(!panelVisible || currentPage!==page) return;
      if(!switchHint && host.app.activeDocument?.id===front)
        switchHint='预览未切换。请核对原工程和预览标签是否已改动。';
    }
  }
  syncLayers();
  if(page==='stack') status('选择一批照片或文件夹；无需在 Photoshop 中打开素材。');
  if(page==='prepare') status('选择未拉伸的 Star Studio 32位线性TIFF母版，先检查范围，再创建独立副本。');
  if(page==='stretch') status('选择原线性TIFF母版或T4副本，建议参数后仅预览；保存并应用是独立操作。');
  if(page==='separate') status('选择已显影的源图层，分离星点与背景。');
  if(page==='process') {
    const doc=host.app.documents.find(d=>d.id===docID);
    if(doc) {suggestPair(doc);refreshBlendModes(doc);}
    status(processUI?.previewDocumentID()?'调整参数会更新已有预览。':'确认星点与可选背景后，点击「开始预览」。');
  }
  if(page==='background') status(detailUI.previewDocumentID()!=null && detailUI.previewSourceID()===docID?'调整云气强度，确认后应用。':'选择可见的无星底图，预览后再应用。');
  processUI?.pageChanged();
  if(switchHint) status(switchHint,true);
}
async function restoreModelSettings() {
  let userPath=false;
  const folder=await require('uxp').storage.localFileSystem.getDataFolder();
  settingsFile=(await folder.getEntries()).find(x=>x.name==='model-settings.json');
  if (settingsFile) {
    const content=await settingsFile.read();
    if(content) {
      const settings=JSON.parse(content);
      const executable=settings.engineMode===1 && settings.cpuExecutable?settings.cpuExecutable:settings.executable;
      userPath=!!executable;
      if(executable) $('executable').value=executable;
      acceptedLicenses=settings.acceptedLicenses || [];
      $('stride').selectedIndex=settings.stride;
      const preferred=settings.decomposition===1?1:0;
      if(regularDecomposition!=null) regularDecomposition=preferred;
      else $('decomposition').selectedIndex=preferred;
      $('preserveModelBackground').checked=settings.preserveModelBackground===true;
      $('photoScene').selectedIndex=settings.photoScene===1?1:0;
    } else await saveModelSettings();
  } else {
    settingsFile=await folder.createFile('model-settings.json');
    await saveModelSettings();
  }
  return userPath;
}
function saveModelSettings() {
  const settings={executable:$('executable').value,acceptedLicenses};
  settings.photoScene=$('photoScene').selectedIndex;
  settings.stride=value('stride');
  settings.decomposition=regularDecomposition ?? value('decomposition');
  settings.preserveModelBackground=$('preserveModelBackground').checked;
  settingsWrite=settingsWrite.then(()=>settingsFile.write(JSON.stringify(settings))).catch(e=>status('模型设置保存失败：'+e.message,true));
  return settingsWrite;
}
function modelExecutable() {
  return $('executable').value.trim();
}
async function readModelLicense() {
  modelInfo=await api('/starnet-info',{executable:modelExecutable()});
  if(modelInfo.modern && !modelInfo.license_sha256){modelState();throw new Error('缺少可读的 StarNet2 许可文件，请完整解压官方包后重试。');}
  $('licenseText').textContent=modelInfo.license || '此 CPU 兼容版沿用原发行包许可，请阅读引擎目录中的 LICENSE。';
  $('acceptModelLicense').checked=acceptedLicenses.includes(modelInfo.license_sha256);
  $('acceptModelLicense').parentElement.style.display=modelInfo.modern?'block':'none';
  $('modelLicense').classList.add('expanded');
  modelState();
  return modelInfo;
}
async function job(request, started=()=>{}) {
  // A native file dialog can outlast the component's idle timeout.
  await ensureService();
  const {id}=await api('/jobs', request);
  started(id);
  while(true) {
    const state=await api('/jobs/'+id);
    report(state.progress);
    if(['stackInspect','stack','stackCrop','backgroundFit','denoiseFit','colorFit','maskGenerate'].includes(request.op)
        && ['done','error','canceled'].includes(state.state))
      api('/jobs/'+id+'/release',{}).catch(()=>{});
    if (state.state==='error') {
      const error=new Error(state.error);
      error.jobState=state.state;
      if(state.failedFile){error.failedFile=state.failedFile;error.alignment=state.alignment || [];}
      throw error;
    }
    if (state.state==='canceled') throw Object.assign(new Error('处理已取消。'),{jobState:state.state});
    if (state.state==='done') return state.result;
    if(state.cancel && (request.op==='stack' || request.op==='stackCrop')) status('正在取消，完成当前读写后停止…');
    else if(request.op==='extract' && extraction?.canceled) status('正在取消星点分离…');
    else status(state.state==='queued'?'等待本地处理…':(state.message || '本地处理…')+' '+Math.round(state.progress*100)+'%');
    await new Promise(resolve=>setTimeout(resolve, 700));
  }
}
async function run(action,applyStars=false,localOnly=false) {
  if (busy) return;
  busy=true;
  for (const e of document.querySelectorAll('button,input,sp-picker,sp-slider')) e.disabled=true;
  try {
    const snapshot=await processUI?.pause(applyStars);
    if(!localOnly) await ensureService();
    if(applyStars) await action(snapshot);else await action();
  }
  catch(e) {
    if(e.jobState==='canceled') status(e.message);
    else { status(e.message || String(e), true); console.error(e); }
  }
  finally { busy=false; for (const e of document.querySelectorAll('button,input,sp-picker,sp-slider')) e.disabled=false; updateActions(); processUI?.resume(); }
}
async function extract(expectedDoc=docID,expectedLayer=value('source')) {
  if(!modelExecutable()) throw new Error('请先展开「星点提取模型」，填写当前引擎程序路径。下载与安装步骤见 README。');
  modelInfo=await api('/starnet-info',{executable:modelExecutable()});
  modelState();
  if(modelInfo.installation?.ready!==true)throw new Error($('modelState').textContent);
  if(modelInfo.modern && !acceptedLicenses.includes(modelInfo.license_sha256)) {
    $('modelSettings').classList.add('expanded');
    await readModelLicense();
    throw new Error('请阅读引擎许可并勾选同意，然后执行星点分离。');
  }
  const stride=[256,128,64,384][value('stride')];
  if(!modelInfo.modern && stride===384) throw new Error('384 步长需要新版 StarNet2；使用旧版 CPU 引擎时请选择 256、128 或 64。');
  const started=Date.now();
  const {doc,layer}=selectedLayer('source');
  if(doc.id!==expectedDoc || layer.id!==expectedLayer)
    throw Error('分离来源已变化，请确认当前文档与图层后重新执行。');
  const stage=photoStages.get(doc.id) || 'unknown';
  if(stage!=='developed') throw new Error(stage==='linear'?linearStage:unknownStage);
  const docKey=doc.id,layerKey=layer.id,history=doc.activeHistoryState.id;
  const width=doc.width,height=doc.height,depth=doc.bitsPerChannel;
  const active=doc.activeLayers.map(l=>l.id).join(',');
  function checkSource(reading=false) {
    if(!host.app.documents.some(d=>d.id===docKey) || host.app.activeDocument?.id!==docKey ||
       doc.activeHistoryState.id!==history || doc.width!==width || doc.height!==height ||
       doc.bitsPerChannel!==depth || (!reading && !host.layers(doc).some(l=>l.id===layerKey)) ||
       doc.activeLayers.map(l=>l.id).join(',')!==active)
      throw Error('分离来源或当前图层已变化，本次未写回。请返回源照片重新执行。');
    return true;
  }
  status('读取源图层…');
  checkSource();
  const meta=depth===host.constants.BitsPerChannelType.SIXTEEN
    ? await host.upload(doc,layer,api,report,{history,commandName:'读取源图层',current:()=>checkSource(true)})
    : await host.core.executeAsModal(()=>{
        checkSource();return host.upload(doc,layer,api,report);
      },{commandName:'读取源图层'});
  const readSeconds=(Date.now()-started)/1000;
  const mode=meta.size===32 || value('decomposition')===1?'add':'screen';
  const preserveModelBackground=$('preserveModelBackground').checked;
  const starEncoding=meta.size===32?'signed':'gray';
  const task={canceled:false};
  let result;
  try {
    result=await job({op:'extract',image:meta.id,executable:modelExecutable(),license_sha256:modelInfo.license_sha256,stride,mode,preserveModelBackground,starEncoding,packed16:meta.size===16},id=>{
      task.id=id;extraction=task;
      $('extract').textContent='取消星点分离';$('extract').disabled=false;
    });
  } catch(error) {
    // A lost HTTP reply does not prove that the worker stopped using this input.
    if(error.jobState==='error' || error.jobState==='canceled') {
      try {await api('/images/'+meta.id,undefined,false,'DELETE');}
      catch(cleanup) {console.error('释放分离缓存失败',cleanup);}
    }
    throw error;
  } finally {
    extraction=null;
    $('extract').textContent='执行星点分离';$('extract').disabled=true;
  }
  const writeStarted=Date.now();
  let bg,stars;
  try {
  // A click can race the final poll. Never write the completed pair after cancel.
  if(task.canceled) {status('已取消星点分离，未写回图层。');return;}
  status('写回背景和星点图层…');
  checkSource();
  await host.transaction(doc,'星点分离',async context=>{
    checkSource();
    // Photoshop inserts new layers above the Layers palette selection.
    if(active!==String(layerKey)) doc.activeLayers=[layer];
    const output=meta.size===16 && result.packed16
      ? {...meta,packed16:true,components:result.rgb16 && meta.components===4?3:meta.components}:meta;
    bg=await host.write(doc,result.background,output,layer.name+'_starless',api,report,context);
    stars=await host.write(doc,result.stars,output,layer.name+'_starmask',api,report,context);
    const blend=preserveModelBackground && result.starEncoding==='gray'?'linearLight':mode==='add'?'linearDodge':'screen';
    host.setStarBlendMode(stars,blend,doc);
    // Separate editable outputs. Keep the star layer hidden so the visible
    // result initially shows the starless background instead of readding stars.
    stars.visible=false;
  });
  } finally {
    for(const key of [meta.id,result.background,result.stars]) {
      try { await api('/images/'+key,undefined,false,'DELETE'); } catch(e) { console.error('释放分离缓存失败',e); }
    }
  }
  refresh();
  const pairs=layerPairs.get(doc.id) || [];
  pairs.push({docID:doc.id,sourceID:layer.id,starID:stars.id,backgroundID:bg.id,mode,
    encoding:preserveModelBackground?starEncoding:meta.size===32?'signed':'black',
    format:formatOf(doc)});
  layerPairs.set(doc.id,pairs);updateActions();
  documentSnapshot=snapshot();
  const timings=result.timings || {};
  const format=x=>Number(x || 0).toFixed(1)+'秒';
  status('分离完成 · '+result.provider+' · 总计 '+format((Date.now()-started)/1000)+'（读取 '+format(readSeconds)+'，引擎 '+format(timings.engineSeconds)+'，写回 '+format((Date.now()-writeStarted)/1000)+'）。进入「星点加工」确认图层，再开始预览。');
  console.log('星点分离耗时',JSON.stringify({...timings,uploadSeconds:readSeconds,writeSeconds:(Date.now()-writeStarted)/1000,totalSeconds:(Date.now()-started)/1000}));
}
for (const id of ['decomposition','stride']) $(id).selectedIndex=0;
$('photoStage').selectedIndex=0;$('photoScene').selectedIndex=0;
$('processRelation').selectedIndex=0;
$('processRelationOptions').addEventListener('click',()=>{
  const opened=!$('processRelationSettings').classList.contains('expanded');
  $('processRelationSettings').classList.toggle('expanded',opened);
  $('processRelationOptions').setAttribute('aria-expanded',String(opened));
  $('processRelationOptions').textContent='高级混合与分离关系 '+(opened?'▴':'▾');
});
$('restoreMatchedBlend').addEventListener('click',()=>{
  try {
    const {doc,layer}=selectedLayer('processSource');
    if(!starRelation(doc,layer).known) throw new Error('此图层的分离关系未知，请展开「高级混合与分离关系」，手动确认来源。');
    refreshBlendModes(doc,true);processUI.pageChanged();
  } catch(e) {status(e.message,true);}
});
$('processRelation').addEventListener('change',()=>{
  try {refreshBlendModes(workingDocument(),true);processUI.pageChanged();} catch(e) {status(e.message,true);}
});
for(const [key,label] of [['start','照片信息与使用提示'],['linear','线性母版工具'],['backgroundAdvanced','背景渐变校正']]) {
  $(key+'Options').addEventListener('click',()=>{
    const expanded=!$(key+'Settings').classList.contains('expanded');
    $(key+'Settings').classList.toggle('expanded',expanded);
    $(key+'Options').setAttribute('aria-expanded',String(expanded));
    $(key+'Options').textContent=label+' '+(expanded?'▴':'▾');
  });
}
for(const id of ['prepareBack','stretchBack','startStack']) $(id).addEventListener('click',()=>showPage('stack'));
$('startCurrent').addEventListener('click',()=>showPage('separate'));
$('photoStage').addEventListener('change',()=>{
  if(docID!=null) photoStages.set(docID,stages[$('photoStage').selectedIndex] || 'unknown');
  inputState();
  if([unknownStage,linearStage].includes($('status').textContent)) {
    if(photoStages.get(docID)==='developed') status('已确认显影，请核对源图层。');
    else status($('stageHint').textContent,true);
  }
});
$('photoScene').addEventListener('change',()=>{inputState();if(settingsFile) saveModelSettings();});
$('backgroundSource').addEventListener('change',()=>{if(!updatingPickers) skyTrail=[];});
for(const id of ['processSource','processBackground','processBlend','processRelation'])
  $(id).addEventListener('change',()=>{if(!updatingPickers) suggestedPair=null;});
$('processStart').addEventListener('click',()=>{suggestedPair=null;});
$('executable').value=config.starnet || '';
for (const page of ['stack','prepare','stretch','background','separate','process']) $(page+'Tab').addEventListener('click',()=>showPage(page));
$('modelOptions').addEventListener('click',()=>$('modelSettings').classList.toggle('expanded'));
for(const id of ['stride','decomposition','executable']) $(id).addEventListener('change',()=>{if(settingsFile) saveModelSettings();});
$('preserveModelBackground').addEventListener('change',()=>{updateActions();if(settingsFile) saveModelSettings();});
$('executable').addEventListener('change',()=>{
  modelInfo=null; $('modelLicense').classList.remove('expanded');
  checkModel();
});
$('chooseExecutable').addEventListener('click',()=>run(async()=>{
  const file=await require('uxp').storage.localFileSystem.getFileForOpening({types:['exe']});
  if(!file) return;
  $('executable').value=file.nativePath;
  modelInfo=null; $('modelLicense').classList.remove('expanded');
  await saveModelSettings();
  await checkModel();
}));
$('readModelLicense').addEventListener('click',()=>run(readModelLicense));
$('findExecutable').addEventListener('click',()=>run(()=>findModel()));
$('modelOfficialHelp').addEventListener('click',()=>run(async()=>{
  const result=await require('uxp').shell.openExternal('https://starnetastro.com/cli-tools/starnet/','打开StarNet官方CLI下载与完整安装说明；不会自动下载安装。');
  if(result)throw new Error('打开官方说明未完成：'+result);
}));
$('acceptModelLicense').addEventListener('change',()=>{
  if(!modelInfo?.modern || !modelInfo.license_sha256) return;
  acceptedLicenses=acceptedLicenses.filter(x=>x!==modelInfo.license_sha256);
  if($('acceptModelLicense').checked) acceptedLicenses.push(modelInfo.license_sha256);
  modelState();
  if(settingsFile) saveModelSettings();
});
$('extract').addEventListener('click',async()=>{
  if(extraction) {
    const task=extraction;
    if(task.canceled) return;
    task.canceled=true;$('extract').disabled=true;
    status('正在取消星点分离…');
    try {await api('/jobs/'+task.id,undefined,false,'DELETE');}
    catch(e) {if(extraction===task) status('未能通知引擎，将丢弃本次结果。',true);}
    return;
  }
  const target=docID,source=value('source');
  return run(()=>extract(target,source));
});
stretchUI=require('./protected-stretch.js').setup({run,api,job,status,report,isBusy:()=>busy,onSource:doc=>{photoStages.set(doc.id,'linear');refresh();documentSnapshot=snapshot();},onApplied:(doc,nonlinear)=>{photoStages.set(doc.id,nonlinear?'developed':'linear');refresh();documentSnapshot=snapshot();}});
prepareUI=require('./linear-preparation.js').setup({run,api,job,status,isBusy:()=>busy,onPrepared:file=>stretchUI.setLastPrepared(file),onOpened:doc=>{photoStages.set(doc.id,'linear');refresh();}});
backgroundUI=require('./background.js').setup({run,api,job,status,report,selectedLayer,useActive,isBusy:()=>busy,isUpdatingPickers:()=>updatingPickers,stage:doc=>photoStages.get(doc.id) || 'unknown',onApplied:doc=>{photoStages.set(doc.id,'developed');refresh();documentSnapshot=snapshot();}});
detailUI=require('./sky-detail.js').setup({run,api,job,status,report,selectedLayer,isBusy:()=>busy,refresh,ensureService,
  isStarPreview:(tab,doc)=>processUI.ownsPreview(tab,doc),
  onApplied:(doc,layer)=>{
    if(doc.id===docID && processUI.cloudApplied(doc,layer))
      choose('processBackground',pickerValues.processBackground,layer.id);
  }});
frameUI=require('./frame-panel.js').setup({run:action=>run(action,false,true),status,choose,value,workingDocument,isBusy:()=>busy,
  isPreview,refresh:()=>{documentSnapshot=null;syncLayers();},isVisible:()=>panelVisible && currentPage==='stack'});
stackUI=require('./stack.js').setup({run,api,job,status,onSaved:(file,format)=>prepareUI.setLastMaster(file,format),onLayeredOpened:doc=>{photoStages.set(doc.id,'linear');refresh();documentSnapshot=snapshot();}});
processUI=require('./star-processing.js').setup({run,api,job,status,report,selectedLayer,useActive,value,refresh:refreshAfterStars,starEncoding:(doc,layer)=>starRelation(doc,layer).encoding,refreshBlendModes:()=>refreshBlendModes(workingDocument()),ensureService,isBusy:()=>busy,isUpdatingPickers:()=>updatingPickers,currentPage:()=>panelVisible?currentPage:null});
maskUI=require('./protection-masks.js').setup({run,api,job,status,report,selectedLayer,workingDocument,starRelation,isBusy:()=>busy,isUpdatingPickers:()=>updatingPickers});
colorUI=require('./sky-color.js').setup({run,api,job,status,report,selectedLayer,isBusy:()=>busy,isUpdatingPickers:()=>updatingPickers,stage:doc=>photoStages.get(doc.id) || 'unknown',onApplied:doc=>{photoStages.set(doc.id,'developed');refresh();documentSnapshot=snapshot();}});
denoiseUI=require('./background-denoise.js').setup({run,api,job,status,report,selectedLayer,isBusy:()=>busy,isUpdatingPickers:()=>updatingPickers,stage:doc=>photoStages.get(doc.id) || 'unknown',onApplied:doc=>{photoStages.set(doc.id,'developed');refresh();documentSnapshot=snapshot();}});
residualUI=require('./residual-compare.js').setup({run,api,status,report,selectedLayer,value,isBusy:()=>busy,isUpdatingPickers:()=>updatingPickers,onOpened:(doc,source)=>{photoStages.set(doc.id,photoStages.get(source.id) || 'unknown');refresh();documentSnapshot=snapshot();}});
syncLayers();
setInterval(syncLayers,800);
document.addEventListener('uxpcommand',event=>{
  if(event.commandId==='uxpshowpanel') {panelVisible=true;syncLayers();run(async()=>{if(!modelInfo) await checkModel();});}
  if(event.commandId==='uxphidepanel') {panelVisible=false;if(!busy) processUI.pageChanged();}
});
setInterval(()=>{
  if(panelVisible && serviceReady && !busy) connectService().catch(e=>{
    serviceOffline(e.conflict?'未匹配':'未连接');
    if(e.conflict) status(e.message,true);
  });
},20000);
run(async()=>{
  const userPath=await restoreModelSettings();inputState();
  await ensureService();await checkModel();
  if(!userPath && modelInfo?.installation?.ready!==true)try{await findModel(true);}catch(error){modelState(error.message);}
  status('选择照片开始堆栈，或切换到其他工具。');
},false,true);
module.exports={api,extract,refresh};
