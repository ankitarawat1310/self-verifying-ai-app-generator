import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// In dev and preview, /api goes to the backend. In Docker, nginx does the same job.
const backend = process.env.BACKEND_URL ?? "http://localhost:8000";

export default defineConfig({
  plugins: [react()],
  server: { proxy: { "/api": backend } },
  preview: { proxy: { "/api": backend } },
});
