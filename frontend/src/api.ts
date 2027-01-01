// All dashboard data comes from the FastAPI service. In development Vite
// proxies /api to it, so the frontend never needs to know the port.

export interface Health {
  status: string; source: string; ok: boolean;
  rows?: number; database?: string; path?: string; note?: string; error?: string;
}
export interface Summary {
  samples: number; unavailable: number; anomalies: number; anomaly_rate: number;
  devices: number; last_seen: string | null; window_minutes: number;
}
export interface Point {
  bucket: string; samples: number; anomalies: number; mean_score: number | null;
}
export interface Anomaly {
  host: string; ip: string; timestamp: string | null;
  score: number | null; flag: string; type: string | null;
}
export interface AnomalyType {
  type: string; count: number; share: number;
}
export interface HistogramBin {
  start: number; end: number; centre: number;
  anomalies: number; normal: number;
}
export interface Histogram {
  bins: HistogramBin[]; threshold: number | null;
}
export interface Device {
  host: string; ip: string; samples: number;
  anomalies: number; anomaly_rate: number; last_seen: string | null;
}
export interface ModelInfo {
  version: number; threshold: number; threshold_criterion: string;
  trained_at: string; training_rows: number; feature_names: string[];
  metrics: Record<string, number>; per_class_recall: Record<string, number>;
  sklearn_version: string; python_version: string; notes: string;
}

async function get<T>(path: string): Promise<T> {
  const response = await fetch(path);
  if (!response.ok) {
    let detail = `${response.status} ${response.statusText}`;
    try {
      const body = await response.json();
      if (body?.detail) detail = body.detail;
    } catch { /* keep the status line */ }
    throw new Error(detail);
  }
  return response.json() as Promise<T>;
}

export const api = {
  health: () => get<Health>("/api/health"),
  summary: (minutes: number) => get<Summary>(`/api/summary?minutes=${minutes}`),
  series: (minutes: number, bucket: number) =>
    get<Point[]>(`/api/series?minutes=${minutes}&bucket_seconds=${bucket}`),
  anomalies: (minutes: number) =>
    get<Anomaly[]>(`/api/anomalies?minutes=${minutes}&limit=100`),
  devices: (minutes: number) => get<Device[]>(`/api/devices?minutes=${minutes}`),
  anomalyTypes: (minutes: number) =>
    get<AnomalyType[]>(`/api/anomaly-types?minutes=${minutes}`),
  scoreHistogram: (minutes: number) =>
    get<Histogram>(`/api/score-histogram?minutes=${minutes}&bins=24`),
  model: () => get<ModelInfo>("/api/model"),
};
