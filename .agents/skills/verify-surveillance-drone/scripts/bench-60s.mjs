#!/usr/bin/env node
/**
 * 60-second continuous Phase 1 simulator benchmark (FPS, latency, E-Stop, WS stability).
 * Usage: node bench-60s.mjs --base-url http://127.0.0.1:<PORT> --out docs/evidence/phase-1/sim_latency_fps.json [--duration-s 60]
 */
import fs from "node:fs";
import path from "node:path";
import { createRequire } from "node:module";

const require = createRequire(
  path.resolve(path.dirname(new URL(import.meta.url).pathname), "../../../../web/package.json"),
);
const { chromium } = require("@playwright/test");

function parseArgs(argv) {
  const args = { baseUrl: "http://127.0.0.1:8080", out: "", durationS: 60 };
  for (let i = 2; i < argv.length; i += 1) {
    if (argv[i] === "--base-url") args.baseUrl = argv[++i];
    else if (argv[i] === "--out") args.out = argv[++i];
    else if (argv[i] === "--duration-s") args.durationS = Number(argv[++i]);
  }
  if (!args.out) {
    throw new Error("--out <path> is required");
  }
  return args;
}

function percentile(sorted, p) {
  if (sorted.length === 0) return 0;
  const idx = Math.min(sorted.length - 1, Math.floor((p / 100) * sorted.length));
  return Number(sorted[idx].toFixed(2));
}

async function main() {
  const { baseUrl, out, durationS } = parseArgs(process.argv);
  const chromePath = process.env.CHROME_PATH ?? "/usr/bin/google-chrome";

  const browser = await chromium.launch({
    executablePath: chromePath,
    headless: true,
    args: ["--no-sandbox", "--disable-dev-shm-usage"],
  });

  const context = await browser.newContext({ viewport: { width: 1280, height: 800 } });
  const page = await context.newPage();

  const consoleErrors = [];
  const pageErrors = [];
  let wsDisconnects = 0;

  page.on("console", (msg) => {
    if (msg.type() === "error") consoleErrors.push(msg.text());
  });
  page.on("pageerror", (err) => pageErrors.push(err.message));

  await page.goto(baseUrl, { waitUntil: "domcontentloaded" });
  await page.waitForSelector('[data-testid="video-status"]:has-text("VIDEO LIVE")', {
    timeout: 10_000,
  });
  await page.waitForSelector('[data-testid="control-ws-status"]:has-text("CTRL: ON")', {
    timeout: 10_000,
  });
  await page.waitForSelector('[data-testid="telemetry-ws-status"]:has-text("TLM: ON")', {
    timeout: 10_000,
  });

  // If a prior test left E-Stop latched, reset it through the real UI button first.
  const resetBtn = page.getByRole("button", { name: "Reset E-Stop" });
  if (await resetBtn.isVisible().catch(() => false)) {
    await resetBtn.click();
    await page.waitForSelector('[data-testid="hud-status"]:has-text("IDLE")', { timeout: 5_000 });
  }

  // Take off into continuous simulated flight.
  await page.getByRole("button", { name: "Takeoff" }).click();
  await page.waitForSelector('[data-testid="hud-status"]:has-text("AIRBORNE")', { timeout: 5_000 });

  // Warm up 1 second before sampling.
  await page.waitForTimeout(1000);

  const readFrameId = async () => {
    const txt = (await page.getByTestId("video-frame-id").textContent()) ?? "#0";
    return Number(txt.replace("#", ""));
  };

  const startFrameId = await readFrameId();
  const benchStartMs = Date.now();
  const fpsSamples = [];
  const encodeMsSamples = [];
  const controlLatencySamples = [];

  let prevFrameId = startFrameId;
  let prevSampleTime = Date.now();

  for (let sec = 1; sec <= durationS; sec += 1) {
    // Exercise live keyboard controls every 5 seconds and measure control->telemetry RTT.
    if (sec % 5 === 0) {
      const key = sec % 10 === 0 ? "ArrowUp" : "KeyD";
      const targetTestId = key === "ArrowUp" ? "axis-pitch" : "axis-yaw";
      const t0 = performance.now();
      await page.keyboard.down(key);
      await page.waitForFunction(
        (tid) => {
          const el = document.querySelector(`[data-testid="${tid}"]`);
          return el && Math.abs(Number(el.textContent ?? "0")) > 0.3;
        },
        targetTestId,
        { timeout: 1000 },
      );
      const rtt = performance.now() - t0;
      controlLatencySamples.push(rtt);
      await page.waitForTimeout(120);
      await page.keyboard.up(key);
    }

    const sleepRemaining = Math.max(0, sec * 1000 - (Date.now() - benchStartMs));
    if (sleepRemaining > 0) {
      await page.waitForTimeout(sleepRemaining);
    }

    const now = Date.now();
    const curFrameId = await readFrameId();
    const dtS = (now - prevSampleTime) / 1000;
    const instantFps = dtS > 0 ? (curFrameId - prevFrameId) / dtS : 0;
    fpsSamples.push(Number(instantFps.toFixed(2)));
    prevFrameId = curFrameId;
    prevSampleTime = now;

    // Check WS status badges for any disconnects.
    const vStatus = await page.getByTestId("video-status").textContent();
    const cStatus = await page.getByTestId("control-ws-status").textContent();
    const tStatus = await page.getByTestId("telemetry-ws-status").textContent();
    if (vStatus !== "VIDEO LIVE" || cStatus !== "CTRL: ON" || tStatus !== "TLM: ON") {
      wsDisconnects += 1;
    }

    const resp = await fetch(`${baseUrl}/api/metrics`);
    if (resp.ok) {
      const m = await resp.json();
      encodeMsSamples.push(Number((m.encode_ms ?? 0).toFixed(2)));
    }
  }

  const endFrameId = await readFrameId();
  const totalElapsedS = (Date.now() - benchStartMs) / 1000;
  const avgCanvasFps = Number(((endFrameId - startFrameId) / totalElapsedS).toFixed(2));

  // Measure true browser->WS->Rust->WS->DOM E-Stop latency (without Playwright CDP/rAF polling lag).
  await page.keyboard.down("ArrowUp");
  await page.waitForFunction(
    () => Math.abs(Number(document.querySelector('[data-testid="axis-pitch"]')?.textContent ?? "0")) > 0.3,
    undefined,
    { timeout: 1500 },
  );
  const estopLatencyMs = await page.evaluate(
    () =>
      new Promise((resolve, reject) => {
        const statusEl = document.querySelector('[data-testid="hud-status"]');
        const pitchEl = document.querySelector('[data-testid="axis-pitch"]');
        if (!statusEl || !pitchEl) {
          reject(new Error("missing HUD elements"));
          return;
        }
        const t0 = performance.now();
        const check = () => {
          if (statusEl.textContent === "E-STOP" && pitchEl.textContent === "0.00") {
            obs.disconnect();
            clearTimeout(timer);
            resolve(Number((performance.now() - t0).toFixed(2)));
          }
        };
        const obs = new MutationObserver(check);
        obs.observe(statusEl, { childList: true, characterData: true, subtree: true });
        obs.observe(pitchEl, { childList: true, characterData: true, subtree: true });
        const timer = setTimeout(() => {
          obs.disconnect();
          reject(new Error("timed out waiting for E-Stop DOM update"));
        }, 1000);
        window.dispatchEvent(
          new KeyboardEvent("keydown", { code: "Space", key: " ", bubbles: true, cancelable: true }),
        );
      }),
  );
  await page.keyboard.up("ArrowUp");

  const finalHealth = await (await fetch(`${baseUrl}/health`)).json();

  await browser.close();

  const sortedEncode = [...encodeMsSamples].sort((a, b) => a - b);
  const sortedCtrl = [...controlLatencySamples].sort((a, b) => a - b);

  const summary = {
    timestamp_utc: new Date().toISOString(),
    base_url: baseUrl,
    duration_s: Number(totalElapsedS.toFixed(2)),
    frames_rendered: endFrameId - startFrameId,
    avg_canvas_fps: avgCanvasFps,
    min_1s_fps: Math.min(...fpsSamples),
    max_1s_fps: Math.max(...fpsSamples),
    server_encode_ms_p50: percentile(sortedEncode, 50),
    server_encode_ms_p95: percentile(sortedEncode, 95),
    control_to_hud_ms_p50: percentile(sortedCtrl, 50),
    control_to_hud_ms_p95: percentile(sortedCtrl, 95),
    estop_latency_ms: estopLatencyMs,
    console_error_count: consoleErrors.length,
    page_error_count: pageErrors.length,
    ws_disconnect_count: wsDisconnects,
    final_health: finalHealth,
    thresholds: {
      fps_target: "25-30 FPS",
      latency_target_ms: 60,
      estop_target_ms: 40,
      max_errors: 0,
    },
    passed:
      avgCanvasFps >= 25 &&
      percentile(sortedEncode, 95) < 60 &&
      estopLatencyMs <= 40 &&
      consoleErrors.length === 0 &&
      pageErrors.length === 0 &&
      wsDisconnects === 0,
  };

  fs.mkdirSync(path.dirname(out), { recursive: true });
  fs.writeFileSync(out, `${JSON.stringify(summary, null, 2)}\n`, "utf8");
  console.log(JSON.stringify(summary, null, 2));

  if (!summary.passed) {
    console.error("Phase 1 60s benchmark failed one or more thresholds");
    process.exit(1);
  }
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
