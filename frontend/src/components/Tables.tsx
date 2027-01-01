import type { Anomaly, Device, ModelInfo } from "../api";

const when = (iso: string | null) =>
  iso ? new Date(iso).toLocaleString() : "—";

export function Anomalies({ rows }: { rows: Anomaly[] }) {
  return (
    <div className="panel">
      <h2>Recent anomalies</h2>
      <p className="hint">
        Samples scoring below the model's trained threshold, newest first.
      </p>
      {rows.length === 0 ? (
        <div className="empty">
          Nothing flagged in this window. With a healthy network that is the
          expected result.
        </div>
      ) : (
        <table>
          <thead>
            <tr>
              <th>When</th><th>Device</th><th>Type</th>
              <th className="num">Score</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row, i) => (
              <tr key={`${row.host}-${row.timestamp}-${i}`}>
                <td>{when(row.timestamp)}</td>
                <td>{row.host} <span style={{ color: "var(--text-secondary)" }}>
                  {row.ip}</span></td>
                <td>{row.type ?? "unclassified"}</td>
                <td className="num">{row.score ?? "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}

export function Devices({ rows }: { rows: Device[] }) {
  return (
    <div className="panel">
      <h2>Devices</h2>
      <p className="hint">Polling volume and flagged share per device.</p>
      {rows.length === 0 ? (
        <div className="empty">No devices reporting.</div>
      ) : (
        <table>
          <thead>
            <tr>
              <th>Device</th><th className="num">Samples</th>
              <th className="num">Anomalies</th><th className="num">Rate</th>
              <th>Last seen</th>
            </tr>
          </thead>
          <tbody>
            {rows.map(row => (
              <tr key={row.host}>
                <td>{row.host}</td>
                <td className="num">{row.samples}</td>
                <td className="num">{row.anomalies}</td>
                <td className="num">{(row.anomaly_rate * 100).toFixed(1)}%</td>
                <td>{when(row.last_seen)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}

/** Grafana could show what the model found, never what the model is:
 *  the threshold was a constant in the consumer and the metrics existed
 *  only in a training log. */
export function Model({ info, error }: { info: ModelInfo | null; error?: string }) {
  if (error) {
    return (
      <div className="panel">
        <h2>Detector</h2>
        <div className="empty">{error}</div>
      </div>
    );
  }
  if (!info) return null;
  const m = info.metrics ?? {};
  return (
    <div className="panel">
      <h2>Detector</h2>
      <p className="hint">{info.notes}</p>
      <dl className="kv">
        <dt>Threshold</dt>
        <dd>{info.threshold.toFixed(6)} ({info.threshold_criterion})</dd>
        <dt>Trained on</dt>
        <dd>{info.training_rows} normal samples, {info.feature_names.length} features</dd>
        <dt>Trained at</dt><dd>{when(info.trained_at)}</dd>
        <dt>Held-out F1</dt><dd>{m.f1 ?? "—"}</dd>
        <dt>Precision / recall</dt><dd>{m.precision ?? "—"} / {m.recall ?? "—"}</dd>
        <dt>ROC AUC</dt><dd>{m.roc_auc ?? "—"}</dd>
        <dt>False positive rate</dt><dd>{m.false_positive_rate ?? "—"}</dd>
        <dt>scikit-learn</dt><dd>{info.sklearn_version}</dd>
      </dl>
    </div>
  );
}
