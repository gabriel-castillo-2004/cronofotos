"""Stdlib ThreadingHTTPServer fallback handler for environments without FastAPI."""

from __future__ import annotations

import http.server
import ipaddress
import json
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from photo_organizer.api.multipart import parse_multipart_form as _parse_multipart_form
from photo_organizer.services.app_core import _LocalAppCore
from photo_organizer.services.smart_albums_service import ApiError

ALLOWED_HOSTS = {"127.0.0.1", "localhost", "::1"}
TAILSCALE_CGNAT = ipaddress.ip_network("100.64.0.0/10")

_STATIC_MAP = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "application/javascript; charset=utf-8"),
}


def _is_local_or_lan_host(host: str) -> bool:
    if not host:
        return True
    if host in ALLOWED_HOSTS or host.endswith(".ts.net"):
        return True
    try:
        ip = ipaddress.ip_address(host.strip("[]"))
        return ip.is_loopback or ip.is_private or (isinstance(ip, ipaddress.IPv4Address) and ip in TAILSCALE_CGNAT)
    except ValueError:
        return False


def is_allowed_origin(method: str, host_header: str, origin: str | None) -> tuple[bool, str]:
    """Validate Host and Origin headers for mutating HTTP methods."""
    if method not in {"POST", "PUT", "PATCH", "DELETE"}:
        return True, ""
    host = host_header.rsplit(":", 1)[0].lower()
    if not _is_local_or_lan_host(host):
        return False, "Forbidden Host"
    if origin and not _is_local_or_lan_host((urlparse(origin).hostname or "").lower()):
        return False, "Forbidden Origin"
    return True, ""


def _handle_get_dynamic(core: _LocalAppCore, path: str) -> tuple[int, str, Any] | None:
    if path.startswith("/api/thumbnails/"):
        return 200, "bytes:image/jpeg", core.get_thumbnail(path.split("/api/thumbnails/", 1)[1])
    if path.startswith("/api/people/") and path.endswith("/image"):
        pid = path.split("/api/people/", 1)[1].rsplit("/image", 1)[0]
        data, ctype = core.get_person_image(pid)
        return 200, f"bytes:{ctype}", data
    if path.startswith("/api/faces/clusters/") and path.endswith("/image"):
        cid = path.split("/api/faces/clusters/", 1)[1].rsplit("/image", 1)[0]
        data, ctype = core.get_face_cluster_image(cid)
        return 200, f"bytes:{ctype}", data
    return None


def _handle_get_api(core: _LocalAppCore, path: str, qs: dict[str, list[str]]) -> tuple[int, str, Any] | None:
    exact = {
        "/api/health": lambda: core.health(),
        "/api/settings": lambda: core.get_settings(),
        "/api/settings/places": lambda: core.list_places(),
        "/api/export/summary": lambda: core.export_summary(qs.get("job_id", [None])[0]),
        "/api/scan/status": lambda: core.scan_status(),
        "/api/smart-albums": lambda: core.list_smart_albums(qs.get("job_id", [None])[0]),
        "/api/tree/snapshots": lambda: core.list_snapshots(qs.get("job_id", [None])[0]),
        "/api/tree/plan/export": lambda: core.export_tree_plan(qs.get("job_id", [None])[0]),
        "/api/people": lambda: core.list_people(),
        "/api/faces/discover/status": lambda: core.get_face_discovery_status(),
    }
    if path in exact:
        return 200, "json", exact[path]()
    if path == "/api/tree":
        return (
            200,
            "json",
            core.get_tree(
                job_id=qs.get("job_id", [None])[0],
                folder=qs.get("folder", [None])[0],
                page=int(qs.get("page", ["1"])[0]),
                page_size=int(qs.get("page_size", ["50"])[0]),
                q=qs.get("q", [None])[0],
                tags=qs.get("tags", [None])[0],
                date_from=qs.get("date_from", [None])[0],
                date_to=qs.get("date_to", [None])[0],
                orientation=qs.get("orientation", [None])[0],
            ),
        )
    if path == "/api/faces/clusters":
        inc = qs.get("include_ignored", ["false"])[0].lower() in {"1", "true", "yes"}
        return 200, "json", core.list_face_clusters(include_ignored=inc)
    return _handle_get_dynamic(core, path)


def _handle_post_tree_or_ai(core: _LocalAppCore, path: str, body: dict[str, Any]) -> Any:
    routes = {
        "/api/tree/folders/rename": lambda: core.rename_folder(
            body["job_id"], body["old_folder"], body["new_folder"]
        ),
        "/api/tree/rename": lambda: core.rename_folder(body["job_id"], body["old_folder"], body["new_folder"]),
        "/api/tree/folders/merge": lambda: core.merge_folders(
            body["job_id"], body.get("from_folders") or body.get("from_folder", ""), body["to_folder"]
        ),
        "/api/tree/merge": lambda: core.merge_folders(
            body["job_id"], body.get("from_folders") or body.get("from_folder", ""), body["to_folder"]
        ),
        "/api/tree/split": lambda: core.split_folder(
            body["job_id"],
            body["folder"],
            mode=str(body.get("mode") or "day"),
            gps_distance_km=float(body.get("gps_distance_km") or 10.0),
        ),
        "/api/tree/recluster": lambda: core.recluster_tree(
            body["job_id"],
            time_gap_hours=float(body.get("time_gap_hours") or 24.0),
            gps_distance_km=float(body.get("gps_distance_km") or 25.0),
            separate_captures=bool(body.get("separate_captures", True)),
            preserve_manual=bool(body.get("preserve_manual", True)),
        ),
        "/api/tree/folders/create": lambda: core.create_folder(body["job_id"], body["folder"]),
        "/api/tree/items/move": lambda: core.move_item(body["job_id"], body["item_id"], body["to_folder"]),
        "/api/tree/clean-generic-names": lambda: core.clean_generic_names(body["job_id"]),
        "/api/tree/snapshots": lambda: core.create_snapshot(body["job_id"], body["name"]),
        "/api/tree/ai-suggestions": lambda: core.get_ai_tree_suggestions(body.get("job_id")),
        "/api/tree/apply-suggestions": lambda: core.apply_ai_tree_suggestions(
            body["job_id"], body.get("suggestions", [])
        ),
        "/api/tree/plan/export": lambda: core.export_tree_plan(body.get("job_id")),
        "/api/tree/plan/import": lambda: core.import_tree_plan(
            body.get("job_id"), body.get("plan"), body.get("plan_path")
        ),
        "/api/tree/refine": lambda: core.refine_tree(
            body.get("job_id"), body.get("dest_dir"), body.get("plan"), body.get("plan_path")
        ),
        "/api/tree/ai-debate": lambda: core.run_ai_debate(
            body.get("job_id"), resume=bool(body.get("resume", False))
        ),
    }
    handler = routes.get(path)
    return handler() if handler is not None else None


def _handle_post_api(core: _LocalAppCore, path: str, body: dict[str, Any]) -> Any:
    if path.startswith("/api/faces/clusters/"):
        cluster_id = path.split("/api/faces/clusters/", 1)[1].strip("/")
        return core.update_face_cluster_entry(cluster_id, label=body.get("label"), ignored=body.get("ignored"))
    if path.startswith("/api/tree/snapshots/") and path.endswith("/restore"):
        snap_id = path.split("/api/tree/snapshots/", 1)[1].rsplit("/restore", 1)[0].strip("/")
        return core.restore_snapshot(snap_id)
    routes = {
        "/api/settings": lambda: core.update_settings(body),
        "/api/settings/places": lambda: core.add_place(
            body["name"], float(body["lat"]), float(body["lon"]), float(body.get("radius_km", 1.0))
        ),
        "/api/media/batch-classify": lambda: core.batch_classify(body["job_id"], body.get("items", [])),
        "/api/system/browse-folder": lambda: core.browse_folder(body.get("initial_dir")),
        "/api/scan/start": lambda: core.scan_start(body),
        "/api/scan/pause": lambda: core.scan_pause(),
        "/api/scan/resume": lambda: core.scan_resume(),
        "/api/smart-albums": lambda: core.create_smart_album(body, body.get("job_id")),
        "/api/ai/classify": lambda: core.ai_classify(
            body.get("item_ids", []),
            bool(body.get("confirmed", False)),
            batch_size=int(body.get("batch_size") or 100),
            solo_primer_lote=bool(body.get("solo_primer_lote", False)),
        ),
        "/api/ai/regenerate": lambda: core.regenerate_ai_names(body["job_id"]),
        "/api/ai/cancel": lambda: core.cancel_ai(),
        "/api/ai/enrich-catalog": lambda: core.enrich_catalog(
            body.get("job_id"), preserve_manual=bool(body.get("preserve_manual", True))
        ),
        "/api/faces/discover": lambda: core.start_face_discovery(body.get("job_id")),
        "/api/export": lambda: core.export_tree(
            body["job_id"],
            batch_size=int(body.get("batch_size") or 100),
            solo_primer_lote=bool(body.get("solo_primer_lote", False)),
            incremental_mode=body.get("incremental_mode"),
            master_index_path=body.get("master_index_path"),
            only_pending=bool(body.get("only_pending", True)),
        ),
        "/api/open-destination": lambda: core.open_destination(body.get("job_id"), body.get("path")),
        "/api/system/open-folder": lambda: core.open_system_folder(body.get("job_id"), body.get("path")),
    }
    handler = routes.get(path)
    return handler() if handler is not None else _handle_post_tree_or_ai(core, path, body)


def _serve_static_path(handler: Any, static_dir: Path, path: str) -> bool:
    if path in _STATIC_MAP:
        fn, ct = _STATIC_MAP[path]
        handler._send_bytes(200, ct, (static_dir / fn).read_bytes())
        return True
    if path.startswith("/static/"):
        rel = path[len("/static/") :]
        base = static_dir.resolve()
        cand = (base / rel).resolve()
        if cand.is_file() and cand.is_relative_to(base):
            ext = cand.suffix.lower()
            ct = {
                ".js": "application/javascript; charset=utf-8",
                ".css": "text/css; charset=utf-8",
                ".html": "text/html; charset=utf-8",
                ".svg": "image/svg+xml",
            }.get(ext, "application/octet-stream")
            handler._send_bytes(200, ct, cand.read_bytes())
            return True
    return False


def _dispatch_get(
    handler: Any,
    core: _LocalAppCore,
    static_dir: Path,
    path: str,
    qs: dict[str, list[str]],
) -> None:
    if _serve_static_path(handler, static_dir, path):
        return
    if path == "/api/events":
        handler._send_bytes(200, "text/event-stream", f"data: {json.dumps(core.scan_status())}\n\n".encode("utf-8"))
        return
    res = _handle_get_api(core, path, qs)
    if res is None:
        handler._send_json(404, {"detail": "Not found"})
        return
    code, kind, data = res
    if kind == "json":
        handler._send_json(code, data)
    else:
        handler._send_bytes(code, kind.split(":", 1)[1], data)


def _dispatch_post(handler: Any, core: _LocalAppCore, path: str, raw: bytes) -> None:
    if path == "/api/people":
        fields, files = _parse_multipart_form(handler.headers.get("content-type", ""), raw)
        ft = files.get("file") or files.get("image") or next(iter(files.values()), None)
        if ft is None:
            raise ApiError(400, "Falta el archivo de imagen")
        handler._send_json(200, core.add_person(fields.get("label", ""), ft[0], ft[1]))
        return
    body = json.loads(raw.decode("utf-8")) if raw else {}
    res = _handle_post_api(core, path, body)
    if res is not None:
        handler._send_json(200, res)
    else:
        handler._send_json(404, {"detail": "Not found"})


class _BaseLocalHandler(http.server.BaseHTTPRequestHandler):
    _core: _LocalAppCore
    _static_dir: Path

    def log_message(self, format: str, *args: object) -> None:
        return None

    def _send_bytes(self, code: int, ctype: str, data: bytes) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _send_json(self, code: int, payload: Any) -> None:
        self._send_bytes(code, "application/json; charset=utf-8", json.dumps(payload).encode("utf-8"))

    def _read_body(self) -> bytes:
        length = int(self.headers.get("Content-Length", "0") or 0)
        return self.rfile.read(length) if length > 0 else b""

    def _check_origin(self) -> bool:
        ok, msg = is_allowed_origin(self.command, self.headers.get("Host", ""), self.headers.get("Origin"))
        if not ok:
            self._send_json(403, {"detail": msg})
        return ok

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        try:
            _dispatch_get(self, self._core, self._static_dir, parsed.path, parse_qs(parsed.query))
        except ApiError as exc:
            self._send_json(exc.status_code, {"detail": exc.detail})

    def do_POST(self) -> None:
        if not self._check_origin():
            return
        try:
            _dispatch_post(self, self._core, urlparse(self.path).path, self._read_body())
        except ApiError as exc:
            self._send_json(exc.status_code, {"detail": exc.detail})
        except Exception as exc:
            self._send_json(400, {"detail": str(exc)})

    def do_PUT(self) -> None:
        if not self._check_origin():
            return
        path, raw = urlparse(self.path).path, self._read_body()
        try:
            body = json.loads(raw.decode("utf-8")) if raw else {}
            if path.startswith("/api/smart-albums/"):
                aid = path.split("/api/smart-albums/", 1)[1]
                self._send_json(200, self._core.update_smart_album(aid, body, body.get("job_id")))
            else:
                self._send_json(404, {"detail": "Not found"})
        except ApiError as exc:
            self._send_json(exc.status_code, {"detail": exc.detail})

    def do_PATCH(self) -> None:
        if not self._check_origin():
            return
        path, raw = urlparse(self.path).path, self._read_body()
        try:
            body = json.loads(raw.decode("utf-8")) if raw else {}
            if path.startswith("/api/faces/clusters/"):
                cid = path.split("/api/faces/clusters/", 1)[1]
                self._send_json(
                    200,
                    self._core.update_face_cluster_entry(cid, label=body.get("label"), ignored=body.get("ignored")),
                )
            else:
                self._send_json(404, {"detail": "Not found"})
        except ApiError as exc:
            self._send_json(exc.status_code, {"detail": exc.detail})

    def do_DELETE(self) -> None:
        if not self._check_origin():
            return
        path = urlparse(self.path).path
        try:
            if path.startswith("/api/people/"):
                self._send_json(200, self._core.delete_person(path.split("/api/people/", 1)[1]))
            elif path.startswith("/api/smart-albums/"):
                self._send_json(200, self._core.delete_smart_album(path.split("/api/smart-albums/", 1)[1]))
            elif path.startswith("/api/settings/places/"):
                self._send_json(200, self._core.delete_place(path.split("/api/settings/places/", 1)[1]))
            else:
                self._send_json(404, {"detail": "Not found"})
        except ApiError as exc:
            self._send_json(exc.status_code, {"detail": exc.detail})


def make_stdlib_handler(core: _LocalAppCore) -> type[http.server.BaseHTTPRequestHandler]:
    """Build a ThreadingHTTPServer handler backed by _LocalAppCore."""

    class LocalHandler(_BaseLocalHandler):
        _core = core
        _static_dir = core.cfg.static_dir

    return LocalHandler
