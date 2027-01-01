import { useState } from "react";
import {
  CartesianGrid, Line, LineChart, ResponsiveContainer,
  Tooltip, XAxis, YAxis,
} from "recharts";
import type { Point } from "../api";

const SAMPLES = "#338ced";    // categorical slot 1
const ANOMALIES = "#e76624";  // categorical slot 2
const GRID = "#2a2a2a";
const AXIS = "#9c9c9c";

const time = (iso: string) =>
  new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });

/** Two counts on one scale, so they stay comparable.
 *  Never a second y-axis: it would let the two lines be scaled into any
 *  relationship at all. */
export function Timeline({ points }: { points: Point[] }) {
  const [showTable, setShowTable] = useState(false);

  if (!points.length) {
    return (
      <div className="panel">
        <h2>Activity over time</h2>
        <div className="empty">No samples in this window.</div>
      </div>
    );
  }

  // A smooth line through a handful of points implies readings that were
  // never taken; show the samples themselves when there are few.
  const sparse = points.length <= 12;

  return (
    <div className="panel">
      <h2>Activity over time</h2>
      <p className="hint">
        Samples polled and anomalies flagged per bucket, on one scale.
      </p>

      <div className="legend">
        <span><i style={{ background: SAMPLES }} />Samples</span>
        <span><i style={{ background: ANOMALIES }} />Anomalies</span>
      </div>

      <ResponsiveContainer width="100%" height={260}>
        <LineChart data={points} margin={{ top: 6, right: 12, bottom: 0, left: -12 }}>
          <CartesianGrid stroke={GRID} vertical={false} />
          <XAxis dataKey="bucket" tickFormatter={time} stroke={AXIS}
                 tick={{ fontSize: 11 }} tickLine={false} axisLine={{ stroke: GRID }} />
          <YAxis stroke={AXIS} tick={{ fontSize: 11 }} tickLine={false}
                 axisLine={false} allowDecimals={false} width={44} />
          <Tooltip content={<ChartTooltip />} cursor={{ stroke: "#555", strokeWidth: 1 }} />
          <Line type={sparse ? "linear" : "monotone"} dataKey="samples"
                stroke={SAMPLES} strokeWidth={2}
                dot={sparse ? { r: 3, fill: SAMPLES, strokeWidth: 0 } : false}
                activeDot={{ r: 4 }} name="Samples" />
          <Line type={sparse ? "linear" : "monotone"} dataKey="anomalies"
                stroke={ANOMALIES} strokeWidth={2}
                dot={sparse ? { r: 3, fill: ANOMALIES, strokeWidth: 0 } : false}
                activeDot={{ r: 4 }} name="Anomalies" />
        </LineChart>
      </ResponsiveContainer>

      <button className="toggle-table" onClick={() => setShowTable(v => !v)}>
        {showTable ? "Hide data table" : "Show data table"}
      </button>
      {showTable && (
        <table style={{ marginTop: 10 }}>
          <thead>
            <tr>
              <th>Bucket</th>
              <th className="num">Samples</th>
              <th className="num">Anomalies</th>
              <th className="num">Mean score</th>
            </tr>
          </thead>
          <tbody>
            {points.map(p => (
              <tr key={p.bucket}>
                <td>{time(p.bucket)}</td>
                <td className="num">{p.samples}</td>
                <td className="num">{p.anomalies}</td>
                <td className="num">{p.mean_score ?? "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}

function ChartTooltip({ active, payload, label }: any) {
  if (!active || !payload?.length) return null;
  return (
    <div className="tooltip">
      <div className="t-label">{time(label)}</div>
      {payload.map((entry: any) => (
        <div className="t-row" key={entry.dataKey}>
          <span className="swatch" style={{ background: entry.stroke }} />
          <span>{entry.name}</span>
          <strong style={{ marginLeft: "auto" }}>{entry.value}</strong>
        </div>
      ))}
    </div>
  );
}
