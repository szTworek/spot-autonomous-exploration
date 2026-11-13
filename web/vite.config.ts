import react from '@vitejs/plugin-react';
import { defineConfig } from 'vite';

// Tryb aplikacji = tryb Vite: `npm run mock` (--mode mock) albo `npm run prod` (--mode prod).
// W prod przeglądarka mówi tylko z tym serwerem; /api/* jest przekazywane do backendu FastAPI,
// więc telefon w tej samej sieci otwiera po prostu http://<ip-laptopa>:5173.
// Adres backendu: zmienna środowiskowa BACKEND_URL (domyślnie http://localhost:8000).
const backend = process.env.BACKEND_URL ?? 'http://localhost:8000';

const proxy = {
  '/api': {
    target: backend,
    changeOrigin: true,
    ws: true,
    rewrite: (path: string) => path.replace(/^\/api/, ''),
  },
};

export default defineConfig({
  plugins: [react()],
  server: { port: 5173, proxy },
  preview: { port: 5173, proxy },
});
