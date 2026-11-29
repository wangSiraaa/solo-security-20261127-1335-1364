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


def make_handler(studio: FontStudio) -> type[BaseHTTPRequestHandler]:
    def get_desk():
        # Lazily attach the sponsorship desk to the studio's store so existing
        # server users without a sponsorship ledger keep working unchanged.
        if not hasattr(studio, "_sponsorship_desk"):
            from .sponsorship import SponsorshipService

            store = getattr(studio, "store_dir", None)
            desk_path = store / "sponsorship.json" if store is not None else None
            studio._sponsorship_desk = SponsorshipService(studio, store_path=desk_path)
        return studio._sponsorship_desk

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
                            "POST /api/sponsorship/accounts/open",
                            "POST /api/sponsorship/deposit",
                            "POST /api/sponsorship/orders/open",
                            "POST /api/sponsorship/packs/buy",
                            "POST /api/sponsorship/vouchers/transfer",
                            "POST /api/sponsorship/vouchers/redeem",
                            "POST /api/sponsorship/vouchers/refund",
                            "POST /api/sponsorship/metered/submit",
                            "POST /api/sponsorship/render-seat",
                            "GET /api/sponsorship/vouchers/<id>?viewer=",
                            "GET /api/sponsorship/bills/<id>?viewer=",
                            "GET /api/sponsorship/bills/<id>/reconcile?viewer=",
                            "GET /api/sponsorship/records/<account_id>",
                        ],
                    })
                    return
                if path == "api/packages":
                    self._json(200, {"packages": studio.list_packages()})
                    return

                parts = path.split("/")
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

                sponsor_payload = self._handle_sponsor_get(parts, query)
                if sponsor_payload is not None:
                    self._json(200, sponsor_payload)
                    return

                self._json(404, {"error": "not_found", "path": self.path})
            except StaleAdmissionError as exc:
                self._json(409, {"valid": False, "error": "stale_admission", "message": str(exc)})
            except (StudioError, KeyError, ValueError) as exc:
                self._json(400, {"error": type(exc).__name__, "message": str(exc)})

        def _handle_sponsor_get(self, parts, query):
            desk = get_desk()
            viewer = query.get("viewer", [None])[0]
            # api/sponsorship/vouchers/<id>?viewer=...
            if len(parts) == 4 and parts[:3] == ["api", "sponsorship", "vouchers"]:
                return desk.sponsor_voucher_view(parts[3], viewer_id=viewer)
            # api/sponsorship/bills/<id>/reconcile?viewer=...
            if len(parts) == 5 and parts[:3] == ["api", "sponsorship", "bills"] and parts[4] == "reconcile":
                return desk.reconcile_bill(parts[3], viewer_id=viewer)
            # api/sponsorship/bills/<id>?viewer=...
            if len(parts) == 4 and parts[:3] == ["api", "sponsorship", "bills"]:
                return desk.get_bill(parts[3], viewer_id=viewer)
            # api/sponsorship/records/<account_id>
            if len(parts) == 4 and parts[:3] == ["api", "sponsorship", "records"]:
                return desk.sponsor_visible_records(parts[3])
            # api/sponsorship/orders/<id>
            if len(parts) == 4 and parts[:3] == ["api", "sponsorship", "orders"]:
                return desk.public_order(parts[3])
            return None

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path.strip("/")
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

                result = self._handle_sponsor_post(path)
                if result is not None:
                    self._json(201, result)
                    return
                self._json(404, {"error": "not_found", "path": self.path})
            except StaleAdmissionError as exc:
                self._json(409, {"valid": False, "error": "stale_admission", "message": str(exc)})
            except (StudioError, KeyError, ValueError, json.JSONDecodeError) as exc:
                self._json(400, {"error": type(exc).__name__, "message": str(exc)})

        def _handle_sponsor_post(self, path: str):
            desk = get_desk()
            if path == "api/sponsorship/accounts/open":
                body = self._read_json(16_000)
                return desk.open_account(
                    body["account_id"], body.get("title", body["account_id"]),
                    scopes=body.get("scopes", []),
                    opening_balance=int(body.get("opening_balance", 0)),
                )
            if path == "api/sponsorship/deposit":
                body = self._read_json(16_000)
                return desk.deposit(
                    body["account_id"], int(body["amount"]),
                    request_id=body["request_id"],
                )
            if path == "api/sponsorship/orders/open":
                body = self._read_json(16_000)
                return desk.open_public_order(
                    body["order_id"],
                    package_id=body["package_id"],
                    line_width=int(body["line_width"]),
                    font_size=int(body.get("font_size", 5)),
                    public_price=int(body["public_price"]),
                    work_budget=body.get("work_budget"),
                    cell_budget=body.get("cell_budget"),
                )
            if path == "api/sponsorship/packs/buy":
                body = self._read_json(16_000)
                return desk.buy_bearer_pack(
                    buyer_id=body["buyer_id"],
                    face_units=int(body["face_units"]),
                    request_id=body["request_id"],
                )
            if path == "api/sponsorship/vouchers/transfer":
                body = self._read_json(16_000)
                return desk.transfer_voucher(
                    voucher_id=body["voucher_id"],
                    from_id=body["from_id"], to_id=body["to_id"],
                )
            if path == "api/sponsorship/vouchers/redeem":
                body = self._read_json(64_000)
                return desk.redeem_voucher(
                    voucher_id=body["voucher_id"], order_id=body["order_id"],
                    manuscript_text=body["manuscript_text"], bearer_id=body["bearer_id"],
                    request_id=body["request_id"],
                )
            if path == "api/sponsorship/vouchers/refund":
                body = self._read_json(16_000)
                return desk.refund_voucher_remainder(
                    voucher_id=body["voucher_id"], bearer_id=body["bearer_id"],
                    request_id=body["request_id"],
                )
            if path == "api/sponsorship/metered/submit":
                body = self._read_json(64_000)
                return desk.submit_metered(
                    payer_id=body["payer_id"], order_id=body["order_id"],
                    manuscript_text=body["manuscript_text"],
                    request_id=body["request_id"],
                    estimated_units=body.get("estimated_units"),
                )
            if path == "api/sponsorship/render-seat":
                body = self._read_json(4_000)
                return desk.set_render_seat(bool(body.get("open", True)))
            return None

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
