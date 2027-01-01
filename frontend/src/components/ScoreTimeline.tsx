import {
  CartesianGrid, Line, LineChart, ReferenceLine, ResponsiveContainer,
  Tooltip, XAxis, YAxis,
} from "recharts";
import type { Point } from "../api";

const SCORE = "#338ced";
const THRESHOLD = "#e76624";
const GRID = "#2a2a2a";
const AXIS = "#9c9c9c";

const time = (iso: string) =>
  new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });

/** Mean anomaly score per bucket, against the model's decision boundary.
 *
 *  This is the chart that would have caught the original bug on sight: the
 *  shipped threshold sat below every score the model could produce, so the
 *  line never came near the boundary and nothing ever fired. A count of
 *  alerts cannot show that — it just reads zero. */
export function ScoreTimeline(
  { points, threshold }: { points: Point[]; threshold: number | null },
) {
  const scored = points.filter(p => p.mean_score !== null);
  if (!scored.length) {
    return (
      <div className="panel">
        <h2>Anomaly score</h2>
        <div className="empty">No scored samples in this window.</div>
      </div>
    );
  }

  const values = scored.map(p => p.mean_score as number);
  const lo = Math.min(...values, threshold ?? Infinity);
  const hi = Math.max(...values, threshold ?? -Infinity);
  const pad = Math.max((hi - lo) * 0.25, 0.005);
  const closest = Math.min(...values.map(v => v - (threshold ?? -Infinity)));

  return (
    <div className="panel">
      <h2>Anomaly score against the threshold</h2>
      <p className="hint">
        Lower is more anomalous. A sample is flagged when it falls below the
        dashed line.
      </p>

      <ResponsiveContainer width="100%" height={240}>
        <LineChart data={scored} margin={{ top: 6, right: 56, bottom: 0, left: -4 }}>
          <CartesianGrid stroke={GRID} vertical={false} />
          <XAxis dataKey="bucket" tickFormatter={time} stroke={AXIS}
                 tick={{ fontSize: 11 }} tickLine={false}
                 axisLine={{ stroke: GRID }} />
          <YAxis stroke={AXIS} tick={{ fontSize: 11 }} tickLine={false}
                 axisLine={false} width={58}
                 domain={[lo - pad, hi + pad]}
                 tickFormatter={(v: number) => v.toFixed(3)} />
          <Tooltip content={<ScoreTooltip threshold={threshold} />}
                   cursor={{ stroke: "#555", strokeWidth: 1 }} />
          {threshold !== null && (
            <ReferenceLine
              y={threshold} stroke={THRESHOLD} strokeDasharray="5 4"
              strokeWidth={2}
              label={{ value: "threshold", position: "right",
                       fill: THRESHOLD, fontSize: 11 }} />
          )}
          <Line type={scored.length <= 12 ? "linear" : "monotone"}
                dataKey="mean_score" stroke={SCORE} strokeWidth={2}
                dot={scored.length <= 12
                     ? { r: 3, fill: SCORE, strokeWidth: 0 } : false}
                activeDot={{ r: 4 }} name="Mean score" />
        </LineChart>
      </ResponsiveContainer>

      {threshold !== null && (
        <p className="hint" style={{ marginTop: 10, marginBottom: 0 }}>
          {closest >= 0
            ? `Closest approach to the threshold in this window: ${closest.toFixed(4)} above it.`
            : `Crossed the threshold by up to ${Math.abs(closest).toFixed(4)}.`}
        </p>
      )}
    </div>
  );
}

function ScoreTooltip({ active, payload, label, threshold }: any) {
  if (!active || !payload?.length) return null;
  const value = payload[0].value as number;
  const margin = threshold === null ? null : value - threshold;
  return (
    <div className="tooltip">
      <div className="t-label">{time(label)}</div>
      <div className="t-row">
        <span className="swatch" style={{ background: SCORE }} />
        <span>Mean score</span>
        <strong style={{ marginLeft: "auto" }}>{value.toFixed(5)}</strong>
      </div>
      {margin !== null && (
        <div className="t-row" style={{ color: "var(--text-secondary)" }}>
          <span>{margin >= 0 ? "above threshold by" : "below threshold by"}</span>
          <strong style={{ marginLeft: "auto" }}>
            {Math.abs(margin).toFixed(5)}
          </strong>
        </div>
      )}
    </div>
  );
}
