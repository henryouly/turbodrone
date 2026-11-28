import { defineConfig } from "vite";
import solidPlugin from "vite-plugin-solid";
import tailwindcss from "@tailwindcss/vite";

const apiTarget = process.env.VITE_API_TARGET ?? "http://127.0.0.1:8080";

export default defineConfig({
  plugins: [solidPlugin(), tailwindcss()],
  server: {
    port: Number(process.env.VITE_PORT ?? 5173),
    proxy: {
      "/health": apiTarget,
      "/api": apiTarget,
      "/ws": {
        target: apiTarget,
        ws: true,
      },
    },
  },
  build: {
    target: "es2022",
  },
});
