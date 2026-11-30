const DEFAULT_SNAPSHOT_URL = "http://127.0.0.1:18766/api/daozai/snapshot";
const MANAGE_HINT = "管理: 127.0.0.1:18766";
const PINNED_HEIGHT = 22;
const MAX_PINNED = 5;
const MAX_DETAIL_ROWS = 6;
const MAX_CANVAS_HEIGHT = 360;

const COLOR_GREEN = "#34D399";
const COLOR_YELLOW = "#FBBF24";
const COLOR_RED = "#F87171";
const COLOR_GRAY = "#9CA3AF";
const COLOR_DOT = "#6B7280";

function scoreColor(score) {
  if (typeof score !== "number" || !Number.isFinite(score)) {
    return COLOR_GRAY;
  }
  if (score <= 30) return COLOR_GREEN;
  if (score <= 60) return COLOR_YELLOW;
  return COLOR_RED;
}

function formatScore(score) {
  if (typeof score !== "number" || !Number.isFinite(score)) {
    return "--";
  }
  return String(Math.max(0, Math.min(100, Math.round(score))));
}

function parseSnapshot(source) {
  if (!source || source.status !== "ready" || !source.text) {
    return null;
  }
  try {
    const parsed = JSON.parse(source.text);
    return parsed && typeof parsed === "object" ? parsed : null;
  } catch {
    return null;
  }
}

function parseObservedAt(obj) {
  if (Number.isInteger(obj?.observed_at) && obj.observed_at > 0) {
    return obj.observed_at;
  }
  if (obj?.updated_at) {
    const ms = Date.parse(obj.updated_at);
    if (Number.isFinite(ms) && ms > 0) {
      return Math.floor(ms / 1000);
    }
  }
  return undefined;
}

// Prioritize host-formatted local HH:MM string to completely bypass QuickJS UTC+0 timezone.
function formatClock(obj) {
  if (obj && typeof obj.updated_at_local === "string" && obj.updated_at_local.trim()) {
    return obj.updated_at_local.trim();
  }
  let ms = null;
  if (obj && Number.isInteger(obj.observed_at) && obj.observed_at > 0) {
    ms = obj.observed_at * 1000;
  } else if (obj && obj.updated_at) {
    const parsed = Date.parse(obj.updated_at);
    if (Number.isFinite(parsed)) ms = parsed;
  }
  if (ms === null || !Number.isFinite(ms)) return "--:--";
  const d = new Date(ms);
  const hh = String(d.getHours()).padStart(2, "0");
  const mm = String(d.getMinutes()).padStart(2, "0");
  return `${hh}:${mm}`;
}

function textNode(value, x, y, size, options = {}) {
  return Object.assign({ text: String(value), at: [x, y], size }, options);
}

function rectNode(x, y, w, h, fill, options = {}) {
  return Object.assign(
    { rect: [x, y, w, h], r: options.r === undefined ? 12 : options.r, fill },
    options,
  );
}

function normalizeRoutes(snapshot) {
  const list = Array.isArray(snapshot?.routes) ? snapshot.routes : [];
  const normalized = list
    .filter((item) => item && typeof item === "object")
    .map((raw, idx) => {
      const score =
        typeof raw.fraud_score === "number" && Number.isFinite(raw.fraud_score)
          ? Math.max(0, Math.min(100, Math.round(raw.fraud_score)))
          : null;
      const status = String(raw.status || (score !== null ? "ok" : "offline"));
      const order = Number.isFinite(Number(raw.order)) ? Number(raw.order) : idx;
      return {
        id: String(raw.id || `target-${idx}`),
        label: String(raw.label || raw.name || raw.id || `目标${idx + 1}`).slice(0, 14),
        enabled: raw.enabled !== false,
        pinToIsland: raw.pin_to_island !== false,
        order,
        _idx: idx,
        status,
        rateLimited: Boolean(raw.rate_limited || raw.stale || status === "stale"),
        score,
        scoreText: formatScore(score),
        color: scoreColor(score),
        location: String(raw.location || "").slice(0, 28),
        asn: String(raw.asn || "").slice(0, 14),
        asOrg: String(raw.as_org || "").slice(0, 28),
        ip: String(raw.ip || "").slice(0, 44),
        isResidential:
          typeof raw.is_residential === "boolean" ? raw.is_residential : null,
        isBroadcast:
          typeof raw.is_broadcast === "boolean" ? raw.is_broadcast : null,
        updatedClock: formatClock(raw),
        error: String(raw.error || "").slice(0, 36),
      };
    });

  normalized.sort((a, b) => (a.order !== b.order ? a.order - b.order : a._idx - b._idx));
  return normalized;
}

// Top pinned bar: strictly pure colored numbers separated by '·', capped at 5, ZERO text names.
function buildPinnedCanvas(scores) {
  const safeScores = Array.isArray(scores) && scores.length > 0
    ? scores.slice(0, MAX_PINNED)
    : [null];
  const nodes = [];
  let x = 2;
  const y = 15;
  const fontSize = 12;

  for (let i = 0; i < safeScores.length; i += 1) {
    const score = safeScores[i];
    const label = formatScore(score);
    const fill = scoreColor(score);
    nodes.push(textNode(label, x, y, fontSize, { weight: 700, fill }));
    x += Math.max(10, label.length * 7.5);
    if (i < safeScores.length - 1) {
      x += 3;
      nodes.push(textNode("·", x, y, fontSize, { weight: 700, fill: COLOR_DOT }));
      x += 7;
    }
  }

  return {
    width: Math.max(24, Math.ceil(x + 2)),
    height: PINNED_HEIGHT,
    fit_width: true,
    nodes,
  };
}

// Daozai SDK v1 rule: island.pinned MUST NOT contain both `text` and `canvas`.
function buildPinned(routes) {
  const pinnedScores = routes
    .filter((r) => r.enabled && r.pinToIsland)
    .slice(0, MAX_PINNED)
    .map((r) => r.score);
  return {
    canvas: buildPinnedCanvas(pinnedScores),
  };
}

function selectDetailRoutes(routes) {
  const enabled = routes.filter((r) => r.enabled);
  if (enabled.length <= MAX_DETAIL_ROWS) {
    return enabled;
  }
  const prioritized = enabled.slice().sort((a, b) => {
    if (a.pinToIsland !== b.pinToIsland) {
      return a.pinToIsland ? -1 : 1;
    }
    return a.order !== b.order ? a.order - b.order : a._idx - b._idx;
  });
  return prioritized.slice(0, MAX_DETAIL_ROWS);
}

function buildLargeCardNodes(route, y) {
  const nodes = [];
  const x = 8;
  const w = 371;
  const h = 96;

  nodes.push(rectNode(x, y, w, h, "$card", { r: 12, shadow: "sm" }));
  nodes.push(rectNode(x + 10, y + 14, 4, h - 28, route.color, { r: 2 }));
  nodes.push(textNode(route.label, x + 22, y + 26, 13, { weight: 700, fill: "$text", max_width: 96 }));

  if (route.score !== null) {
    const bcTag =
      route.isBroadcast === false ? "原生" : route.isBroadcast === true ? "广播" : "—";
    const resTag =
      route.isResidential === true ? "住宅" : route.isResidential === false ? "机房" : "—";
    const resColor =
      route.isResidential === true
        ? COLOR_GREEN
        : route.isResidential === false
          ? COLOR_YELLOW
          : COLOR_GRAY;

    nodes.push(textNode(bcTag, x + 122, y + 25, 10.5, { weight: 600, fill: "$muted" }));
    nodes.push(textNode("·", x + 150, y + 25, 10.5, { fill: "$dim" }));
    nodes.push(textNode(resTag, x + 158, y + 25, 10.5, { weight: 600, fill: resColor }));

    if (route.rateLimited) {
      nodes.push(textNode("限流保旧", x + 192, y + 25, 10, { weight: 600, fill: COLOR_YELLOW }));
    }
  } else {
    nodes.push(textNode("不可达", x + 122, y + 25, 10.5, { weight: 600, fill: COLOR_GRAY }));
  }

  nodes.push(
    textNode(route.scoreText, x + w - 14, y + 35, 23, {
      align: "right",
      weight: 800,
      fill: route.color,
    }),
  );

  if (route.score !== null) {
    const asnPart = [route.asn, route.asOrg].filter(Boolean).join(" ");
    const locLine = [route.location || "未知地区", asnPart].filter(Boolean).join(" · ");
    nodes.push(textNode(locLine, x + 22, y + 53, 11, { fill: "$text", max_width: 278 }));
  } else {
    const errLine = route.error ? `出口异常：${route.error}` : "等待探测或代理不可达";
    nodes.push(textNode(errLine, x + 22, y + 53, 11, { fill: "$muted", max_width: 278 }));
  }

  nodes.push(
    textNode(`IP ${route.ip || "--"}`, x + 22, y + 77, 10.5, {
      fill: "$muted",
      max_width: 215,
    }),
  );
  const timeLabel = route.rateLimited
    ? `退避 · ${route.updatedClock}`
    : `更新 ${route.updatedClock}`;
  nodes.push(
    textNode(timeLabel, x + w - 14, y + 77, 10, { align: "right", fill: "$dim" }),
  );

  return nodes;
}

function buildCompactRowNodes(route, y) {
  const nodes = [];
  const x = 8;
  const w = 371;
  const h = 50;

  nodes.push(rectNode(x, y, w, h, "$card", { r: 10 }));
  nodes.push(rectNode(x + 8, y + 8, 3.5, h - 16, route.color, { r: 2 }));

  // Line 1: Name + compact tags + right score
  nodes.push(textNode(route.label, x + 18, y + 20, 12, { weight: 700, fill: "$text", max_width: 96 }));
  if (route.score !== null) {
    const bcTag =
      route.isBroadcast === false ? "原生" : route.isBroadcast === true ? "广播" : "—";
    const resTag =
      route.isResidential === true ? "住宅" : route.isResidential === false ? "机房" : "—";
    const tagStr = route.rateLimited ? `${bcTag}·${resTag}·保旧` : `${bcTag}·${resTag}`;
    nodes.push(textNode(tagStr, x + 118, y + 20, 10, { fill: "$muted", max_width: 175 }));
  } else {
    nodes.push(textNode("不可达", x + 118, y + 20, 10, { fill: COLOR_GRAY }));
  }
  nodes.push(
    textNode(route.scoreText, x + w - 12, y + 22, 16, {
      align: "right",
      weight: 800,
      fill: route.color,
    }),
  );

  // Line 2: Location + IP (left) + local update time (right)
  const subLeft =
    route.score !== null
      ? [route.location || "未知", route.ip || "--"].filter(Boolean).join(" · ")
      : route.error || "等待探测";
  nodes.push(textNode(subLeft, x + 18, y + 39, 10, { fill: "$muted", max_width: 268 }));
  nodes.push(
    textNode(route.updatedClock, x + w - 12, y + 39, 9.5, { align: "right", fill: "$dim" }),
  );
  return nodes;
}

function buildCanvas(routes) {
  const visible = selectDetailRoutes(routes);
  const nodes = [];

  if (visible.length === 0) {
    nodes.push(rectNode(8, 8, 371, 140, "$card", { r: 14 }));
    nodes.push(
      textNode("暂无已启用的检测条目", 193.5, 72, 14, {
        align: "center",
        weight: 700,
        fill: "$text",
      }),
    );
    nodes.push(
      textNode("请打开本地控制台添加或启用检测目标", 193.5, 98, 11, {
        align: "center",
        fill: "$muted",
      }),
    );
    nodes.push(textNode(MANAGE_HINT, 193.5, 168, 10, { align: "center", fill: "$dim" }));
    return { height: 180, nodes };
  }

  let bottomY = 8;
  if (visible.length <= 3) {
    const cardH = 96;
    const gap = 8;
    for (let i = 0; i < visible.length; i += 1) {
      const y = 8 + i * (cardH + gap);
      const cNodes = buildLargeCardNodes(visible[i], y);
      for (let j = 0; j < cNodes.length; j += 1) nodes.push(cNodes[j]);
      bottomY = y + cardH;
    }
  } else {
    const rowH = 50;
    const gap = 5;
    for (let i = 0; i < visible.length; i += 1) {
      const y = 8 + i * (rowH + gap);
      const rNodes = buildCompactRowNodes(visible[i], y);
      for (let j = 0; j < rNodes.length; j += 1) nodes.push(rNodes[j]);
      bottomY = y + rowH;
    }
  }

  const footerY = Math.min(MAX_CANVAS_HEIGHT - 9, bottomY + 18);
  nodes.push(textNode(MANAGE_HINT, 193.5, footerY, 10, { align: "center", fill: "$dim" }));
  const height = Math.min(MAX_CANVAS_HEIGHT, footerY + 9);

  // Expanded status.canvas MUST NOT include fit_width and height MUST be <= 360.
  return { height, nodes };
}

function buildOfflineCanvas() {
  return {
    height: 328,
    nodes: [
      rectNode(8, 8, 371, 290, "$card", { r: 16, shadow: "md" }),
      textNode("IPPure 守护进程未连接", 193.5, 132, 17, {
        align: "center",
        weight: 800,
        fill: "$text",
      }),
      textNode("请启动本机 IPPure 监控服务 (127.0.0.1:18766)", 193.5, 160, 11.5, {
        align: "center",
        fill: "$muted",
        max_width: 340,
      }),
      textNode(DEFAULT_SNAPSHOT_URL, 193.5, 186, 10, {
        align: "center",
        fill: "$dim",
        max_width: 340,
      }),
      textNode(MANAGE_HINT, 193.5, 316, 10, { align: "center", fill: "$dim" }),
    ],
  };
}

function refresh(input) {
  const snapshot = parseSnapshot(input?.source);
  if (!snapshot) {
    return {
      status: {
        state: "offline",
        label: "未连接",
        alert: `未连接 ${DEFAULT_SNAPSHOT_URL}`,
      },
      pinned: {
        canvas: buildPinnedCanvas([null]),
      },
      canvas: buildOfflineCanvas(),
      storage: input?.storage || {},
    };
  }

  const routes = normalizeRoutes(snapshot);
  const enabled = routes.filter((r) => r.enabled);
  const onlineCount = enabled.filter((r) => r.score !== null).length;
  const staleCount = enabled.filter((r) => r.rateLimited).length;
  const observedAt = parseObservedAt(snapshot);

  let state = "succeeded";
  let label = "正常";
  if (enabled.length === 0) {
    state = "idle";
    label = "未启用";
  } else if (onlineCount === 0) {
    state = "offline";
    label = "全离线";
  } else if (onlineCount < enabled.length) {
    state = "paused";
    label = `${onlineCount}/${enabled.length} 在线`;
  } else if (staleCount > 0) {
    state = "paused";
    label = "限流保旧";
  }

  const status = { state, label };
  if (observedAt) {
    status.observed_at = observedAt;
  }
  if (staleCount > 0) {
    status.alert = "部分出口触发限流退避，当前保留上次有效读数";
  }

  return {
    status,
    pinned: buildPinned(routes),
    canvas: buildCanvas(routes),
    storage: { last_seen: String(snapshot.updated_at || "") },
  };
}

if (typeof module !== "undefined" && module.exports) {
  module.exports = {
    refresh,
    parseSnapshot,
    normalizeRoutes,
    selectDetailRoutes,
    formatClock,
    scoreColor,
    formatScore,
    buildPinnedCanvas,
    buildPinned,
    buildCanvas,
    buildOfflineCanvas,
    COLOR_GREEN,
    COLOR_YELLOW,
    COLOR_RED,
    COLOR_GRAY,
    PINNED_HEIGHT,
    MAX_PINNED,
    MAX_DETAIL_ROWS,
    MAX_CANVAS_HEIGHT,
    MANAGE_HINT,
  };
}
