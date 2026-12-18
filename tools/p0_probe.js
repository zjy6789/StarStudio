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
    const detail=key==='showStarBasis'?([s,amount,,light])=>({mode:s.basis?.mode,amount,light,input:trace.lastInput}):
      key==='canvasStarPreview'?([,result])=>({effect:!!result,input:trace.lastInput}):
      key==='showStarRegion'?()=>({input:trace.lastInput}):null;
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
    executeAsModal:timed((job,opts)=>{
      const run=trace,id=run?.events.length-1;
      return core.executeAsModal((...args)=>{
        if(run && trace===run) mark('modalEntry',{parent:id});
        return job(...args);
      },opts);
    },'executeAsModal')
  };
}
function input(id) {
  if(!trace) return;
  mark('input',{name:id.slice(8),value:Number($(id+'_range').value)});
  trace.lastInput=trace.events.length-1;
  return trace.lastInput;
}
function handled(input) {
  const event=trace?.events[input];
  if(event?.stage==='input') event.handled=Date.now()-trace.start;
}
function release(id) {
  if(trace) mark('pointerup',{name:id.slice(8),value:Number($(id+'_range').value)});
}
function bind() {
  $('processOriginal').addEventListener('change',()=>{
    if(trace) delete trace.lastInput;
    mark('compare',{original:$('processOriginal').checked});
  });
  $('p0Start').addEventListener('click',()=>{
    trace={version:1,start:Date.now(),events:[],truncated:false};
    $('p0Start').textContent='重新计时';
  });
  $('p0Save').addEventListener('click',async()=>{
    if(!trace) return;
    const run=trace, snapshot=JSON.stringify({...run,end:Date.now()-run.start});
    const file=await require('uxp').storage.localFileSystem.getFileForSaving('StarStudio-P0-'+run.start+'.json',{types:['json']});
    if(!file || run!==trace) return;
    await file.write(snapshot);
    if(run===trace) {trace=null;$('p0Start').textContent='开始计时';}
  });
}
module.exports={watch,bind,input,handled,release,nativeCalls};
