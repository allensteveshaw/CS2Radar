import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// 生产由 FastAPI (127.0.0.1:8765) 托管 dist 与 /api；开发代理仅指向本地后端。
export default defineConfig({
  plugins: [react()],
  server: {
    host: '127.0.0.1',
    port: 5173,
    strictPort: true,
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8765',
        changeOrigin: false,
      },
    },
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    chunkSizeWarningLimit: 1200,
    sourcemap: false,
  },
});
