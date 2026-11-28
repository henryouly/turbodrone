import { Button } from "@kobalte/core/button";
import { ArrowDown, ArrowUp, OctagonAlert, PlaneLanding, PlaneTakeoff, RotateCcw } from "lucide-solid";
import type { ControlAction } from "../lib/protocol";

export interface ControlPanelProps {
  airborne: boolean;
  emergencyStopped: boolean;
  speedTier: 0 | 1 | 2;
  onCommand: (action: ControlAction, value?: number) => void;
}

export function ControlPanel(props: ControlPanelProps) {
  let activeTilt: 1 | 2 | null = null;

  const startTilt = (dir: 1 | 2) => {
    activeTilt = dir;
    props.onCommand("set_tilt", dir);
  };

  const stopTilt = (dir: 1 | 2) => {
    if (activeTilt === dir) {
      activeTilt = null;
      props.onCommand("set_tilt", 0);
    }
  };

  return (
    <section
      aria-label="Flight Controls"
      class="space-y-4 rounded-xl border border-slate-800 bg-slate-900/80 p-4"
    >
      <div class="flex items-center justify-between">
        <h2 class="text-sm font-semibold tracking-wide text-slate-200 uppercase">
          Flight Controls
        </h2>
        <span class="text-xs text-slate-400">WASD · Arrows · PgUp/PgDn · Space</span>
      </div>

      <div class="grid grid-cols-2 gap-2">
        <Button
          onClick={() => props.onCommand("takeoff")}
          disabled={props.airborne || props.emergencyStopped}
          class="flex items-center justify-center gap-2 rounded-lg bg-emerald-600 px-3 py-2 text-sm font-semibold text-white hover:bg-emerald-500 disabled:opacity-40"
        >
          <PlaneTakeoff class="h-4 w-4" />
          Takeoff
        </Button>

        <Button
          onClick={() => props.onCommand("land")}
          disabled={!props.airborne}
          class="flex items-center justify-center gap-2 rounded-lg bg-sky-600 px-3 py-2 text-sm font-semibold text-white hover:bg-sky-500 disabled:opacity-40"
        >
          <PlaneLanding class="h-4 w-4" />
          Land
        </Button>

        <Button
          onMouseDown={() => startTilt(2)}
          onMouseUp={() => stopTilt(2)}
          onMouseLeave={() => stopTilt(2)}
          class="flex items-center justify-center gap-2 rounded-lg bg-slate-800 px-3 py-2 text-sm font-medium text-slate-100 hover:bg-slate-700"
        >
          <ArrowUp class="h-4 w-4" />
          Tilt Up
        </Button>

        <Button
          onMouseDown={() => startTilt(1)}
          onMouseUp={() => stopTilt(1)}
          onMouseLeave={() => stopTilt(1)}
          class="flex items-center justify-center gap-2 rounded-lg bg-slate-800 px-3 py-2 text-sm font-medium text-slate-100 hover:bg-slate-700"
        >
          <ArrowDown class="h-4 w-4" />
          Tilt Down
        </Button>
      </div>

      <div class="space-y-1.5">
        <div class="text-xs font-medium text-slate-400">Speed Tier</div>
        <div class="grid grid-cols-3 gap-2">
          {([0, 1, 2] as const).map((tier) => (
            <Button
              onClick={() => props.onCommand("set_speed_tier", tier)}
              class={`rounded-lg px-2 py-1.5 text-xs font-semibold ${
                props.speedTier === tier
                  ? "bg-sky-500 text-slate-950"
                  : "bg-slate-800 text-slate-300 hover:bg-slate-700"
              }`}
            >
              {tier === 0 ? "Low" : tier === 1 ? "Medium" : "High"}
            </Button>
          ))}
        </div>
      </div>

      <div class="grid grid-cols-1 gap-2 pt-1">
        <Button
          onClick={() => props.onCommand("estop")}
          class="flex items-center justify-center gap-2 rounded-lg bg-rose-600 px-4 py-2.5 text-sm font-bold tracking-wide text-white hover:bg-rose-500"
        >
          <OctagonAlert class="h-4 w-4" />
          E-STOP (Space)
        </Button>

        {props.emergencyStopped && (
          <Button
            onClick={() => props.onCommand("reset_estop")}
            class="flex items-center justify-center gap-2 rounded-lg border border-amber-500/60 bg-amber-500/15 px-4 py-2 text-sm font-semibold text-amber-200 hover:bg-amber-500/25"
          >
            <RotateCcw class="h-4 w-4" />
            Reset E-Stop
          </Button>
        )}
      </div>
    </section>
  );
}
