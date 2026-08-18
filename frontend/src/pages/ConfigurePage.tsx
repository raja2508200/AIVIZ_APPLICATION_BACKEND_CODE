import { useEffect, useState } from 'react';
import { useTheme } from '@mui/material/styles';
import { useMediaQuery } from '@mui/material';
import {
  Box, Button, Typography, IconButton, Tooltip,
  Dialog, DialogTitle, DialogContent, DialogActions,
  TextField, MenuItem, Card, Alert, Chip, CircularProgress,
  FormControlLabel, Switch,
} from '@mui/material';
import { DataGrid, GridColDef } from '@mui/x-data-grid';
import {
  Add, Edit, Delete, CameraAlt, People, RestartAlt, Close,
  Visibility, VisibilityOff, Save, SettingsEthernet, Refresh,
} from '@mui/icons-material';
import { useStore } from '../store';
import api from '../api';
import type { User, Camera } from '../types';

// ── PLC Test Dialog ────────────────────────────────────────────────────────────
function PlcTestDialog({ cam, onClose }: { cam: Camera; onClose: () => void }) {
  const [coil, setCoil] = useState(cam.hd_alert_address || '');
  const [testing, setTesting] = useState(false);
  const [result, setResult] = useState<{ ok: boolean; message: string } | null>(null);

  const handleTest = async () => {
    setResult(null);
    setTesting(true);
    try {
      const res = await api.post('/plc/test', {
        plc_address: cam.plc_address,
        coil: Number(coil),
        pulse: true,
      });
      setResult({ ok: true, message: res.data.message });
    } catch (err: any) {
      const msg = err.response?.data?.error || err.response?.data?.message || 'Connection failed';
      setResult({ ok: false, message: msg });
    } finally {
      setTesting(false);
    }
  };

  return (
    <Dialog open onClose={onClose} maxWidth="xs" fullWidth>
      <DialogTitle sx={{ display: 'flex', alignItems: 'center', gap: 1 }}>
        <SettingsEthernet color="primary" />
        Test PLC — {cam.name}
      </DialogTitle>
      <DialogContent>
        <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
          PLC Address: <strong>{cam.plc_address || '—'}</strong>
        </Typography>
        <TextField
          label="Coil Address"
          value={coil}
          onChange={(e) => setCoil(e.target.value)}
          size="small"
          fullWidth
          type="number"
          helperText="Will pulse ON then OFF (1-second hold)"
          sx={{ mb: 2 }}
        />
        {result && (
          <Alert severity={result.ok ? 'success' : 'error'} sx={{ mt: 1 }}>
            {result.message}
          </Alert>
        )}
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose}>Close</Button>
        <Button
          variant="contained"
          onClick={() => { void handleTest(); }}
          disabled={testing || !cam.plc_address || coil === ''}
          startIcon={testing ? <CircularProgress size={16} color="inherit" /> : <SettingsEthernet />}
        >
          {testing ? 'Testing…' : 'Pulse Coil'}
        </Button>
      </DialogActions>
    </Dialog>
  );
}

const cameraModels = [
  { value: 'generic', label: 'Generic' },
  { value: 'wipro', label: 'Wipro (Onvif/UNV)' },
];

interface CameraForm {
  camera_type: string;
  camera_model: string;
  name: string;
  cam_username: string;
  cam_password: string;
  ip_address: string;
  port: string;
  stream: string;
  bay_name: string;
  plc_address: string;
  hd_alert_address: string;
  alarm_alert_address: string;
  camera_disconnection_alert: string;
  tamper_alert_address: string;
  tamper_detection_enabled: boolean;
}

const emptyCamForm: CameraForm = {
  camera_type: 'IP',
  camera_model: 'generic',
  name: '',
  cam_username: 'admin',
  cam_password: '',
  ip_address: '',
  port: '554',
  stream: '1',
  bay_name: '',
  plc_address: '',
  hd_alert_address: '',
  alarm_alert_address: '',
  camera_disconnection_alert: '',
  tamper_alert_address: '',
  tamper_detection_enabled: false,
};

export default function ConfigurePage() {
  const cameras = useStore((s) => s.cameras);
  const loadCameras = useStore((s) => s.loadCameras);
  const addCamera = useStore((s) => s.addCamera);
  const updateCamera = useStore((s) => s.updateCamera);
  const theme = useTheme();
  const isMobile = useMediaQuery(theme.breakpoints.down('sm'));
  const deleteCamera = useStore((s) => s.deleteCamera);
  const restartCamera = useStore((s) => s.restartCamera);

  const [camOpen, setCamOpen] = useState(false);
  const [editingCamId, setEditingCamId] = useState<string | null>(null);
  const [camForm, setCamForm] = useState<CameraForm>(emptyCamForm);
  const [showPw, setShowPw] = useState(false);
  const [camError, setCamError] = useState('');
  const [camSaving, setCamSaving] = useState(false);
  const [plcTestCam, setPlcTestCam] = useState<Camera | null>(null);
  const [heartbeatCoil, setHeartbeatCoil] = useState<string | null>(null);

  const plcPortFields = [
    { key: 'hd_alert_address', label: 'Human Detection' },
    { key: 'alarm_alert_address', label: 'Alarm' },
    { key: 'camera_disconnection_alert', label: 'Camera Disconnection' },
    { key: 'tamper_alert_address', label: 'Tamper' },
  ] as const;

  const duplicatePlcWarning = (key: (typeof plcPortFields)[number]['key']) => {
    const value = (camForm[key] || '').trim();
    if (!value) return '';
    const other = plcPortFields.find((field) => field.key !== key && (camForm[field.key] || '').trim() === value);
    return other ? `Already assigned for PLC ${other.label} Port` : '';
  };

  useEffect(() => {
    let cancelled = false;
    api.get('/plc/heartbeat-config')
      .then((res) => {
        if (cancelled) return;
        const coil = res.data?.heartbeat_coil;
        setHeartbeatCoil(coil === null || coil === undefined ? null : String(coil));
      })
      .catch(() => {
        if (!cancelled) setHeartbeatCoil(null);
      });
    return () => { cancelled = true; };
  }, []);

  const reservedPlcWarning = (key: (typeof plcPortFields)[number]['key']) =>
    heartbeatCoil && (camForm[key] || '').trim() === heartbeatCoil
      ? `Already assigned for PLC Heartbeat Coil ${heartbeatCoil}`
      : '';

  const plcFieldWarning = (key: (typeof plcPortFields)[number]['key']) =>
    reservedPlcWarning(key) || duplicatePlcWarning(key);

  const hasReservedPlcPort = plcPortFields.some((field) => reservedPlcWarning(field.key));

  // User management
  const [userOpen, setUserOpen] = useState(false);
  const [users, setUsers] = useState<User[]>([]);
  const [userFormOpen, setUserFormOpen] = useState(false);
  const [editingUser, setEditingUser] = useState<string | null>(null);
  const [userForm, setUserForm] = useState({ emp_name: '', emp_id: '', designation: '', username: '', password: '', access_type: 'user' });
  const [userError, setUserError] = useState('');
  const [userFormType, setUserFormType] = useState<'admin' | 'user'>('user');
  const [userTypeFilter, setUserTypeFilter] = useState<'' | 'admin' | 'user'>('');

  useEffect(() => {
    loadCameras();
  }, [loadCameras]);

  const loadUsers = async () => {
    try {
      const res = await api.get('/users');
      setUsers(res.data);
    } catch { }
  };

  // Camera columns
  const camColumns: GridColDef[] = [
    { field: 'bay_name', headerName: 'Cell Name', flex: 1 },
    { field: 'name', headerName: 'Machine Name', flex: 1 },
    { field: 'ip_address', headerName: 'IP Address', flex: 1 },
    { field: 'plc_address', headerName: 'PLC Address', flex: 1 },
    {
      field: 'plc_status',
      headerName: 'PLC Status',
      flex: 1,
      sortable: false,
      renderCell: (params) => {
        const cam = params.row;
        const hasPlc = !!cam.plc_address;
        if (!hasPlc) {
          return (
            <Chip
              size="small"
              label="Not configured"
              sx={{
                bgcolor: 'rgba(128,128,128,0.18)',
                color: 'text.secondary',
                fontSize: '0.7rem',
                border: '1px solid rgba(128,128,128,0.35)',
              }}
            />
          );
        }
        if (!cam.plc_connected) {
          return (
            <Chip
              size="small"
              label="Disconnected"
              sx={{
                bgcolor: 'rgba(158,158,158,0.15)',
                color: 'text.secondary',
                border: '1px solid grey',
                fontSize: '0.7rem',
              }}
            />
          );
        }
        return (
          <Box sx={{ display: 'flex', gap: 0.5, alignItems: 'center' }}>
            <Chip
              size="small"
              label="Connected"
              sx={{
                bgcolor: 'rgba(76,175,80,0.15)',
                color: 'success.main',
                border: '1px solid',
                borderColor: 'success.main',
                fontSize: '0.7rem',
              }}
            />
            {cam.plc_hd_coil != null && (
              <Chip
                size="small"
                label={`HD:${cam.plc_hd_coil} ${cam.plc_hd_active ? '● ON' : '○ OFF'}`}
                sx={{
                  bgcolor: cam.plc_hd_active ? 'rgba(211,47,47,0.15)' : 'rgba(76,175,80,0.1)',
                  color: cam.plc_hd_active ? 'error.main' : 'success.main',
                  border: '1px solid',
                  borderColor: cam.plc_hd_active ? 'error.main' : 'success.main',
                  fontSize: '0.68rem',
                  fontWeight: 600,
                }}
              />
            )}
          </Box>
        );
      },
    },
    {
      field: 'actions',
      headerName: 'Actions',
      flex: 1,
      sortable: false,
      renderCell: (params) => (
        <Box>
          <Tooltip title="Edit">
            <IconButton
              size="small"
              color="primary"
              onClick={() => {
                const cam = params.row;
                // Fetch full camera doc (including real password) from dedicated endpoint
                api.get(`/cameras/${cam.camera_id}`)
                  .then((res) => {
                    const c = res.data;
                    setCamForm({
                      camera_type: c.camera_type || 'IP',
                      camera_model: c.camera_model || 'generic',
                      name: c.name || '',
                      cam_username: c.cam_username || 'admin',
                      cam_password: c.cam_password || '',
                      ip_address: c.ip_address || '',
                      port: c.port || '554',
                      stream: c.stream || '1',
                      bay_name: c.bay_name || '',
                      plc_address: c.plc_address || '',
                      hd_alert_address: c.hd_alert_address || '',
                      alarm_alert_address: c.alarm_alert_address || '',
                      camera_disconnection_alert: c.camera_disconnection_alert || '',
                      tamper_alert_address: c.tamper_alert_address || '',
                      tamper_detection_enabled: !!c.tamper_detection_enabled,
                    });
                  })
                  .catch(() => {
                    // Fallback to row data without password
                    setCamForm({
                      camera_type: cam.camera_type || 'IP',
                      camera_model: cam.camera_model || 'generic',
                      name: cam.name || '',
                      cam_username: cam.cam_username || 'admin',
                      cam_password: '',
                      ip_address: cam.ip_address || '',
                      port: cam.port || '554',
                      stream: cam.stream || '1',
                      bay_name: cam.bay_name || '',
                      plc_address: cam.plc_address || '',
                      hd_alert_address: cam.hd_alert_address || '',
                      alarm_alert_address: cam.alarm_alert_address || '',
                      camera_disconnection_alert: cam.camera_disconnection_alert || '',
                      tamper_alert_address: cam.tamper_alert_address || '',
                      tamper_detection_enabled: !!cam.tamper_detection_enabled,
                    });
                  });
                setEditingCamId(cam.camera_id);
                setCamOpen(true);
              }}
            >
              <Edit fontSize="small" />
            </IconButton>
          </Tooltip>
          <Tooltip title="Delete">
            <IconButton
              size="small"
              color="error"
              onClick={() => {
                if (window.confirm(`Delete camera "${params.row.name}"?`)) {
                  deleteCamera(params.row.camera_id);
                }
              }}
            >
              <Delete fontSize="small" />
            </IconButton>
          </Tooltip>
          {/* {params.row.plc_address && (
            <Tooltip title="Test PLC">
              <IconButton
                size="small"
                sx={{ color: 'primary.main' }}
                onClick={() => setPlcTestCam(params.row as Camera)}
              >
                <SettingsEthernet fontSize="small" />
              </IconButton>
            </Tooltip>
          )} */}
        </Box>
      ),
    },
  ];

  const handleSaveCamera = async () => {
    setCamError('');
    if (!camForm.name.trim()) { setCamError('Name required'); return; }
    if (!camForm.ip_address.trim()) { setCamError('IP address required'); return; }
    if (!camForm.plc_address.trim()) { setCamError('PLC Address required'); return; }
    if (!camForm.hd_alert_address.trim()) { setCamError('Human Detection Alert Port Address required'); return; }
    if (hasReservedPlcPort) { setCamError(`PLC Heartbeat Coil ${heartbeatCoil} is reserved.`); return; }

    // Client-side duplicate guard (same IP, port is always 554)
    const isDuplicate = cameras.some(
      (c) =>
        c.camera_id !== editingCamId &&
        c.ip_address === camForm.ip_address.trim(),
    );
    if (isDuplicate) {
      setCamError(`A camera with IP ${camForm.ip_address} already exists.`);
      return;
    }

    // Duplicate guard: same camera name cannot appear twice in the same cell
    const cellName = camForm.bay_name.trim();
    if (cellName) {
      const camNameInCell = cameras.some(
        (c) =>
          c.camera_id !== editingCamId &&
          (c.bay_name || '').trim().toLowerCase() === cellName.toLowerCase() &&
          (c.name || '').trim().toLowerCase() === camForm.name.trim().toLowerCase(),
      );
      if (camNameInCell) {
        setCamError(`Camera "${camForm.name}" already exists in cell "${cellName}".`);
        return;
      }
    }

    setCamSaving(true);
    try {
      if (editingCamId) {
        await updateCamera(editingCamId, camForm);
      } else {
        await addCamera(camForm);
      }

      setCamOpen(false);
      setCamForm(emptyCamForm);
      setEditingCamId(null);
    } catch (err: any) {
      setCamError(err.response?.data?.error || 'Failed to save');
    } finally {
      setCamSaving(false);
    }
  };

  const handleSaveUser = async () => {
    setUserError('');
    if (!userForm.emp_name || !userForm.username || !userForm.password) {
      setUserError('Name, username, and password required');
      return;
    }
    try {
      if (editingUser) {
        await api.put(`/users/${editingUser}`, { ...userForm, access_type: userFormType });
      } else {
        await api.post('/users', { ...userForm, access_type: userFormType });
      }
      setUserFormOpen(false);
      setUserForm({ emp_name: '', emp_id: '', designation: '', username: '', password: '', access_type: 'user' });
      setEditingUser(null);
      loadUsers();
    } catch (err: any) {
      setUserError(err.response?.data?.error || 'Failed to save');
    }
  };

  const userColumns: GridColDef[] = [
    { field: 'emp_name', headerName: 'Emp_Name', flex: 1 },
    { field: 'emp_id', headerName: 'Emp ID', flex: 0.7 },
    { field: 'designation', headerName: 'Emp Designation', flex: 1 },
    { field: 'username', headerName: 'Username', flex: 1 },
    { field: 'access_type', headerName: 'Access Type', flex: 0.8 },
    {
      field: 'actions',
      headerName: 'Actions',
      width: 120,
      sortable: false,
      renderCell: (params) => (
        <Box>
          <Tooltip title="Edit">
            <IconButton
              size="small"
              color="primary"
              onClick={() => {
                setUserForm({
                  emp_name: params.row.emp_name || '',
                  emp_id: params.row.emp_id || '',
                  designation: params.row.designation || '',
                  username: params.row.username || '',
                  password: '',
                  access_type: params.row.access_type || 'user',
                });
                setUserFormType(params.row.access_type || 'user');
                setEditingUser(params.row.username);
                setUserFormOpen(true);
              }}
            >
              <Edit fontSize="small" />
            </IconButton>
          </Tooltip>
          <Tooltip title="Delete">
            <IconButton
              size="small"
              color="error"
              onClick={async () => {
                if (window.confirm(`Delete user "${params.row.username}"?`)) {
                  await api.delete(`/users/${params.row.username}`);
                  loadUsers();
                }
              }}
            >
              <Delete fontSize="small" />
            </IconButton>
          </Tooltip>
        </Box>
      ),
    },
  ];

  return (
    <Box>
      <Box sx={{ display: 'flex', justifyContent: 'flex-end', mb: 2, gap: 2, flexWrap: 'wrap' }}>
        <Button
          variant="outlined"
          startIcon={<CameraAlt />}
          onClick={() => {
            setCamForm(emptyCamForm);
            setEditingCamId(null);
            setCamOpen(true);
          }}
        >
          ADD CAMERA
        </Button>
        <Button
          variant="outlined"
          startIcon={<People />}
          onClick={() => {
            loadUsers();
            setUserOpen(true);
          }}
        >
          USER MANAGEMENT
        </Button>
        <Button
          variant="contained"
          color="warning"
          startIcon={<Refresh />}
          onClick={() => window.location.reload()}
        >
          REFRESH
        </Button>
      </Box>

      <Card sx={{ p: 0 }}>
        <DataGrid
          rows={cameras}
          columns={camColumns}
          getRowId={(row) => row.camera_id}
          pageSizeOptions={[10, 20, 50]}
          initialState={{ pagination: { paginationModel: { pageSize: 10 } } }}
          autoHeight
          disableRowSelectionOnClick
          sx={{
            border: 0,
            '& .MuiDataGrid-cell': { borderRight: 'none' },
            '& .MuiDataGrid-columnHeader': { borderRight: 'none' },
          }}
        />
      </Card>

      {/* <Box sx={{ display: 'flex', justifyContent: 'flex-end', mt: 2 }}>
        <Button
          variant="outlined"
          startIcon={<RestartAlt />}
          onClick={() => cameras.forEach((c) => restartCamera(c.camera_id))}
        >
          RESTART ALL
        </Button>
      </Box> */}

      {/* PLC Test Dialog
      {plcTestCam && (
        <PlcTestDialog cam={plcTestCam} onClose={() => setPlcTestCam(null)} />
      )} */}

      {/* Add/Edit Camera Dialog */}
      <Dialog open={camOpen} onClose={() => setCamOpen(false)} maxWidth="sm" fullWidth fullScreen={isMobile}>
        <DialogTitle
          sx={{
            background: 'linear-gradient(135deg, #d97706, #f59e0b)',
            color: '#0c0e14',
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
          }}
        >
          {editingCamId ? 'Edit Camera' : 'Add Camera'}
          <IconButton onClick={() => setCamOpen(false)} sx={{ color: '#0c0e14' }}>
            <Close />
          </IconButton>
        </DialogTitle>
        <DialogContent sx={{ pt: '16px !important' }}>
          {camError && <Alert severity="error" sx={{ mb: 2 }}>{camError}</Alert>}
          <Box sx={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 2 }}>
            <TextField
              label="Cell Name"
              value={camForm.bay_name}
              onChange={(e) => setCamForm({ ...camForm, bay_name: e.target.value })}
              fullWidth
              required
            />
            <TextField
              label="Camera Name"
              value={camForm.name}
              onChange={(e) => setCamForm({ ...camForm, name: e.target.value })}
              fullWidth
              required
            />
            <TextField
              label="Username"
              value={camForm.cam_username}
              onChange={(e) => setCamForm({ ...camForm, cam_username: e.target.value })}
              fullWidth
              required
            />
            <TextField
              label="Password"
              type={showPw ? 'text' : 'password'}
              value={camForm.cam_password}
              onChange={(e) => setCamForm({ ...camForm, cam_password: e.target.value })}
              fullWidth
              required={!editingCamId}
              helperText={editingCamId ? 'Leave blank to keep current password' : ''}
              InputProps={{
                endAdornment: (
                  <IconButton onClick={() => setShowPw(!showPw)} edge="end" size="small">
                    {showPw ? <VisibilityOff /> : <Visibility />}
                  </IconButton>
                ),
              }}
            />
            <TextField
              label="IP Address"
              value={camForm.ip_address}
              onChange={(e) => setCamForm({ ...camForm, ip_address: e.target.value })}
              fullWidth
              required
            />
            {camForm.stream !== '__manual__' && ['1', '2'].includes(camForm.stream) ? (
              <TextField
                select
                label="Stream"
                value={camForm.stream}
                onChange={(e) => {
                  if (e.target.value === '__manual__') {
                    setCamForm({ ...camForm, stream: '' });
                  } else {
                    setCamForm({ ...camForm, stream: e.target.value });
                  }
                }}
                fullWidth
                required
              >
                <MenuItem value="1">1</MenuItem>
                <MenuItem value="2">2</MenuItem>
                <MenuItem value="__manual__">Enter manually</MenuItem>
              </TextField>
            ) : (
              <TextField
                label="Stream (manual)"
                value={camForm.stream}
                onChange={(e) => setCamForm({ ...camForm, stream: e.target.value })}
                fullWidth
                required
                helperText={
                  <span
                    style={{ cursor: 'pointer', color: '#1565c0' }}
                    onClick={() => setCamForm({ ...camForm, stream: '1' })}
                  >
                    ← Back to dropdown
                  </span>
                }
              />
            )}
            <TextField
              label="PLC Address"
              value={camForm.plc_address}
              onChange={(e) => setCamForm({ ...camForm, plc_address: e.target.value })}
              fullWidth
              required
            />
            <TextField
              label="Human Detection Alert Port Address"
              value={camForm.hd_alert_address}
              onChange={(e) => setCamForm({ ...camForm, hd_alert_address: e.target.value })}
              fullWidth
              required
              error={!!plcFieldWarning('hd_alert_address')}
              helperText={plcFieldWarning('hd_alert_address')}
            />
            <TextField
              label="Alarm Alert Port Address"
              value={camForm.alarm_alert_address}
              onChange={(e) => setCamForm({ ...camForm, alarm_alert_address: e.target.value })}
              fullWidth
              error={!!plcFieldWarning('alarm_alert_address')}
              helperText={plcFieldWarning('alarm_alert_address')}
            />
            <TextField
              label="Camera Disconnection Alert Port Address"
              value={camForm.camera_disconnection_alert}
              onChange={(e) => setCamForm({ ...camForm, camera_disconnection_alert: e.target.value })}
              fullWidth
              error={!!plcFieldWarning('camera_disconnection_alert')}
              helperText={plcFieldWarning('camera_disconnection_alert')}
            />
            <TextField
              label="Tamper Alert Port Address"
              value={camForm.tamper_alert_address}
              onChange={(e) => setCamForm({ ...camForm, tamper_alert_address: e.target.value })}
              fullWidth
              error={!!plcFieldWarning('tamper_alert_address')}
              helperText={plcFieldWarning('tamper_alert_address')}
            />
            <FormControlLabel
              control={
                <Switch
                  checked={camForm.tamper_detection_enabled}
                  onChange={(e) => setCamForm({ ...camForm, tamper_detection_enabled: e.target.checked })}
                />
              }
              label="Tamper Detection"
            />
          </Box>
        </DialogContent>
        <DialogActions sx={{ p: 2 }}>
          <Button onClick={() => setCamOpen(false)}>Cancel</Button>
          <Button
            variant="contained"
            startIcon={<Save />}
            onClick={handleSaveCamera}
            disabled={camSaving || hasReservedPlcPort}
          >
            {camSaving ? 'Saving...' : 'SAVE'}
          </Button>
        </DialogActions>
      </Dialog>

      {/* User Management Dialog */}
      <Dialog open={userOpen} onClose={() => setUserOpen(false)} maxWidth="md" fullWidth fullScreen={isMobile}>
        <DialogTitle
          sx={{
            background: 'linear-gradient(135deg, #d97706, #f59e0b)',
            color: '#0c0e14',
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
          }}
        >
          User Management
          <IconButton onClick={() => setUserOpen(false)} sx={{ color: '#0c0e14' }}>
            <Close />
          </IconButton>
        </DialogTitle>
        <DialogContent sx={{ pt: '16px !important' }}>
          <Box sx={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', mb: 2, gap: 1, flexWrap: 'wrap' }}>
            <TextField
              select
              label="Filter by Type"
              value={userTypeFilter}
              onChange={(e) => setUserTypeFilter(e.target.value as '' | 'admin' | 'user')}
              size="small"
              sx={{ minWidth: 150 }}
            >
              <MenuItem value="">All Users</MenuItem>
              <MenuItem value="admin">Admin</MenuItem>
              <MenuItem value="user">User</MenuItem>
            </TextField>
            <Box sx={{ display: 'flex', gap: 1 }}>
            <Button
              variant="outlined"
              startIcon={<Add />}
              onClick={() => {
                setUserForm({ emp_name: '', emp_id: '', designation: '', username: '', password: '', access_type: 'admin' });
                setUserFormType('admin');
                setEditingUser(null);
                setUserFormOpen(true);
              }}
            >
              ADD ADMIN
            </Button>
            <Button
              variant="outlined"
              startIcon={<Add />}
              onClick={() => {
                setUserForm({ emp_name: '', emp_id: '', designation: '', username: '', password: '', access_type: 'user' });
                setUserFormType('user');
                setEditingUser(null);
                setUserFormOpen(true);
              }}
            >
              ADD USER
            </Button>
            </Box>
          </Box>
          <DataGrid
            rows={userTypeFilter ? users.filter((u) => u.access_type === userTypeFilter) : users}
            columns={userColumns}
            getRowId={(row) => row.username}
            pageSizeOptions={[5, 10]}
            initialState={{ pagination: { paginationModel: { pageSize: 5 } } }}
            autoHeight
            disableRowSelectionOnClick
            sx={{ border: 0 }}
          />
        </DialogContent>
      </Dialog>

      {/* Add/Edit User Dialog */}
      <Dialog open={userFormOpen} onClose={() => setUserFormOpen(false)} maxWidth="xs" fullWidth fullScreen={isMobile}>
        <DialogTitle
          sx={{
            background: 'linear-gradient(135deg, #d97706, #f59e0b)',
            color: '#0c0e14',
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
          }}
        >
          {editingUser ? 'Edit User' : `Add ${userFormType === 'admin' ? 'Admin' : 'User'}`}
          <IconButton onClick={() => setUserFormOpen(false)} sx={{ color: '#0c0e14' }}>
            <Close />
          </IconButton>
        </DialogTitle>
        <DialogContent sx={{ pt: '16px !important' }}>
          {userError && <Alert severity="error" sx={{ mb: 2 }}>{userError}</Alert>}
          <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', sm: '1fr 1fr' }, gap: 2 }}>
            <TextField
              label="Name"
              value={userForm.emp_name}
              onChange={(e) => setUserForm({ ...userForm, emp_name: e.target.value })}
              fullWidth
              required
            />
            <TextField
              label="Emp ID"
              value={userForm.emp_id}
              onChange={(e) => setUserForm({ ...userForm, emp_id: e.target.value })}
              fullWidth
            />
            <TextField
              label="Designation"
              value={userForm.designation}
              onChange={(e) => setUserForm({ ...userForm, designation: e.target.value })}
              fullWidth
            />
            <TextField
              label="User Name"
              value={userForm.username}
              onChange={(e) => setUserForm({ ...userForm, username: e.target.value })}
              fullWidth
              required
              disabled={!!editingUser}
            />
            <TextField
              label="Password"
              type={showPw ? 'text' : 'password'}
              value={userForm.password}
              onChange={(e) => setUserForm({ ...userForm, password: e.target.value })}
              fullWidth
              required={!editingUser}
              helperText={editingUser ? 'Leave blank to keep current' : ''}
              InputProps={{
                endAdornment: (
                  <IconButton onClick={() => setShowPw(!showPw)} edge="end" size="small">
                    {showPw ? <VisibilityOff /> : <Visibility />}
                  </IconButton>
                ),
              }}
            />
          </Box>
        </DialogContent>
        <DialogActions sx={{ p: 2 }}>
          <Button onClick={() => setUserFormOpen(false)}>Cancel</Button>
          <Button variant="contained" startIcon={<Save />} onClick={handleSaveUser}>
            CREATE
          </Button>
        </DialogActions>
      </Dialog>
    </Box>
  );
}
