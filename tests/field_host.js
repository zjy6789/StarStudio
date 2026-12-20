// Load the generated modules and fixture jobs, never its Photoshop entrypoint.
const fs=require('node:fs'),assert=require('node:assert/strict');
const h=require('./star_canvas_host.js')(),doc=h.source,layer=h.original;
Object.assign(doc,{width:640,height:512,mode:'rgb',activeLayers:[layer]});
Object.assign(layer,{visible:true,opacity:100,fillOpacity:100});
h.constants.DocumentMode={RGB:'rgb'};
const source=fs.readFileSync('field.psjs','utf8');
new (require('node:vm').Script)('(async()=>{'+source+'})()');
const setup=source.slice(0,source.indexOf('try {await main();'));
const modules=new Function('require','return (async()=>{'+setup+
  'return {host,separation,control,detail,cloudResult,cloudGroup,noop};})()');

async function check() {
  const uxp={storage:{localFileSystem:{createEntryWithUrl:async()=>({})}}};
  const {host,separation,control,detail,cloudResult,cloudGroup,noop}=await modules(
    name=>name==='photoshop'?{...h.host,action:h.action}:uxp);
  host.upload=async()=>({...h.meta,width:640,height:512,id:'source'});
  host.copyOpaquePixels=async(d,l,m,check)=>check();
  const api=async(path,body,binary)=>{
    if(!binary)return;
    const key=path.split('?')[0].split('/')[2];
    const bytes=fs.readFileSync(key+'.bin');
    assert.equal(bytes.length,640*512*(key==='input'||key==='enhanced'?4:3)*2);
    return bytes.buffer.slice(bytes.byteOffset,bytes.byteOffset+bytes.byteLength);
  };
  const pair=await separation(doc,layer,api);
  assert.equal(pair.format,'640:512:16:rgb');
  assert.equal(pair.sourceID,layer.id);
  assert.equal(doc.layers[0].id,pair.starID);
  assert.equal(doc.layers[1].id,pair.backgroundID);
  const ui=detail.exports.setup({run:fn=>fn(),api,status:noop,report:noop,refresh:noop,
    selectedLayer:()=>({doc,layer}),isBusy:()=>false,ensureService:noop,job:cloudResult});
  for(const [mode,n] of [[1,2],[4,1]]) {
    control('detailMode').selectedIndex=mode;
    control('detailMode').change();
    await control('detailChoose').click();
    const tab=h.app.activeDocument;
    assert.equal(tab.id,ui.previewDocumentID());
    assert.ok(cloudGroup(tab.layers[1],n));
    await control('detailApply').click();
    assert.ok(cloudGroup(host.skyLayers(doc,layer)[0],n));
    assert.equal(h.app.activeDocument.id,doc.id);
  }
  assert.equal(host.skyLayers(doc,layer).length,3);
}
check().catch(error=>{console.error(error);process.exitCode=1;});
