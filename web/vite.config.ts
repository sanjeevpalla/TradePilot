import { defineConfig, loadEnv } from "vite";
import react from "@vitejs/plugin-react";

// Dev server proxies the API so the session cookie stays same-origin (as with Nginx in Docker).
// TP_API_TARGET points the dev proxy at another API (default: the local one on port 8000).
const target = loadEnv("development", ".", "TP_").TP_API_TARGET || "http://127.0.0.1:8000";

export default defineConfig({
  plugins: [react()],
  // One bundle (~250 KB gzipped) is fine for a single-user app on localhost.
  build: { chunkSizeWarningLimit: 1000 },
  server: {
    port: 5173,
    host: "127.0.0.1",
    proxy: {
      "/api": target,
      "/ws": { target: target.replace(/^http/, "ws"), ws: true },
    },
  },
});
