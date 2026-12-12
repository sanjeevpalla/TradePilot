import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Dev server proxies the API so the session cookie stays same-origin (as with Nginx in Docker).
export default defineConfig({
  plugins: [react()],
  // One bundle (~250 KB gzipped) is fine for a single-user app on localhost.
  build: { chunkSizeWarningLimit: 1000 },
  server: {
    port: 5173,
    host: "127.0.0.1",
    proxy: {
      "/api": "http://127.0.0.1:8000",
      "/ws": { target: "ws://127.0.0.1:8000", ws: true },
    },
  },
});
