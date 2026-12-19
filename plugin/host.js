const { app, core, imaging, constants, action } = require('photoshop');

function layers(doc) {
  const result = [];
  function walk(items, prefix, parent='', archived=false) {
    for (const layer of items) {
      if (layer.layers && layer.layers.length) {
        const name=layer.name;
        walk(layer.layers, prefix + name + ' / ', name, archived || name.endsWith(' · 保留原层（不参与合成）') && layer.opacity===0);
      } else if (layer.kind === constants.LayerKind.NORMAL || layer.kind === constants.LayerKind.SMARTOBJECT) {
        const leaf=layer.name;
        const label=(archived?'[保留] ':'')+leaf+(parent && parent!==leaf && !archived?' · '+parent:'');
        result.push({ id: layer.id, name: prefix + leaf, label, layer, archived });
      }
    }
  }
  walk(doc.layers, '');
  return result;
}

function documentInfo(doc=app.activeDocument) {
  if (!app.documents.length) throw new Error('请先打开一张照片。');
  if (doc.mode !== constants.DocumentMode.RGB && doc.mode !== constants.DocumentMode.GRAYSCALE) {
    throw new Error('请使用 RGB 或灰度文档。');
  }
  return doc;
}

async function upload(doc, layer, api, report, snapshot=null) {
  const width = doc.width, height = doc.height;
  const size = doc.bitsPerChannel === constants.BitsPerChannelType.EIGHT ? 8 : doc.bitsPerChannel === constants.BitsPerChannelType.SIXTEEN ? 16 : 32;
  const n = doc.mode === constants.DocumentMode.RGB ? 3 : 1;
  const components = n + 1;
  // Star processing and separation read a specific revision in short modal calls. Other
  // callers already own a modal and continue to use the float protocol.
  const request={width,height,components};
  if(snapshot && size===16) request.upload16=true;
  const {id,upload16}=await api('/images',request);
  const packed=request.upload16 && upload16===true;
  function check(context) {
    if(context?.isCancelled) throw new Error('用户取消了操作。');
    if(snapshot && (!snapshot.current() || doc.activeHistoryState.id!==snapshot.history)) {
      const error=new Error('来源已变化，已停止读取图层。');error.stale=true;throw error;
    }
  }
  try {
  const bounds = layer.boundsNoEffects;
  const left = Math.max(0, Math.floor(bounds.left)), right = Math.min(width, Math.ceil(bounds.right));
  const top = Math.max(0, Math.floor(bounds.top)), bottom = Math.min(height, Math.ceil(bounds.bottom));
  if (right <= left || bottom <= top) throw new Error('所选图层在画布内没有像素。');
  let profile = '';
  const rowsPerBlock = Math.min(512, Math.max(1, Math.floor((packed?32:8)*1024*1024/(width*components*4))));
  for (let y=0; y<height; y+=rowsPerBlock) {
    check();
    const rows = Math.min(rowsPerBlock, height-y);
    let data,opaque=false;
    const t = Math.max(y, top), b = Math.min(y+rows, bottom);
    async function read(context) {
      check(context);
      const options={documentID:doc.id,layerID:layer.id,
        sourceBounds:{left,top:t,right,bottom:b},componentSize:size,applyAlpha:false};
      if(snapshot) options.historyStateID=snapshot.history;
      const pixels = await imaging.getPixels(options);
      try {
        const info = pixels.imageData;
        profile = info.colorProfile;
        const raw = await info.getData({chunky:true, fullRange:true});
        const divisor = packed ? 1 : size===8 ? 255 : size===16 ? 65535 : 1;
        const actual = pixels.sourceBounds;
        if(snapshot && (pixels.level!==0 || actual.left<left || actual.top<t ||
           actual.left+info.width>right || actual.top+info.height>b || info.components!==(info.hasAlpha?components:n) ||
           raw.length!==info.width*info.height*info.components || raw.BYTES_PER_ELEMENT*8!==size))
          throw new Error('星点读取的像素范围或位深不符。');
        if(packed && actual.left===0 && actual.top===y && info.width===width && info.height===rows) {
          // Preserve all PS16 codes. Only omit alpha on a fully covered band.
          opaque=!info.hasAlpha;data=raw.slice();return;
        }
        data=packed?new Uint16Array(width*rows*components):new Float32Array(width*rows*components);
        if (actual.left===0 && info.width===width && info.components===(info.hasAlpha?components:n)) {
          const offset=(actual.top-y)*width*components;
          if(info.hasAlpha) {
            if(packed || size===32) data.set(raw,offset);
            else for(let i=0;i<raw.length;i++) data[offset+i]=raw[i]/divisor;
          } else {
            for(let src=0,dst=offset;src<raw.length;src+=n,dst+=components) {
              for(let c=0;c<n;c++) data[dst+c]=raw[src+c]/divisor;
              data[dst+n]=packed?65535:1;
            }
          }
        } else {
        for (let yy=0; yy<info.height; yy++) for (let xx=0; xx<info.width; xx++) {
          const src = (yy*info.width+xx)*info.components;
          const dst = ((actual.top-y+yy)*width+actual.left+xx)*components;
          for (let c=0; c<n; c++) data[dst+c] = raw[src+c]/divisor;
          data[dst+n] = info.hasAlpha ? raw[src+n]/divisor : packed?65535:1;
        }
        }
      } finally { pixels.imageData.dispose(); }
    }
    if(t>=b) data=packed?new Uint16Array(width*rows*components):new Float32Array(width*rows*components);
    else if(snapshot) await core.executeAsModal(read,{commandName:snapshot.commandName || '读取星点图层'});
    else await read();
    check();
    const format=packed?'&format=u16'+(opaque?'&opaque=1':''):'';
    await api('/images/'+id+'?y='+y+'&rows='+rows+format,data.buffer);
    report((y+rows)/height);
  }
  check();
  return {id, width, height, components, size, profile, colorSpace:n===3?'RGB':'Grayscale', docID:doc.id, layerID:layer.id, name:layer.name};
  } catch(error) {
    try {await api('/images/'+id,undefined,false,'DELETE');} catch(cleanup) {console.error(cleanup);}
    throw error;
  }
}

function writeRows(meta) {
  // Fewer native writes, bounded below the bridge's 64 MiB float-block limit.
  return Math.min(512, Math.max(1, Math.floor(32*1024*1024/(meta.width*meta.components*4))));
}

async function readStripes(height,step,fetchStripe) {
  // Let one stripe travel while the bridge packs the next. Drain both
  // requests before the controller can release the shared result.
  let next=0,failed=null,stopped=false;
  async function read() {
    try {
      while(!failed && !stopped && next<height) {
        const y=next;
        next+=step;
        if(!await fetchStripe(y,Math.min(step,height-y))) stopped=true;
      }
    } catch(error) {
      if(!failed) failed=error || new Error('星点结果读取失败。');
    }
  }
  await Promise.all([read(),read()]);
  if(failed) throw failed;
  return !stopped;
}

async function readStarResult(result, meta, api, isCurrent) {
  // Only negotiate for PS16 output. Retain no response buffers after the
  // write finishes. Larger images keep the bounded streaming path.
  if(result?.packed16!==true || meta.size!==16 || meta.starEncoding==='signed' ||
     meta.width*meta.height*meta.components*2>200*1024*1024) return null;
  const bands=[],step=writeRows(meta);
  const rgb=result.rgb16===true && meta.components===4 && meta.starEncoding==='black';
  if(rgb) bands.components=3;
  await readStripes(meta.height,step,async(y,rows)=>{
    if(!isCurrent()) throw Object.assign(new Error('预览设置已更新。'),{stale:true});
    const buffer=await api('/images/'+result.image+'?y='+y+'&rows='+rows+'&format='+(rgb?'rgb16':'u16'),undefined,true);
    if(buffer.byteLength!==meta.width*rows*(bands.components || meta.components)*2) throw Error('星点结果数据长度不符，请检查后台版本。');
    bands[y/step]=new Uint16Array(buffer);
    return true;
  });
  return bands;
}

async function write(doc, key, meta, name, api, report, context, existingLayer, bands) {
  const layer = existingLayer || await doc.createLayer({name});
  const rowsPerBlock = writeRows(meta);
  // Keep the RGBA stripe geometry even when the bridge omitted uniform alpha.
  if(bands?.components===3) meta={...meta,components:3};
  for (let y=0; y<meta.height; y+=rowsPerBlock) {
    if (context.isCancelled) throw new Error('用户取消了操作。');
    const rows = Math.min(rowsPerBlock, meta.height-y);
    let raw;
    if(bands) {
      raw=bands[y/rowsPerBlock];
      // Keep the full-range reference independent of PS16 conversion.
      if(meta.basisChanges) raw=raw.slice();
    } else if(meta.weights || meta.packed16) {
      const format=meta.components===3?'rgb16':'u16';
      raw=new Uint16Array(await api('/images/'+key+'?y='+y+'&rows='+rows+'&format='+format,undefined,true));
      if(raw.length!==meta.width*rows*meta.components) throw Error('图像块数据长度不符。');
    }
    else {
      const response = await api('/images/'+key+'?y='+y+'&rows='+rows, undefined, true);
      const floats = new Float32Array(response);
      raw = floats;
      if (meta.size===8 || meta.size===16) {
        raw = meta.size===8 ? new Uint8Array(floats.length) : new Uint16Array(floats.length);
        const multiplier = meta.size===8?255:65535;
        for (let i=0; i<raw.length; i++) raw[i] = Math.round(floats[i]*multiplier);
      }
    }
    if(meta.opaque && meta.components%2===0) {
      raw=raw.slice();
      const alpha=meta.size===8?255:meta.size===16?65535:1;
      for(let i=meta.components-1;i<raw.length;i+=meta.components)raw[i]=alpha;
    }
    await putBand(doc,layer,meta,raw,y,rows);
    report((y+rows)/meta.height);
  }
  return layer;
}

async function putBand(doc,layer,meta,raw,y,rows,left=0,replace=y===0) {
  const imageData=await imaging.createImageDataFromBuffer(raw,{
    width:meta.width,height:rows,components:meta.components,colorSpace:meta.colorSpace,
    // Inherit the document's ICC, including profiles unavailable by name.
    colorProfile:'',fullRange:true});
  try {await imaging.putPixels({documentID:doc.id,layerID:layer.id,imageData,replace,targetBounds:{left,top:y}});}
  finally {imageData.dispose();}
}

// Normal opacity interpolates document RGB values only when Photoshop's
// optional gamma-corrected blending is off. Never change the user's setting.
async function documentBlending() {
  try {
    const [settings]=await action.batchPlay([{_obj:'get',_target:[{_property:'colorSettings'},
      {_ref:'application',_enum:'ordinal',_value:'targetEnum'}],_options:{dialogOptions:'silent'}}],{});
    return settings.colorSettings?.RGBBlendGamma===false;
  } catch(_) {return false;}
}

// Only a disposable Photoshop preview may host interpolation layers.
// Fetch outside executeAsModal. Two packed RGB16 images fit within 300 MiB
// for the 24 MP case. Larger images keep the regular full-precision path.
async function readStarBasis(image,meta,api,isCurrent,neutral=false,exact=null,alternate=null) {
  const {width,height}=meta;
  if(meta.size!==16 || meta.components!==4 || width*height*12>300*1024*1024 ||
     !isCurrent() || !await documentBlending()) return null;
  const step=Math.min(512,Math.floor(2000000/width)),bands=[[],[]];
  const query=alternate?'&mode='+alternate:'';
  if(exact) {
    const stripe=writeRows(meta),rgb=exact.components===3;
    for(let y=0;y<height;y+=stripe) {
      if(!isCurrent()) return null;
      const rows=Math.min(stripe,height-y),count=width*rows,src=exact[y/stripe];
      const buffer=await api('/star-basis/'+image+'?end=changes&y='+y+'&rows='+rows+query,undefined,true);
      if(!isCurrent() || src?.length!==count*(rgb?3:4) || buffer.byteLength<4) return null;
      const n=new Uint32Array(buffer,0,1)[0];
      if(n===0xffffffff && buffer.byteLength===4) {
        exact.length=0;bands[0].length=0;bands[1].length=0;
        return readStarBasis(image,meta,api,isCurrent,neutral,null,alternate);
      }
      if(n>count || buffer.byteLength!==4+16*n) return null;
      const ids=new Uint32Array(buffer,4),values=new Uint16Array(buffer,4);
      const low=rgb?src:new Uint16Array(count*3);
      if(!rgb) for(let i=0,j=0;i<src.length;i+=4) {
        low[j++]=src[i];low[j++]=src[i+1];low[j++]=src[i+2];
      }
      exact[y/stripe]=null;
      // Reduction without glow has a native zero endpoint. Only rebuild
      // the high layer in that case, using the exact buffer for its base.
      const high=neutral?low:low.slice();
      let prior=-1;
      for(let i=0;i<n;i++) {
        const index=ids[i*4],offset=index*3,from=i*8+2;
        if(index<=prior || index>=count) return null;
        prior=index;
        for(let c=0;c<3;c++) {
          if(!neutral) low[offset+c]=values[from+c];
          high[offset+c]=values[from+c+3];
        }
      }
      if(!neutral) bands[0].push({y,rows,raw:low});
      bands[1].push({y,rows,raw:high});
    }
    if(neutral) bands[0]=null;
    return bands;
  }
  if(neutral) bands[0]=null;
  for(let end=neutral?1:0;end<=1;end++) {
    const complete=await readStripes(height,step,async(y,rows)=>{
      if(!isCurrent()) return false;
      const buffer=await api('/star-basis/'+image+'?end='+end+'&y='+y+'&rows='+rows+query,undefined,true);
      if(!isCurrent() || buffer.byteLength!==width*rows*6) return false;
      bands[end][y/step]={y,rows,raw:new Uint16Array(buffer)};
      return true;
    });
    if(!complete) return null;
  }
  return bands;
}

async function copyStarPixels(doc,layer,meta,check) {
  // For strength zero the bridge confirmed opaque RGB16. Read the same
  // pixels as upload rather than duplicating the source layer's styling.
  const step=writeRows(meta);
  for(let y=0;y<meta.height;y+=step) {
    check();
    const rows=Math.min(step,meta.height-y);
    const p=await imaging.getPixels({documentID:meta.docID,layerID:meta.layerID,componentSize:16,applyAlpha:false,
      sourceBounds:{left:0,top:y,right:meta.width,bottom:y+rows}});
    const imageData=p.imageData;
    try {
      if(p.level!==0 || p.sourceBounds.left!==0 || p.sourceBounds.top!==y ||
         imageData.width!==meta.width || imageData.height!==rows || imageData.componentSize!==16)
        throw Error('星点原始像素与上传范围不符。');
      check();
      await imaging.putPixels({documentID:doc.id,layerID:layer.id,imageData,replace:y===0,targetBounds:{left:0,top:y}});
    } finally {imageData.dispose();}
  }
}

function visibilitySteps(doc,previous) {
  // Photoshop can include an eye toggle in undo history. Inspect the whole
  // interval, never just the last action, before resuming a manual A/B swap.
  if(!doc.historyStates) return false;
  const steps=Array.from(doc.historyStates),start=steps.findIndex(s=>s.id===previous);
  const end=steps.findIndex(s=>s.id===doc.activeHistoryState.id);
  return start>=0 && end>start && end===steps.length-1 &&
    steps.slice(start+1).every(s=>!s.snapshot && /^(图层可见性|圖層可見性|Layer Visibility)$/i.test(s.name));
}

function ownsStarPreview(state,doc,updating=false) {
  // Never close, rewind, or export from a manually changed tab. Only an
  // ordinary render can rejoin a visibility-only comparison of our two layers.
  const {basis,original,effect,backdrop}=state;
  if(state.docID!==doc.id || doc.id===state.sourceDocID || doc.path) return false;
  const history=basis?.history ?? state.history;
  const quick=!!basis?.visible;
  const comparison=updating && !quick && original && effect && original.visible!==effect.visible;
  if(history!==doc.activeHistoryState.id && !(comparison && visibilitySteps(doc,history))) return false;
  if(backdrop && !backdrop.visible) return false;
  if(state.skyVisibility && visibilityOf(backdrop.layers)!==state.skyVisibility) return false;
  if(!comparison && original && original.visible!==!state.image) return false;
  if(!comparison && effect && effect.visible!==(!!state.image && !quick)) return false;
  if(basis?.group && basis.group.visible!==quick) return false;
  if((quick || basis?.light) && (!basis.high.visible || (basis.low && !basis.low.visible) ||
     (basis.light && !basis.light.visible))) return false;
  return !basis?.region || basis.region.visible;
}

async function removePreviewGroup(group) {
  // Photoshop's DOM can ungroup rather than discard children. Only used
  // on temporary groups in an owned preview document.
  for(const layer of Array.from(group.layers)) {
    if(layer.layers) await removePreviewGroup(layer);
    else await layer.delete();
  }
  await group.delete();
}

async function installStarBasis(state,key,bands,meta,isCurrent,mode='reduction',unlitKey=null) {
  const doc=app.activeDocument;
  const gray=meta.starEncoding==='gray' && mode!=='joint';
  if(!isCurrent() || !doc || doc.id!==state.docID || doc.id===meta.docID || state.sourceDocID!==meta.docID ||
     doc.width!==meta.width || doc.height!==meta.height || doc.bitsPerChannel!==constants.BitsPerChannelType.SIXTEEN ||
     state.blend!==(gray?'linearLight':'screen') || !state.image || !ownsStarPreview(state,doc)) return null;
  const joint=mode==='joint',label=joint?'缩星与辉光':mode==='glow'?'辉光':'缩星';
  const refresh=joint && bands[0]===null;
  if(refresh && (!state.basis || state.basis.visible || state.basis.region ||
     !(state.basis.key===key && state.basis.light || unlitKey && state.basis.unlitKey===unlitKey))) return null;
  const basis=await transaction(doc,'准备'+label+'快速预览',async context=>{
    function check() {
      if(context.isCancelled || !isCurrent() || app.activeDocument?.id!==doc.id)
        throw new Error('已停止准备快速预览。');
    }
    check();
    const effect=doc.layers.find(l=>l.id===state.effectID);
    if(!effect?.visible || (state.backgroundLayerID && !doc.layers.some(l=>l.id===state.backgroundLayerID && l.visible))) return null;
    if(!ownsStarPreview(state,doc)) return null;
    async function writeParts(layer,parts) {
      for(const {raw,y,rows} of parts) {
        check();
        await putBand(doc,layer,{width:meta.width,components:3,colorSpace:'RGB'},raw,y,rows);
      }
    }
    if(refresh) {
      const {low,high,group,groupID}=state.basis;
      let {light}=state.basis;
      if(!light) {
        if(!low.visible || !high.visible) return null;
        doc.activeLayers=[effect];
        light=await doc.createLayer({name:'辉光'});
        light.visible=false;light.opacity=100;light.blendMode=constants.BlendMode.SCREEN;
        light.move(high,constants.ElementPlacement.PLACEBEFORE);
        if(group.layers[0].id!==light.id) throw new Error('预览层顺序已变化。');
        light.visible=true;group.visible=false;
      }
      await writeParts(light,bands[1]);check();
      return {key,groupID,group,high,low,light,effect};
    }
    doc.activeLayers=[effect];
    const ends=[];
    for(const parts of joint?[null,...bands]:bands) {
      const name=joint?['原星点','缩星','辉光'][ends.length]:label+(ends.length?' · 强':' · 弱');
      const layer=await doc.createLayer({name});
      layer.blendMode=constants.BlendMode.NORMAL;layer.opacity=100;layer.visible=false;
      if(parts===null) await copyStarPixels(doc,layer,meta,check);
      else await writeParts(layer,parts);
      ends.push(layer);
    }
    check();
    const [low,high,light]=ends;
    const group=await doc.createLayerGroup({name:label+'快速预览',fromLayers:ends.reverse()});
    // PS can insert a newly created layer below the last hidden one.
    // fromLayers preserves stack order even when the argument order differs.
    if(light && group.layers[0].id!==light.id) light.move(group.layers[0],constants.ElementPlacement.PLACEBEFORE);
    if(group.layers[light?1:0].id===low.id) high.move(low,constants.ElementPlacement.PLACEBEFORE);
    if(ends.some((item,i)=>group.layers[i].id!==item.id)) throw new Error('预览层顺序已变化。');
    group.visible=false;group.blendMode=gray?constants.BlendMode.LINEARLIGHT:constants.BlendMode.SCREEN;
    if(light) {light.blendMode=constants.BlendMode.SCREEN;light.visible=true;}
    low.visible=true;high.visible=true;group.visible=false;
    group.move(effect,constants.ElementPlacement.PLACEBEFORE);
    const old=doc.layers.find(l=>l.id===state.basis?.groupID);
    if(old) await removePreviewGroup(old);
    check();
    // With no backdrop PS can restore the original's previous visibility
    // when it inserts a hidden layer. Preserve the exact frame we verified
    // at modal entry. Do not carry this correction outside the transaction.
    if(!effect.visible) effect.visible=true;
    if(state.original?.visible) state.original.visible=false;
    return {key,groupID:group.id,group,high,low,light,effect};
  });
  if(basis) basis.history=doc.activeHistoryState.id;
  return basis;
}

async function showStarBasis(state,strength,isCurrent,glow,fromOriginal=false) {
  const basis=state.basis;
  if(!basis || !(strength>=0 && strength<=1)) return false;
  if(state.image===null && (!fromOriginal || !state.effectImage || !state.original)) return false;
  if(basis.light && !(glow>=0 && glow<=1)) return false;
  const opacity=x=>100*(x+(basis.curve || 0)*x*(1-x));
  function adjust(anchor) {
    // Each drag step starts from the first visible frame. Comparing with
    // the previous input would lose changes after switching sliders.
    if(!basis.light || strength!==anchor?.strength)
      basis.high.opacity=basis.light?100*strength:opacity(strength);
    if(basis.light && glow!==anchor?.glow) basis.light.opacity=opacity(glow);
  }
  return core.executeAsModal(async context=>{
    const doc=app.activeDocument;
    if(!isCurrent() || !doc || !ownsStarPreview(state,doc) || context.isCancelled) return false;
    const first=!basis.visible;
    if(first && (!await documentBlending() || !isCurrent() || context.isCancelled)) return false;
    // Keep the first visible state as an anchor, and replace only our own
    // most recent opacity step on the disposable document. Never rewind a
    // user edit. Hosts using non-linear history retain superseded states.
    if(first) {
      const history=await context.hostControl.suspendHistory({documentID:doc.id,name:'星点快速预览'});
      try {
        if(!isCurrent() || context.isCancelled) {
          await context.hostControl.resumeHistory(history,false);return false;
        }
        if(basis.region) await basis.region.delete();
        if(state.image===null) state.original.visible=false;
        adjust();basis.effect.visible=false;basis.group.visible=true;
      } catch(e) {await context.hostControl.resumeHistory(history,false);throw e;}
      await context.hostControl.resumeHistory(history);
      if(state.image===null) {state.image=state.effectImage;state.starLayerID=state.effectID;}
      basis.visible=true;basis.region=null;
      basis.anchor=doc.activeHistoryState;
      if(basis.light) basis.anchorValues={strength,glow};
    } else {
      if(basis.history!==basis.anchor.id) doc.activeHistoryState=basis.anchor;
      basis.region=null;
      adjust(basis.anchorValues);
    }
    basis.history=doc.activeHistoryState.id;
    // Only the first frame awaited a history commit. Keep its state for
    // cleanup, but don't force a redraw if the user already moved on.
    if(core.redrawDocument && !context.isCancelled && (!first || isCurrent()))
      await core.redrawDocument({documentID:doc.id});
    return true;
  },{commandName:'星点快速预览'});
}

function activeBasis(state) {
  const doc=app.activeDocument,basis=state?.basis;
  if(!basis || !doc || !state.image || !ownsStarPreview(state,doc)) return null;
  const mode=state.blend==='linearLight'?constants.BlendMode.LINEARLIGHT:constants.BlendMode.SCREEN;
  return basis.visible || basis.effect.blendMode===mode?doc:null;
}

async function starView(state) {
  // Action Manager view properties are not a stable DOM contract. Only use
  // a known axis-aligned tab. Unknown views keep the full-frame fallback.
  try {
    const doc=activeBasis(state);
    if(!doc || doc.zoom<100) return null;
    const [{viewInfo},{viewTransform:m},{zoom}]=await action.batchPlay(['viewInfo','viewTransform','zoom'].map(
      _property=>({_obj:'get',_target:[{_property},{_ref:'document',_id:doc.id}],_options:{dialogOptions:'silent'}})),{});
    const bounds=viewInfo.activeView.globalBounds,z=zoom._value;
    if(!activeBasis(state) || viewInfo.visible!==true || viewInfo.tabGroupPartKind!=='tabItem' ||
       !Array.isArray(m) || m.length!==6 || !m.every(Number.isFinite) || m[1]!==0 || m[2]!==0 ||
       m[0]<=0 || m[0]!==m[3] || !Number.isFinite(z) || !Number.isFinite(doc.zoom) ||
       z<1 || Math.abs(doc.zoom-z*100)>.001 ||
       ![bounds.left,bounds.right,bounds.top,bounds.bottom].every(Number.isFinite)) return null;
    const w=(bounds.right-bounds.left)/z,h=(bounds.bottom-bounds.top)/z;
    if(!(w>0 && h>0 && m[4]+w>0 && m[5]+h>0 && m[4]<doc.width && m[5]<doc.height)) return null;
    // Coordinates are in image pixels. Keep the 32px fade outside the view.
    const l=Math.max(0,Math.floor(m[4])-48),t=Math.max(0,Math.floor(m[5])-48);
    const r=Math.min(doc.width,Math.ceil(m[4]+w)+48),b=Math.min(doc.height,Math.ceil(m[5]+h)+48);
    return (r-l)*(b-t)<=3500000?[l,t,r,b]:null;
  } catch(_) {return null;}
}

async function showStarRegion(state,box,raw,isCurrent) {
  const doc=activeBasis(state);
  if(!doc || !isCurrent()) return false;
  const basis=state.basis,prior=basis.region;
  if(prior && !basis.regionBox?.every((v,i)=>v===box[i])) return false;
  const [left,top,right,bottom]=box,width=right-left;
  if(!(raw instanceof Uint16Array) || raw.length!==width*(bottom-top)*4) return false;
  return core.executeAsModal(async context=>{
    const view=await starView(state);
    if(!view || !view.every((v,i)=>v===box[i]) || !isCurrent() || context.isCancelled ||
       state.basis!==basis || basis.region!==prior) return false;
    // Replace the encoded star pixels inside their group or clip to the
    // exact layer. Apply Screen / Linear Light only once.
    const history=await context.hostControl.suspendHistory({documentID:doc.id,name:'星点局部精算'});
    try {
      let layer=prior;
      if(!layer) {
        const below=basis.visible?(basis.light || basis.high):basis.effect;
        doc.activeLayers=[below];
        layer=await doc.createLayer({name:'星点局部精算'});
        if(basis.visible) {
          if(basis.group.layers[0].id!==layer.id) layer.move(below,constants.ElementPlacement.PLACEBEFORE);
          if(basis.group.layers[0].id!==layer.id) throw Error('星点预览层级已变化。');
        } else {
          layer.move(below,constants.ElementPlacement.PLACEBEFORE);
          layer.isClippingMask=true;
          if(!layer.isClippingMask || doc.layers[doc.layers.findIndex(l=>l.id===layer.id)+1]?.id!==below.id)
            throw Error('无法剪贴局部预览。');
        }
        layer.blendMode=constants.BlendMode.NORMAL;layer.opacity=100;layer.visible=true;
      }
      // The whole layer is the patch. Never accumulate its translucent edges.
      await putBand(doc,layer,{width,components:4,colorSpace:'RGB'},raw,top,bottom-top,left,true);
      if(!isCurrent() || context.isCancelled || app.activeDocument?.id!==doc.id) throw Error('已停止局部更新。');
      await context.hostControl.resumeHistory(history);
      basis.region=layer;basis.regionBox=box.slice();basis.history=doc.activeHistoryState.id;
    } catch(e) {await context.hostControl.resumeHistory(history,false);throw e;}
    // A redraw timeout must not lose track of a committed display layer.
    if(core.redrawDocument && !context.isCancelled && isCurrent())
      await core.redrawDocument({documentID:doc.id}).catch(()=>{});
    return true;
  },{commandName:'星点局部精算'});
}

async function hideStarRegion(state) {
  const doc=activeBasis(state),patch=state?.basis?.region;
  if(!doc || !patch) return false;
  const removed=await transaction(doc,'清除星点局部预览',async()=>{
    if(!activeBasis(state) || patch!==state.basis.region) return false;
    await patch.delete();return true;
  });
  if(removed) {
    state.basis.region=null;
    state.basis.history=doc.activeHistoryState.id;
  }
  return removed;
}

function starBlendModes(doc) {
  return doc.bitsPerChannel===constants.BitsPerChannelType.EIGHT || doc.bitsPerChannel===constants.BitsPerChannelType.SIXTEEN
    ? ['normal','lighten','screen','colorDodge','linearDodge','lighterColor','linearLight']
    : ['normal','lighten','linearDodge','lighterColor'];
}

// After a PSD is reopened there are no session IDs. Only recognize the two
// adjacent layers and blend modes produced by "辉光单独成层".
function splitStarGroup(layer) {
  if(!layer?.name.endsWith('_processed')) return null;
  const group=layer.parent,source=layer.name.slice(0,-'_processed'.length);
  if(group?.name!==source+' · 星点加工合成' || group.layers[1]?.id!==layer.id) return null;
  const light=group.layers[0],m=constants.BlendMode;
  if(light.name!==source+'_glow' || light.isClippingMask || layer.isClippingMask) return null;
  if(group.layers.length===2 && layer.blendMode===m.NORMAL) {
    if(group.blendMode===m.LINEARLIGHT && light.blendMode===m.LINEARDODGE) return group;
    if(group.blendMode===m.SCREEN && light.blendMode===m.SCREEN) return group;
  }
  if(group.layers.length>=3 && group.blendMode===m.NORMAL &&
     layer.blendMode===m.SCREEN && light.blendMode===m.SCREEN) return group;
  return null;
}

function starEncoding(doc, layer) {
  if(doc.bitsPerChannel===constants.BitsPerChannelType.THIRTYTWO) return 'signed';
  if(layer?.blendMode===constants.BlendMode.LINEARLIGHT ||
     splitStarGroup(layer)?.blendMode===constants.BlendMode.LINEARLIGHT) return 'gray';
  return 'black';
}

function setStarBlendMode(layer, mode, doc) {
  const names={normal:'NORMAL',lighten:'LIGHTEN',screen:'SCREEN',colorDodge:'COLORDODGE',linearDodge:'LINEARDODGE',lighterColor:'LIGHTERCOLOR',linearLight:'LINEARLIGHT'};
  if(!names[mode]) throw new Error('不支持的星点混合模式。');
  if(doc && !starBlendModes(doc).includes(mode)) throw new Error('Photoshop 的 32 位图层支持正常、变亮、线性减淡（添加）和浅色；请保留 32 位并选择其中一种模式。');
  layer.blendMode=constants.BlendMode[names[mode]];
}

function cloudGroup(layer) {
  return layer.name.startsWith('云气增强 · ') && layer.blendMode===constants.BlendMode.PASSTHROUGH &&
    !layer.isClippingMask && layer.layers?.length &&
    Array.from(layer.layers).every(l=>l.blendMode===constants.BlendMode.LINEARLIGHT && !l.isClippingMask);
}

async function checkCloudBase(doc,layer) {
  // A pass-through group must not expose a correction on the far side of a masked sky.
  const [info]=await action.batchPlay([{_obj:'get',_target:[{_ref:'layer',_id:layer.id},
    {_ref:'document',_id:doc.id}],_options:{dialogOptions:'dontDisplay'}}],{});
  if(!info || info._obj==='error') throw Error('无法核对底图蒙版，请重新选择无星底图。');
  if(info.hasUserMask && info.userMaskEnabled!==false || info.hasVectorMask && info.vectorMaskEnabled!==false)
    throw Error('底图自身有蒙版，请选未遮挡的无星底图。外层组的蒙版可以保留。');
}

function skyLayers(doc,base) {
  if(base.isClippingMask) throw Error('请选择剪贴组底部的无星底图，插件会带上它的剪贴调整。');
  const siblings=base.parent?.layers || doc.layers;
  const layers=[base];
  let i=siblings.findIndex(l=>l.id===base.id)-1;
  while(i>=0 && siblings[i].isClippingMask) layers.unshift(siblings[i--]);
  while(i>=0 && cloudGroup(siblings[i])) layers.unshift(siblings[i--]);
  return layers;
}

function visibilityOf(layers) {
  return Array.from(layers,l=>l.id+':'+Number(l.visible)+(l.layers?'['+visibilityOf(l.layers)+']':'')).join(',');
}

function skyVisibility(doc,base) {
  if(base.isClippingMask) return 'clipped';
  const layers=skyLayers(doc,base);
  return layers.length>1?visibilityOf(layers.slice(0,-1)):'';
}

async function copySky(doc,base,target,name) {
  const layers=skyLayers(doc,base);
  let copy;
  if(layers.length===1) copy=await base.duplicate(target);
  else {
    // Cross-document duplicateLayers can return the original document's
    // selection. Read the actual copies from the destination, in stack order.
    const parent=doc.id===target.id && base.parent || target;
    const before=new Set(Array.from(parent.layers,l=>l.id));
    await doc.duplicateLayers(layers,target);
    app.activeDocument=target;
    const added=Array.from(parent.layers).filter(l=>!before.has(l.id));
    if(added.length!==layers.length || added.some((l,i)=>l.isClippingMask!==layers[i].isClippingMask))
      throw Error('无法保留无星底图的剪贴调整，已停止合成。');
    // Photoshop can append a localized copy suffix. The cloud page needs
    // the exact mode name when it encounters a newly duplicated sky.
    for(let i=0;i<added.length-1;i++) {
      if(!cloudGroup(layers[i])) continue;
      if(added[i].name!==layers[i].name) added[i].name=layers[i].name;
      if(!cloudGroup(added[i]) || added[i].layers.length!==layers[i].layers.length)
        throw Error('无法保留云气增强组，已停止合成。');
    }
    const bottom=added[added.length-1];
    if(bottom.allLocked) bottom.allLocked=false;
    bottom.visible=true;bottom.blendMode=constants.BlendMode.NORMAL;
    copy=await target.createLayerGroup({name,fromLayers:added,blendMode:constants.BlendMode.NORMAL});
    if(!copy || copy.layers.length!==added.length || copy.layers.some((l,i)=>l.id!==added[i].id ||
        l.isClippingMask!==layers[i].isClippingMask || i<added.length-1 && l.visible!==layers[i].visible))
      throw Error('无法保留无星底图的剪贴组，已停止合成。');
    if(copy.parent) copy.move(target.layers[0],constants.ElementPlacement.PLACEBEFORE);
  }
  if(copy.allLocked) copy.allLocked=false;
  copy.name=name;copy.visible=true;copy.blendMode=constants.BlendMode.NORMAL;
  return copy;
}

function matchingProfiles(source,tab) {
  // An unqueryable ICC still supports writing in document space.
  try {
    const a=source.colorProfileName,b=tab.colorProfileName;
    if(a && b) return a===b;
  } catch(_) {}
}

async function canvasStarPreview(state, result, meta, background, blendMode, api, report, isCurrent=()=>true, onBands, startTabID=meta.docID) {
  function checkPreview(doc) {
    if(doc && !ownsStarPreview(state,doc,true))
      throw Object.assign(Error('预览已被编辑或保存。请保留需要的修改，关闭该预览后再点「开始预览」。'),{previewEdited:true});
  }
  const existing=app.documents.find(d=>d.id===state?.docID);
  if(state && !existing) throw Object.assign(Error('星点预览已关闭。'),{stale:true});
  checkPreview(existing);
  const bands=result && (state?.effectImage!==result.image ||
      !existing?.layers.some(l=>l.id===state.effectID))
    ?await readStarResult(result,meta,api,isCurrent):null;
  if(!isCurrent()) {const error=new Error('预览设置已更新。');error.stale=true;throw error;}
  return core.executeAsModal(async context=>{
    function check() {
      if(!isCurrent()) {const error=new Error('预览设置已更新。');error.stale=true;throw error;}
      if(context.isCancelled) throw new Error('用户取消了操作。');
    }
    check();
    const source=app.documents.find(d=>d.id===meta.docID);
    if(!source) throw new Error('星点来源文档已关闭。');
    if(meta.width!==source.width || meta.height!==source.height ||
      (result && (result.width!==source.width || result.height!==source.height))) {
      throw new Error('星点加工预览必须使用完整分辨率。');
    }
    const previous=app.activeDocument;
    let doc=app.documents.find(d=>d.id===state?.docID);
    if(existing && state && !doc) throw Object.assign(new Error('星点预览已关闭。'),{stale:true});
    checkPreview(doc);
    const originalKey=JSON.stringify([source.id,meta.layerID,meta.sourceKey || meta.id]);
    if(doc && (state.sourceDocID!==source.id || doc.width!==source.width || doc.height!==source.height || doc.bitsPerChannel!==source.bitsPerChannel))
      throw Object.assign(Error('预览与来源已不匹配，请关闭该预览后重新确认图层。'),{previewEdited:true});
    if(doc && state.originalKey!==originalKey && matchingProfiles(source,doc)===false)
      throw Object.assign(Error('源照片的颜色配置已变化，请关闭旧预览后重新开始预览。'),{previewEdited:true});
    const created=!doc;
    if(created) {
      // Start may have come from the source's cloud tab. Don't open over a later selection.
      if(previous?.id!==source.id && previous?.id!==startTabID)
        throw Object.assign(Error('已切换工程，请重新确认图层后开始预览。'),{stale:true,previewSwitched:true});
      // A duplicate carries the source's embedded ICC and bit depth unchanged.
      // The copied composite is discarded; neither preview source is flattened.
      // A Save As can change the source title while this preview is still live.
      doc=await source.duplicate('星点加工预览',true);
      try {
        check();
        const copied=Array.from(doc.layers);
        const stars=await doc.createLayer({name:'星点预览'});
        for(const layer of copied) await layer.delete();
        check();
        state={docID:doc.id,sourceDocID:source.id,effectID:stars.id};
      } catch(error) {
        await doc.closeWithoutSaving();
        if(previous && app.documents.some(d=>d.id===previous.id)) app.activeDocument=previous;
        throw error;
      }
    }
    const next={...state};
    const history=await context.hostControl.suspendHistory({documentID:doc.id,name:'更新星点加工预览'});
    try {
      check();
      const backgroundKey=background?background.doc.id+':'+background.layer.id+':'+(background.key || ''):null;
      if(next.basis) {
        const group=doc.layers.find(l=>l.id===next.basis.groupID);
        if(!group) next.basis=null;
        else if(next.originalKey!==originalKey || next.blend!==blendMode || !['screen','linearLight'].includes(blendMode)) {
          if(next.basis.region && !next.basis.visible) await next.basis.region.delete();
          await removePreviewGroup(group);next.basis=null;
        } else {
          if(group.visible) group.visible=false;
          if(next.basis.region) await next.basis.region.delete();
          next.basis={...next.basis,visible:false,region:null};
        }
      }
      let original=doc.layers.find(l=>l.id===next.originalID);
      let effect=doc.layers.find(l=>l.id===next.effectID);
      let obsolete=null;
      // Keep at most one original and one processed layer in the preview
      // document. A/B should only switch visibility after the first load.
      if(next.originalKey!==originalKey) {
        // PS won't let us delete the only remaining layer before its replacement exists.
        obsolete=original;
        original=null;next.originalID=null;next.effectImage=null;next.originalKey=originalKey;
      }
      if(!result && !original) {
        const input=layers(source).find(l=>l.id===meta.layerID)?.layer;
        if(!input) throw new Error('星点来源图层已删除。');
        if((next.basis || next.backdrop?.layers) && effect) {app.activeDocument=doc;doc.activeLayers=[effect];}
        original=await input.duplicate(doc);check();
        if(original.allLocked) original.allLocked=false;
        original.name='原星点预览';next.originalID=original.id;
      }
      if(!result && effect && !next.effectImage) {
        await effect.delete();effect=null;next.effectID=null;
      }
      if(result && (!effect || next.effectImage!==result.image)) {
        if(!effect) {
          if(original && next.backdrop?.layers) {app.activeDocument=doc;doc.activeLayers=[original];}
          effect=await doc.createLayer({name:'星点预览'});
        }
        await write(doc,result.image,{...meta,...result},'星点预览',api,report,
          {get isCancelled(){return context.isCancelled || !isCurrent();}},effect,bands);
        check();next.effectID=effect.id;next.effectImage=result.image;
      }
      if(obsolete) await obsolete.delete();
      const stars=result?effect:original, hidden=result?original:effect;
      next.starLayerID=stars.id;next.image=result?.image ?? null;
      let backdrop=doc.layers.find(l=>l.id===next.backgroundLayerID);
      if(backgroundKey!==next.backgroundKey || (background && !backdrop)) {
        if(backdrop?.layers) await removePreviewGroup(backdrop);
        else if(backdrop) await backdrop.delete();
        // A recent halo refresh can leave a child of the hidden group
        // selected. Photoshop duplicates into the active layer's parent.
        if(background && next.basis) {app.activeDocument=doc;doc.activeLayers=[stars];}
        backdrop=background?await copySky(background.doc,background.layer,doc,'背景预览'):null;check();
        if(backdrop && !doc.layers.some(l=>l.id===backdrop.id)) throw Error('无法将背景放在预览组外。');
        next.backgroundLayerID=backdrop?.id;next.backgroundKey=backgroundKey;
        next.skyVisibility=backdrop?.layers?visibilityOf(backdrop.layers):null;
      }
      if(hidden?.visible) hidden.visible=false;
      if(!stars.visible) stars.visible=true;
      for(const item of [original,effect]) if(item) {
        const added=item.id!==state.originalID && item.id!==state.effectID;
        if(added || next.blend!==blendMode) setStarBlendMode(item,blendMode,doc);
        if(backdrop && !backdrop.layers && (next.backgroundLayerID!==state.backgroundLayerID || added))
          item.move(backdrop,constants.ElementPlacement.PLACEBEFORE);
      }
      if(backdrop?.layers && next.backgroundLayerID!==state.backgroundLayerID) {
        backdrop.sendToBack();
        doc.activeLayers=[stars];
      } else if(next.basis && backdrop && next.backgroundLayerID!==state.backgroundLayerID)
        next.basis.group.move(backdrop,constants.ElementPlacement.PLACEBEFORE);
      if(backdrop?.layers && (stars.parent || doc.layers[doc.layers.length-1].id!==backdrop.id))
        throw Error('无法在云气组上方独立预览星点，已停止更新。');
      Object.assign(next,{original,effect,backdrop,blend:blendMode});
      check();
      await context.hostControl.resumeHistory(history);
      next.history=doc.activeHistoryState.id;
      if(next.basis) next.basis.history=next.history;
      if(!created && previous && app.documents.some(d=>d.id===previous.id)) app.activeDocument=previous;
      if(bands && result.basisChanges===true) onBands?.(bands);
      return next;
    } catch(error) {
      if(!isCurrent()) error.stale=true;
      await context.hostControl.resumeHistory(history,false);
      if(created && app.documents.some(d=>d.id===doc.id)) await doc.closeWithoutSaving();
      if(previous && app.documents.some(d=>d.id===previous.id)) app.activeDocument=previous;
      throw error;
    }
  },{commandName:'更新星点加工预览'});
}

async function transaction(doc, commandName, action) {
  return core.executeAsModal(async context => {
    const history = await context.hostControl.suspendHistory({documentID:doc.id, name:commandName});
    try { const result = await action(context); await context.hostControl.resumeHistory(history); return result; }
    catch(e) { await context.hostControl.resumeHistory(history, false); throw e; }
  }, {commandName});
}

async function uploadSelection(doc, api, report) {
  const bounds=doc.selection.bounds;
  if(!bounds) throw new Error('请回到源照片，用套索或快速蒙版建立选区，再读取该选区。');
  const width=doc.width,height=doc.height;
  const {id}=await api('/images',{width,height,components:1});
  try {
    const block=Math.max(1,Math.floor(8*1024*1024/(width*4)));
    let selected=false;
    for(let y=0;y<height;y+=block) {
      const rows=Math.min(block,height-y),data=new Float32Array(width*rows);
      const top=Math.max(y,Math.floor(bounds.top)),bottom=Math.min(y+rows,Math.ceil(bounds.bottom));
      if(top<bottom) {
        const pixels=await imaging.getSelection({documentID:doc.id,sourceBounds:{left:0,top,right:width,bottom}});
        try {
          if(pixels.imageData) {
            const info=pixels.imageData,raw=await info.getData({chunky:true,fullRange:true});
            const divisor=info.componentSize===8?255:info.componentSize===16?65535:1;
            const actual=pixels.sourceBounds,iw=info.width,ih=info.height;
            for(let yy=0;yy<ih;yy++)for(let x=0;x<iw;x++) {
              const value=raw[yy*iw+x]/divisor;
              data[(actual.top-y+yy)*width+actual.left+x]=value;
              if(value>0) selected=true;
            }
          }
        } finally {pixels.imageData?.dispose();}
      }
      await api('/images/'+id+'?y='+y+'&rows='+rows,data.buffer);report((y+rows)/height);
    }
    if(!selected) throw new Error('当前选区为空；请建立主体保护或天空背景选区。');
    return id;
  } catch(error) {await api('/images/'+id,undefined,false,'DELETE');throw error;}
}

async function applySelection(doc, key, meta, invert, api, report, modalContext=null) {
  if(doc.width!==meta.width || doc.height!==meta.height) throw new Error('画布尺寸已变化，请重新生成蒙版。');
  const put=async context=>{
    const block=Math.max(1,Math.floor(8*1024*1024/(meta.width*4)));
    for(let y=0;y<meta.height;y+=block) {
      if(context.isCancelled) throw new Error('用户取消了操作。');
      const rows=Math.min(block,meta.height-y);
      const data=new Float32Array(await api('/images/'+key+'?y='+y+'&rows='+rows,undefined,true));
      if(data.length!==meta.width*rows) throw new Error('蒙版数据尺寸不符。');
      if(invert) for(let i=0;i<data.length;i++) data[i]=1-data[i];
      const imageData=await imaging.createImageDataFromBuffer(data,{width:meta.width,height:rows,components:1,colorSpace:'Grayscale',fullRange:true});
      try {await imaging.putSelection({documentID:doc.id,imageData,replace:y===0,targetBounds:{left:0,top:y}});}
      finally {imageData.dispose();}
      report((y+rows)/meta.height);
    }
  };
  return modalContext?put(modalContext):transaction(doc,'应用保护选区',put);
}

async function uploadBackground(doc,layer,api,report) {
  if(doc.bitsPerChannel===constants.BitsPerChannelType.THIRTYTWO) return upload(doc,layer,api,report);
  // PS 27.1 can fail when getPixels directly requests 32-bit from an integer
  // document. Let PS convert an isolated copy, then read its native float data.
  const previous=app.activeDocument,copy=await doc.duplicate('背景读取临时副本',true);
  try {
    const old=Array.from(copy.layers),input=await layer.duplicate(copy);
    input.visible=true;input.opacity=100;input.blendMode=constants.BlendMode.NORMAL;
    for(const item of old) await item.delete();
    copy.bitsPerChannel=constants.BitsPerChannelType.THIRTYTWO;
    const meta=await upload(copy,input,api,report);
    return {...meta,docID:doc.id,layerID:layer.id,name:layer.name};
  } finally {
    await copy.closeWithoutSaving();
    if(previous && app.documents.some(d=>d.id===previous.id)) app.activeDocument=previous;
  }
}

async function floatDocument(meta,title,api,report,context) {
  const source=app.documents.find(d=>d.id===meta.docID);
  if(!source) throw new Error('浮点输入文档已关闭；请重新读取输入。');
  const doc=await source.duplicate(title,true);
  try {
    doc.bitsPerChannel=constants.BitsPerChannelType.THIRTYTWO;
    const copied=Array.from(doc.layers);
    const original=await write(doc,meta.id,{...meta,size:32},'原输入 · 32位读取副本',api,report,context);
    for(const layer of copied) await layer.delete();
    original.visible=true;
    return {doc,original};
  } catch(error) {await doc.closeWithoutSaving();throw error;}
}

function ownedFloatPreview(state) {
  if(!state || state.docID===state.sourceDocID) return null;
  const doc=app.documents.find(d=>d.id===state.docID);
  // Save As and visibility changes need not add a history entry.
  return doc && !doc.path && doc.activeHistoryState.id===state.history &&
    visibilityOf(doc.layers)===state.visibility ? doc : null;
}

async function closeFloatPreview(state) {
  if(!ownedFloatPreview(state)) return;
  await core.executeAsModal(async()=>{
    const doc=ownedFloatPreview(state);
    if(doc) await doc.closeWithoutSaving();
  },{commandName:'关闭未编辑的临时预览'});
}

async function canvasBackgroundPreview(state,key,meta,title,api,report,label='背景校正',editableBase=false) {
  return core.executeAsModal(async context=>{
    let doc=state?.sourceDocID===meta.docID && ownedFloatPreview(state);
    let created=false;
    if(!doc) {
      const made=await floatDocument(meta,label+'预览 · '+meta.name,api,report,context);
      doc=made.doc;state={docID:doc.id,sourceDocID:meta.docID,originalID:made.original.id};created=true;
    }
    const history=await context.hostControl.suspendHistory({documentID:doc.id,name:'更新'+label+'预览'});
    try {
      let layer=doc.layers.find(l=>l.id===state.layerID);
      if(key && key!==state.image) layer=await write(doc,key,{...meta,size:32,opaque:editableBase},title,api,report,context,layer);
      if(layer && editableBase) {
        const original=doc.layers.find(l=>l.id===state.originalID);
        original.opacity=100;original.fillOpacity=100;original.blendMode=constants.BlendMode.NORMAL;
        layer.opacity=100;layer.fillOpacity=100;layer.blendMode=constants.BlendMode.NORMAL;
        layer.move(original,constants.ElementPlacement.PLACEBEFORE);
        layer.isClippingMask=true;
      }
      if(layer) {layer.name=title;layer.visible=!!key;}
      doc.layers.find(l=>l.id===state.originalID).visible=editableBase || !key;
      await context.hostControl.resumeHistory(history);
      app.activeDocument=doc;
      return {...state,layerID:layer?.id,image:key,history:doc.activeHistoryState.id,visibility:visibilityOf(doc.layers)};
    } catch(error) {
      await context.hostControl.resumeHistory(history,false);
      if(created) await doc.closeWithoutSaving();
      throw error;
    }
  },{commandName:label+'预览'});
}

async function applyBackgroundResult(meta,key,api,report,{label='背景校正',suffix='_gradient_corrected',editableBase=false}={}) {
  return core.executeAsModal(async context=>{
    const {doc,original}=await floatDocument(meta,meta.name+' · '+label,api,report,context);
    const history=await context.hostControl.suspendHistory({documentID:doc.id,name:'应用'+label});
    try {
      const layer=await write(doc,key,{...meta,size:32,opaque:editableBase},meta.name+suffix,api,report,context);
      if(editableBase) {
        original.opacity=100;original.fillOpacity=100;original.blendMode=constants.BlendMode.NORMAL;
        layer.opacity=100;layer.fillOpacity=100;layer.blendMode=constants.BlendMode.NORMAL;
        layer.move(original,constants.ElementPlacement.PLACEBEFORE);
        layer.isClippingMask=true;original.visible=true;
      } else await archiveLayer(doc,original);
      await context.hostControl.resumeHistory(history);
      app.activeDocument=doc;return doc;
    } catch(error) {await context.hostControl.resumeHistory(history,false);await doc.closeWithoutSaving();throw error;}
  },{commandName:'创建32位'+label+'副本'});
}

async function openStackLayers(skyFile,referenceFile,summary) {
  const fs=require('uxp').storage.localFileSystem,action=require('photoshop').action;
  let folder,result,error,cleanupWarning='';const copies=[];
  try {
    folder=await (await fs.getTemporaryFolder()).createFolder('starstudio-stack-'+Date.now());
    for(const file of [skyFile,referenceFile])copies.push(await file.copyTo(folder));
    result=await core.executeAsModal(async()=>{
      const previous=app.activeDocument,before=new Set(Array.from(app.documents,d=>d.id)),opened=[];
      let doc,complete=false;
      try {
        for(const file of copies) {
          const response=await action.batchPlay([{_obj:'open',null:{_path:fs.createSessionToken(file),_kind:'local'},_options:{dialogOptions:'dontDisplay'}}],{});
          if(response[0]?._obj==='error')throw new Error(response[0].message);
          const input=app.activeDocument;
          if(before.has(input.id))throw new Error('未能独立打开堆栈临时副本；用户文档未修改。');
          opened.push(input);
          if(input.width!==summary.shape[1] || input.height!==summary.shape[0] || input.bitsPerChannel!==constants.BitsPerChannelType.THIRTYTWO || input.mode!==constants.DocumentMode.RGB || input.colorProfileName!==summary.layers.profile)
            throw new Error('堆栈分层输入尺寸、32位或线性颜色配置不符。');
        }
        const stacked=summary.target==='both';
        doc=await opened[0].duplicate(stacked?'Star Studio · 天空与地景堆栈':'Star Studio · 天空与参考地景',true);
        app.activeDocument=doc;
        if(doc.layers[0].isBackgroundLayer) {
          const promoted=await action.batchPlay([{_obj:'set',_target:[{_ref:'layer',_property:'background'},{_ref:'document',_id:doc.id}],to:{_obj:'layer'},_options:{dialogOptions:'dontDisplay'}}],{});
          if(promoted[0]?._obj==='error')throw new Error(promoted[0].message);
        }
        const sky=doc.layers[0];sky.name='天空 · '+summary.frames+'帧对齐堆栈';sky.visible=true;
        const reference=await opened[1].layers[0].duplicate(doc);
        reference.name=stacked?'地景 · '+summary.layers.referenceFrames+'帧独立堆栈':'参考地景 · 基准单帧（未对齐，未堆栈降噪）';
        reference.visible=false;
        reference.opacity=100;reference.blendMode=constants.BlendMode.NORMAL;
        reference.move(sky,constants.ElementPlacement.PLACEBEFORE);
        app.activeDocument=doc;
        const selected=await action.batchPlay([{_obj:'select',_target:[{_ref:'layer',_id:sky.id}],makeVisible:false}],{});
        if(selected[0]?._obj==='error')throw new Error(selected[0].message);
        complete=true;return doc;
      } finally {
        if(!complete && doc)await doc.closeWithoutSaving();
        for(const input of opened)await input.closeWithoutSaving();
        if(complete)app.activeDocument=doc;
        else if(previous && app.documents.some(d=>d.id===previous.id))app.activeDocument=previous;
      }
    },{commandName:'打开天空与地景分层'});
  } catch(e) {error=e;}
  finally {
    if(folder)try {
      for(const copy of copies)await copy.delete();
      if((await folder.getEntries()).length)throw new Error('临时目录含其他条目，已保留。');
      await folder.delete();
    }catch(e){cleanupWarning='临时副本清理未完成：'+(e.message || String(e));}
  }
  if(error)throw new Error((error.message || String(error))+(cleanupWarning?'；'+cleanupWarning:''));
  return {doc:result,cleanupWarning};
}

function findLayer(doc, id) {
  function walk(items) {
    for(const layer of items) {
      if(layer.id===id) return layer;
      if(layer.layers) {const found=walk(layer.layers);if(found) return found;}
    }
  }
  return walk(doc.layers);
}

async function archiveLayer(doc,layer,fromLayers=[layer]) {
  function visible(items,shown=true) {
    for(const item of items) {
      const active=shown && item.visible && item.opacity!==0;
      if(item.id===layer.id) return active;
      if(item.layers) {const found=visible(item.layers,active);if(found!==undefined) return found;}
    }
  }
  if(!visible(doc.layers)) return;
  // Photoshop may omit visibility toggles from history. A newly created
  // zero-opacity wrapper is structural and restores correctly with one undo.
  const archive=await doc.createLayerGroup({name:layer.name+' · 保留原层（不参与合成）',fromLayers,
    blendMode:constants.BlendMode.NORMAL});
  if(!archive) throw new Error('无法保留原图层，请检查图层是否锁定。');
  archive.opacity=0;
}

async function applyStarResult({doc,source,background,skyState,blend,result,meta,preview,previous=[],history},api,report) {
  // Downloading the final pixels leaves Photoshop free to switch documents.
  const docID=doc.id;
  function checkDestination() {
    const active=app.activeDocument?.id;
    if(!app.documents.some(d=>d.id===docID) ||
       active!==docID && !(preview?.sourceDocID===docID && active===preview.docID))
      throw new Error('当前文档已切换，未写回星点。请回到源照片或对应的星点预览再应用。');
  }
  checkDestination();
  // Only duplicate the full, unmodified PS16 effect written by this job.
  // Neither an interpolated composite nor a local patch is an output layer.
  function exactLayer() {
    if(!preview || !result?.packed16 || meta.size!==16 || meta.components!==4 || meta.starEncoding!=='black' ||
       blend!=='screen' || preview.blend!==blend || preview.basis?.visible || preview.basis?.region ||
       preview.sourceDocID!==doc.id || preview.image!==result.image || preview.effectImage!==result.image ||
       !meta.sourceKey || preview.originalKey!==JSON.stringify([doc.id,source.id,meta.sourceKey])) return null;
    const tab=app.documents.find(d=>d.id===preview.docID);
    if(!tab || tab.width!==doc.width || tab.height!==doc.height || tab.bitsPerChannel!==doc.bitsPerChannel ||
       !ownsStarPreview(preview,tab)) return null;
    if(!matchingProfiles(doc,tab)) return null;
    const layer=tab.layers.find(l=>l.id===preview.effectID);
    return layer && layer.id===preview.effect?.id && layer.kind===constants.LayerKind.NORMAL &&
      layer.blendMode===constants.BlendMode.SCREEN && layer.opacity===100 && layer.fillOpacity===100 ? layer : null;
  }
  const split=result?.glowImage;
  const gray=split && meta.starEncoding==='gray' && blend==='linearLight';
  if(split && (!gray && (blend!=='screen' || meta.starEncoding!=='black') || meta.size!==16 || meta.components!==4 ||
      !await documentBlending()))
    throw new Error('独立辉光需要常规 RGB 混合。请取消「辉光单独成层」后应用，保留现有色彩设置。');
  const reuse=!split && !!exactLayer();
  const current=()=>history===undefined || doc.activeHistoryState.id===history;
  const bands=reuse?null:await readStarResult(result,meta,api,current);
  const glowMeta=split?{...meta,components:3}:null;
  const glowBands=split?await readStarResult({image:split,packed16:true},glowMeta,api,current):null;
  checkDestination();
  return transaction(doc,'星点加工与合成',async context=>{
    checkDestination();
    if(history!==undefined && (doc.activeHistoryState.id!==history || !findLayer(doc,source.id) ||
        (background && !findLayer(doc,background.id)))) throw new Error('来源图层已变化，请重新确认。');
    if(background && skyState!==undefined && skyVisibility(doc,background)!==skyState)
      throw new Error('无星背景的剪贴层已变化，请确认后重新应用。');
    if(source.isBackgroundLayer) throw new Error('请先把作为星点的锁定背景转换为普通图层，以便应用后保留原层并避免重复叠星。');
    const pair=splitStarGroup(source);
    const oldLight=pair?.layers[0];
    const retirePair=pair && (pair.layers.length===2 ||
      pair.layers.length===3 && pair.layers[2].id===background?.id);
    const exact=reuse && exactLayer();
    const layer=exact?await exact.duplicate(doc):result?
      await write(doc,result.image,meta,source.name+'_processed',api,report,context,null,bands):await source.duplicate(doc);
    if(layer.allLocked) layer.allLocked=false;
    layer.name=source.name+'_processed';layer.visible=true;setStarBlendMode(layer,blend,doc);
    let root=layer,copy;
    if(background) {
      copy=await copySky(doc,background,doc,'背景副本');
      if(copy.layers) {
        copy.move(layer,constants.ElementPlacement.PLACEAFTER);
        doc.activeLayers=[layer];
      } else layer.move(copy,constants.ElementPlacement.PLACEBEFORE);
    }
    if(copy || split) {
      const fromLayers=copy && !gray?[layer,copy]:[layer];
      if(split) {
        layer.opacity=100;
        if(!copy || gray) layer.blendMode=constants.BlendMode.NORMAL;
        const light=await write(doc,split,glowMeta,source.name+'_glow',api,report,context,null,glowBands);
        light.visible=true;light.opacity=100;
        light.blendMode=gray?constants.BlendMode.LINEARDODGE:constants.BlendMode.SCREEN;
        light.move(layer,constants.ElementPlacement.PLACEBEFORE);
        fromLayers.unshift(light);
      }
      const blendMode=gray?constants.BlendMode.LINEARLIGHT:copy?constants.BlendMode.NORMAL:constants.BlendMode.SCREEN;
      root=await doc.createLayerGroup({name:source.name+' · 星点加工合成',fromLayers,blendMode});
      if(!root) throw new Error('无法创建星点加工组，已停止应用。');
      if(split) root.blendMode=blendMode;
      if(gray && copy) {
        // Add light to the encoded correction before applying Linear Light,
        // keeping the negative difference intact even over a dark sky.
        if(!copy.layers) root.move(copy,constants.ElementPlacement.PLACEBEFORE);
        root=await doc.createLayerGroup({name:source.name+' · 天空与星点',fromLayers:[root,copy],
          blendMode:constants.BlendMode.NORMAL});
        if(!root) throw new Error('无法创建天空与星点组，已停止应用。');
      }
    }
    if(copy?.layers && (root.layers.length<2 || root.layers[root.layers.length-1].id!==copy.id))
      throw Error('无法将星点与云气组分开，已停止应用。');
    if(context.isCancelled) throw new Error('用户取消了操作。');
    // Archive the previous composite intact. Its inputs then already sit in
    // a hidden branch, so they won't acquire separate zero-opacity wrappers.
    for(const id of previous) {const old=findLayer(doc,id);if(old && old.id!==root.id) await archiveLayer(doc,old);}
    if(retirePair) await archiveLayer(doc,pair);
    else if(oldLight) await archiveLayer(doc,source.visible && source.opacity!==0?source:oldLight,[oldLight,source]);
    else await archiveLayer(doc,source);
    // A true Background is pinned and opaque. Its full-size Normal copy
    // covers it. Grouping can return null and hiding it survives undo.
    if(background && !background.isBackgroundLayer) await archiveLayer(doc,background,skyLayers(doc,background));
    // Place before the first input or archive. Placing *after* its upper
    // neighbour can insert the result inside an invisible archive in PS.
    const inputs=new Set([source.id,background?.id,...previous]);
    const containsInput=item=>inputs.has(item.id) || item.layers?.some(containsInput);
    const anchor=doc.layers.find(containsInput);
    if(!anchor) throw new Error('无法定位原图层，已停止应用。');
    const placed=()=>doc.layers[doc.layers.findIndex(item=>item.id===anchor.id)-1]?.id===root.id;
    if(!placed()) root.move(anchor,constants.ElementPlacement.PLACEBEFORE);
    if(!placed()) throw new Error('无法保留图层顺序，已停止应用。');
    app.activeDocument=doc;
    return {layer,root,background:copy?.layers?copy.layers[copy.layers.length-1]:copy};
  });
}

module.exports = {app, core, imaging, constants, layers, findLayer, archiveLayer, documentInfo, upload, write, starBlendModes, starEncoding, setStarBlendMode, canvasStarPreview, ownsStarPreview, readStarBasis, installStarBasis, showStarBasis, starView, showStarRegion, hideStarRegion, transaction, applyStarResult, uploadSelection, applySelection, uploadBackground, canvasBackgroundPreview, applyBackgroundResult, canvasFloatPreview:canvasBackgroundPreview, applyFloatResult:applyBackgroundResult, openStackLayers};
module.exports.copyOpaquePixels=copyStarPixels;
module.exports.readPackedResult=readStarResult;
module.exports.copySky=copySky;
module.exports.skyLayers=skyLayers;
module.exports.skyVisibility=skyVisibility;
module.exports.visibilityOf=visibilityOf;
module.exports.checkCloudBase=checkCloudBase;
module.exports.closeFloatPreview=closeFloatPreview;
