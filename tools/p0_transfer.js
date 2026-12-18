// Driven by p0_transfer.py. The token never appears on the command line.
const {createHash}=require('node:crypto');
const {width,height,port,token,key,expected,rounds}=JSON.parse(require('node:fs').readFileSync(0,'utf8'));
const step=Math.min(512,Math.floor(32*1024*1024/(width*4*4)));
async function trial(format) {
  const hash=createHash('sha256');
  let bytes=0,fetchMs=0,conversionMs=0;
  for(let y=0;y<height;y+=step) {
    const rows=Math.min(step,height-y);
    const start=performance.now();
    const query='?y='+y+'&rows='+rows+(format==='u16'?'&format=u16':'');
    const response=await fetch('http://127.0.0.1:'+port+'/images/'+key+query,
      {headers:{'X-Star-Token':token},redirect:'error'});
    if(!response.ok) throw Error('HTTP '+response.status);
    const buffer=await response.arrayBuffer();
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
  for(let i=0;i<rounds;i++) {
    for(const format of (i%2?['u16','f32']:['f32','u16'])) runs.push(await trial(format));
  }
  console.log(JSON.stringify({client:process.version,width,height,step,runs}));
})().catch(e=>{console.error(e.message);process.exitCode=1;});
