import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import { fileURLToPath, URL } from 'url';
import fs from 'fs';
import path from 'path';
var readBackendEnv = function () {
    var configDir = fileURLToPath(new URL('.', import.meta.url));
    var envPath = path.resolve(configDir, '../backend/.env');
    if (!fs.existsSync(envPath))
        return {};
    return Object.fromEntries(fs.readFileSync(envPath, 'utf-8')
        .split(/\r?\n/)
        .map(function (line) { return line.trim(); })
        .filter(function (line) { return line && !line.startsWith('#') && line.includes('='); })
        .map(function (line) {
        var _a = line.split('='), key = _a[0], rest = _a.slice(1);
        return [key.trim(), rest.join('=').trim().replace(/^['"]|['"]$/g, '')];
    }));
};
var backendEnv = readBackendEnv();
var backendPort = process.env.HUMAN_DETECTION_PORT || backendEnv.HUMAN_DETECTION_PORT;
if (!backendPort) {
    throw new Error('HUMAN_DETECTION_PORT must be set in the environment or backend/.env');
}
var backendTarget = "http://localhost:".concat(backendPort);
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
                configure: function (proxy) {
                    proxy.on('proxyReq', function (proxyReq) {
                        proxyReq.setHeader('Connection', 'keep-alive');
                    });
                    proxy.on('proxyRes', function (proxyRes) {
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
