(function(root){
 const marker=/QCHI-[a-f0-9]{24}/g;
 const platformSelectors={
  'chatgpt.com':['[data-message-author-role="assistant"]','[data-message-role="assistant"] [data-assistant-markdown-root]','[data-message-role="assistant"] [data-assistant-markdown]','[data-message-role="assistant"]'],
  'gemini.google.com':['model-response .model-response-text','model-response message-content','model-response'],
  'chat.deepseek.com':['[data-role="assistant"] .ds-markdown','.ds-markdown'],
  'www.qianwen.com':['[data-role="assistant"]','[class*="assistant"] [class*="markdown"]','[class*="answer"] [class*="markdown"]'],
  'www.kimi.com':['.segment-assistant .markdown','.segment-assistant','[data-role="assistant"]'],
  'www.doubao.com':['[data-testid="receive_message"] [data-testid="message_text_content"]','[data-testid="receive_message"]','[data-role="assistant"]','[class*="assistant"] [class*="markdown"]'],
  'yuanbao.tencent.com':['.agent-chat__list__item--ai .hyc-content-md','[class*="agent-chat"] .hyc-content-md','[data-role="assistant"]']
 };
 const isPrompt=text=>/请作为水产微生物报告撰稿者|仅输出JSON，结构为|【清池固定报告写作规范/.test(text);
 function looksReport(text){return /interpretation|limitations|recommendations|菌群知识解读|菌群解释|方法学局限|后续核实建议/.test(text)&&text.length>=40&&!isPrompt(text)}
 function extract(doc,host){
  const selectors=[...(platformSelectors[host]||[]),'[data-message-author-role="assistant"]','[data-role="assistant"]','[class*="markdown"]'];
  let result=null;
  for(const selector of selectors){
   const nodes=Array.from(doc.querySelectorAll(selector)).filter(el=>el.getClientRects().length&&!el.closest('[data-message-author-role="user"],[data-message-role="user"],[data-user-message-bubble],user-query,[data-role="user"],textarea,[contenteditable="true"]'));
   const matches=nodes.map(el=>({text:(el.innerText||'').trim(),selector,node:el})).filter(x=>x.text.length>0&&!isPrompt(x.text));
   if(matches.length){result=matches[matches.length-1];break}
  }
  if(!result)return null;
  // 只取回复之前的任务号；回复下方的新提示词不能把旧回复归给新任务。
  const bodyText=doc.body?.innerText||'',replyAt=bodyText.lastIndexOf(result.text);
  const promptIds=[];
  for(const el of doc.querySelectorAll('user-query,[data-message-author-role="user"],[data-message-role="user"],[data-role="user"]')){
   if(el.compareDocumentPosition&&(el.compareDocumentPosition(result.node)&4))promptIds.push(...((el.textContent||el.innerText||'').match(marker)||[]));
  }
  const taskIds=(result.text.match(marker)||[]),pageIds=promptIds.length?promptIds:(replyAt<0?'':bodyText.slice(0,replyAt)).match(marker)||[];
  const turn=result.node.closest('[data-message-role="assistant"]');
  const incomplete=host==='chatgpt.com'&&!!turn&&typeof turn.hasAttribute==='function'&&!turn.hasAttribute('data-message-complete');
  const streaming=host==='www.doubao.com'&&!!result.node.closest('[data-streaming="true"]');
  delete result.node;
  result.task_id=taskIds[taskIds.length-1]||pageIds[pageIds.length-1]||'';
  const stop=Array.from(doc.querySelectorAll('button,[role="button"]')).some(el=>el.getClientRects().length&&/^(停止回答|停止生成|Stop generating|Stop response)$/i.test((el.innerText||el.getAttribute('aria-label')||'').trim()));
  result.busy=incomplete||streaming||stop||Array.from(doc.querySelectorAll('[data-testid="stop-button"],button[aria-label="停止"],button[aria-label="Stop"]')).some(el=>el.getClientRects().length);
  return result;
 }
 root.QingchiCollector={extract,looksReport};
 if(typeof module!=='undefined')module.exports=root.QingchiCollector;
})(typeof globalThis!=='undefined'?globalThis:this);
