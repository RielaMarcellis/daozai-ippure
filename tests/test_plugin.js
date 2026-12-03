const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { performance } = require("node:perf_hooks");

const plugin = require("../plugin/main.js");
const mijiaPlugin = require("../../plugin/main.js");
const manifest = JSON.parse(
  fs.readFileSync(path.join(__dirname, "../plugin/plugin.json"), "utf8"),
);

function makeRoute(idx, overrides = {}) {
  return Object.assign(
    {
      id: `target-${idx}`,
      label: `节点${idx}`,
      enabled: true,
      pin_to_island: true,
      order: idx,
      status: "ok",
      reachable: true,
      rate_limited: false,
      stale: false,
      fraud_score: 10,
      tier: "green",
      ip: "192.*.*.4",
      location: "JP · Tokyo",
      asn: "AS2516",
      as_org: "KDDI CORPORATION",
      is_residential: true,
      is_broadcast: false,
      updated_at: "2026-11-30T03:00:00Z",
      updated_at_local: "12:34",
      observed_at: 1795921200,
      latency_ms: 42,
      error: null,
    },
    overrides,
  );
}

function assertCommonSdkRules(out) {
  // pinned MUST only contain canvas (NEVER text + canvas together)
  assert.equal(out.pinned.text, undefined, "pinned must not include text alongside canvas");
  assert.ok(out.pinned.canvas, "pinned.canvas is required");
  assert.equal(out.pinned.canvas.height, 22);
  assert.equal(out.pinned.canvas.fit_width, true);
  assert.equal(typeof out.pinned.canvas.width, "number");
  assert.ok(out.pinned.canvas.width > 0);

  // expanded status.canvas MUST NOT have fit_width and MUST have height <= 360
  assert.equal(out.canvas.fit_width, undefined, "expanded canvas must not include fit_width");
  assert.ok(out.canvas.height <= 360, `canvas height ${out.canvas.height} > 360`);
  assert.equal(out.status.actions, undefined, "must not include manual refresh actions");

  const texts = out.canvas.nodes.filter((n) => n.text).map((n) => n.text).join("\n");
  assert.ok(texts.includes("管理: 127.0.0.1:18766"), "footer manage hint missing");

  const bytes = Buffer.byteLength(JSON.stringify(out), "utf8");
  assert.ok(bytes < 64 * 1024, `serialized size ${bytes} >= 64 KiB`);
}

function runTests() {
  let passed = 0;
  function test(name, fn) {
    fn();
    passed += 1;
    console.log(`PASS ${name}`);
  }

  test("manifest keeps Daozai SDK v1 constraints (icon=cloud, refreshSeconds=60)", () => {
    assert.equal(manifest.id, "yuki.ippure");
    assert.equal(manifest.refreshSeconds, 60);
    assert.equal(manifest.statusLayout.style.icon, "cloud");
    const compTypes = manifest.statusLayout.components.map((c) => c.type);
    assert.ok(!compTypes.includes("actions"));
  });

  test("0 enabled routes: pinned shows -- and canvas shows empty state", () => {
    const snap = { version: 2, updated_at_local: "14:20", routes: [] };
    const out = plugin.refresh({ source: { status: "ready", text: JSON.stringify(snap) } });
    assertCommonSdkRules(out);
    assert.equal(out.status.state, "idle");
    assert.deepEqual(
      out.pinned.canvas.nodes.map((n) => n.text),
      ["--"],
    );
    assert.equal(out.pinned.canvas.nodes[0].fill, "#9CA3AF");
  });

  test("1 enabled route: large card + updated_at_local bypasses UTC+0", () => {
    const snap = {
      version: 2,
      updated_at: "2026-11-30T03:00:00Z",
      updated_at_local: "21:45",
      routes: [makeRoute(0, { label: "灯塔", fraud_score: 8, updated_at_local: "21:45" })],
    };
    const out = plugin.refresh({ source: { status: "ready", text: JSON.stringify(snap) } });
    assertCommonSdkRules(out);
    assert.deepEqual(out.pinned.canvas.nodes.map((n) => n.text), ["8"]);
    const texts = out.canvas.nodes.filter((n) => n.text).map((n) => n.text).join("\n");
    assert.ok(texts.includes("更新 21:45"), "must render updated_at_local directly");
  });

  test("3 enabled routes: large cards + exact color mapping + performance < 30ms", () => {
    const snap = {
      version: 2,
      updated_at_local: "13:05",
      routes: [
        makeRoute(0, { id: "lighthouse", label: "灯塔", fraud_score: 8 }),
        makeRoute(1, { id: "clash", label: "Clash", fraud_score: 45, is_residential: false, is_broadcast: true }),
        makeRoute(2, { id: "direct", label: "本机", fraud_score: 78 }),
      ],
    };
    const t0 = performance.now();
    const out = plugin.refresh({ source: { status: "ready", text: JSON.stringify(snap) } });
    const elapsed = performance.now() - t0;
    assert.ok(elapsed < 30, `refresh took ${elapsed}ms`);
    assertCommonSdkRules(out);
    assert.deepEqual(out.pinned.canvas.nodes.map((n) => n.text), ["8", "·", "45", "·", "78"]);
    assert.equal(out.pinned.canvas.nodes[0].fill, "#34D399");
    assert.equal(out.pinned.canvas.nodes[2].fill, "#FBBF24");
    assert.equal(out.pinned.canvas.nodes[4].fill, "#F87171");
  });

  test("5 enabled routes: switches to compact 2-line layout <= 360px", () => {
    const routes = [0, 1, 2, 3, 4].map((i) => makeRoute(i, { fraud_score: i * 15 }));
    const out = plugin.refresh({
      source: { status: "ready", text: JSON.stringify({ version: 2, routes }) },
    });
    assertCommonSdkRules(out);
    const pinnedNums = out.pinned.canvas.nodes.filter((n) => n.text !== "·");
    assert.equal(pinnedNums.length, 5);
    // Compact rows have height 50 rects
    const rowRects = out.canvas.nodes.filter((n) => n.rect && n.rect[3] === 50);
    assert.equal(rowRects.length, 5);
  });

  test("8 enabled routes: pinned capped at 5, detail shows top 6 prioritizing pinned", () => {
    const routes = [
      makeRoute(0, { label: "未上岛A", pin_to_island: false, fraud_score: 11 }),
      makeRoute(1, { label: "上岛1", pin_to_island: true, fraud_score: 1 }),
      makeRoute(2, { label: "上岛2", pin_to_island: true, fraud_score: 2 }),
      makeRoute(3, { label: "未上岛B", pin_to_island: false, fraud_score: 12 }),
      makeRoute(4, { label: "上岛3", pin_to_island: true, fraud_score: 3 }),
      makeRoute(5, { label: "上岛4", pin_to_island: true, fraud_score: 4 }),
      makeRoute(6, { label: "上岛5", pin_to_island: true, fraud_score: 5 }),
      makeRoute(7, { label: "上岛6", pin_to_island: true, fraud_score: 6 }),
    ];
    const out = plugin.refresh({
      source: { status: "ready", text: JSON.stringify({ version: 2, routes }) },
    });
    assertCommonSdkRules(out);
    // Pinned strictly capped at 5
    const pinnedNums = out.pinned.canvas.nodes.filter((n) => n.text !== "·").map((n) => n.text);
    assert.deepEqual(pinnedNums, ["1", "2", "3", "4", "5"]);
    // Detail strictly capped at 6 compact rows, prioritizing pin_to_island=true
    const rowRects = out.canvas.nodes.filter((n) => n.rect && n.rect[3] === 50);
    assert.equal(rowRects.length, 6);
    const texts = out.canvas.nodes.filter((n) => n.text).map((n) => n.text).join("\n");
    assert.ok(texts.includes("上岛6"));
    assert.ok(!texts.includes("未上岛A"));
  });

  test("daemon offline renders offline canvas with snapshot URL", () => {
    const out = plugin.refresh({ source: { status: "error", text: "" } });
    assertCommonSdkRules(out);
    assert.equal(out.status.state, "offline");
    const texts = out.canvas.nodes.filter((n) => n.text).map((n) => n.text).join("\n");
    assert.ok(texts.includes("http://127.0.0.1:18766/api/daozai/snapshot"));
  });

  test("mijia plugin/main.js consumes updated_at_local directly", () => {
    const mijiaSnap = {
      ok: true,
      observed_at: 1795921200,
      updated_at: "2026-11-30T03:00:00Z",
      updated_at_local: "19:58",
      pinned: { text: "24°C · 50%" },
      header: { climate: { temp: "24°C", hum: "50%" }, status: { on_count: 1 } },
      tiles: [],
    };
    assert.equal(mijiaPlugin.formatClock(mijiaSnap), "19:58");
    const out = mijiaPlugin.refresh({
      source: { status: "ready", text: JSON.stringify(mijiaSnap) },
    });
    const texts = out.canvas.nodes.filter((n) => n.text).map((n) => n.text).join("\n");
    assert.ok(texts.includes("更新 19:58"), "mijia footer must render updated_at_local");
  });

  console.log(`\nAll ${passed} QuickJS plugin tests passed!`);
}

runTests();
