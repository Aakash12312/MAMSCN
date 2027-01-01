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
  const lo = data.bins[0].start;
  const hi = data.bins[data.bins.length - 1].end;
  // Only draw the boundary when it is actually inside the plotted range.
  // Snapping an out-of-range threshold to the nearest bin would put the
  // line somewhere it is not, and the caption below says so in words instead.
  const inRange = data.threshold !== null &&
                  data.threshold >= lo && data.threshold <= hi;
  // Enough decimals to tell the bins apart: scores can span a very narrow
  // range, where three decimals render every tick identically.
  const span = hi - lo;
  const decimals = span > 0 ? Math.min(6, Math.max(3, Math.ceil(-Math.log10(span)) + 2)) : 4;
  const tickEvery = Math.max(1, Math.ceil(data.bins.length / 6));

  return (
    <div className="panel">
      <h2>Score distribution</h2>
      <p className="hint">
        How many samples landed at each score.{" "}
        {inRange
          ? "Everything left of the dashed line is flagged."
          : "The decision boundary falls outside this range — see below."}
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
                 interval={tickEvery - 1} minTickGap={24}
                 tickFormatter={(v: number) => v.toFixed(decimals)} />
          <YAxis stroke={AXIS} tick={{ fontSize: 11 }} tickLine={false}
                 axisLine={false} allowDecimals={false} width={44} />
          <Tooltip cursor={{ fill: "#ffffff0d" }} content={<BinTooltip />} />
          {inRange && (
            <ReferenceLine x={nearestCentre(data, data.threshold as number)}
                           stroke={ANOMALY} strokeDasharray="5 4"
                           strokeWidth={2}
                           label={{ value: "threshold", position: "top",
                                    fill: ANOMALY, fontSize: 11 }} />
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
          {lo.toFixed(5)} to {hi.toFixed(5)}.
          {!inRange && data.threshold < lo &&
            " The threshold is below every observed score, so nothing here could"
            + " fire — it is off the left of this chart, not drawn on it."}
          {!inRange && data.threshold > hi &&
            " The threshold is above every observed score, so everything here"
            + " would fire — it is off the right of this chart, not drawn on it."}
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
