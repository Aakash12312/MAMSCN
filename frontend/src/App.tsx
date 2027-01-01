import { useCallback, useEffect, useState } from "react";
import { api } from "./api";
import type {
  Anomaly, AnomalyType, Device, Health, Histogram, ModelInfo, Point, Summary,
} from "./api";
import { Tiles } from "./components/Tiles";
import { Timeline } from "./components/Timeline";
import { ScoreTimeline } from "./components/ScoreTimeline";
import { TypeBreakdown } from "./components/TypeBreakdown";
import { ScoreDistribution } from "./components/ScoreDistribution";
import { Anomalies, Devices, Model } from "./components/Tables";

const WINDOWS = [
  { label: "Last 15 minutes", minutes: 15, bucket: 60 },
  { label: "Last hour", minutes: 60, bucket: 60 },
  { label: "Last 6 hours", minutes: 360, bucket: 300 },
  { label: "Last 24 hours", minutes: 1440, bucket: 900 },
  { label: "Last 7 days", minutes: 10080, bucket: 3600 },
];

export default function App() {
  const [windowIndex, setWindowIndex] = useState(1);
  const [health, setHealth] = useState<Health | null>(null);
  const [summary, setSummary] = useState<Summary | null>(null);
  const [points, setPoints] = useState<Point[]>([]);
  const [anomalies, setAnomalies] = useState<Anomaly[]>([]);
  const [devices, setDevices] = useState<Device[]>([]);
  const [types, setTypes] = useState<AnomalyType[]>([]);
  const [histogram, setHistogram] = useState<Histogram>({ bins: [], threshold: null });
  const [model, setModel] = useState<ModelInfo | null>(null);
  const [modelError, setModelError] = useState<string>();
  const [error, setError] = useState<string>();
  const [loading, setLoading] = useState(true);

  const chosen = WINDOWS[windowIndex];

  const load = useCallback(async () => {
    setError(undefined);
    try {
      const [h, s, p, a, d, t, g] = await Promise.all([
        api.health(),
        api.summary(chosen.minutes),
        api.series(chosen.minutes, chosen.bucket),
        api.anomalies(chosen.minutes),
        api.devices(chosen.minutes),
        api.anomalyTypes(chosen.minutes),
        api.scoreHistogram(chosen.minutes),
      ]);
      setHealth(h); setSummary(s); setPoints(p);
      setAnomalies(a); setDevices(d); setTypes(t); setHistogram(g);
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setLoading(false);
    }
  }, [chosen]);

  useEffect(() => { load(); }, [load]);

  // The model does not change between polls; fetch it once.
  useEffect(() => {
    api.model().then(setModel)
      .catch(exc => setModelError(exc instanceof Error ? exc.message : String(exc)));
  }, []);

  useEffect(() => {
    const timer = setInterval(load, 15_000);
    return () => clearInterval(timer);
  }, [load]);

  const live = health?.source === "mysql" && health.ok;

  return (
    <div className="shell">
      <header className="top">
        <h1>MAMSCN</h1>
        <span className="sub">Network monitoring and anomaly detection</span>
        {health && (
          <span className={`badge ${live ? "live" : "sample"}`}>
            {live ? "live · mysql" : `sample data · ${health.source}`}
          </span>
        )}
      </header>

      {/* Saying which data is on screen matters more than looking live. */}
      {health && !live && (
        <p className="sub" style={{ marginTop: 6 }}>
          {health.note ?? "Reading recorded data"} — start the pipeline and
          MySQL for live telemetry. The recorded scores were produced by the
          previous model, so the threshold drawn on the score charts is the
          current one and does not correspond to them.
        </p>
      )}

      <div className="controls">
        <label htmlFor="window">Window</label>
        <select id="window" value={windowIndex}
                onChange={e => setWindowIndex(Number(e.target.value))}>
          {WINDOWS.map((w, i) => (
            <option key={w.label} value={i}>{w.label}</option>
          ))}
        </select>
        <button onClick={load}>Refresh</button>
        {loading && <span className="sub">loading…</span>}
      </div>

      {error && <div className="error">Could not reach the API: {error}</div>}

      <Tiles summary={summary} />
      <Timeline points={points} />
      <ScoreTimeline points={points} threshold={histogram.threshold} />

      {/* Paired: the distribution needs width, the type breakdown does not,
          and together they fill a wide screen instead of adding scroll. */}
      <div className="row-2">
        <ScoreDistribution data={histogram} />
        <TypeBreakdown rows={types} />
      </div>

      <div className="row-2">
        <Anomalies rows={anomalies} />
        <Devices rows={devices} />
      </div>

      <Model info={model} error={modelError} />
    </div>
  );
}
