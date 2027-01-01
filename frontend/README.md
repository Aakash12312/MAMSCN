# MAMSCN dashboard

React + Vite + Recharts. Replaces the Grafana panels.

```bash
npm install
npm run dev     # :5173, proxies /api to FastAPI on :8000
npm run build   # -> dist/, which the FastAPI app serves at /
```

The API must be running for any data to appear: `uvicorn api.main:app --port 8000`.

| file | what it does |
|---|---|
| `src/api.ts` | typed client; every call goes through `/api` |
| `src/App.tsx` | window selector, 15s polling, layout |
| `src/components/Tiles.tsx` | samples, anomalies, rate, devices |
| `src/components/Timeline.tsx` | samples vs anomalies over time, one y-axis |
| `src/components/ScoreTimeline.tsx` | mean score vs the model's threshold |
| `src/components/ScoreDistribution.tsx` | score histogram split at the boundary |
| `src/components/TypeBreakdown.tsx` | flagged samples by attack type |
| `src/components/Tables.tsx` | recent anomalies, devices, and the model card |
| `src/theme.css` | dark theme; chart colours live here as CSS variables |

The two chart series use a palette checked for colour-vision separation
against the dark surface. If you change them, keep the contrast.
