import { create } from 'zustand';
import api from './api';
import type { Camera, AuthState, RoiZone } from './types';

export interface PlcLogEntry {
  id: string;
  ts: Date;
  msg: string;
  type: string;
}

const MAX_PLC_LOGS = 20;

interface AppStore {
  // Auth
  auth: AuthState;
  login: (username: string, password: string) => Promise<void>;
  logout: () => void;
  loadAuth: () => void;

  // Cameras
  cameras: Camera[];
  loadCameras: () => Promise<void>;
  addCamera: (data: Partial<Camera>) => Promise<void>;
  updateCamera: (id: string, data: Partial<Camera>) => Promise<void>;
  deleteCamera: (id: string) => Promise<void>;
  restartCamera: (id: string) => Promise<void>;
  toggleDetection: (id: string, enabled: boolean) => Promise<void>;

  // ROI
  updateRoi: (id: string, polygon: number[][] | null) => Promise<void>;
  clearRoi: (id: string) => Promise<void>;
  // ROI zones (multi-zone)
  addRoiZone: (cameraId: string, zone: { name: string; polygon: number[][]; threshold: number; roi_id?: string }) => Promise<void>;
  updateRoiZone: (cameraId: string, roiId: string, data: Partial<RoiZone>) => Promise<void>;
  deleteRoiZone: (cameraId: string, roiId: string) => Promise<void>;
  saveAllRoiZones: (cameraId: string, zones: RoiZone[]) => Promise<void>;

  // PLC log — persists across navigation
  plcLogs: PlcLogEntry[];
  addPlcLogs: (entries: PlcLogEntry[]) => void;
  clearPlcLogs: () => void;

  // Refresh gate — set after camera config changes, cleared on page reload
  needsRefresh: boolean;
  clearNeedsRefresh: () => void;

  // Theme
  darkMode: boolean;
  toggleDarkMode: () => void;
}

// Restore auth from sessionStorage so page refreshes (e.g. the Refresh button)
// don't kick the user back to the login page. The session is still cleared when
// the browser window/tab is closed or launcher.py opens a fresh webview window.
const _initToken = sessionStorage.getItem('token');
const _initUser = (() => {
  try { const u = sessionStorage.getItem('user'); return u ? JSON.parse(u) : null; }
  catch { return null; }
})();

export const useStore = create<AppStore>((set, get) => ({
  // Auth
  auth: { token: _initToken, user: _initUser },

  loadAuth: () => {
    // No-op: auth starts fresh on every app launch (sessionStorage not pre-loaded).
  },

  login: async (username, password) => {
    const res = await api.post('/auth/login', { username, password });
    const { token, user } = res.data;
    sessionStorage.setItem('token', token);
    sessionStorage.setItem('user', JSON.stringify(user));
    // Remove any stale localStorage tokens from previous versions
    localStorage.removeItem('token');
    localStorage.removeItem('user');
    set({ auth: { token, user } });
  },

  logout: () => {
    sessionStorage.removeItem('token');
    sessionStorage.removeItem('user');
    localStorage.removeItem('token');
    localStorage.removeItem('user');
    set({ auth: { token: null, user: null } });
  },

  // Cameras
  cameras: [],

  loadCameras: async () => {
    const res = await api.get('/cameras');
    set({ cameras: res.data });
  },

  addCamera: async (data) => {
    await api.post('/cameras', data);
    await get().loadCameras();
    set({ needsRefresh: true });
  },

  updateCamera: async (id, data) => {
    await api.put(`/cameras/${id}`, data);
    await get().loadCameras();
    set({ needsRefresh: true });
  },

  deleteCamera: async (id) => {
    // Optimistically remove from local state immediately so the UI reflects
    // the deletion without waiting for the loadCameras() round-trip.
    set((s) => ({ cameras: s.cameras.filter((c) => c.camera_id !== id) }));
    await api.delete(`/cameras/${id}`);
    await get().loadCameras();
    set({ needsRefresh: true });
  },

  restartCamera: async (id) => {
    await api.post(`/restart/${id}`);
    await get().loadCameras();
  },

  toggleDetection: async (id, enabled) => {
    await api.post(`/detection/toggle/${id}`, { enabled });
    await get().loadCameras();
  },

  // ROI
  updateRoi: async (id, polygon) => {
    await api.put(`/roi/${id}`, { roi_polygon: polygon });
    await get().loadCameras();
  },

  clearRoi: async (id) => {
    await api.delete(`/roi/${id}`);
    await get().loadCameras();
  },

  addRoiZone: async (cameraId, zone) => {
    await api.post(`/roi/${cameraId}/zones`, zone);
    await get().loadCameras();
  },

  updateRoiZone: async (cameraId, roiId, data) => {
    await api.put(`/roi/${cameraId}/zones/${roiId}`, data);
    await get().loadCameras();
  },

  deleteRoiZone: async (cameraId, roiId) => {
    await api.delete(`/roi/${cameraId}/zones/${roiId}`);
    await get().loadCameras();
  },

  saveAllRoiZones: async (cameraId, zones) => {
    await api.put(`/roi/${cameraId}/zones/bulk`, { zones });
    await get().loadCameras();
  },

  // PLC log
  plcLogs: [],
  addPlcLogs: (entries) => {
    if (entries.length === 0) return;
    set((s) => {
      const existingIds = new Set(s.plcLogs.map((log) => log.id));
      const newUnique = entries.filter((entry) => !existingIds.has(entry.id));
      if (newUnique.length === 0) return {};
      return { plcLogs: [...newUnique, ...s.plcLogs].slice(0, MAX_PLC_LOGS) };
    });
  },
  clearPlcLogs: () => {
    set({ plcLogs: [] });
  },

  // Refresh gate
  needsRefresh: false,
  clearNeedsRefresh: () => set({ needsRefresh: false }),

  // Theme
  darkMode: localStorage.getItem('darkMode') === 'true',
  toggleDarkMode: () => {
    const next = !get().darkMode;
    localStorage.setItem('darkMode', String(next));
    set({ darkMode: next });
  },
}));
