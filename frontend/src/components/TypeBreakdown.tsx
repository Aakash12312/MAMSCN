import {
  Bar, BarChart, CartesianGrid, Cell, ResponsiveContainer,
  Tooltip, XAxis, YAxis,
} from "recharts";
import type { AnomalyType } from "../api";

const BAR = "#e76624";
const GRID = "#2a2a2a";
const AXIS = "#9c9c9c";

/** Which attack types the classifier named, for flagged samples.
 *
 *  Horizontal bars because the labels are words of uneven length and there
 *  are at most eight of them — rotated x-axis labels would be unreadable for
 *  no gain. */
export function TypeBreakdown({ rows }: { rows: AnomalyType[] }) {
  if (!rows.length) {
    return (
      <div className="panel">
        <h2>Anomalies by type</h2>
        <div className="empty">
          Nothing flagged in this window, so there is nothing to break down.
        </div>
      </div>
    );
  }

  const height = Math.max(150, rows.length * 34 + 40);

  return (
    <div className="panel">
      <h2>Anomalies by type</h2>
      <p className="hint">
        The label comes from a supervised classifier and is only as good as
        the eight types it was trained on. The detection itself does not
        depend on it.
      </p>
      <ResponsiveContainer width="100%" height={height}>
        <BarChart data={rows} layout="vertical"
                  margin={{ top: 0, right: 28, bottom: 0, left: 8 }}>
          <CartesianGrid stroke={GRID} horizontal={false} />
          <XAxis type="number" stroke={AXIS} tick={{ fontSize: 11 }}
                 tickLine={false} axisLine={{ stroke: GRID }}
                 allowDecimals={false} />
          <YAxis type="category" dataKey="type" stroke={AXIS}
                 tick={{ fontSize: 12 }} tickLine={false} axisLine={false}
                 width={104} />
          <Tooltip cursor={{ fill: "#ffffff0d" }} content={<TypeTooltip />} />
          {/* Rounded on the data end only, so bars stay anchored to zero. */}
          <Bar dataKey="count" fill={BAR} radius={[0, 4, 4, 0]} barSize={18}>
            {rows.map(row => <Cell key={row.type} fill={BAR} />)}
          </Bar>
        </BarChart>
      </ResponsiveContainer>
    </div>
  );
}

function TypeTooltip({ active, payload }: any) {
  if (!active || !payload?.length) return null;
  const row = payload[0].payload as AnomalyType;
  return (
    <div className="tooltip">
      <div className="t-label">{row.type}</div>
      <div className="t-row">
        <span>{row.count} flagged</span>
        <strong style={{ marginLeft: "auto" }}>
          {(row.share * 100).toFixed(0)}%
        </strong>
      </div>
    </div>
  );
}
