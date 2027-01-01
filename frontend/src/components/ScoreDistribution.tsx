import {
  Bar, BarChart, CartesianGrid, ReferenceLine, ResponsiveContainer,
  Tooltip, XAxis, YAxis,
} from "recharts";
import type { Histogram } from "../api";

const NORMAL = "#338ced";
const ANOMALY = "#e76624";
const GRID = "#2a2a2a";
const AXIS = "#9c9c9c";

/** Where the scores actually sit, relative to the decision boundary.
 *
 *  Two populations that overlap at the threshold mean the detector is making
 *  close calls, and a count of alerts cannot show that. It also makes the
 *  headroom obvious: if the whole distribution sits far to one side of the
 *  line, the threshold is in the wrong place — which is exactly what was
 *  wrong before. */
export function ScoreDistribution({ data }: { data: Histogram }) {
  if (!data.bins.length) {
    return (
      <div className="panel">
        <h2>Score distribution</h2>
        <div className="empty">No scored samples in this window.</div>
      </div>
    );
  }

  const anyAnomalies = data.bins.some(b => b.anomalies > 0);

  return (
    <div className="panel">
      <h2>Score distribution</h2>
      <p className="hint">
        How many samples landed at each score. Everything left of the dashed
        line is flagged.
      </p>

      {anyAnomalies && (
        <div className="legend">
          <span><i style={{ background: NORMAL, height: 9, width: 9,
                           borderRadius: 2 }} />Normal</span>
          <span><i style={{ background: ANOMALY, height: 9, width: 9,
                            borderRadius: 2 }} />Flagged</span>
        </div>
      )}

      <ResponsiveContainer width="100%" height={220}>
        <BarChart data={data.bins} margin={{ top: 6, right: 12, bottom: 0, left: -12 }}>
          <CartesianGrid stroke={GRID} vertical={false} />
          <XAxis dataKey="centre" stroke={AXIS} tick={{ fontSize: 11 }}
                 tickLine={false} axisLine={{ stroke: GRID }}
                 tickFormatter={(v: number) => v.toFixed(3)} />
          <YAxis stroke={AXIS} tick={{ fontSize: 11 }} tickLine={false}
                 axisLine={false} allowDecimals={false} width={44} />
          <Tooltip cursor={{ fill: "#ffffff0d" }} content={<BinTooltip />} />
          {data.threshold !== null && (
            <ReferenceLine x={nearestCentre(data, data.threshold)}
                           stroke={ANOMALY} strokeDasharray="5 4"
                           strokeWidth={2} />
          )}
          {/* Stacked: each bin is one population split by the decision, so
              the bar height stays the true count for that score range. */}
          <Bar dataKey="normal" stackId="a" fill={NORMAL} barSize={16} />
          <Bar dataKey="anomalies" stackId="a" fill={ANOMALY} barSize={16}
               radius={[4, 4, 0, 0]} />
        </BarChart>
      </ResponsiveContainer>

      {data.threshold !== null && (
        <p className="hint" style={{ marginTop: 10, marginBottom: 0 }}>
          Threshold {data.threshold.toFixed(5)}. Scores run{" "}
          {data.bins[0].start.toFixed(4)} to{" "}
          {data.bins[data.bins.length - 1].end.toFixed(4)}.
          {data.threshold < data.bins[0].start &&
            " The threshold is below every observed score, so nothing can fire."}
        </p>
      )}
    </div>
  );
}

/** Snap the reference line to a bin centre: the x-axis is categorical here,
 *  so an arbitrary value would not be placed. */
function nearestCentre(data: Histogram, threshold: number): number {
  let best = data.bins[0].centre;
  for (const bin of data.bins) {
    if (Math.abs(bin.centre - threshold) < Math.abs(best - threshold)) {
      best = bin.centre;
    }
  }
  return best;
}

function BinTooltip({ active, payload }: any) {
  if (!active || !payload?.length) return null;
  const bin = payload[0].payload;
  return (
    <div className="tooltip">
      <div className="t-label">
        {bin.start.toFixed(5)} to {bin.end.toFixed(5)}
      </div>
      <div className="t-row">
        <span className="swatch" style={{ background: NORMAL }} />
        <span>Normal</span>
        <strong style={{ marginLeft: "auto" }}>{bin.normal}</strong>
      </div>
      {bin.anomalies > 0 && (
        <div className="t-row">
          <span className="swatch" style={{ background: ANOMALY }} />
          <span>Flagged</span>
          <strong style={{ marginLeft: "auto" }}>{bin.anomalies}</strong>
        </div>
      )}
    </div>
  );
}
