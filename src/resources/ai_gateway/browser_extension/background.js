/* Background actions survive popup closure; serialized state mutations prevent
 * an old heartbeat from overwriting a newer send or completion. */
importScripts('service.js');
try { importScripts('bootstrap.js'); } catch (_e) {}
importScripts('page_actions.js');
importScripts('automation.js');
const API = globalThis.AI_GATEWAY_BASE_URL || 'http://127.0.0.1:8765';
const HOSTS = {
  web_deepseek: 'chat.deepseek.com', web_qianwen: 'www.qianwen.com',
  web_kimi: 'www.kimi.com', web_doubao: 'www.doubao.com',
  web_yuanbao: 'yuanbao.tencent.com', web_gemini: 'gemini.google.com',
  web_chatgpt: 'chatgpt.com'
};
let queue = Promise.resolve();
function send(action, data = {}) {
  const operation = queue.then(() => perform(action, data));
  queue = operation.catch(() => {});
  return operation;
}
async function getState() {
  const state = await chrome.storage.local.get(['workerId', 'token', 'active', 'auto']);
  if (!state.token && globalThis.AI_GATEWAY_BOOTSTRAP?.token) {
    state.token = globalThis.AI_GATEWAY_BOOTSTRAP.token;
    await chrome.storage.local.set({token: state.token});
  }
  if (!state.workerId) {
    state.workerId = crypto.randomUUID();
    await chrome.storage.local.set({workerId: state.workerId});
  }
  return state;
}
async function request(path, data, token) {
  const response = await fetch(API + path, {
    method: 'POST', headers: {'Content-Type': 'application/json', ...(token ? {Authorization: 'Bearer ' + token, 'X-Gateway-Token': token} : {})},
    body: JSON.stringify(data), signal: AbortSignal.timeout(15000)
  });
  let body = {};
  try { body = await response.json(); } catch (_) {}
  if (!response.ok) {
    const error = new Error(typeof body.detail === 'string' ? body.detail : 'HTTP ' + response.status);
    error.status = response.status;
    throw error;
  }
  return body;
}
async function save(active) {
  await chrome.storage.local.set({active});
  return active;
}
async function ensureAlarm(active) {
  if (active && active.phase !== 'expired' && !await chrome.alarms.get('heartbeat')) {
    await chrome.alarms.create('heartbeat', {periodInMinutes: 0.5});
  }
}
async function expire(active, message) {
  await save({...active, phase: 'expired', lastError: message});
  await chrome.alarms.clear('heartbeat');
}
async function heartbeat(state) {
  const active = state.active;
  try {
    await request('/api/ai-gateway/bridge/tasks/' + encodeURIComponent(active.id) + '/heartbeat', {
      worker_id: state.workerId, claim_token: active.claim_token
    }, state.token);
  } catch (error) {
    if (error.status === 409 || error.status === 404) await expire(active, error.message);
    throw error;
  }
}
async function boundTab(active) {
  const tab = await chrome.tabs.get(active.tabId);
  const url = new URL(tab.url);
  if (url.protocol !== 'https:' || url.hostname !== HOSTS[active.provider]) {
    throw new Error('原任务网页已关闭或切换到其他站点。');
  }
  return tab;
}
async function finish(state) {
  const active = state.active;
  const pending = active.pending;
  try {
    await request('/api/ai-gateway/bridge/tasks/' + encodeURIComponent(active.id) + '/' + pending.action, pending.body, state.token);
    await chrome.storage.local.remove('active');
    await chrome.alarms.clear('heartbeat');
    return {message: '结果已确认写入任务队列。'};
  } catch (error) {
    if (error.status === 409 || error.status === 404) await expire(active, error.message);
    else await save({...active, lastError: '提交尚未确认：' + error.message});
    throw error;
  }
}
async function perform(action, data) {
  const state = await getState();
  await ensureAlarm(state.active);
  if (action === 'state') {
    await AutoWorker.restore(state.auto);
    return {...state, hosts: HOSTS};
  }
  if (action.startsWith('auto')) return AutoWorker.perform(action, data, state);
  if (action === 'token') {
    await chrome.storage.local.set({token: String(data.token || '').trim()});
    return {};
  }
  if (action === 'claim') {
    if (state.auto?.enabled || Object.values(state.auto?.lanes || {}).some(lane => lane.task)) throw new Error('自动执行仍在运行，请先停止并等待当前自动任务完成。');
    if (state.active) throw new Error('已有待处理任务，请先完成或失败后再领取。');
    if (!HOSTS[data.provider]) throw new Error('不支持此网页。');
    const tab = await boundTab({tabId: data.tabId, provider: data.provider});
    const response = await request('/api/ai-gateway/bridge/claim', {provider: data.provider, worker_id: state.workerId}, state.token);
    if (!response.task) return {task: null};
    const marker = 'AIGW-' + response.task.id;
    const wirePrompt = '【网关任务 ' + marker + '】\n此标识仅用于关联任务，回答仍须遵循下面原始任务要求的格式。\n\n' + response.task.prompt;
    const active = {...response.task, provider: data.provider, tabId: tab.id, phase: 'claimed', baseline: null, marker, wirePrompt};
    await save(active);
    await ensureAlarm(active);
    return {task: active};
  }
  const active = state.active;
  if (!active) {
    if (action === 'heartbeat') return {};
    throw new Error('没有待处理任务。');
  }
  if (action !== 'heartbeat' && data.taskId !== active.id) throw new Error('任务已变化，请重新打开助手。');
  if (action === 'forget' && active.phase === 'expired') {
    await chrome.storage.local.remove('active');
    await chrome.alarms.clear('heartbeat');
    return {};
  }
  if (active.phase === 'expired') throw new Error('任务租约已失效，请保留所需文本后清除该任务。');
  // Retransmit only the exact previously approved completion after uncertainty.
  if (active.pending) {
    if (action === 'heartbeat' || action === 'retry') return finish(state);
    throw new Error('上次提交尚未确认，请点击“重试确认提交”。');
  }
  if (action === 'heartbeat') return heartbeat(state);
  if (action === 'draft') {
    await save({...active, preview: String(data.preview || '')});
    return {};
  }
  if (action === 'manual') {
    await heartbeat(state);
    if (!String(data.preview || '').trim()) throw new Error('请先粘贴完整回复。');
    await save({...active, phase: 'review', preview: data.preview.trim(), lastError: null});
    return {message: '请核对任务标识、提问和回复，再确认提交。'};
  }
  if (action === 'manualSend') {
    await heartbeat(state);
    if (active.phase === 'claimed') await save({...active, phase: 'manual'});
    return {prompt: active.wirePrompt || active.prompt};
  }
  if (action === 'sendTask') {
    if (active.phase !== 'claimed') throw new Error('已经尝试发送，请检查网页，避免重复发送。');
    if (!data.isolated) throw new Error('请先在网页打开新对话，并勾选独立会话确认。');
    const tab = await boundTab(active);
    await heartbeat(state);
    await save({...active, phase: 'sending', lastError: null});
    try {
      const [{result}] = await chrome.scripting.executeScript({target: {tabId: tab.id}, func: PageActions.send, args: [active.wirePrompt || active.prompt, HOSTS[active.provider]]});
      await save({...active, phase: result.sent ? 'sent' : 'sending', baseline: result.baseline, lastError: result.error || null});
      return {message: result.sent ? '已尝试点击发送，请检查网页并等待回复完成。' : result.error};
    } catch (error) {
      await save({...active, phase: 'sending', lastError: '发送状态不确定，请检查网页后手动处理：' + error.message});
      throw error;
    }
  }
  if (action === 'capture') {
    if (!['sending', 'sent', 'manual', 'review'].includes(active.phase)) throw new Error('请先发送此任务。');
    const tab = await boundTab(active);
    await heartbeat(state);
    const [{result}] = await chrome.scripting.executeScript({target: {tabId: tab.id}, func: PageActions.capture, args: [active.marker, HOSTS[active.provider]]});
    if (result.error) throw new Error(result.error);
    if (!result.text || result.text === active.baseline) throw new Error('最新回复与发送前相同，请等待新回复或手动核对后录入。');
    await save({...active, phase: 'review', preview: result.text, lastError: null});
    return {message: '请核对回复属于当前任务，确认生成完毕后提交。'};
  }
  if (action === 'complete' || action === 'fail') {
    if (action === 'complete' && active.phase !== 'review') throw new Error('请先读取或手工录入回复并核对。');
    const value = String(action === 'complete' ? data.result || '' : data.error || '').trim();
    if (!value) throw new Error('回复或失败原因不能为空。');
    const body = {worker_id: state.workerId, claim_token: active.claim_token, ...(action === 'complete' ? {result: value} : {error: value})};
    const updated = await save({...active, phase: 'submitting', pending: {action, body}, preview: action === 'complete' ? value : active.preview});
    return finish({...state, active: updated});
  }
  throw new Error('未知操作。');
}
chrome.runtime.onMessage.addListener((message, sender, respond) => {
  if (sender.id !== chrome.runtime.id) return false;
  send(message.action, message.data).then(result => respond({ok: true, result})).catch(error => respond({ok: false, error: error.message}));
  return true;
});
chrome.alarms.onAlarm.addListener(alarm => {
  if (alarm.name === 'heartbeat') send('heartbeat').catch(() => {});
  if (alarm.name === 'automatic') send('autoTick').catch(() => {});
});
chrome.runtime.onStartup.addListener(() => send('state').catch(() => {}));
chrome.runtime.onInstalled.addListener(() => send('state').catch(() => {}));
