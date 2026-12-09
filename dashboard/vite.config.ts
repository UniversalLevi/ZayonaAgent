import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

const backend = "http://127.0.0.1:8765";
const proxy = Object.fromEntries(
  ["/health", "/config", "/models", "/conversations", "/tools", "/approvals", "/runs", "/projects", "/memory", "/skills", "/tasks", "/notifications", "/mcp"].map((p) => [p, { target: backend, changeOrigin: false }]),
);

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: { host: "127.0.0.1", port: 5173, proxy },
  build: { outDir: "dist", sourcemap: false },
  test: { environment: "node" },
});
