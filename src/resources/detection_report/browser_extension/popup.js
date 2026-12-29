const message=t=>document.querySelector('#status').textContent=t;
async function active(){const [tab]=await chrome.tabs.query({active:true,currentWindow:true});if(!tab?.url?.startsWith('https://'))throw Error('请先打开需要使用的AI官网页面');return tab}
async function inject(tab){await chrome.scripting.executeScript({target:{tabId:tab.id},files:['service.js','extractor.js','content.js']})}
async function enable(){
 const tab=await active(),origin=new URL(tab.url).origin;
 if(!await chrome.permissions.request({origins:[origin+'/*']}))throw Error('当前网站未获授权');
 const cfg=await chrome.storage.local.get('enabledOrigins');await chrome.storage.local.set({enabledOrigins:[...new Set([...(cfg.enabledOrigins||[]),origin])]});
 const id='site-'+origin.replace(/[^a-z0-9]/gi,'_');
 const registered=await chrome.scripting.getRegisteredContentScripts();
 if(!registered.some(x=>x.id===id))await chrome.scripting.registerContentScripts([{id,matches:[origin+'/*'],js:['service.js','extractor.js','content.js'],runAt:'document_idle',persistAcrossSessions:true}]);
 await inject(tab);message('当前网站已启用。生成完成后会自动读回；可关闭此弹窗。');
}
document.querySelector('#pair').onclick=async()=>{try{const pairingCode=document.querySelector('#code').value.trim();if(!pairingCode)throw Error('请输入绑定码');await chrome.storage.local.set({pairingCode});const r=await chrome.runtime.sendMessage({type:'ping'});if(!r.ok)throw Error(r.error);message('已连接本机工作台。请在AI页面启用自动读回。');await chrome.runtime.sendMessage({type:'flush'})}catch(e){message(e.message)}};
document.querySelector('#enable').onclick=()=>enable().catch(e=>message(e.message));
document.querySelector('#read').onclick=async()=>{try{const tab=await active();await inject(tab);const r=await chrome.tabs.sendMessage(tab.id,{type:'capture-now'});if(!r?.ok)throw Error(r?.error||'未读取到回复');message(r.queued?'已暂存，待本机工作台恢复后重试':r.duplicate?'该回复已经接收':'回复已回传，返回工作台审校')}catch(e){message(e.message)}};
document.querySelector('#disable').onclick=async()=>{try{const tab=await active(),origin=new URL(tab.url).origin;const cfg=await chrome.storage.local.get('enabledOrigins');await chrome.storage.local.set({enabledOrigins:(cfg.enabledOrigins||[]).filter(x=>x!==origin)});message('当前网站已停止自动读回')}catch(e){message(e.message)}};
chrome.storage.local.get(['pairingCode','lastError','queue']).then(cfg=>{document.querySelector('#code').value=cfg.pairingCode||'';message(cfg.lastError||((cfg.queue||[]).length?'有暂存回复等待工作台接收':'等待连接工作台'))});
