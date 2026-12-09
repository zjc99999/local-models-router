/* LMR Web console — vanilla JS, no build step. */
let CONFIG = null;
let ENGINES = [];
let ROUTES = [];
let LOG_TIMER = null;
let LOG_PAUSED = false;
let BENCH_TASKS = [];
let BENCH_TIMER = null;

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));

function toast(msg) {
  const t = $('toast');
  t.textContent = msg;
  t.classList.add('show');
  clearTimeout(t._timer);
  t._timer = setTimeout(() => t.classList.remove('show'), 2600);
}
async function api(path, opts = {}) {
  const res = await fetch(path, opts);
  let data;
  try { data = await res.json(); } catch { data = { error: await res.text() }; }
  if (!res.ok) throw new Error(data.error || ('HTTP ' + res.status));
  return data;
}
const post = (path, obj) => api(path, { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(obj || {}) });

/* ---------- Navigation ---------- */
document.getElementById('nav').addEventListener('click', (e) => {
  const a = e.target.closest('a[data-page]');
  if (!a) return;
  e.preventDefault();
  const page = a.dataset.page;
  document.querySelectorAll('.page').forEach(p => p.hidden = true);
  document.querySelectorAll('.nav a').forEach(n => n.classList.remove('active'));
  $('page-' + page).hidden = false;
  a.classList.add('active');
  if (page === 'environment') loadEnv();
  if (page === 'runtime') loadRuntime();
  if (page === 'engines') loadEngines();
  if (page === 'routes') loadRoutes();
  if (page === 'benchmark') loadBenchOptions();
  if (page === 'logs') pollLogs(true);
  if (page === 'settings') loadSettings();
});

/* ---------- Overview ---------- */
async function refreshAll() {
  try {
    const [health, cfg, stats] = await Promise.all([
      api('/health').catch(e => ({ status: 'degraded', error: e.message })),
      api('/api/config'),
      api('/api/stats'),
    ]);
    CONFIG = cfg;
    ROUTES = cfg.routes || [];
    ENGINES = (await api('/api/engines')).engines || [];
    const ok = health.status === 'ok';
    const banner = $('statusBanner');
    banner.className = 'banner ' + (ok ? 'ok' : 'off');
    banner.innerHTML = `<div class="pulse"></div><div><b>${ok ? '后端运行中' : '后端未运行'}</b><div class="small muted">${ok ? `模型 ${esc(health.active_model)} · ${esc(health.engine)} · 端口 ${health.port}` : '首次 API 请求会按模型自动拉起对应引擎'}</div></div>`;
    $('stStatus').textContent = ok ? '运行中' : '待命';
    $('stEngine').textContent = health.engine || '未启动引擎';
    $('stModel').textContent = health.active_model || '—';
    $('stPort').textContent = health.port ? 'port ' + health.port : '—';
    $('stRoutes').textContent = ROUTES.length;
    $('stRequests').textContent = stats.requests || 0;
    $('stTokens').textContent = (stats.total_tokens || 0).toLocaleString() + ' tokens';
    $('gwStatus').innerHTML = `<span class="badge ${ok ? 'green' : 'amber'}">${ok ? '● 网关在线' : '● 网关待命'}</span>`;
    $('apiHint').textContent = `base_url = ${location.origin}/v1\napi_key  = ${cfg.security && cfg.security.token ? '（已设置令牌，见设置页）' : '任意值（未启用鉴权）'}`;
    $('overviewRoutes').innerHTML = ROUTES.length ? ROUTES.map(r =>
      `<div style="display:flex;justify-content:space-between;align-items:center;padding:8px 0;border-bottom:1px solid var(--border)">
        <div><b>${esc(r.name)}</b><div class="small muted">${esc(r.engine)} · ${esc(r.model_path || '无路径')}</div></div>
        <button class="btn sm" onclick='useRoute(${JSON.stringify(r.name)})'>启动</button>
      </div>`).join('') : '<div class="empty">还没有路由，去「路由配置」添加</div>';
  } catch (e) {
    $('gwStatus').innerHTML = '<span class="badge red">● 网关离线</span>';
    toast('连接网关失败: ' + e.message);
  }
}
async function useRoute(name) {
  try {
    toast('正在启动 ' + name + '…');
    const r = await post('/use', { model: name });
    toast('已启动，端口 ' + r.port);
    refreshAll();
    if (r.native_webui) window.open(r.native_webui, '_blank');
  } catch (e) { toast('启动失败: ' + e.message); }
}

/* ---------- Environment ---------- */
async function loadEnv() {
  try {
    const e = await api('/api/environment');
    const memGB = n => n ? (n / 1073741824).toFixed(1) + ' GB' : '未知';
    const p = e.platform;
    const gpu = e.gpu.devices.length ? e.gpu.devices.map(g => `${g.name}${g.memory_mb ? ' · ' + (g.memory_mb/1024).toFixed(0) + ' GB' : ''}`).join('<br>') : '未检测到 GPU';
    const engines = e.engines.map(en =>
      `<tr><td>${esc(en.name)} ${en.builtin ? '<span class="badge blue">内置</span>' : '<span class="badge gray">自定义</span>'}</td>
       <td>${en.found ? '<span class="badge green">已安装</span>' : '<span class="badge red">未安装</span>'}</td>
       <td class="mono">${esc(en.executable || '—')}</td><td class="small">${esc(en.version || '—')}</td></tr>`).join('');
    $('envContent').innerHTML = `
      <div class="grid cols-4">
        <div class="stat"><div class="label">操作系统</div><div class="value" style="font-size:18px">${esc(p.system)}</div><div class="sub">${esc(p.release)} · ${esc(p.machine)}</div></div>
        <div class="stat"><div class="label">Python</div><div class="value" style="font-size:18px">${esc(p.python)}</div><div class="sub">纯标准库运行</div></div>
        <div class="stat"><div class="label">CPU</div><div class="value">${e.cpu.cores}</div><div class="sub">核心 · ${esc(e.cpu.model || '未知型号')}</div></div>
        <div class="stat"><div class="label">内存</div><div class="value">${memGB(e.memory.total_bytes)}</div><div class="sub">可用 ${memGB(e.memory.available_bytes)}</div></div>
      </div>
      <div class="grid cols-2" style="margin-top:16px">
        <div class="card"><h2><span class="dot"></span>GPU</h2><div>${gpu}</div><div class="small muted" style="margin-top:8px">供应商: ${esc(e.gpu.vendor)}</div></div>
        <div class="card"><h2><span class="dot"></span>存储与路径</h2>
          <div class="small">数据目录: <span class="mono">${esc(e.paths.data_dir)}</span></div>
          <div class="small">配置: <span class="mono">${esc(e.paths.config)}</span></div>
          <div class="small">磁盘可用: ${memGB(e.disk.free_bytes)} / ${memGB(e.disk.total_bytes)}</div>
        </div>
      </div>
      <div class="card"><h2><span class="dot"></span>引擎探测</h2><table><thead><tr><th>引擎</th><th>状态</th><th>可执行文件</th><th>版本</th></tr></thead><tbody>${engines}</tbody></table></div>`;
  } catch (e) { $('envContent').innerHTML = '<div class="empty">检测失败: ' + esc(e.message) + '</div>'; }
}

/* ---------- Runtime (running engines + VRAM) ---------- */
let RUNTIME = null;
const fmtMB = (mb) => !mb ? '—' : (mb >= 1024 ? (mb/1024).toFixed(2) + ' GB' : mb + ' MB');
async function loadRuntime() {
  try {
    const r = await api('/api/runtime');
    RUNTIME = r;
    const active = (r.routes || []).find(x => x.active);
    $('rtActive').textContent = active ? active.name : '—';
    $('rtActivePort').textContent = active ? (active.engine || '') + (active.port ? ' · port ' + active.port : '') : '无活跃引擎';
    const dev = (r.gpu && r.gpu.devices || [])[0];
    $('rtVram').textContent = dev ? fmtMB(dev.memory_used_mb) : 'N/A';
    $('rtVramFree').textContent = dev ? '可用 ' + fmtMB(dev.memory_free_mb) + ' / ' + fmtMB(dev.memory_total_mb) : '未检测到';
    $('rtProcCount').textContent = (r.processes || []).length;
    const engineVram = (r.processes || []).reduce((s, p) => s + (p.gpu_mb || 0), 0);
    $('rtEngineVram').textContent = fmtMB(engineVram);
    if ((r.processes || []).length) {
      $('runtimeProcesses').innerHTML = `<table><thead><tr><th>引擎</th><th>PID</th><th>状态</th><th>端口</th><th>模型</th><th>显存</th><th>内存</th><th>来源</th><th>操作</th></tr></thead><tbody>` +
        r.processes.map(p => `<tr>
          <td><b>${esc(p.engine)}</b></td>
          <td class="mono">${p.pid}</td>
          <td>${p.active ? '<span class="badge green">活跃</span>' : '<span class="badge blue">运行中</span>'}</td>
          <td>${p.port || '—'}</td>
          <td class="small mono" style="max-width:220px;word-break:break-all">${esc(p.route_name || p.model_path || '—')}</td>
          <td class="small">${fmtMB(p.gpu_mb)}</td>
          <td class="small">${p.rss_bytes ? (p.rss_bytes/1073741824).toFixed(1)+' GB' : '—'}</td>
          <td>${p.managed ? '<span class="badge blue">LMR</span>' : '<span class="badge gray">外部</span>'}</td>
          <td><button class="btn sm danger" onclick='killProcess(${p.pid})'>停止</button></td>
        </tr>`).join('') + '</tbody></table>';
    } else {
      $('runtimeProcesses').innerHTML = '<div class="empty">未检测到运行中的引擎进程</div>';
    }
    $('btnStopAll').disabled = !(r.processes || []).length;
    $('runtimeRoutes').innerHTML = (r.routes || []).length ? `<table><thead><tr><th>模型名</th><th>引擎</th><th>端口</th><th>状态</th><th>操作</th></tr></thead><tbody>` +
      r.routes.map(x => `<tr>
        <td><b>${esc(x.name)}</b></td><td>${esc(x.engine || '—')}</td><td>${x.port || '—'}</td>
        <td>${x.running ? '<span class="badge green">运行中 PID ' + x.pid + '</span>' : '<span class="badge gray">未运行</span>'}</td>
        <td>${x.running ? `<button class="btn sm danger" onclick='killProcess(${x.pid})'>停止</button>` : `<button class="btn sm primary" onclick='useRoute(${JSON.stringify(x.name)});loadRuntime()'>启动</button>`}</td>
      </tr>`).join('') + '</tbody></table>' : '<div class="empty">还没有路由，去「路由配置」添加</div>';
    if (r.gpu && r.gpu.devices && r.gpu.devices.length) {
      $('runtimeGpu').innerHTML = r.gpu.devices.map(d =>
        `<div style="margin-bottom:12px"><b>GPU ${d.index} · ${esc(d.name)}</b>
          <div class="small muted">总 ${fmtMB(d.memory_total_mb)} · 已用 ${fmtMB(d.memory_used_mb)} · 可用 ${fmtMB(d.memory_free_mb)}</div>
          <div style="margin-top:6px">${(d.processes || []).map(p => `<span class="badge gray" style="margin-right:6px">PID ${p.pid} · ${fmtMB(p.used_mb)}</span>`).join('') || '<span class="small muted">无进程占用</span>'}</div>
        </div>`).join('');
    }
  } catch (e) { $('runtimeProcesses').innerHTML = '<div class="empty">加载失败: ' + esc(e.message) + '</div>'; }
}
async function killProcess(pid) {
  if (!confirm('停止 PID ' + pid + ' 并释放其显存？')) return;
  try { await post('/api/process/kill', { pid }); toast('已停止 PID ' + pid); loadRuntime(); refreshAll(); }
  catch (e) { toast('停止失败: ' + e.message); }
}
async function stopAllEngines() {
  const procs = (RUNTIME && RUNTIME.processes) || [];
  if (!procs.length || !confirm('停止全部 ' + procs.length + ' 个引擎进程？')) return;
  let fail = 0;
  for (const p of procs) {
    try { await post('/api/process/kill', { pid: p.pid }); } catch (e) { fail++; }
  }
  toast(fail ? '已停止，' + fail + ' 个失败' : '全部已停止');
  loadRuntime(); refreshAll();
}
// Live refresh while the runtime page is open.
setInterval(() => { if (typeof document !== 'undefined' && !$('page-runtime').hidden) loadRuntime(); }, 5000);

/* ---------- Engines ---------- */
async function loadEngines() {
  try {
    ENGINES = (await api('/api/engines')).engines || [];
    $('engineList').innerHTML = `<table><thead><tr><th>引擎</th><th>类型</th><th>状态</th><th>可执行文件</th><th>版本</th><th>操作</th></tr></thead><tbody>` +
      ENGINES.map(e => `<tr>
        <td><b>${esc(e.name)}</b><div class="small muted">${esc(e.description || '')}</div></td>
        <td>${e.builtin ? '<span class="badge blue">内置</span>' : '<span class="badge gray">自定义</span>'}</td>
        <td>${e.found ? '<span class="badge green">已安装</span>' : '<span class="badge red">未安装</span>'}</td>
        <td class="mono small">${esc(e.executable || '—')}</td>
        <td class="small">${esc(e.version || '—')}</td>
        <td>${e.builtin ? `<button class="btn sm" onclick='editBuiltin(${JSON.stringify(e.key)})'>配置路径</button>` : `<button class="btn sm" onclick='editEngine(${JSON.stringify(e.key)})'>编辑</button> <button class="btn sm danger" onclick='deleteEngine(${JSON.stringify(e.key)})'>删除</button>`}</td>
      </tr>`).join('') + '</tbody></table>';
  } catch (e) { $('engineList').innerHTML = '<div class="empty">加载失败: ' + esc(e.message) + '</div>'; }
}
function openEngineModal(engine) {
  $('engineModalTitle').textContent = engine ? '编辑引擎' : '添加自定义引擎';
  const d = engine || {};
  $('enKey').value = d.key || ''; $('enName').value = d.name || '';
  $('enExe').value = d.executable || ''; $('enPath').value = d.executable_path || '';
  $('enTemplate').value = d.start_template || ''; $('enHealth').value = d.health_path || '/health';
  $('enModels').value = d.models_path || '/v1/models'; $('enChat').value = d.chat_path || '/v1/chat/completions';
  $('enVerArgs').value = (d.version_args || ['--version']).join(' '); $('enDesc').value = d.description || '';
  $('engineModal').classList.add('show');
}
function closeModal(id) { $(id).classList.remove('show'); }
function editEngine(key) {
  const raw = CONFIG.engines.find(e => e.key === key) || {};
  openEngineModal({ ...raw, ...ENGINES.find(e => e.key === key) });
}
function editBuiltin(key) {
  const e = ENGINES.find(x => x.key === key);
  const raw = (CONFIG.engines || []).find(x => x.key === key) || {};
  openEngineModal({ ...e, ...raw, executable_path: e.executable || '' });
}
function deleteEngine(key) {
  if (!confirm('删除自定义引擎 ' + key + '？')) return;
  post('/api/engines/delete', { key }).then(() => { toast('已删除'); refreshAll(); loadEngines(); }).catch(e => toast(e.message));
}
async function saveEngine() {
  const engine = {
    key: $('enKey').value.trim(), name: $('enName').value.trim(), executable: $('enExe').value.trim(),
    executable_path: $('enPath').value.trim(), start_template: $('enTemplate').value.trim(),
    health_path: $('enHealth').value.trim() || '/health', models_path: $('enModels').value.trim() || '/v1/models',
    chat_path: $('enChat').value.trim() || '/v1/chat/completions',
    version_args: $('enVerArgs').value.trim().split(/\s+/).filter(Boolean), description: $('enDesc').value.trim(),
  };
  if (!engine.key || !engine.executable) { toast('请填写 key 和可执行文件名'); return; }
  try { await post('/api/engines', engine); closeModal('engineModal'); toast('已保存'); refreshAll(); loadEngines(); }
  catch (e) { toast('保存失败: ' + e.message); }
}

/* ---------- Models ---------- */
async function discoverModels() {
  const roots = $('scanRoots').value.split('\n').map(s => s.trim()).filter(Boolean);
  try {
    toast('正在扫描模型文件…');
    const r = await api('/api/models/discover' + (roots.length ? '?root=' + encodeURIComponent(roots.join(',')) : ''));
    const models = r.models || [];
    $('modelList').innerHTML = models.length ? `<table><thead><tr><th>文件</th><th>格式</th><th>大小</th><th>架构</th><th>参数量</th><th>路径</th></tr></thead><tbody>` +
      models.map(m => `<tr><td><b>${esc(m.name)}</b></td><td>${esc(m.format)}</td><td>${(m.size_bytes/1073741824).toFixed(2)} GB</td><td>${esc(m['general.architecture'] || '—')}</td><td>${m.approx_params_b ? m.approx_params_b + ' B' : '—'}</td><td class="mono small" style="max-width:260px;word-break:break-all">${esc(m.path)}</td></tr>`).join('') + '</tbody></table>'
      : '<div class="empty">没有找到模型文件。请确认扫描目录正确。</div>';
    toast(`找到 ${models.length} 个模型`);
  } catch (e) { $('modelList').innerHTML = '<div class="empty">扫描失败: ' + esc(e.message) + '</div>'; }
}

/* ---------- Routes ---------- */
async function loadRoutes() {
  try {
    const r = await api('/api/routes');
    ROUTES = r.routes || [];
    $('routeList').innerHTML = ROUTES.length ? `<table><thead><tr><th>模型名</th><th>引擎</th><th>端口</th><th>模型路径</th><th>别名</th><th>操作</th></tr></thead><tbody>` +
      ROUTES.map(x => `<tr>
        <td><b>${esc(x.name)}</b></td><td>${esc(x.engine)}</td><td>${x.port}</td>
        <td class="mono small" style="max-width:240px;word-break:break-all">${esc(x.model_path || '—')}</td>
        <td class="small">${esc((x.aliases || []).join(', ') || '—')}</td>
        <td><button class="btn sm" onclick='useRoute(${JSON.stringify(x.name)})'>启动</button> <button class="btn sm" onclick='editRoute(${JSON.stringify(x.id)})'>编辑</button> <button class="btn sm danger" onclick='deleteRoute(${JSON.stringify(x.id)})'>删除</button></td>
      </tr>`).join('') + '</tbody></table>' : '<div class="empty">还没有路由，点击「添加路由」开始</div>';
    await loadBenchOptions();
  } catch (e) { $('routeList').innerHTML = '<div class="empty">加载失败: ' + esc(e.message) + '</div>'; }
}
function openRouteModal(route) {
  const engines = [...new Set([...(ENGINES || []).map(e => e.key), ...(CONFIG.engines || []).map(e => e.key)])];
  $('rtEngine').innerHTML = engines.map(k => `<option value="${esc(k)}">${esc(k)}</option>`).join('');
  const d = route || {};
  $('rtId').value = d.id || ''; $('rtName').value = d.name || '';
  $('rtEngine').value = d.engine || engines[0] || '';
  $('rtPort').value = d.port || 51000; $('rtCtx').value = d.ctx || 8192;
  $('rtNgl').value = d.ngl != null ? d.ngl : 99; $('rtGpuMem').value = d.gpu_mem || 0.9;
  $('rtPath').value = d.model_path || ''; $('rtAliases').value = (d.aliases || []).join(', ');
  $('rtExtra').value = d.extra_vars ? JSON.stringify(d.extra_vars) : '';
  $('routeModal').classList.add('show');
}
function editRoute(id) { openRouteModal(ROUTES.find(r => r.id === id)); }
function deleteRoute(id) {
  if (!confirm('删除这条路由？')) return;
  post('/api/routes/delete', { id }).then(() => { toast('已删除'); loadRoutes(); refreshAll(); }).catch(e => toast(e.message));
}
async function saveRoute() {
  let extra = {};
  try { extra = $('rtExtra').value.trim() ? JSON.parse($('rtExtra').value) : {}; }
  catch { toast('额外变量不是合法 JSON'); return; }
  const route = {
    id: $('rtId').value || undefined, name: $('rtName').value.trim(), engine: $('rtEngine').value,
    port: parseInt($('rtPort').value), ctx: parseInt($('rtCtx').value), ngl: parseInt($('rtNgl').value),
    gpu_mem: parseFloat($('rtGpuMem').value), model_path: $('rtPath').value.trim(),
    aliases: $('rtAliases').value.split(',').map(s => s.trim()).filter(Boolean), extra_vars: extra,
  };
  if (!route.name || !route.model_path) { toast('请填写模型名和模型路径'); return; }
  try { await post('/api/routes', route); closeModal('routeModal'); toast('已保存'); loadRoutes(); refreshAll(); }
  catch (e) { toast('保存失败: ' + e.message); }
}

/* ---------- Benchmark ---------- */
async function loadBenchOptions() {
  if (!CONFIG) CONFIG = await api('/api/config');
  ROUTES = CONFIG.routes || [];
  $('benchRoute').innerHTML = ROUTES.map(r => `<option value="${esc(r.id)}">${esc(r.name)}</option>`).join('');
  updateBenchEngines();
}
function updateBenchEngines() {
  const route = ROUTES.find(r => r.id === $('benchRoute').value);
  const keys = [...new Set([route && route.engine, ...ENGINES.filter(e => e.found).map(e => e.key)].filter(Boolean))];
  $('benchEngine').innerHTML = keys.map(k => `<option value="${esc(k)}">${esc(k)}</option>`).join('');
}
$('benchRoute') && $('benchRoute').addEventListener('change', updateBenchEngines);
function addBenchTask() {
  const routeId = $('benchRoute').value;
  if (!routeId) { toast('请先配置路由'); return; }
  BENCH_TASKS.push({ route_id: routeId, engine_key: $('benchEngine').value, max_tokens: parseInt($('benchMaxTokens').value), prompt: $('benchPrompt').value });
  renderBenchQueue();
}
function renderBenchQueue() {
  $('benchQueue').innerHTML = BENCH_TASKS.length ? BENCH_TASKS.map((t, i) =>
    `<div style="display:flex;justify-content:space-between;padding:8px 0;border-bottom:1px solid var(--border)">
      <div><b>${esc(ROUTES.find(r => r.id === t.route_id)?.name || t.route_id)}</b> · ${esc(t.engine_key)} · ${t.max_tokens} tokens</div>
      <button class="btn sm danger" onclick="BENCH_TASKS.splice(${i},1);renderBenchQueue()">移除</button>
    </div>`).join('') : '<div class="empty">尚未添加任务</div>';
}
async function runBenchmark() {
  if (!BENCH_TASKS.length) { toast('请先加入测试任务'); return; }
  try { await post('/api/benchmark', { tasks: BENCH_TASKS }); toast('测试已开始'); pollBench(); }
  catch (e) { toast(e.message); }
}
function pollBench() {
  clearInterval(BENCH_TIMER);
  BENCH_TIMER = setInterval(async () => {
    try {
      const s = await api('/api/benchmark');
      $('benchProgress').textContent = s.running ? `测试中… ${s.progress}/${s.total}` : (s.total ? `完成 ${s.progress}/${s.total}` : '');
      if (s.results && s.results.length) {
        const rows = s.results.map(r => `<tr><td>${esc(r.model || r.route_id)}</td><td>${esc(r.engine)}</td>
          <td>${r.error ? '<span class="badge red">失败</span>' : r.tokens_per_second + ' tok/s'}</td>
          <td>${r.total_seconds || '—'}</td><td class="small">${esc(r.error || r.sample || '')}</td></tr>`).join('');
        const best = s.results.filter(r => r.tokens_per_second).sort((a,b) => b.tokens_per_second - a.tokens_per_second)[0];
        $('benchResults').innerHTML = `<table><thead><tr><th>模型</th><th>引擎</th><th>速度</th><th>耗时</th><th>备注</th></tr></thead><tbody>${rows}</tbody></table>` +
          (best ? `<div class="banner ok" style="margin-top:14px"><div class="pulse"></div><div>推荐：<b>${esc(best.engine)}</b> · ${best.tokens_per_second} tok/s</div></div>` : '');
      }
      if (!s.running) clearInterval(BENCH_TIMER);
    } catch (e) { clearInterval(BENCH_TIMER); }
  }, 1200);
}

/* ---------- Chat ---------- */
async function sendChat() {
  const input = $('chatInput');
  const text = input.value.trim();
  if (!text) return;
  input.value = '';
  const box = $('chatBox');
  box.innerHTML += `<div style="margin:8px 0"><b>你:</b> ${esc(text)}</div>`;
  const resDiv = document.createElement('div');
  resDiv.style.cssText = 'margin:8px 0;color:var(--muted)';
  resDiv.textContent = '思考中…';
  box.appendChild(resDiv);
  box.scrollTop = box.scrollHeight;
  try {
    const model = ROUTES[0] && ROUTES[0].name;
    const r = await api('/v1/chat/completions', { method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ model: model, messages: [{role:'user', content:text}] }) });
    resDiv.innerHTML = `<b>助手:</b> ${esc(r.choices?.[0]?.message?.content || JSON.stringify(r))}`;
  } catch (e) { resDiv.textContent = '错误: ' + e.message; }
  box.scrollTop = box.scrollHeight;
}

/* ---------- Logs ---------- */
async function loadLogFiles() {
  try {
    const r = await api('/api/logs/list');
    const sel = $('logFile');
    const current = sel.value;
    sel.innerHTML = (r.logs || []).map(f => `<option value="${esc(f.name)}">${esc(f.name)} · ${(f.size/1024).toFixed(0)} KB</option>`).join('');
    if (current) sel.value = current;
  } catch (e) {}
}
async function pollLogs(reset) {
  const file = $('logFile').value;
  if (!file) { await loadLogFiles(); if (!$('logFile').value) return; }
  if (LOG_PAUSED) return;
  try {
    const r = await api('/api/logs/tail?file=' + encodeURIComponent($('logFile').value) + '&lines=300');
    $('logView').textContent = (r.lines || []).join('\n');
    if (reset) $('logView').scrollTop = $('logView').scrollHeight;
  } catch (e) { $('logView').textContent = '加载失败: ' + e.message; }
}
function toggleLogPause() {
  LOG_PAUSED = !LOG_PAUSED;
  $('logPause').textContent = LOG_PAUSED ? '▶ 继续' : '⏸ 暂停';
}
function clearLogView() { $('logView').textContent = ''; }
setInterval(() => { if (!$('page-logs').hidden) { loadLogFiles(); pollLogs(); } }, 2000);

/* ---------- Settings ---------- */
async function loadSettings() {
  if (!CONFIG) CONFIG = await api('/api/config');
  const g = CONFIG.gateway || {}, s = CONFIG.security || {}, st = CONFIG.settings || {};
  $('setHost').value = g.host || '127.0.0.1'; $('setPort').value = g.port || 8080;
  $('setTimeout').value = g.request_timeout || 600; $('setDefault').value = st.default_model || '';
  $('setToken').value = s.token || ''; $('setLan').checked = !!s.allow_lan; $('setBrowser').checked = st.browser_open !== false;
}
async function saveSettings() {
  CONFIG.gateway.host = $('setHost').value.trim() || '127.0.0.1';
  CONFIG.gateway.port = parseInt($('setPort').value) || 8080;
  CONFIG.gateway.request_timeout = parseInt($('setTimeout').value) || 600;
  CONFIG.settings.default_model = $('setDefault').value.trim();
  CONFIG.security.token = $('setToken').value.trim();
  CONFIG.security.allow_lan = $('setLan').checked;
  CONFIG.settings.browser_open = $('setBrowser').checked;
  try { await post('/api/config', CONFIG); toast('设置已保存（端口修改需重启网关生效）'); }
  catch (e) { toast('保存失败: ' + e.message); }
}
async function exportConfig() {
  const name = 'lmr-config-' + new Date().toISOString().slice(0,10) + '.json';
  const blob = new Blob([JSON.stringify(CONFIG, null, 2)], {type:'application/json'});
  const a = document.createElement('a'); a.href = URL.createObjectURL(blob); a.download = name; a.click();
  toast('配置已导出');
}
async function importConfig(event) {
  const file = event.target.files[0];
  if (!file) return;
  try {
    const text = await file.text();
    const data = JSON.parse(text);
    await post('/api/config', data);
    CONFIG = await api('/api/config');
    toast('配置已导入'); refreshAll(); loadSettings();
  } catch (e) { toast('导入失败: ' + e.message); }
}
function resetConfig() {
  if (!confirm('恢复默认配置？现有路由和引擎配置将丢失。')) return;
  post('/api/config/reset', {}).then(() => { toast('已恢复默认'); refreshAll(); loadSettings(); }).catch(e => toast(e.message));
}

/* ---------- standalone chat page helper ---------- */
window.addEventListener('DOMContentLoaded', refreshAll);
