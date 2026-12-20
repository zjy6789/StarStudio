const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const template = fs.readFileSync(path.join(__dirname, '../skills/starstudio-sky/scripts/photoshop.jsx'), 'utf8');

function fixture() {
  const item = (id, name, blendMode='normal') => ({
    id, name, typename:'ArtLayer', kind:'pixel', grouped:false, blendMode,
    opacity:100, fillOpacity:100, visible:true,
  });
  const folder = (id, name, layers) => ({...item(id,name,'pass'),typename:'LayerSet',layers});
  const doc = (id, name, layers) => ({
    name, id, layers, typename:'Document', width:{as:()=>200}, height:{as:()=>180},
    colorProfileType:'working', colorProfileName:'Display P3', bitsPerChannel:16, mode:'RGB',
  });
  function link(parent) {
    for (const layer of parent.layers) {
      layer.parent = parent;
      if (layer.layers) link(layer);
    }
    return parent;
  }
  const base = item(3,'原 "无星"\n天空');
  const target = link(doc(1,'目标.psd',[item(2,'星点'), folder(4,'背景副本',[base])]));
  const effect = folder(3,'云气增强 · 银河细节',[
    {...item(10,'纹理','linear'),visible:false},item(9,'明暗','linear'),
  ]);
  effect.opacity = 52;
  const source = link(doc(5,'云气增强预览 · 目标.psd',[effect]));
  const app = {documents:[target,source],activeDocument:target};
  let copies=0;
  target.duplicate = name => {
    copies++;
    const copy = link(doc(7,name,[item(11,'星点'), folder(12,'背景副本',[item(13,base.name)])]));
    app.documents.push(copy);
    return copy;
  };
  effect.duplicate = copy => {
    const inserted = folder(16,effect.name,effect.layers.map(l=>({...l})));
    inserted.opacity = effect.opacity;
    inserted.move = anchor => {
      copy.layers.shift();
      anchor.parent.layers.unshift(inserted);
      link(copy);
    };
    copy.layers.unshift(inserted);
    link(copy);
    return inserted;
  };
  const context = {
    app, ColorProfileType:{NONE:'none'}, DocumentMode:{RGB:'RGB'}, BitsPerChannelType:{SIXTEEN:16},
    LayerKind:{NORMAL:'pixel'}, BlendMode:{PASSTHROUGH:'pass', LINEARLIGHT:'linear', NORMAL:'normal'},
    ElementPlacement:{PLACEBEFORE:0, PLACEATBEGINNING:1},
  };
  const request = {mode:'transfer',document:1,documentName:target.name,source:5,sourceName:source.name,
    groupKey:'0',groupID:effect.id,groupName:effect.name,anchorKey:'1.0',anchorID:base.id,anchorName:base.name};
  const run = (params=request) => JSON.parse(vm.runInNewContext(
    template.replace('/* STARSTUDIO_REQUEST */null',()=>JSON.stringify(params)),context));
  return {app, source, target, base, effect, request, run, copies:()=>copies};
}

test('inspect returns escaped names and document-scoped layer keys without writes',()=>{
  const f=fixture();
  f.target.layers[1].opacity=0;
  const reply=f.run({mode:'inspect',document:1});
  assert.equal(reply.result.layers[2].name,f.base.name);
  assert.equal(reply.result.layers[2].key,'1.0');
  assert.equal(reply.result.layers[2].effective,false);
  assert.equal(reply.result.active,1);
  assert.equal(f.copies(),0);
});

test('transfer inserts one effect group into an unsaved nested copy only',()=>{
  const f=fixture(), reply=f.run();
  assert.deepEqual([reply.ok,reply.result.id,reply.result.saved],[true,7,false]);
  const nested=f.app.activeDocument.layers[1];
  assert.equal(nested.layers[0].opacity,52);
  assert.equal(nested.layers[0].layers[0].visible,false);
  assert.equal(nested.layers[1].name,f.base.name);
  assert.equal(f.target.layers[1].layers.length,1);
  assert.equal(f.source.layers.length,1);
  assert.equal(f.copies(),1);
});

test('copy does not transfer or save',()=>{
  const f=fixture(), result=f.run({mode:'copy',document:1,documentName:f.target.name});
  assert.equal(result.ok,true);
  assert.equal(result.result.saved,false);
  assert.equal(f.app.activeDocument.layers[1].layers.length,1);
});

for (const [label,alter] of Object.entries({
  'inactive document':f=>{f.app.activeDocument=f.source;},
  'renamed target':f=>{f.target.name='新名字';},
  'target preview':f=>{f.target.name=f.request.documentName='星点加工预览 · 照片';},
  'changed source':f=>{f.request.source=4;},
  'swapped layer':f=>{f.base.id=24;},
  'changed group':f=>{f.request.groupID=888;},
  'different ICC':f=>{f.source.colorProfileName='sRGB';},
  'untagged documents':f=>{f.source.colorProfileType=f.target.colorProfileType='none';},
  'different geometry':f=>{f.source.width.as=()=>198;},
  'hidden parent':f=>{f.target.layers[1].opacity=0;},
  'adjustment base':f=>{f.base.kind='curves';},
  'clipped target':f=>{f.base.grouped=true;},
  'clipping chain':f=>{f.base.parent.layers.unshift({id:98,typename:'ArtLayer',grouped:true});f.request.anchorKey='1.1';},
  'duplicate group':f=>{f.base.parent.layers.push({id:29,name:f.effect.name});},
  'different mode':f=>{f.effect.layers[0].blendMode='screen';},
})) test(`refuse ${label} before duplicating`,()=>{
  const f=fixture();
  alter(f);
  const answer=f.run();
  assert.equal(answer.ok,false);
  assert.equal(f.copies(),0);
  assert.equal(f.app.documents.length,2);
});
