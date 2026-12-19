const frame=require('./framing.js');
const $=id=>document.getElementById(id);

function setup({run,status,choose,value,workingDocument,isBusy,isPreview,refresh,isVisible}) {
  const ratios=[null,[3,2],[2,3],[4,3],[4,5],[16,9],[1,1]];
  const limits=[['scale','天空缩放',25,250,100],['x','水平位置',-100,100,0],['y','垂直位置',-100,100,0],
    ['extra','向上扩展',0,150,0],['landScale','地景缩放',25,250,100],['landX','水平位置',-100,100,0],['landY','垂直位置',-100,100,0]];
  const controls={};
  const hint=$('frameHint').textContent;
  let preview=null,sourceID=null,timer=null,pending=null,revision=0;
  $('frameRatio').selectedIndex=0;

  function updateLayers(doc) {
    if(preview)return;
    const same=doc && sourceID===doc.id;
    sourceID=doc?.id;
    const entries=doc?frame.layers(doc):[];
    for(const [id,pattern] of [['frameSky',/^天空 · \d+帧对齐堆栈$/],['frameLand',/^(地景 · \d+帧独立堆栈|参考地景 · )/]]) {
      const matched=entries.filter(e=>pattern.test(e.name));
      const selection=same && entries.some(l=>l.id===value(id))?value(id):matched.length===1?matched[0].id:null;
      choose(id,[{label:'选择顶层图层或组',value:null},...entries.map(l=>({label:l.name,value:l.id}))],selection);
    }
  }

  function updateActions(busy=isBusy()) {
    const available=value('frameSky')!=null && value('frameLand')!=null && value('frameSky')!==value('frameLand');
    for(const id of ['frameSky','frameLand'])$(id).disabled=busy || !!preview;
    $('framePreview').disabled=busy || !!preview || !available;
    $('frameKeep').disabled=busy || !preview;
    $('frameCancel').disabled=busy || !preview;
    $('frameGhost').disabled=busy || $('frameSolo').checked;
  }
  function settings(finish=false) {
    const solo=!finish && $('frameSolo').checked;
    const options={fit:$('frameFit').checked,expand:solo || $('frameExpand').checked,finish,
      ratio:solo?null:ratios[$('frameRatio').selectedIndex],solo,ghost:!finish && $('frameGhost').checked};
    for(const [key,label,min,max] of limits) {
      const raw=controls[key].number.value,n=Number(raw);
      if(raw==='' || !Number.isFinite(n) || n<min || n>max)throw Error(label+'范围为 '+min+'% 到 '+max+'%。');
      options[key]=n;
    }
    return options;
  }
  function stop() {
    clearTimeout(timer);timer=null;revision++;
  }
  function clear() {
    stop();preview=null;
    $('frameHint').textContent=hint;
    $('frameSolo').checked=false;
    updateActions();
  }
  async function show(p,finish=false) {
    const layout=await frame.render(p,settings(finish));
    if(p!==preview)return;
    $('frameHint').textContent=layout.width+' × '+layout.height+' 像素 · 天空 '+p.original.sky.width+' × '+p.original.sky.height+
      ' · 地景 '+p.original.land.width+' × '+p.original.land.height+(layout.cropped?'。当前画幅会裁去部分天空。':'。')+
      (p.landVisible?'':'原地景已隐藏，保留时将恢复隐藏。');
  }
  async function latest() {
    timer=null;
    if(!preview || isBusy() || pending || !isVisible())return;
    const p=preview,seq=revision;
    pending=show(p).catch(e=>status(e.message || String(e),true)).finally(()=>{
      pending=null;
      if(preview===p && seq!==revision && !timer && !isBusy() && isVisible())schedule();
    });
    await pending;
  }
  function schedule() {
    stop();updateActions();
    if(preview && isVisible())timer=setTimeout(latest,80);
  }
  function reset() {
    for(const [key,,,,initial] of limits)
      controls[key].number.value=controls[key].slider.value=String(initial);
    $('frameRatio').selectedIndex=0;
    $('frameExpand').checked=$('frameFit').checked=$('frameGhost').checked=true;
    $('frameSolo').checked=false;
    schedule();
  }
  for(const [key,label,min,max,initial] of limits) {
    const row=document.createElement('div'),caption=document.createElement('label');
    row.className='frameSlider';caption.textContent=label+' %';row.appendChild(caption);
    const slider=document.createElement('input'),number=document.createElement('input');
    slider.type='range';number.type='number';
    for(const el of [slider,number]) {
      el.min=String(min);el.max=String(max);el.step='1';el.value=String(initial);
      el.setAttribute('aria-label',label+' 百分比');row.appendChild(el);
    }
    controls[key]={slider,number};
    slider.addEventListener('input',()=>{number.value=slider.value;schedule();});
    number.addEventListener('change',()=>{
      try {settings();slider.value=number.value;schedule();}catch(e){status(e.message,true);}
    });
    $(key.startsWith('land')?'frameLandControls':'frameControls').appendChild(row);
  }
  for(const id of ['frameSky','frameLand'])$(id).addEventListener('change',()=>updateActions());
  for(const id of ['frameRatio','frameExpand','frameFit','frameSolo','frameGhost'])$(id).addEventListener('change',schedule);
  for(const [id,body,title] of [['frameOptions','frameSettings','天地构图 · 当前文档'],['frameMore','frameLandControls','地景位置与缩放']]) {
    $(id).addEventListener('click',()=>{
      const opened=!$(body).classList.contains('expanded');
      $(body).classList.toggle('expanded',opened);$(id).setAttribute('aria-expanded',String(opened));
      $(id).textContent=title+(opened?' ▴':' ▾');
    });
  }
  $('frameReset').addEventListener('click',reset);
  $('framePreview').addEventListener('click',()=>run(async()=>{
    if(preview)return;
    settings();
    const doc=workingDocument();
    if(doc.id!==sourceID || isPreview(doc.id))throw Error('请返回天空和地景所在的原工程再开始构图。');
    preview=await frame.create(doc,value('frameSky'),value('frameLand'));
    try {await show(preview);}
    catch(e){try{await frame.discard(preview);}finally{clear();}throw e;}
    status('正在调整独立构图副本。保留前请勿直接编辑该副本。');
  }));
  $('frameKeep').addEventListener('click',()=>run(async()=>{
    stop();await pending;
    if(!preview)return;
    await show(preview,true);
    clear();refresh();
    status('已保留可编辑构图副本。地景恢复原可见性和不透明度，请检查遮挡并另存 PSD 或 PSB。');
  }));
  $('frameCancel').addEventListener('click',()=>run(async()=>{
    stop();await pending;
    if(!preview)return;
    try {await frame.discard(preview);status('已退出构图，原工程保留。');}
    finally {clear();refresh();}
  }));
  return {
    updateActions,updateLayers,previewDocumentID:()=>preview?.tabID ?? null,previewSourceID:()=>preview?.sourceID,
    isRendering:()=>!!pending,
    checkPreview:()=>{
      if(preview && !pending && !frame.owned(preview)) {
        clear();status('构图副本已保存、修改或关闭，插件已停止更新。');
        return true;
      }
      return false;
    }
  };
}
module.exports={setup};
