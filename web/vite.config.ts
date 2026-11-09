import { defineConfig } from "vite";
import { svelte } from "@sveltejs/vite-plugin-svelte";

const SERVER = `http://127.0.0.1:${process.env.CUTROOM_PORT ?? "8765"}`;

export default defineConfig({
  plugins: [svelte()],
  server: {
    port: 5173,
    strictPort: true,
    // During `npm run dev`, API calls and the WebSocket go to the running Python server.
    proxy: {
      "/api": { target: SERVER, changeOrigin: true, ws: true },
    },
  },
  build: {
    outDir: "dist",
    emptyOutDir: true,
  },
});
