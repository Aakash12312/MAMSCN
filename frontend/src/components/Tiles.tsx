import type { Summary } from "../api";

// Stat tiles, not a chart: four single numbers have no shape to plot.
export function Tiles({ summary }: { summary: Summary | null }) {
  if (!summary) return null;
  const rate = (summary.anomaly_rate * 100).toFixed(1);
  const rateClass =
    summary.anomaly_rate === 0 ? "" :
    summary.anomaly_rate < 0.05 ? "warn" : "bad";

  return (
    <div className="tiles">
      <Tile label="Samples" value={summary.samples.toLocaleString()}
            note={summary.unavailable > 0
              ? `last ${summary.window_minutes} min · ${summary.unavailable} poll(s) failed`
              : `last ${summary.window_minutes} min`} />
      <Tile label="Anomalies" value={summary.anomalies.toLocaleString()}
            cls={summary.anomalies > 0 ? "bad" : ""} />
      <Tile label="Anomaly rate" value={`${rate}%`} cls={rateClass} />
      <Tile label="Devices" value={String(summary.devices)}
            note={summary.last_seen
              ? `last seen ${new Date(summary.last_seen).toLocaleTimeString()}`
              : "no data"} />
    </div>
  );
}

function Tile({ label, value, note, cls = "" }:
  { label: string; value: string; note?: string; cls?: string }) {
  return (
    <div className="tile">
      <div className="label">{label}</div>
      <div className={`value ${cls}`}>{value}</div>
      {note && <div className="note">{note}</div>}
    </div>
  );
}
