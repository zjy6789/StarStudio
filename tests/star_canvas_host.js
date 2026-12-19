const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');

function setup(size=16) {
  let nextID=10;
  const operations=[],writes=[],history=[];
  const constants={BitsPerChannelType:{EIGHT:8,SIXTEEN:16,THIRTYTWO:32},
    LayerKind:{NORMAL:'pixel',SMARTOBJECT:'smartObject'},
    BlendMode:{NORMAL:'normal',LIGHTEN:'lighten',SCREEN:'screen',COLORDODGE:'colorDodge',LINEARDODGE:'linearDodge',LIGHTERCOLOR:'lighterColor',LINEARLIGHT:'linearLight',PASSTHROUGH:'passThrough'},
    ElementPlacement:{PLACEBEFORE:'placeBefore',PLACEAFTER:'placeAfter'}};
  const app={documents:[],activeDocument:null},action={batchPlay:async()=>[{colorSettings:{RGBBlendGamma:false}}]};
  function layer(doc,name,kind='pixel') {
    const item={id:nextID++,name,kind,visible:false,opacity:75,blendMode:'normal',
      delete:async()=>{
        assert.ok(doc.layers.length>1,'Photoshop refuses to delete the last layer');operations.push('delete');
        const layers=doc.layers.find(group=>group.layers?.includes(item))?.layers || doc.layers;
        // Photoshop's DOM removes the group container but promotes its children.
        layers.splice(layers.indexOf(item),1,...(item.layers || []));
      },
      duplicate:async target=>{
        operations.push('copyLayer');
        const copy=clone(target,item);
        target.layers.unshift(copy);app.activeDocument=target;return copy;
      },
      sendToBack:()=>{doc.layers.splice(doc.layers.indexOf(item),1);doc.layers.push(item);},
      move:(relative,where)=>{
        operations.push('move');assert.ok(['placeBefore','placeAfter'].includes(where));
        const source=item.parent?.layers || doc.layers;
        source.splice(source.indexOf(item),1);
        const layers=doc.layers.find(group=>group.layers?.includes(relative))?.layers || doc.layers;
        layers.splice(layers.indexOf(relative)+(where==='placeAfter'?1:0),0,item);
        item.parent=relative.parent;
      }};
    return item;
  }
  function clone(doc,item) {
    const {name,kind,visible,opacity,blendMode,isClippingMask}=item;
    const copy=Object.assign(layer(doc,name,kind),{visible,opacity,blendMode,isClippingMask});
    if(item.layers)copy.layers=item.layers.map(child=>clone(doc,child));
    return copy;
  }
  function document(name) {
    const doc={id:nextID++,name,width:2048,height:8,bitsPerChannel:size,profile:'Unregistered embedded ICC',layers:[],activeHistoryState:{id:1},
      createLayer:async options=>{const fresh=layer(doc,options.name);doc.layers.unshift(fresh);app.activeDocument=doc;return fresh;},
      createLayerGroup:async options=>{
        const group=layer(doc,options.name,'group');group.layers=Array.from(options.fromLayers);
        group.parent=group.layers[0].parent;
        const siblings=group.parent?.layers || doc.layers;
        const where=Math.min(...group.layers.map(item=>siblings.indexOf(item)));
        assert.ok(where>=0,'group members must be siblings');
        for(const item of group.layers)siblings.splice(siblings.indexOf(item),1);
        group.blendMode=options.blendMode;group.visible=true;group.opacity=options.opacity??100;siblings.splice(where,0,group);return group;
      },
      duplicateLayers:async(items,target)=>{
        const copies=items.map(l=>clone(target,l));
        if(target===doc && items[0].parent) {
          const parent=items[0].parent;
          for(const copy of copies)copy.parent=parent;
          parent.layers.splice(parent.layers.indexOf(items[0]),0,...copies);
        } else target.layers.unshift(...copies);
        return [original]; // Photoshop can return the source selection instead of the copies.
      },
      duplicate:async(name,merged)=>{
        operations.push('copyDocument');assert.equal(merged,true);
        const copy=document(name);copy.width=doc.width;copy.height=doc.height;
        copy.layers.push(layer(copy,'copied composite'));app.activeDocument=copy;return copy;
      },
      closeWithoutSaving:async()=>{operations.push('closeDocument');app.documents.splice(app.documents.indexOf(doc),1);}};
    app.documents.push(doc);return doc;
  }
  const source=document('source'),original=layer(source,'stars','smartObject'),backdrop=layer(source,'background');
  source.layers.push(original,backdrop);app.activeDocument=source;
  const core={executeAsModal:async action=>action({isCancelled:false,hostControl:{
    suspendHistory:async({documentID})=>{
      const doc=app.documents.find(d=>d.id===documentID);
      const snapshot={doc,layers:doc.layers.slice(),properties:doc.layers.map(l=>({...l}))};history.push(snapshot);return snapshot;
    },
    resumeHistory:async(snapshot,commit)=>{
      operations.push(commit===false?'rollback':'commit');
      if(commit!==false) snapshot.doc.activeHistoryState.id++;
      if(commit===false){snapshot.doc.layers=snapshot.layers;for(let i=0;i<snapshot.layers.length;i++)Object.assign(snapshot.layers[i],snapshot.properties[i]);}
    }
  }})};
  const imaging={getPixels:async()=>{throw new Error('Native composition must not read pixels.');},
    createImageDataFromBuffer:async(raw,options)=>{
      assert.equal(options.colorProfile,'');assert.equal(options.fullRange,true);
      return {raw,options,dispose:()=>{operations.push('dispose');}};
    },putPixels:async options=>{writes.push(options);}};
  const context={require:()=>({app,core,imaging,constants,action}),module:{exports:{}},Float32Array,Uint8Array,Uint16Array};
  vm.runInNewContext(fs.readFileSync(require.resolve('../plugin/host.js'),'utf8'),context);
  const host=context.module.exports;
  let reads=0;
  const api=async(path)=>{
    reads++;
    const rows=Number(new URL('http://localhost'+path).searchParams.get('rows'));
    const buffer=new Float32Array(source.width*rows*4);
    buffer.set(size===32?[-.125,.375,1.5,.5]:[.125,.375,.75,.5]);
    return buffer.buffer;
  };
  const meta={docID:source.id,layerID:original.id,width:source.width,height:source.height,size,components:4,colorSpace:'RGB',profile:source.profile};
  const background={doc:source,layer:backdrop,key:'history0'};
  const result={image:'processed',width:source.width,height:source.height,components:4};
  function visible(id,items=source.layers,shown=true) {
    for(const item of items) {const active=shown&&item.visible&&item.opacity!==0;if(item.id===id)return active;
      if(item.layers){const found=visible(id,item.layers,active);if(found!==undefined)return found;}}
  }
  return {host,app,action,constants,source,original,backdrop,document,layer,meta,background,result,api,operations,writes,history,visible,reads:()=>reads};
}

module.exports=setup;
