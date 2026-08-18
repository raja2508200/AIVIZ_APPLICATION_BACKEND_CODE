import { useEffect, useState, useMemo } from 'react';
import {
  Box, Card, Typography, MenuItem, TextField, Button, Skeleton,
} from '@mui/material';
import { FilterList, Clear } from '@mui/icons-material';
import {
  LineChart, Line, XAxis, YAxis, CartesianGrid, Tooltip as RTooltip,
  ResponsiveContainer, BarChart, Bar, Legend,
  PieChart, Pie, Cell,
} from 'recharts';
import api from '../api';
import { useStore } from '../store';
import type { AnalyticsData } from '../types';

const PALETTE = ['#f59e0b', '#ef4444', '#10b981', '#f97316', '#8b5cf6', '#ec4899', '#14b8a6', '#a3e635'];

const periodOptions = [
  { value: 'today', label: 'Today' },
  { value: 'week',  label: 'This Week' },
  { value: 'month', label: 'This Month' },
  { value: 'year',  label: 'Past 12 Months' },
];

/** Generate every calendar date (YYYY-MM-DD) between start and end inclusive. */
function getDateRange(start: string, end: string): string[] {
  if (!start || !end) return [];
  const dates: string[] = [];
  const cur  = new Date(start + 'T00:00:00');
  const last = new Date(end   + 'T00:00:00');
  if (cur > last) return [];
  while (cur <= last && dates.length < 400) {   // 400 day cap
    const yyyy = cur.getFullYear();
    const mm   = String(cur.getMonth() + 1).padStart(2, '0');
    const dd   = String(cur.getDate()).padStart(2, '0');
    dates.push(`${yyyy}-${mm}-${dd}`);
    cur.setDate(cur.getDate() + 1);
  }
  return dates;
}

/** Generate every YYYY-MM label between start and end inclusive. */
function getMonthRange(start: string, end: string): string[] {
  if (!start || !end) return [];
  const months: string[] = [];
  const s = new Date(start + 'T00:00:00');
  const e = new Date(end   + 'T00:00:00');
  let y = s.getFullYear(), m = s.getMonth();
  const ey = e.getFullYear(), em = e.getMonth();
  while (y < ey || (y === ey && m <= em)) {
    months.push(`${y}-${String(m + 1).padStart(2, '0')}`);
    m++;
    if (m > 11) { m = 0; y++; }
  }
  return months;
}

function offsetDay(delta: number): string {
  const d = new Date();
  d.setDate(d.getDate() + delta);
  const yyyy = d.getFullYear();
  const mm   = String(d.getMonth() + 1).padStart(2, '0');
  const dd   = String(d.getDate()).padStart(2, '0');
  return `${yyyy}-${mm}-${dd}`;
}

function todayStr() { return offsetDay(0); }

function ChartTitle({ children }: { children: React.ReactNode }) {
  return (
    <Typography sx={{ fontSize: '0.72rem', fontWeight: 700, letterSpacing: 0.5, textTransform: 'uppercase', color: 'text.secondary', mb: 1.25 }}>
      {children}
    </Typography>
  );
}

function EmptyState() {
  return (
    <Box sx={{ height: '100%', display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
      <Typography variant="body2" color="text.secondary">No data for selected filters</Typography>
    </Box>
  );
}

export default function AnalyticsPage() {
  const cameras     = useStore((s) => s.cameras);
  const loadCameras = useStore((s) => s.loadCameras);

  const [period,        setPeriod]        = useState('today');
  const [fromDate,      setFromDate]      = useState('');
  const [toDate,        setToDate]        = useState('');
  const [cameraId,      setCameraId]      = useState('');
  const [bay,           setBay]           = useState('');
  const [zone,          setZone]          = useState('');
  const [data,          setData]          = useState<AnalyticsData | null>(null);
  const [loading,       setLoading]       = useState(false);

  const usingDateRange = !!(fromDate && toDate);

  // Compute the axis date range so charts can fill missing dates with 0
  const { rangeStart, rangeEnd } = useMemo(() => {
    if (usingDateRange) return { rangeStart: fromDate, rangeEnd: toDate };
    const today = todayStr();
    if (period === 'today') return { rangeStart: today, rangeEnd: today };
    const days = period === 'month' ? 30 : period === 'year' ? 365 : 6;
    return { rangeStart: offsetDay(-days), rangeEnd: today };
  }, [period, fromDate, toDate, usingDateRange]);

  // Use monthly grouping for 'year' period or custom ranges > 31 days
  const isMonthly = useMemo(() => {
    if (usingDateRange && fromDate && toDate) {
      const diff = (new Date(toDate).getTime() - new Date(fromDate).getTime()) / 86_400_000;
      return diff > 31;
    }
    return period === 'year';
  }, [period, fromDate, toDate, usingDateRange]);

  const bayOptions      = Array.from(new Set(cameras.map((c) => c.bay_name).filter(Boolean)));
  const filteredCameras    = bay ? cameras.filter((c) => c.bay_name === bay) : cameras;
  const filteredZonesWithCam = (cameraId
    ? cameras.filter((c) => c.camera_id === cameraId)
    : filteredCameras
  ).flatMap((c) => c.roi_zones.map((z) => ({ ...z, cameraName: c.name })));
  // Detect duplicate zone names so the dropdown can show "Camera - Zone" for disambiguation
  const zoneNameCounts = filteredZonesWithCam.reduce<Record<string, number>>((acc, z) => {
    acc[z.name] = (acc[z.name] ?? 0) + 1; return acc;
  }, {});
  const zoneDropdownLabel = (z: { name: string; cameraName: string }) =>
    zoneNameCounts[z.name] > 1 ? `${z.cameraName} - ${z.name}` : z.name;

  const handleBayChange = (newBay: string) => {
    setBay(newBay);
    if (cameraId && newBay) {
      const cam = cameras.find((c) => c.camera_id === cameraId);
      if (cam && cam.bay_name !== newBay) { setCameraId(''); setZone(''); }
    }
    if (zone && newBay) {
      const zonesInBay = cameras.filter((c) => c.bay_name === newBay).flatMap((c) => c.roi_zones);
      if (!zonesInBay.some((z) => z.roi_id === zone)) setZone('');
    }
  };

  const handleCameraChange = (newCameraId: string) => {
    setCameraId(newCameraId);
    if (newCameraId) {
      const cam = cameras.find((c) => c.camera_id === newCameraId);
      if (cam?.bay_name) setBay(cam.bay_name);
    }
    if (zone && newCameraId) {
      const cam = cameras.find((c) => c.camera_id === newCameraId);
      if (!cam?.roi_zones.some((z) => z.roi_id === zone)) setZone('');
    }
  };

  const clearDateRange = () => { setFromDate(''); setToDate(''); };

  useEffect(() => { loadCameras(); }, [loadCameras]);

  const fetchAnalytics = async () => {
    setLoading(true);
    try {
      const params: Record<string, string> = {};
      // Date range takes priority over period
      if (usingDateRange) {
        params.from_date = fromDate;
        params.to_date   = toDate;
      } else {
        params.period = period;
      }
      if (cameraId)      params.camera_id      = cameraId;
      if (bay)           params.bay            = bay;
      if (zone)          params.zone           = zone;
      const res = await api.get('/analytics', { params });
      setData(res.data);
    } catch {
      setData(null);
    } finally {
      setLoading(false);
    }
  };

  // Re-fetch whenever any filter changes
  useEffect(() => { fetchAnalytics(); }, // eslint-disable-line react-hooks/exhaustive-deps
    [period, cameraId, bay, zone, fromDate, toDate]);

  // Auto-refresh every 30 s — must depend on current filters so the interval
  // always calls fetchAnalytics with the latest selected values, not stale ones
  // from mount time (which was resetting visible data to the default "all" view).
  useEffect(() => {
    const id = setInterval(fetchAnalytics, 30_000); // eslint-disable-line react-hooks/exhaustive-deps
    return () => clearInterval(id);
  }, [period, cameraId, bay, zone, fromDate, toDate]); // eslint-disable-line react-hooks/exhaustive-deps

  // ── Chart 1: Line — Human detection per ROI over time, full date axis ─────
  const { roiZones, roiZoneLabels, roiChartData } = useMemo(() => {
    const rows = data?.roi_daily ?? [];

    // Build unique roi_id list and display labels.
    // When multiple zones share the same name, prefix with camera name for clarity.
    const idToZone = new Map<string, string>();
    const idToCam  = new Map<string, string>();
    rows.forEach(({ roi_id: id, zone: z, camera_name: cam }) => {
      if (!idToZone.has(id)) { idToZone.set(id, z); idToCam.set(id, cam); }
    });
    const zoneIds = [...idToZone.keys()];
    const nameCount: Record<string, number> = {};
    zoneIds.forEach((id) => { const n = idToZone.get(id)!; nameCount[n] = (nameCount[n] ?? 0) + 1; });
    const zoneLabels = new Map<string, string>(
      zoneIds.map((id) => {
        const n = idToZone.get(id)!;
        return [id, nameCount[n] > 1 ? `${idToCam.get(id)} - ${n}` : n];
      })
    );

    if (isMonthly) {
      // Aggregate by YYYY-MM, keyed by roi_id
      const byMonth: Record<string, Record<string, number>> = {};
      rows.forEach(({ date, roi_id: id, count }) => {
        const month = date.slice(0, 7); // YYYY-MM
        if (!byMonth[month]) byMonth[month] = {};
        byMonth[month][id] = (byMonth[month][id] ?? 0) + count;
      });
      const allMonths = getMonthRange(rangeStart, rangeEnd);
      const chartData = allMonths.map((month) => {
        const vals = byMonth[month] ?? {};
        return { date: month, ...Object.fromEntries(zoneIds.map((id) => [id, vals[id] ?? 0])) };
      });
      return { roiZones: zoneIds, roiZoneLabels: zoneLabels, roiChartData: chartData };
    }

    const byDate: Record<string, Record<string, number>> = {};
    rows.forEach(({ date, roi_id: id, count }) => {
      if (!byDate[date]) byDate[date] = {};
      byDate[date][id] = count;
    });
    const allDates = getDateRange(rangeStart, rangeEnd);
    const chartData = allDates.map((date) => {
      const vals = byDate[date] ?? {};
      return { date, ...Object.fromEntries(zoneIds.map((id) => [id, vals[id] ?? 0])) };
    });
    return { roiZones: zoneIds, roiZoneLabels: zoneLabels, roiChartData: chartData };
  }, [data, rangeStart, rangeEnd, isMonthly]);

  // ── Chart 2: Pie — detections per camera ─────────────────────────────────
  const cameraChartData = useMemo(() => {
    return (data?.by_camera ?? []).map((item: { camera: string; count: number }) => ({
      name: item.camera,
      value: item.count,
    })).filter((item: { name: string; value: number }) => item.value > 0);
  }, [data]);

  // ── Chart 3: Bar — hourly distribution ───────────────────────────────────
  const hourlyData = useMemo(() => {
    const map: Record<number, number> = {};
    (data?.hourly ?? []).forEach((r: { hour: number; count: number }) => { map[r.hour] = r.count; });
    return Array.from({ length: 24 }, (_, h) => ({ hour: `${String(h).padStart(2, '0')}:00`, count: map[h] ?? 0 }));
  }, [data]);

  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>

      {/* Filter bar */}
      <Card sx={{ p: 1.5, border: '1px solid', borderColor: 'divider', boxShadow: 'none' }}>
        <Box sx={{ display: 'flex', gap: 1.5, flexWrap: 'wrap', alignItems: 'center' }}>

          {/* ── Date range (takes priority over period) ── */}
          <TextField
            label="From"
            type="date"
            value={fromDate}
            onChange={(e) => { setFromDate(e.target.value); if (!e.target.value) setToDate(''); }}
            size="small"
            InputLabelProps={{ shrink: true }}
            inputProps={{ max: toDate || todayStr() }}
            sx={{ minWidth: 145, width: { xs: '100%', sm: 'auto' } }}
          />
          <TextField
            label="To"
            type="date"
            value={toDate}
            onChange={(e) => setToDate(e.target.value)}
            size="small"
            InputLabelProps={{ shrink: true }}
            inputProps={{ min: fromDate || undefined, max: todayStr() }}
            sx={{ minWidth: 145, width: { xs: '100%', sm: 'auto' } }}
          />
          {usingDateRange && (
            <Button size="small" variant="outlined" startIcon={<Clear />} onClick={clearDateRange}
              sx={{ whiteSpace: 'nowrap' }}>
              Clear
            </Button>
          )}

          {/* ── Period (disabled while date range is active) ── */}
          <TextField select label="Period" value={period}
            onChange={(e) => setPeriod(e.target.value)}
            size="small" sx={{ minWidth: 120 }}
            disabled={usingDateRange}
          >
            {periodOptions.map((o) => <MenuItem key={o.value} value={o.value}>{o.label}</MenuItem>)}
          </TextField>

          <TextField select label="Bay" value={bay} onChange={(e) => handleBayChange(e.target.value)}
            size="small" sx={{ minWidth: 110 }}>
            <MenuItem value="">All Bays</MenuItem>
            {bayOptions.map((b) => <MenuItem key={b} value={b}>{b}</MenuItem>)}
          </TextField>
          <TextField select label="Camera" value={cameraId} onChange={(e) => handleCameraChange(e.target.value)}
            size="small" sx={{ minWidth: 150 }}>
            <MenuItem value="">All Cameras</MenuItem>
            {filteredCameras.map((c) => <MenuItem key={c.camera_id} value={c.camera_id}>{c.name}</MenuItem>)}
          </TextField>
          <TextField select label="Zone" value={zone} onChange={(e) => setZone(e.target.value)}
            size="small" sx={{ minWidth: 130 }}>
            <MenuItem value="">All Zones</MenuItem>
            {filteredZonesWithCam.map((z) => <MenuItem key={z.roi_id} value={z.roi_id}>{zoneDropdownLabel(z)}</MenuItem>)}
          </TextField>
          <Button variant="contained" startIcon={<FilterList />} onClick={fetchAnalytics}
            disableElevation size="small">APPLY</Button>
        </Box>
      </Card>

      {/* Chart 1: Line — Human detection per ROI over time */}
      <Card sx={{ p: 2, border: '1px solid', borderColor: 'divider', boxShadow: 'none' }}>
        <ChartTitle>Human Detection by Zone Over Time</ChartTitle>
        {loading
          ? <Skeleton variant="rectangular" sx={{ height: { xs: 220, md: 300 }, borderRadius: 1 }} />
          : roiZones.length === 0
          ? <Box sx={{ height: { xs: 220, md: 300 } }}><EmptyState /></Box>
          : <Box sx={{ height: { xs: 220, md: 300 } }}>
              <ResponsiveContainer width="100%" height="100%">
              <LineChart data={roiChartData} margin={{ top: 4, right: 20, left: -10, bottom: 0 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="#f0f0f0" />
                <XAxis dataKey="date" tick={{ fontSize: 11 }} />
                <YAxis tick={{ fontSize: 11 }} allowDecimals={false} />
                <RTooltip contentStyle={{ borderRadius: 8, fontSize: 12 }} />
                <Legend wrapperStyle={{ fontSize: 12 }} />
                {roiZones.map((id, i) => (
                  <Line
                    key={id} type="monotone" dataKey={id} name={roiZoneLabels.get(id) ?? id}
                    stroke={PALETTE[i % PALETTE.length]} strokeWidth={2.5}
                    dot={{ r: 3 }} activeDot={{ r: 5 }} animationDuration={500}
                  />
                ))}
              </LineChart>
            </ResponsiveContainer>
            </Box>
        }
      </Card>

      {/* Charts 2+3: side-by-side on md+, stacked on mobile */}
      <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', md: '1fr 1fr' }, gap: 2 }}>
      <Card sx={{ p: 2, border: '1px solid', borderColor: 'divider', boxShadow: 'none' }}>
        <ChartTitle>Detections per Camera</ChartTitle>
        {loading
          ? <Skeleton variant="rectangular" sx={{ height: { xs: 220, md: 280 }, borderRadius: 1 }} />
          : cameraChartData.length === 0
          ? <Box sx={{ height: { xs: 220, md: 280 } }}><EmptyState /></Box>
          : <Box sx={{ height: { xs: 220, md: 280 } }}>
              <ResponsiveContainer width="100%" height="100%">
              <PieChart>
                <Pie
                  data={cameraChartData}
                  dataKey="value"
                  nameKey="name"
                  cx="50%" cy="50%"
                  outerRadius="42%"
                  label={({ name, percent }: { name: string; percent: number }) =>
                    `${name} (${(percent * 100).toFixed(0)}%)`
                  }
                  labelLine={true}
                >
                  {cameraChartData.map((_: unknown, i: number) => (
                    <Cell key={i} fill={PALETTE[i % PALETTE.length]} />
                  ))}
                </Pie>
                <RTooltip contentStyle={{ borderRadius: 8, fontSize: 12 }}
                  formatter={(val: number, name: string) => [val, name]} />
                <Legend wrapperStyle={{ fontSize: 12 }} />
              </PieChart>
            </ResponsiveContainer>
            </Box>
        }
      </Card>

      {/* Chart 3: Bar — hourly detection distribution */}
      <Card sx={{ p: 2, border: '1px solid', borderColor: 'divider', boxShadow: 'none' }}>
        <ChartTitle>Hourly Detection Distribution</ChartTitle>
        {loading
          ? <Skeleton variant="rectangular" sx={{ height: { xs: 200, md: 260 }, borderRadius: 1 }} />
          : <Box sx={{ height: { xs: 200, md: 260 } }}>
              <ResponsiveContainer width="100%" height="100%">
              <BarChart data={hourlyData} margin={{ top: 4, right: 20, left: -10, bottom: 0 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="#f0f0f0" vertical={false} />
                <XAxis dataKey="hour" tick={{ fontSize: 10 }} interval={1} />
                <YAxis tick={{ fontSize: 11 }} allowDecimals={false} />
                <RTooltip contentStyle={{ borderRadius: 8, fontSize: 12 }} />
                <Bar dataKey="count" name="Detections" fill="#10b981" radius={[4, 4, 0, 0]} maxBarSize={24} />
              </BarChart>
            </ResponsiveContainer>
            </Box>
        }
      </Card>
      </Box>  {/* end Charts 2+3 grid */}
    </Box>
  );
}
