"""Clash Verge Rev Script Override template and v3 console UI snippets."""

from __future__ import annotations

DEFAULT_PROBE_GROUP = "IPPure-Probe"
DEFAULT_PROBE_PORT = 17897


def render_clash_verge_override_script(
    *,
    production_group: str = "Proxy",
    probe_group: str = DEFAULT_PROBE_GROUP,
    probe_port: int = DEFAULT_PROBE_PORT,
) -> str:
    """Return a safe Clash Verge Rev Global Extension Script (Script Override)."""
    prod = (production_group or "Proxy").replace('"', '\\"')
    probe = (probe_group or DEFAULT_PROBE_GROUP).replace('"', '\\"')
    port = int(probe_port)
    return f"""// Clash Verge Rev 全局扩展脚本（Script Override）
// ⚠️ 严禁粘贴到「全局扩展覆写配置 (Merge)」！Merge 会覆盖原订阅所有策略组导致分流异常！
function main(config) {{
  const PROD_GROUP = "{prod}";
  const PROBE_GROUP = "{probe}";
  const PROBE_PORT = {port};

  config["proxy-groups"] = Array.isArray(config["proxy-groups"]) ? config["proxy-groups"] : [];
  config["listeners"] = Array.isArray(config["listeners"]) ? config["listeners"] : [];

  const prod = config["proxy-groups"].find(g => g && g.name === PROD_GROUP);
  const allProxies = (config.proxies || []).map(p => p && p.name).filter(Boolean);
  const probeNodes = prod && Array.isArray(prod.proxies) && prod.proxies.length
    ? [...prod.proxies]
    : [...allProxies];

  if (probeNodes.length && !config["proxy-groups"].some(g => g && g.name === PROBE_GROUP)) {{
    config["proxy-groups"].push({{
      name: PROBE_GROUP,
      type: "select",
      proxies: probeNodes,
    }});
  }}

  if (!config["listeners"].some(l => l && Number(l.port) === PROBE_PORT)) {{
    config["listeners"].push({{
      name: "ippure-probe-mixed",
      type: "mixed",
      listen: "127.0.0.1",
      port: PROBE_PORT,
      proxy: PROBE_GROUP,
    }});
  }}

  return config;
}}
"""


def render_clash_verge_guide_html() -> str:
    """Return HTML snippet for the Clash Verge Rev Script Override copy guide."""
    script_text = render_clash_verge_override_script()
    escaped = (
        script_text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )
    return f"""<details style="margin-top:12px;padding:10px 12px;border-radius:10px;background:rgba(15,23,42,.55);border:1px solid var(--border);">
      <summary style="cursor:pointer;font-size:13px;font-weight:600;">双通道零打扰配置引导：Clash Verge Rev 全局扩展脚本（点此展开）</summary>
      <div class="muted" style="margin:8px 0;color:#fde68a;">
        ⚠️ <strong>严禁放进「全局扩展覆写配置（Merge）」</strong>（Merge 会直接替换原订阅的全部策略组导致分流异常）。请粘贴到 Clash Verge Rev 的<strong>「全局扩展脚本（Script Override）」</strong>中，保存重载后在上方填入探测组名 <code>IPPure-Probe</code> 与代理地址 <code>http://127.0.0.1:17897</code>。
      </div>
      <div class="actions" style="margin-bottom:8px;">
        <button class="sm" type="button" onclick="copyVergeScript()">一键复制扩展脚本</button>
      </div>
      <pre id="vergeScriptBox" style="margin:0;padding:10px;border-radius:8px;background:rgba(2,6,23,.85);border:1px solid var(--border);font-size:12px;overflow:auto;max-height:240px;white-space:pre;">{escaped}</pre>
    </details>"""


def render_history_card_html() -> str:
    """Return HTML snippet for Section 5 minimal switch audit history list."""
    return """  <section class="card">
    <h2>
      <span>5. 最近切换与退避记录（持久化审计）</span>
      <button class="sm" onclick="refreshAll()">刷新记录</button>
    </h2>
    <table>
      <thead><tr><th>时间</th><th>通道</th><th>事件</th><th>节点变化</th><th>分数变化</th><th>原因</th></tr></thead>
      <tbody id="historyBody"></tbody>
    </table>
  </section>"""
