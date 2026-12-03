"""Zero-dependency embedded dark frosted-glass Web Console for http://127.0.0.1:18766/."""

from __future__ import annotations

from .clash_verge_script import render_clash_verge_guide_html, render_history_card_html


def render_console_html(port: int = 18766) -> str:
    """Return self-contained offline HTML+CSS+Vanilla JS console page."""
    verge_guide = render_clash_verge_guide_html()
    history_card = render_history_card_html()
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>IPPure 纯净度控制台 · 127.0.0.1:{port}</title>
<style>
:root {{
  --bg:#0b1020; --card:rgba(24,32,52,.78); --border:rgba(148,163,184,.18);
  --text:#f1f5f9; --muted:#94a3b8; --dim:#64748b; --accent:#38bdf8;
  --green:#34d399; --yellow:#fbbf24; --red:#f87171; --gray:#9ca3af;
}}
* {{ box-sizing:border-box; }}
body {{
  margin:0; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",sans-serif;
  background:radial-gradient(circle at top,#172554 0%,#0b1020 60%); color:var(--text);
  min-height:100vh; padding:20px; line-height:1.5;
}}
.wrap {{ max-width:980px; margin:0 auto; display:grid; gap:16px; }}
header {{
  display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:12px;
  padding:14px 18px; border-radius:14px; background:var(--card); border:1px solid var(--border);
  backdrop-filter:blur(12px);
}}
h1 {{ margin:0; font-size:18px; }}
.sub {{ color:var(--muted); font-size:12px; }}
.card {{
  background:var(--card); border:1px solid var(--border); border-radius:14px;
  padding:16px 18px; backdrop-filter:blur(12px);
}}
h2 {{ margin:0 0 12px; font-size:15px; display:flex; justify-content:space-between; align-items:center; }}
.grid {{ display:grid; grid-template-columns:repeat(auto-fill,minmax(260px,1fr)); gap:12px; }}
.status-item {{
  background:rgba(15,23,42,.65); border:1px solid var(--border); border-radius:12px;
  padding:12px 14px; border-left:4px solid var(--gray);
}}
.s-green {{ border-left-color:var(--green); }}
.s-yellow {{ border-left-color:var(--yellow); }}
.s-red {{ border-left-color:var(--red); }}
.row {{ display:flex; justify-content:space-between; align-items:center; gap:8px; }}
.score {{ font-size:24px; font-weight:800; }}
.c-green {{ color:var(--green); }} .c-yellow {{ color:var(--yellow); }}
.c-red {{ color:var(--red); }} .c-offline {{ color:var(--gray); }}
.tag {{
  display:inline-block; padding:1px 7px; border-radius:99px; font-size:11px;
  background:rgba(148,163,184,.15); color:var(--muted); margin-right:4px;
}}
.tag-dual {{ background:rgba(52,211,153,.18); color:var(--green); }}
.tag-fallback {{ background:rgba(251,191,36,.18); color:var(--yellow); }}
table {{ width:100%; border-collapse:collapse; font-size:13px; }}
th,td {{ text-align:left; padding:8px 6px; border-bottom:1px solid var(--border); }}
th {{ color:var(--muted); font-weight:600; }}
input[type=text],input[type=number],input[type=password],select {{
  background:rgba(15,23,42,.85); color:var(--text); border:1px solid var(--border);
  border-radius:8px; padding:6px 10px; font-size:13px; width:100%;
}}
.form-grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(190px,1fr)); gap:10px; }}
label {{ display:flex; flex-direction:column; gap:4px; font-size:12px; color:var(--muted); }}
label.inline {{ flex-direction:row; align-items:center; gap:6px; color:var(--text); cursor:pointer; }}
button {{
  background:rgba(56,189,248,.18); color:var(--text); border:1px solid rgba(56,189,248,.4);
  border-radius:8px; padding:6px 12px; font-size:13px; cursor:pointer;
}}
button:hover {{ background:rgba(56,189,248,.3); }}
button.primary {{ background:#0284c7; border-color:#38bdf8; }}
button.danger {{ background:rgba(248,113,113,.15); border-color:rgba(248,113,113,.4); color:#fecaca; }}
button.sm {{ padding:3px 8px; font-size:12px; }}
.actions {{ display:flex; gap:8px; flex-wrap:wrap; align-items:center; }}
.toast {{
  position:fixed; right:20px; bottom:20px; padding:10px 14px; border-radius:10px;
  background:#0f172a; border:1px solid var(--accent); color:var(--text); font-size:13px;
  display:none; z-index:99;
}}
.muted {{ color:var(--muted); font-size:12px; }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <h1>IPPure 纯净度控制台</h1>
      <div class="sub">仅监听 127.0.0.1:{port} · 单一口径 my.ippure.com/v1/info</div>
    </div>
    <div class="actions">
      <label class="inline"><input type="checkbox" id="maskIpToggle" /> IP 中间两段打码</label>
      <button class="sm" onclick="refreshAll()">刷新视图</button>
    </div>
  </header>

  <section class="card">
    <h2><span>1. 实时状态总览</span><span class="muted" id="snapTime">--</span></h2>
    <div class="grid" id="statusGrid"></div>
  </section>

  <section class="card">
    <h2><span>2. 检测条目管理（targets[]）</span><span class="muted">上岛硬上限 5 条，详情页最多 6 条</span></h2>
    <table>
      <thead>
        <tr><th>排序</th><th>名称</th><th>类型</th><th>出口参数</th><th>启用</th><th>上岛</th><th>Clash联动</th><th>操作</th></tr>
      </thead>
      <tbody id="targetsBody"></tbody>
    </table>
    <div style="margin-top:12px;padding-top:12px;border-top:1px solid var(--border);">
      <div class="form-grid">
        <label>ID (slug)<input type="text" id="tId" placeholder="如 hk-socks" /></label>
        <label>名称<input type="text" id="tName" placeholder="如 香港住宅" /></label>
        <label>类型
          <select id="tType" onchange="toggleTargetFields()">
            <option value="proxy">proxy (HTTP / SOCKS5)</option>
            <option value="direct">direct (本机直连)</option>
            <option value="probe_exe">probe_exe (独立探针)</option>
          </select>
        </label>
        <label id="proxyUrlWrap">代理地址<input type="text" id="tProxyUrl" placeholder="http://127.0.0.1:7897 或 socks5h://..." /></label>
        <label id="exePathWrap" style="display:none;">探针路径<input type="text" id="tExePath" placeholder="dist/ippure-lighthouse-probe.exe" /></label>
      </div>
      <div class="actions" style="margin-top:10px;">
        <label class="inline"><input type="checkbox" id="tEnabled" checked /> 启用检测</label>
        <label class="inline"><input type="checkbox" id="tPin" checked /> 显示上岛</label>
        <label class="inline"><input type="checkbox" id="tClashBound" /> 绑定 Clash</label>
        <button class="primary" onclick="addTarget()">新增条目</button>
      </div>
    </div>
  </section>

  <section class="card">
    <h2>
      <span>3. Clash 自动切换纯净 IP 引擎 <span id="channelBadge" class="tag">检测中</span></span>
      <div class="actions">
        <button class="sm" onclick="loadClashGroups()">读取 Clash 策略组</button>
        <button class="primary sm" id="btnOptimize" onclick="runOptimize()">立即优选纯净节点</button>
      </div>
    </h2>
    <div class="form-grid">
      <label class="inline"><input type="checkbox" id="swEnabled" /> 开启自动优选</label>
      <label class="inline"><input type="checkbox" id="swResidential" /> 必须住宅 IP</label>
      <label>目标策略组
        <select id="swGroupSelect" onchange="document.getElementById('swGroup').value=this.value">
          <option value="">-- 点击右上角读取 --</option>
        </select>
      </label>
      <label>生产策略组名（可手填）<input type="text" id="swGroup" placeholder="如 Proxy / Proxy" /></label>
      <label>触发重选阈值 (&gt;此分才动)<input type="number" id="swTrigger" min="0" max="100" value="50" /></label>
      <label>达标停止阈值 (&lt;=此分才切)<input type="number" id="swTarget" min="0" max="100" value="40" /></label>
      <label>每日自动切换上限 (0=不限)<input type="number" id="swMaxDaily" min="0" max="50" value="2" /></label>
      <label>独立探测策略组 (可选)<input type="text" id="swProbeGroup" placeholder="如 IPPure-Probe" /></label>
      <label>独立探测代理地址 (可选)<input type="text" id="swProbeProxy" placeholder="http://127.0.0.1:17897" /></label>
      <label>手动切换宽限期 (分钟)<input type="number" id="swGrace" min="0" max="1440" value="5" /></label>
      <label>全局冷却 (分钟)<input type="number" id="swGlobalCd" min="0" max="1440" value="10" /></label>
      <label>脏节点冷却 (分钟)<input type="number" id="swDirtyCd" min="0" max="1440" value="30" /></label>
      <label>白名单正则 (可选)<input type="text" id="swWhitelist" placeholder="留空表示不限" /></label>
      <label>黑名单正则<input type="text" id="swBlacklist" /></label>
      <label>Clash 控制地址<input type="text" id="clashController" /></label>
      <label>Clash Secret (留空保持不变)<input type="password" id="clashSecret" placeholder="未修改请留空" /></label>
    </div>
    <div class="actions" style="margin-top:12px;">
      <button class="primary" onclick="saveClashConfig()">保存 Clash 与全局配置</button>
      <span class="muted" id="optStatus"></span>
    </div>
    {verge_guide}
  </section>

  <section class="card">
    <h2>
      <span>4. 脏节点冷却池</span>
      <button class="danger sm" onclick="clearDirtyPool()">一键清空冷却池</button>
    </h2>
    <div class="muted" id="cooldownMeta" style="margin-bottom:8px;"></div>
    <table>
      <thead><tr><th>节点名</th><th>原因</th><th>分数</th><th>剩余冷却</th></tr></thead>
      <tbody id="dirtyBody"></tbody>
    </table>
  </section>

{history_card}
</div>
<div class="toast" id="toast"></div>
<script>
let currentConfig = null;

function toast(msg) {{
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.style.display = "block";
  clearTimeout(window._tt);
  window._tt = setTimeout(() => el.style.display = "none", 2800);
}}

function esc(s) {{
  return String(s ?? "").replace(/[&<>"']/g, c => ({{"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}}[c]));
}}

async function api(path, opts = {{}}) {{
  const res = await fetch(path, Object.assign({{ headers: {{ "Content-Type": "application/json" }} }}, opts));
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || ("HTTP " + res.status));
  return data;
}}

function toggleTargetFields() {{
  const t = document.getElementById("tType").value;
  document.getElementById("proxyUrlWrap").style.display = t === "proxy" ? "" : "none";
  document.getElementById("exePathWrap").style.display = t === "probe_exe" ? "" : "none";
}}

function renderSnapshot(snap) {{
  document.getElementById("snapTime").textContent = "本地更新 " + (snap.updated_at_local || "--:--");
  const grid = document.getElementById("statusGrid");
  grid.innerHTML = (snap.routes || []).map(r => {{
    const tier = r.tier || "offline";
    const score = r.fraud_score === null || r.fraud_score === undefined ? "--" : r.fraud_score;
    const bc = r.is_broadcast === false ? "原生" : r.is_broadcast === true ? "广播" : "—";
    const res = r.is_residential === true ? "住宅" : r.is_residential === false ? "机房" : "—";
    const stateTag = !r.enabled ? "已停用" : (r.stale ? "限流保旧" : (r.status === "ok" ? "正常" : "不可达"));
    return `<div class="status-item s-${{esc(tier)}}">
      <div class="row">
        <div><strong>${{esc(r.label)}}</strong> <span class="tag">${{esc(r.type)}}</span><span class="tag">${{esc(stateTag)}}</span></div>
        <div class="score c-${{esc(tier)}}">${{esc(score)}}</div>
      </div>
      <div class="muted" style="margin-top:4px;">${{esc(r.location || "未知地区")}} · ${{esc(bc)}} · ${{esc(res)}}</div>
      <div class="muted">${{esc([r.asn, r.as_org].filter(Boolean).join(" ") || "--")}}</div>
      <div class="row muted" style="margin-top:6px;">
        <span>IP ${{esc(r.ip || "--")}}</span>
        <span>更新 ${{esc(r.updated_at_local || "--:--")}}</span>
      </div>
    </div>`;
  }}).join("");
}}

function renderTargets(targets) {{
  const body = document.getElementById("targetsBody");
  body.innerHTML = targets.map((t, i) => `<tr>
    <td>
      <button class="sm" onclick="moveTarget(${{i}},-1)" ${{i===0?"disabled":""}}>↑</button>
      <button class="sm" onclick="moveTarget(${{i}},1)" ${{i===targets.length-1?"disabled":""}}>↓</button>
    </td>
    <td><strong>${{esc(t.name)}}</strong><div class="muted">${{esc(t.id)}}</div></td>
    <td>${{esc(t.type)}}</td>
    <td class="muted">${{esc(t.type==="proxy"?t.proxy_url:(t.type==="probe_exe"?t.exe_path:"本机直连"))}}</td>
    <td><input type="checkbox" ${{t.enabled?"checked":""}} onchange="patchTarget('${{esc(t.id)}}',{{enabled:this.checked}})" /></td>
    <td><input type="checkbox" ${{t.pin_to_island?"checked":""}} onchange="patchTarget('${{esc(t.id)}}',{{pin_to_island:this.checked}})" /></td>
    <td><input type="checkbox" ${{t.clash_bound?"checked":""}} ${{t.type!=="proxy"?"disabled":""}} onchange="patchTarget('${{esc(t.id)}}',{{clash_bound:this.checked}})" /></td>
    <td><button class="danger sm" onclick="deleteTarget('${{esc(t.id)}}')">删除</button></td>
  </tr>`).join("");
}}

function renderConfig(cfg) {{
  currentConfig = cfg;
  document.getElementById("maskIpToggle").checked = !!cfg.mask_ip;
  document.getElementById("clashController").value = cfg.clash_controller || "";
  document.getElementById("clashSecret").placeholder = cfg.clash_secret_configured ? "已配置（留空保持不变）" : "未配置";
  const sw = cfg.clash_auto_switch || {{}};
  document.getElementById("swEnabled").checked = !!sw.enabled;
  document.getElementById("swResidential").checked = !!sw.require_residential;
  document.getElementById("swGroup").value = sw.policy_group || "";
  document.getElementById("swTrigger").value = sw.trigger_threshold ?? 50;
  document.getElementById("swTarget").value = sw.target_threshold ?? sw.score_threshold ?? 40;
  document.getElementById("swMaxDaily").value = sw.max_auto_switches_per_day ?? 2;
  document.getElementById("swProbeGroup").value = sw.probe_policy_group || "";
  document.getElementById("swProbeProxy").value = sw.probe_proxy_url || "";
  document.getElementById("swGrace").value = sw.manual_grace_minutes ?? 5;
  document.getElementById("swGlobalCd").value = sw.global_cooldown_minutes ?? 10;
  document.getElementById("swDirtyCd").value = sw.dirty_cooldown_minutes ?? 30;
  document.getElementById("swWhitelist").value = sw.whitelist_pattern || "";
  document.getElementById("swBlacklist").value = sw.blacklist_pattern || "";
  renderTargets(cfg.targets || []);
}}

function renderClashStatus(st) {{
  const badge = document.getElementById("channelBadge");
  if (st.channel_mode === "dual") {{
    badge.textContent = "双通道零打扰";
    badge.className = "tag tag-dual";
  }} else {{
    badge.textContent = "单组回退" + (st.channel_fallback_reason ? `（${{st.channel_fallback_reason}}）` : "");
    badge.className = "tag tag-fallback";
  }}
  const bo = st.saturation_backoff_remaining_sec || 0;
  const maxD = st.max_auto_switches_per_day ?? 2;
  const dailyTxt = maxD > 0 ? `${{st.daily_auto_switches_used || 0}}/${{maxD}}次` : `${{st.daily_auto_switches_used || 0}}次(不限)`;
  document.getElementById("cooldownMeta").textContent =
    `今日自动切换 ${{dailyTxt}} · 全局冷却剩余 ${{st.global_cooldown_remaining_sec}}s · 饱和退避剩余 ${{bo}}s (阶梯 ${{st.saturation_backoff_step || 0}}) · 手动宽限剩余 ${{st.manual_grace_remaining_sec}}s` +
    (st.last_result ? ` · 最近优选：${{st.last_result.message}}` : "");
  const rows = st.dirty_pool || [];
  document.getElementById("dirtyBody").innerHTML = rows.length
    ? rows.map(x => `<tr><td>${{esc(x.node)}}</td><td>${{esc(x.reason)}}</td><td>${{esc(x.score ?? "--")}}</td><td>${{esc(x.remaining_sec)}}s</td></tr>`).join("")
    : `<tr><td colspan="4" class="muted">当前冷却池为空</td></tr>`;
}}

function renderHistory(items) {{
  const body = document.getElementById("historyBody");
  body.innerHTML = (items && items.length)
    ? items.map(h => {{
        const modeTxt = h.channel_mode === "dual" ? "双通道" : (h.channel_mode === "single_fallback" ? "单组回退" : (h.channel_mode || "--"));
        const nodeMove = h.from_node || h.to_node ? `${{h.from_node || "--"}} → ${{h.to_node || "--"}}` : "--";
        const scMove = (h.from_score !== null && h.from_score !== undefined) || (h.to_score !== null && h.to_score !== undefined)
          ? `${{h.from_score ?? "--"}} → ${{h.to_score ?? "--"}}` : "--";
        const reason = h.backoff_minutes ? `${{h.reason || ""}} (${{h.backoff_minutes}}m)` : (h.reason || "--");
        return `<tr><td class="muted">${{esc(h.time_local || "--")}}</td><td>${{esc(modeTxt)}}</td><td>${{esc(h.event)}}</td><td>${{esc(nodeMove)}}</td><td>${{esc(scMove)}}</td><td class="muted">${{esc(reason)}}</td></tr>`;
      }}).join("")
    : `<tr><td colspan="6" class="muted">暂无切换记录</td></tr>`;
}}

async function refreshAll() {{
  try {{
    const [snap, cfgRes, clRes, histRes] = await Promise.all([
      api("/api/daozai/snapshot"),
      api("/api/config"),
      api("/api/clash/status"),
      api("/api/clash/history?limit=30"),
    ]);
    renderSnapshot(snap);
    renderConfig(cfgRes.config);
    renderClashStatus(clRes.clash);
    renderHistory(histRes.history || []);
  }} catch (e) {{
    toast("加载失败：" + e.message);
  }}
}}

async function copyVergeScript() {{
  const txt = document.getElementById("vergeScriptBox").textContent || "";
  try {{
    await navigator.clipboard.writeText(txt);
    toast("已复制 Clash Verge Rev 全局扩展脚本");
  }} catch (_e) {{
    toast("复制失败，请手动选中代码框内容复制");
  }}
}}

async function addTarget() {{
  const payload = {{
    id: document.getElementById("tId").value.trim(),
    name: document.getElementById("tName").value.trim(),
    type: document.getElementById("tType").value,
    proxy_url: document.getElementById("tProxyUrl").value.trim(),
    exe_path: document.getElementById("tExePath").value.trim(),
    enabled: document.getElementById("tEnabled").checked,
    pin_to_island: document.getElementById("tPin").checked,
    clash_bound: document.getElementById("tClashBound").checked,
  }};
  try {{
    await api("/api/targets", {{ method: "POST", body: JSON.stringify(payload) }});
    toast("已新增检测条目");
    document.getElementById("tId").value = "";
    document.getElementById("tName").value = "";
    await refreshAll();
  }} catch (e) {{ toast("新增失败：" + e.message); }}
}}

async function patchTarget(id, patch) {{
  try {{
    await api("/api/targets/" + encodeURIComponent(id), {{ method: "PUT", body: JSON.stringify(patch) }});
    toast("已更新条目");
    await refreshAll();
  }} catch (e) {{ toast("更新失败：" + e.message); }}
}}

async function deleteTarget(id) {{
  try {{
    await api("/api/targets/" + encodeURIComponent(id), {{ method: "DELETE" }});
    toast("已删除条目");
    await refreshAll();
  }} catch (e) {{ toast("删除失败：" + e.message); }}
}}

async function moveTarget(idx, delta) {{
  if (!currentConfig) return;
  const ids = currentConfig.targets.map(t => t.id);
  const j = idx + delta;
  if (j < 0 || j >= ids.length) return;
  [ids[idx], ids[j]] = [ids[j], ids[idx]];
  try {{
    await api("/api/targets/reorder", {{ method: "POST", body: JSON.stringify({{ ids }}) }});
    await refreshAll();
  }} catch (e) {{ toast("排序失败：" + e.message); }}
}}

async function saveClashConfig() {{
  const targetVal = Number(document.getElementById("swTarget").value);
  const payload = {{
    mask_ip: document.getElementById("maskIpToggle").checked,
    clash_controller: document.getElementById("clashController").value.trim(),
    clash_secret: document.getElementById("clashSecret").value,
    clash_auto_switch: {{
      enabled: document.getElementById("swEnabled").checked,
      require_residential: document.getElementById("swResidential").checked,
      policy_group: document.getElementById("swGroup").value.trim(),
      score_threshold: targetVal,
      trigger_threshold: Number(document.getElementById("swTrigger").value),
      target_threshold: targetVal,
      max_auto_switches_per_day: Number(document.getElementById("swMaxDaily").value),
      probe_policy_group: document.getElementById("swProbeGroup").value.trim(),
      probe_proxy_url: document.getElementById("swProbeProxy").value.trim(),
      manual_grace_minutes: Number(document.getElementById("swGrace").value),
      global_cooldown_minutes: Number(document.getElementById("swGlobalCd").value),
      dirty_cooldown_minutes: Number(document.getElementById("swDirtyCd").value),
      whitelist_pattern: document.getElementById("swWhitelist").value.trim(),
      blacklist_pattern: document.getElementById("swBlacklist").value.trim(),
    }},
  }};
  try {{
    await api("/api/config", {{ method: "PUT", body: JSON.stringify(payload) }});
    document.getElementById("clashSecret").value = "";
    toast("配置已保存并热生效");
    await refreshAll();
  }} catch (e) {{ toast("保存失败：" + e.message); }}
}}

async function loadClashGroups() {{
  try {{
    const res = await api("/api/clash/groups");
    const sel = document.getElementById("swGroupSelect");
    sel.innerHTML = `<option value="">-- 选择策略组 --</option>` + (res.groups || []).map(g =>
      `<option value="${{esc(g.name)}}">${{esc(g.name)}} (${{esc(g.type)}}, 当前: ${{esc(g.now)}})</option>`
    ).join("");
    toast(`已读取 ${{(res.groups || []).length}} 个策略组`);
  }} catch (e) {{ toast("读取策略组失败：" + e.message); }}
}}

async function runOptimize() {{
  const btn = document.getElementById("btnOptimize");
  const st = document.getElementById("optStatus");
  btn.disabled = true;
  st.textContent = "正在试探候选节点，请稍候...";
  try {{
    const res = await api("/api/clash/optimize", {{ method: "POST", body: "{{}}" }});
    st.textContent = res.result?.message || "优选完成";
    toast(st.textContent);
    await refreshAll();
  }} catch (e) {{
    st.textContent = "优选失败：" + e.message;
    toast(st.textContent);
  }} finally {{
    btn.disabled = false;
  }}
}}

async function clearDirtyPool() {{
  try {{
    const res = await api("/api/clash/cooldown/clear", {{ method: "POST", body: "{{}}" }});
    toast(`已清空 ${{res.cleared}} 个冷却节点`);
    await refreshAll();
  }} catch (e) {{ toast("清空失败：" + e.message); }}
}}

document.getElementById("maskIpToggle").addEventListener("change", saveClashConfig);
refreshAll();
setInterval(refreshAll, 5000);
</script>
</body>
</html>
"""
