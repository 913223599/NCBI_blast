(()=>{
 if(globalThis.__qingchiReplyObserver)return;
 globalThis.__qingchiReplyObserver=true;
 let previous='',changedAt=0,lastSent='',sending=false,enabled=false;
 async function settings(){const c=await chrome.storage.local.get(['enabledOrigins']);enabled=(c.enabledOrigins||[]).includes(location.origin)}
 async function capture(manual=false){
  if(!enabled&&!manual)return {ok:false,error:'请先在扩展中启用当前网站'};
  const chosen=manual?String(window.getSelection()||'').trim():'';
  const reply=chosen?{text:chosen,task_id:'',busy:false}:QingchiCollector.extract(document,location.hostname);
  if(!reply)return {ok:false,error:'尚未识别到报告回复。等待生成完成，或选中回复正文后重试。'};
  const testing=location.origin===globalThis.QINGCHI_BASE_URL&&location.pathname==='/api/other_tools/detection_report/ai/helper-test';
  if(!manual&&!testing&&!reply.task_id)return;
  const signature=location.pathname+'\n'+reply.task_id+'\n'+reply.text;
  if(signature!==previous){previous=signature;changedAt=Date.now();if(!manual)return}
  if(!manual&&(reply.busy||Date.now()-changedAt<5000||signature===lastSent||sending))return;
  sending=true;
  try{
   const response=await chrome.runtime.sendMessage(testing?{type:'self-test',payload:{text:reply.text,nonce:new URL(location.href).searchParams.get('nonce')}}:{type:'capture',payload:{text:reply.text,url:location.origin+location.pathname,task_id:reply.task_id}});
   if(response?.ok)lastSent=signature;
   return response;
  }catch(e){return {ok:false,error:e.message}}finally{sending=false}
 }
 chrome.storage.onChanged.addListener((changes,area)=>{if(area==='local'&&changes.enabledOrigins)settings()});
 chrome.runtime.onMessage.addListener((msg,sender,reply)=>{if(msg.type==='capture-now'){capture(true).then(reply);return true}});
 settings();setInterval(()=>capture().catch(()=>{}),1500);
})();
