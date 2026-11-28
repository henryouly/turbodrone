import { createSignal, onCleanup, onMount } from "solid-js";
import { buildWsUrl, parseBinaryVideoFrame } from "../lib/protocol";

export interface VideoCanvasProps {
  onFrameRendered?: (frameId: bigint, fps: number) => void;
  onConnectionChange?: (connected: boolean) => void;
}

export function VideoCanvas(props: VideoCanvasProps) {
  let canvasRef: HTMLCanvasElement | undefined;
  const [frameId, setFrameId] = createSignal<bigint>(0n);
  const [clientFps, setClientFps] = createSignal<number>(0);
  const [connected, setConnected] = createSignal<boolean>(false);

  onMount(() => {
    let ws: WebSocket | null = null;
    let disposed = false;
    let painting = false;
    let pendingFrame: { frameId: bigint; jpegBlob: Blob } | null = null;
    let windowStart = performance.now();
    let windowFrames = 0;

    const paintNext = async () => {
      if (painting || disposed || !pendingFrame) {
        return;
      }
      painting = true;
      const current = pendingFrame;
      pendingFrame = null;

      try {
        const bitmap = await createImageBitmap(current.jpegBlob);
        if (!disposed && canvasRef) {
          if (canvasRef.width !== bitmap.width || canvasRef.height !== bitmap.height) {
            canvasRef.width = bitmap.width;
            canvasRef.height = bitmap.height;
          }
          const ctx = canvasRef.getContext("2d");
          if (ctx) {
            ctx.drawImage(bitmap, 0, 0);
          }
          setFrameId(current.frameId);
          windowFrames += 1;
          const elapsed = (performance.now() - windowStart) / 1000;
          if (elapsed >= 0.5) {
            const fps = windowFrames / elapsed;
            setClientFps(fps);
            props.onFrameRendered?.(current.frameId, fps);
            windowStart = performance.now();
            windowFrames = 0;
          } else {
            props.onFrameRendered?.(current.frameId, clientFps());
          }
        }
        bitmap.close();
      } catch {
        // Ignore transient decode failures during shutdown/reconnect.
      } finally {
        painting = false;
        if (pendingFrame && !disposed) {
          void paintNext();
        }
      }
    };

    const connect = () => {
      if (disposed) {
        return;
      }
      ws = new WebSocket(buildWsUrl("/ws/video"));
      ws.binaryType = "arraybuffer";

      ws.onopen = () => {
        setConnected(true);
        props.onConnectionChange?.(true);
      };

      ws.onclose = () => {
        setConnected(false);
        props.onConnectionChange?.(false);
        if (!disposed) {
          window.setTimeout(connect, 500);
        }
      };

      ws.onmessage = (event) => {
        if (!(event.data instanceof ArrayBuffer)) {
          return;
        }
        const parsed = parseBinaryVideoFrame(event.data);
        if (!parsed) {
          return;
        }
        // Keep only the latest unrendered frame so the canvas never builds lag.
        pendingFrame = parsed;
        void paintNext();
      };
    };

    connect();

    onCleanup(() => {
      disposed = true;
      ws?.close();
    });
  });

  return (
    <div class="relative overflow-hidden rounded-xl border border-slate-800 bg-black shadow-lg">
      <canvas
        ref={canvasRef}
        data-testid="video-canvas"
        width={1280}
        height={720}
        class="block aspect-video w-full bg-slate-950 object-contain"
      />
      <div class="pointer-events-none absolute top-3 left-3 flex items-center gap-2 rounded-md bg-slate-950/80 px-2.5 py-1 text-xs font-mono text-slate-200 backdrop-blur">
        <span
          class={`h-2 w-2 rounded-full ${connected() ? "bg-emerald-400" : "bg-amber-400"}`}
        />
        <span data-testid="video-status">{connected() ? "VIDEO LIVE" : "CONNECTING"}</span>
        <span class="text-slate-400">|</span>
        <span data-testid="video-frame-id">#{frameId().toString()}</span>
        <span class="text-slate-400">|</span>
        <span data-testid="video-client-fps">{clientFps().toFixed(1)} FPS</span>
      </div>
    </div>
  );
}
