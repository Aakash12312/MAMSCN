"""Dashboard API.

    uvicorn api.main:app --port 8000 --reload

Replaces Grafana. Grafana was pointed straight at the MySQL table, which
meant every panel was a SQL query written in the UI: the anomaly logic, the
thresholds and the model's own metadata lived nowhere the application could
see them. Here the API owns those, so the dashboard can show what the model
is as well as what it found -- including the threshold it was trained with.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from api.sources import get_source

log = logging.getLogger("mamscn.api")

app = FastAPI(
    title="MAMSCN dashboard API",
    version="1.0.0",
    description="Network telemetry and anomaly detection for the dashboard.",
)

# The Vite dev server runs on another port; in production the built frontend
# is served from this app and no cross-origin request happens at all.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["GET"],
    allow_headers=["*"],
)

_source = None


def source():
    global _source
    if _source is None:
        _source = get_source()
        log.info("data source: %s", _source.name)
    return _source


@app.get("/api/health")
def health() -> dict[str, Any]:
    detail = source().health()
    return {"status": "ok" if detail.get("ok") else "degraded", **detail}


@app.get("/api/summary")
def summary(minutes: int = Query(60, ge=1, le=10080)) -> dict[str, Any]:
    return source().summary(minutes)


@app.get("/api/series")
def series(
    minutes: int = Query(60, ge=1, le=10080),
    bucket_seconds: int = Query(60, ge=10, le=3600),
) -> list[dict[str, Any]]:
    return source().series(minutes, bucket_seconds)


@app.get("/api/anomalies")
def anomalies(
    minutes: int = Query(1440, ge=1, le=10080),
    limit: int = Query(100, ge=1, le=1000),
) -> list[dict[str, Any]]:
    return source().anomalies(minutes, limit)


@app.get("/api/anomaly-types")
def anomaly_types(minutes: int = Query(1440, ge=1, le=10080)) -> list[dict[str, Any]]:
    return source().anomaly_types(minutes)


@app.get("/api/score-histogram")
def score_histogram(
    minutes: int = Query(1440, ge=1, le=10080),
    bins: int = Query(24, ge=4, le=60),
) -> dict[str, Any]:
    """Score distribution, with the model's threshold so it can be drawn.

    The threshold comes from the artifact rather than the caller: a chart
    that drew the boundary in the wrong place would be worse than one that
    drew none.
    """
    result = source().score_histogram(minutes, bins)
    try:
        from detection.artifact import load
        result["threshold"] = load().threshold
    except Exception:
        result["threshold"] = None
    return result


@app.get("/api/devices")
def devices(minutes: int = Query(1440, ge=1, le=10080)) -> list[dict[str, Any]]:
    return source().devices(minutes)


@app.get("/api/model")
def model() -> dict[str, Any]:
    """What the detector is, so the dashboard can show it.

    Grafana could show the anomalies but never this: the threshold and the
    held-out metrics lived in a pickle and a hardcoded constant.
    """
    try:
        from detection.artifact import load
        artifact = load()
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=503,
            detail="no trained model; run: python -m detection.train",
        ) from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return artifact.summary()


# ----------------------------------------------------- built frontend
_DIST = Path(__file__).resolve().parent.parent / "frontend" / "dist"
if _DIST.exists():
    app.mount("/assets", StaticFiles(directory=_DIST / "assets"), name="assets")

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(_DIST / "index.html")
