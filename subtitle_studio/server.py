from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

from .errors import StaleAdmissionError, StudioError
from .studio import FontStudio


def _query_int(query: dict[str, list[str]], key: str, default: int) -> int:
    if key not in query:
        return default
    return int(query[key][0])


def _card_desk(studio: FontStudio):
    from .cards import CardDesk
    from pathlib import Path

    store = Path(studio.store_dir) if studio.store_dir is not None else None
    return CardDesk(studio, store_dir=(store / "cards") if store else None)


def _controller(desk, current_shift: str | None = None):
    from .gate import ChannelController
    from pathlib import Path

    store = Path(desk.store_dir) if desk.store_dir is not None else None
    return ChannelController(
        desk,
        trusted_signer=desk.signer,
        store_dir=(store / "gate") if store else None,
        current_shift=current_shift,
    )


def make_handler(studio: FontStudio) -> type[BaseHTTPRequestHandler]:
    desk = _card_desk(studio)

    class Handler(BaseHTTPRequestHandler):
        server_version = "SubtitleStudio/1.0"

        def log_message(self, fmt: str, *args: Any) -> None:
            # Keep acceptance terminals clean; errors are returned as JSON.
            return

        def _json(self, status: int, payload: Any) -> None:
            body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _read_json(self, max_bytes: int) -> Any:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0:
                raise StudioError("request body must be JSON")
            if length > max_bytes:
                raise StudioError(f"request body exceeds {max_bytes} bytes")
            raw = self.rfile.read(length)
            return json.loads(raw.decode("utf-8"))

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path.strip("/")
            query = parse_qs(parsed.query)
            try:
                if path == "" or path == "api":
                    self._json(200, {
                        "service": "subtitle-studio",
                        "endpoints": [
                            "GET /api/packages",
                            "POST /api/packages/import",
                            "GET /api/packages/<id>/promises",
                            "GET /api/admissions/<id>/verify",
                            "POST /api/layouts/lock",
                            "GET /api/locks/<id>",
                            "GET /api/locks/<id>/canvas",
                            "POST /api/cards/schedules",
                            "POST /api/cards/issue",
                            "POST /api/cards/<id>/read",
                            "POST /api/cards/<id>/gate",
                            "GET /api/cards/<id>",
                            "GET /api/cards/<id>/journal",
                            "POST /api/cards/<id>/handover",
                        ],
                    })
                    return
                if path == "api/packages":
                    self._json(200, {"packages": studio.list_packages()})
                    return

                parts = path.split("/")
                if len(parts) == 4 and parts[:2] == ["api", "cards"] and parts[3] == "journal":
                    controller = _controller(desk)
                    self._json(200, {"actions": controller.journal(card_id=parts[2])})
                    return
                if len(parts) == 3 and parts[:2] == ["api", "cards"]:
                    self._json(200, desk.get_card(parts[2]).to_dict())
                    return
                if len(parts) == 4 and parts[:2] == ["api", "admissions"] and parts[3] == "verify":
                    self._json(200, studio.verify_admission(parts[2]))
                    return
                if len(parts) == 4 and parts[:2] == ["api", "packages"] and parts[3] == "promises":
                    package_id = parts[2]
                    result = studio.promised_chars(
                        package_id,
                        font_size=_query_int(query, "font_size", 5),
                        line_width=_query_int(query, "line_width", 16),
                        mode=query.get("mode", ["live"])[0],
                    )
                    self._json(200, result)
                    return

                if len(parts) == 4 and parts[:2] == ["api", "locks"] and parts[3] == "canvas":
                    readback = studio.read_canvas(parts[2])
                    self._json(200, readback.to_dict())
                    return
                if len(parts) == 3 and parts[:2] == ["api", "locks"]:
                    self._json(200, studio.get_lock(parts[2]))
                    return

                self._json(404, {"error": "not_found", "path": self.path})
            except StaleAdmissionError as exc:
                self._json(409, {"valid": False, "error": "stale_admission", "message": str(exc)})
            except (StudioError, KeyError, ValueError) as exc:
                self._json(400, {"error": type(exc).__name__, "message": str(exc)})

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path.strip("/")
            parts = path.split("/")
            try:
                if path == "api/packages/import":
                    raw = self._read_json(studio.limits.max_package_bytes)
                    receipt = studio.import_dict(raw)
                    self._json(201, receipt)
                    return
                if path == "api/layouts/lock":
                    body = self._read_json(64_000)
                    if not isinstance(body, dict):
                        raise StudioError("lock body must be an object")
                    lock = studio.lock_layout(
                        body.get("text", ""),
                        package_id=body.get("package_id"),
                        font_size=int(body.get("font_size", 5)),
                        line_width=int(body.get("line_width", 16)),
                        mode=body.get("mode", "live"),
                        canvas_width=body.get("canvas_width"),
                        canvas_height=body.get("canvas_height"),
                        work_budget=body.get("work_budget"),
                        cell_budget=body.get("cell_budget"),
                        lock_id=body.get("lock_id"),
                    )
                    self._json(201, lock)
                    return
                if path == "api/cards/schedules":
                    body = self._read_json(64_000)
                    sched = desk.make_schedule(
                        shift=body["shift"],
                        package_id=body.get("package_id"),
                        commands=body["commands"],
                        profile=body.get("profile"),
                        observation_rows=body.get("observation_rows"),
                        broken_cells=body.get("broken_cells"),
                        approved_commands=body.get("approved_commands"),
                        card_mode=body.get("card_mode", "single"),
                        approval_id=body.get("approval_id"),
                        valid_from=int(body.get("valid_from", 0)),
                        valid_until=int(body.get("valid_until", 10**9)),
                    )
                    self._json(201, sched.to_dict())
                    return
                if path == "api/cards/issue":
                    body = self._read_json(64_000)
                    kind = body.get("kind", "main")
                    if kind == "main":
                        card = desk.issue_main(
                            body["schedule_id"],
                            approval_id=body.get("approval_id"),
                            command_ids=body.get("command_ids"),
                            truth_command=body.get("truth_command"),
                        )
                    elif kind == "backup":
                        card = desk.issue_backup(
                            body["schedule_id"],
                            approval_id=body.get("approval_id"),
                            candidate_region=body.get("candidate_region"),
                            base_card_id=body.get("base_card_id"),
                            truth_command=body.get("truth_command"),
                        )
                    else:
                        card = desk.issue_continuation(
                            body["base_card_id"],
                            approval_id=body.get("approval_id"),
                            candidates=body.get("candidates"),
                            truth_command=body.get("truth_command"),
                        )
                    self._json(201, card.to_dict())
                    return
                if len(parts) == 4 and parts[:2] == ["api", "cards"] and parts[3] == "read":
                    body = self._read_json(64_000)
                    record = desk.read_card(
                        parts[2],
                        observed_cells=body.get("observed_cells"),
                        observed_values=body.get("observed_values"),
                        broken_cells=body.get("broken_cells"),
                        truth_command=body.get("truth_command"),
                        reader=body.get("reader", "receiving_post"),
                        observed_at=int(body.get("observed_at", 0)),
                    )
                    self._json(200, record.to_dict())
                    return
                if len(parts) == 4 and parts[:2] == ["api", "cards"] and parts[3] == "gate":
                    body = self._read_json(64_000)
                    controller = _controller(desk, body.get("shift"))
                    result = controller.request_open(
                        parts[2],
                        observed_at=int(body.get("observed_at", 0)),
                        command_name_hint=body.get("supplier_command_name"),
                        observed_cells=body.get("observed_cells"),
                        observed_values=body.get("observed_values"),
                        broken_cells=body.get("broken_cells"),
                    )
                    self._json(200, result)
                    return
                if len(parts) == 4 and parts[:2] == ["api", "cards"] and parts[3] == "handover":
                    body = self._read_json(64_000)
                    controller = _controller(desk, body.get("shift"))
                    self._json(200, controller.handover(parts[2], by=body.get("by", "next_shift"), note=body.get("note", "")))
                    return
                self._json(404, {"error": "not_found", "path": self.path})
            except StaleAdmissionError as exc:
                self._json(409, {"valid": False, "error": "stale_admission", "message": str(exc)})
            except (StudioError, KeyError, ValueError, json.JSONDecodeError) as exc:
                self._json(400, {"error": type(exc).__name__, "message": str(exc)})

    return Handler


def run_server(host: str = "127.0.0.1", port: int = 8765, store_dir: str = ".subtitle_studio") -> None:
    studio = FontStudio(store_dir=store_dir)
    httpd = ThreadingHTTPServer((host, port), make_handler(studio))
    print(f"subtitle-studio API on http://{host}:{port} (store {store_dir})")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
