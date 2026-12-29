function QingchiDriver(operation,payload){
 const visible=e=>!!e&&e.getClientRects().length>0&&!e.closest?.('[aria-hidden="true"],[inert]')&&(typeof getComputedStyle!=='function'||(getComputedStyle(e).visibility!=='hidden'&&getComputedStyle(e).display!=='none'&&getComputedStyle(e).opacity!=='0'));
 const host=location.hostname;
 const allowed=['chat.deepseek.com','www.qianwen.com','www.kimi.com','www.doubao.com','yuanbao.tencent.com','gemini.google.com','chatgpt.com'];
 if(!allowed.includes(host))return {ready:false,login_required:false,login_confirmed:false};
 const selectors=['textarea[placeholder]','textarea','[role="textbox"][contenteditable]:not([contenteditable="false"])','[contenteditable="plaintext-only"]','[role="textbox"][contenteditable="true"]','rich-textarea [contenteditable="true"]','[contenteditable="true"][data-placeholder]','#prompt-textarea','[contenteditable="true"]'];
 let editor=null;
 for(const s of selectors){editor=Array.from(document.querySelectorAll(s)).find(e=>visible(e)&&!e.disabled&&!e.readOnly);if(editor)break}
 const textOf=e=>{if(!e)return '';if(typeof e.value==='string')return e.value.trim();let node=e;if(e.cloneNode){node=e.cloneNode(true);const placeholder=e.getAttribute('placeholder')||e.getAttribute('data-placeholder')||'';node.querySelectorAll('[contenteditable="false"],[aria-hidden="true"]').forEach(x=>{if(x.getAttribute('aria-hidden')==='true'||placeholder&&x.textContent.trim()===placeholder)x.remove()})}return (node.textContent??node.innerText??'').replace(/[\u200b-\u200d\ufeff]/g,'').trim()};
 const normalize=v=>v.replace(/\s+/g,'').trim();
 const matchesPrompt=(text,prompt)=>!!prompt&&[1,2,3].some(n=>normalize(text)===normalize(prompt.repeat(n)));
 const buttons=Array.from(document.querySelectorAll('button,[role="button"],a')).filter(visible);
 const labels=e=>(e.getAttribute('aria-label')||e.getAttribute('title')||e.innerText||'').trim();
 const login=buttons.some(e=>/^(登录|立即登录|登录\s*[\/／]\s*注册|登录后使用|Log in|Sign in)$/i.test(labels(e)))||/\/(sign_in|login|signin)(\/|$)/i.test(location.pathname);
 const profileSelectors={
  'chat.deepseek.com':['[class*="sidebar"] .ds-avatar','aside .ds-avatar','[data-testid="user-profile"]','.ede5bc47 > img.fdf01f38'],
  'www.qianwen.com':['[class*="sidebar"] [class*="user-avatar"]','[data-testid="user-avatar"]','[aria-label="个人中心"]'],
  'www.kimi.com':['[class*="sidebar"] [class*="user-avatar"]','[class*="user-menu"] [class*="avatar"]'],
  'www.doubao.com':['[data-testid="user_profile"]','[data-testid="user-avatar"]','[class*="sidebar"] [class*="user-avatar"]'],
  'yuanbao.tencent.com':['[class*="user-info"] [class*="avatar"]','[class*="sidebar"] [class*="user-avatar"]']};
 const commonProfile='[data-testid="accounts-profile-button"],[data-testid="user-menu-button"],[aria-label*="Google 账号"],[aria-label*="Google Account"],[aria-label*="用户头像"],[aria-label*="账户菜单"],[aria-label*="Account menu"]';
 const deepseekHistory=host==='chat.deepseek.com'&&Array.from(document.querySelectorAll('a[href^="/a/chat/s/"]')).some(visible)&&Array.from(document.querySelectorAll('img')).some(e=>visible(e)&&!e.closest('.ds-markdown,[data-message-author-role]'));
 const profile=deepseekHistory||Array.from(document.querySelectorAll([commonProfile,...(profileSelectors[host]||[])].join(','))).some(visible)||buttons.some(e=>/^(退出登录|退出登陆|Log out|Sign out)$/.test(labels(e)));
 const findSend=()=>buttons.find(e=>!e.disabled&&e.getAttribute('aria-disabled')!=='true'&&/^(发送(?:消息|提示)?|提交|Send(?: message)?|Submit)(?:$|[（(，,：:\s])/i.test(labels(e)))||Array.from(document.querySelectorAll(host==='chat.deepseek.com'?'.ds-button--primary.ds-button--circle:not(.ds-button--disabled)':host==='www.kimi.com'?'.send-button-container:not(.disabled)':host==='yuanbao.tencent.com'?'#yuanbao-send-btn':host==='www.doubao.com'?'#flow-end-msg-send':'[data-testid="send-button"]')).find(e=>visible(e)&&!e.disabled&&e.getAttribute('aria-disabled')!=='true');
 const challenge=/验证您是真人|人机验证|Verify you are human|Just a moment/i.test((document.body?.innerText||'').slice(0,5000));
 const authModal=host==='www.kimi.com'&&/微信扫码登录/.test(document.body?.innerText||'')&&/手机号码登录/.test(document.body?.innerText||'')||host==='yuanbao.tencent.com'&&Array.from(document.querySelectorAll('.hyc-login__close')).some(visible);
 const notice=Array.from(document.querySelectorAll('dialog[open],[role="dialog"],mat-dialog-container')).filter(visible).map(e=>(e.innerText||'').slice(0,300)).join('；');
 // 用户消息是发送凭据；输入框里的任务号不能充当已发送凭据。
 const conversationHas=prompt=>{
  if(!prompt)return false;
  const userNodes=[...document.querySelectorAll('user-query,[data-message-author-role="user"],[data-message-role="user"],[data-role="user"],.segment-user,[data-testid="send_message"]')];
  if(userNodes.some(e=>!editor?.contains?.(e)&&normalize(e.textContent||e.innerText||'').includes(normalize(prompt))))return true;
  let text=normalize(document.body?.innerText||''),draft=normalize(textOf(editor));
  if(draft)text=text.replace(draft,'');
  return text.includes(normalize(prompt));
 };
 if(operation==='cleanup_probe'){
  if(authModal||challenge){const owned=(payload.jobs||[]).find(j=>j.conversation_url===location.origin+location.pathname&&(document.body?.innerText||'').includes(j.id));return owned?{job_id:owned.id,status:'failed',message:authModal?'官网要求先登录才能清理本次测试对话，完成登录后可重试':'网页需要验证，未执行测试对话清理'}:{status:'none'}};
  const body=normalize(document.body?.innerText||document.body?.textContent||''),draft=textOf(editor),jobs=payload.jobs||[],path=location.origin+location.pathname;
  let state=window.__qingchiProbeCleanup||payload.context;
  if(state&&(state.revision!==3||!jobs.some(j=>j.id===state.id&&(j.cleanup_attempt||'')===(state.attempt||'')))){delete window.__qingchiProbeCleanup;state=null}
  if(state)window.__qingchiProbeCleanup=state;
  const result=(status,message)=>({job_id:state.id,status,message,context:state});
  const point=e=>{const b=e.getBoundingClientRect(),x=b.x+b.width/2,y=b.y+b.height/2,hit=document.elementFromPoint(x,y);if(hit!==e&&!e.contains(hit)){state.blocked={label:labels(e),class:String(e.className||''),hit_class:String(hit?.className||''),hit_tag:hit?.tagName||''};return result('waiting','等待清理按钮不被遮挡')}state.last_control=labels(e);return {job_id:state.id,x,y,context:state}};
  if(state&&Date.now()-state.started>45000)return result('failed','无法确认测试对话已移除，请在官网检查此测试对话');
  if(state?.draft&&!draft){state.draft=false;if(!conversationHas(jobs.find(j=>j.id===state.id)?.prompt))return result('done','已清除未发送的测试草稿')}
  if(state?.guest&&state.requested&&host==='gemini.google.com'){
   const confirm=[...document.querySelectorAll('[role="dialog"],mat-dialog-container')].find(e=>visible(e)&&/清除当前对话|clear.*(?:current|chat)/i.test(e.innerText||''));
   const yes=confirm&&[...confirm.querySelectorAll('button,[role="button"]')].find(e=>visible(e)&&/^(发起新对话|Start new chat)$/i.test(labels(e)));
   if(yes)return point(yes);
  }
  if(state?.requested&&!body.includes(state.id)){
   const still=[...document.querySelectorAll('a[href]')].some(e=>{try{const u=new URL(e.href);return u.origin+u.pathname===state.url}catch{return false}})||host==='www.qianwen.com'&&[...document.querySelectorAll('[data-session-id]')].some(e=>e.getAttribute('data-session-id')===state.url.split('/').pop())||['yuanbao.tencent.com','www.doubao.com'].includes(host)&&[...document.querySelectorAll('[data-conversation-id]')].some(e=>e.getAttribute('data-conversation-id')===state.url.split('/').pop());
   if(!editor||still){state.absent=0;return result('waiting','等待测试对话移除完成')}
   state.absent=(state.absent||0)+1;
   if(state.absent>=3)return result('done',state.guest?'已清空访客测试上下文':'已移除本次通信测试对话');
   return result('waiting','正在确认测试对话已移除');
  }
  // 折叠的用户消息仍保留全文；仅在用户消息节点内核对完整测试提示词。
  const evidence=[body,...[...document.querySelectorAll('[data-message-role="user"],[data-message-author-role="user"],[data-role="user"],user-query')].map(e=>normalize(e.textContent||''))];
  const job=jobs.find(j=>matchesPrompt(draft,j.prompt)||evidence.some(text=>text.includes(j.id)&&text.includes(j.probe_nonce)&&text.includes(normalize(j.prompt))));
  if(!job)return {status:'none'};
  if(job.conversation_url&&job.conversation_url!==path)return {job_id:job.id,status:'failed',message:'测试对话地址已变化，未执行删除'};
  if(!state||state.id!==job.id)state=window.__qingchiProbeCleanup={id:job.id,url:path,started:Date.now(),revision:3,attempt:job.cleanup_attempt||''};
  if(Date.now()-state.started>35000)return result('failed','无法安全完成测试对话清理，请在官网移除此测试对话');
  if(matchesPrompt(draft,job.prompt)){
   editor.focus();if(document.activeElement!==editor&&!editor.contains?.(document.activeElement))return result('waiting','等待测试会话菜单'+(state.requested?'：已请求移除':''));if(editor.tagName==='TEXTAREA')editor.setSelectionRange(0,editor.value.length);else{const range=document.createRange();range.selectNodeContents(editor);const s=window.getSelection();s.removeAllRanges();s.addRange(range)}
   state.draft=true;return {job_id:job.id,clear_draft:true,context:state};
  }
  if(draft||[...new Set((body.match(/QCHI-[a-f0-9]{24}/g)||[]))].some(id=>id!==job.id))return {job_id:job.id,status:'failed',message:'检测到其他草稿或任务，未删除对话'};
  // 访客没有账户会话历史；仅在完整任务及随机码匹配、无其他任务或草稿时重置本页上下文。
  if(host==='chatgpt.com'&&login&&location.pathname.startsWith('/uc/')&&!state.requested){state.guest=true;state.requested=true;return {job_id:state.id,reset_guest:true,context:state}}
  const onScreen=e=>{if(!visible(e))return false;const b=e.getBoundingClientRect();return b.width>0&&b.height>0&&b.x+b.width>0&&b.y+b.height>0&&b.x<innerWidth&&b.y<innerHeight};
  if(host==='www.kimi.com'&&document.querySelector('.sidebar-slot.is-mobile-collapsed')){const open=document.querySelector('[aria-label="展开导航"]');if(onScreen(open))return point(open)}
  const dialogs=[...document.querySelectorAll('[role="dialog"],.ds-modal,.ds-dialog,mat-dialog-container'+(host==='www.kimi.com'?',.modal-container':'')+(host==='yuanbao.tencent.com'?',.t-dialog':''))].filter(visible);
  const deletion=/^(删除|删除对话|删除会话|删除此对话|删除该对话|确认删除|确定|Delete|Delete chat|Confirm)$/i;
  for(const dialog of dialogs){if(!/删除|delete/i.test(dialog.innerText||'')||!state.menu&&!/删除.{0,12}(对话|会话|聊天)|delete.{0,20}(chat|conversation)/i.test(dialog.innerText||''))continue;const yes=[...dialog.querySelectorAll('button,[role="button"]')].find(e=>visible(e)&&!e.disabled&&deletion.test(labels(e)));if(yes){state.menu=true;state.requested=true;return point(yes)}}
  if(state.menu){
   const item=[...document.querySelectorAll('[role="menuitem"],.ds-dropdown-menu-option,.yb-dropdown__item,button,[role="button"]')].find(e=>visible(e)&&/^(删除|删除对话|删除会话|删除此对话|Delete|Delete chat)$/i.test(labels(e)));
   if(item&&!state.requested){state.requested=true;return point(item)}
   return result('waiting','等待会话删除菜单或确认框');
  }
  const link=[...document.querySelectorAll('a[href]')].find(e=>{try{const u=new URL(e.href);return u.origin+u.pathname===path&&u.pathname!=='/'}catch{return false}})||host==='www.qianwen.com'&&[...document.querySelectorAll('[data-session-active="true"][data-session-id]')].find(e=>e.getAttribute('data-session-id')===path.split('/').pop())||['yuanbao.tencent.com','www.doubao.com'].includes(host)&&[...document.querySelectorAll('[data-conversation-id]')].find(e=>e.getAttribute('data-conversation-id')===path.split('/').pop());
  if(link&&!onScreen(link)){link.scrollIntoView?.({block:'nearest'});return result('waiting','等待测试会话出现在可操作位置')}
  if(link&&onScreen(link)){
   let parent=link;
   for(let i=0;i<3&&parent;i++,parent=parent.parentElement){
    // 不向包含其他会话的祖先容器寻找“更多”，避免打开错误会话的菜单。
    if(i&&[...parent.querySelectorAll('a[href]')].filter(e=>/\/a\/chat\/s\//.test(e.getAttribute('href')||e.href||'')).length>1)break;
    const more=[...parent.querySelectorAll('button,[role="button"],.ds-icon-button,[class*="more"],[class*="menu-trigger"],.ds-dropdown-menu-trigger')].find(e=>e!==link&&onScreen(e)&&(/更多|操作|More|Options/i.test(labels(e))||!labels(e)));
    if(more){const target=point(more);if(target.x!==undefined)state.menu=true;return target}
   }
   if(host==='www.doubao.com'&&login&&Date.now()-state.started>12000)return result('failed','豆包访客页面未取得本次对话的删除入口；未清除Cookie，请在官网核对处理');
   return {...point(link),hover:true};
  }
  const next=buttons.find(e=>/^(新对话|新聊天|开启新对话|新建对话|发起新对话|New chat|Start new chat)$/i.test(labels(e)));
  if(login&&next){state.guest=true;state.requested=true;return point(next)}
  return result('waiting','未取得清理入口；登录按钮='+login+'，新对话入口='+!!next+'，当前会话链接='+!!link);
 }
 if(operation==='ack'){
  const draft=textOf(editor);
  const task=(payload.prompt.match(/QCHI-[a-f0-9]{24}/)||[])[0];
  const busy=buttons.some(e=>/^(停止回答|停止生成|Stop generating|Stop response)$/i.test(labels(e)))||Array.from(document.querySelectorAll('[data-testid="stop-button"]')).some(visible);
  return {confirmed:!!task&&conversationHas(payload.prompt)};
 }
 if(operation==='state')return {draft_task:(textOf(editor).match(/QCHI-[a-f0-9]{24}/)||[])[0]||'',draft_is_probe:textOf(editor).startsWith('这是清池工作台的通信测试'),has_draft:!!textOf(editor),ready:!!editor&&!challenge&&!authModal,login_required:authModal||!editor&&login,login_confirmed:!!editor&&profile&&!login&&!challenge,guest_available:!!editor&&login&&!challenge,auth_evidence:editor&&profile&&!login&&!challenge?(deepseekHistory?'已识别账户头像、个人会话历史和可用对话框':'已识别账号菜单和可用对话框'):editor&&login?'访客对话可用，网页仍显示登录入口':login?'网页提示需要登录':editor?'网页输入框可用，尚未取得账号标识':'正在等待网页加载',last_reply_chars:Array.from(document.querySelectorAll('model-response')).at(-1)?.innerText.length||0,page_has_task:/QCHI-[a-f0-9]{24}/.test(document.body?.innerText||''),reply_nodes:document.querySelectorAll('model-response,[data-message-author-role=assistant],[data-message-role=assistant],.ds-markdown').length,editor_chars:textOf(editor).length,send_ready:!!findSend(),notice,attention:authModal?'请在官网窗口完成登录':challenge?'请在登录窗口完成人机验证':notice?'网页弹窗待处理：'+notice:!editor&&login?'需要登录':!editor?'网页加载中或未识别到输入框':''};
 if(operation!=='send'||!editor)return {sent:false};
 if(authModal||challenge)return {sent:false,reason:'请先在官网完成登录或人机验证'};
 if(conversationHas(payload.prompt))return {already_sent:true};
 const draft=textOf(editor),replacing=payload.replace_draft&&matchesPrompt(draft,payload.replace_draft);
 if(draft&&normalize(draft)!==normalize(payload.prompt)&&!replacing)return {sent:false,reason:'编辑框已有内容，等待用户处理'};
 if(normalize(draft)===normalize(payload.prompt)){
  const send=findSend();
  if(!send||send.disabled)return {sent:false,reason:'等待发送按钮就绪'};
  const bounds=send.getBoundingClientRect(),x=bounds.x+bounds.width/2,y=bounds.y+bounds.height/2,hit=document.elementFromPoint(x,y);
  if(hit!==send&&!send.contains?.(hit))return {sent:false,reason:'发送按钮被遮挡，请检查官网弹窗'};
  return {clicked:true,x,y};
 }
 editor.focus();
 if(document.activeElement!==editor&&!editor.contains?.(document.activeElement))return {sent:false,reason:'请先关闭遮挡输入框的登录或授权窗口'};
 if(editor.tagName==='TEXTAREA'||editor.tagName==='INPUT')editor.setSelectionRange(0,(editor.value||'').length);
 else{const range=document.createRange();range.selectNodeContents(editor);const selection=window.getSelection();selection.removeAllRanges();selection.addRange(range)}
 return {needs_input:true};
}
