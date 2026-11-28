import { createSignal, onCleanup, onMount } from "solid-js";
import { ControlPanel } from "./components/ControlPanel";
import { TelemetryHud } from "./components/TelemetryHud";
import { VideoCanvas } from "./components/VideoCanvas";
import {
  computeAxesFromKeys,
  computeTiltFromKeys,
  isEmergencyStopKey,
  mergeAxes,
  readGamepadAxes,
} from "./lib/controls";
import {
  buildWsUrl,
  type ControlAction,
  type ControlMessage,
  type TelemetryPayload,
} from "./lib/protocol";

export function App() {
  const [telemetry, setTelemetry] = createSignal<TelemetryPayload | null>(null);
  const [telemetryConnected, setTelemetryConnected] = createSignal(false);
  const [controlConnected, setControlConnected] = createSignal(false);

  let controlWs: WebSocket | null = null;

  const sendControl = (msg: ControlMessage) => {
    if (controlWs && controlWs.readyState === WebSocket.OPEN) {
      controlWs.send(JSON.stringify(msg));
    }
  };

  const sendCommand = (action: ControlAction, value?: number) => {
    sendControl({ type: "command", action, value });
  };

  onMount(() => {
    let disposed = false;
    let telemetryWs: WebSocket | null = null;
    const pressedKeys = new Set<string>();
    let lastTilt: 0 | 1 | 2 = 0;

    const connectTelemetry = () => {
      if (disposed) {
        return;
      }
      telemetryWs = new WebSocket(buildWsUrl("/ws/telemetry"));
      telemetryWs.onopen = () => setTelemetryConnected(true);
      telemetryWs.onclose = () => {
        setTelemetryConnected(false);
        if (!disposed) {
          window.setTimeout(connectTelemetry, 500);
        }
      };
      telemetryWs.onmessage = (event) => {
        if (typeof event.data !== "string") {
          return;
        }
        try {
          setTelemetry(JSON.parse(event.data) as TelemetryPayload);
        } catch {
          // Ignore malformed JSON frames.
        }
      };
    };

    const connectControl = () => {
      if (disposed) {
        return;
      }
      controlWs = new WebSocket(buildWsUrl("/ws/control"));
      controlWs.onopen = () => setControlConnected(true);
      controlWs.onclose = () => {
        setControlConnected(false);
        if (!disposed) {
          window.setTimeout(connectControl, 500);
        }
      };
    };

    const onKeyDown = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement | null;
      if (target && (target.tagName === "INPUT" || target.tagName === "TEXTAREA")) {
        return;
      }

      if (isEmergencyStopKey(event)) {
        event.preventDefault();
        pressedKeys.clear();
        sendCommand("estop");
        return;
      }

      if (event.ctrlKey || event.metaKey || event.altKey) {
        return;
      }

      if (
        event.code.startsWith("Arrow") ||
        event.code === "PageUp" ||
        event.code === "PageDown"
      ) {
        event.preventDefault();
      }

      if (!event.repeat) {
        if (event.code === "KeyT") {
          sendCommand("takeoff");
          return;
        }
        if (event.code === "KeyL") {
          sendCommand("land");
          return;
        }
        if (event.code === "Digit1") {
          sendCommand("set_speed_tier", 0);
          return;
        }
        if (event.code === "Digit2") {
          sendCommand("set_speed_tier", 1);
          return;
        }
        if (event.code === "Digit3") {
          sendCommand("set_speed_tier", 2);
          return;
        }
      }

      pressedKeys.add(event.code);
      const tilt = computeTiltFromKeys(pressedKeys);
      if (tilt !== lastTilt) {
        lastTilt = tilt;
        sendCommand("set_tilt", tilt);
      }
    };

    const onKeyUp = (event: KeyboardEvent) => {
      pressedKeys.delete(event.code);
      const tilt = computeTiltFromKeys(pressedKeys);
      if (tilt !== lastTilt) {
        lastTilt = tilt;
        sendCommand("set_tilt", tilt);
      }
    };

    const onBlur = () => {
      pressedKeys.clear();
      if (lastTilt !== 0) {
        lastTilt = 0;
        sendCommand("set_tilt", 0);
      }
      sendControl({ type: "axes", roll: 0, pitch: 0, throttle: 0, yaw: 0 });
    };

    connectTelemetry();
    connectControl();

    window.addEventListener("keydown", onKeyDown);
    window.addEventListener("keyup", onKeyUp);
    window.addEventListener("blur", onBlur);

    // 30 Hz control streaming loop combining keyboard + Gamepad API.
    const controlTimer = window.setInterval(() => {
      const kbAxes = computeAxesFromKeys(pressedKeys);
      const gpList = typeof navigator.getGamepads === "function" ? navigator.getGamepads() : [];
      const gpAxes = readGamepadAxes(Array.from(gpList));
      const merged = mergeAxes(kbAxes, gpAxes);
      sendControl({
        type: "axes",
        roll: merged.roll,
        pitch: merged.pitch,
        throttle: merged.throttle,
        yaw: merged.yaw,
      });
    }, 33);

    onCleanup(() => {
      disposed = true;
      window.clearInterval(controlTimer);
      window.removeEventListener("keydown", onKeyDown);
      window.removeEventListener("keyup", onKeyUp);
      window.removeEventListener("blur", onBlur);
      telemetryWs?.close();
      controlWs?.close();
    });
  });

  return (
    <div class="min-h-screen bg-slate-950 text-slate-100">
      <header class="border-b border-slate-800 bg-slate-900/70 px-6 py-3">
        <div class="mx-auto flex max-w-7xl items-center justify-between">
          <div class="flex items-center gap-3">
            <h1 class="text-base font-bold tracking-tight text-white">
              Surveillance Drone Console
            </h1>
            <span class="rounded bg-slate-800 px-2 py-0.5 text-xs font-mono text-sky-300">
              {telemetry()?.drone_type ?? "sim"}
            </span>
          </div>
          <div class="flex items-center gap-4 text-xs font-mono">
            <span data-testid="control-ws-status" class="text-slate-300">
              CTRL: {controlConnected() ? "ON" : "OFF"}
            </span>
            <span data-testid="telemetry-ws-status" class="text-slate-300">
              TLM: {telemetryConnected() ? "ON" : "OFF"}
            </span>
          </div>
        </div>
      </header>

      <main class="mx-auto grid max-w-7xl grid-cols-1 gap-6 p-6 lg:grid-cols-3">
        <div class="lg:col-span-2">
          <VideoCanvas />
        </div>
        <div class="space-y-4">
          <TelemetryHud telemetry={telemetry()} telemetryConnected={telemetryConnected()} />
          <ControlPanel
            airborne={telemetry()?.airborne ?? false}
            emergencyStopped={telemetry()?.emergency_stopped ?? false}
            speedTier={telemetry()?.speed_tier ?? 1}
            onCommand={sendCommand}
          />
        </div>
      </main>
    </div>
  );
}

export default App;
