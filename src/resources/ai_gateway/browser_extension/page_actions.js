// Serialized into the selected official tab by chrome.scripting. Selectors need
// verification on live pages; this code does not read account credentials.
const PageActions = {
  selectReasoning: expectedHost => {
    if (location.protocol !== 'https:' || location.hostname !== expectedHost) return {status:'error', error:'网页地址已变化'};
    const visible = e => !!(e && e.getClientRects().length && !e.closest('[aria-hidden="true"],[inert]'));
    const find = name => [...document.querySelectorAll('span,div,button,[role="option"],[role="menuitem"]')]
      .find(e => visible(e) && (e.innerText || '').trim() === name && ![...e.children].some(c => (c.innerText || '').trim() === name));
    const activate = e => {
      const target = e?.closest('button,[role="button"],[role="option"],[role="menuitem"],[tabindex],[type="button"]') || e?.parentElement;
      if (!target || !visible(target) || target.getAttribute('aria-disabled') === 'true' || target.disabled) return false;
      target.click(); return true;
    };
    if (expectedHost === 'chat.deepseek.com') {
      const control = find('深度思考')?.closest('[aria-pressed]');
      if (!control) return {status:'unverified', error:'未识别深度思考开关'};
      if (control.getAttribute('aria-pressed') === 'true') return {status:'ready', reasoning:'深度思考', verified:true};
      if (control.getAttribute('aria-pressed') === 'false' && activate(control)) return {status:'waiting', message:'已请求启用深度思考'};
      return {status:'unverified', error:'无法确认深度思考状态'};
    }
    if (expectedHost === 'www.qianwen.com') {
      const current = [...document.querySelectorAll('[aria-haspopup="dialog"]')].find(e => visible(e) && /Qwen/i.test(e.innerText || ''));
      if (!current) return {status:'unverified', error:'未识别千问模型选择器'};
      const label = (current.innerText || '').trim();
      if (/Qwen3\.7-Max/i.test(label)) return {status:'ready', model:'Qwen3.7-Max', reasoning:'未确认', verified:true};
      const option = find('Qwen3.7-Max');
      if (option) {
        option.click();
        return {status:'waiting', message:'已请求选择 Qwen3.7-Max'};
      }
      if (current.getAttribute('aria-expanded') !== 'true' && activate(current)) return {status:'waiting', message:'正在读取可用模型'};
      return {status:'unverified', error:'未发现可用的 Qwen3.7-Max，请在官网核对'};
    }
    return {status:'unverified', error:'此平台尚未验证模型和推理模式选择'};
  },
  // A host may clear only a draft it previously journaled for a terminal task.
  // This function selects the verified owned draft; the host supplies a single
  // trusted Backspace and then verifies the page is empty. No history is touched.
  discardOwnedDraft: (expectedHost, allowedPrompts) => {
    if (location.protocol !== 'https:' || location.hostname !== expectedHost) return {error: '网页地址已变化，未操作。', code: 'HOST_CHANGED'};
    if (!Array.isArray(allowedPrompts) || !allowedPrompts.length) return {error: '没有可核对的已终态任务草稿，未操作。', code: 'NO_OWNED_PROMPTS'};
    const visible = e => !!(e && e.getClientRects().length && !e.disabled && !e.readOnly && e.getAttribute('aria-disabled') !== 'true');
    const selectors = ['#prompt-textarea', 'rich-textarea [contenteditable="true"]', 'textarea', '[role="textbox"][contenteditable="true"]', '[contenteditable="plaintext-only"]', '[contenteditable="true"]'];
    const editor = selectors.flatMap(selector => [...document.querySelectorAll(selector)]).find(visible);
    if (!editor) return {waiting: true, error: '输入框尚未就绪。', code: 'EDITOR_NOT_FOUND'};
    const current = (typeof editor.value === 'string' ? editor.value : editor.textContent || editor.innerText || '').replace(/[\u200b-\u200d\ufeff]/g, '').trim();
    const normalize = text => text.replace(/\s+/g, '').trim();
    const target = normalize(current);
    if (!target) return {clearDraft: false, empty: true};
    const owned = allowedPrompts.some(prompt => typeof prompt === 'string' && /AIGW-[A-Za-z0-9_-]+/.test(prompt) && prompt.trim().length >= 24 && [1, 2, 3].some(copies => target === normalize(prompt.repeat(copies))));
    if (!owned) return {error: '当前草稿与允许清理的测试任务不符，未选择或清除。', code: 'DRAFT_NOT_OWNED'};
    editor.focus();
    if (typeof editor.value === 'string' && typeof editor.setSelectionRange === 'function') editor.setSelectionRange(0, editor.value.length);
    else {
      const range = document.createRange(); range.selectNodeContents(editor);
      const selection = window.getSelection();
      if (!selection) return {error: '无法选择已核对的草稿，未清除。', code: 'SELECTION_FAILED'};
      selection.removeAllRanges(); selection.addRange(range);
    }
    return {clearDraft: true, verifiedChars: current.length};
  },
  // Starts a new empty conversation using an explicit official control only.
  // Existing messages/history are never removed or edited.
  newConversation: expectedHost => {
    if (location.protocol !== 'https:' || location.hostname !== expectedHost) return {error: '网页地址已变化，未操作。', code: 'HOST_CHANGED'};
    const visible = e => !!(e && e.getClientRects().length && !e.disabled && e.getAttribute('aria-disabled') !== 'true' && !e.closest?.('[aria-hidden="true"],[inert]'));
    const label = e => (e.getAttribute('aria-label') || e.getAttribute('title') || e.innerText || '').trim();
    const names = /^(新对话|新聊天|开启新对话|新建对话|发起新对话|New chat|Start new chat|New conversation)$/i;
    const candidates = [...document.querySelectorAll('button,[role="button"],a')].filter(visible);
    const control = candidates.find(e => names.test(label(e)) || e.matches?.('[data-testid="new-chat-button"],[data-test-id="new-chat-button"]'));
    if (!control) return {waiting: true, code: 'NEW_CHAT_NOT_FOUND', error: '未找到明确的新对话按钮，未操作。'};
    control.scrollIntoView?.({block: 'nearest', inline: 'nearest'});
    const rect = control.getBoundingClientRect(), x = rect.x + rect.width / 2, y = rect.y + rect.height / 2;
    const hit = document.elementFromPoint(x, y);
    if (hit !== control && !control.contains(hit)) return {waiting: true, code: 'NEW_CHAT_COVERED', error: '新对话按钮被遮挡，未操作。'};
    return {readyToClick: true, x, y, action: 'newConversation'};
  },
  // Trusted-input hosts call this before and after CDP Input.insertText. This
  // function never types, clicks, clears drafts, or changes the conversation.
  prepare: (prompt, expectedHost) => {
    if (location.protocol !== 'https:' || location.hostname !== expectedHost) return {error: '网页地址已变化，未发送。', code: 'HOST_CHANGED'};
    const visible = e => !!(e && e.getClientRects().length && !e.disabled && !e.readOnly && e.getAttribute('aria-disabled') !== 'true' && !e.classList?.contains('ds-button--disabled'));
    const textOf = e => {
      if (typeof e.value === 'string') return e.value.replace(/[\u200b-\u200d\ufeff]/g, '').trim();
      let node = e;
      if (e.cloneNode) {
        node = e.cloneNode(true);
        const placeholder = e.getAttribute('placeholder') || e.getAttribute('data-placeholder') || '';
        node.querySelectorAll('[contenteditable="false"],[aria-hidden="true"],[data-slate-placeholder="true"],[class*="placeholder"]').forEach(child => {
          if (child.getAttribute('aria-hidden') === 'true' || child.getAttribute('data-slate-placeholder') === 'true' || /placeholder/i.test(String(child.className || '')) || (placeholder && child.textContent.trim() === placeholder)) child.remove();
        });
      }
      return (node.textContent ?? node.innerText ?? '').replace(/[\u200b-\u200d\ufeff]/g, '').trim();
    };
    const normalize = text => text.replace(/\s+/g, '').trim();
    const editorSelectors = ['#prompt-textarea', 'rich-textarea [contenteditable="true"]', 'textarea', '[role="textbox"][contenteditable="true"]', '[contenteditable="plaintext-only"]', '[contenteditable="true"]'];
    const editor = editorSelectors.flatMap(selector => [...document.querySelectorAll(selector)]).find(visible);
    if (!editor) return {waiting: true, error: '输入框尚未就绪。', code: 'EDITOR_NOT_FOUND'};
    const current = textOf(editor);
    if (!current) { editor.focus(); return {needsInput: true}; }
    if (normalize(current) !== normalize(prompt)) return {error: '输入框已有其他内容，未覆盖或发送。', code: 'DRAFT_MISMATCH', currentChars: current.length};
    // Gemini's official rich editor accepts trusted Enter; its material button
    // can be present before its click listener becomes usable. The host must
    // journal this single submit attempt exactly as it journals a mouse click.
    if (expectedHost === 'gemini.google.com') {
      editor.focus();
      return {readyToClick: true, submitKey: 'Enter', inputVerified: true};
    }
    const candidates = [...document.querySelectorAll('button,[role="button"],.ds-button--primary.ds-button--circle,.send-button-container,#yuanbao-send-btn,#flow-end-msg-send')].filter(visible);
    const button = candidates.find(e => e.matches('[data-testid="send-button"],.ds-button--primary.ds-button--circle,.send-button-container,#yuanbao-send-btn,#flow-end-msg-send') || /^(发送(?:消息|提示)?|提交|Send(?: message)?|Submit)$/i.test((e.getAttribute('aria-label') || e.getAttribute('title') || e.innerText || '').trim()));
    if (!button) return {waiting: true, error: '提示词已完整输入，等待发送按钮就绪。', code: 'SEND_BUTTON_NOT_READY'};
    button.scrollIntoView?.({block: 'nearest', inline: 'nearest'});
    const rect = button.getBoundingClientRect(), x = rect.x + rect.width / 2, y = rect.y + rect.height / 2;
    const hit = document.elementFromPoint(x, y);
    if (hit !== button && !button.contains(hit)) return {waiting: true, error: '发送按钮被遮挡，未点击。', code: 'SEND_BUTTON_COVERED'};
    return {readyToClick: true, x, y, inputVerified: true};
  },
  // Standalone function: also used by the native WebView2 host. An answer is
  // evidence for one sample only; the worker must observe a stable second sample.
  inspect: (marker, expectedHost, requireFresh = false) => {
    if (location.protocol !== 'https:' || location.hostname !== expectedHost) return {status: 'error', code: 'HOST_CHANGED', error: '网页地址已变化，停止自动操作。'};
    const visible = e => !!(e && e.getClientRects().length && !e.closest?.('[aria-hidden="true"],[inert]') && (typeof getComputedStyle !== 'function' || (getComputedStyle(e).visibility !== 'hidden' && getComputedStyle(e).display !== 'none')));
    const content = e => {
      if (typeof e.value === 'string') return e.value.replace(/[\u200b-\u200d\ufeff]/g, '').trim();
      let node = e;
      if (e.matches?.('[contenteditable]') && e.cloneNode) {
        node = e.cloneNode(true);
        const placeholder = e.getAttribute('placeholder') || e.getAttribute('data-placeholder') || '';
        node.querySelectorAll('[contenteditable="false"],[aria-hidden="true"],[data-slate-placeholder="true"],[class*="placeholder"]').forEach(child => {
          if (child.getAttribute('aria-hidden') === 'true' || child.getAttribute('data-slate-placeholder') === 'true' || /placeholder/i.test(String(child.className || '')) || (placeholder && child.textContent.trim() === placeholder)) child.remove();
        });
      }
      return (node.innerText || node.textContent || '').replace(/[\u200b-\u200d\ufeff]/g, '').trim();
    };
    const body = document.body?.innerText || '';
    const buttons = [...document.querySelectorAll('button,[role="button"],a')].filter(visible);
    const label = e => (e.getAttribute('aria-label') || e.getAttribute('title') || e.innerText || '').trim();
    const dialogs = [...document.querySelectorAll('dialog[open],[role="dialog"],mat-dialog-container,.hyc-login,.login-modal,.modal-container')].filter(visible);
    const modalText = dialogs.map(content).join('\n');
    const selectors = ['#prompt-textarea', 'rich-textarea [contenteditable="true"]', 'textarea', '[role="textbox"][contenteditable="true"]', '[contenteditable="plaintext-only"]', '[contenteditable="true"]'];
    const editor = selectors.flatMap(s => [...document.querySelectorAll(s)]).find(e => visible(e) && !e.disabled && !e.readOnly);
    const challengeText = modalText + '\n' + [...document.querySelectorAll('h1,h2,[role="alert"]')].filter(e => visible(e) && !e.closest?.('model-response,[data-message-author-role],.ds-markdown,.markdown')).map(content).join('\n') + (!editor ? '\n' + body.slice(0, 2000) : '');
    const challenge = /验证您是真人|人机验证|Verify you are human|Checking your browser|Just a moment/i.test(challengeText) || [...document.querySelectorAll('iframe[src*="challenges.cloudflare.com"],iframe[src*="recaptcha"][title*="challenge"],iframe[src*="hcaptcha"][title*="challenge"]')].some(visible);
    if (challenge) return {status: 'blocked', code: 'CAPTCHA', error: '官网要求人机验证，请在官网处理后继续；不会自动绕过。'};
    const notices = [...document.querySelectorAll('[role="alert"],[role="dialog"],.toast,.ds-toast,.error-message,[class*="toast"],[class*="error-message"],.ant-message-notice,.t-dialog')].filter(e => visible(e) && !e.closest?.('model-response,[data-message-author-role],[data-message-role],.ds-markdown,.markdown,[data-role="user"],[data-role="assistant"]')).map(content).join('\n');
    if (/达到.{0,12}(上限|限制)|次数.{0,10}(用完|耗尽)|额度.{0,10}(不足|用完|耗尽)|操作频繁|请求过于频繁|(?:服务)?访问频繁|当前服务.{0,12}频繁|rate limit|usage limit|limit reached|try again later/i.test(notices)) return {status: 'blocked', code: 'RATE_LIMIT', error: '官网提示额度或频率限制，暂停此平台。'};
    const login = buttons.some(e => /^(登录|立即登录|登录\s*[\/／]\s*注册|登录后使用|Log in|Sign in)$/i.test(label(e)));
    if (/微信扫码登录|手机号码登录|登录后.{0,8}(继续|使用)|Sign in to continue|Log in to continue/i.test(modalText) || (!editor && (login || /\/(sign_in|login|signin)(\/|$)/i.test(location.pathname)))) return {status: 'blocked', code: 'LOGIN_REQUIRED', error: '官网要求登录，请在官网完成登录后继续。'};
    if (document.readyState === 'loading') return {status: 'waiting', error: '等待网页完成加载。'};
    if (!editor) return {status: 'waiting', code: 'EDITOR_NOT_FOUND', error: '网页尚未就绪，或输入框选择器需要更新。'};
    const replySelectors = {
      'chatgpt.com': ['[data-message-author-role="assistant"] .markdown', '[data-message-author-role="assistant"] .prose', '[data-message-role="assistant"] [data-assistant-markdown-root]', '[data-message-role="assistant"] [data-assistant-markdown]', '[data-message-author-role="assistant"]', '[data-message-role="assistant"]'],
      'gemini.google.com': ['model-response .model-response-text', 'model-response message-content', 'model-response'],
      'chat.deepseek.com': ['[data-role="assistant"] .ds-markdown', '.ds-markdown'],
      'www.qianwen.com': ['[data-role="assistant"]', '[class*="assistant"] [class*="markdown"]', '[class*="answer"] [class*="markdown"]'],
      'www.kimi.com': ['.segment-assistant .markdown', '.segment-assistant', '[data-role="assistant"]'],
      'www.doubao.com': ['[data-testid="receive_message"] [data-testid="message_text_content"]', '[data-testid="receive_message"]', '[data-role="assistant"]', '[class*="assistant"] [class*="markdown"]'],
      'yuanbao.tencent.com': ['.agent-chat__list__item--ai .hyc-content-md', '[class*="agent-chat"] .hyc-content-md', '[data-role="assistant"]']
    };
    let replies = [];
    for (const selector of replySelectors[expectedHost] || []) {
      replies = [...document.querySelectorAll(selector)].filter(e => visible(e) && content(e) && !/^(?:(?:ChatGPT|Gemini|AI|助手|千问|DeepSeek|Kimi|豆包|腾讯元宝)\s*(?:说|said|says)?\s*[:：]?|正在思考[.。…]*|Thinking[.。…]*)$/i.test(content(e)) && !e.closest?.('[data-message-author-role="user"],[data-message-role="user"],[data-user-message-bubble],user-query,[data-role="user"],textarea,[contenteditable="true"]'));
      if (replies.length) break;
    }
    const users = [...document.querySelectorAll('user-query,[data-message-author-role="user"],[data-message-role="user"],[data-role="user"],.segment-user,[data-testid="send_message"]')].filter(visible);
    const draft = content(editor);
    const sendControls = buttons.filter(e => /^(发送(?:消息|提示)?|提交|Send(?: message)?|Submit)$/i.test(label(e)) || e.matches?.('[data-testid="send-button"],button.send-button,.send-button-container,#yuanbao-send-btn,#flow-end-msg-send')).slice(0, 8).map(e => {
      const rect = e.getBoundingClientRect?.();
      return {label: label(e), disabled: !!e.disabled || e.getAttribute('aria-disabled') === 'true',
        ...(rect ? {x: rect.x + rect.width / 2, y: rect.y + rect.height / 2, width: rect.width, height: rect.height} : {})};
    });
    const meta = {replyCount: replies.length, userCount: users.length, editorChars: draft.length, sendControls};
    if (requireFresh) {
      if (draft) return {...meta, status: 'blocked', code: 'DRAFT_PRESENT', error: '新任务网页已有草稿，未覆盖。'};
      if (replies.length || users.length) return {...meta, status: 'blocked', code: 'CONTEXT_PRESENT', error: '网页打开了已有对话，请在此标签新建空对话后继续。'};
      return {...meta, status: 'ready'};
    }
    const lastUser = users.at(-1);
    const sentUserMatches = !!marker && !!lastUser && content(lastUser).includes(marker);
    if (!marker || (!sentUserMatches && draft.includes(marker))) return {...meta, status: 'waiting', markerPresent: false, error: '尚未确认当前任务已发送。'};
    if (!sentUserMatches && !body.includes(marker)) return {...meta, status: 'waiting', markerPresent: false, error: '当前网页尚无本任务标识。'};
    if (lastUser && !content(lastUser).includes(marker)) return {...meta, status: 'error', code: 'CONVERSATION_CHANGED', markerPresent: true, error: '当前任务之后出现了其他用户提问，停止回收以免串台。'};
    // If a provider exposes no user selector, locate the marker's text node and
    // require the reply to follow it. A marker in a sidebar/old answer cannot
    // authorize returning an earlier assistant message.
    let markerNode = sentUserMatches ? lastUser : null;
    if (!markerNode && document.createTreeWalker && document.body) {
      const walker = document.createTreeWalker(document.body, 4);
      let node;
      while ((node = walker.nextNode())) if ((node.textContent || '').includes(marker) && !node.parentElement?.closest('textarea,[contenteditable="true"]')) { markerNode = node.parentElement; break; }
    }
    const reply = replies.at(-1);
    // Completion attributes are optional and vary between ChatGPT versions;
    // their absence is never evidence that an answer is still streaming.
    const busyControls = buttons.filter(e => e.matches?.('[data-testid="stop-button"]') || /^(?:停止回答|停止生成|Stop generating|Stop response|停止输出|停止|Stop)$/i.test(label(e))).map(label);
    const streamingNodes = [...document.querySelectorAll('[data-streaming="true"],.result-streaming,model-response[aria-busy="true"],[data-message-author-role="assistant"][aria-busy="true"],[data-message-role="assistant"][aria-busy="true"]')].filter(visible).length;
    const busyReason = [busyControls.length ? 'stop-control' : '', streamingNodes ? 'streaming-node' : ''].filter(Boolean);
    const progress = {busyReason, busyControls, streamingNodes, replyChars: reply ? content(reply).length : 0};
    if (busyReason.length) return {...meta, ...progress, status: 'generating', markerPresent: true};
    if (!reply || !markerNode || (markerNode.compareDocumentPosition && !(markerNode.compareDocumentPosition(reply) & 4))) return {...meta, ...progress, status: 'waiting', markerPresent: true, error: '等待本任务后的回复。'};
    return {...meta, ...progress, status: 'answer', markerPresent: true, text: content(reply)};
  },
  send: async (prompt, expectedHost) => {
    if (location.protocol !== 'https:' || location.hostname !== expectedHost) return {error: '网页地址已变化，未发送。'};
    const visible = e => !!(e && e.getClientRects().length && !e.disabled && e.getAttribute('aria-disabled') !== 'true' && !e.classList?.contains('ds-button--disabled'));
    const replies = {
      'chatgpt.com': '[data-message-author-role="assistant"] .markdown, [data-message-role="assistant"] [data-assistant-markdown-root], [data-message-author-role="assistant"], [data-message-role="assistant"]',
      'gemini.google.com': 'model-response', 'chat.deepseek.com': '[data-role="assistant"] .ds-markdown, .ds-markdown',
      'www.qianwen.com': '[data-role="assistant"], [class*="assistant"] [class*="markdown"], [class*="answer"] [class*="markdown"]',
      'www.kimi.com': '.segment-assistant .markdown, .segment-assistant, [data-role="assistant"]',
      'www.doubao.com': '[data-testid="receive_message"] [data-testid="message_text_content"], [data-role="assistant"]',
      'yuanbao.tencent.com': '.agent-chat__list__item--ai .hyc-content-md, [data-role="assistant"]'
    };
    const messages = [...document.querySelectorAll(replies[expectedHost] || 'NONE')].filter(visible).map(e => (e.innerText || '').trim()).filter(Boolean);
    const baseline = messages.at(-1) || '';
    const selectors = ['#prompt-textarea', 'rich-textarea [contenteditable="true"]', 'textarea', '[role="textbox"][contenteditable="true"]', '[contenteditable="true"][data-placeholder]', '[contenteditable="true"]'];
    const editor = selectors.flatMap(s => [...document.querySelectorAll(s)]).find(visible);
    if (!editor) return {baseline, error: '未找到输入框，请复制任务提示词后在网页手动发送。'};
    const textOf = e => {
      if (typeof e.value === 'string') return e.value.replace(/[\u200b-\u200d\ufeff]/g, '').trim();
      let node = e;
      if (e.cloneNode) {
        node = e.cloneNode(true);
        const placeholder = e.getAttribute('placeholder') || e.getAttribute('data-placeholder') || '';
        node.querySelectorAll('[contenteditable="false"],[aria-hidden="true"],[data-slate-placeholder="true"],[class*="placeholder"]').forEach(child => {
          if (child.getAttribute('aria-hidden') === 'true' || child.getAttribute('data-slate-placeholder') === 'true' || /placeholder/i.test(String(child.className || '')) || (placeholder && child.textContent.trim() === placeholder)) child.remove();
        });
      }
      return (node.textContent ?? node.innerText ?? '').replace(/[\u200b-\u200d\ufeff]/g, '').trim();
    };
    const current = textOf(editor);
    if (current) return {baseline, error: '输入框已有草稿，未覆盖；请检查网页并手动处理。'};
    editor.focus();
    if ('value' in editor) {
      const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')?.set;
      if (setter && editor instanceof HTMLTextAreaElement) setter.call(editor, prompt); else editor.value = prompt;
      editor.dispatchEvent(new Event('input', {bubbles: true}));
    } else {
      document.execCommand('insertText', false, prompt);
      editor.dispatchEvent(new InputEvent('input', {bubbles: true, inputType: 'insertText', data: prompt}));
    }
    await new Promise(resolve => setTimeout(resolve, 500));
    if (location.hostname !== expectedHost) return {baseline, error: '网页已变化，请人工检查。'};
    const after = textOf(editor);
    if (after.replace(/\s+/g, '') !== prompt.replace(/\s+/g, '')) return {baseline, error: '无法确认完整输入，未点击发送；请人工检查。'};
    const candidates = [...document.querySelectorAll('button,[role="button"],.ds-button--primary.ds-button--circle,.send-button-container,#yuanbao-send-btn,#flow-end-msg-send')].filter(visible);
    const button = candidates.find(e => e.matches('[data-testid="send-button"],.ds-button--primary.ds-button--circle,.send-button-container,#yuanbao-send-btn,#flow-end-msg-send') || /^(发送(?:消息|提示)?|提交|Send(?: message)?|Submit)$/i.test((e.getAttribute('aria-label') || e.getAttribute('title') || e.innerText || '').trim()));
    if (!button) return {baseline, error: '已填写但未找到发送按钮，请在网页手动发送。'};
    const rect = button.getBoundingClientRect(), hit = document.elementFromPoint(rect.x + rect.width / 2, rect.y + rect.height / 2);
    if (hit !== button && !button.contains(hit)) return {baseline, error: '发送按钮被遮挡，请在网页检查后手动发送。'};
    button.click();
    return {baseline, sent: true};
  },
  capture: (marker, expectedHost) => {
    if (location.protocol !== 'https:' || location.hostname !== expectedHost) return {error: '网页地址已变化。'};
    const visible = e => !!e.getClientRects().length;
    const drafts = [...document.querySelectorAll('textarea,[contenteditable="true"]')].some(e => ('value' in e ? e.value : e.innerText || '').includes(marker));
    if (drafts || !document.body.innerText.includes(marker)) return {error: '无法确认网页已发送当前任务标识，请在网页核对后手工粘贴回复。'};
    const stop = [...document.querySelectorAll('button,[role="button"]')].some(e => visible(e) && /停止|stop (?:generating|response)/i.test((e.innerText || '') + ' ' + (e.getAttribute('aria-label') || '')));
    if (stop || document.querySelector('[data-streaming="true"]')) return {error: '网页仍在生成，请等待完成。'};
    const selectors = {
      'chatgpt.com': ['[data-message-author-role="assistant"] .markdown', '[data-message-author-role="assistant"] .prose', '[data-message-role="assistant"] [data-assistant-markdown-root]', '[data-message-role="assistant"] [data-assistant-markdown]', '[data-message-author-role="assistant"]', '[data-message-role="assistant"]'],
      'gemini.google.com': ['model-response .model-response-text', 'model-response message-content', 'model-response'],
      'chat.deepseek.com': ['[data-role="assistant"] .ds-markdown', '.ds-markdown'],
      'www.qianwen.com': ['[data-role="assistant"]', '[class*="assistant"] [class*="markdown"]', '[class*="answer"] [class*="markdown"]'],
      'www.kimi.com': ['.segment-assistant .markdown', '.segment-assistant', '[data-role="assistant"]'],
      'www.doubao.com': ['[data-testid="receive_message"] [data-testid="message_text_content"]', '[data-testid="receive_message"]', '[data-role="assistant"]'],
      'yuanbao.tencent.com': ['.agent-chat__list__item--ai .hyc-content-md', '[data-role="assistant"]']
    };
    for (const selector of selectors[expectedHost] || []) {
      const nodes = [...document.querySelectorAll(selector)].filter(e => visible(e) && !e.closest('[data-message-author-role="user"],[data-role="user"],textarea,[contenteditable="true"]'));
      const text = (nodes.at(-1)?.innerText || '').trim();
      if (text && !/^(?:(?:ChatGPT|Gemini|AI|助手|千问|DeepSeek|Kimi|豆包|腾讯元宝)\s*(?:说|said|says)?\s*[:：]?|正在思考[.。…]*|Thinking[.。…]*)$/i.test(text)) return {text};
    }
    return {error: '未找到回复，请核对网页后手工粘贴完整回复。'};
  }
};
