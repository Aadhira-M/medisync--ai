"""Threaded HTTP REST API and Static File Server for MediSync AI."""

from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
from pathlib import Path
from typing import Any, Tuple
from urllib.parse import urlparse

from pydantic import ValidationError

from app.config import DB_PATH, DEFAULT_HOST, DEFAULT_PORT, STATIC_DIR
from app.models import (
    BatchUpdateRequest,
    CopilotQueryRequest,
    ProcurementActionRequest,
    SimulationRequest,
    TransferActionRequest,
)
from app.seed_data import seed_database
from app.service import (
    get_dashboard_snapshot,
    handle_copilot_query,
    handle_procurement_action,
    handle_transfer_action,
    import_csv_inventory,
    reset_demo_data,
    run_what_if_simulation,
    upsert_inventory_batch,
)


def _json_response(status: int, payload: Any) -> Tuple[int, str, bytes]:
    body = json.dumps(payload, default=str).encode("utf-8")
    return status, "application/json; charset=utf-8", body


def dispatch_http_request(
    method: str,
    raw_path: str,
    body_bytes: bytes = b"",
    db_path: Path = DB_PATH,
    static_dir: Path = STATIC_DIR,
) -> Tuple[int, str, bytes]:
    """Route an HTTP request and return (status_code, content_type, body_bytes)."""
    path = urlparse(raw_path).path

    if method == "GET":
        if path == "/api/health":
            return _json_response(HTTPStatus.OK, {"status": "ok", "service": "MediSync AI"})

        if path == "/api/dashboard":
            try:
                snapshot = get_dashboard_snapshot(db_path=db_path)
                return _json_response(HTTPStatus.OK, snapshot)
            except Exception as exc:
                return _json_response(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})

        if path == "/" or not path.startswith("/api/"):
            clean = "index.html" if path == "/" else path.lstrip("/")
            target = (static_dir / clean).resolve()
            if not str(target).startswith(str(static_dir.resolve())) or not target.is_file():
                return _json_response(HTTPStatus.NOT_FOUND, {"error": "File not found"})
            ctype, _ = mimetypes.guess_type(str(target))
            return HTTPStatus.OK, f"{ctype or 'application/octet-stream'}; charset=utf-8", target.read_bytes()

        return _json_response(HTTPStatus.NOT_FOUND, {"error": "Endpoint not found"})

    if method == "POST":
        try:
            payload = json.loads(body_bytes.decode("utf-8")) if body_bytes else {}

            if path.startswith("/api/transfers/") and path.endswith("/action"):
                parts = path.strip("/").split("/")
                if len(parts) != 4:
                    return _json_response(HTTPStatus.BAD_REQUEST, {"error": "Invalid transfer path"})
                req = TransferActionRequest(**payload)
                res = handle_transfer_action(
                    proposal_id=parts[2],
                    action=req.action,
                    reviewer=req.reviewer,
                    note=req.note,
                    db_path=db_path,
                )
                return _json_response(HTTPStatus.OK, res)

            if path.startswith("/api/procurement/") and path.endswith("/action"):
                parts = path.strip("/").split("/")
                if len(parts) != 4:
                    return _json_response(HTTPStatus.BAD_REQUEST, {"error": "Invalid procurement path"})
                req = ProcurementActionRequest(**payload)
                res = handle_procurement_action(
                    order_id=parts[2],
                    action=req.action,
                    reviewer=req.reviewer,
                    db_path=db_path,
                )
                return _json_response(HTTPStatus.OK, res)

            if path == "/api/inventory/batch":
                req = BatchUpdateRequest(**payload)
                snap = upsert_inventory_batch(
                    facility_id=req.facility_id,
                    medicine_id=req.medicine_id,
                    batch_code=req.batch_code,
                    quantity=req.quantity,
                    expiry_date=req.expiry_date,
                    db_path=db_path,
                )
                return _json_response(HTTPStatus.OK, snap)

            if path == "/api/inventory/import-csv":
                csv_text = payload.get("csv", "")
                if not str(csv_text).strip():
                    return _json_response(HTTPStatus.BAD_REQUEST, {"error": "CSV content is empty."})
                snap = import_csv_inventory(str(csv_text), db_path=db_path)
                return _json_response(HTTPStatus.OK, snap)

            if path == "/api/simulate":
                req = SimulationRequest(**payload)
                snap = run_what_if_simulation(
                    facility_id=req.facility_id,
                    medicine_id=req.medicine_id,
                    demand_multiplier=req.demand_multiplier,
                    stock_override=req.stock_override,
                    db_path=db_path,
                )
                return _json_response(HTTPStatus.OK, snap)

            if path == "/api/copilot":
                req = CopilotQueryRequest(**payload)
                res = handle_copilot_query(
                    question=req.question,
                    facility_id=req.facility_id,
                    medicine_id=req.medicine_id,
                    db_path=db_path,
                )
                return _json_response(HTTPStatus.OK, res)

            if path == "/api/reset-demo":
                snap = reset_demo_data(db_path=db_path)
                return _json_response(HTTPStatus.OK, snap)

            return _json_response(HTTPStatus.NOT_FOUND, {"error": "Endpoint not found"})
        except ValidationError as exc:
            return _json_response(HTTPStatus.UNPROCESSABLE_ENTITY, {"error": exc.errors()})
        except ValueError as exc:
            return _json_response(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        except json.JSONDecodeError:
            return _json_response(HTTPStatus.BAD_REQUEST, {"error": "Invalid JSON body"})
        except Exception as exc:
            return _json_response(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})

    return _json_response(HTTPStatus.METHOD_NOT_ALLOWED, {"error": "Method not allowed"})


def make_handler(db_path: Path = DB_PATH, static_dir: Path = STATIC_DIR):
    """Create a request handler bound to a specific database and static directory."""

    class MediSyncHandler(BaseHTTPRequestHandler):
        server_version = "MediSyncAI/1.0"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            print(f"[MediSync] {self.address_string()} - {format % args}")

        def _send_tuple(self, status: int, content_type: str, body: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            if content_type.startswith("application/json"):
                self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            status, ctype, body = dispatch_http_request("GET", self.path, db_path=db_path, static_dir=static_dir)
            self._send_tuple(status, ctype, body)

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b""
            status, ctype, body = dispatch_http_request("POST", self.path, raw, db_path=db_path, static_dir=static_dir)
            self._send_tuple(status, ctype, body)

    return MediSyncHandler


def create_server(host: str = DEFAULT_HOST, port: int = DEFAULT_PORT, db_path: Path = DB_PATH) -> ThreadingHTTPServer:
    """Ensure DB is seeded and return an HTTP server instance."""
    seed_database(db_path=db_path, force=False)
    handler = make_handler(db_path=db_path)
    return ThreadingHTTPServer((host, port), handler)


def run_server(host: str = DEFAULT_HOST, port: int = DEFAULT_PORT, db_path: Path = DB_PATH) -> None:
    server = create_server(host=host, port=port, db_path=db_path)
    print(f"MediSync AI running at http://{host}:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down MediSync AI server.")
    finally:
        server.server_close()
