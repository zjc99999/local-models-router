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
  if (page === 'overview') refreshAll();
  if (page === 'environment') loadEnv();
  if (page === 'runtime') loadRuntime();
  if (page === 'engines') loadEngines();
  if (page === 'routes') loadRoutes();
  if (page === 'llama') loadLlamaStatus();
  if (page === 'symlinks') loadSymlinks();
  if (page === 'chat') loadChatState();
  if (page === 'benchmark') loadBenchOptions();
  if (page === 'logs') pollLogs(true);
  if (page === 'settings') loadSettings();
});

/* ---------- Overview ---------- */
async function refreshAll() {
  try {
    // /health returns HTTP 503 when no inference engine is loaded, but its
    // body still carries the llama_router state (with loaded models).  api()
    // throws on 503 and discards that body, so read /health via raw fetch and
    // parse regardless of status — otherwise the overview can't show a loaded
    // llama model even though the runtime page can.
    const fetchHealth = async () => {
      try {
        const res = await fetch('/health');
        return await res.json();  // works for both 200 and 503 bodies
      } catch (e) { return { status: 'degraded', error: e.message }; }
    };
    const [health, cfg, stats] = await Promise.all([
      fetchHealth(),
      api('/api/config'),
      api('/api/stats'),
    ]);
    CONFIG = cfg;
    ROUTES = cfg.routes || [];
    ENGINES = (await api('/api/engines')).engines || [];
    const ok = health.status === 'ok';
    const lr = health.llama_router;
    const banner = $('statusBanner');
    banner.className = 'banner ' + (ok ? 'ok' : 'off');
    // /health 503 only means "no engine loaded", never "gateway is down".
    // When no inference engine is active but the llama router is running,
    // surface that second layer instead of showing a misleading failure.
    let bTitle, bDetail;
    if (ok) {
      bTitle = '引擎运行中';
      bDetail = `模型 ${esc(health.active_model)} · ${esc(health.engine)} · 端口 ${health.port}`;
    } else if (lr && lr.running) {
      bTitle = '网关就绪 · 引擎待命';
      bDetail = `Llama 路由 ${esc(lr.base_url)} 运行中 · 已加载 ${lr.loaded.length} 个模型 · 按需加载`;
    } else {
      bTitle = '网关就绪 · 未加载引擎';
      bDetail = '启动网关不会自动加载引擎；在「路由配置」或「Llama 路由」按需启动';
    }
    banner.innerHTML = `<div class="pulse"></div><div><b>${bTitle}</b><div class="small muted">${bDetail}</div></div>`;
    // Engine link bar: show the currently loaded engine and its native URL
    // (gateway /v1 remains the agent-facing endpoint).
    const linkBar = $('engineLinkBar');
    const linkName = (ok && (health.engine || health.active_model))
      ? `${health.engine || ''}${health.active_model ? ' · ' + health.active_model : ''}`
      : (lr && lr.running ? 'llama.cpp 路由' + (lr.loaded && lr.loaded.length ? ' · ' + lr.loaded.join(', ') : '') : '');
    const linkUrl = ok ? health.native_webui : (lr && lr.running ? lr.base_url : null);
    if (linkUrl) {
      linkBar.style.display = 'flex';
      $('engineLinkName').textContent = linkName;
      $('engineLinkUrl').textContent = linkUrl;
      $('engineLink').href = linkUrl;
    } else {
      linkBar.style.display = 'none';
    }
    const llamaLoaded = (lr && lr.loaded) || [];
    $('stStatus').textContent = ok ? '运行中' : (lr && lr.running ? '路由待命' : '未加载');
    $('stEngine').textContent = ok ? health.engine : (lr && lr.running ? 'llama 路由就绪' : '未启动引擎');
    // When the llama router holds a loaded model there is no active_seppia/
    // strata route, so health.active_model is null — surface llama's model.
    $('stModel').textContent = health.active_model || (llamaLoaded.length ? llamaLoaded.join(', ') : '—');
    $('stPort').textContent = health.port ? 'port ' + health.port : (lr && lr.running ? 'port ' + lr.port : '—');
    $('stRoutes').textContent = ROUTES.length;
    $('stRequests').textContent = stats.requests || 0;
    $('stTokens').textContent = (stats.total_tokens || 0).toLocaleString() + ' tokens';
    $('gwStatus').innerHTML = `<span class="badge ${ok ? 'green' : 'amber'}">● 网关在线${ok ? '' : ' · 无引擎'}</span>`;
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
let STARTUP_TIMER = null;
function closeStartupModal() {
  $('startupModal').classList.remove('show');
  if (STARTUP_TIMER) { clearInterval(STARTUP_TIMER); STARTUP_TIMER = null; }
}
function showStartupModal(name) {
  $('startupTitle').textContent = '正在启动 ' + name + '…';
  $('startupPhase').textContent = '准备启动…';
  $('startupBar').style.width = '2%';
  $('startupMeta').textContent = '';
  $('startupLog').textContent = '';
  $('startupModal').classList.add('show');
}
function pollStartup(done) {
  if (STARTUP_TIMER) clearInterval(STARTUP_TIMER);
  let ticks = 0;
  STARTUP_TIMER = setInterval(async () => {
    try {
      const s = await api('/api/startup');
      $('startupPhase').textContent = s.label || s.phase || '启动中…';
      $('startupBar').style.width = (s.progress || 0) + '%';
      const time = s.timeout
        ? `${s.elapsed || 0}s / 超时 ${s.timeout}s`
        : `${s.elapsed || 0}s`;
      $('startupMeta').textContent = `${s.model || ''} · ${s.phase || ''} · ${time}` +
        (s.error ? ' · ' + s.error : '');
      const lines = s.log_tail || [];
      $('startupLog').textContent = lines.join('\n');
      $('startupLog').scrollTop = $('startupLog').scrollHeight;
      if (s.phase === 'error') {
        clearInterval(STARTUP_TIMER); STARTUP_TIMER = null;
        toast('启动失败: ' + (s.error || '未知错误'));
        if (done) done(false, s);
        return;
      }
      if (!s.running && s.phase === 'ready') {
        clearInterval(STARTUP_TIMER); STARTUP_TIMER = null;
        if (done) done(true, s);
        return;
      }
      if (++ticks > 900) { clearInterval(STARTUP_TIMER); STARTUP_TIMER = null; }
    } catch (e) { /* transient poll error; keep trying */ }
  }, 700);
}
async function useRoute(name) {
  showStartupModal(name);
  // Start polling immediately, then fire the (blocking) /use request. The
  // gateway updates /api/startup from inside ensure_route, so the bar moves
  // while the POST is still in flight.
  pollStartup(async (ok, state) => {
    if (ok) {
      $('startupPhase').textContent = '引擎就绪 ✓';
      toast('已启动 ' + name + ' · 端口 ' + (state && state.port || ''));
      setTimeout(closeStartupModal, 900);
    }
    refreshAll();
  });
  try {
    const r = await post('/use', { model: name });
    // If the POST returned before the modal noticed 'ready', finish here too.
    if (STARTUP_TIMER) {
      clearInterval(STARTUP_TIMER); STARTUP_TIMER = null;
      $('startupPhase').textContent = '引擎就绪 ✓';
      $('startupBar').style.width = '100%';
      toast('已启动，端口 ' + r.port);
      setTimeout(closeStartupModal, 900);
      refreshAll();
    }
    if (r.native_webui) window.open(r.native_webui, '_blank');
  } catch (e) {
    if (STARTUP_TIMER) { clearInterval(STARTUP_TIMER); STARTUP_TIMER = null; }
    $('startupPhase').textContent = '启动失败';
    $('startupMeta').textContent = e.message;
    toast('启动失败: ' + e.message);
  }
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
    // Fetch /health to get the engine's native WebUI URL and render a link bar.
    // /health returns 503 when no engine is loaded (but the llama router may
    // still be running), so read the body regardless of HTTP status.
    let health = null;
    try {
      const hres = await fetch('/health');
      health = await hres.json();
    } catch (e) { health = null; }
    const rtBar = $('rtEngineLinkBar');
    const rtLinkName = health && (health.engine || health.active_model)
      ? `${health.engine || ''}${health.active_model ? ' · ' + health.active_model : ''}` : '';
    const rtLinkUrl = health && (health.native_webui || (health.llama_router && health.llama_router.running))
      ? (health.native_webui || health.llama_router.base_url) : null;
    if (rtLinkUrl) {
      rtBar.style.display = 'flex';
      $('rtEngineLinkName').textContent = rtLinkName || 'llama.cpp 路由';
      $('rtEngineLinkUrl').textContent = rtLinkUrl;
      $('rtEngineLink').href = rtLinkUrl;
    } else {
      rtBar.style.display = 'none';
    }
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
    const pTag = p => p ? `<span class="badge ${p.is_moe ? 'amber' : 'green'}">${p.is_moe ? 'MoE' : 'dense'}</span> ctx=${p.ctx} · ${p.cpu_moe ? '--cpu-moe --moe-cache-mib ' + p.moe_cache_mib : 'GPU only'} · :${p.port}` : '—';
    $('modelList').innerHTML = models.length ? `<table><thead><tr><th>文件</th><th>格式</th><th>大小</th><th>架构</th><th>参数量</th><th>llama 参数</th><th>路径</th></tr></thead><tbody>` +
      models.map(m => `<tr><td><b>${esc(m.name)}</b></td><td>${esc(m.format)}</td><td>${(m.size_bytes/1073741824).toFixed(2)} GB</td><td>${esc(m['general.architecture'] || '—')}</td><td>${m.approx_params_b ? m.approx_params_b + ' B' : '—'}</td><td class="small">${pTag(m.llama_params)}</td><td class="mono small" style="max-width:260px;word-break:break-all">${esc(m.path)}</td></tr>`).join('') + '</tbody></table>'
      : '<div class="empty">没有找到模型文件。请确认扫描目录正确。</div>';
    toast(`找到 ${models.length} 个模型`);
  } catch (e) { $('modelList').innerHTML = '<div class="empty">扫描失败: ' + esc(e.message) + '</div>'; }
}
async function autoDiscoverModels() {
  try {
    toast('正在按设置的模型根目录自动发现…');
    const r = await post('/api/models/auto-discover', {});
    CONFIG = await api('/api/config');
    toast(r.added ? ('已新增 ' + r.added + ' 条路由（共 ' + r.routes + ' 条）') : '没有发现新模型');
    refreshAll();
  } catch (e) { toast('自动发现失败: ' + e.message); }
}

/* ---------- Routes ---------- */
async function loadRoutes() {
  try {
    const r = await api('/api/routes');
    ROUTES = r.routes || [];
    $('routeList').innerHTML = ROUTES.length ? `<table><thead><tr><th>模型名</th><th>引擎</th><th>端口</th><th>模型路径 / 运行配置</th><th>别名</th><th>操作</th></tr></thead><tbody>` +
      ROUTES.map(x => {
        const prof = (x.extra_vars || {}).profile;
        const modelCell = x.engine === 'strata' && prof
          ? `<span title="点击打开/编辑 Strata 运行配置">${esc(prof)}</span> <button class="btn sm" onclick='openProfile(${JSON.stringify(prof)})'>打开 JSON</button>`
          : esc(x.model_path || '—');
        return `<tr>
        <td><b>${esc(x.name)}</b></td><td>${esc(x.engine)}</td><td>${x.port}</td>
        <td class="mono small" style="max-width:300px;word-break:break-all">${modelCell}</td>
        <td class="small">${esc((x.aliases || []).join(', ') || '—')}</td>
        <td><button class="btn sm" onclick='useRoute(${JSON.stringify(x.name)})'>启动</button> <button class="btn sm" onclick='editRoute(${JSON.stringify(x.id)})'>编辑</button> <button class="btn sm danger" onclick='deleteRoute(${JSON.stringify(x.id)})'>删除</button></td>
      </tr>`;
      }).join('') + '</tbody></table>' : '<div class="empty">还没有路由，点击「添加路由」开始</div>';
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
  // Strata routes define their model through a run-config JSON (extra_vars.profile),
  // not a GGUF file. Make that explicit and surface the profile path.
  const isStrata = $('rtEngine').value === 'strata' || !!((d.extra_vars || {}).profile);
  $('rtPathLabel').textContent = isStrata ? '模型路径（Strata 由下方 extra_vars.profile 指定，通常留空）' : '模型文件路径';
  $('rtPath').placeholder = isStrata ? 'Strata 路由无需填写，见运行配置 JSON' : '/path/to/model.gguf';
  const hint = $('rtProfileHint');
  const prof = (d.extra_vars || {}).profile;
  if (prof) {
    hint.style.display = '';
    hint.innerHTML = `运行配置 JSON：<span class="mono">${esc(prof)}</span> <button class="btn sm" onclick='openProfile(${JSON.stringify(prof)})'>打开 / 编辑 JSON</button>`;
  } else {
    hint.style.display = 'none';
    hint.innerHTML = '';
  }
  $('routeModal').classList.add('show');
}
function editRoute(id) { openRouteModal(ROUTES.find(r => r.id === id)); }

/* ---------- Strata quick-setup templates ---------- */
async function loadRouteTemplates() {
  const sel = $('routeTemplateSel');
  if (!sel) return;
  try {
    const d = await api('/api/route-templates');
    for (const t of (d.templates || [])) {
      const opt = document.createElement('option');
      opt.value = t.key; opt.textContent = '⏬ ' + t.label;
      opt.title = t.description || '';
      sel.appendChild(opt);
    }
  } catch (e) { /* templates optional; ignore */ }
}
async function importRouteTemplate() {
  const sel = $('routeTemplateSel');
  const key = sel && sel.value;
  if (!key) return;
  sel.value = '';
  try {
    toast('正在导入模板…');
    const r = await post('/api/route-templates/import', { key });
    if (r.error) throw new Error(r.error);
    const extra = [];
    if (r.symlinks_created && r.symlinks_created.length) extra.push(`新建 ${r.symlinks_created.length} 个软链接`);
    toast('模板已导入' + (extra.length ? '（' + extra.join('、') + '）' : '') + '，请确认后保存');
    ROUTES = (await api('/api/routes')).routes || ROUTES;
    openRouteModal(r.route);  // fresh route, id empty until 保存 — no overwrite
  } catch (e) { toast('导入失败: ' + e.message); }
}
function deleteRoute(id) {
  if (!confirm('删除这条路由？')) return;
  post('/api/routes/delete', { id }).then(() => { toast('已删除'); loadRoutes(); refreshAll(); }).catch(e => toast(e.message));
}
async function saveRoute() {
  let extra = {};
  try { extra = $('rtExtra').value.trim() ? JSON.parse($('rtExtra').value) : {}; }
  catch { toast('额外变量不是合法 JSON'); return; }
  const id = $('rtId').value;
  // Start from the existing route so fields the form doesn't expose (e.g. env,
  // startup_timeout, backend bins) are preserved on edit — the POST handler
  // replaces the whole route object.
  const orig = id ? ROUTES.find(r => r.id === id) : null;
  const route = {
    ...(orig || {}),
    id: id || undefined, name: $('rtName').value.trim(), engine: $('rtEngine').value,
    port: parseInt($('rtPort').value), ctx: parseInt($('rtCtx').value), ngl: parseInt($('rtNgl').value),
    gpu_mem: parseFloat($('rtGpuMem').value), model_path: $('rtPath').value.trim(),
    aliases: $('rtAliases').value.split(',').map(s => s.trim()).filter(Boolean), extra_vars: extra,
  };
  if (!route.name) { toast('请填写模型名'); return; }
  const isStrata = route.engine === 'strata' || !!route.extra_vars.profile;
  if (!isStrata && !route.model_path) { toast('请填写模型文件路径'); return; }
  try { await post('/api/routes', route); closeModal('routeModal'); toast('已保存'); loadRoutes(); refreshAll(); }
  catch (e) { toast('保存失败: ' + e.message); }
}

/* ---------- Strata profile JSON editor ---------- */
async function openProfile(path) {
  try {
    const d = await api('/api/profile?path=' + encodeURIComponent(path));
    $('profileModalPath').textContent = d.path;
    $('profileContent').value = d.content;
    $('profileModalHint').textContent = '修改后点「保存到文件」；重启对应 Stratium 引擎才会生效（在路由页点「启动」即可重启）。';
    $('profileModal').classList.add('show');
  } catch (e) { toast('打开失败: ' + e.message); }
}
async function saveProfile() {
  const path = $('profileModalPath').textContent;
  const content = $('profileContent').value;
  try {
    await post('/api/profile', { path, content });
    closeModal('profileModal');
    toast('运行配置已保存');
    loadRoutes();
  } catch (e) { toast('保存失败: ' + e.message); }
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
// Keep the chat page in sync with the engine/model state shown on the other
// pages.  /health reflects the single active engine (or an idle llama router),
// /v1/models aggregates static routes + the llama router's GGUF list, so the
// dropdown always offers exactly what the gateway can actually serve.
let CHAT_ACTIVE_MODEL = null;
async function loadChatState() {
  // /health returns 503 when no engine is loaded; read the body regardless.
  let health = null;
  try {
    const hres = await fetch('/health');
    health = await hres.json();
  } catch (e) { health = null; }
  // Show the current engine link bar (same source as overview/runtime).
  const bar = $('chatEngineBar');
  const ok = health && health.status === 'ok';
  const lr = health && health.llama_router;
  const linkName = ok && (health.engine || health.active_model)
    ? `${health.engine || ''}${health.active_model ? ' · ' + health.active_model : ''}` : '';
  const linkUrl = ok ? health.native_webui
    : (lr && lr.running ? lr.base_url : null);
  if (linkUrl) {
    bar.style.display = 'flex';
    $('chatEngineName').textContent = linkName || 'llama.cpp 路由';
    $('chatEngineUrl').textContent = linkUrl;
    $('chatEngineLink').href = linkUrl;
  } else {
    bar.style.display = 'none';
  }
  // Model dropdown from the gateway's own /v1/models (what agents see).
  let models = [];
  try {
    const r = await api('/v1/models');
    models = (r.data || []).map(m => m.id).filter(Boolean);
  } catch (e) {}
  const sel = $('chatModel');
  const current = sel.value;
  sel.innerHTML = models.map(m => `<option value="${esc(m)}">${esc(m)}</option>`).join('');
  CHAT_ACTIVE_MODEL = (health && health.active_model) || null;
  // Preselect the actively loaded model if present, else keep prior choice,
  // else fall back to the first model the gateway actually exposes.
  const pref = CHAT_ACTIVE_MODEL && models.includes(CHAT_ACTIVE_MODEL)
    ? CHAT_ACTIVE_MODEL : (current && models.includes(current) ? current : models[0]);
  if (pref) sel.value = pref;
  // Hint explains how the choice maps to the active engine.
  let hint;
  if (ok && CHAT_ACTIVE_MODEL) {
    hint = `当前引擎：${esc(health.engine || '')} · 已加载模型 ${esc(CHAT_ACTIVE_MODEL)}。选择其它模型将按需切换引擎（全局同时仅 1 个引擎运行）。`;
  } else if (lr && lr.running) {
    hint = `Llama 路由运行中（${esc(lr.base_url)}），已加载 ${lr.loaded.length} 个模型；选择模型将按需加载并卸载当前模型。`;
  } else {
    hint = '当前未加载引擎。选择模型后首次调用会自动启动对应引擎。';
  }
  $('chatHint').innerHTML = hint;
}

async function sendChat() {
  const input = $('chatInput');
  const text = input.value.trim();
  if (!text) return;
  input.value = '';
  const model = $('chatModel').value || CHAT_ACTIVE_MODEL || (ROUTES[0] && ROUTES[0].name);
  if (!model) { toast('请先选择模型'); return; }
  const box = $('chatBox');
  box.innerHTML += `<div style="margin:8px 0"><b>你:</b> ${esc(text)}</div>`;
  const resDiv = document.createElement('div');
  resDiv.style.cssText = 'margin:8px 0;color:var(--muted)';
  resDiv.textContent = '思考中…';
  box.appendChild(resDiv);
  box.scrollTop = box.scrollHeight;
  try {
    const r = await api('/v1/chat/completions', { method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ model: model, messages: [{role:'user', content:text}] }) });
    const msg = r.choices?.[0]?.message || {};
    // Some engines (e.g. reasoning models) return text only in reasoning_content.
    const reply = msg.content || msg.reasoning_content || JSON.stringify(r);
    resDiv.innerHTML = `<b>助手:</b> ${esc(reply)}`;
    // Model may have switched; refresh the state bar/dropdown afterwards.
    loadChatState();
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
  $('setAutoDiscover').checked = !!st.auto_discover;
  $('setGpuWait').checked = st.gpu_wait_enabled !== false;
  $('setGpuThreshold').value = st.gpu_wait_threshold_mib || 2500;
  $('setModelRoots').value = (st.model_roots || []).join('\n');
  $('setCudaLib').value = st.llama_cuda_lib || '';
}
async function reloadConfig() {
  try {
    const r = await post('/api/config/reload', {});
    CONFIG = await api('/api/config');
    await loadSettings();
    toast(r.reloaded ? ('配置已重载，路由 ' + r.routes + ' 条') : '配置无变化');
  } catch (e) { toast('重载失败: ' + e.message); }
}
async function saveSettings() {
  CONFIG.gateway.host = $('setHost').value.trim() || '127.0.0.1';
  CONFIG.gateway.port = parseInt($('setPort').value) || 8080;
  CONFIG.gateway.request_timeout = parseInt($('setTimeout').value) || 600;
  CONFIG.settings.default_model = $('setDefault').value.trim();
  CONFIG.security.token = $('setToken').value.trim();
  CONFIG.security.allow_lan = $('setLan').checked;
  CONFIG.settings.browser_open = $('setBrowser').checked;
  CONFIG.settings.auto_discover = $('setAutoDiscover').checked;
  CONFIG.settings.gpu_wait_enabled = $('setGpuWait').checked;
  CONFIG.settings.gpu_wait_threshold_mib = parseInt($('setGpuThreshold').value) || 2500;
  CONFIG.settings.model_roots = $('setModelRoots').value.split('\n').map(s => s.trim()).filter(Boolean);
  CONFIG.settings.llama_cuda_lib = $('setCudaLib').value.trim();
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

/* ---------- Llama router (parallel gateway, native multi-model) ---------- */
async function loadLlamaStatus() {
  try {
    const s = await api('/api/llama/status');
    const box = $('llamaStatusBox');
    if (!s.enabled) {
      box.innerHTML = '<b>未启用</b> — 点击「启动路由」将自动启用并把端口写入配置。';
      $('llamaStartBtn').textContent = '▶ 启动路由';
      $('llamaModels').innerHTML = '<div class="empty">尚未启用 llama 路由</div>';
      $('llamaModelCount').textContent = '0';
      return;
    }
    $('llamaPort').value = s.port;
    const roots = $('llamaModelRoots');
    if (roots && !roots.dataset.touched) roots.value = (s.models_roots || []).join('\n');
    const loaded = s.models.filter(m => m.loaded);
    const mmCount = Object.keys(s.multimodal || {}).length;
    box.innerHTML = s.running
      ? `<b style="color:#3fb950">● 运行中</b> · 路由 ${esc(s.base_url)} · 共 ${s.models.length} 个模型${mmCount ? ` · ${mmCount} 个多模态` : ''} · 启动不加载引擎 · 同时只加载 1 个<br>
         <span class="muted">网关 8080（总管理入口，聚合全部模型）→ llama 路由 ${s.port}（原生多模型入口）→ 各模型 5 位后端端口（按需分配，当前已加载 ${loaded.length} 个）</span>`
      : '<b style="color:#d29922">○ 已配置未运行</b> — 点击「启动路由」（不会加载任何模型）。';
    $('llamaStartBtn').textContent = s.running ? '↻ 运行中' : '▶ 启动路由';
    $('llamaModelCount').textContent = s.models.length;
    const list = $('llamaModels');
    if (!s.models.length) {
      list.innerHTML = '<div class="empty">路由已启动但无模型</div>';
    } else {
      const webuiBase = (s.base_url || 'http://127.0.0.1:8005').replace(/\/$/, '');
      const webui = id => `${webuiBase}/?model=${encodeURIComponent(id)}`;
      list.innerHTML = '<table class="table"><thead><tr><th>模型</th><th>来源</th><th>能力</th><th>状态</th><th>后端端口</th><th>操作</th></tr></thead><tbody>' +
        s.models.map(m => `<tr>
          <td style="max-width:320px;word-break:break-all">${esc(m.id)}</td>
          <td>${esc(m.source)}</td>
          <td>${m.multimodal ? '<span class="badge blue">多模态</span>' : '<span class="badge gray">文本</span>'}</td>
          <td>${m.loaded ? '<span class="badge green">已加载</span>' : '<span class="badge gray">未加载</span>'}</td>
          <td>${m.backend_port ? ':' + m.backend_port : '—'}</td>
          <td>${m.loaded
            ? `<a class="btn small" href="${esc(webui(m.id))}" target="_blank">原生 WebUI ↗</a> <button class="btn small" onclick="llamaUnload('${esc(m.id)}')">卸载</button>`
            : `<button class="btn small primary" onclick="llamaLoad('${esc(m.id)}')">加载</button>`}</td>
        </tr>`).join('') + '</tbody></table>';
    }
    try {
      const p = await api('/api/llama/preset');
      $('llamaPreset').textContent = p.content || '(空)';
    } catch { $('llamaPreset').textContent = '(读取失败)'; }
  } catch (e) {
    toast('读取 llama 状态失败: ' + e.message);
  }
}
async function llamaSaveSettings() {
  const port = parseInt($('llamaPort').value) || 8005;
  const roots = ($('llamaModelRoots').value || '').split('\n').map(x => x.trim()).filter(Boolean);
  const running = (await api('/api/llama/status')).running;
  if (running) {
    toast('修改设置需要先停止路由；正在停止…');
    await post('/api/llama/stop', {});
  }
  const r = await post('/api/llama/settings', { port, models_roots: roots });
  if (!r.status || r.status !== 'ok') { toast('保存失败'); return; }
  if (roots.length) await post('/api/llama/preset', { models_roots: roots });
  toast(`设置已保存（端口 ${port}）${running ? '，路由已停止，请点「启动路由」重启' : ''}`);
  $('llamaModelRoots').dataset.touched = '';
  loadLlamaStatus();
}
async function llamaRegeneratePreset() {
  const roots = ($('llamaModelRoots').value || '').split('\n').map(x => x.trim()).filter(Boolean);
  try {
    const r = await post('/api/llama/preset', roots.length ? { models_roots: roots } : {});
    toast(`预设已重新生成：${r.count} 个模型${r.multimodal && Object.keys(r.multimodal).length ? `，${Object.keys(r.multimodal).length} 个多模态` : ''}（需重启路由生效）`);
    loadLlamaStatus();
  } catch (e) { toast('生成预设失败: ' + e.message); }
}
async function llamaStart() {
  try {
    const port = parseInt($('llamaPort').value) || 8005;
    const roots = ($('llamaModelRoots').value || '').split('\n').map(x => x.trim()).filter(Boolean);
    toast('正在启动 llama 路由（首次加载预设可能需要几秒）…');
    const body = { port, models_roots: roots };
    const r = await post('/api/llama/start', body);
    if (!r.ok) throw new Error(r.error || '启动失败');
    toast(`路由已启动 :${r.port}，共 ${r.models} 个模型`);
    loadLlamaStatus();
  } catch (e) { toast('启动失败: ' + e.message); }
}
async function llamaStop() {
  try {
    await post('/api/llama/stop', {});
    toast('路由已停止');
    loadLlamaStatus();
  } catch (e) { toast('停止失败: ' + e.message); }
}
async function llamaLoad(id) {
  try {
    toast('正在加载 ' + id + '（会先卸载当前模型）…');
    const r = await post('/api/llama/load', { model: id, prompt: 'hi', max_tokens: 8 });
    if (!r.ok) throw new Error(r.error || '加载失败');
    if (r.webui_url) {
      toast(`已加载，后端端口 ${r.backend_port || '?'} — 请从「原生 WebUI」按钮打开（经路由 ?model= 转发；直连后端端口会被 llama 拒绝）`);
    } else {
      toast('已加载（未检测到后端端口）');
    }
    loadLlamaStatus();
  } catch (e) { toast('加载失败: ' + e.message); }
}
async function llamaUnload(id) {
  try {
    toast('正在卸载 ' + id + ' …');
    const r = await post('/api/llama/unload', { model: id });
    if (!r.ok) throw new Error(r.error || '卸载失败');
    toast('已卸载 ' + id);
    loadLlamaStatus();
  } catch (e) { toast('卸载失败: ' + e.message); }
}

/* ---------- Symlink manager ---------- */
let SYMLINKS = [];

function symRoot() { return ($('symRoot') && $('symRoot').value.trim()) || ''; }

async function loadSymlinks() {
  try {
    const data = await api('/api/symlinks?root=' + encodeURIComponent(symRoot()));
    if (data.error) { toast(data.error); return; }
    SYMLINKS = data.links || [];
    const broken = data.broken || 0, fixable = data.fixable || 0;
    $('symSummary').textContent = `共 ${data.total} 个软链接 · ${broken} 个断链（${fixable} 个可按规则修复）· 受管根目录 ${data.root}`;
    $('symCount').textContent = data.total;
    $('symFixAllBtn').disabled = !fixable;
    renderSymRules(data.rules || []);
    const tb = $('symTable').querySelector('tbody');
    if (!SYMLINKS.length) {
      tb.innerHTML = '<tr><td colspan="3" class="muted">未发现软链接</td></tr>';
      return;
    }
    tb.innerHTML = SYMLINKS.map((l, i) => {
      const ok = l.status === 'ok';
      const size = l.size != null ? ' · ' + (l.size / (1024**3)).toFixed(2) + ' GiB' : '';
      const status = ok
        ? `<span class="badge green">正常${size}</span>`
        : `<span class="badge red">断链</span>`;
      const target = esc(l.target) + (l.target_abs && l.target !== l.target_abs ? `<br><span class="muted">→ ${esc(l.target_abs)}</span>` : '');
      const fixBtn = (!ok && l.suggestion)
        ? `<button class="btn sm primary" onclick="symFixOne(${i})" title="修复为：${esc(l.suggestion)}">修复</button> `
        : '';
      const delBtn = `<button class="btn sm danger" onclick="symDelete(${i})">删除</button>`;
      const rowCls = l.suggestion ? ' style="background:rgba(210,153,34,.08)"' : '';
      return `<tr${rowCls}>
        <td class="mono" style="word-break:break-all">${esc(l.rel)}</td>
        <td>${status}<br><span class="mono muted" style="word-break:break-all">${target}</span>${l.suggestion ? `<br><span class="small" style="color:var(--amber)">建议: ${esc(l.suggestion)}</span>` : ''}</td>
        <td style="white-space:nowrap">${fixBtn}${delBtn}</td></tr>`;
    }).join('');
  } catch (e) { toast('扫描失败: ' + e.message); }
}

function renderSymRules(rules) {
  const box = $('symRulesCard');
  box.style.display = 'block';
  $('symRulesList').innerHTML = rules.length
    ? rules.map((r, i) => `<div class="form-row" style="display:flex;gap:8px;align-items:center">
        <code class="mono" style="flex:1">${esc(r.from)}</code><span>→</span>
        <code class="mono" style="flex:1">${esc(r.to)}</code>
        <button class="btn sm danger" onclick="symRemoveRule(${i})">删除</button></div>`).join('')
    : '<p class="muted small">暂无规则</p>';
}

async function symSaveRules(rules) {
  try {
    await post('/api/symlinks/rules', { rules });
    toast('规则已保存');
    renderSymRules(rules);
    loadSymlinks();
  } catch (e) { toast('保存规则失败: ' + e.message); }
}
function symAddRule() {
  const from = $('symRuleFrom').value.trim(), to = $('symRuleTo').value.trim();
  if (!from || !to || from === to) { toast('请填写不同的原路径与目标路径片段'); return; }
  api('/api/symlinks/rules').then(d => {
    const next = (d.rules || []).concat([{ from, to }]);
    symSaveRules(next);
    $('symRuleFrom').value = ''; $('symRuleTo').value = '';
  });
}
function symRemoveRule(i) {
  api('/api/symlinks/rules').then(d => symSaveRules((d.rules || []).filter((_, n) => n !== i)));
}
function symResetRules() {
  api('/api/symlinks/rules').then(d => {
    // Server reset isn't a separate endpoint; remove all then reload defaults by
    // posting the built-in defaults through a fresh reload of rules.
    symSaveRules([{ from: '/d/Ai/Qwen4-35B-Models', to: '/d/AIStore/Qwen4-35B-Models' }]);
  });
}

async function symFixOne(i) {
  const l = SYMLINKS[i];
  if (!l || !l.suggestion) return;
  try {
    const r = await post('/api/symlinks/fix', { root: symRoot(), items: [{ rel: l.rel, target: l.suggestion }] });
    const res = (r.results || [])[0] || {};
    if (!res.ok) throw new Error(res.error || '修复失败');
    toast('已修复: ' + l.rel);
    loadSymlinks();
  } catch (e) { toast('修复失败: ' + e.message); }
}
async function symFixAll() {
  try {
    toast('正在批量修复断链…');
    const r = await post('/api/symlinks/fix-all', { root: symRoot() });
    if (r.error) throw new Error(r.error);
    toast(`完成：修复 ${r.fixed || 0} 项`);
    loadSymlinks();
  } catch (e) { toast('批量修复失败: ' + e.message); }
}
async function symCreate() {
  const link_path = $('symNewLink').value.trim(), target = $('symNewTarget').value.trim();
  if (!link_path || !target) { toast('请填写链接路径和目标路径'); return; }
  try {
    const r = await post('/api/symlinks/create', {
      root: symRoot(), link_path, target,
      force: $('symForce').checked, allow_broken: $('symAllowBroken').checked });
    if (r.error) throw new Error(r.error);
    toast('已创建: ' + r.path);
    $('symNewLink').value = ''; $('symNewTarget').value = '';
    $('symForce').checked = false; $('symAllowBroken').checked = false;
    loadSymlinks();
  } catch (e) { toast('创建失败: ' + e.message); }
}
async function symDelete(i) {
  const l = SYMLINKS[i];
  if (!l || !confirm('确定删除软链接？\n' + l.path + '\n\n（只删除链接本身，不会删除目标文件）')) return;
  try {
    const r = await post('/api/symlinks/delete', { root: symRoot(), rel: l.rel });
    if (r.error) throw new Error(r.error);
    toast('已删除: ' + l.rel);
    loadSymlinks();
  } catch (e) { toast('删除失败: ' + e.message); }
}

/* ---------- standalone chat page helper ---------- */
window.addEventListener('DOMContentLoaded', () => {
  refreshAll();
  loadRouteTemplates();
  const tplSel = $('routeTemplateSel');
  if (tplSel) tplSel.addEventListener('change', importRouteTemplate);
});
