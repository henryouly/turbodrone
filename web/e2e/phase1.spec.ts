import { expect, test } from "@playwright/test";

test("Phase 1 E2E: live video canvas, keyboard flight controls, camera tilt, and Space E-Stop", async ({
  page,
}) => {
  const consoleErrors: string[] = [];
  const pageErrors: string[] = [];

  page.on("console", (msg) => {
    if (msg.type() === "error") {
      consoleErrors.push(msg.text());
    }
  });
  page.on("pageerror", (err) => {
    pageErrors.push(err.message);
  });

  await page.goto("/");

  // 1. Wait for WebSockets and live video frames on <canvas>.
  await expect(page.getByTestId("video-status")).toHaveText("VIDEO LIVE", { timeout: 10_000 });
  await expect(page.getByTestId("control-ws-status")).toHaveText("CTRL: ON");
  await expect(page.getByTestId("telemetry-ws-status")).toHaveText("TLM: ON");

  // Wait until at least frame #10 has rendered so canvas pixels are guaranteed painted.
  await expect
    .poll(
      async () => {
        const text = await page.getByTestId("video-frame-id").textContent();
        return Number((text ?? "#0").replace("#", ""));
      },
      { timeout: 10_000 },
    )
    .toBeGreaterThanOrEqual(10);

  // Confirm <canvas> pixels are genuinely non-blank (non-zero luminance/variance).
  const nonZeroPixels = await page.evaluate(() => {
    const canvas = document.querySelector<HTMLCanvasElement>('[data-testid="video-canvas"]');
    if (!canvas) return 0;
    const ctx = canvas.getContext("2d");
    if (!ctx) return 0;
    const { data } = ctx.getImageData(0, 0, Math.min(canvas.width, 320), Math.min(canvas.height, 180));
    let count = 0;
    for (let i = 0; i < data.length; i += 4) {
      if (data[i] > 10 || data[i + 1] > 10 || data[i + 2] > 10) {
        count += 1;
      }
    }
    return count;
  });
  expect(nonZeroPixels).toBeGreaterThan(1000);

  // 2. Click Takeoff button -> HUD switches to AIRBORNE.
  await page.getByRole("button", { name: "Takeoff" }).click();
  await expect(page.getByTestId("hud-status")).toHaveText("AIRBORNE", { timeout: 5_000 });

  // 3. Drive pitch forward (ArrowUp) and yaw right (KeyD) via keyboard.
  await page.keyboard.down("ArrowUp");
  await page.keyboard.down("KeyD");
  await expect
    .poll(async () => Number((await page.getByTestId("axis-pitch").textContent()) ?? "0"), {
      timeout: 3_000,
    })
    .toBeGreaterThan(0.4);
  await expect
    .poll(async () => Number((await page.getByTestId("axis-yaw").textContent()) ?? "0"), {
      timeout: 3_000,
    })
    .toBeGreaterThan(0.5);
  await page.waitForTimeout(400);
  await page.keyboard.up("ArrowUp");
  await page.keyboard.up("KeyD");

  // 4. Tilt camera up with PageUp -> HUD tilt reflects UP and positive angle.
  await page.keyboard.down("PageUp");
  await expect(page.getByTestId("hud-tilt")).toContainText("UP", { timeout: 3_000 });
  await page.waitForTimeout(250);
  await page.keyboard.up("PageUp");

  // 5. Press Space for E-Stop -> HUD switches to E-STOP and axes drop to 0.00.
  await page.keyboard.press("Space");
  await expect(page.getByTestId("hud-status")).toHaveText("E-STOP", { timeout: 2_000 });
  await expect(page.getByTestId("axis-pitch")).toHaveText("0.00");
  await expect(page.getByTestId("axis-yaw")).toHaveText("0.00");
  await expect(page.getByRole("button", { name: "Reset E-Stop" })).toBeVisible();

  // Pause briefly so the recorded demo video clearly shows the E-Stop state.
  await page.waitForTimeout(400);

  expect(consoleErrors).toEqual([]);
  expect(pageErrors).toEqual([]);
});
