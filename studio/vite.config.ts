import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
// Trace Studio is served by `trace serve` from host/trace_qnx/server/static.
// In development, Vite runs on :5173 and proxies the HTTP API to a local `trace serve` on :8787.
// Relative to the Vite root (this directory); kept free of Node typings so `tsc` needs no @types/node.
const outDir = '../host/trace_qnx/server/static';

export default defineConfig({
  plugins: [react()],
  base: '/',
  build: {
    outDir,
    emptyOutDir: true,
    sourcemap: false,
    chunkSizeWarningLimit: 900,
  },
  server: {
    port: 5173,
    proxy: {
      '/api': { target: 'http://127.0.0.1:8787', changeOrigin: false },
    },
  },
  preview: {
    port: 4173,
    proxy: {
      '/api': { target: 'http://127.0.0.1:8787', changeOrigin: false },
    },
  },
});
