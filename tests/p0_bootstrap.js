// Execute the generated copy, with no Photoshop, settings, launcher or external requests.
const fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
const assert=require('node:assert/strict');
const {setTimeout:delay}=require('node:timers/promises');
const root=process.argv[2];
const config=JSON.parse(fs.readFileSync(path.join(root,'bridge.json'),'utf8'));
const elements=new Map(),requests=[],errors=[],modules=new Map();
function element() {
  const names=new Set(),listeners=new Map();
  return {selectedIndex:0,checked:false,value:'',style:{},parentElement:{style:{}},
    classList:{add:n=>names.add(n),remove:n=>names.delete(n),contains:n=>names.has(n),
      toggle:(n,on)=>on?names.add(n):names.delete(n)},
    querySelector:()=>element(),appendChild(){},setAttribute(){},removeAttribute(){},listeners,
    addEventListener(n,f){if(!listeners.has(n))listeners.set(n,[]);listeners.get(n).push(f);}};
}
function get(id) {
  if(!elements.has(id)) elements.set(id,element());
  return elements.get(id);
}
const ps={app:{documents:[],activeDocument:null},constants:{BitsPerChannelType:{}},core:{},imaging:{},action:{}};
const document={getElementById:get,createElement:element,addEventListener(){},querySelectorAll:()=>[]};
async function onlyHealth(url,opts) {
  assert.equal(url,config.url+'/health');
  assert.equal(opts.headers['X-Star-Token'],config.token);
  const reply=await fetch(url,{...opts,redirect:'error'});
  requests.push(reply.status);
  return reply;
}
function load(name) {
  if(name==='photoshop') return ps;
  if(name==='uxp') return {storage:{localFileSystem:{}}};
  if(modules.has(name)) return modules.get(name);
  const file=path.join(root,name),source=fs.readFileSync(file,'utf8');
  if(file.endsWith('.json')) return JSON.parse(source);
  const context={require:load,module:{exports:{}},document,btoa,setTimeout,clearTimeout,setInterval(){},
    ArrayBuffer,console:{error:e=>errors.push(String(e))},fetch:onlyHealth};
  vm.runInNewContext(source,context,{filename:name});
  modules.set(name,context.module.exports);
  return context.module.exports;
}
async function run() {
  load('./main.js');
  for(let i=0;i<60 && !requests.length && !errors.length;i++) await delay(25);
  assert.deepEqual(errors,[]);
  assert.deepEqual(requests,[200]);
  assert.ok(get('processPage').classList.contains('active'));
  assert.equal(get('p0Start').listeners.get('click').length,1);
  assert.equal(get('process_reduction_strength_range').listeners.get('input').length,1);
}
run().catch(error=>{console.error(error);process.exitCode=1;});
