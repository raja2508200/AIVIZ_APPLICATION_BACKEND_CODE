import { useEffect, useRef, useState, useCallback } from 'react';
import { useTheme } from '@mui/material/styles';
import { keyframes } from '@mui/system';
import {
  Box, Grid, Card, Typography, IconButton,
  Tooltip, Chip, Fade, Dialog, Slide, Button,
  Select, MenuItem, FormControl, CircularProgress,
  DialogTitle, DialogContent, DialogActions,
} from '@mui/material';
import {
  RestartAlt, Fullscreen, CloseFullscreen, Close,
  Edit, Circle, Person,
  ChevronLeft, ChevronRight,
} from '@mui/icons-material';
import { useStore } from '../store';
import type { PlcLogEntry } from '../store';
import type { Camera } from '../types';
import api from '../api';
import { apiUrl, streamUrl } from '../runtimeConfig';
import RoiEditor from '../components/RoiEditor';

// MJPEG streams can run on a separate port so they don't exhaust the browser's
// 6-connection-per-host limit and starve REST API calls.

// ── Keyframe animations ───────────────────────────────────────────────────────
const pulseRed = keyframes`
  0%   { box-shadow: 0 0 0 0 rgba(220,38,38,0.7); }
  70%  { box-shadow: 0 0 0 7px rgba(220,38,38,0); }
  100% { box-shadow: 0 0 0 0 rgba(220,38,38,0); }
`;
const pulseGreen = keyframes`
  0%   { box-shadow: 0 0 0 0 rgba(22,163,74,0.7); }
  70%  { box-shadow: 0 0 0 7px rgba(22,163,74,0); }
  100% { box-shadow: 0 0 0 0 rgba(22,163,74,0); }
`;

// ── MJPEG frame parser ────────────────────────────────────────────────────────
// Scans the raw byte stream for JPEG SOI (FF D8) / EOI (FF D9) markers.
// Works on partial/fragmented reads just like the SharedWorker version.
class MjpegParser {
  private buf = new Uint8Array(0);
  push(chunk: Uint8Array): Uint8Array[] {
    const next = new Uint8Array(this.buf.length + chunk.length);
    next.set(this.buf, 0);
    next.set(chunk, this.buf.length);
    this.buf = next;
    const frames: Uint8Array[] = [];
    let offset = 0;
    while (offset < this.buf.length - 1) {
      const soi = this.find(0xFF, 0xD8, offset);
      if (soi === -1) { offset = this.buf.length - 1; break; }
      const eoi = this.find(0xFF, 0xD9, soi + 2);
      if (eoi === -1) { offset = soi; break; }
      frames.push(this.buf.slice(soi, eoi + 2));
      offset = eoi + 2;
    }
    this.buf = this.buf.slice(offset);
    return frames;
  }
  private find(b0: number, b1: number, from: number): number {
    for (let i = from; i < this.buf.length - 1; i++) {
      if (this.buf[i] === b0 && this.buf[i + 1] === b1) return i;
    }
    return -1;
  }
}

function CameraFeed({
  cameraId,
  objectFit = 'cover',
  frameQuality,
  alreadyStreaming = false,
  suspended = false,
  onImgRef,
}: {
  cameraId: string;
  objectFit?: 'cover' | 'contain';
  frameQuality?: 'initializing' | 'low' | 'ok';
  alreadyStreaming?: boolean;
  suspended?: boolean;
  onImgRef?: (el: HTMLImageElement | null) => void;
}) {
  // alreadyStreaming is kept for API compatibility but ignored — streamLoaded
  // always starts false and is set true when the first decoded frame arrives.
  void alreadyStreaming;

  const imgRef     = useRef<HTMLImageElement>(null);
  const snapImgRef = useRef<HTMLImageElement>(null);
  // Track the current blob URL so we can revoke the previous one on each new frame.
  const blobUrlRef = useRef('');
  const [streamLoaded, setStreamLoaded] = useState(false);

  // Track frameQuality changes for logging only — the fetch loop handles reconnection.
  const prevFrameQuality = useRef(frameQuality);

  // Log mount / unmount; revoke any dangling blob URL on unmount.
  useEffect(() => {
    console.log(`[CameraFeed] MOUNT cam=${cameraId} suspended=${suspended}`);
    return () => {
      console.log(`[CameraFeed] UNMOUNT cam=${cameraId}`);
      if (blobUrlRef.current) { URL.revokeObjectURL(blobUrlRef.current); blobUrlRef.current = ''; }
    };
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const refreshSnapshot = useCallback(() => {
    const img = snapImgRef.current;
    if (img) img.src = apiUrl(`/stream/${cameraId}/snapshot?_t=${Date.now()}`);
  }, [cameraId]);

  // Reload snapshot once the stream is live.
  useEffect(() => {
    if (streamLoaded) refreshSnapshot();
  }, [streamLoaded, refreshSnapshot]);

  // Log frame-quality transitions (no connection restart needed — the fetch
  // loop streams whatever the backend sends, no-signal or live video).
  useEffect(() => {
    const prev = prevFrameQuality.current;
    prevFrameQuality.current = frameQuality;
    if (prev !== frameQuality) {
      console.log(`[CameraFeed] cam=${cameraId} frameQuality ${prev}→${frameQuality}`);
    }
  }, [frameQuality, cameraId]);

  // ── Core streaming loop ───────────────────────────────────────────────────
  // Uses fetch() + AbortController so that abort() IMMEDIATELY frees Chrome's
  // HTTP/1.1 connection slot.  With <img src=url> Chrome defers the TCP close
  // until the server sends a FIN (which can take hundreds of milliseconds because
  // the backend generator is blocked in wait_for_next).  During that window all
  // 6 connection slots stay occupied and new requests queue forever.
  // AbortController.abort() has none of that ambiguity: the slot is freed the
  // instant abort() is called regardless of what the server does next.
  useEffect(() => {
    if (suspended) {
      setStreamLoaded(false);
      return;
    }

    const abort = new AbortController();
    // Unique ?t= prevents Chrome's per-URL "recently failed" suppression on retry.
    const url = streamUrl(`/stream/${cameraId}?t=${Date.now()}`);
    console.log(`[CameraFeed] cam=${cameraId} fetch START`);

    const run = async () => {
      let attempt = 0;
      while (!abort.signal.aborted) {
        attempt++;
        try {
          const res = await fetch(url, {
            signal: abort.signal,
            headers: { 'Cache-Control': 'no-cache' },
          });
          if (!res.ok || !res.body) throw new Error(`HTTP ${res.status}`);

          const reader = res.body.getReader();
          const parser = new MjpegParser();
          let gotFirst = false;

          while (!abort.signal.aborted) {
            const { done, value } = await reader.read();
            if (done) break;
            for (const frame of parser.push(value)) {
              if (abort.signal.aborted) return;
              const blob = new Blob([frame.buffer as ArrayBuffer], { type: 'image/jpeg' });
              const newUrl = URL.createObjectURL(blob);
              if (blobUrlRef.current) URL.revokeObjectURL(blobUrlRef.current);
              blobUrlRef.current = newUrl;
              // Update <img> src directly — no React state update per frame,
              // so zero re-renders at streaming rate (15-30 fps × 8 cams).
              if (imgRef.current) imgRef.current.src = newUrl;
              if (!gotFirst) {
                gotFirst = true;
                console.log(`[CameraFeed] cam=${cameraId} first frame (attempt ${attempt})`);
                setStreamLoaded(true);
              }
            }
          }
        } catch (err: unknown) {
          const e = err as { name?: string; message?: string };
          if (e.name === 'AbortError' || abort.signal.aborted) return;
          const delay = Math.min(1000 * attempt, 10000);
          console.warn(`[CameraFeed] cam=${cameraId} error (attempt ${attempt}): ${e.message ?? String(err)} — retry in ${delay}ms`);
          setStreamLoaded(false);
          await new Promise<void>((r) => setTimeout(r, delay));
        }
      }
    };

    void run();

    return () => {
      console.log(`[CameraFeed] cam=${cameraId} fetch ABORT — connection slot freed immediately`);
      abort.abort(); // Chrome frees the HTTP/1.1 slot right here, no TCP linger
    };
  }, [cameraId, suspended]);

  // Reconnect on tab-visibility change (stream may have dropped while hidden).
  useEffect(() => {
    const handleVisibility = () => {
      if (document.visibilityState === 'visible' && !streamLoaded && !suspended) {
        console.log(`[CameraFeed] cam=${cameraId} tab visible — fetch loop will retry`);
      }
    };
    document.addEventListener('visibilitychange', handleVisibility);
    return () => document.removeEventListener('visibilitychange', handleVisibility);
  }, [streamLoaded, suspended, cameraId]);

  const showLoading = !streamLoaded && !suspended;
  const loadingMsg  = frameQuality === 'low' ? 'Low Signal...' : 'Connecting...';

  return (
    <>
      {/* ── Live frame display ───────────────────────────────────────────────
          Always in the DOM (not conditionally rendered) so the ROI editor
          imgRef is always accessible.  The fetch loop updates .src directly
          with blob URLs; no React re-render per frame. */}
      <img
        ref={(el) => {
          (imgRef as React.MutableRefObject<HTMLImageElement | null>).current = el;
          onImgRef?.(el);
        }}
        src=""
        alt=""
        style={{
          position: 'absolute', top: 0, left: 0,
          width: '100%', height: '100%',
          objectFit, display: 'block',
        }}
      />

      {/* ── Hidden snapshot <img> for ROI editor ─────────────────────────── */}
      <img
        ref={(el) => {
          (snapImgRef as React.MutableRefObject<HTMLImageElement | null>).current = el;
        }}
        alt=""
        crossOrigin="anonymous"
        style={{ display: 'none' }}
      />

      {/* ── Loading overlay ───────────────────────────────────────────────── */}
      {showLoading && (
        <Box sx={{
          position: 'absolute', top: 0, left: 0,
          width: '100%', height: '100%',
          display: 'flex', flexDirection: 'column',
          alignItems: 'center', justifyContent: 'center',
          background: (t) => t.palette.mode === 'dark' ? '#0c0e14' : '#1a1d26',
          backdropFilter: 'blur(6px)',
          pointerEvents: 'none',
          zIndex: 1,
        }}>
          <CircularProgress size={26} thickness={5} sx={{ color: '#f59e0b', mb: 1 }} />
          <Typography variant="caption" sx={{
            color: '#a8956a', fontSize: '0.68rem',
            letterSpacing: 1, textTransform: 'uppercase',
          }}>
            {loadingMsg}
          </Typography>
        </Box>
      )}
    </>
  );
}

// ── Detection Status — single cycling card ─────────────────────────────────
function DetectionTicker({ cameras }: { cameras: Camera[] }) {
  const theme = useTheme();
  const isDark = theme.palette.mode === 'dark';

  // One entry per CAMERA (not per zone). Collect ALL active zone names.
  const cameraItems = cameras.map((cam) => {
    const zones = cam.roi_zones || [];
    const detected = zones.length > 0
      ? zones.some((z) => ((cam.roi_counts?.[z.roi_id] ?? 0) as number) > 0)
      : (cam.human_count ?? 0) > 0;
    // All zones currently detecting humans
    const activeZoneNames = zones
      .filter((z) => ((cam.roi_counts?.[z.roi_id] ?? 0) as number) > 0)
      .map((z) => z.name);
    // Fallback: if none active, show first zone name
    const displayZones = activeZoneNames.length > 0 ? activeZoneNames : (zones[0] ? [zones[0].name] : []);
    return { key: cam.camera_id, cameraName: cam.name, roiNames: displayZones, detected };
  });

  const [idx, setIdx] = useState(0);
  useEffect(() => {
    if (cameraItems.length <= 1) return;
    const timer = setInterval(() => setIdx((p) => (p + 1) % cameraItems.length), 2500);
    return () => clearInterval(timer);
  }, [cameraItems.length]);

  const item = cameraItems[Math.min(idx, Math.max(0, cameraItems.length - 1))];

  const accentColor = isDark ? '#f59e0b' : '#1565c0';

  return (
    <Box sx={{ display: 'flex', flexDirection: 'column' }}>
      {/* Section header */}
      <Box sx={{
        display: 'flex', alignItems: 'center', gap: 0.75, mb: 1,
        pb: 0.75, borderBottom: '1px solid',
        borderColor: isDark ? '#1e2130' : '#d4cdc4',
      }}>
        <Box sx={{
          width: 3, height: 14, borderRadius: 1,
          background: `linear-gradient(180deg, ${accentColor}, ${isDark ? '#d97706' : '#0d47a1'})`,
          flexShrink: 0,
        }} />
        <Typography sx={{
          fontWeight: 600, fontSize: '0.62rem', letterSpacing: 1.5,
          textTransform: 'uppercase',
          color: isDark ? '#a8956a' : '#1565c0',
        }}>
          Detection Status
        </Typography>
        {cameraItems.length > 1 && (
          <Typography sx={{ ml: 'auto', fontSize: '0.72rem', fontWeight: 600, color: isDark ? '#78716c' : '#6b7280' }}>
            {idx + 1}/{cameraItems.length}
          </Typography>
        )}
      </Box>

      {cameraItems.length === 0 ? (
        <Box sx={{ display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center', py: 3, gap: 1 }}>
          <Box sx={{ width: 44, height: 44, borderRadius: '50%', background: 'linear-gradient(135deg, #16a34a, #22c55e)', display: 'flex', alignItems: 'center', justifyContent: 'center', boxShadow: '0 0 16px rgba(34,197,94,0.3)' }}>
            <Person sx={{ fontSize: 26, color: 'white' }} />
          </Box>
          <Typography variant="caption" sx={{ color: isDark ? '#57534e' : '#78716c', fontSize: '0.65rem' }}>No cameras configured</Typography>
        </Box>
      ) : (
        <Box
          key={item.key}
          sx={{
            borderRadius: 2.5,
            p: '14px 10px',
            border: '2px solid',
            borderColor: item.detected
              ? (isDark ? 'rgba(239,68,68,0.7)' : 'rgba(220,38,38,0.8)')
              : (isDark ? '#1e2130' : '#c8d8f0'),
            background: item.detected
              ? (isDark ? 'rgba(239,68,68,0.08)' : 'linear-gradient(135deg, rgba(255,230,230,0.9) 0%, rgba(255,210,210,0.95) 100%)')
              : (isDark ? '#13161e' : 'linear-gradient(135deg, #f0f6ff 0%, #e8f0fe 100%)'),
            boxShadow: item.detected
              ? (isDark ? '0 0 18px rgba(239,68,68,0.3)' : '0 4px 20px rgba(220,38,38,0.2)')
              : (isDark ? 'none' : '0 4px 16px rgba(21,101,192,0.12)'),
            display: 'flex',
            flexDirection: 'column',
            alignItems: 'center',
            justifyContent: 'center',
            textAlign: 'center',
            gap: '8px',
            transition: 'all 0.4s ease',
            position: 'relative',
            overflow: 'hidden',
            minHeight: 110,
          }}
        >
          {/* Top accent bar */}
          <Box sx={{
            position: 'absolute', top: 0, left: 0, right: 0, height: '4px',
            background: item.detected
              ? '#ef4444'
              : `linear-gradient(90deg, ${accentColor}, ${isDark ? '#fbbf24' : '#1976d2'})`,
          }} />

          {/* Person icon */}
          <Box sx={{
            width: 128, height: 128, borderRadius: '50%',
            background: item.detected
              ? 'linear-gradient(135deg, #ef4444, #dc2626)'
              : 'linear-gradient(135deg, #16a34a, #22c55e)',
            display: 'flex', alignItems: 'center', justifyContent: 'center',
            animation: item.detected ? `${pulseRed} 1.6s ease-in-out infinite` : `${pulseGreen} 3s ease-in-out infinite`,
          }}>
            <Person sx={{ fontSize: 45, color: 'white' }} />
          </Box>

          {/* Camera name */}
          <Typography sx={{
            fontSize: '0.92rem', fontWeight: 700,
            color: item.detected
              ? (isDark ? '#fca5a5' : '#991b1b')
              : (isDark ? '#d4c9a8' : '#1a3a6b'),
            lineHeight: 1.3,
          }}>
            {item.cameraName}
          </Typography>

          {/* Zone names — show all active ones */}
          {item.roiNames.length > 0 && (
            <Box sx={{ display: 'flex', flexWrap: 'wrap', justifyContent: 'center', gap: '4px' }}>
              {item.roiNames.map((rn) => (
                <Typography key={rn} sx={{
                  fontSize: '0.65rem',
                  color: isDark ? '#78716c' : '#4a6fa5',
                  fontStyle: 'italic',
                }}>
                  {rn}
                </Typography>
              ))}
            </Box>
          )}

          {/* Status badge */}
          <Box sx={{
            display: 'inline-flex', alignItems: 'center', gap: '5px',
            px: '10px', py: '3px',
            borderRadius: '999px',
            background: item.detected
              ? (isDark ? 'rgba(239,68,68,0.15)' : 'rgba(220,38,38,0.1)')
              : (isDark ? 'rgba(16,185,129,0.12)' : 'rgba(21,101,192,0.1)'),
            border: '1px solid',
            borderColor: item.detected
              ? (isDark ? 'rgba(239,68,68,0.4)' : 'rgba(220,38,38,0.4)')
              : (isDark ? 'rgba(16,185,129,0.35)' : 'rgba(21,101,192,0.3)'),
          }}>
            <Box sx={{ width: 7, height: 7, borderRadius: '50%', bgcolor: item.detected ? '#ef4444' : '#22c55e' }} />
            <Typography sx={{
              fontSize: '0.62rem', fontWeight: 800, letterSpacing: 0.8,
              color: item.detected
                ? (isDark ? '#ef4444' : '#dc2626')
                : (isDark ? '#34d399' : '#1565c0'),
            }}>
              {item.detected ? 'DETECTED' : 'CLEAR'}
            </Typography>
          </Box>
        </Box>
      )}
    </Box>
  );
}

// ── Camera List ───────────────────────────────────────────────────────────────
function CameraList({
  cameras, onSelectCamera, onFullscreen, onShowAll,
}: {
  cameras: Camera[];
  onSelectCamera: (camIdx: number) => void;
  onFullscreen: (cam: Camera) => void;
  onShowAll: () => void;
}) {
  const theme = useTheme();
  const isDark = theme.palette.mode === 'dark';
  const accentColor = isDark ? '#f59e0b' : '#1565c0';
  const [selected, setSelected] = useState('');

  const handleChange = (val: string) => {
    setSelected(val);
    if (!val || val === '__all__') {
      onShowAll();
      setSelected('');
      return;
    }
    const idx = cameras.findIndex((c) => c.camera_id === val);
    if (idx >= 0) {
      onSelectCamera(idx);
      onFullscreen(cameras[idx]);
    }
  };

  return (
    <Box>
      {/* Section header */}
      <Box sx={{
        display: 'flex', alignItems: 'center', gap: 0.75, mb: 0.75,
        pb: 0.75, borderBottom: '1px solid',
        borderColor: isDark ? '#1e2130' : '#d4cdc4',
      }}>
        <Box sx={{
          width: 3, height: 14, borderRadius: 1,
          background: `linear-gradient(180deg, ${accentColor}, ${isDark ? '#d97706' : '#0d47a1'})`,
          flexShrink: 0,
        }} />
        <Typography sx={{
          fontWeight: 600, fontSize: '0.62rem', letterSpacing: 1.5,
          textTransform: 'uppercase',
          color: isDark ? '#a8956a' : '#1565c0',
        }}>
          Cameras
        </Typography>
      </Box>
      <FormControl size="small" fullWidth>
        <Select
          value={selected}
          displayEmpty
          onChange={(e) => handleChange(e.target.value as string)}
          renderValue={(v) => (
            <Box sx={{ display: 'flex', alignItems: 'center', gap: 0.75 }}>
              <Box sx={{ width: 7, height: 7, borderRadius: '50%', background: `linear-gradient(135deg, ${accentColor}, ${isDark ? '#d97706' : '#0d47a1'})`, flexShrink: 0 }} />
              <Typography variant="caption" sx={{ color: accentColor, fontWeight: 600 }}>
                {v ? cameras.find((c) => c.camera_id === v)?.name ?? 'Camera' : 'All Cameras'}
              </Typography>
            </Box>
          )}
          sx={{
            fontSize: '0.78rem',
            bgcolor: isDark ? '#13161e' : '#f5f1eb',
            '& .MuiOutlinedInput-notchedOutline': {
              borderColor: isDark ? '#1e2130' : '#c8bfaf',
            },
          }}
        >
          <MenuItem value="__all__">
            <Box sx={{ display: 'flex', alignItems: 'center', gap: 0.75 }}>
              <Box sx={{ width: 7, height: 7, borderRadius: '50%', bgcolor: accentColor, flexShrink: 0 }} />
              <Typography variant="caption" sx={{ fontWeight: 600, color: accentColor }}>All Cameras</Typography>
            </Box>
          </MenuItem>
          {cameras.length === 0 ? (
            <MenuItem disabled value="">
              <Typography variant="caption" color="text.disabled">No cameras configured</Typography>
            </MenuItem>
          ) : cameras.map((cam) => {
            const dotColor = cam.status === 'running' ? '#4caf50' : cam.status === 'error' ? '#f44336' : '#9e9e9e';
            return (
              <MenuItem key={cam.camera_id} value={cam.camera_id}>
                <Box sx={{ display: 'flex', alignItems: 'center', gap: 0.75 }}>
                  <Box sx={{ width: 7, height: 7, borderRadius: '50%', bgcolor: dotColor, flexShrink: 0 }} />
                  <Typography variant="caption" noWrap>{cam.name}</Typography>
                </Box>
              </MenuItem>
            );
          })}
        </Select>
      </FormControl>
    </Box>
  );
}

// ── PLC Log ───────────────────────────────────────────────────────────────────

type PrevCamState = {
  connected: boolean;
  hdActive: boolean;
  discActive: boolean;
  hasDetection: boolean;
  /** -1 = never detected, 0 = currently detecting, >0 = ms timestamp when detection last cleared */
  detectionClearedAt: number;
  zoneDetections: Record<string, boolean>; // roi_id → was detected last poll
};

const MIN_CLEAR_MS = 0; // no cooldown — log every rising edge immediately

function formatTime(d: Date) {
  const hh = String(d.getHours()).padStart(2, '0');
  const mm = String(d.getMinutes()).padStart(2, '0');
  const ss = String(d.getSeconds()).padStart(2, '0');
  return `${hh}:${mm}:${ss}`;
}

function PlcLogPanel({ cameras }: { cameras: Camera[] }) {
  const theme = useTheme();
  const isDark = theme.palette.mode === 'dark';
  const logs = useStore((s) => s.plcLogs);
  const addPlcLogs = useStore((s) => s.addPlcLogs);
  const prevRef = useRef<Record<string, PrevCamState>>({});
  const seqRef = useRef(0);

  // Pre-populate log from DB on first mount so the log isn't empty on fresh load
  useEffect(() => {
    const today = new Date().toISOString().slice(0, 10);
    api.get('/reports', { params: { from_date: today, to_date: today, limit: 20 } })
      .then((res) => {
        const entries: PlcLogEntry[] = (res.data.logs as {
          camera_name: string; roi_name?: string; timestamp: string;
        }[])
          .reverse()
          .map((r, i) => ({
            id: `init-${i}`,
            ts: new Date(r.timestamp),
            msg: r.roi_name
              ? `${r.camera_name}  ${r.roi_name} — Human Detected`
              : `${r.camera_name} — Human Detected`,
            type: 'detection',
          }));
        if (entries.length > 0) addPlcLogs(entries);
      })
      .catch(() => {}); // silently ignore — not critical
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    const newEntries: PlcLogEntry[] = [];
    const now = new Date();
    const nowMs = Date.now();

    cameras.forEach((cam) => {
      const hasPLC = !!cam.plc_address;
      const hasROI = (cam.roi_zones ?? []).length > 0;
      if (!hasPLC && !hasROI) return; // nothing to track for this camera

      const cid = cam.camera_id;
      const connected = !!cam.plc_connected;
      const hdActive = !!cam.plc_hd_active;
      const discActive = !!cam.plc_disc_active;
      const hasDetection =
        (cam.human_count ?? 0) > 0 ||
        Object.values(cam.roi_counts ?? {}).some((v) => (v as number) > 0);

      const prev = prevRef.current[cid];

      // Update detectionClearedAt:
      //   -1  → never detected yet (initial)
      //   0   → currently detecting
      //   >0  → timestamp when detection last went away
      let detectionClearedAt: number;
      if (prev === undefined) {
        detectionClearedAt = -1;
      } else if (hasDetection) {
        detectionClearedAt = 0;
      } else if (prev.hasDetection && !hasDetection) {
        detectionClearedAt = nowMs;
      } else {
        detectionClearedAt = prev.detectionClearedAt;
      }

      // Build current per-zone detection state
      const currZoneDetections: Record<string, boolean> = {};
      (cam.roi_zones ?? []).forEach((z) => {
        currZoneDetections[z.roi_id] = ((cam.roi_counts?.[z.roi_id] ?? 0) as number) > 0;
      });

      prevRef.current[cid] = { connected, hdActive, discActive, hasDetection, detectionClearedAt, zoneDetections: currZoneDetections };
      if (prev === undefined) {
        // First time we see this camera — log immediately if detection is already active
        const zones = cam.roi_zones ?? [];
        if (zones.length > 0) {
          zones.forEach((z) => {
            if (currZoneDetections[z.roi_id]) {
              newEntries.push({
                id: String(seqRef.current++), ts: now,
                msg: `${cam.name}  ${z.name} — Human Detected`,
                type: 'detection',
              });
            }
          });
        } else if (hasDetection) {
          newEntries.push({
            id: String(seqRef.current++), ts: now,
            msg: `${cam.name} — Human Detected`,
            type: 'detection',
          });
        }
        return;
      }

      // ── PLC connection events (only for cameras with PLC configured) ──────
      if (hasPLC) {
        if (!prev.connected && connected)
          newEntries.push({ id: String(seqRef.current++), ts: now, msg: `PLC connected — ${cam.name}`, type: 'connect' });
        if (prev.connected && !connected)
          newEntries.push({ id: String(seqRef.current++), ts: now, msg: `PLC disconnected — ${cam.name}`, type: 'disconnect' });
        if (!prev.hdActive && hdActive && connected)
          newEntries.push({ id: String(seqRef.current++), ts: now, msg: `PLC signal sent to ${cam.name}`, type: 'sent' });
        if (!prev.discActive && discActive)
          newEntries.push({ id: String(seqRef.current++), ts: now, msg: `Camera disconnection PLC signal sent to ${cam.name}`, type: 'disconnect' });
      }

      // ── Detection log — per-zone rising edge ─────────────────────────────
      const zones = cam.roi_zones ?? [];
      if (zones.length > 0) {
        zones.forEach((z) => {
          const nowDet  = currZoneDetections[z.roi_id] ?? false;
          const wasDet  = prev.zoneDetections?.[z.roi_id] ?? false;
          if (!wasDet && nowDet) {
            newEntries.push({
              id: String(seqRef.current++), ts: now,
              msg: `${cam.name}  ${z.name} — Human Detected`,
              type: 'detection',
            });
          }
        });
      } else {
        // No ROI zones — camera-level rising edge
        if (!prev.hasDetection && hasDetection) {
          newEntries.push({
            id: String(seqRef.current++), ts: now,
            msg: `${cam.name} — Human Detected`,
            type: 'detection',
          });
        }
      }

      // ── PLC not-connected warning on detection rising edge ────────────────
      if (hasPLC && !connected && !prev.hasDetection && hasDetection)
        newEntries.push({ id: String(seqRef.current++), ts: now, msg: `PLC not connected — signal not sent to ${cam.name}`, type: 'notsent' });
    });

    addPlcLogs(newEntries);
  }, [cameras]); // eslint-disable-line react-hooks/exhaustive-deps


  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0 }}>
      {/* Section header */}
      <Box sx={{
        display: 'flex', alignItems: 'center', gap: 0.75, mb: 1,
        pb: 0.75, borderBottom: '1px solid',
        borderColor: isDark ? '#1e2130' : '#d4cdc4',
      }}>
        <Box sx={{
          width: 3, height: 14, borderRadius: 1,
          background: 'linear-gradient(180deg, #f59e0b, #d97706)',
          flexShrink: 0,
        }} />
        <Typography sx={{
          fontWeight: 600, fontSize: '0.62rem', letterSpacing: 1.5,
          textTransform: 'uppercase',
          color: isDark ? '#a8956a' : '#92400e',
        }}>
          Detection Log
        </Typography>
      </Box>
      <Box
        sx={{
          flex: 1,
          minHeight: 0,
          overflowY: 'auto',
          border: '1px solid',
          borderColor: isDark ? '#1e2130' : '#d4cdc4',
          borderRadius: 1.5,
          background: isDark
            ? '#0e1018'
            : 'linear-gradient(180deg, #faf8f4 0%, #f5f1eb 100%)',
          px: 0,
          py: 0,
          '&::-webkit-scrollbar': { width: 4 },
          '&::-webkit-scrollbar-track': { bgcolor: 'transparent' },
          '&::-webkit-scrollbar-thumb': {
            borderRadius: 2,
            bgcolor: isDark ? '#2a2830' : '#c8bfaf',
          },
        }}
      >
        {logs.length === 0 ? (
          <Box sx={{ display: 'flex', alignItems: 'center', justifyContent: 'center', height: 60 }}>
            <Typography sx={{
              fontSize: '0.72rem',
              color: isDark ? '#57534e' : '#a8a29e',
              fontStyle: 'italic',
            }}>
              No events yet
            </Typography>
          </Box>
        ) : (
          logs.map((entry) => (
            <Box
              key={entry.id}
              sx={{
                display: 'flex',
                gap: 0,
                alignItems: 'stretch',
                borderBottom: '1px solid',
                borderColor: isDark ? 'rgba(30,33,48,0.6)' : 'rgba(212,205,196,0.5)',
                '&:last-child': { borderBottom: 'none' },
                '&:hover': {
                  bgcolor: isDark ? 'rgba(245,158,11,0.04)' : 'rgba(180,83,9,0.04)',
                },
                transition: 'background-color 0.15s',
              }}
            >
              {/* Left color stripe per type */}
              <Box sx={{
                width: '3px', flexShrink: 0,
                background:
                  entry.type === 'detection' ? 'linear-gradient(180deg, #dc2626, #b91c1c)' :
                  entry.type === 'notsent'   ? 'linear-gradient(180deg, #d97706, #b45309)' :
                  entry.type === 'connect'   ? 'linear-gradient(180deg, #16a34a, #15803d)' :
                  entry.type === 'disconnect'? 'linear-gradient(180deg, #64748b, #475569)' :
                  'linear-gradient(180deg, #f59e0b, #d97706)',
              }} />
              <Box sx={{ display: 'flex', gap: '6px', alignItems: 'flex-start', px: '7px', py: '5px', flex: 1, minWidth: 0 }}>
                <Typography sx={{
                  fontSize: '0.62rem', fontFamily: 'monospace',
                  color: isDark ? '#57534e' : '#a8a29e',
                  flexShrink: 0, pt: '2px', letterSpacing: 0.3, lineHeight: 1.4,
                }}>
                  {formatTime(entry.ts)}
                </Typography>
                <Typography sx={{
                  fontSize: '0.73rem',
                  lineHeight: 1.45,
                  fontWeight: entry.type === 'detection' ? 600 : 400,
                  color:
                    entry.type === 'detection' ? (isDark ? '#fca5a5' : '#dc2626') :
                    entry.type === 'notsent'   ? (isDark ? '#fcd34d' : '#b45309') :
                    entry.type === 'connect'   ? (isDark ? '#6ee7b7' : '#16a34a') :
                    entry.type === 'disconnect'? (isDark ? '#94a3b8' : '#64748b') :
                    (isDark ? '#f59e0b' : '#92400e'),
                  overflow: 'hidden',
                  wordBreak: 'break-word',
                }}>
                  {entry.msg}
                </Typography>
              </Box>
            </Box>
          ))
        )}
      </Box>
    </Box>
  );
}

// ── Right Sidebar ─────────────────────────────────────────────────────────────
function RightSidebar({
  cameras, currentPage, totalPages, onSelectCamera, onFullscreen, onShowAll,
}: {
  cameras: Camera[];
  currentPage: number;
  totalPages: number;
  onSelectCamera: (idx: number) => void;
  onFullscreen: (cam: Camera) => void;
  onShowAll: () => void;
}) {
  return (
    <Grid item xs={12} md={2} sx={{ display: 'flex', flexDirection: 'column', minHeight: { xs: 'auto', md: 0 }, overflow: { xs: 'visible', md: 'hidden' } }}>
      {/* Single outer card — height stretches to match the camera grid */}
      <Card sx={{
        flex: 1,
        minHeight: { xs: 'auto', md: 0 },
        border: '1px solid', borderColor: 'divider',
        boxShadow: 2, borderRadius: 2,
        display: 'flex', flexDirection: 'column',
        overflow: { xs: 'visible', md: 'hidden' },
      }}>
        {/* ── Detection Log ── */}
        <Box sx={{ p: 1.75, flexShrink: 0 }}>
          <DetectionTicker cameras={cameras} />
        </Box>

        <Box sx={{ borderTop: '1px solid', borderColor: 'divider' }} />

        {/* ── Camera List ── */}
        <Box sx={{ p: 1.75, flexShrink: 0 }}>
          <CameraList
            cameras={cameras}
            onSelectCamera={onSelectCamera}
            onFullscreen={onFullscreen}
            onShowAll={onShowAll}
          />
        </Box>

        <Box sx={{ borderTop: '1px solid', borderColor: 'divider' }} />

        {/* ── PLC Log (fills remaining space to match grid height) ── */}
        <Box sx={{ p: 1.75, flex: 1, minHeight: 0, display: 'flex', flexDirection: 'column' }}>
          <PlcLogPanel cameras={cameras} />
        </Box>
      </Card>
    </Grid>
  );
}

function DashboardInner() {
  const theme = useTheme();
  const isDark = theme.palette.mode === 'dark';
  return null; // placeholder — removed below
}

export default function Dashboard() {
  const theme = useTheme();
  const isDark = theme.palette.mode === 'dark';
  const cameras = useStore((s) => s.cameras);
  const loadCameras = useStore((s) => s.loadCameras);
  const restartCamera = useStore((s) => s.restartCamera);
  const needsRefresh = useStore((s) => s.needsRefresh);
  const user = useStore((s) => s.auth.user);
  const isAdmin = user?.access_type === 'admin';

  const [fullscreenCam, setFullscreenCam] = useState<Camera | null>(null);
  const [fullscreenPreparing, setFullscreenPreparing] = useState(false);
  const fullscreenTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  // Fullscreen camera navigation
  const fullscreenIdx = fullscreenCam ? cameras.findIndex((c) => c.camera_id === fullscreenCam.camera_id) : -1;
  const goFullscreenPrev = useCallback(() => {
    if (cameras.length === 0) return;
    const idx = fullscreenIdx <= 0 ? cameras.length - 1 : fullscreenIdx - 1;
    setFullscreenCam(cameras[idx]);
  }, [cameras, fullscreenIdx]);
  const goFullscreenNext = useCallback(() => {
    if (cameras.length === 0) return;
    const idx = fullscreenIdx < 0 || fullscreenIdx >= cameras.length - 1 ? 0 : fullscreenIdx + 1;
    setFullscreenCam(cameras[idx]);
  }, [cameras, fullscreenIdx]);

  useEffect(() => {
    if (!fullscreenCam) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'ArrowLeft')  { e.preventDefault(); goFullscreenPrev(); }
      if (e.key === 'ArrowRight') { e.preventDefault(); goFullscreenNext(); }
      if (e.key === 'Escape')     { setFullscreenCam(null); }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [fullscreenCam, goFullscreenPrev, goFullscreenNext]);

  useEffect(() => {
    if (fullscreenTimerRef.current !== null) {
      clearTimeout(fullscreenTimerRef.current);
      fullscreenTimerRef.current = null;
    }
    if (!fullscreenCam) {
      setFullscreenPreparing(false);
      return;
    }
    setFullscreenPreparing(true);
    fullscreenTimerRef.current = setTimeout(() => {
      setFullscreenPreparing(false);
      fullscreenTimerRef.current = null;
    }, 650);
    return () => {
      if (fullscreenTimerRef.current !== null) {
        clearTimeout(fullscreenTimerRef.current);
        fullscreenTimerRef.current = null;
      }
    };
  }, [fullscreenCam?.camera_id]);
  const [roiCam, setRoiCam] = useState<Camera | null>(null);
  const [tamperPromptCam, setTamperPromptCam] = useState<Camera | null>(null);
  const [currentPage, setCurrentPage] = useState(0);
  // Brief "blackout" during page transitions so old MJPEG connections are fully
  // closed before new ones are opened — avoids hitting the browser's
  // 6-connection-per-host limit on the configured stream origin when switching pages.
  const [pageTransitioning, setPageTransitioning] = useState(false);
  const pageTransitionRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const goToPage = useCallback((newPage: number) => {
    // Cancel any in-flight transition
    if (pageTransitionRef.current !== null) clearTimeout(pageTransitionRef.current);
    console.log(`[Dashboard] goToPage: ${currentPage} → ${newPage} (suspending streams for 500 ms to free connections)`);
    // 1. Immediately suspend all streams (removes <img> → browser closes connections)
    setPageTransitioning(true);
    setCurrentPage(newPage);
    // 2. After 500 ms the browser has freed the old connections; open the new ones.
    //    500 ms is enough for: TCP close RTT (< 1ms LAN) + browser connection-pool
    //    bookkeeping + server-side executor thread release (wait_for_next timeout = 1 s
    //    but threads are freed progressively as each call returns).
    pageTransitionRef.current = setTimeout(() => {
      console.log(`[Dashboard] goToPage: transition complete, opening streams for page ${newPage}`);
      setPageTransitioning(false);
      pageTransitionRef.current = null;
    }, 500);
  }, [currentPage]);

  // Map camera_id → live <img> element for the grid feed (shared with ROI editor)
  const feedImgRefs = useRef<Map<string, HTMLImageElement>>(new Map());
  // Track which cameras have a restart in-flight (for spinner animation on the button)
  const [restartingCams, setRestartingCams] = useState<Set<string>>(new Set());

  const markRestarting = (id: string) => {
    setRestartingCams((prev) => new Set(prev).add(id));
    // Clear spinner after 8 s — long enough to cover the reconnect window
    setTimeout(() => {
      setRestartingCams((prev) => { const n = new Set(prev); n.delete(id); return n; });
    }, 8000);
  };

  const handleRestart = (id: string) => {
    const cam = cameras.find((c) => c.camera_id === id);
    if (cam?.tamper_detected) {
      setRoiCam(cam);
      return;
    }
    if (restartingCams.has(id)) return;
    markRestarting(id);
    void restartCamera(id); // fire-and-forget; backend returns 202 immediately
  };

  const CAMS_PER_PAGE = 6;
  const totalPages = Math.ceil(cameras.length / CAMS_PER_PAGE);
  const visibleCameras = cameras.slice(currentPage * CAMS_PER_PAGE, (currentPage + 1) * CAMS_PER_PAGE);
  // Log whenever the visible set changes
  useEffect(() => {
    console.log(
      `[Dashboard] Page ${currentPage + 1}/${totalPages} transitioning=${pageTransitioning}`,
      '— visible:', visibleCameras.map((c) => `${c.name}(fq=${c.frame_quality})`).join(', ')
    );
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [currentPage, pageTransitioning]);

  useEffect(() => {
    const doLoad = async () => {
      console.log('[Dashboard] Polling /api/cameras ...');
      await loadCameras();
      const cams = useStore.getState().cameras;
      console.log(
        '[Dashboard] /api/cameras →',
        cams.map((c) => `${c.name}(${c.camera_id.slice(0,6)}) status=${c.status} fq=${c.frame_quality}`).join(' | ')
      );
    };
    void doLoad();
    const interval = setInterval(() => { void doLoad(); }, 1000);
    return () => clearInterval(interval);
  }, [loadCameras]);

  // Reset to page 0 if cameras shrink and current page is out of range
  useEffect(() => {
    if (currentPage >= totalPages && totalPages > 0) setCurrentPage(0);
  }, [totalPages, currentPage]);

  // Auto-slide every 30s when there are more than 6 cameras.
  // currentPage in deps resets the timer on manual navigation — intentional.
  useEffect(() => {
    if (cameras.length <= CAMS_PER_PAGE) return;
    const timer = setInterval(() => {
      goToPage((currentPage + 1) % totalPages);
    }, 30000);
    return () => clearInterval(timer);
  }, [cameras.length, totalPages, currentPage, goToPage]);

  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', height: { xs: 'auto', md: '100%' }, overflow: { xs: 'visible', md: 'hidden' } }}>
      {/* ── Needs-refresh banner ── */}
      {needsRefresh && (
        <Box sx={{
          display: 'flex', alignItems: 'center', justifyContent: 'space-between',
          px: 2, py: 1, mb: 1,
          bgcolor: 'warning.main', color: 'warning.contrastText', borderRadius: 1,
          flexShrink: 0,
        }}>
          <Typography variant="body2" fontWeight={600}>
            Camera configuration has changed. Restart the app to apply the latest settings.
          </Typography>
          <Button
            size="small"
            variant="contained"
            sx={{ ml: 2, bgcolor: 'warning.dark', '&:hover': { bgcolor: 'warning.dark' }, whiteSpace: 'nowrap' }}
            onClick={() => window.location.reload()}
          >
            Restart
          </Button>
        </Box>
      )}
      {/* ── Main content row ── */}
      <Box sx={{
        display: 'flex',
        flexDirection: { xs: 'column', md: 'row' },
        gap: { xs: 1.5, md: 2 },
        alignItems: 'stretch',
        flex: { md: 1 },
        minHeight: 0,
      }}>

        {/* ── Camera grid (left ~75%) ── */}
        <Box sx={{
          flex: { md: 3 },
          display: 'flex',
          flexDirection: 'column',
          minWidth: 0,
          minHeight: 0,
          gap: 1,
        }}>
          {fullscreenCam ? (
            // ── Inline fullscreen: single camera fills the entire left area ──
            (() => {
              const liveCam = cameras.find((c) => c.camera_id === fullscreenCam.camera_id) ?? fullscreenCam;
              return (
                <Box sx={{ flex: 1, position: 'relative', bgcolor: 'black', borderRadius: 2, overflow: 'hidden', minHeight: { xs: 360, md: '60vh' } }}>
                  {fullscreenPreparing ? (
                    <Box sx={{
                      position: 'absolute', inset: 0,
                      display: 'flex', flexDirection: 'column',
                      alignItems: 'center', justifyContent: 'center',
                      bgcolor: '#0c0e14', gap: 1.5,
                    }}>
                      <CircularProgress size={30} thickness={5} sx={{ color: '#f59e0b' }} />
                      <Typography variant="caption" sx={{ color: '#a8956a', letterSpacing: 1, textTransform: 'uppercase' }}>
                        Opening fullscreen...
                      </Typography>
                    </Box>
                  ) : (
                    <CameraFeed cameraId={liveCam.camera_id} objectFit="contain" frameQuality={liveCam.frame_quality} alreadyStreaming={liveCam.frame_quality === 'ok'} />
                  )}
                  {liveCam.tamper_detected && (
                    <Box sx={{
                      position: 'absolute', left: '50%', bottom: 14, transform: 'translateX(-50%)',
                      zIndex: 2, px: 1.5, py: 0.6, borderRadius: 1,
                      bgcolor: 'rgba(0,0,0,0.68)', color: '#fff',
                      fontSize: '0.78rem', fontWeight: 700,
                    }}>
                      Tamper: {liveCam.tamper_status?.bad_points ?? 0}/{liveCam.tamper_status?.total_points ?? 0} points moved
                    </Box>
                  )}
                  {/* Top-left: exit fullscreen + camera name — zIndex:2 keeps buttons above the CameraFeed loading overlay (zIndex:1) */}
                  <Box sx={{ position: 'absolute', top: 12, left: 12, zIndex: 2, display: 'flex', gap: 1, alignItems: 'center' }}>
                    <Tooltip title="Exit fullscreen">
                      <IconButton
                        onClick={() => setFullscreenCam(null)}
                        sx={{ bgcolor: 'rgba(0,0,0,0.6)', color: 'white', '&:hover': { bgcolor: 'rgba(0,0,0,0.8)' } }}
                      >
                        <CloseFullscreen />
                      </IconButton>
                    </Tooltip>
                    <Chip label={liveCam.name} sx={{ bgcolor: 'rgba(0,0,0,0.6)', color: 'white' }} />
                    {cameras.length > 1 && (
                      <Typography sx={{ color: 'rgba(255,255,255,0.5)', fontSize: '0.75rem', ml: 0.5 }}>
                        {fullscreenIdx + 1}/{cameras.length}
                      </Typography>
                    )}
                  </Box>
                  {/* Left / Right navigation arrows */}
                  {cameras.length > 1 && (
                    <>
                      <Tooltip title="Previous camera (←)">
                        <IconButton
                          onClick={goFullscreenPrev}
                          sx={{
                            position: 'absolute', left: 12, top: '50%', transform: 'translateY(-50%)',
                            zIndex: 2,
                            bgcolor: 'rgba(0,0,0,0.55)', color: 'white',
                            '&:hover': { bgcolor: 'rgba(0,0,0,0.8)' },
                          }}
                        >
                          <ChevronLeft />
                        </IconButton>
                      </Tooltip>
                      <Tooltip title="Next camera (→)">
                        <IconButton
                          onClick={goFullscreenNext}
                          sx={{
                            position: 'absolute', right: 12, top: '50%', transform: 'translateY(-50%)',
                            zIndex: 2,
                            bgcolor: 'rgba(0,0,0,0.55)', color: 'white',
                            '&:hover': { bgcolor: 'rgba(0,0,0,0.8)' },
                          }}
                        >
                          <ChevronRight />
                        </IconButton>
                      </Tooltip>
                    </>
                  )}
                  {/* Bottom-right: ROI (admin only) + restart */}
                  <Box sx={{ position: 'absolute', bottom: 12, right: 12, zIndex: 2, display: 'flex', gap: 1 }}>
                    {isAdmin && (
                      <Tooltip title="Draw ROI">
                        <IconButton
                          sx={{ bgcolor: 'rgba(0,0,0,0.6)', color: 'white' }}
                          onClick={() => { setRoiCam(fullscreenCam); setFullscreenCam(null); }}
                        >
                          <Edit />
                        </IconButton>
                      </Tooltip>
                    )}
                    <Tooltip title="Restart">
                      <span>
                      <IconButton
                        sx={{ bgcolor: 'rgba(0,0,0,0.6)', color: 'white' }}
                        onClick={() => handleRestart(fullscreenCam.camera_id)}
                      >
                        {restartingCams.has(fullscreenCam.camera_id)
                          ? <CircularProgress size={22} sx={{ color: 'white' }} />
                          : <RestartAlt />}
                      </IconButton>
                      </span>
                    </Tooltip>
                  </Box>
                </Box>
              );
            })()
          ) : (
            <>
              {/* CSS Grid: 3 cols × 2 rows, fills available height */}
              <Box sx={{
                display: 'grid',
                gridTemplateColumns: { xs: '1fr', sm: '1fr 1fr', md: '1fr 1fr 1fr' },
                gridTemplateRows: { md: '1fr 1fr' },
                gap: { xs: 1.5, md: 2 },
                flex: { md: 1 },
                minHeight: 0,
                overflow: { xs: 'visible', md: 'hidden' },
              }}>
                {visibleCameras.map((cam) => {
                  const isDetected = (cam.human_count ?? 0) > 0 || Object.values(cam.roi_counts ?? {}).some((v) => (v as number) > 0);
                  return (
                  <Card
                    key={cam.camera_id}
                    sx={{
                      position: 'relative',
                      cursor: 'pointer',
                      overflow: 'hidden',
                      display: 'flex',
                      flexDirection: 'column',
                      height: '100%',
                      minHeight: { xs: '200px', sm: '220px', md: 0 },
                      maxHeight: '100%',
                      border: '1px solid',
                      borderColor: isDetected
                        ? (isDark ? 'rgba(239,68,68,0.7)' : 'rgba(185,28,28,0.9)')
                        : (isDark ? '#1e2130' : '#d4cdc4'),
                      boxShadow: isDetected
                        ? (isDark
                          ? '0 0 16px rgba(239,68,68,0.3), 0 4px 20px rgba(0,0,0,0.5)'
                          : '0 4px 20px rgba(185,28,28,0.2)')
                        : (isDark
                          ? '0 4px 20px rgba(0,0,0,0.4)'
                          : '0 2px 12px rgba(60,40,10,0.07)'),
                      transition: 'border-color 0.3s ease, box-shadow 0.3s ease',
                      '&:hover': { boxShadow: isDetected ? '0 0 16px rgba(239,68,68,0.35), 0 10px 25px rgba(0,0,0,0.5)' : '0 10px 25px rgba(0,0,0,0.4)' },
                      '&:hover .overlay': { opacity: 1 },
                    }}
                  >
                    {/* Detection top accent bar */}
                    <Box sx={{
                      height: '3px', width: '100%', flexShrink: 0,
                      background: isDetected
                        ? '#ef4444'
                        : (isDark ? '#1e2130' : 'linear-gradient(90deg, #d97706, #f59e0b)'),
                      transition: 'background 0.4s ease',
                    }} />

                    {/* Video box — fills full card height */}
                    <Box sx={{ position: 'relative', width: '100%', flex: 1, minHeight: 0, maxHeight: '100%', bgcolor: 'black', overflow: 'hidden' }}>
                      {cam.status === 'running' || cam.tamper_detected ? (
                        <Box sx={{ position: 'absolute', top: 0, left: 0, width: '100%', height: '100%' }}>
                          <CameraFeed
                            cameraId={cam.camera_id}
                            objectFit="contain"
                            frameQuality={cam.frame_quality}
                            alreadyStreaming={cam.frame_quality === 'ok'}
                            suspended={pageTransitioning || (!!roiCam && cam.camera_id !== roiCam.camera_id)}
                            onImgRef={(el) => {
                              if (el) feedImgRefs.current.set(cam.camera_id, el);
                              else feedImgRefs.current.delete(cam.camera_id);
                            }}
                          />
                        </Box>
                      ) : (
                        <Box
                          sx={{
                            position: 'absolute', top: 0, left: 0, width: '100%', height: '100%',
                            display: 'flex', flexDirection: 'column', alignItems: 'center',
                            justifyContent: 'center',
                            background: isDark
                              ? '#0c0e14'
                              : 'linear-gradient(135deg, #1a1d26 0%, #1c1f2a 100%)',
                            gap: 1,
                          }}
                        >
                          {(cam.status === 'error' || cam.status === 'starting') ? (
                            <>
                              <CircularProgress size={28} thickness={4} sx={{ color: 'warning.main' }} />
                              <Typography variant="caption" sx={{ color: 'grey.400', fontSize: '0.7rem', textAlign: 'center', px: 1 }}>
                                {cam.restart_count > 0 ? `Reconnecting… (Attempt ${cam.restart_count})` : 'Connecting…'}
                              </Typography>
                            </>
                          ) : (
                            <Typography color="grey.500">{cam.error || 'No Signal'}</Typography>
                          )}
                        </Box>
                      )}

                      {/* Status badge */}
                      {cam.tamper_detected && (
                        <Box sx={{
                          position: 'absolute', left: 8, right: 8, bottom: 38,
                          display: 'flex', justifyContent: 'center', pointerEvents: 'none',
                        }}>
                          <Chip
                            size="small"
                            label="Tamper Detected"
                            sx={{
                              height: 22, fontSize: '0.68rem', fontWeight: 700,
                              bgcolor: 'rgba(127,29,29,0.82)', color: '#fff',
                              border: '1px solid rgba(248,113,113,0.9)',
                            }}
                          />
                        </Box>
                      )}

                      {!cam.tamper_detected && (cam.status === 'error' || cam.status === 'starting') && (
                        <Box sx={{ position: 'absolute', top: 8, left: 8 }}>
                          <Chip
                            size="small"
                            icon={<Circle sx={{ fontSize: 10 }} />}
                            label={cam.status === 'starting' ? 'Connecting' : 'Reconnecting'}
                            color="warning"
                            sx={{ height: 24, fontSize: '0.7rem', backdropFilter: 'blur(4px)' }}
                          />
                        </Box>
                      )}

                      {/* Camera name overlay — gradient bottom */}
                      <Box
                        sx={{
                          position: 'absolute', bottom: 0, left: 0, right: 0,
                          background:
                            'linear-gradient(to top, rgba(0,2,10,0.95) 0%, rgba(0,4,16,0.7) 50%, transparent 100%)',
                          px: 1.5, py: '8px',
                          display: 'flex', alignItems: 'center', gap: 0.75,
                        }}
                      >
                        {isDetected && (
                          <Box sx={{
                            width: 7, height: 7, borderRadius: '50%', bgcolor: '#ef4444', flexShrink: 0,
                            animation: `${pulseRed} 1.4s ease-in-out infinite`,
                          }} />
                        )}
                        <Typography
                          variant="body2"
                          sx={{
                            color: isDetected ? '#fca5a5' : '#f8fafc',
                            fontWeight: 600,
                            fontSize: '0.78rem',
                            textShadow: '0 1px 4px rgba(0,0,0,0.8)',
                            letterSpacing: 0.3,
                          }}
                        >
                          {cam.name}
                        </Typography>
                      </Box>

                      {/* Hover action buttons */}
                      <Box
                        className="overlay"
                        sx={{
                          position: 'absolute', top: 0, right: 0, p: 1,
                          opacity: 0, transition: 'opacity 0.2s ease',
                          display: 'flex', flexDirection: 'column', gap: 0.5,
                        }}
                      >
                        <Tooltip title="Fullscreen" placement="left">
                          <IconButton
                            size="small"
                            sx={{ bgcolor: 'rgba(0,0,0,0.5)', color: 'white', '&:hover': { bgcolor: 'rgba(0,0,0,0.7)' } }}
                            onClick={(e) => { e.stopPropagation(); setFullscreenCam(cam); }}
                          >
                            <Fullscreen fontSize="small" />
                          </IconButton>
                        </Tooltip>
                        {isAdmin && (
                          <Tooltip title="Draw ROI" placement="left">
                            <IconButton
                              size="small"
                              sx={{ bgcolor: 'rgba(0,0,0,0.5)', color: 'white', '&:hover': { bgcolor: 'rgba(0,0,0,0.7)' } }}
                              onClick={(e) => { e.stopPropagation(); setRoiCam(cam); }}
                            >
                              <Edit fontSize="small" />
                            </IconButton>
                          </Tooltip>
                        )}
                        <Tooltip title="Restart" placement="left">
                          <span>
                          <IconButton
                            size="small"
                            sx={{ bgcolor: 'rgba(0,0,0,0.5)', color: 'white', '&:hover': { bgcolor: 'rgba(0,0,0,0.7)' } }}
                            onClick={(e) => { e.stopPropagation(); handleRestart(cam.camera_id); }}
                          >
                            {restartingCams.has(cam.camera_id)
                              ? <CircularProgress size={14} sx={{ color: 'white' }} />
                              : <RestartAlt fontSize="small" />}
                          </IconButton>
                          </span>
                        </Tooltip>
                      </Box>
                    </Box>
                  </Card>
                  );
                })}

                {cameras.length === 0 && (
                  <Box sx={{ gridColumn: '1 / -1', display: 'flex', alignItems: 'center', justifyContent: 'center', py: 8 }}>
                    <Typography color="text.secondary" variant="h6">
                      No cameras configured. Go to Configure to add cameras.
                    </Typography>
                  </Box>
                )}
              </Box>

              {/* Pagination control */}
              {cameras.length > CAMS_PER_PAGE && (
                <Box sx={{ display: 'flex', alignItems: 'center', justifyContent: 'center', gap: 2, flexShrink: 0, pb: 0.5 }}>
                  <IconButton
                    size="small"
                    onClick={() => goToPage((currentPage - 1 + totalPages) % totalPages)}
                    sx={{ bgcolor: isDark ? '#13161e' : '#f0ece5', color: isDark ? '#f59e0b' : '#92400e', border: '1px solid', borderColor: isDark ? '#1e2130' : '#c8bfaf', '&:hover': { bgcolor: isDark ? '#1e2130' : '#e8e1d8' } }}
                  >
                    <ChevronLeft fontSize="small" />
                  </IconButton>
                  <Typography variant="caption" sx={{ color: isDark ? '#f59e0b' : '#92400e', fontWeight: 600, fontSize: '0.78rem', minWidth: 40, textAlign: 'center' }}>
                    {currentPage + 1} / {totalPages}
                  </Typography>
                  <IconButton
                    size="small"
                    onClick={() => goToPage((currentPage + 1) % totalPages)}
                    sx={{ bgcolor: isDark ? '#13161e' : '#f0ece5', color: isDark ? '#f59e0b' : '#92400e', border: '1px solid', borderColor: isDark ? '#1e2130' : '#c8bfaf', '&:hover': { bgcolor: isDark ? '#1e2130' : '#e8e1d8' } }}
                  >
                    <ChevronRight fontSize="small" />
                  </IconButton>
                </Box>
              )}
            </>
          )}
        </Box>

        {/* ── Right sidebar (~13%) ── */}
        <Box sx={{
          flex: { md: '0 0 200px' },
          display: 'flex',
          flexDirection: 'column',
          alignSelf: 'stretch',
          minWidth: 0,
          width: { xs: '100%', md: '200px' },
        }}>
          <Card sx={{
            flex: 1,
            border: '1px solid',
            borderColor: isDark ? '#1e2130' : '#d4cdc4',
            boxShadow: isDark
              ? '0 4px 20px rgba(0,0,0,0.6)'
              : '0 4px 24px rgba(60,40,10,0.10)',
            borderRadius: 2,
            background: isDark
              ? '#13161e'
              : 'linear-gradient(160deg, #faf8f4 0%, #f5f1eb 100%)',
            display: 'flex', flexDirection: 'column',
            overflow: 'hidden',
          }}>
            {/* Detection status — shrinks to content */}
            <Box sx={{ p: 1, flexShrink: 0, display: 'flex', flexDirection: 'column', overflow: 'hidden' }}>
              <DetectionTicker cameras={cameras} />
            </Box>

            <Box sx={{ borderTop: '1px solid', borderColor: isDark ? '#1e2130' : '#d4cdc4', flexShrink: 0 }} />

            {/* Camera selector — shrinks to content */}
            <Box sx={{ p: 1, flexShrink: 0, display: 'flex', flexDirection: 'column', justifyContent: 'center' }}>
              <CameraList
                cameras={cameras}
                onSelectCamera={(idx) => goToPage(Math.floor(idx / CAMS_PER_PAGE))}
                onFullscreen={(cam) => setFullscreenCam(cam)}
                onShowAll={() => setFullscreenCam(null)}
              />
            </Box>

            <Box sx={{ borderTop: '1px solid', borderColor: isDark ? '#1e2130' : '#d4cdc4', flexShrink: 0 }} />

            {/* Detection log — 45% of sidebar height */}
            <Box sx={{ p: 1, flex: 9, minHeight: 0, display: 'flex', flexDirection: 'column' }}>
              <PlcLogPanel cameras={cameras} />
            </Box>
          </Card>
        </Box>
      </Box>

      {/* ROI Editor Dialog */}
      {roiCam && (
        <RoiEditor
          camera={roiCam}
          open={!!roiCam}
          onClose={() => setRoiCam(null)}
          streamImgEl={feedImgRefs.current.get(roiCam.camera_id) ?? null}
        />
      )}

      <Dialog open={!!tamperPromptCam && !roiCam} onClose={() => setTamperPromptCam(null)} maxWidth="xs" fullWidth>
        <DialogTitle>Tamper Detected</DialogTitle>
        <DialogContent>
          <Typography variant="body2" color="text.secondary">
            {tamperPromptCam?.name} is blocked. Replot the tamper points in ROI Draw and save them to resume processing.
          </Typography>
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setTamperPromptCam(null)}>Close</Button>
          <Button
            variant="contained"
            onClick={() => {
              if (tamperPromptCam) setRoiCam(tamperPromptCam);
              setTamperPromptCam(null);
            }}
          >
            Open ROI Draw
          </Button>
        </DialogActions>
      </Dialog>

    </Box>
  );
}
