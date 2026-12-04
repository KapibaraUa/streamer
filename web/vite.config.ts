import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// В разработке API отдаёт `uv run streamer --dev` на 127.0.0.1:8765.
// Host запроса не меняется (localhost:5173) — сервер в режиме --dev его разрешает.
const backend = "http://127.0.0.1:8765";

export default defineConfig({
  plugins: [react()],
  server: {
    host: "localhost",
    port: 5173,
    strictPort: true,
    proxy: {
      "/api": { target: backend },
      "/auth": { target: backend },
      "/ws": { target: backend, ws: true },
    },
  },
  build: {
    outDir: "dist",
    emptyOutDir: true,
  },
});
