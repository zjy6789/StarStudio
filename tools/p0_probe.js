// Development panel only. No per-frame file I/O, network traffic or image capture.
const $=id=>document.getElementById(id);
let trace=null;
function mark(stage,fields={}) {
  if(!trace) return;
  if(trace.events.length>=20000) {trace.truncated=true;return;}
  trace.events.push({t:Date.now()-trace.start,stage,...fields});
}
function timed(call,stage,describe) {
  return async function(...args) {
    if(!trace) return call.apply(this,args);
    const run=trace,id=trace.events.length;
    mark(stage,{id,...describe?.(args)});
    let ok=false;
    try {
      const result=await call.apply(this,args);
      ok=result!==false && result!==null;
      return result;
    } finally {
      if(run===trace) mark('end',{id,ok});
    }
  };
}
function watch(host,api) {
  for(const key of ['upload','canvasStarPreview','readStarBasis','installStarBasis','showStarBasis',
                    'showStarRegion','hideStarRegion','applyStarResult']) {
    const detail=key==='showStarBasis'?([s,amount,,light])=>({mode:s.basis?.mode,amount,light}):null;
    host[key]=timed(host[key],key,detail);
  }
  return timed(api,'http',([path,body,binary,method])=>({
    route:path.endsWith('/region')?'region':path.split('/')[1].split('?')[0],
    method:body!==undefined?'POST':method || 'GET',binary:!!binary
  }));
}
function nativeCalls(core,imaging) {
  // Wrap only the methods in the temporary copy. Never replace a Photoshop API.
  return {
    getPixels:timed(opts=>imaging.getPixels(opts),'getPixels'),
    putPixels:timed(opts=>imaging.putPixels(opts),'putPixels'),
    redrawDocument:timed(opts=>core.redrawDocument(opts),'redrawDocument'),
    executeAsModal:timed((job,opts)=>core.executeAsModal((...args)=>{
      mark('modalEntry');
      return job(...args);
    },opts),'executeAsModal')
  };
}
function input(id) {
  if(trace) mark('input',{name:id.slice(8),value:Number($(id+'_range').value)});
}
function bind() {
  for(const name of ['reduction_strength','glow_strength','glow_radius']) {
    const slider=$('process_'+name+'_range');
    slider.addEventListener('pointerup',()=>{if(trace) mark('pointerup',{name,value:Number(slider.value)});});
  }
  $('processOriginal').addEventListener('change',()=>mark('compare',{original:$('processOriginal').checked}));
  $('p0Start').addEventListener('click',()=>{
    trace={version:1,start:Date.now(),events:[],truncated:false};
    $('p0Start').textContent='重新计时';
  });
  $('p0Save').addEventListener('click',async()=>{
    if(!trace) return;
    const run=trace, end=Date.now()-run.start;
    const file=await require('uxp').storage.localFileSystem.getFileForSaving('StarStudio-P0-'+run.start+'.json',{types:['json']});
    if(!file || run!==trace) return;
    await file.write(JSON.stringify({...run,end,events:run.events.filter(e=>e.t<=end)}));
    if(run===trace) {trace=null;$('p0Start').textContent='开始计时';}
  });
}
module.exports={watch,bind,input,nativeCalls};
