importScripts('service.js');
const BASE=globalThis.QINGCHI_BASE_URL;
try{importScripts('bootstrap.js')}catch(e){}
async function bootstrap(){
 if(globalThis.QINGCHI_BOOTSTRAP){await chrome.storage.local.set(globalThis.QINGCHI_BOOTSTRAP);}
 try{await request('/api/other_tools/detection_report/ai/bridge/heartbeat',{})}catch(e){}
}
let flushing=false;
async function request(path,body){
 const cfg=await chrome.storage.local.get('pairingCode');
 if(!cfg.pairingCode)throw Error('请先输入工作台绑定码');
 const r=await fetch(BASE+path,{method:'POST',headers:{'Content-Type':'application/json','X-Qingchi-Token':cfg.pairingCode},body:JSON.stringify(body)});
 const j=await r.json();if(!r.ok)throw Error(j.detail||j.error||'工作台接收失败');return j;
}
async function flush(){
 if(flushing)return;flushing=true;
 try{
  const cfg=await chrome.storage.local.get(['queue','pairingCode']);if(!cfg.pairingCode)return;
  await request('/api/other_tools/detection_report/ai/bridge/heartbeat',{});
  const queue=cfg.queue||[];const delivered=new Set();
  const key=item=>JSON.stringify([item.url,item.task_id,item.text]);
  for(const item of queue){try{await request('/api/other_tools/detection_report/ai/bridge/capture',item);delivered.add(key(item))}catch(e){}}
  const fresh=await chrome.storage.local.get('queue');const pending=(fresh.queue||[]).filter(item=>!delivered.has(key(item)));
  await chrome.storage.local.set({queue:pending,lastContact:new Date().toISOString(),lastError:pending.length?'部分回复等待重试':''});
 }catch(e){await chrome.storage.local.set({lastError:e.message})}finally{flushing=false}
}
async function capture(payload){
 const cfg=await chrome.storage.local.get('pairingCode');if(!cfg.pairingCode)return {ok:false,error:'请先绑定工作台'};
 try{
  const result=await request('/api/other_tools/detection_report/ai/bridge/capture',payload);
  await chrome.storage.local.set({lastContact:new Date().toISOString(),lastError:'',lastResult:result});return result;
 }catch(e){
  const {queue=[]}=await chrome.storage.local.get('queue');
  if(!queue.some(x=>x.url===payload.url&&x.task_id===payload.task_id&&x.text===payload.text))queue.push(payload);
  await chrome.storage.local.set({queue:queue.slice(-20),lastError:e.message});
  return {ok:true,queued:true,message:'已暂存，工作台恢复后重试'};
 }
}
chrome.runtime.onMessage.addListener((msg,sender,reply)=>{
 if(msg.type==='capture'){
  // 内容脚本不能伪造其他网站来源；仅接收当前发信页面的正文。
  if(!sender.tab||!sender.url||new URL(sender.url).origin!==new URL(msg.payload.url).origin){reply({ok:false,error:'来源不一致'});return}
  capture(msg.payload).then(reply);return true;
 }
 if(msg.type==='self-test'){
  if(!sender.url||!sender.url.startsWith(BASE+'/api/other_tools/detection_report/ai/helper-test')){reply({ok:false});return}
  request('/api/other_tools/detection_report/ai/bridge/self-test',msg.payload).then(reply).catch(e=>reply({ok:false,error:e.message}));return true;
 }
 if(msg.type==='ping'){request('/api/other_tools/detection_report/ai/bridge/heartbeat',{}).then(j=>reply({ok:true,...j})).catch(e=>reply({ok:false,error:e.message}));return true}
 if(msg.type==='flush'){flush().then(()=>reply({ok:true}));return true}
});
chrome.runtime.onInstalled.addListener(()=>{chrome.alarms.create('qingchi-retry',{periodInMinutes:.5});bootstrap()});
chrome.runtime.onStartup.addListener(()=>{chrome.alarms.create('qingchi-retry',{periodInMinutes:.5});flush()});
chrome.alarms.onAlarm.addListener(a=>{if(a.name==='qingchi-retry')flush()});
bootstrap();
