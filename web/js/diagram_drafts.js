import { get, post, put, del } from './core.js';

const url='/v2/diagrams/drafts';

// Только один запрос записи одновременно. Снимок, изменившийся во время записи,
// попадает в следующую запись с уже полученным номером ревизии.
export function draftStore(describe, notify) {
  let draft=null, stored='', timer=0, writing=null, error=null;
  function reset(next=null) {
    clearTimeout(timer);
    draft=next;
    stored=next ? JSON.stringify(next.scene) : '';
    error=null;
  }
  function queue() {
    clearTimeout(timer);
    timer=setTimeout(()=>flush().catch(()=>{}),900);
  }
  async function flush() {
    clearTimeout(timer);
    if (writing) await writing;
    if (writing) return flush();
    const {scene,doc,dirty}=describe();
    const value=JSON.stringify(scene);
    if ((!draft&&!dirty)||value===stored) return;
    error=null;
    const body={scene:JSON.parse(value)};
    const request=draft
      ? put(url+'/'+draft.draft_id,{...body,revision:draft.revision})
      : post(url,{...body,diagram_id:doc?.diagram_id,base_version:doc?.version,head_version:doc?.current_version});
    writing=request.then(response=>{
      draft={...draft,...response,name:body.scene.name};
      stored=value;
    }).catch(err=>{error=err;throw err;}).finally(()=>{writing=null;notify();});
    notify();
    await writing;
  }
  async function discard() {
    clearTimeout(timer);
    if (writing) await writing;
    if (draft) await del(url+'/'+draft.draft_id+'?revision='+draft.revision);
    reset();
  }
  return {
    queue,flush,discard,reset,read:id=>get(url+'/'+id),
    current:()=>draft,
    ref:()=>draft?{draft_id:draft.draft_id,revision:draft.revision}:undefined,
    wait:async()=>{clearTimeout(timer);if(writing) await writing.catch(()=>{});},
    ready:()=>!writing&&draft&&stored===JSON.stringify(describe().scene),
    status(){
      if (error) return 'Черновик не сохранён · '+error.message;
      if (writing) return 'Сохраняю черновик…';
      if (draft && stored===JSON.stringify(describe().scene)) return 'Черновик сохранён · '+
        new Date(draft.updated_at).toLocaleTimeString('ru');
      return describe().dirty?'Есть изменения':'';
    },
  };
}
