import { useState, useRef, useEffect, useCallback } from 'react';
import {
  Dialog, DialogTitle, DialogContent, DialogActions,
  Button, Box, Typography, IconButton, TextField, Chip,
  Tooltip, Divider, Paper, CircularProgress, Snackbar, Alert,
  Menu, MenuItem, ListItemIcon, ListItemText,
} from '@mui/material';
import { useLayoutEffect } from 'react';
import { Delete, Save, Close, Add, Edit, Check, PolylineOutlined, DriveFileRenameOutline, Polyline } from '@mui/icons-material';
import { useStore } from '../store';
import api from '../api';
import { apiUrl } from '../runtimeConfig';
import type { Camera, RoiZone } from '../types';

interface Props {
  camera: Camera;
  open: boolean;
  onClose: () => void;
  /** The live <img> element already rendering this camera's stream in the grid.
   *  RoiEditor copies frames from it via ctx.drawImage — no second HTTP connection. */
  streamImgEl?: HTMLImageElement | null;
}

// Canvas color palette (matches Python BGR palette in camera_manager.py)
const ZONE_COLORS = ['#ffeb3b', '#ff9800', '#e91e63', '#00bcd4', '#4caf50', '#9c27b0'];
const getZoneColor = (idx: number) => ZONE_COLORS[idx % ZONE_COLORS.length];
const MIN_CANVAS_WIDTH = 640;
const CANVAS_PADDING = 16;
const DEFAULT_TAMPER_SETTINGS = {
  patch_radius: 18,
  search_radius: 45,
  match_threshold: 0.58,
  moved_distance_pixels: 10,
  bad_point_ratio: 0.75,
  tamper_confirm_frames: 8,
  clear_confirm_frames: 15,
  check_interval_seconds: 0.2,
};

interface ZoneEdit extends RoiZone {
  isDirty: boolean;
  isNew: boolean;
}

export default function RoiEditor({ camera, open, onClose, streamImgEl = null }: Props) {
  const saveAllRoiZones = useStore((s) => s.saveAllRoiZones);
  const clearRoi = useStore((s) => s.clearRoi);
  const deleteRoiZone = useStore((s) => s.deleteRoiZone); // kept for potential future use

  const canvasRef = useRef<HTMLCanvasElement>(null);
  const canvasViewportRef = useRef<HTMLDivElement>(null);
  const animFrameRef = useRef<number | null>(null);
  // bgSnapshotRef holds a single still frame captured when the editor opens.
  // Using a frozen frame eliminates live-stream flicker while drawing polygons.
  const bgSnapshotRef = useRef<HTMLCanvasElement | null>(null);
  // Initialise with the real stream resolution immediately if already available;
  // keep 0×0 otherwise so the denorm effect waits for the actual dimensions.
  const [imgSize, setImgSize] = useState(() =>
    streamImgEl && streamImgEl.naturalWidth > 0
      ? { w: streamImgEl.naturalWidth, h: streamImgEl.naturalHeight }
      : { w: 0, h: 0 }
  );
  // imgLoaded becomes true once a still frame has been captured
  const [imgLoaded, setImgLoaded] = useState(() =>
    !!(streamImgEl && streamImgEl.naturalWidth > 0)
  );
  const [canvasCssSize, setCanvasCssSize] = useState({ w: MIN_CANVAS_WIDTH, h: 360 });

  // All zones being edited locally
  const [zones, setZones] = useState<ZoneEdit[]>(() =>
    (camera.roi_zones || []).map((z) => ({
      ...z,
      isDirty: false,
      isNew: false,
    }))
  );

  // Denormalize ROI polygons from [0,1] fraction space to canvas pixel space.
  // New ROIs are saved as fractions (see handleSave). Legacy ROIs were saved in
  // pixel coords when the stream was full-resolution — those have values > 1 and
  // are left as-is (backward compat).
  // Runs once when the stream image reports its dimensions (imgSize.w > 0).
  const _denormDone = useRef(false);
  useEffect(() => {
    if (_denormDone.current || imgSize.w === 0 || imgSize.h === 0) return;
    _denormDone.current = true;
    const W = imgSize.w, H = imgSize.h;
    const deNorm = (pts: number[][]): number[][] => {
      const isNorm =
        pts.length >= 3 && pts.every(([x, y]) => x >= 0 && x <= 1.0 && y >= 0 && y <= 1.0);
      return isNorm ? pts.map(([x, y]) => [x * W, y * H]) : pts;
    };
    setZones((prev) =>
      prev.map((z) => ({ ...z, polygon: deNorm(z.polygon) }))
    );
    setManualPoints((prev) => {
      const isNorm =
        prev.length > 0 && prev.every(([x, y]) => x >= 0 && x <= 1.0 && y >= 0 && y <= 1.0);
      return isNorm ? prev.map(([x, y]) => [x * W, y * H]) : prev;
    });
    // Load the currently selected zone's polygon into canvasPoints.
    // canvasPoints starts as [] so deNorm(prev) would leave it empty.
    // We read from `zones` (closure — still normalized) and deNorm here.
    const selZone = zones.find((z) => z.roi_id === selectedId);
    if (selZone?.polygon?.length) {
      const denormedPoly = deNorm(selZone.polygon);
      setCanvasPoints(denormedPoly);
      setPolygonClosed(denormedPoly.length >= 3);
    }
  }, [imgSize.w, imgSize.h]); // eslint-disable-line react-hooks/exhaustive-deps
  const [selectedId, setSelectedId] = useState<string | null>(
    camera.roi_zones?.[0]?.roi_id ?? null
  );

  // Canvas drawing state (for selected zone)
  const [canvasPoints, setCanvasPoints] = useState<number[][]>([]);
  const [polygonClosed, setPolygonClosed] = useState(false);
  // editingPolygon: true only when the user explicitly clicked "Edit ROI points".
  // Until then the canvas is read-only (polygon is visible but not interactive).
  const [editingPolygon, setEditingPolygon] = useState(false);
  const [mousePos, setMousePos] = useState<{ x: number; y: number } | null>(null);
  const [dragging, setDragging] = useState<number | null>(null);
  const [hoveredPoint, setHoveredPoint] = useState<number | null>(null);
  const [manualPoints, setManualPoints] = useState<number[][]>(() => camera.tamper_manual_points || []);
  const [tamperSettings, setTamperSettings] = useState(() => ({
    ...DEFAULT_TAMPER_SETTINGS,
    ...(camera.tamper_settings || {}),
  }));
  const [editingManualPoints, setEditingManualPoints] = useState(false);
  const [manualDragging, setManualDragging] = useState<number | null>(null);
  const [hoveredManualPoint, setHoveredManualPoint] = useState<number | null>(null);

  useEffect(() => {
    let cancelled = false;
    api.get(`/cameras/${camera.camera_id}`)
      .then((res) => {
        if (cancelled) return;
        const current = res.data as Camera;
        setTamperSettings({
          ...DEFAULT_TAMPER_SETTINGS,
          ...(current.tamper_settings || {}),
        });
        const pts = current.tamper_manual_points || [];
        if (imgSize.w > 0 && imgSize.h > 0 && pts.every(([x, y]) => x >= 0 && x <= 1 && y >= 0 && y <= 1)) {
          setManualPoints(pts.map(([x, y]) => [x * imgSize.w, y * imgSize.h]));
        } else {
          setManualPoints(pts);
        }
      })
      .catch(() => {});
    return () => { cancelled = true; };
  }, [camera.camera_id]); // eslint-disable-line react-hooks/exhaustive-deps

  // New zone form
  const [showNewForm, setShowNewForm] = useState(false);
  const [newName, setNewName] = useState('');

  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [saveWarning, setSaveWarning] = useState<string | null>(null);

  // Inline name-edit state — only the name is modified; polygon stays untouched.
  const [editingNameId, setEditingNameId] = useState<string | null>(null);
  const [editingNameVal, setEditingNameVal] = useState('');

  // Pencil-dropdown menu anchor per zone
  const [menuAnchor, setMenuAnchor] = useState<{ el: HTMLElement; id: string } | null>(null);

  // Pause detection for this camera for the duration of the editor being mounted.
  // Component is conditionally rendered only when open, so [] fires once on mount / unmount.
  useEffect(() => {
    api.post(`/cameras/${camera.camera_id}/pause-detection`).catch(() => {});
    return () => {
      api.post(`/cameras/${camera.camera_id}/resume-detection`).catch(() => {});
    };
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const captureFromImage = useCallback((img: HTMLImageElement) => {
    if (!img.complete || img.naturalWidth === 0) return false;
    const snap = document.createElement('canvas');
    snap.width = img.naturalWidth;
    snap.height = img.naturalHeight;
    snap.getContext('2d')?.drawImage(img, 0, 0);
    bgSnapshotRef.current = snap;
    setImgSize({ w: img.naturalWidth, h: img.naturalHeight });
    setImgLoaded(true);
    return true;
  }, []);

  // Capture a single still frame when the editor opens.
  // Prefer the grid stream image, then fall back to a raw backend snapshot.
  useEffect(() => {
    let cancelled = false;
    const loadRawSnapshot = () => {
      const img = new Image();
      img.crossOrigin = 'anonymous';
      img.onload = () => { if (!cancelled) captureFromImage(img); };
      img.src = apiUrl(`/stream/${camera.camera_id}/raw_snapshot?_t=${Date.now()}`);
    };

    if (camera.tamper_detected) {
      loadRawSnapshot();
      return () => { cancelled = true; };
    }

    if (streamImgEl && captureFromImage(streamImgEl)) return;

    if (streamImgEl) {
      const doCapture = () => {
        if (!cancelled) captureFromImage(streamImgEl);
      };
      streamImgEl.addEventListener('load', doCapture as EventListener, { once: true });
      const fallbackTimer = window.setTimeout(() => {
        if (cancelled || imgLoaded) return;
        loadRawSnapshot();
      }, 700);
      return () => {
        cancelled = true;
        window.clearTimeout(fallbackTimer);
        streamImgEl.removeEventListener('load', doCapture as EventListener);
      };
    }

    loadRawSnapshot();
    return () => { cancelled = true; };
  }, [camera.camera_id, camera.tamper_detected, captureFromImage, streamImgEl, imgLoaded]);

  // The old selectedId->canvasPoints and canvasPoints->zones sync effects have
  // been removed. They created a circular dependency that corrupted polygon data
  // on save. canvasPoints is now loaded explicitly in the denorm effect (initial
  // open) and in handleSelectZone / handleDeleteZone / handleAddZone.
  // canvasPoints are flushed into zones only at explicit action points.

  useLayoutEffect(() => {
    if (!open) return;

    let raf = 0;
    let dprQuery: MediaQueryList | null = null;
    const viewport = canvasViewportRef.current;

    const measureCanvas = () => {
      cancelAnimationFrame(raf);
      raf = requestAnimationFrame(() => {
        const host = canvasViewportRef.current;
        if (!host) return;

        const availableW = Math.max(1, host.clientWidth - CANVAS_PADDING * 2);
        const availableH = Math.max(1, host.clientHeight - CANVAS_PADDING * 2);
        const aspect = imgSize.w > 0 && imgSize.h > 0 ? imgSize.w / imgSize.h : 16 / 9;
        const minW = Math.min(imgSize.w > 0 ? imgSize.w : MIN_CANVAS_WIDTH, MIN_CANVAS_WIDTH);
        const minH = Math.round(minW / aspect);

        let nextW = availableW;
        let nextH = Math.round(nextW / aspect);
        if (nextH > availableH) {
          nextH = availableH;
          nextW = Math.round(nextH * aspect);
        }

        if (availableW < minW || availableH < minH) {
          nextW = minW;
          nextH = minH;
        }

        nextW = Math.max(1, Math.round(nextW));
        nextH = Math.max(1, Math.round(nextH));
        setCanvasCssSize((prev) => (prev.w === nextW && prev.h === nextH ? prev : { w: nextW, h: nextH }));
      });
    };

    const handleDprChange = () => {
      bindDprListener();
      measureCanvas();
    };

    const bindDprListener = () => {
      dprQuery?.removeEventListener('change', handleDprChange);
      dprQuery = window.matchMedia(`(resolution: ${window.devicePixelRatio}dppx)`);
      dprQuery.addEventListener('change', handleDprChange);
    };

    measureCanvas();
    bindDprListener();
    window.addEventListener('resize', measureCanvas);
    window.visualViewport?.addEventListener('resize', measureCanvas);
    const observer = new ResizeObserver(measureCanvas);
    if (viewport) observer.observe(viewport);

    return () => {
      cancelAnimationFrame(raf);
      observer.disconnect();
      window.removeEventListener('resize', measureCanvas);
      window.visualViewport?.removeEventListener('resize', measureCanvas);
      dprQuery?.removeEventListener('change', handleDprChange);
    };
  }, [open, imgSize.w, imgSize.h]);

  // â”€â”€ Canvas drawing â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
  const drawCanvas = useCallback(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;
    const rect = canvas.getBoundingClientRect();
    const W = Math.round(rect.width);
    const H = Math.round(rect.height);
    if (!W || !H) return;
    const dpr = window.devicePixelRatio || 1;
    const backingW = Math.max(1, Math.round(W * dpr));
    const backingH = Math.max(1, Math.round(H * dpr));

    // Only set canvas dimensions (which clears the pixel buffer) when they
    // actually change.  Resizing on every RAF tick causes a clear-then-draw
    // cycle; if streamImgEl is mid-frame (complete=false during blob-URL swap),
    // drawImage draws nothing and the canvas shows black for that frame.
    const resized = canvas.width !== backingW || canvas.height !== backingH;
    if (resized) {
      canvas.width = backingW;
      canvas.height = backingH;
    }
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, W, H);

    // Background: draw the captured still frame (no live-stream flicker)
    const bg = bgSnapshotRef.current;
    if (bg && bg.width > 0) {
      ctx.globalAlpha = 1;
      ctx.drawImage(bg, 0, 0, W, H);
    } else if (!imgLoaded || resized) {
      // No frame captured yet, or canvas was just cleared by a resize — placeholder.
      ctx.fillStyle = '#0d0d1a';
      ctx.fillRect(0, 0, W, H);
      if (!imgLoaded) {
        ctx.fillStyle = '#888';
        ctx.font = '15px Inter, sans-serif';
        ctx.textAlign = 'center';
        ctx.fillText('Waiting for stream…', W / 2, H / 2);
      }
      ctx.globalAlpha = 1;
      return; // no ROI overlay without a background frame
    } else {
      return;
    }

    const sx = imgSize.w > 0 ? W / imgSize.w : 1;
    const sy = imgSize.h > 0 ? H / imgSize.h : 1;

    // Draw ALL zones (non-selected dimmed)
    zones.forEach((zone, idx) => {
      if (zone.roi_id === selectedId) return; // draw selected last (on top)
      const poly = zone.polygon;
      if (!poly || poly.length < 3) return;
      const color = getZoneColor(idx);
      const scaled = poly.map(([x, y]) => [x * sx, y * sy] as [number, number]);

      // Fill polygon (semi-transparent)
      ctx.globalAlpha = 0.18;
      ctx.fillStyle = color;
      ctx.beginPath();
      scaled.forEach(([x, y], i) => (i === 0 ? ctx.moveTo(x, y) : ctx.lineTo(x, y)));
      ctx.closePath();
      ctx.fill();

      // Stroke polygon border
      ctx.globalAlpha = 0.75;
      ctx.strokeStyle = color;
      ctx.lineWidth = 1.5;
      ctx.setLineDash([]);
      ctx.beginPath();
      scaled.forEach(([x, y], i) => (i === 0 ? ctx.moveTo(x, y) : ctx.lineTo(x, y)));
      ctx.closePath();
      ctx.stroke();

      // Corner dots
      scaled.forEach(([x, y]) => {
        ctx.beginPath();
        ctx.arc(x, y, 4, 0, Math.PI * 2);
        ctx.fillStyle = color;
        ctx.globalAlpha = 0.9;
        ctx.fill();
      });

      // Zone name label above topmost point
      const zoneName = zone.name || '';
      if (zoneName && scaled.length > 0) {
        const topPt = scaled.reduce((best, pt) => pt[1] < best[1] ? pt : best, scaled[0]);
        ctx.globalAlpha = 0.9;
        ctx.font = 'bold 11px Inter, sans-serif';
        const metrics = ctx.measureText(zoneName);
        const labelW = metrics.width;
        const labelH = 11;
        const pad = 4;
        const lx = topPt[0];
        const ly = topPt[1] - 10;
        ctx.fillStyle = color;
        ctx.fillRect(lx - pad, ly - labelH - pad, labelW + pad * 2, labelH + pad * 2);
        ctx.fillStyle = '#000';
        ctx.textAlign = 'left';
        ctx.fillText(zoneName, lx, ly);
      }

      ctx.globalAlpha = 1;
    });

    // Draw selected zone (active editing)
    const selIdx = zones.findIndex((z) => z.roi_id === selectedId);
    const pts = selIdx >= 0 ? canvasPoints : [];
    const color = selIdx >= 0 ? getZoneColor(selIdx) : '#ffeb3b';

    if (pts.length === 0) {
      ctx.globalAlpha = 1;
    }
    ctx.globalAlpha = 1;

    const scaled = pts.map(([x, y]) => [x * sx, y * sy] as [number, number]);

    // Solid lines
    if (scaled.length >= 2) {
      ctx.beginPath();
      scaled.forEach(([x, y], i) => (i === 0 ? ctx.moveTo(x, y) : ctx.lineTo(x, y)));
      if (polygonClosed) ctx.closePath();
      ctx.strokeStyle = color;
      ctx.lineWidth = 2.5;
      ctx.setLineDash([]);
      ctx.stroke();
    }

    // Rubber-band line (drawing mode only)
    if (!polygonClosed && mousePos && scaled.length >= 1) {
      const [lx, ly] = scaled[scaled.length - 1];
      ctx.beginPath();
      ctx.moveTo(lx, ly);
      ctx.lineTo(mousePos.x, mousePos.y);
      ctx.strokeStyle = color + '99';
      ctx.lineWidth = 1.5;
      ctx.setLineDash([6, 4]);
      ctx.stroke();
      ctx.setLineDash([]);
    }

    // Points
    scaled.forEach(([x, y], i) => {
      const isActive = dragging === i;
      const isHover = hoveredPoint === i;
      const r = isActive || isHover ? 9 : 7;
      const fill = isActive ? '#ff9800' : isHover ? '#fff' : i === 0 ? '#4caf50' : color;
      ctx.beginPath();
      ctx.arc(x, y, r, 0, Math.PI * 2);
      ctx.fillStyle = fill;
      ctx.fill();
      ctx.strokeStyle = 'rgba(0,0,0,0.7)';
      ctx.lineWidth = 1.5;
      ctx.stroke();
      if (i === 0 && !polygonClosed) {
        ctx.font = 'bold 10px Inter';
        ctx.fillStyle = 'rgba(0,0,0,0.75)';
        const tw = ctx.measureText('Start').width;
        ctx.fillRect(x + 10, y - 18, tw + 8, 16);
        ctx.fillStyle = '#fff';
        ctx.textAlign = 'left';
        ctx.fillText('Start', x + 14, y - 5);
      }
    });

    // Selected zone name label above topmost point
    const selZoneName = zones.find((z) => z.roi_id === selectedId)?.name || '';
    if (selZoneName && scaled.length > 0) {
      const topPt = scaled.reduce((best, pt) => pt[1] < best[1] ? pt : best, scaled[0]);
      ctx.globalAlpha = 0.95;
      ctx.font = 'bold 12px Inter, sans-serif';
      const metrics = ctx.measureText(selZoneName);
      const labelW = metrics.width;
      const labelH = 12;
      const pad = 4;
      const lx = topPt[0];
      const ly = topPt[1] - 10;
      ctx.fillStyle = color;
      ctx.fillRect(lx - pad, ly - labelH - pad, labelW + pad * 2, labelH + pad * 2);
      ctx.fillStyle = '#000';
      ctx.textAlign = 'left';
      ctx.fillText(selZoneName, lx, ly);
      ctx.globalAlpha = 1;
    }

    manualPoints.forEach(([px, py], i) => {
      const x = px * sx;
      const y = py * sy;
      const result = camera.tamper_status?.point_results?.[i];
      const current = result?.current;
      const cx = Array.isArray(current) && current.length >= 2 ? Number(current[0]) * sx : x + 1;
      const cy = Array.isArray(current) && current.length >= 2 ? Number(current[1]) * sy : y;
      const pointColor = result?.disturbed ? '#ef4444' : '#22c55e';
      const isActive = manualDragging === i;
      const isHover = hoveredManualPoint === i;
      const r = isActive || isHover ? 8 : 6;
      ctx.globalAlpha = 1;
      ctx.beginPath();
      ctx.moveTo(x, y);
      ctx.lineTo(cx === x && cy === y ? x + 1 : cx, cy);
      ctx.strokeStyle = pointColor;
      ctx.lineWidth = 2;
      ctx.stroke();
      const ax = cx === x && cy === y ? x + 1 : cx;
      const ay = cx === x && cy === y ? y : cy;
      const angle = Math.atan2(ay - y, ax - x);
      ctx.beginPath();
      ctx.moveTo(ax, ay);
      ctx.lineTo(ax - 9 * Math.cos(angle - Math.PI / 6), ay - 9 * Math.sin(angle - Math.PI / 6));
      ctx.lineTo(ax - 9 * Math.cos(angle + Math.PI / 6), ay - 9 * Math.sin(angle + Math.PI / 6));
      ctx.closePath();
      ctx.fillStyle = pointColor;
      ctx.fill();
      ctx.beginPath();
      ctx.arc(x, y, r, 0, Math.PI * 2);
      ctx.fillStyle = '#0b0f14';
      ctx.fill();
      ctx.strokeStyle = pointColor;
      ctx.lineWidth = 2;
      ctx.stroke();
      ctx.strokeRect(cx - 5, cy - 5, 10, 10);
      ctx.beginPath();
      ctx.moveTo(x - 11, y);
      ctx.lineTo(x + 11, y);
      ctx.moveTo(x, y - 11);
      ctx.lineTo(x, y + 11);
      ctx.strokeStyle = pointColor;
      ctx.lineWidth = 1.5;
      ctx.stroke();
      ctx.font = 'bold 10px Inter, sans-serif';
      ctx.fillStyle = pointColor;
      ctx.textAlign = 'center';
      ctx.fillText(`P${i + 1}`, x + 18, y - 8);
      if (editingManualPoints) {
        ctx.globalAlpha = 0.7;
        ctx.beginPath();
        ctx.arc(x, y, Math.max(1, tamperSettings.search_radius) * sx, 0, Math.PI * 2);
        ctx.strokeStyle = '#d946ef';
        ctx.lineWidth = 1.5;
        ctx.stroke();
        ctx.beginPath();
        ctx.arc(x, y, Math.max(1, tamperSettings.patch_radius) * sx, 0, Math.PI * 2);
        ctx.strokeStyle = '#facc15';
        ctx.lineWidth = 1.5;
        ctx.stroke();
        ctx.globalAlpha = 1;
      }
    });
  }, [zones, selectedId, canvasPoints, polygonClosed, mousePos, dragging, hoveredPoint, manualPoints, editingManualPoints, manualDragging, hoveredManualPoint, imgSize, imgLoaded, tamperSettings]);

  // RAF loop — redraws canvas continuously (copies live frame + ROI overlay each tick)
  useEffect(() => {
    if (!open) return;
    let raf: number;
    const loop = () => {
      drawCanvas();
      raf = requestAnimationFrame(loop);
    };
    raf = requestAnimationFrame(loop);
    animFrameRef.current = raf;
    return () => {
      cancelAnimationFrame(raf);
      animFrameRef.current = null;
    };
  }, [open, drawCanvas]);

  // â”€â”€ Coordinate helpers â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
  const clamp = (value: number, min: number, max: number) => Math.min(max, Math.max(min, value));

  const getCanvasMetrics = () => {
    const canvas = canvasRef.current!;
    const rect = canvas.getBoundingClientRect();
    const displayW = Math.max(1, rect.width);
    const displayH = Math.max(1, rect.height);
    const sourceW = imgSize.w > 0 ? imgSize.w : displayW;
    const sourceH = imgSize.h > 0 ? imgSize.h : displayH;
    return {
      rect,
      displayW,
      displayH,
      sourceW,
      sourceH,
      sx: displayW / sourceW,
      sy: displayH / sourceH,
    };
  };

  const toImgCoords = (e: React.MouseEvent): [number, number] => {
    const { rect, displayW, displayH, sourceW, sourceH } = getCanvasMetrics();
    return [
      Math.round(clamp((e.clientX - rect.left) * (sourceW / displayW), 0, sourceW)),
      Math.round(clamp((e.clientY - rect.top) * (sourceH / displayH), 0, sourceH)),
    ];
  };

  const toCanvasPos = (e: React.MouseEvent) => {
    const { rect, displayW, displayH } = getCanvasMetrics();
    return {
      x: clamp(e.clientX - rect.left, 0, displayW),
      y: clamp(e.clientY - rect.top, 0, displayH),
    };
  };

  const findNear = (imgX: number, imgY: number): number | null => {
    const { sx, sy } = getCanvasMetrics();
    const thresh = 14 / Math.max(0.001, Math.min(sx, sy));
    for (let i = 0; i < canvasPoints.length; i++) {
      const dx = canvasPoints[i][0] - imgX;
      const dy = canvasPoints[i][1] - imgY;
      if (Math.sqrt(dx * dx + dy * dy) < thresh) return i;
    }
    return null;
  };

  const findNearManual = (imgX: number, imgY: number): number | null => {
    const { sx, sy } = getCanvasMetrics();
    const thresh = 14 / Math.max(0.001, Math.min(sx, sy));
    for (let i = 0; i < manualPoints.length; i++) {
      const dx = manualPoints[i][0] - imgX;
      const dy = manualPoints[i][1] - imgY;
      if (Math.sqrt(dx * dx + dy * dy) < thresh) return i;
    }
    return null;
  };

  // â”€â”€ Mouse handlers â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
  const handleMouseDown = (e: React.MouseEvent) => {
    if (editingManualPoints) {
      if (e.button !== 0 || e.detail > 1) return;
      const [ix, iy] = toImgCoords(e);
      const near = findNearManual(ix, iy);
      if (near !== null) {
        setManualDragging(near);
      } else {
        setManualPoints((p) => [...p, [ix, iy]]);
      }
      return;
    }
    if (!editingPolygon) return;
    if (e.button !== 0 || !selectedId || e.detail > 1) return;
    const [ix, iy] = toImgCoords(e);
    const near = findNear(ix, iy);
    if (near !== null) {
      setDragging(near);
    } else if (!polygonClosed) {
      setCanvasPoints((p) => [...p, [ix, iy]]);
    }
  };

  const handleDoubleClick = (e: React.MouseEvent) => {
    e.preventDefault();
    if (editingManualPoints) return;
    if (!editingPolygon || !selectedId) return;
    if (canvasPoints.length >= 3 && !polygonClosed) setPolygonClosed(true);
    else if (polygonClosed) setPolygonClosed(false);
  };

  const handleMouseMove = (e: React.MouseEvent) => {
    if (editingManualPoints) {
      const [ix, iy] = toImgCoords(e);
      setMousePos(toCanvasPos(e));
      if (manualDragging === null) {
        setHoveredManualPoint(findNearManual(ix, iy));
      } else {
        setManualPoints((prev) => {
          const next = [...prev];
          next[manualDragging] = [ix, iy];
          return next;
        });
      }
      return;
    }
    if (!editingPolygon) return;
    const [ix, iy] = toImgCoords(e);
    setMousePos(toCanvasPos(e));
    if (dragging === null) {
      setHoveredPoint(findNear(ix, iy));
    } else {
      setCanvasPoints((prev) => {
        const next = [...prev];
        next[dragging] = [ix, iy];
        return next;
      });
    }
  };

  const handleMouseUp = () => { setDragging(null); setManualDragging(null); };
  const handleMouseLeave = () => {
    setDragging(null);
    setManualDragging(null);
    setHoveredPoint(null);
    setHoveredManualPoint(null);
    setMousePos(null);
  };

  const handleContextMenu = (e: React.MouseEvent) => {
    e.preventDefault();
    if (editingManualPoints) {
      const [ix, iy] = toImgCoords(e);
      const near = findNearManual(ix, iy);
      if (near !== null) {
        setManualPoints((prev) => prev.filter((_, i) => i !== near));
        setManualDragging(null);
        setHoveredManualPoint(null);
        requestAnimationFrame(drawCanvas);
      }
      return;
    }
    if (!editingPolygon) return;
    const [ix, iy] = toImgCoords(e);
    const near = findNear(ix, iy);
    if (near !== null) {
      setCanvasPoints((prev) => {
        const next = prev.filter((_, i) => i !== near);
        if (next.length < 3) setPolygonClosed(false);
        return next;
      });
    }
  };

  const getCursor = () => {
    if (editingManualPoints) {
      if (manualDragging !== null) return 'grabbing';
      if (hoveredManualPoint !== null) return 'grab';
      return 'crosshair';
    }
    if (!selectedId || !editingPolygon) return 'default';
    if (dragging !== null) return 'grabbing';
    if (hoveredPoint !== null) return 'grab';
    if (!polygonClosed) return 'crosshair';
    return 'default';
  };

  // â”€â”€ Zone list actions â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
  // Flush current canvasPoints into zones[selectedId], then switch selection
  // and load the new zone polygon into canvasPoints (explicit, one-way).
  const handleSelectZone = (id: string) => {
    if (id === selectedId) return;
    if (selectedId) {
      setZones((prev) =>
        prev.map((z) =>
          z.roi_id === selectedId ? { ...z, polygon: canvasPoints, isDirty: true } : z
        )
      );
    }
    const newZone = zones.find((z) => z.roi_id === id);
    setCanvasPoints(newZone?.polygon ?? []);
    setPolygonClosed(!!(newZone?.polygon && newZone.polygon.length >= 3));
    setDragging(null);
    setHoveredPoint(null);
    setMousePos(null);
    setEditingPolygon(false); // reset to view-only when switching zones
    setSelectedId(id);
  };

  const handleDeleteZone = async (id: string) => {
    const zone = zones.find((z) => z.roi_id === id);
    const remaining = zones.filter((z) => z.roi_id !== id);
    setZones(remaining);
    if (selectedId === id) {
      const nextZone = remaining[0] ?? null;
      setSelectedId(nextZone?.roi_id ?? null);
      // Load the new selection's polygon (or clear if nothing left)
      setCanvasPoints(nextZone?.polygon ?? []);
      setPolygonClosed(!!(nextZone?.polygon && nextZone.polygon.length >= 3));
      setDragging(null);
      setHoveredPoint(null);
      setMousePos(null);
      setEditingPolygon(false); // reset to view-only on zone switch after delete
    }
    // Immediately delete from backend (skip if zone was never saved)
    if (zone && !zone.isNew) {
      try {
        await api.delete(`/roi/${camera.camera_id}/zones/${id}`);
        useStore.getState().loadCameras().catch(() => {});
      } catch {
        // Restore the zone in local state if API call fails
        setZones((prev) => [...prev, zone]);
      }
    }
    // Force an immediate canvas redraw so deleted zone disappears right away
    requestAnimationFrame(() => drawCanvas());
  };

  const handleAddZone = () => {
    const trimmed = newName.trim();
    if (!trimmed) return;
    // Flush current drawing into the zone we're leaving before switching
    if (selectedId) {
      setZones((prev) =>
        prev.map((z) =>
          z.roi_id === selectedId ? { ...z, polygon: canvasPoints, isDirty: true } : z
        )
      );
    }
    const roi_id = `roi_${Date.now().toString(36)}`;
    const zone: ZoneEdit = {
      roi_id,
      name: trimmed || `${camera.name}_${roi_id.toUpperCase()}`,
      polygon: [],
      threshold: 1,
      isDirty: true,
      isNew: true,
    };
    setZones((prev) => [...prev, zone]);
    setSelectedId(roi_id);
    setCanvasPoints([]);
    setPolygonClosed(false);
    setEditingPolygon(true); // new zones start in draw mode immediately
    setDragging(null);
    setHoveredPoint(null);
    setMousePos(null);
    setShowNewForm(false);
    setNewName('');
  };

  const handleNameChange = (id: string, val: string) => {
    setZones((prev) =>
      prev.map((z) => (z.roi_id === id ? { ...z, name: val, isDirty: true } : z))
    );
  };

  // â”€â”€ Save all â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
  const getNormalizedFrameSpace = () => ({
    normW: imgSize.w > 0 ? imgSize.w : 1,
    normH: imgSize.h > 0 ? imgSize.h : 1,
  });

  const getFlushedZones = () => (
    selectedId
      ? zones.map((z) =>
          z.roi_id === selectedId
            ? { ...z, polygon: canvasPoints.length >= 3 ? canvasPoints : z.polygon }
            : z
        )
      : zones
  );

  const getSaveErrorMessage = (err: unknown, fallback: string) => (
    (err as { response?: { data?: { error?: string; detail?: string } } })?.response?.data?.error
    ?? (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail
    ?? (err instanceof Error ? err.message : fallback)
  );

  const validateTamperSettings = () => {
    const numericValues = Object.values(tamperSettings);
    if (numericValues.some((value) => typeof value !== 'number' || !Number.isFinite(value))) {
      setSaveError('Tamper parameters must be valid numbers.');
      return false;
    }
    return true;
  };

  const handleSaveRoi = async () => {
    const flushedZones = getFlushedZones();
    const validZones = flushedZones.filter((z) => z.polygon.length >= 3);
    const skipped = flushedZones.length - validZones.length;
    setSaving(true);
    setSaveError(null);
    setSaveWarning(null);
    try {
      const { normW, normH } = getNormalizedFrameSpace();
      await api.put(`/roi/${camera.camera_id}/zones/bulk`, {
        zones: validZones.map(({ isDirty: _d, isNew: _n, ...z }) => ({
          ...z,
          polygon: z.polygon.map(([px, py]) => [px / normW, py / normH]),
        })),
      }, { timeout: 60_000 });
      useStore.getState().loadCameras().catch(() => {});
      if (skipped > 0) {
        setSaveWarning(`${skipped} zone(s) skipped — draw a polygon with ≥ 3 points first.`);
      } else {
        onClose();
      }
    } catch (err: unknown) {
      setSaveError(getSaveErrorMessage(err, 'ROI save failed. Please try again.'));
    } finally {
      setSaving(false);
    }
  };

  const handleSaveTamper = async () => {
    if (!validateTamperSettings()) return;
    if (manualPoints.length > 0 && manualPoints.length < 3) {
      setSaveError('Select at least 3 valid tamper points.');
      return;
    }
    setSaving(true);
    setSaveError(null);
    setSaveWarning(null);
    try {
      const { normW, normH } = getNormalizedFrameSpace();
      await api.put(`/tamper/${camera.camera_id}/manual-points`, {
        points: manualPoints.map(([px, py]) => [px / normW, py / normH]),
        tamper_settings: tamperSettings,
        reference_frame: bgSnapshotRef.current?.toDataURL('image/jpeg', 0.92) || null,
      }, { timeout: 60_000 });
      useStore.getState().loadCameras().catch(() => {});
      onClose();
    } catch (err: unknown) {
      setSaveError(getSaveErrorMessage(err, 'Tamper save failed. Please try again.'));
    } finally {
      setSaving(false);
    }
  };

  const handleClearAll = async () => {
    setZones([]);
    setSelectedId(null);
    setSaving(true);
    setSaveError(null);
    try {
      // Call API directly — do NOT await loadCameras
      await api.delete(`/roi/${camera.camera_id}`);
      useStore.getState().loadCameras().catch(() => {});
      onClose();
    } catch (err: unknown) {
      const msg = (err as { response?: { data?: { error?: string } } })?.response?.data?.error
        ?? (err instanceof Error ? err.message : 'Failed to clear zones.');
      setSaveError(msg);
    } finally {
      setSaving(false);
    }
  };

  const selZoneIdx = zones.findIndex((z) => z.roi_id === selectedId);
  const selZone = selZoneIdx >= 0 ? zones[selZoneIdx] : null;

  const statusText = editingManualPoints
    ? manualPoints.length === 0
      ? 'Manual tamper points — click anywhere on the frame to place a point.'
      : `${manualPoints.length} manual tamper point(s) — drag to adjust, right-click to delete.`
    : !selectedId
    ? 'Select a zone from the list or add a new one.'
    : !editingPolygon
    ? 'View mode — click the pencil icon and choose "Edit ROI points" to modify.'
    : polygonClosed
    ? `${canvasPoints.length} pts — closed. Drag to adjust. Double-click to reopen.`
    : canvasPoints.length === 0
    ? 'Click on the frame to place the first point.'
    : canvasPoints.length < 3
    ? `${canvasPoints.length} pt${canvasPoints.length > 1 ? 's' : ''} — need >= 3, then double-click to close.`
    : `${canvasPoints.length} pts — double-click to close the polygon.`;

  return (
    <Dialog
      open={open}
      onClose={onClose}
      maxWidth="xl"
      fullWidth
      PaperProps={{ sx: {
        width: { xs: 'calc(100vw - 16px)', sm: 'calc(100vw - 32px)' },
        maxWidth: 1600,
        height: { xs: 'calc(100vh - 16px)', sm: '92vh' },
        maxHeight: { xs: 'calc(100vh - 16px)', sm: 'calc(100vh - 32px)' },
        display: 'flex',
        flexDirection: 'column',
        overflow: 'hidden',
      } }}
      TransitionProps={{ onEntered: () => drawCanvas() }}
    >
      <DialogTitle sx={{
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'space-between',
        px: { xs: 2, sm: 3 },
        py: { xs: 1.25, sm: 2 },
        flexShrink: 0,
      }}>
        <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, minWidth: 0 }}>
          <PolylineOutlined color="primary" />
          <Box component="span" sx={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
            ROI Editor — {camera.name}
          </Box>
        </Box>
        <IconButton onClick={onClose} size="small"><Close /></IconButton>
      </DialogTitle>

      <DialogContent sx={{
        p: { xs: 1, md: 0 },
        display: 'flex',
        flex: '1 1 auto',
        flexDirection: { xs: 'column', md: 'row' },
        gap: { xs: 1, md: 0 },
        overflow: { xs: 'auto', md: 'hidden' },
        minHeight: 0,
      }}>
        {/* â”€â”€ Left: Zone list â”€â”€ */}
        <Box sx={{
          width: { xs: '100%', md: 280 },
          minWidth: { md: 280 },
          maxHeight: { xs: 'none', md: 'none' },
          borderRight: { md: '1px solid' },
          border: { xs: '1px solid', md: 0 },
          borderBottom: { xs: '1px solid', md: 0 },
          borderColor: 'divider',
          borderRadius: { xs: 1, md: 0 },
          display: 'flex',
          flexDirection: 'column',
          overflow: { xs: 'visible', md: 'hidden' },
          flexShrink: 0,
        }}>
          <Box sx={{ px: 2, py: 1.5, borderBottom: '1px solid', borderColor: 'divider' }}>
            <Typography variant="subtitle2" fontWeight={700}>ROI Zones</Typography>
            <Typography variant="caption" color="text.secondary">
              Click zone to edit &nbsp;·&nbsp; Right-click point to delete
            </Typography>
          </Box>

          <Box sx={{ p: 1.5, borderBottom: '1px solid', borderColor: 'divider' }}>
            <Button
              startIcon={<Add />}
              onClick={() => {
                setEditingManualPoints((v) => !v);
                setEditingPolygon(false);
                setDragging(null);
                setHoveredPoint(null);
              }}
              fullWidth
              size="small"
              variant={editingManualPoints ? 'contained' : 'outlined'}
            >
              {editingManualPoints ? 'Done Manual Points' : 'Edit Manual Tamper Points'}
            </Button>
            <Box sx={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', mt: 1 }}>
              <Chip
                size="small"
                label={`${manualPoints.length} point${manualPoints.length === 1 ? '' : 's'}`}
                color={camera.tamper_detection_enabled ? 'primary' : 'default'}
                sx={{ height: 22, fontSize: '0.68rem' }}
              />
              <Button
                size="small"
                color="error"
                disabled={manualPoints.length === 0 || saving}
                onClick={() => setManualPoints([])}
              >
                Clear
              </Button>
            </Box>
            <Box sx={{
              display: 'grid',
              gridTemplateColumns: { xs: '1fr', sm: '1fr 1fr' },
              gap: 1,
              mt: 1.5,
            }}>
              {[
                ['PATCH_RADIUS', 'patch_radius', 1, 1],
                ['SEARCH_RADIUS', 'search_radius', 1, 1],
                ['MATCH_THRESHOLD', 'match_threshold', 0.01, 0],
                ['MOVED_DISTANCE_PIXELS', 'moved_distance_pixels', 1, 0],
                ['BAD_POINT_RATIO', 'bad_point_ratio', 0.01, 0],
                ['TAMPER_CONFIRM_FRAMES', 'tamper_confirm_frames', 1, 1],
                ['CLEAR_CONFIRM_FRAMES', 'clear_confirm_frames', 1, 1],
                ['CHECK_INTERVAL_SECONDS', 'check_interval_seconds', 0.01, 0.01],
              ].map(([label, key, step, min]) => (
                <Box key={key as string} sx={{ minWidth: 0 }}>
                  <Typography
                    component="label"
                    sx={{
                      display: 'block',
                      mb: 0.25,
                      color: 'text.secondary',
                      fontSize: '0.58rem',
                      fontWeight: 700,
                      lineHeight: 1.15,
                      overflowWrap: 'anywhere',
                    }}
                  >
                    {label}
                  </Typography>
                  <TextField
                    type="number"
                    size="small"
                    value={tamperSettings[key as keyof typeof tamperSettings]}
                    onChange={(e) => {
                      const raw = Number(e.target.value);
                      if (!Number.isFinite(raw)) return;
                      const isRatio = key === 'match_threshold' || key === 'bad_point_ratio';
                      const value = isRatio ? Math.min(1, Math.max(Number(min), raw)) : Math.max(Number(min), raw);
                      setTamperSettings((prev) => ({ ...prev, [key as string]: value }));
                    }}
                    inputProps={{ step, min }}
                    fullWidth
                  />
                </Box>
              ))}
            </Box>
          </Box>

          <Box sx={{ flex: 1, overflow: 'auto' }}>
            {zones.map((zone, idx) => (
              <Box key={zone.roi_id}>
                <Box
                  sx={{
                    borderLeft: `4px solid ${getZoneColor(idx)}`,
                    bgcolor: selectedId === zone.roi_id ? 'action.selected' : 'transparent',
                    px: 1.5,
                    pt: 1,
                    pb: 0.75,
                  }}
                >
                  {editingNameId === zone.roi_id ? (
                    /* ── Name-edit mode: TextField + confirm + cancel ── */
                    <Box sx={{ display: 'flex', alignItems: 'center', gap: 0.5, mb: 0.5 }}>
                      <TextField
                        value={editingNameVal}
                        onChange={(e) => setEditingNameVal(e.target.value)}
                        size="small"
                        variant="standard"
                        fullWidth
                        autoFocus
                        inputProps={{ style: { fontSize: '0.8rem', fontWeight: 600 } }}
                        onKeyDown={(e) => {
                          if (e.key === 'Enter' && editingNameVal.trim()) {
                            handleNameChange(zone.roi_id, editingNameVal.trim());
                            setEditingNameId(null);
                          }
                          if (e.key === 'Escape') setEditingNameId(null);
                        }}
                      />
                      <Tooltip title="Save name">
                        <span>
                          <IconButton
                            size="small"
                            color="primary"
                            disabled={!editingNameVal.trim()}
                            onClick={() => {
                              if (editingNameVal.trim()) {
                                handleNameChange(zone.roi_id, editingNameVal.trim());
                              }
                              setEditingNameId(null);
                            }}
                            sx={{ flexShrink: 0 }}
                          >
                            <Check sx={{ fontSize: 16 }} />
                          </IconButton>
                        </span>
                      </Tooltip>
                      <Tooltip title="Cancel">
                        <IconButton
                          size="small"
                          onClick={() => setEditingNameId(null)}
                          sx={{ flexShrink: 0 }}
                        >
                          <Close sx={{ fontSize: 16 }} />
                        </IconButton>
                      </Tooltip>
                    </Box>
                  ) : (
                    /* ── Normal mode: name label + single pencil menu + delete ── */
                    <Box sx={{ display: 'flex', alignItems: 'center', gap: 0.5, mb: 0.5 }}>
                      <Typography
                        variant="body2"
                        fontWeight={600}
                        sx={{
                          flex: 1,
                          fontSize: '0.8rem',
                          overflow: 'hidden',
                          textOverflow: 'ellipsis',
                          whiteSpace: 'nowrap',
                          py: 0.25,
                          color: selectedId === zone.roi_id ? 'primary.main' : 'text.primary',
                        }}
                        title={zone.name}
                      >
                        {zone.name}
                      </Typography>
                      <Tooltip title="Edit">
                        <IconButton
                          size="small"
                          color={selectedId === zone.roi_id ? 'primary' : 'default'}
                          onClick={(e) => setMenuAnchor({ el: e.currentTarget, id: zone.roi_id })}
                          sx={{ flexShrink: 0 }}
                        >
                          <Edit sx={{ fontSize: 15 }} />
                        </IconButton>
                      </Tooltip>
                      <Tooltip title="Delete zone">
                        <IconButton
                          size="small"
                          color="error"
                          onClick={() => void handleDeleteZone(zone.roi_id)}
                          sx={{ flexShrink: 0 }}
                        >
                          <Delete sx={{ fontSize: 15 }} />
                        </IconButton>
                      </Tooltip>
                    </Box>
                  )}

                  {/* Status row */}
                  <Box>
                    {zone.polygon.length < 3 && (
                      <Chip label="No polygon" size="small" sx={{ height: 18, fontSize: '0.6rem', mb: 0.5 }} color="warning" />
                    )}
                  </Box>
                </Box>
                <Divider />
              </Box>
            ))}
            {zones.length === 0 && (
              <Box sx={{ p: 2, textAlign: 'center' }}>
                <Typography variant="caption" color="text.secondary">No zones yet. Add one below.</Typography>
              </Box>
            )}
          </Box>

          {/* Add new zone form */}
          <Box sx={{ p: 1.5, borderTop: '1px solid', borderColor: 'divider' }}>
            {showNewForm ? (
              <Paper variant="outlined" sx={{ p: 1.5 }}>
                <TextField
                  label="Zone name"
                  value={newName}
                  onChange={(e) => setNewName(e.target.value)}
                  size="small"
                  fullWidth
                  sx={{ mb: 1 }}
                  autoFocus
                  onKeyDown={(e) => { if (e.key === 'Enter') handleAddZone(); if (e.key === 'Escape') setShowNewForm(false); }}
                />
                <Box sx={{ display: 'flex', gap: 1 }}>
                  <Button size="small" variant="contained" onClick={handleAddZone} disabled={!newName.trim()} fullWidth>
                    Start Drawing
                  </Button>
                  <Button size="small" onClick={() => setShowNewForm(false)}>Cancel</Button>
                </Box>
              </Paper>
            ) : (
              <Button
                startIcon={<Add />}
                onClick={() => setShowNewForm(true)}
                fullWidth
                size="small"
                variant="outlined"
              >
                Add New Zone
              </Button>
            )}
          </Box>
        </Box>

        {/* â”€â”€ Right: Canvas â”€â”€ */}
        <Box sx={{
          flex: 1,
          minWidth: 0,
          minHeight: { xs: 360, md: 0 },
          display: 'flex',
          flexDirection: 'column',
          overflow: 'hidden',
          border: { xs: '1px solid', md: 0 },
          borderColor: 'divider',
          borderRadius: { xs: 1, md: 0 },
        }}>
          <Box
            ref={canvasViewportRef}
            sx={{
              flex: 1,
              minHeight: { xs: 280, md: 0 },
              overflow: 'auto',
              bgcolor: '#0d0d1a',
              p: { xs: 1.5, sm: 2 },
              overscrollBehavior: 'contain',
            }}
          >
            <Box
              sx={{
                position: 'relative',
                width: `${canvasCssSize.w}px`,
                height: `${canvasCssSize.h}px`,
                mx: 'auto',
                bgcolor: '#0d0d1a',
                flex: '0 0 auto',
              }}
            >
              {/* Single canvas: copies live frame from grid img + draws ROI overlays */}
              <canvas
                ref={canvasRef}
                width={canvasCssSize.w}
                height={canvasCssSize.h}
                style={{
                  display: 'block',
                  width: `${canvasCssSize.w}px`,
                  height: `${canvasCssSize.h}px`,
                  cursor: getCursor(),
                  userSelect: 'none',
                  pointerEvents: 'auto',
                  touchAction: 'none',
                }}
                onMouseDown={handleMouseDown}
                onMouseMove={handleMouseMove}
                onMouseUp={handleMouseUp}
                onMouseLeave={handleMouseLeave}
                onDoubleClick={handleDoubleClick}
                onContextMenu={handleContextMenu}
              />
              {!imgLoaded && (
                <Box sx={{
                  position: 'absolute', inset: 0, display: 'flex',
                  flexDirection: 'column', alignItems: 'center', justifyContent: 'center',
                  bgcolor: '#0d0d1a', gap: 1.5, pointerEvents: 'none',
                }}>
                  <CircularProgress size={36} sx={{ color: '#f59e0b' }} />
                  <Typography variant="body2" color="text.secondary">Waiting for stream...</Typography>
                </Box>
              )}
            </Box>
          </Box>
          <Box sx={{ px: { xs: 1.5, sm: 2 }, py: 1, borderTop: '1px solid', borderColor: 'divider' }}>
            <Typography variant="caption" color="text.secondary">
              {editingManualPoints ? (
                <>
                  <strong>Click</strong> add manual point &nbsp;|&nbsp;
                  <strong>Drag</strong> move point &nbsp;|&nbsp;
                  <strong>Right-click</strong> delete point
                </>
              ) : (
                <>
                  <strong>Click</strong> add point &nbsp;|&nbsp;
                  <strong>Drag</strong> move point &nbsp;|&nbsp;
                  <strong>Double-click</strong> close/reopen &nbsp;|&nbsp;
                  <strong>Right-click</strong> delete point
                </>
              )}
              &nbsp;— {statusText}
            </Typography>
          </Box>
        </Box>
      </DialogContent>

      <DialogActions sx={{
        px: { xs: 1.5, sm: 3 },
        py: 1.5,
        borderTop: '1px solid',
        borderColor: 'divider',
        flexShrink: 0,
        flexDirection: { xs: 'column', sm: 'row' },
        alignItems: { xs: 'stretch', sm: 'center' },
        gap: 1,
        overflowX: 'auto',
      }}>
        <Button color="error" onClick={handleClearAll} disabled={saving} sx={{ flexShrink: 0 }}>
          Clear All Zones
        </Button>
        <Box sx={{ flex: { xs: '1 0 100%', sm: 1 }, display: { xs: 'none', sm: 'block' } }} />
        <Button onClick={onClose} disabled={saving} sx={{ flexShrink: 0 }}>Cancel</Button>
        <Button
          variant="outlined"
          startIcon={<Save />}
          onClick={handleSaveTamper}
          disabled={saving}
          sx={{ flexShrink: 0 }}
        >
          {saving ? 'Saving...' : 'Save Tamper'}
        </Button>
        <Button
          variant="contained"
          startIcon={<Save />}
          onClick={handleSaveRoi}
          disabled={saving}
          sx={{ flexShrink: 0 }}
        >
          {saving
            ? 'Saving...'
            : 'Save ROI'}
        </Button>
      </DialogActions>

      {/* Pencil dropdown menu */}
      <Menu
        anchorEl={menuAnchor?.el ?? null}
        open={!!menuAnchor}
        onClose={() => setMenuAnchor(null)}
        anchorOrigin={{ vertical: 'bottom', horizontal: 'right' }}
        transformOrigin={{ vertical: 'top', horizontal: 'right' }}
        slotProps={{ paper: { sx: { minWidth: 190 } } }}
      >
        <MenuItem
          onClick={() => {
            const id = menuAnchor!.id;
            setMenuAnchor(null);
            setEditingNameId(id);
            const z = zones.find((z) => z.roi_id === id);
            setEditingNameVal(z?.name ?? '');
          }}
        >
          <ListItemIcon><DriveFileRenameOutline fontSize="small" /></ListItemIcon>
          <ListItemText>Edit zone name</ListItemText>
        </MenuItem>
        <MenuItem
          onClick={() => {
            const id = menuAnchor!.id;
            setMenuAnchor(null);
            if (id !== selectedId) {
              handleSelectZone(id);
            } else {
              // Zone already selected — explicitly reload its polygon so the
              // canvas always shows the existing points instead of a blank slate.
              const z = zones.find((z) => z.roi_id === id);
              setCanvasPoints(z?.polygon ?? []);
              setPolygonClosed(!!(z?.polygon && z.polygon.length >= 3));
            }
            setEditingManualPoints(false);
            setEditingPolygon(true);
          }}
        >
          <ListItemIcon><Polyline fontSize="small" /></ListItemIcon>
          <ListItemText>Edit ROI points</ListItemText>
        </MenuItem>
      </Menu>

      {/* Save error snackbar */}
      <Snackbar open={!!saveError} autoHideDuration={6000} onClose={() => setSaveError(null)}
        anchorOrigin={{ vertical: 'bottom', horizontal: 'center' }}>
        <Alert severity="error" onClose={() => setSaveError(null)} sx={{ width: '100%' }}>
          {saveError}
        </Alert>
      </Snackbar>

      {/* Skipped-zones warning snackbar */}
      <Snackbar open={!!saveWarning} autoHideDuration={7000} onClose={() => setSaveWarning(null)}
        anchorOrigin={{ vertical: 'bottom', horizontal: 'center' }}>
        <Alert severity="warning" onClose={() => setSaveWarning(null)} sx={{ width: '100%' }}>
          {saveWarning}
        </Alert>
      </Snackbar>

    </Dialog>
  );
}
