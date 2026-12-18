// Driven by tools.p0_flow. Real controller, host functions and HTTP. Only PS/controls are stand-ins.
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const {createHash}=require('node:crypto');
const {setTimeout:delay}=require('node:timers/promises');
const {port,token,width,height,input,offset,glow,verify,switchTools}=JSON.parse(fs.readFileSync(0,'utf8'));
const fd=fs.openSync(input,'r');
const {host,constants,source:doc,original,backdrop,action}=require('./star_canvas_host')();
constants.DocumentMode={RGB:'rgb'};
Object.assign(doc,{width,height,mode:'rgb',colorProfileName:'Fixture'});
Object.assign(original,{visible:true,opacity:100,boundsNoEffects:{left:0,top:0,right:width,bottom:height}});
backdrop.visible=true;
const duplicate=doc.duplicate;
doc.duplicate=async(...args)=>{
  const tab=await duplicate(...args);
  tab.colorProfileName=doc.colorProfileName;
  tab.zoom=100;
  const create=tab.createLayer;
  tab.createLayer=async options=>Object.assign(await create(options),{opacity:100,fillOpacity:100});
  return tab;
};
action.batchPlay=async requests=>requests[0]._target[0]._property==='colorSettings'?
  [{colorSettings:{RGBBlendGamma:false}}]:[
  {viewInfo:{visible:true,tabGroupPartKind:'tabItem',activeView:{globalBounds:{left:0,top:0,
    right:Math.min(1920,width/3),bottom:Math.min(1080,height/3)}}}},
  {viewTransform:[1,0,0,1,Math.floor(width/3),Math.floor(height/3)]},{zoom:{_value:1}}];
let busy=false,modal=false,ui,preview,errors=[],lastHash,hash;
const execute=host.core.executeAsModal;
host.core.executeAsModal=async cb=>{
  assert.ok(!modal);
  modal=true;
  try {return await execute(cb);} finally {modal=false;}
};
const counts={uploads:0,posted:0,patches:0,basis:0,full:0,received:0,sourceBytes:0,fullBytes:0};
const started=performance.now(),marks={};
const endpointHashes=[];
let endpoint,renderingFull=false;
const mark=name=>marks[name]=Math.round(performance.now()-started);
host.imaging.getPixels=async({sourceBounds,documentID,layerID})=>{
  assert.ok(modal && documentID===doc.id && layerID===original.id);
  const {top,bottom}=sourceBounds;
  const data=new Uint16Array((bottom-top)*width*3);
  assert.equal(fs.readSync(fd,data,0,data.byteLength,offset+top*width*6),data.byteLength);
  return {sourceBounds,level:0,imageData:{width,height:bottom-top,components:3,hasAlpha:false,
    componentSize:16,getData:async()=>data,dispose(){}}};
};
host.imaging.putPixels=async({imageData,targetBounds,replace})=>{
  assert.ok(modal);
  if(verify && !renderingFull && imageData.options?.components===3) {
    if(replace) endpoint=createHash('sha256');
    endpoint.update(imageData.raw);
    if(targetBounds.top+imageData.options.height===height) endpointHashes.push(endpoint.digest('hex'));
  }
  if(!renderingFull) return;
  assert.equal(imageData.options.width,width);
  assert.equal(imageData.options.components,3);
  counts.fullBytes+=imageData.raw.byteLength;
  if(replace) hash=createHash('sha256');
  hash.update(imageData.raw);
  if(targetBounds.top+imageData.options.height===height) {
    lastHash=hash.digest('hex');mark('write'+counts.full++);
  }
};
const compose=host.canvasStarPreview;
host.canvasStarPreview=async(...args)=>{
  renderingFull=true;
  try {return preview=await compose(...args);}
  finally {renderingFull=false;}
};
const region=host.showStarRegion;
host.showStarRegion=async(...args)=>{
  const result=await region(...args);
  if(result) mark('patch');
  return result;
};
const show=host.showStarBasis;
let frames=0;
host.showStarBasis=async(...args)=>{
  const shown=await show(...args);
  if(shown) frames++;
  return shown;
};
async function api(path,body,binary,method='GET'){
  assert.ok(!modal,'network during modal');
  if(path==='/images') counts.uploads++;
  if(path==='/jobs') counts.posted++;
  if(path.includes('/region')) counts.patches++;
  if(path.startsWith('/star-basis/')) counts.basis++;
  if(body instanceof ArrayBuffer) counts.sourceBytes+=body.byteLength;
  const response=await fetch('http://127.0.0.1:'+port+path,{method:body===undefined?method:'POST',
    headers:{'X-Star-Token':token},redirect:'error',body:body instanceof ArrayBuffer?body:JSON.stringify(body)});
  if(!response.ok) throw Error('HTTP '+response.status+' '+path.split('/')[1]);
  if(!binary) return response.json();
  const data=await response.arrayBuffer();
  counts.received+=data.byteLength;
  return data;
}
const elements=new Map();
const element=()=>({listeners:{},appendChild(){},setAttribute(){},classList:{toggle(){},contains(){return false;}},
  addEventListener(key,f){this.listeners[key]=f;}});
const get=id=>{if(!elements.has(id))elements.set(id,element());return elements.get(id);};
const values={processSource:original.id,processBackground:backdrop.id,processBlend:'screen'};
const context={document:{createElement:element,getElementById:get},module:{exports:{}},
  require:path=>path.endsWith('.json')?require('../plugin/star-parameters.json'):host,
  btoa,Uint16Array,setTimeout,clearTimeout};
vm.runInNewContext(fs.readFileSync(require.resolve('../plugin/star-processing.js'),'utf8'),context);
async function until(done) {
  const end=performance.now()+120000;
  while(!done() || ui.isModalBusy()){
    if(errors.length || performance.now()>end) throw Error(errors.join(', ')||'Timeout '+JSON.stringify({counts,marks}));
    await delay(5);
  }
}
async function main(){
  const ensureService=async()=>ui.serviceSession((await api('/health')).session);
  ui=context.module.exports.setup({api,ensureService,currentPage:()=>'process',value:id=>values[id],
    selectedLayer:id=>({doc,layer:id==='processSource'?original:backdrop}),isBusy:()=>busy,report(){},refresh(){},
    status(message,failed){if(failed) errors.push(message);},
    run:async (f,apply)=>{busy=true;try{const snapshot=await ui.pause(apply);await ensureService();await f(snapshot);}
      finally {busy=false;ui.resume();}},
    job(){throw Error('Unexpected extra job');}});
  get('reductionEnabled').checked=true;get('glowEnabled').checked=glow;
  get('reductionEnabled').listeners.change();
  await until(()=>preview?.basis?.key);
  mark('ready');
  if(switchTools) {
    const base={...counts};
    for(const mode of ['glow','reduction']) {
      get(mode+'Disclosure').listeners.click();
      await until(()=>preview.basis?.mode===mode || preview.basis?.mode==='joint');
      mark(mode+'Ready');
      if(mode==='glow' && preview.basis.mode==='joint') {
        const slider=get('process_glow_strength_range'),basis=preview.basis;
        slider.value=1.1;slider.listeners.input();
        await until(()=>frames===1);
        const u=1.1/basis.highValue;
        assert.equal(basis.high.opacity,35);
        assert.equal(basis.light.opacity,100*(u+basis.curve*u*(1-u)));
      }
    }
    if(preview.basis.mode==='joint') assert.deepEqual(counts,base);
    for(const key of ['uploads','posted','full']) assert.equal(counts[key],base[key]);
    assert.equal(preview.basis.image,preview.image);
  }
  const slider=get('process_reduction_strength_range'),base={...counts},start=frames;
  for(const value of [.36,.43,.51,.42,.38]){
    slider.value=value;slider.listeners.input();
    await new Promise(setImmediate);
  }
  await until(()=>frames===start+5);
  if(start) {
    const light=get('process_glow_strength_range');
    light.value=1;light.listeners.input();
    await until(()=>frames===start+6);
  }
  mark('drag');
  assert.deepEqual(counts,base);
  assert.equal(preview.basis.high.opacity,38);
  assert.equal(preview.basis.low.visible,true);
  (start?get('process_glow_strength_range'):slider).listeners.pointerup();
  await until(()=>counts.full===2 && (!glow || preview?.basis?.image===preview?.image));
  mark('refined');
  const before={...counts};
  for(const checked of [true,false]) {
    get('processOriginal').checked=checked;
    await get('processOriginal').listeners.change();
    assert.equal(preview.effect.visible,!checked);
  }
  assert.deepEqual(counts,before);
  mark('compared');
  await get('processExecute').listeners.click();
  mark('applied');
  assert.equal(doc.activeHistoryState.id,2);
  assert.equal(counts.received,before.received);
  assert.equal(counts.uploads,1);assert.equal(counts.posted,2);
  assert.deepEqual(errors,[]);
  await ui.pause();
  console.log(JSON.stringify({marks,counts,frames,lastHash,endpointHashes,client:process.version,
    joint:preview?.basis?.mode==='joint'}));
}
main().catch(error=>{console.error(error);process.exitCode=1;}).finally(()=>fs.closeSync(fd));
