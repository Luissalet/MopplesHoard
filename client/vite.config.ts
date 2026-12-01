import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// The built UI is served by the Python app from mopple_hoard/static/.
export default defineConfig({
  plugins: [react()],
  build: { outDir: '../mopple_hoard/static', emptyOutDir: true },
  server: { port: 5256, proxy: { '/api': 'http://127.0.0.1:5255' } },
  test: { environment: 'happy-dom', include: ['src/**/*.test.{ts,tsx}'] },
});
