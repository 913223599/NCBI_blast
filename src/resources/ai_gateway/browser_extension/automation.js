/* Durable browser worker. Never repeat a send whose outcome is uncertain.
 * Each provider owns a tab and at most one lease; different providers progress
 * concurrently while these short state transitions are serialized. */
const AutoWorker = (() => {
  const roots = {
    web_deepseek: 'https://chat.deepseek.com/', web_qianwen: 'https://www.qianwen.com/',
    web_kimi: 'https://www.kimi.com/', web_doubao: 'https://www.doubao.com/chat/',
    web_yuanbao: 'https://yuanbao.tencent.com/', web_gemini: 'https://gemini.google.com/app',
    web_chatgpt: 'https://chatgpt.com/?temporary-chat=true'
  };
  let timer;
  let writes = Promise.resolve();
  const durable = auto => {
    // Parallel lanes share the journal; serialize snapshots at write time so
    // a slower provider cannot overwrite another provider's newer phase.
    const write = writes.then(() => chrome.storage.local.set({auto}));
    writes = write.catch(() => {});
    return write;
  };
  const active = auto => Object.values(auto?.lanes || {}).some(lane => lane.task);
  async function pageCall(tabId, func, args) {
    let timeout;
    try {
      return await Promise.race([
        chrome.scripting.executeScript({target: {tabId}, func, args}),
        new Promise((_, reject) => { timeout = setTimeout(() => reject(new Error('网页脚本检查超时；发送过的任务不会重发。')), 10000); timeout?.unref?.(); })
      ]);
    } finally { clearTimeout(timeout); }
  }
  async function restore(auto) {
    if (!auto || (!auto.enabled && !active(auto))) return;
    if (!await chrome.alarms.get('automatic')) await chrome.alarms.create('automatic', {periodInMinutes: 0.5});
    if (!timer) {
      timer = setTimeout(() => { timer = null; send('autoTick').catch(() => {}); }, 5000);
      timer?.unref?.();
    }
  }
  async function inspect(lane, marker, fresh) {
    const tab = await chrome.tabs.get(lane.tabId);
    if (tab.status === 'loading') return {status: 'waiting', error: '网页加载中'};
    const [{result}] = await pageCall(lane.tabId, PageActions.inspect, [marker, HOSTS[lane.provider], fresh]);
    return result || {status: 'error', error: '网页检查没有返回结果'};
  }
  async function settle(auto, lane, state, action, value) {
    lane.pending = {action, body: {worker_id: state.workerId, claim_token: lane.task.claim_token,
      ...(action === 'complete' ? {result: value} : {error: value})}};
    lane.phase = 'submitting';
    await durable(auto);
    return confirm(auto, lane, state);
  }
  async function confirm(auto, lane, state) {
    const pending = lane.pending;
    await request('/api/ai-gateway/bridge/tasks/' + encodeURIComponent(lane.task.id) + '/' + pending.action, pending.body, state.token);
    lane.lastTask = {id: lane.task.id, status: pending.action === 'complete' ? 'succeeded' : 'failed',
      finishedAt: Date.now(), error: pending.body.error || null, resultChars: pending.body.result?.length || 0,
      tabId: lane.tabId};
    lane.task = null; lane.pending = null; lane.sample = null; lane.phase = 'idle'; lane.error = null;
    // Retain the completed conversation for inspection, never delete history.
    lane.tabId = null;
    await durable(auto);
  }
  async function tickLane(auto, lane, state) {
    const now = Date.now();
    if (lane.retryAt && now < lane.retryAt) return;
    try {
      if (lane.pending) { await confirm(auto, lane, state); return; }
      if (lane.task) {
        await request('/api/ai-gateway/bridge/tasks/' + encodeURIComponent(lane.task.id) + '/heartbeat', {
          worker_id: state.workerId, claim_token: lane.task.claim_token
        }, state.token);
        const snapshot = await inspect(lane, lane.phase === 'claimed' ? '' : lane.marker, lane.phase === 'claimed');
        lane.observation = snapshot.status;
        if (snapshot.status === 'blocked') {
          lane.blocked = snapshot.code || 'ATTENTION';
          await settle(auto, lane, state, 'fail', lane.blocked + ': ' + snapshot.error);
          lane.phase = 'blocked'; lane.error = snapshot.error; return;
        }
        if (snapshot.status === 'error') {
          await settle(auto, lane, state, 'fail', snapshot.code + ': ' + snapshot.error); return;
        }
        if (lane.phase === 'claimed') {
          if (snapshot.status !== 'ready') return;
          const [{result: mode}] = await pageCall(lane.tabId, PageActions.selectReasoning, [HOSTS[lane.provider]]);
          if (mode?.status === 'waiting') { lane.error = mode.message; await durable(auto); return; }
          if (['web_deepseek', 'web_qianwen'].includes(lane.provider) && mode?.status !== 'ready') {
            lane.blocked = 'MODEL_UNVERIFIED'; lane.error = mode?.error || '无法确认模型'; await durable(auto); return;
          }
          lane.selectedMode = mode;
          // A crash after persisting sending is recovered by observation only.
          lane.phase = 'sending'; lane.sendStartedAt = now;
          await durable(auto);
          const [{result}] = await pageCall(lane.tabId, PageActions.send, [lane.wirePrompt, HOSTS[lane.provider]]);
          if (!result?.sent) {
            await settle(auto, lane, state, 'fail', 'SEND_NOT_CONFIRMED: ' + (result?.error || '未取得发送结果；请检查原网页后显式重试'));
            return;
          }
          lane.phase = 'sent'; lane.baseline = result.baseline || ''; lane.error = null;
          await durable(auto); return;
        }
        if (snapshot.status === 'answer' && snapshot.text && snapshot.text !== lane.baseline) {
          if (lane.sample?.text !== snapshot.text) lane.sample = {text: snapshot.text, since: now, count: 1};
          else lane.sample.count++;
          if (lane.sample.count >= 2 && now - lane.sample.since >= auto.settleMs) {
            await settle(auto, lane, state, 'complete', snapshot.text); return;
          }
        } else lane.sample = null;
        if (!snapshot.markerPresent && now - lane.sendStartedAt > 60000) {
          await settle(auto, lane, state, 'fail', 'SEND_OUTCOME_UNKNOWN: 未在网页确认已发送的任务号；保留网页，请核对后显式重试');
          return;
        }
        if (lane.task.deadline_at && now >= lane.task.deadline_at * 1000 - 1000) {
          await settle(auto, lane, state, 'fail', 'DEADLINE: 网页任务未在截止前完成'); return;
        }
      } else if (auto.enabled && auto.providers.includes(lane.provider)) {
        if (!lane.tabId) {
          const tab = await chrome.tabs.create({url: roots[lane.provider], active: false});
          lane.tabId = tab.id; lane.newChatAttempted = false; lane.openedAt = now; lane.phase = 'loading'; await durable(auto); return;
        }
        if (now - lane.openedAt < 2000) return;
        const snapshot = await inspect(lane, '', true);
        lane.observation = snapshot.status;
        if (snapshot.status !== 'ready') {
          if (snapshot.code === 'CONTEXT_PRESENT' && !lane.newChatAttempted) {
            // Only an unused task tab may start a new conversation. Never
            // abandon an existing draft or reset a task after sending.
            lane.newChatAttempted = true;
            await durable(auto);
            const [{result: control}] = await pageCall(lane.tabId, PageActions.newConversation, [HOSTS[lane.provider]]);
            if (control?.readyToClick) {
              await pageCall(lane.tabId, (x, y, host) => {
                if (location.hostname !== host || location.protocol !== 'https:') return false;
                const button = document.elementFromPoint(x, y)?.closest('button,[role="button"],a');
                if (!button) return false;
                const label = (button.getAttribute('aria-label') || button.getAttribute('title') || button.innerText || '').trim();
                if (!/^(新对话|新聊天|开启新对话|新建对话|发起新对话|New chat|Start new chat|New conversation)$/i.test(label) && !button.matches('[data-testid="new-chat-button"],[data-test-id="new-chat-button"]')) return false;
                button.click(); return true;
              }, [control.x, control.y, HOSTS[lane.provider]]);
              lane.phase = 'loading'; lane.error = null; return;
            }
          }
          lane.phase = snapshot.status === 'waiting' ? 'loading' : 'blocked';
          lane.blocked = snapshot.code || null; lane.error = snapshot.error || null;
          if (lane.phase === 'blocked') lane.retryAt = now + 30000;
          return;
        }
        const response = await request('/api/ai-gateway/bridge/claim', {provider: lane.provider, worker_id: state.workerId}, state.token);
        if (!response.task) { lane.phase = 'idle'; lane.error = null; return; }
        lane.task = response.task; lane.marker = 'AIGW-' + lane.task.id;
        lane.wirePrompt = '【网关任务 ' + lane.marker + '】\n此标识仅用于关联任务，回答仍须遵循下面原始任务要求的格式。\n\n' + lane.task.prompt;
        lane.phase = 'claimed'; lane.claimedAt = now; lane.error = null; lane.failures = 0;
        await durable(auto);
      }
      lane.failures = 0; lane.retryAt = 0;
    } catch (error) {
      lane.error = error.message;
      if (error.status === 404 || error.status === 409) {
        lane.lastTask = {id: lane.task?.id, status: 'expired', error: error.message, tabId: lane.tabId,
          rejectedResult: lane.pending?.body?.result || null};
        lane.task = null; lane.pending = null; lane.sample = null; lane.tabId = null; lane.phase = 'expired';
      } else {
        // Temporary network/script errors preserve sending and pending journals.
        lane.failures = (lane.failures || 0) + 1;
        lane.retryAt = now + Math.min(60000, 1000 * 2 ** Math.min(lane.failures, 6));
      }
    }
  }
  async function perform(action, data, state) {
    let auto = state.auto || {enabled: false, providers: [], lanes: {}, settleMs: 8000};
    if (action === 'autoStart') {
      if (state.active) throw new Error('请先完成当前人工任务。');
      const providers = [...new Set(data.providers || [])];
      if (!providers.length || providers.some(p => !roots[p])) throw new Error('请选择受支持的网页平台。');
      auto.enabled = true; auto.providers = providers; auto.settleMs = Math.max(8000, Number(data.settleMs) || 8000);
      for (const provider of providers) auto.lanes[provider] ||= {provider, phase: 'idle', tabId: null};
      await durable(auto); await restore(auto);
      return {message: '自动执行已启动。每个平台一个独立网页，当前任务将自动发送并回收。', auto};
    }
    if (action === 'autoStop') {
      auto.enabled = false; await durable(auto);
      if (!active(auto)) { clearTimeout(timer); timer = null; await chrome.alarms.clear('automatic'); }
      return {message: active(auto) ? '已停止领取新任务，当前任务继续回收。' : '自动执行已停止。', auto};
    }
    if (action === 'autoReset') {
      const lane = auto.lanes[data.provider];
      if (!lane) throw new Error('此平台尚未启动。');
      if (lane.task) throw new Error('平台仍有当前任务，请等待完成或由网关取消。');
      lane.tabId = null; lane.retryAt = 0; lane.phase = 'idle'; lane.error = null;
      lane.newChatAttempted = false;
      await durable(auto); await restore(auto); return {auto};
    }
    if (action !== 'autoTick') throw new Error('未知自动执行操作。');
    const lanes = Object.values(auto.lanes).filter(lane => lane.task || (auto.enabled && auto.providers.includes(lane.provider)));
    const outcomes = await Promise.allSettled(lanes.map(lane => tickLane(auto, lane, state)));
    outcomes.forEach((outcome, index) => {
      if (outcome.status === 'rejected') lanes[index].error = '自动任务推进失败：' + (outcome.reason?.message || String(outcome.reason));
    });
    await durable(auto);
    if (auto.enabled || active(auto)) await restore(auto);
    else { clearTimeout(timer); timer = null; await chrome.alarms.clear('automatic'); }
    return {auto};
  }
  return {restore, perform};
})();
