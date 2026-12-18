// Driven by p0_transfer.py. The token never appears on the command line.
const {createHash}=require('node:crypto');
const {width,height,port,token,key,expected,expectedRGB,rounds}=JSON.parse(require('node:fs').readFileSync(0,'utf8'));
const step=Math.min(512,Math.floor(32*1024*1024/(width*4*4)));
const host={module:{exports:{}},require:()=>({}),Uint16Array};
require('node:vm').runInNewContext(require('node:fs').readFileSync(require.resolve('../plugin/host.js'),'utf8'),host);
async function download(path) {
  const response=await fetch('http://127.0.0.1:'+port+path,
    {headers:{'X-Star-Token':token},redirect:'error'});
  if(!response.ok) throw Error('HTTP '+response.status);
  return response.arrayBuffer();
}
async function packed(rgb16) {
  const start=performance.now();
  const bands=await host.readStarResult({image:key,packed16:true,rgb16},
    {width,height,size:16,components:4,starEncoding:'black'},download,()=>true);
  const totalMs=performance.now()-start;
  const hash=createHash('sha256');
  for(const band of bands) hash.update(band);
  const digest=hash.digest('hex');
  if(digest!==(rgb16?expectedRGB:expected)) throw Error('Host reader changed 16-bit pixels');
  return {format:rgb16?'host-rgb16':'host-u16',bytes:width*height*(rgb16?6:8),
    fetchMs:totalMs,conversionMs:0,totalMs,sha256:digest};
}
async function trial(format) {
  if(format.startsWith('host-')) return packed(format==='host-rgb16');
  const hash=createHash('sha256');
  let bytes=0,fetchMs=0,conversionMs=0;
  for(let y=0;y<height;y+=step) {
    const rows=Math.min(step,height-y);
    const start=performance.now();
    const query='?y='+y+'&rows='+rows+(format==='u16'?'&format=u16':'');
    const buffer=await download('/images/'+key+query);
    const downloaded=performance.now();
    let raw;
    if(format==='f32') {
      const floats=new Float32Array(buffer);
      raw=new Uint16Array(floats.length);
      for(let i=0;i<raw.length;i++) raw[i]=Math.round(floats[i]*65535);
    } else raw=new Uint16Array(buffer);
    conversionMs+=performance.now()-downloaded;
    fetchMs+=downloaded-start;
    bytes+=buffer.byteLength;
    if(raw.length!==width*rows*4) throw Error('Wrong stripe size');
    hash.update(raw);
  }
  const digest=hash.digest('hex');
  if(digest!==expected) throw Error('Transferred RGBA16 pixels differ');
  return {format,bytes,fetchMs,conversionMs,totalMs:fetchMs+conversionMs,sha256:digest};
}
(async()=>{
  const runs=[];
  const formats=['f32','u16'];
  if(width*height*8<=200*1024*1024) formats.push('host-u16','host-rgb16');
  for(let i=0;i<rounds;i++) {
    for(const format of (i%2?formats.slice().reverse():formats)) runs.push(await trial(format));
  }
  console.log(JSON.stringify({client:process.version,width,height,step,runs}));
})().catch(e=>{console.error(e.message);process.exitCode=1;});
