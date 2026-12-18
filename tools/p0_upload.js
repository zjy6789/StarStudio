// Node only. Use host.upload as written. Photoshop's pixel acquisition is simulated.
const fs=require('node:fs'),vm=require('node:vm');
const {width,height,input,offset,port,token,rounds}=JSON.parse(fs.readFileSync(0,'utf8'));
const doc={width,height,mode:'rgb',bitsPerChannel:16,id:1,activeHistoryState:{id:7}};
const layer={id:2,boundsNoEffects:{top:0,left:0,bottom:height,right:width}};
const fd=fs.openSync(input,'r');
const constants={DocumentMode:{RGB:'rgb'},BitsPerChannelType:{SIXTEEN:16}};
let row,modal=false;
const core={executeAsModal:async f=>{modal=true;try{return await f({});}finally{modal=false;}}};
const imaging={getPixels:async({sourceBounds})=>{
  const t=performance.now();
  const rows=sourceBounds.bottom-sourceBounds.top;
  const data=new Uint16Array(rows*width*4);
  const pixels=new Uint16Array(rows*width*3);
  if(fs.readSync(fd,pixels,0,pixels.byteLength,offset+sourceBounds.top*width*6)!==pixels.byteLength)
    throw Error('Short fixture read');
  for(let i=0,j=0;i<pixels.length;) {
    data[j++]=pixels[i++];data[j++]=pixels[i++];data[j++]=pixels[i++];data[j++]=65535;
  }
  row.mockReadMs+=performance.now()-t;
  return {sourceBounds,level:0,imageData:{width,height:rows,components:4,hasAlpha:true,getData:async()=>data,dispose(){}}};
}};
const context={module:{exports:{}},require:()=>({core,constants,imaging}),Uint16Array,Float32Array};
vm.runInNewContext(fs.readFileSync(require.resolve('../plugin/host.js'),'utf8'),context);
async function api(path,body,binary,method) {
  if(modal) throw Error('POST inside PS modal');
  const t=performance.now(),block=body instanceof ArrayBuffer;
  const response=await fetch('http://127.0.0.1:'+port+path,{
    method:method||'POST',headers:{'X-Star-Token':token},redirect:'error',body:block?body:JSON.stringify(body)});
  if(!response.ok) throw Error('HTTP '+response.status);
  const data=await response.json();
  row.fetchMs+=performance.now()-t;
  if(block){row.bytes+=body.byteLength;row.stripes++;}
  return data;
}
(async()=>{
  const runs=[];
  for(let i=0;i<rounds;i++) for(const format of (i%2?['u16','f32']:['f32','u16'])) {
    row={format,bytes:0,stripes:0,mockReadMs:0,fetchMs:0};
    const snapshot=format==='f32'?null:{history:7,current:()=>true};
    const t=performance.now();
    const {id}=await context.module.exports.upload(doc,layer,api,()=>{},snapshot);
    row.totalMs=performance.now()-t-row.mockReadMs;
    row.conversionMs=row.totalMs-row.fetchMs;
    runs.push({...row});
    await api('/images/'+id,undefined,false,'DELETE');
  }
  console.log(JSON.stringify({client:process.version,width,height,runs}));
})().catch(e=>{console.error(e.message);process.exitCode=1;}).finally(()=>fs.closeSync(fd));
