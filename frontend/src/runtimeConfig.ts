type RuntimeConfig = {
  apiBaseUrl?: string;
  backendPort?: number;
  streamPort?: number;
  streamBaseUrl?: string;
};

declare global {
  interface Window {
    __HUMAN_DETECTION_CONFIG__?: RuntimeConfig;
  }
}

const trimTrailingSlash = (value: string) => value.replace(/\/+$/, '');
const trimLeadingSlash = (value: string) => value.replace(/^\/+/, '');

const fromViteEnv = (key: string): string | undefined => {
  const env = import.meta.env as Record<string, string | undefined>;
  const value = env[key]?.trim();
  return value || undefined;
};

export const getApiBaseUrl = () => {
  const configured = window.__HUMAN_DETECTION_CONFIG__?.apiBaseUrl
    || fromViteEnv('VITE_HUMAN_DETECTION_API_BASE_URL')
    || '/api';
  return trimTrailingSlash(configured);
};

export const getStreamBaseUrl = () => {
  const configured = window.__HUMAN_DETECTION_CONFIG__?.streamBaseUrl
    || fromViteEnv('VITE_HUMAN_DETECTION_STREAM_BASE_URL');
  if (configured) return trimTrailingSlash(configured);

  const streamPort = window.__HUMAN_DETECTION_CONFIG__?.streamPort
    ?? Number(fromViteEnv('VITE_HUMAN_DETECTION_STREAM_PORT'));
  if (Number.isFinite(streamPort) && streamPort > 0) {
    return `${window.location.protocol}//${window.location.hostname}:${streamPort}`;
  }

  return window.location.origin;
};

export const apiUrl = (path: string) => `${getApiBaseUrl()}/${trimLeadingSlash(path)}`;
export const streamUrl = (path: string) => `${getStreamBaseUrl()}/${trimLeadingSlash(path)}`;
