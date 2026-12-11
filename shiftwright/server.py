"""Optional HTTP adapter.

The static demo needs no server, but a live API makes the engine easy to embed
and gives judges a way to POST a scenario and get a trace back.  Hosted on any
Python runtime (Render/Fly/Cloud Run free tier) or behind a Cloudflare Worker
that forwards to it.

    python3 -m shiftwright serve --port 8787
    curl -s localhost:8787/api/scenarios | head
    curl -s -X POST localhost:8787/api/run -H 'content-type: application/json' \
         -d '{"scenario_id":"S15"}'
"""
from __future__ import annotations

import json
from pathlib import Path

from .export_web import ROOT
from .orchestrator import Orchestrator
from .ingest import load_artifacts


def create_app():
    from flask import Flask, jsonify, request, send_from_directory

    app = Flask(__name__, static_folder=None)
    docs = ROOT / "docs"
    scenarios_dir = ROOT / "data" / "scenarios"

    def folder_for(scenario_id: str) -> Path | None:
        for path in scenarios_dir.iterdir():
            if not path.is_dir():
                continue
            meta = json.loads((path / "meta.json").read_text(encoding="utf-8"))
            if meta["scenario_id"].lower() == scenario_id.lower():
                return path
        return None

    @app.get("/")
    def index():
        return send_from_directory(docs, "index.html")

    @app.get("/<path:asset>")
    def assets(asset: str):
        return send_from_directory(docs, asset)

    @app.get("/api/scenarios")
    def list_scenarios():
        items = []
        for path in sorted(scenarios_dir.iterdir()):
            if not path.is_dir():
                continue
            meta = json.loads((path / "meta.json").read_text(encoding="utf-8"))
            items.append(
                {
                    "id": meta["scenario_id"],
                    "title": meta["title"],
                    "category": meta["category"],
                    "expected": meta["expected"]["discrepancies"],
                }
            )
        return jsonify({"scenarios": items})

    @app.post("/api/run")
    def run():
        payload = request.get_json(silent=True) or {}
        scenario_id = str(payload.get("scenario_id", ""))
        folder = folder_for(scenario_id)
        if folder is None:
            return jsonify({"error": "unknown scenario_id"}), 404
        result = Orchestrator(allow_external=bool(payload.get("allow_external", False))).run(folder)
        return jsonify(result)

    @app.get("/api/scenario/<scenario_id>")
    def scenario(scenario_id: str):
        folder = folder_for(scenario_id)
        if folder is None:
            return jsonify({"error": "unknown scenario_id"}), 404
        raw = load_artifacts(folder)
        return jsonify(raw)

    @app.get("/api/health")
    def health():
        return jsonify({"ok": True, "scenarios": len([p for p in scenarios_dir.iterdir() if p.is_dir()])})

    return app


def serve(host: str = "127.0.0.1", port: int = 8787) -> None:
    app = create_app()
    app.run(host=host, port=port)
