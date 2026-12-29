const $ = id => document.getElementById(id);
let state;
let busy = false;
const call = async (action, data = {}) => {
  const result = await chrome.runtime.sendMessage({action, data});
  if (!result?.ok) throw new Error(result?.error || '扩展通信失败。');
  return result.result;
};
const taskData = data => ({taskId: state?.active?.id, ...data});
function status(text) { $('status').textContent = text; }
function renderAuto(auto) {
  auto ||= {providers: [], lanes: {}};
  $('autoState').textContent = (auto.enabled ? '正在自动领取' : '已停止领取') + '\n' + Object.values(auto.lanes || {}).map(lane => `${lane.provider}: ${lane.phase}${lane.task ? ' / ' + lane.task.id : ''}${lane.error ? '\n' + lane.error : ''}${lane.lastTask ? '\n上次：' + lane.lastTask.status + ' / ' + lane.lastTask.id : ''}`).join('\n');
  $('autoStop').disabled = !auto.enabled;
}
async function refresh() {
  state = await call('state');
  renderAuto(state.auto);
  $('token').value = state.token || '';
  const a = state.active, live = !!a && a.phase !== 'expired', pending = !!a?.pending;
  $('task').textContent = a ? `任务：${a.id}\n平台：${a.provider}\n状态：${a.phase}${a.lastError ? '\n' + a.lastError : ''}` : '当前无任务';
  $('task').style.whiteSpace = 'pre-wrap';
  $('preview').value = a?.preview || '';
  $('prompt').value = a?.wirePrompt || a?.prompt || '';
  $('copyPrompt').disabled = !live || pending;
  $('claim').disabled = !!a || state.auto?.enabled || Object.values(state.auto?.lanes || {}).some(lane => lane.task);
  $('send').disabled = !live || a.phase !== 'claimed';
  $('capture').disabled = !live || pending || !['sending', 'sent', 'manual', 'review'].includes(a.phase);
  $('manual').disabled = !live || pending;
  $('complete').disabled = !live || pending || a.phase !== 'review';
  $('retry').disabled = !live || !pending;
  $('fail').disabled = !live || pending;
  $('forget').disabled = !a || a.phase !== 'expired';
  $('preview').readOnly = !live || pending;
  if (a?.provider) $('provider').value = a.provider;
}
async function handler(fn) {
  if (busy) return;
  busy = true;
  try { await fn(); } catch (e) { status(e.message || String(e)); }
  finally { await refresh().catch(e => status(e.message)); busy = false; }
}
$('preview').addEventListener('input', () => {
  if (state?.active) call('draft', taskData({preview: $('preview').value})).catch(e => status(e.message));
});
$('copyPrompt').onclick = () => handler(async () => {
  if (!$('isolated').checked) throw new Error('请先在网页打开新对话，并勾选独立会话确认。');
  const result = await call('manualSend', taskData({}));
  await navigator.clipboard.writeText(result.prompt);
  status('已复制带任务标识的提示词，请粘贴到新对话并手动发送。');
});
$('saveToken').onclick = () => handler(async () => { await call('token', {token: $('token').value}); status('令牌已保存。'); });
$('autoStart').onclick = () => handler(async () => {
  const providers = [...$('autoProviders').selectedOptions].map(option => option.value);
  const result = await call('autoStart', {providers}); status(result.message);
  await call('autoTick');
});
$('autoStop').onclick = () => handler(async () => { const result = await call('autoStop'); status(result.message); });
$('claim').onclick = () => handler(async () => {
  const [tab] = await chrome.tabs.query({active: true, currentWindow: true});
  if (!tab?.id) throw new Error('请先选择 AI 网页标签。');
  const result = await call('claim', {provider: $('provider').value, tabId: tab.id});
  $('isolated').checked = false;
  status(result.task ? '已领取任务。请先打开新对话，并勾选独立会话确认。' : '当前平台没有待处理任务。');
});
$('send').onclick = () => handler(async () => {
  status('正在填写和尝试发送，关闭弹窗后后台仍会保存状态。');
  const result = await call('sendTask', taskData({isolated: $('isolated').checked}));
  status(result.message);
});
$('capture').onclick = () => handler(async () => { const result = await call('capture', taskData({})); status(result.message); });
$('manual').onclick = () => handler(async () => { const result = await call('manual', taskData({preview: $('preview').value})); status(result.message); });
$('complete').onclick = () => handler(async () => { const result = await call('complete', taskData({result: $('preview').value})); status(result.message); });
$('retry').onclick = () => handler(async () => { const result = await call('retry', taskData({})); status(result.message); });
$('fail').onclick = () => handler(async () => {
  const error = prompt('请输入失败原因（该任务将停止等待）', '网页需要人工处理');
  if (error === null) return;
  const result = await call('fail', taskData({error})); status(result.message);
});
$('forget').onclick = () => handler(async () => { await call('forget', taskData({})); status('已清除失效任务。'); });
refresh().then(() => {
  for (const option of $('autoProviders').options) option.selected = !!state.auto?.providers?.includes(option.value);
  status('准备就绪。');
}).catch(e => status(e.message));
setInterval(() => call('state').then(value => renderAuto(value.auto)).catch(error => status(error.message)), 5000);
