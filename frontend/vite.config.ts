import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import { fileURLToPath, URL } from 'url';
import fs from 'fs';
import path from 'path';

const readBackendEnv = () => {
  const configDir = fileURLToPath(new URL('.', import.meta.url));
  const envPath = path.resolve(configDir, '../backend/.env');
  if (!fs.existsSync(envPath)) return {};
  return Object.fromEntries(
    fs.readFileSync(envPath, 'utf-8')
      .split(/\r?\n/)
      .map((line) => line.trim())
      .filter((line) => line && !line.startsWith('#') && line.includes('='))
      .map((line) => {
        const [key, ...rest] = line.split('=');
        return [key.trim(), rest.join('=').trim().replace(/^['"]|['"]$/g, '')];
      })
  );
};

const backendEnv = readBackendEnv() as Record<string, string | undefined>;
const backendPort = process.env.HUMAN_DETECTION_PORT || backendEnv.HUMAN_DETECTION_PORT;
if (!backendPort) {
  throw new Error('HUMAN_DETECTION_PORT must be set in the environment or backend/.env');
}
const backendTarget = `http://localhost:${backendPort}`;

export default defineConfig({
  plugins: [react()],
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
    },
  },
  server: {
    port: 3000,
    host: '0.0.0.0',
    proxy: {
      '/api/stream': {
        target: backendTarget,
        changeOrigin: true,
        selfHandleResponse: false,
        configure: (proxy) => {
          proxy.on('proxyReq', (proxyReq) => {
            proxyReq.setHeader('Connection', 'keep-alive');
          });
          proxy.on('proxyRes', (proxyRes) => {
            // Disable buffering for MJPEG streams
            proxyRes.headers['x-accel-buffering'] = 'no';
            delete proxyRes.headers['content-length'];
          });
        },
      },
      '/api': {
        target: backendTarget,
        changeOrigin: true,
      },
      '/runtime-config.js': {
        target: backendTarget,
        changeOrigin: true,
      },
    },
  },
});
