'use strict';
const assert=require('node:assert/strict'),path=require('node:path'),vm=require('node:vm'),fs=require('node:fs');
let output='';
const controls=new Map();
function get(id) {
  if(!controls.has(id)) controls.set(id,{addEventListener(event,call){this[event]=call;}});
  return controls.get(id);
}
const context={module:{exports:{}},document:{getElementById:get},require:name=>{
  assert.equal(name,'uxp');
  return {storage:{localFileSystem:{getFileForSaving:async()=>{
    // Events during the dialog do not belong to the snapshot.
    get('processOriginal').change();
    return {write:async str=>{output=str;}};
  }}}};
}};
vm.runInNewContext(fs.readFileSync(path.join(process.argv[2],'p0_probe.js'),'utf8'),context);
const probe=context.module.exports;
async function main() {
  const host={async showStarBasis(s,v){assert.equal(v,.58);return true;}};
  const api=probe.watch(host,async(url,body)=>{if(body) throw Error('sensitive');return new ArrayBuffer(2);});
  probe.bind();
  await api('/health');
  get('p0Start').click();
  const id='process_reduction_strength';
  get(id+'_range').value='.58';
  probe.handled(probe.input(id));
  assert.ok(await host.showStarBasis({basis:{mode:'joint'},name:'sensitive.tif'},.58,()=>true,.5));
  probe.release(id);
  await assert.rejects(api('/images/sensitive?path=sensitive',{token:'sensitive'}),/sensitive/);
  assert.equal((await api('/jobs/sensitive/region',undefined,true)).byteLength,2);
  get('processOriginal').checked=true;
  get('processOriginal').change();
  const core={executeAsModal:job=>job({token:'sensitive'}),redrawDocument:()=>.11};
  const imaging={getPixels:()=>42,putPixels:()=>true};
  const ps=probe.nativeCalls(Object.freeze(core),Object.freeze(imaging));
  await ps.executeAsModal(async ctx=>{
    assert.equal(ctx.token,'sensitive');
    assert.equal(await ps.getPixels({name:'sensitive'}),42);
    await ps.putPixels({name:'sensitive'});
    assert.equal(await ps.redrawDocument({name:'sensitive'}),.11);
  },{commandName:'sensitive'});
  await get('p0Save').click();
  assert.ok(output);
  process.stdout.write(output);
}
main().catch(e=>{console.error(e);process.exitCode=1;});
