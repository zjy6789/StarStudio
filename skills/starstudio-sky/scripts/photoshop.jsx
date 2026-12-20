// Run via photoshop.ps1. No saved preferences, no in-place writes to either input.
(function (request) {
    function check(ok, reason) { if (!ok) throw new Error(reason); }
    function quote(s) {
        return '"' + String(s).replace(/["\\\x00-\x1f\u2028\u2029]/g, function (c) {
            return '\\u' + ('0000'+c.charCodeAt(0).toString(16)).slice(-4);
        }) + '"';
    }
    // ExtendScript does not always provide JSON.
    function json(value) {
        var items = [], i;
        if (value === null || value === undefined) return 'null';
        if (typeof value === 'string') return quote(value);
        if (typeof value !== 'object') return String(value);
        if (value instanceof Array) {
            for (i=0; i<value.length; i++) items.push(json(value[i]));
            return '['+items.join(',')+']';
        }
        for (i in value) if (value.hasOwnProperty(i)) items.push(quote(i)+':'+json(value[i]));
        return '{'+items.join(',')+'}';
    }
    function identity(doc) {
        var icc = null;
        if (doc.colorProfileType !== ColorProfileType.NONE) icc = doc.colorProfileName;
        return {id:doc.id, name:doc.name, w:doc.width.as('px'), h:doc.height.as('px'),
                depth:String(doc.bitsPerChannel), mode:String(doc.mode), icc:icc};
    }
    function scan(parent, prefix, out, visible) {
        var i, item, key, group;
        for (i=0; i<parent.layers.length; i++) {
            item=parent.layers[i]; key=prefix+String(i);
            group=item.typename==='LayerSet';
            out.push({key:key, name:item.name, id:item.id, group:group, visible:item.visible,
                      effective:!!(visible && item.visible && item.opacity>0), blend:String(item.blendMode),
                      opacity:item.opacity, clipped:!group && item.grouped});
            if (group) scan(item,key+'.',out,visible && item.visible && item.opacity>0);
        }
    }
    function documentByID(id) {
        for (var i=0; i<app.documents.length; i++) if (app.documents[i].id===id) return app.documents[i];
        throw new Error('DOCUMENT_CHANGED');
    }
    function at(doc, key, name, id) {
        check(/^\d+(\.\d+)*$/.test(key),'NEED_LAYER_KEY');
        var parts=key.split('.'), item=doc;
        for (var i=0; i<parts.length; i++) {
            check(item.layers && Number(parts[i])<item.layers.length,'LAYER_CHANGED');
            item=item.layers[Number(parts[i])];
        }
        check(item.name===name && (id===null || item.id===id),'LAYER_CHANGED');
        return item;
    }
    function run() {
        var i, doc, desc, group, source, target, layer, result, copy;
        if (request.mode==='inspect') {
            var list=[];
            for (i=0; i<app.documents.length; i++) list.push(identity(app.documents[i]));
            result={documents:list,active:list.length ? app.activeDocument.id : null};
            if (request.document>0) {
                doc=documentByID(request.document);
                result.layers=[];
                scan(doc,'',result.layers,true);
            }
            return result;
        }
        check(request.mode==='copy' || request.mode==='transfer','UNKNOWN_MODE');
        doc=documentByID(request.document);
        check(doc.name===request.documentName && app.activeDocument.id===doc.id,'TARGET_CHANGED');
        check(!/^(星点加工预览|云气增强预览|缩星快速预览)/.test(doc.name),'PREVIEW_NOT_SOURCE');
        if (request.mode==='transfer') {
            source=documentByID(request.source);
            check(doc.id!==source.id && source.name===request.sourceName,'SOURCE_CHANGED');
            desc=identity(doc); target=identity(source);
            check(desc.w===target.w && desc.h===target.h && desc.icc && desc.icc===target.icc &&
                  doc.mode===DocumentMode.RGB && doc.bitsPerChannel===BitsPerChannelType.SIXTEEN &&
                  target.mode===desc.mode && target.depth===desc.depth,'SIZE_DEPTH_OR_ICC');
            group=at(source,request.groupKey,request.groupName,request.groupID);
            check(group.typename==='LayerSet' && group.visible && group.opacity>0 &&
                  group.blendMode===BlendMode.PASSTHROUGH && /^云气增强 · /.test(group.name),'NEED_SKY_GROUP');
            check(group.layers.length>=1 && group.layers.length<=2,'UNEXPECTED_LAYER_COUNT');
            for (i=0;i<group.layers.length;i++) {
                var child=group.layers[i];
                check(child.typename==='ArtLayer' && child.kind===LayerKind.NORMAL &&
                      !child.grouped && child.blendMode===BlendMode.LINEARLIGHT,
                      'ONLY_LINEAR_LIGHT');
            }
            layer=at(doc,request.anchorKey,request.anchorName,request.anchorID);
            check(layer.visible && layer.opacity===100 && layer.typename==='ArtLayer' &&
                  layer.kind===LayerKind.NORMAL && layer.fillOpacity===100 &&
                  !layer.grouped && layer.blendMode===BlendMode.NORMAL,'NEED_VISIBLE_BASE');
            var parent=layer.parent, siblings=parent.layers, index=-1;
            for (i=0;i<siblings.length;i++) {
                if (siblings[i].id===layer.id) index=i;
                check(siblings[i].name!==group.name,'EXISTING_GROUP');
            }
            check(index>=0 && !(index>0 && siblings[index-1].typename==='ArtLayer' &&
                  siblings[index-1].grouped),'CHECK_CLIPPING_CHAIN');
            while (parent.typename==='LayerSet') {
                check(parent.visible && parent.opacity>0, 'HIDDEN_PARENT');
                parent=parent.parent;
            }
        }
        copy=doc.duplicate('Star Studio · '+doc.name+' · '+new Date().getTime(),false);
        check(copy.id!==doc.id && (!source || copy.id!==source.id),'NO_NEW_DOCUMENT');
        try {
            app.activeDocument=copy;
            if (source) {
                var anchor=at(copy,request.anchorKey,request.anchorName,null);
                app.activeDocument=source;
                group=at(source,request.groupKey,request.groupName,request.groupID);
                var inserted=group.duplicate(copy,ElementPlacement.PLACEATBEGINNING);
                app.activeDocument=copy;
                if (!inserted || !inserted.parent || inserted.parent.typename!=='Document' || inserted.parent.id!==copy.id)
                    inserted=copy.layers[0];
                check(inserted.typename==='LayerSet' && inserted.name===group.name &&
                      inserted.parent.id===copy.id,'DUPLICATION_FAILED');
                if (copy.layers.length<2 || copy.layers[1].id!==anchor.id)
                    inserted.move(anchor,ElementPlacement.PLACEBEFORE);
                var around=anchor.parent.layers, adjacent=false;
                for (i=0;i<around.length-1;i++) if (around[i].id===inserted.id && around[i+1].id===anchor.id) adjacent=true;
                check(adjacent && inserted.layers.length===group.layers.length &&
                      inserted.blendMode===group.blendMode && Math.abs(inserted.opacity-group.opacity)<.01,'VERIFY_GROUP');
                for(i=0;i<group.layers.length;i++) {
                    var a=inserted.layers[i], b=group.layers[i];
                    check(a.name===b.name && a.visible===b.visible && a.blendMode===b.blendMode &&
                          Math.abs(a.opacity-b.opacity)<.01,'VERIFY_CHILD');
                }
            }
            result=identity(copy); result.saved=false;
            return result;
        } catch (e) {
            app.activeDocument=doc;
            throw new Error('CHECK_UNSAVED_COPY_'+copy.id+' '+String(e));
        }
    }
    try {return json({ok:true,result:run()});}
    catch (err) {return json({ok:false,error:String(err)});}
})(/* STARSTUDIO_REQUEST */null);
