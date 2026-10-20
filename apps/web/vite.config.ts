import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// The browser always calls relative /api/v1 URLs. In `npm run dev` they are proxied to the
// running stack's nginx (which forwards to the API); in production nginx serves both.
export default defineConfig({
  plugins: [react()],
  server: {
    host: "127.0.0.1",
    port: 5173,
    proxy: {
      "/api": "http://127.0.0.1:8080",
    },
  },
});
