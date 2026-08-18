export interface RoiZone {
  roi_id: string;
  name: string;
  polygon: number[][];
  threshold?: number;
}

export interface Camera {
  camera_id: string;
  name: string;
  ip_address: string;
  port?: string;
  cam_username: string;
  cam_password?: string;
  stream: string;
  camera_type: string;
  camera_model: string;
  bay_name: string;
  plc_address: string;
  hd_alert_address: string;
  alarm_alert_address: string;
  camera_disconnection_alert: string;
  tamper_alert_address: string;
  rtsp_url: string;
  roi_polygon: number[][] | null;
  roi_zones: RoiZone[];
  roi_counts: Record<string, number>;
  detection_enabled: boolean;
  tamper_detection_enabled: boolean;
  tamper_manual_points: number[][];
  tamper_settings: {
    patch_radius: number;
    search_radius: number;
    match_threshold: number;
    moved_distance_pixels: number;
    bad_point_ratio: number;
    tamper_confirm_frames: number;
    clear_confirm_frames: number;
    check_interval_seconds: number;
  };
  tamper_status?: {
    status?: string;
    bad_points?: number;
    total_points?: number;
    blocked?: boolean;
    point_results?: {
      id: number | string;
      reference: number[];
      current: number[];
      score?: number;
      movement?: number;
      disturbed?: boolean;
    }[];
  };
  status: string;
  error: string | null;
  human_count: number;
  fps: number;
  restart_count: number;
  frame_quality: 'initializing' | 'low' | 'ok';  // stream quality state from backend
  tamper_detected: boolean;
  // PLC live state
  plc_connected: boolean;
  plc_hd_active: boolean;
  plc_alarm_active: boolean;
  plc_disc_active: boolean;
  plc_tamper_active: boolean;
  plc_hd_coil: number | null;
  plc_alarm_coil: number | null;
  plc_disc_coil: number | null;
  plc_tamper_coil: number | null;
}

export interface User {
  emp_name: string;
  emp_id: string;
  designation: string;
  username: string;
  access_type: 'admin' | 'user';
}

export interface DetectionLog {
  camera_id: string;
  camera_name: string;
  bay_name?: string;
  roi_id?: string;
  roi_name?: string;
  alert_label?: string;
  timestamp: string;
  human_count: number;
  threshold?: number;
  reason?: string;
  detections: { x1: number; y1: number; x2: number; y2: number; confidence: number }[];
  snapshot: string;
}

export interface AnalyticsData {
  daily: { date: string; count: number }[];
  by_camera: { camera: string; count: number }[];
  by_zone: { camera: string; zone: string; count: number }[];
  hourly: { hour: number; count: number }[];
  total: number;
  // Per-ROI daily breakdown (line chart)
  roi_daily: { date: string; zone: string; roi_id: string; camera_name: string; count: number }[];
}

export interface AuthState {
  token: string | null;
  user: { username: string; emp_name: string; access_type: string } | null;
}
