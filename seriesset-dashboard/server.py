#!/usr/bin/env python3
"""Local web dashboard server for internal NFS seriesset & datacard JSON workflows."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
from pathlib import Path
import threading
import traceback
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, urlparse
import uuid

import pipeline_adapter as adapter


STATIC_DIR = Path(__file__).resolve().parent / "static"


class JobManager:
    """Thread-safe tracker for background smart-scan jobs."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._jobs: Dict[str, Dict[str, Any]] = {}

    def create(self, kind: str, label: str) -> str:
        job_id = uuid.uuid4().hex[:12]
        with self._lock:
            self._jobs[job_id] = {
                "jobID": job_id,
                "kind": kind,
                "label": label,
                "status": "queued",
                "createdAt": datetime.now(timezone.utc).isoformat(),
                "updatedAt": datetime.now(timezone.utc).isoformat(),
                "progress": {"phase": "queued", "message": "Queued", "processed": 0, "total": 0},
                "result": None,
                "error": None,
            }
        return job_id

    def update(self, job_id: str, **fields: Any) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return
            job.update(fields)
            job["updatedAt"] = datetime.now(timezone.utc).isoformat()

    def get(self, job_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            job = self._jobs.get(job_id)
            return dict(job) if job else None

    def launch_smart_scan(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        label = payload.get("brain") or str(payload.get("inputDir", "folder"))
        job_id = self.create("smart-scan", str(label))

        def worker() -> None:
            self.update(job_id, status="running")
            try:
                result = adapter.smart_scan_to_seriesset(
                    payload,
                    progress_cb=lambda p: self.update(job_id, progress=p),
                )
                self.update(
                    job_id,
                    status="completed",
                    progress={
                        "phase": "done",
                        "message": f"Ready: {result['summary']['selectedSections']} sections",
                        "processed": 1,
                        "total": 1,
                    },
                    result=result,
                )
            except Exception as exc:
                self.update(
                    job_id,
                    status="failed",
                    error=str(exc),
                    progress={"phase": "error", "message": str(exc), "processed": 0, "total": 0},
                )

        threading.Thread(target=worker, daemon=True).start()
        return self.get(job_id) or {"jobID": job_id}


def _find_local_thumbnail_file(search_dirs: List[Path], thumbname: str) -> Optional[Path]:
    """Locate an existing PNG/JPG thumbnail inside allowed local directories only."""
    basename = Path(thumbname).name
    if not basename or basename in (".", ".."):
        return None
    suffix = Path(basename).suffix.lower()
    if suffix not in (".png", ".jpg", ".jpeg", ".jp2", ""):
        return None

    stem = Path(basename).stem
    plain = stem
    for sfx in ("_lossy", "_lossless"):
        if plain.lower().endswith(sfx):
            plain = plain[:-len(sfx)]
            break

    for directory in search_dirs:
        if not directory.is_dir():
            continue
        resolved_dir = directory.resolve()
        if suffix in (".png", ".jpg", ".jpeg"):
            direct = (resolved_dir / basename).resolve()
            if direct.parent == resolved_dir and direct.is_file():
                return direct
        for ext in (".png", ".jpg", ".jpeg"):
            for base in (plain, stem):
                cand = (resolved_dir / (base + ext)).resolve()
                if cand.parent == resolved_dir and cand.is_file():
                    return cand
    return None


def make_handler(
    jobs: JobManager,
    default_output_dir: Optional[Path] = None,
    default_datacard_dir: Optional[Path] = None,
) -> type:
    """Create an HTTP request handler bound to the shared JobManager."""

    class DashboardHandler(BaseHTTPRequestHandler):
        server_version = "SeriessetGenerator/2.0"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A003
            return

        def _send_json(self, code: int, payload: Any) -> None:
            body = json.dumps(payload, allow_nan=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _read_json_body(self) -> Dict[str, Any]:
            raw_len = self.headers.get("Content-Length", "0")
            try:
                length = int(raw_len)
            except ValueError as exc:
                raise ValueError("Invalid Content-Length") from exc
            if length <= 0:
                return {}
            if length > 50 * 1024 * 1024:
                raise ValueError("Request body too large (max 50MB)")
            raw = self.rfile.read(length)
            data = json.loads(raw.decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError("JSON request body must be an object")
            return data

        def _serve_static(self, rel_path: str) -> None:
            clean = rel_path.lstrip("/") or "index.html"
            candidate = (STATIC_DIR / clean).resolve()
            if STATIC_DIR.resolve() not in candidate.parents and candidate != STATIC_DIR.resolve():
                self.send_error(HTTPStatus.FORBIDDEN)
                return
            if not candidate.is_file():
                candidate = STATIC_DIR / "index.html"
            content = candidate.read_bytes()
            ctype, _ = mimetypes.guess_type(str(candidate))
            self.send_response(HTTPStatus.OK)
            is_text = (ctype or "").startswith("text/") or ctype == "application/javascript"
            self.send_header(
                "Content-Type",
                f"{ctype or 'application/octet-stream'}; charset=utf-8" if is_text else (ctype or "application/octet-stream"),
            )
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def _serve_thumbnail(self, params: Dict[str, List[str]]) -> None:
            thumb_dir_raw = (params.get("dir") or [""])[0].strip()
            input_dir_raw = (params.get("inputDir") or [""])[0].strip()
            thumbname = (params.get("thumbname") or [""])[0].strip()
            postfilepath = (params.get("postfilepath") or [""])[0].strip()
            if (not thumb_dir_raw and not input_dir_raw) or not thumbname:
                self.send_error(HTTPStatus.BAD_REQUEST, "dir or inputDir, plus thumbname are required")
                return

            if Path(thumbname).suffix.lower() not in (".png", ".jpg", ".jpeg"):
                self.send_error(HTTPStatus.FORBIDDEN, "Invalid thumbnail file")
                return

            search_dirs: List[Path] = []
            if input_dir_raw:
                in_root = Path(input_dir_raw).expanduser().resolve()
                if postfilepath and thumbname.startswith(postfilepath):
                    rel_part = thumbname[len(postfilepath):].lstrip("/")
                    rel_parent = Path(rel_part).parent
                    if str(rel_parent) not in ("", "."):
                        nested = (in_root / rel_parent).resolve()
                        if in_root in nested.parents:
                            search_dirs.append(nested)
                search_dirs.append(in_root)
            if thumb_dir_raw:
                search_dirs.append(Path(thumb_dir_raw).expanduser())

            candidate = _find_local_thumbnail_file(search_dirs, thumbname)
            if candidate is None:
                self.send_error(HTTPStatus.NOT_FOUND, "Thumbnail image not found")
                return

            data = candidate.read_bytes()
            ctype, _ = mimetypes.guess_type(str(candidate))
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", ctype or "image/png")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            params = parse_qs(parsed.query)
            try:
                if path == "/api/bootstrap":
                    data = adapter.get_bootstrap_info()
                    if default_output_dir:
                        data["defaultOutputDir"] = str(default_output_dir)
                    if default_datacard_dir:
                        data["defaultDatacardDir"] = str(default_datacard_dir)
                    elif default_output_dir:
                        data["defaultDatacardDir"] = str(default_output_dir)
                    self._send_json(HTTPStatus.OK, data)
                elif path == "/api/browse":
                    dir_arg = (params.get("path") or [None])[0]
                    self._send_json(HTTPStatus.OK, adapter.browse_directory(dir_arg))
                elif path.startswith("/api/jobs/"):
                    job_id = path.split("/api/jobs/", 1)[1].strip("/")
                    job = jobs.get(job_id)
                    if not job:
                        self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown job {job_id}"})
                    else:
                        self._send_json(HTTPStatus.OK, job)
                elif path == "/api/thumbnail":
                    self._serve_thumbnail(params)
                elif path == "/api/path-status":
                    out_raw = (params.get("outputPath") or [""])[0].strip()
                    dc_raw = (params.get("datacardPath") or [""])[0].strip()
                    out_exists = bool(out_raw) and Path(out_raw).expanduser().is_file()
                    dc_exists = bool(dc_raw) and Path(dc_raw).expanduser().is_file()
                    self._send_json(HTTPStatus.OK, {
                        "outputExists": out_exists,
                        "datacardExists": dc_exists,
                    })
                elif not path.startswith("/api/"):
                    self._serve_static(path)
                else:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown endpoint {path}"})
            except FileNotFoundError as exc:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
            except (ValueError, NotADirectoryError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            except Exception as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc), "trace": traceback.format_exc()})

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            try:
                body = self._read_json_body()
                if path == "/api/smart-scan":
                    if default_output_dir and not body.get("outputDir"):
                        body["outputDir"] = str(default_output_dir)
                    if default_datacard_dir and not body.get("datacardDir"):
                        body["datacardDir"] = str(default_datacard_dir)
                    self._send_json(HTTPStatus.OK, adapter.smart_scan_to_seriesset(body))
                elif path == "/api/jobs/smart-scan":
                    if default_output_dir and not body.get("outputDir"):
                        body["outputDir"] = str(default_output_dir)
                    if default_datacard_dir and not body.get("datacardDir"):
                        body["datacardDir"] = str(default_datacard_dir)
                    self._send_json(HTTPStatus.ACCEPTED, jobs.launch_smart_scan(body))
                elif path == "/api/seriesset/save":
                    self._send_json(HTTPStatus.OK, adapter.save_seriesset_json(body))
                elif path == "/api/datacard/save":
                    self._send_json(HTTPStatus.OK, adapter.save_datacard_json(body))
                else:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown endpoint {path}"})
            except FileNotFoundError as exc:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
            except (ValueError, KeyError, json.JSONDecodeError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            except Exception as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc), "trace": traceback.format_exc()})

    return DashboardHandler


def create_server(
    host: str = "127.0.0.1",
    port: int = 8765,
    output_dir: Optional[Path] = None,
    datacard_dir: Optional[Path] = None,
) -> ThreadingHTTPServer:
    jobs = JobManager()
    handler = make_handler(jobs, default_output_dir=output_dir, default_datacard_dir=datacard_dir)
    return ThreadingHTTPServer((host, port), handler)


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the Seriesset Generator Dashboard.")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host. Default: 127.0.0.1")
    parser.add_argument("--port", type=int, default=8765, help="Bind port. Default: 8765")
    parser.add_argument("--output-dir", type=Path, default=adapter.DEFAULT_OUTPUT_DIR,
                        help=f"Default output directory for seriesset JSONs. Default: {adapter.DEFAULT_OUTPUT_DIR}")
    parser.add_argument("--datacard-dir", type=Path, default=None,
                        help="Default output directory for datacard JSONs. Defaults to --output-dir.")
    args = parser.parse_args()

    out_dir = args.output_dir.expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    dc_dir = (args.datacard_dir.expanduser().resolve() if args.datacard_dir else out_dir)
    dc_dir.mkdir(parents=True, exist_ok=True)
    server = create_server(args.host, args.port, output_dir=out_dir, datacard_dir=dc_dir)
    print(f"Seriesset Generator running at http://{args.host}:{args.port}")
    print(f"Default seriesset output dir: {out_dir}")
    print(f"Default datacard output dir:  {dc_dir}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down...")
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
