import { useEffect, useState, useMemo, useRef } from 'react';
import { useTheme } from '@mui/material/styles';
import { useMediaQuery } from '@mui/material';
import {
  Box, Card, Typography, TextField, Button, Switch, FormControlLabel,
  MenuItem, Chip, Dialog, DialogContent, IconButton, Fade, Menu,
} from '@mui/material';
import { DataGrid, GridColDef } from '@mui/x-data-grid';
import { FilterList, Download, Close, Image as ImageIcon, Person } from '@mui/icons-material';
import dayjs from 'dayjs';
import api from '../api';
import { apiUrl } from '../runtimeConfig';
import { useStore } from '../store';
import type { DetectionLog } from '../types';

// pywebview JS-bridge types (available only in the frozen/desktop app)
declare global {
  interface Window {
    pywebview?: {
      api: {
        save_export: (
          fmt: string,
          from_date: string,
          to_date: string,
          camera_id: string,
          bay: string,
          zone: string,
          token: string,
        ) => Promise<{ ok: boolean; path?: string; error?: string }>;
      };
    };
  }
}

export default function ReportsPage() {
  const cameras = useStore((s) => s.cameras);
  const loadCameras = useStore((s) => s.loadCameras);
  const token = useStore((s) => s.auth.token);
  const theme = useTheme();
  const isMobile = useMediaQuery(theme.breakpoints.down('sm'));

const snapshotUrl = (filename: string) =>
  apiUrl(`/snapshots/${encodeURIComponent(filename).replace(/%2F/g, "/")}?token=${token ?? ''}`);

  // ── filters ────────────────────────────────────────────────────────────
  const [fromDate, setFromDate] = useState(dayjs().format('YYYY-MM-DD'));
  const [toDate,   setToDate]   = useState(dayjs().format('YYYY-MM-DD'));
  const [bay,      setBay]      = useState('');
  const [cameraId, setCameraId] = useState('');
  const [zone,     setZone]     = useState('');
  const [imageLog, setImageLog] = useState(() => sessionStorage.getItem('imageLog') !== 'false');

  // ── data ───────────────────────────────────────────────────────────────
  const [logs,     setLogs]     = useState<DetectionLog[]>([]);
  const [total,    setTotal]    = useState(0);
  const [page,     setPage]     = useState(0);
  const [pageSize, setPageSize] = useState(10);
  const [loading,  setLoading]  = useState(false);
  const [previewImage, setPreviewImage] = useState<string | null>(null);
  const [exportAnchor, setExportAnchor] = useState<null | HTMLElement>(null);

  // Unique bay names from camera list for the dropdown
  const bayOptions = useMemo(
    () => Array.from(new Set(cameras.map((c) => c.bay_name).filter(Boolean))),
    [cameras],
  );

  // Cameras filtered by the selected bay
  const filteredCameras = useMemo(
    () => (bay ? cameras.filter((c) => c.bay_name === bay) : cameras),
    [cameras, bay],
  );

  // Zone names derived from the selected camera, or selected bay, or all cameras
  const zoneOptions = useMemo(() => {
    const sourceCams = cameraId
      ? cameras.filter((c) => c.camera_id === cameraId)
      : bay
        ? cameras.filter((c) => c.bay_name === bay)
        : cameras;
    return Array.from(
      new Set(sourceCams.flatMap((c) => (c.roi_zones ?? []).map((z) => z.name)).filter(Boolean)),
    );
  }, [cameras, cameraId, bay]);

  useEffect(() => { loadCameras(); }, [loadCameras]);

  const fetchReports = async (targetPage = page) => {
    setLoading(true);
    try {
      const params: Record<string, string | number> = {
        page: targetPage + 1,
        limit: pageSize,
        from_date: fromDate,
        to_date: toDate,
      };
      if (cameraId)      params.camera_id      = cameraId;
      if (bay)           params.bay            = bay;
      if (zone)          params.zone           = zone;
      const res = await api.get('/reports', { params });
      setLogs(res.data.logs);
      setTotal(res.data.total);
    } catch {
      setLogs([]);
    } finally {
      setLoading(false);
    }
  };

  // Fetch whenever page or pageSize changes (covers both pagination and date-range filter)
  useEffect(() => { fetchReports(page); }, [page, pageSize]);

  // Auto-fetch on dropdown selection changes (skip the very first render)
  const isFirstRender = useRef(true);
  useEffect(() => {
    if (isFirstRender.current) { isFirstRender.current = false; return; }
    if (page !== 0) setPage(0); // triggers the page effect above
    else fetchReports(0);
  }, [bay, cameraId, zone]);

  // Date-range filter still uses the explicit button
  const handleFilter = () => {
    if (page !== 0) setPage(0);
    else fetchReports(0);
  };

  // ── cascade helpers ────────────────────────────────────────────────────
  const handleBayChange = (newBay: string) => {
    setBay(newBay);
    // Clear camera if it no longer belongs to the new bay
    if (newBay && cameraId) {
      const cam = cameras.find((c) => c.camera_id === cameraId);
      if (cam && cam.bay_name !== newBay) setCameraId('');
    }
    setZone('');
  };

  const handleCameraChange = (newCameraId: string) => {
    setCameraId(newCameraId);
    if (newCameraId) {
      const cam = cameras.find((c) => c.camera_id === newCameraId);
      if (cam?.bay_name) setBay(cam.bay_name);
    }
    setZone('');
  };

  const handleExportAs = async (format: 'csv' | 'pdf') => {
    setExportAnchor(null);

    // Frozen / desktop mode → native Save-As dialog via pywebview bridge
    if (window.pywebview?.api) {
      const result = await window.pywebview.api.save_export(
        format,
        fromDate,
        toDate,
        cameraId,
        bay,
        zone,
        token ?? '',
      );
      if (!result.ok && result.error !== 'cancelled') {
        console.error('Export failed:', result.error);
      }
      return;
    }

    // Browser mode → trigger download via anchor tag
    const params = new URLSearchParams();
    params.set('format', format);
    params.set('from_date', fromDate);
    params.set('to_date', toDate);
    if (cameraId) params.set('camera_id', cameraId);
    if (bay)           params.set('bay', bay);
    if (zone)          params.set('zone', zone);
    params.set('token', token ?? '');
    const a = document.createElement('a');
    a.href = apiUrl(`/reports/export?${params.toString()}`);
    a.download = `report_${fromDate}_${toDate}.${format}`;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
  };

  // ── columns ────────────────────────────────────────────────────────────
  const columns: GridColDef[] = [
    {
      field: 'date',
      headerName: 'Date',
      flex: 0.85,
      valueGetter: (params) => dayjs(params.row.timestamp).format('DD-MM-YYYY'),
    },
    {
      field: 'time',
      headerName: 'Time',
      flex: 0.75,
      valueGetter: (params) => dayjs(params.row.timestamp).format('HH:mm:ss'),
    },
    {
      field: 'bay_name',
      headerName: 'Bay',
      flex: 0.85,
      valueGetter: (params) => params.row.bay_name || '—',
      hideable: true,
    },
    {
      field: 'camera_name',
      headerName: 'Camera',
      flex: 1,
    },
    {
      field: 'roi_name',
      headerName: 'Zone',
      flex: 1,
      valueGetter: (params) => params.row.roi_name || '\u2014',
      hideable: true,
    },
    {
      field: 'violation',
      headerName: 'Violation',
      flex: 1.5,
      sortable: false,
      renderCell: () => (
        <Box sx={{ display: 'flex', flexWrap: 'wrap', gap: 0.4, py: 0.5, alignItems: 'center' }}>
          <Chip
            icon={<Person sx={{ fontSize: '14px !important' }} />}
            label="Human Detected"
            size="small"
            color="error"
            sx={{ fontSize: '0.68rem' }}
          />
        </Box>
      ),
    },
  ];

  if (imageLog) {
    columns.push({
      field: 'snapshot',
      headerName: 'Image',
      flex: 0.55,
      sortable: false,
      renderCell: (params) =>
        params.value ? (
          <IconButton size="small" onClick={() => setPreviewImage(snapshotUrl(params.value))}>
            <ImageIcon color="primary" />
          </IconButton>
        ) : (
          <Typography variant="caption" color="text.disabled">—</Typography>
        ),
    });
  }

  return (
    <Box>
      {/* ── Filters ── */}
      <Card sx={{ mb: 2, p: 2 }}>
        <Box sx={{ display: 'flex', gap: 2, flexWrap: 'wrap', alignItems: 'center' }}>
          <TextField
            label="From Date" type="date" value={fromDate}
            onChange={(e) => setFromDate(e.target.value)}
            size="small" InputLabelProps={{ shrink: true }} sx={{ minWidth: 148, flex: { xs: 1, sm: 'none' } }}
          />
          <TextField
            label="To Date" type="date" value={toDate}
            onChange={(e) => setToDate(e.target.value)}
            size="small" InputLabelProps={{ shrink: true }} sx={{ minWidth: 148, flex: { xs: 1, sm: 'none' } }}
          />
          <TextField
            select label="Bay" value={bay}
            onChange={(e) => handleBayChange(e.target.value)}
            size="small" sx={{ minWidth: 130 }}
          >
            <MenuItem value="">All Bays</MenuItem>
            {bayOptions.map((b) => <MenuItem key={b} value={b}>{b}</MenuItem>)}
          </TextField>
          <TextField
            select label="Camera" value={cameraId}
            onChange={(e) => handleCameraChange(e.target.value)}
            size="small" sx={{ minWidth: 160 }}
          >
            <MenuItem value="">All Cameras</MenuItem>
            {filteredCameras.map((c) => (
              <MenuItem key={c.camera_id} value={c.camera_id}>{c.name}</MenuItem>
            ))}
          </TextField>
          <TextField
            select label="Zone" value={zone}
            onChange={(e) => setZone(e.target.value)}
            size="small" sx={{ minWidth: 140 }}
          >
            <MenuItem value="">All Zones</MenuItem>
            {zoneOptions.map((z) => <MenuItem key={z} value={z}>{z}</MenuItem>)}
          </TextField>
          <FormControlLabel
            control={
              <Switch
                checked={imageLog}
                onChange={(e) => {
                  const enabled = e.target.checked;
                  setImageLog(enabled);
                  sessionStorage.setItem('imageLog', String(enabled));
                  api.post('/settings/image-log', { enabled }).catch(() => {});
                }}
              />
            }
            label="Image Log"
          />
        </Box>
      </Card>

      <Box sx={{ display: 'flex', justifyContent: 'flex-end', mb: 2, gap: 2, flexWrap: 'wrap' }}>
        <Button variant="outlined" startIcon={<FilterList />} onClick={handleFilter}>
          FILTER
        </Button>
        <Button
          variant="outlined"
          startIcon={<Download />}
          onClick={(e) => setExportAnchor(e.currentTarget)}
        >
          EXPORT DATA
        </Button>
        <Menu
          anchorEl={exportAnchor}
          open={Boolean(exportAnchor)}
          onClose={() => setExportAnchor(null)}
        >
          <MenuItem onClick={() => handleExportAs('csv')}>Export as CSV</MenuItem>
          <MenuItem onClick={() => handleExportAs('pdf')}>Export as PDF</MenuItem>
        </Menu>
      </Box>

      <Fade in timeout={400}>
        <Card sx={{ p: 0 }}>
          <DataGrid
            rows={logs}
            columns={columns}
            getRowId={(row) => `${row.timestamp}-${row.camera_id}-${row.roi_id ?? ''}`}
            rowCount={total}
            paginationMode="server"
            paginationModel={{ page, pageSize }}
            onPaginationModelChange={(model) => {
              setPage(model.page);
              setPageSize(model.pageSize);
            }}
            pageSizeOptions={[5, 10, 20, 50]}
            loading={loading}
            autoHeight
            getRowHeight={() => 'auto'}
            disableRowSelectionOnClick
            columnVisibilityModel={isMobile ? { bay_name: false, roi_name: false } : {}}
            sx={{
              border: 0,
              '& .MuiDataGrid-cell': {
                borderColor: 'divider',
                py: 0.75,
                alignItems: 'center',
              },
            }}
          />
        </Card>
      </Fade>

      {/* Image Preview Dialog */}
      <Dialog open={!!previewImage} onClose={() => setPreviewImage(null)} maxWidth="md" fullScreen={isMobile}>
        <DialogContent sx={{ p: 0, position: 'relative' }}>
          <IconButton
            onClick={() => setPreviewImage(null)}
            sx={{ position: 'absolute', top: 8, right: 8, bgcolor: 'rgba(0,0,0,0.5)', color: 'white' }}
          >
            <Close />
          </IconButton>
          {previewImage && (
            <img
              src={previewImage}
              alt="Detection snapshot"
              style={{ maxWidth: '100%', maxHeight: '80vh', display: 'block' }}
            />
          )}
        </DialogContent>
      </Dialog>
    </Box>
  );
}
