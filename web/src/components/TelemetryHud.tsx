import { Show } from "solid-js";
import type { TelemetryPayload } from "../lib/protocol";

export interface TelemetryHudProps {
  telemetry: TelemetryPayload | null;
  telemetryConnected: boolean;
}

const TILT_LABELS: Record<0 | 1 | 2, string> = {
  0: "NEUTRAL",
  1: "DOWN",
  2: "UP",
};

const SPEED_LABELS: Record<0 | 1 | 2, string> = {
  0: "LOW (55%)",
  1: "MED (75%)",
  2: "HIGH (100%)",
};

function AxisBar(props: { label: string; value: number; testId: string }) {
  const pct = () => Math.min(100, Math.abs(props.value) * 50);
  const left = () => (props.value >= 0 ? 50 : 50 - pct());
  return (
    <div class="space-y-1">
      <div class="flex justify-between text-xs font-mono text-slate-300">
        <span>{props.label}</span>
        <span data-testid={props.testId}>{props.value.toFixed(2)}</span>
      </div>
      <div class="relative h-2 overflow-hidden rounded bg-slate-800">
        <div class="absolute inset-y-0 left-1/2 w-px bg-slate-600" />
        <div
          class="absolute inset-y-0 rounded bg-sky-400 transition-[left,width] duration-75"
          style={{ left: `${left()}%`, width: `${pct()}%` }}
        />
      </div>
    </div>
  );
}

export function TelemetryHud(props: TelemetryHudProps) {
  return (
    <section
      aria-label="Telemetry HUD"
      class="space-y-4 rounded-xl border border-slate-800 bg-slate-900/80 p-4"
    >
      <div class="flex items-center justify-between">
        <h2 class="text-sm font-semibold tracking-wide text-slate-200 uppercase">Telemetry HUD</h2>
        <span
          data-testid="hud-status"
          class={`rounded-full px-2.5 py-0.5 text-xs font-semibold ${
            !props.telemetryConnected
              ? "bg-slate-800 text-slate-400"
              : props.telemetry?.emergency_stopped
                ? "bg-rose-500/20 text-rose-300 ring-1 ring-rose-500/50"
                : props.telemetry?.airborne
                  ? "bg-emerald-500/20 text-emerald-300 ring-1 ring-emerald-500/50"
                  : "bg-slate-800 text-slate-300"
          }`}
        >
          {!props.telemetryConnected
            ? "OFFLINE"
            : props.telemetry?.emergency_stopped
              ? "E-STOP"
              : props.telemetry?.airborne
                ? "AIRBORNE"
                : "IDLE"}
        </span>
      </div>

      <Show
        when={props.telemetry}
        fallback={<p class="text-xs text-slate-400">Waiting for /ws/telemetry…</p>}
      >
        {(t) => (
          <>
            <div data-testid="hud-pose" class="grid grid-cols-2 gap-2 text-xs font-mono">
              <div class="rounded-lg bg-slate-950/70 p-2">
                <div class="text-slate-400">X / Y (m)</div>
                <div class="text-slate-100">
                  {t().pose.x.toFixed(2)} / {t().pose.y.toFixed(2)}
                </div>
              </div>
              <div class="rounded-lg bg-slate-950/70 p-2">
                <div class="text-slate-400">ALT / YAW</div>
                <div data-testid="hud-alt-yaw" class="text-slate-100">
                  {t().pose.z.toFixed(2)}m · {t().pose.yaw_deg.toFixed(1)}°
                </div>
              </div>
              <div class="rounded-lg bg-slate-950/70 p-2">
                <div class="text-slate-400">CAMERA TILT</div>
                <div data-testid="hud-tilt" class="text-slate-100">
                  {TILT_LABELS[t().camera_tilt]} ({t().camera_tilt_deg.toFixed(1)}°)
                </div>
              </div>
              <div class="rounded-lg bg-slate-950/70 p-2">
                <div class="text-slate-400">SPEED / TIMER</div>
                <div class="text-slate-100">
                  {SPEED_LABELS[t().speed_tier]} · {(t().flight_timer_s ?? 0).toFixed(0)}s
                </div>
              </div>
            </div>

            <Show when={(t().warnings?.length ?? 0) > 0}>
              <div
                data-testid="hud-warnings"
                class="flex flex-wrap gap-1.5 rounded-lg border border-amber-500/40 bg-amber-500/10 p-2"
              >
                {t().warnings?.map((w) => (
                  <span class="rounded bg-amber-500/20 px-1.5 py-0.5 text-[11px] font-mono text-amber-200 uppercase">
                    {w.replaceAll("_", " ")}
                  </span>
                ))}
              </div>
            </Show>

            <div data-testid="hud-axes" class="space-y-2">
              <AxisBar label="THROTTLE (W/S)" value={t().axes.throttle} testId="axis-throttle" />
              <AxisBar label="YAW (A/D)" value={t().axes.yaw} testId="axis-yaw" />
              <AxisBar label="PITCH (↑/↓)" value={t().axes.pitch} testId="axis-pitch" />
              <AxisBar label="ROLL (←/→)" value={t().axes.roll} testId="axis-roll" />
            </div>
          </>
        )}
      </Show>
    </section>
  );
}
