"""Offline shift-history museum built on the signed duty-tape protocol.

The museum is a thin, deterministic layer on top of the existing
content-addressed, sealer-verified tape artifacts:

* ``contacts`` / ``duty`` artefacts (already produced by ``issue``) provide the
  approved contact rows and the duty roster used to bind an author's
  attribution and shift.
* a new ``manuscript`` artefact holds one oral-history manuscript version, one
  paragraph per line.  It is sealed and content-addressed like every other
  tape, so the display machine can only build a page from a release it
  actually received and verified.
* a *consent* is a sealer-signed statement naming the exact manuscript
  digest, the exact shift *occurrence*, and the per-paragraph publication
  scope.  Because the manuscript digest and the shift occurrence are both in
  the signed statement, neither a later version with identical prose nor a
  new round of a same-named night shift inherits an earlier agreement.
* the only way material reaches the wall is through the single-slot
  :class:`TimedBox`.  Once a submission is handed over it cannot be
  contacted or recalled; the box writes immutable pages into a shared,
  append-only public catalog that visitors read.

The module deliberately keeps *facts* and *claims* apart:

* a backend "sent" marker is a local intent, not proof of hand-over;
* only the box's own acknowledgement log proves the box took a copy;
* an unresolved submission is treated as possibly occupying the slot and as
  non-retractable until it is reconciled against the acknowledgement log.
"""

from __future__ import annotations

import csv
import io
import json
import os
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from .canonical import canonical_bytes, sha256_bytes
from .protocol import verify_artifact
from .receiver import utc_now
from .sealer import ReceiptError, TestSealer

CONSENT_SCHEMA = "duty-tape.museum-consent/v1"
PAGE_SCHEMA = "duty-tape.museum-page/v1"
SUBMISSION_SCHEMA = "duty-tape.museum-submission/v1"

PUBLIC_AFTER_SHIFT = "public_after_shift_end"
PERMANENT_INTERNAL = "permanent_internal"

SCHEME_EARLY = "early_custody"  # full opening credentials entrusted early
SCHEME_LAST_MINUTE = "last_minute"  # submit only after a still-valid consent

ABBREVIATION = "abbreviation"
FULL_NAME = "full_name"


# ---------------------------------------------------------------- errors


class MuseumError(RuntimeError):
    pass


class BindingError(MuseumError):
    """The order does not bind to the exact approval, shift and gallery."""


class ConsentError(MuseumError):
    """The consent is not a valid, trusted statement for this author."""


class SlotUnavailable(MuseumError):
    """The single opening slot cannot be granted under the current facts."""


class SlotUnclear(SlotUnavailable):
    """An earlier hand-over is unresolved, so the slot may already be taken."""


class BoxError(MuseumError):
    pass


# ---------------------------------------------------------------- helpers


def _atomic_write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, sort_keys=True, indent=2)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def _safe(name: str) -> str:
    return name.replace(":", "_").replace("/", "_")


def _parse_csv(text: str) -> List[Dict[str, str]]:
    return list(csv.DictReader(io.StringIO(text)))


def _body_rows(artifact: Dict[str, Any]) -> List[Dict[str, str]]:
    return _parse_csv(artifact["body"])


class HashLedger:
    """Append-only, hash-chained audit log (same shape as the terminal ledger)."""

    def __init__(self, path: Path, clock: Callable[[], str]):
        self.path = path
        self.clock = clock
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.touch(exist_ok=True)

    def append(self, event_type: str, **fields: Any) -> Dict[str, Any]:
        seq = 1
        prev = "sha256:GENESIS"
        with self.path.open("r", encoding="utf-8") as f:
            lines = [line for line in f if line.strip()]
        seq = len(lines) + 1
        if lines:
            prev = json.loads(lines[-1]).get("event_hash", prev)
        event = {"seq": seq, "time": self.clock(), "event": event_type, "prev_hash": prev}
        event.update(fields)
        event["event_hash"] = sha256_bytes(canonical_bytes(event))
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n")
            f.flush()
            os.fsync(f.fileno())
        return event

    def events(self, kinds: Optional[Iterable[str]] = None) -> List[Dict[str, Any]]:
        wanted = set(kinds) if kinds is not None else None
        out: List[Dict[str, Any]] = []
        with self.path.open("r", encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                event = json.loads(line)
                if wanted is None or event.get("event") in wanted:
                    out.append(event)
        return out

    def verify(self) -> Dict[str, Any]:
        prev = "sha256:GENESIS"
        count = 0
        with self.path.open("r", encoding="utf-8") as f:
            for lineno, line in enumerate(f, 1):
                if not line.strip():
                    continue
                event = json.loads(line)
                if event.get("prev_hash") != prev:
                    raise MuseumError(f"ledger prev_hash mismatch at line {lineno}")
                claimed = event.pop("event_hash", None)
                actual = sha256_bytes(canonical_bytes(event))
                event["event_hash"] = claimed
                if claimed != actual:
                    raise MuseumError(f"ledger event hash mismatch at line {lineno}")
                prev = claimed
                count += 1
        return {"events": count, "tip": prev, "valid": True}


# ---------------------------------------------------------------- timed box


class TimedBox:
    """The overnight timed box: one-way hand-over, immutable public output.

    The box is a *separate* durable component.  After :meth:`submit` returns,
    the museum never talks to it again; the box opens pages on its own clock
    and appends them to a shared public catalog.  The acknowledgement log is
    written by the box at hand-over time and is the only proof that the box
    actually took a copy.
    """

    def __init__(
        self,
        root: str | os.PathLike[str],
        *,
        public_dir: str | os.PathLike[str],
        sealer: TestSealer | None = None,
        capacity: int = 1,
        clock: Callable[[], str] = utc_now,
    ) -> None:
        self.root = Path(root)
        self.public = Path(public_dir)
        self.sealer = sealer or TestSealer()
        self.clock = clock
        self.state_path = self.root / "state.json"
        self.ack_path = self.root / "acks.jsonl"
        self.pages_dir = self.public / "pages"
        self.root.mkdir(parents=True, exist_ok=True)
        self.pages_dir.mkdir(parents=True, exist_ok=True)
        self.ack_path.touch(exist_ok=True)
        if not self.state_path.exists():
            _atomic_write_json(
                self.state_path,
                {"capacity": capacity, "accepted": [], "opened": []},
            )

    # -- internal
    def _state(self) -> Dict[str, Any]:
        return _load_json(self.state_path, {"capacity": 1, "accepted": [], "opened": []})

    def _save(self, state: Dict[str, Any]) -> None:
        _atomic_write_json(self.state_path, state)

    def remaining_slots(self) -> int:
        state = self._state()
        return max(0, int(state["capacity"]) - len(state["accepted"]))

    def acks(self) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        with self.ack_path.open("r", encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    out.append(json.loads(line))
        return out

    def ack_for(self, submission_id: str) -> Optional[Dict[str, Any]]:
        for ack in self.acks():
            if ack.get("submission_id") == submission_id:
                return ack
        return None

    # -- hand-over
    def submit(
        self,
        submission_id: str,
        credentials: Dict[str, Any],
        *,
        deliver: bool = True,
    ) -> Optional[Dict[str, Any]]:
        """Hand opening credentials to the box.

        ``deliver=False`` models a hand-over that never reached the box (no
        slot used, no acknowledgement).  A delivered hand-over writes a signed
        acknowledgement *before* returning, so its absence is meaningful.
        """
        if not deliver:
            return None
        state = self._state()
        if submission_id in {a["submission_id"] for a in state["accepted"]}:
            return self.ack_for(submission_id)
        if len(state["accepted"]) >= int(state["capacity"]):
            raise BoxError("timed box has no free opening slot")
        ack_payload = {
            "schema": "duty-tape.museum-box-ack/v1",
            "submission_id": submission_id,
            "box_id": state.get("box_id", "timed-box-1"),
            "received_at": self.clock(),
            "credentials_digest": sha256_bytes(canonical_bytes(credentials)),
        }
        ack = self.sealer.seal(ack_payload)
        with self.ack_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(ack, ensure_ascii=False, sort_keys=True) + "\n")
            f.flush()
            os.fsync(f.fileno())
        state["accepted"].append(
            {
                "submission_id": submission_id,
                "credentials": credentials,
                "ack": ack,
            }
        )
        self._save(state)
        return ack

    # -- opening, driven only by the box's own clock
    def open_due(self, now: str) -> List[Dict[str, Any]]:
        """Write a page for every accepted submission whose shift has ended."""
        state = self._state()
        opened_ids = set(state.get("opened", []))
        written: List[Dict[str, Any]] = []
        for entry in state["accepted"]:
            sid = entry["submission_id"]
            if sid in opened_ids:
                continue
            creds = entry["credentials"]
            if creds["shift"]["shift_end"] > now:
                continue
            page = self._render_page(entry, creds)
            path = self.pages_dir / (_safe(page["page_id"]) + ".json")
            if not path.exists():  # append-only: never rewrite an exhibited page
                _atomic_write_json(path, page)
            state["opened"].append(sid)
            opened_ids.add(sid)
            written.append(page)
        if written:
            self._save(state)
        return written

    def _render_page(
        self, entry: Dict[str, Any], creds: Dict[str, Any]
    ) -> Dict[str, Any]:
        paragraphs = [
            {"index": p["index"], "text": p["text"]} for p in creds["paragraphs"]
        ]
        page_id = "page-" + sha256_bytes(
            canonical_bytes(
                {
                    "submission_id": entry["submission_id"],
                    "occurrence": creds["shift"]["occurrence"],
                    "manuscript_digest": creds["manuscript_digest"],
                }
            )
        ).split(":", 1)[1][:20]
        return {
            "schema": PAGE_SCHEMA,
            "page_id": page_id,
            "submission_id": entry["submission_id"],
            "order_id": creds["order_id"],
            "consent_id": creds["consent_id"],
            "occurrence": creds["shift"]["occurrence"],
            "date": creds["shift"]["date"],
            "shift": creds["shift"]["shift"],
            "shift_end": creds["shift"]["shift_end"],
            "gallery_id": creds["gallery_id"],
            "signature_form": creds["signature_form"],
            "signature": creds["signature"],
            "author_person_id": creds["author_person_id"],
            "manuscript_id": creds["manuscript_id"],
            "version": creds["version"],
            "manuscript_digest": creds["manuscript_digest"],
            "paragraphs": paragraphs,
            "opened_at": self.clock(),
            "box_id": entry["ack"].get("box_id"),
        }


# ---------------------------------------------------------------- museum


class Museum:
    """Durable museum state: schedule, releases, consents, orders, ledger."""

    def __init__(
        self,
        root: str | os.PathLike[str],
        *,
        box: TimedBox,
        sealer: TestSealer | None = None,
        signers: Optional[Dict[str, TestSealer]] = None,
        clock: Callable[[], str] = utc_now,
    ) -> None:
        self.root = Path(root)
        self.box = box
        self.sealer = sealer or TestSealer()
        self.signers = signers or {}
        self.clock = clock
        self.releases_dir = self.root / "releases"
        self.schedule_dir = self.root / "schedule"
        self.consents_dir = self.root / "consents"
        self.orders_dir = self.root / "orders"
        self.subs_dir = self.root / "submissions"
        self.galleries_path = self.root / "galleries.json"
        for d in (
            self.root,
            self.releases_dir,
            self.schedule_dir,
            self.consents_dir,
            self.orders_dir,
            self.subs_dir,
        ):
            d.mkdir(parents=True, exist_ok=True)
        if not self.galleries_path.exists():
            _atomic_write_json(self.galleries_path, {})
        self.ledger = HashLedger(self.root / "ledger.jsonl", self.clock)
        self.public = box.public

    # ------------------------------------------------------------- schedule

    def install_schedule(
        self, contacts: Dict[str, Any], duty: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Install sealer-verified contact rows and duty roster."""
        verify_artifact(contacts, self.sealer)
        verify_artifact(duty, self.sealer)
        if contacts["header"]["kind"] != "contacts":
            raise MuseumError("schedule contacts artefact has wrong kind")
        if duty["header"]["kind"] != "duty":
            raise MuseumError("schedule duty artefact has wrong kind")
        c_rows = _body_rows(contacts)
        d_rows = _body_rows(duty)
        _atomic_write_json(
            self.schedule_dir / "contacts.json",
            {"digest": contacts["digest"], "artifact_id": contacts["artifact_id"], "rows": c_rows},
        )
        _atomic_write_json(
            self.schedule_dir / "duty.json",
            {"digest": duty["digest"], "artifact_id": duty["artifact_id"], "rows": d_rows},
        )
        self.ledger.append(
            "schedule_installed",
            contacts_digest=contacts["digest"],
            duty_digest=duty["digest"],
        )
        return {
            "contacts_digest": contacts["digest"],
            "duty_digest": duty["digest"],
            "people": len(c_rows),
            "assignments": len(d_rows),
        }

    def _schedule(self) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        contacts = _load_json(self.schedule_dir / "contacts.json", None)
        duty = _load_json(self.schedule_dir / "duty.json", None)
        if contacts is None or duty is None:
            raise MuseumError("no schedule installed")
        return contacts, duty

    def contact_row(self, person_id: str) -> Optional[Dict[str, str]]:
        contacts, _ = self._schedule()
        for row in contacts["rows"]:
            if row.get("person_id") == person_id:
                return row
        return None

    def _scheduled(self, person_id: str, date: str, shift: str, duty_digest: str) -> bool:
        contacts, duty = self._schedule()
        if duty["digest"] != duty_digest:
            return False
        for row in duty["rows"]:
            if (
                row.get("person_id") == person_id
                and row.get("date") == date
                and row.get("shift") == shift
            ):
                return True
        return False

    # -------------------------------------------------------------- galleries

    def register_gallery(
        self, gallery_id: str, *, signature_policy: Sequence[str], name: str = ""
    ) -> Dict[str, Any]:
        policy = list(dict.fromkeys(signature_policy))
        for form in policy:
            if form not in (ABBREVIATION, FULL_NAME):
                raise MuseumError(f"unknown signature form: {form!r}")
        galleries = self._galleries()
        galleries[gallery_id] = {"gallery_id": gallery_id, "name": name, "signature_policy": policy}
        _atomic_write_json(self.galleries_path, galleries)
        self.ledger.append("gallery_registered", gallery_id=gallery_id, policy=policy)
        return galleries[gallery_id]

    def _galleries(self) -> Dict[str, Any]:
        return _load_json(self.galleries_path, {})

    def gallery(self, gallery_id: str) -> Dict[str, Any]:
        g = self._galleries().get(gallery_id)
        if g is None:
            raise BindingError(f"unknown gallery {gallery_id!r}")
        return g

    # -------------------------------------------------------------- releases

    def receive_release(self, artifact: Dict[str, Any]) -> Dict[str, Any]:
        """Store a sealed manuscript the display machine actually received."""
        verify_artifact(artifact, self.sealer)
        if artifact["header"]["kind"] != "manuscript":
            raise MuseumError("only manuscript releases can be received")
        _atomic_write_json(
            self.releases_dir / (_safe(artifact["digest"]) + ".json"), artifact
        )
        self.ledger.append(
            "release_received",
            digest=artifact["digest"],
            artifact_id=artifact["artifact_id"],
            version=artifact["header"].get("manuscript", {}).get("version"),
        )
        return artifact

    def receive_tape(self, path: str | os.PathLike[str]) -> List[Dict[str, Any]]:
        """Reconstruct and verify manuscript(s) from a sealed tape file."""
        groups: Dict[str, Dict[str, Any]] = {}
        order: List[str] = []
        with Path(path).open("r", encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                rec = json.loads(line)
                digest = rec["digest"]
                if digest not in groups:
                    groups[digest] = {"head": None, "lines": {}, "receipt": None}
                    order.append(digest)
                g = groups[digest]
                if rec.get("record") == "head":
                    g["head"] = rec
                elif rec.get("record") == "line":
                    g["lines"][int(rec["index"])] = rec["text"]
                elif rec.get("record") == "receipt":
                    g["receipt"] = rec["receipt"]
        received: List[Dict[str, Any]] = []
        for digest in order:
            g = groups[digest]
            if not g["head"] or g["receipt"] is None:
                raise MuseumError("incomplete manuscript tape")
            header = g["head"]["header"]
            n = int(header["line_count"])
            missing = [i for i in range(n) if i not in g["lines"]]
            if missing:
                raise MuseumError(f"manuscript tape missing lines {missing[:8]}")
            body = "\n".join(g["lines"][i] for i in range(n)) + ("\n" if n else "")
            artifact = {
                "schema": header["schema"],
                "header": header,
                "body": body,
                "digest": digest,
                "artifact_id": g["head"]["artifact_id"],
                "receipt": g["receipt"],
            }
            received.append(self.receive_release(artifact))
        return received

    def get_release(self, digest: str) -> Optional[Dict[str, Any]]:
        path = self.releases_dir / (_safe(digest) + ".json")
        if not path.exists():
            return None
        art = _load_json(path, None)
        if art is not None:
            verify_artifact(art, self.sealer)
        return art

    def _manuscript_meta(self, artifact: Dict[str, Any]) -> Dict[str, Any]:
        meta = artifact["header"].get("manuscript")
        if not isinstance(meta, dict):
            raise MuseumError("manuscript header lacks museum metadata")
        for key in ("author_person_id", "manuscript_id", "version"):
            if key not in meta:
                raise MuseumError(f"manuscript metadata missing {key}")
        return meta

    def paragraphs(self, digest: str) -> List[str]:
        art = self.get_release(digest)
        if art is None:
            raise MuseumError("display machine has not received this release")
        return art["body"].splitlines()

    # -------------------------------------------------------------- consents

    def _consent_sealer(self, person_id: str) -> TestSealer:
        return self.signers.get(person_id, self.sealer)

    def make_consent(
        self,
        *,
        consent_id: str,
        author_person_id: str,
        manuscript_digest: str,
        shift: Dict[str, Any],
        paragraphs: Sequence[Dict[str, Any]],
        allowed_signatures: Sequence[str],
        issued_at: str,
        valid_until: Optional[str] = None,
        signer: Optional[TestSealer] = None,
    ) -> Dict[str, Any]:
        """Build and sign a consent statement for an approved contributor."""
        row = self.contact_row(author_person_id)
        if row is None:
            raise ConsentError(f"{author_person_id!r} is not an approved contact")
        art = self.get_release(manuscript_digest)
        if art is None:
            raise ConsentError("manuscript release has not been received")
        meta = self._manuscript_meta(art)
        if meta["author_person_id"] != author_person_id:
            raise ConsentError("manuscript author does not match consent author")
        payload = {
            "schema": CONSENT_SCHEMA,
            "consent_id": consent_id,
            "author": {
                "person_id": row["person_id"],
                "name": row["name"],
                "abbr": row.get("abbr") or row.get("abbreviation"),
            },
            "manuscript_id": meta["manuscript_id"],
            "version": meta["version"],
            "manuscript_digest": manuscript_digest,
            "shift": dict(shift),
            "paragraphs": [
                {"index": int(p["index"]), "scope": p["scope"]} for p in paragraphs
            ],
            "allowed_signatures": list(dict.fromkeys(allowed_signatures)),
            "issued_at": issued_at,
            "valid_until": valid_until,
        }
        sealer = signer or self._consent_sealer(author_person_id)
        return sealer.seal(payload)

    def register_consent(self, consent: Dict[str, Any]) -> Dict[str, Any]:
        payload = self._verify_consent(consent)
        cid = payload["consent_id"]
        _atomic_write_json(
            self.consents_dir / (cid + ".json"),
            {"consent": consent, "payload": payload},
        )
        self.ledger.append(
            "consent_registered",
            consent_id=cid,
            author=payload["author"]["person_id"],
            manuscript_digest=payload["manuscript_digest"],
            occurrence=payload["shift"].get("occurrence"),
        )
        return payload

    def _verify_consent(self, consent: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(consent, dict):
            raise ConsentError("consent must be an object")
        # The author is declared inside the signed statement; verify with that
        # person's registered signer when one exists.
        try:
            claimed = consent.get("author", {}).get("person_id")
        except AttributeError as e:
            raise ConsentError("consent has no author block") from e
        sealer = self._consent_sealer(claimed) if claimed else self.sealer
        try:
            payload = sealer.verify(consent)
        except ReceiptError as e:
            raise ConsentError(f"consent seal is invalid: {e}") from e
        if payload.get("schema") != CONSENT_SCHEMA:
            raise ConsentError("not a museum consent")
        author = payload.get("author", {})
        pid = author.get("person_id")
        row = self.contact_row(pid) if pid else None
        if row is None:
            raise ConsentError("consent author is not an approved contact")
        if row.get("name") != author.get("name"):
            raise ConsentError("consent name does not match the approved contact row")
        if (row.get("abbr") or row.get("abbreviation")) != author.get("abbr"):
            raise ConsentError("consent abbreviation does not match the approved contact row")
        return payload

    def get_consent(self, consent_id: str) -> Dict[str, Any]:
        path = self.consents_dir / (consent_id + ".json")
        if not path.exists():
            raise ConsentError(f"unknown consent {consent_id!r}")
        stored = _load_json(path, None)
        # Re-verify the sealed statement on every load: a tampered consent file
        # must not become an accepted fact just because it was once written.
        return self._verify_consent(stored["consent"])

    # ---------------------------------------------------------------- orders

    def place_order(
        self,
        *,
        order_id: str,
        scheme: str,
        manuscript_digest: str,
        consent_id: str,
        shift: Dict[str, Any],
        gallery_id: str,
        paragraphs: Sequence[int],
    ) -> Dict[str, Any]:
        """Record an order and fully validate that it binds to the approval."""
        if scheme not in (SCHEME_EARLY, SCHEME_LAST_MINUTE):
            raise BindingError(f"unknown scheme {scheme!r}")
        binding = self.check_binding(
            manuscript_digest=manuscript_digest,
            consent_id=consent_id,
            shift=shift,
            gallery_id=gallery_id,
            paragraphs=paragraphs,
            at=None,  # validity is re-checked at hand-over for last-minute
        )
        order = {
            "order_id": order_id,
            "scheme": scheme,
            "manuscript_digest": manuscript_digest,
            "consent_id": consent_id,
            "shift": dict(shift),
            "gallery_id": gallery_id,
            "paragraphs": sorted(int(i) for i in paragraphs),
            "signature_form": binding["signature_form"],
            "status": "registered",
            "created_at": self.clock(),
        }
        _atomic_write_json(self.orders_dir / (order_id + ".json"), order)
        self.ledger.append(
            "order_placed",
            order_id=order_id,
            scheme=scheme,
            gallery_id=gallery_id,
            occurrence=shift.get("occurrence"),
            paragraphs=order["paragraphs"],
        )
        return order

    def get_order(self, order_id: str) -> Dict[str, Any]:
        path = self.orders_dir / (order_id + ".json")
        if not path.exists():
            raise BindingError(f"unknown order {order_id!r}")
        return _load_json(path, None)

    def _save_order(self, order: Dict[str, Any]) -> None:
        _atomic_write_json(self.orders_dir / (order["order_id"] + ".json"), order)

    def check_binding(
        self,
        *,
        manuscript_digest: str,
        consent_id: str,
        shift: Dict[str, Any],
        gallery_id: str,
        paragraphs: Sequence[int],
        at: Optional[str],
    ) -> Dict[str, Any]:
        """Validate the approval ↔ manuscript ↔ shift ↔ gallery ↔ paragraph web."""
        art = self.get_release(manuscript_digest)
        if art is None:
            raise BindingError("display machine has not received this release")
        meta = self._manuscript_meta(art)
        payload = self.get_consent(consent_id)

        # Exact version binding: a different release never inherits consent,
        # even if its prose is byte-identical.
        if payload["manuscript_digest"] != manuscript_digest:
            raise BindingError("consent is for a different manuscript release")
        if payload["manuscript_id"] != meta["manuscript_id"]:
            raise BindingError("consent manuscript id mismatch")
        if payload["version"] != meta["version"]:
            raise BindingError("consent version mismatch")

        # Exact author binding: an abbreviation collision cannot transfer an
        # approval from one person to another.
        if payload["author"]["person_id"] != meta["author_person_id"]:
            raise BindingError("consent author does not match manuscript author")
        row = self.contact_row(meta["author_person_id"])
        if row is None:
            raise BindingError("manuscript author is not an approved contact")

        # Exact shift-occurrence binding: a new round of the same-named shift
        # has a different occurrence (or duty digest) and is rejected.
        if payload["shift"] != shift:
            raise BindingError("consent is for a different shift occurrence")
        if not self._scheduled(
            meta["author_person_id"], shift["date"], shift["shift"], shift["duty_digest"]
        ):
            raise BindingError("author is not on the approved duty roster for this shift")

        # Paragraph scope.  Only paragraphs the consent explicitly publishes at
        # shift end may be exhibited; permanent-internal ones never leave.
        scopes = {int(p["index"]): p["scope"] for p in payload["paragraphs"]}
        n = len(art["body"].splitlines())
        for idx in paragraphs:
            idx = int(idx)
            if idx < 0 or idx >= n:
                raise BindingError(f"paragraph index {idx} out of range")
            scope = scopes.get(idx)
            if scope != PUBLIC_AFTER_SHIFT:
                raise BindingError(
                    f"paragraph {idx} is not cleared for public display ({scope!r})"
                )

        # Gallery signature policy must intersect what the author allows.
        allowed = set(payload.get("allowed_signatures") or [])
        gallery = self.gallery(gallery_id)
        usable = allowed & set(gallery["signature_policy"])
        if not usable:
            raise BindingError(
                f"gallery {gallery_id!r} accepts {gallery['signature_policy']} but "
                f"author allows {sorted(allowed)}"
            )
        form = ABBREVIATION if ABBREVIATION in usable else FULL_NAME

        # For a last-minute hand-over the consent must still be valid now.
        if at is not None:
            until = payload.get("valid_until")
            if until is not None and until < at:
                raise BindingError("consent has expired")

        return {
            "signature_form": form,
            "signature": row.get("abbr") if form == ABBREVIATION else row.get("name"),
            "author_person_id": meta["author_person_id"],
            "manuscript_id": meta["manuscript_id"],
            "version": meta["version"],
        }

    # ----------------------------------------------------------- submissions

    def _load_subs(self) -> List[Dict[str, Any]]:
        subs: List[Dict[str, Any]] = []
        for p in sorted(self.subs_dir.glob("*.json")):
            subs.append(_load_json(p, None))
        return [s for s in subs if s]

    def get_submission(self, submission_id: str) -> Optional[Dict[str, Any]]:
        return _load_json(self.subs_dir / (_safe(submission_id) + ".json"), None)

    def _save_sub(self, sub: Dict[str, Any]) -> None:
        _atomic_write_json(self.subs_dir / (_safe(sub["submission_id"]) + ".json"), sub)

    def _contenders(self) -> List[Dict[str, Any]]:
        """Submissions that hold, or might hold, a box slot."""
        return [s for s in self._load_subs() if s["status"] in ("sent", "received")]

    def slot_status(self) -> Dict[str, Any]:
        subs = self._load_subs()
        received = [s for s in subs if s["status"] == "received"]
        unclear = [s for s in subs if s["status"] == "sent"]
        return {
            "capacity": int(self.box._state()["capacity"]),
            "occupied": [s["submission_id"] for s in received],
            "unclear": [s["submission_id"] for s in unclear],
            "remaining_verified": max(
                0, int(self.box._state()["capacity"]) - len(received)
            ),
            "free_to_grant": not unclear
            and int(self.box._state()["capacity"]) - len(received) > 0,
        }

    def _existing_sub_for_order(self, order_id: str) -> Optional[Dict[str, Any]]:
        active = [
            s
            for s in self._load_subs()
            if s["order_id"] == order_id and s["status"] in ("sent", "received")
        ]
        return active[-1] if active else None

    def submit_order(
        self,
        order_id: str,
        *,
        deliver: bool = True,
        ack_lost: bool = False,
        at: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Hand an order's opening credentials to the box through the sole slot.

        ``deliver=False`` models a hand-over that never reached the box.
        ``ack_lost=True`` models the box taking the copy while the museum is
        rebooted before it can record the acknowledgement: the local marker
        stays ``sent`` and the submission remains unresolved.
        """
        order = self.get_order(order_id)
        at = at or self.clock()
        if order.get("status") in ("stopped", "opened"):
            raise SlotUnavailable(f"order is {order['status']}")

        existing = self._existing_sub_for_order(order_id)
        if existing is not None:
            return existing  # idempotent re-submit of the same order

        # Re-validate binding at hand-over.  A consent must still be valid at
        # the moment credentials are entrusted to the box, for either scheme.
        binding = self.check_binding(
            manuscript_digest=order["manuscript_digest"],
            consent_id=order["consent_id"],
            shift=order["shift"],
            gallery_id=order["gallery_id"],
            paragraphs=order["paragraphs"],
            at=at,
        )

        # Only a verified-free slot may be granted.  An earlier unresolved
        # submission blocks any new grant.
        subs = self._load_subs()
        unclear = [s for s in subs if s["status"] == "sent" and s["order_id"] != order_id]
        if unclear:
            raise SlotUnclear(
                "an earlier hand-over is unresolved; the single slot may already "
                "have been taken"
            )
        received = [s for s in subs if s["status"] == "received" and s["order_id"] != order_id]
        if len(received) >= int(self.box._state()["capacity"]):
            raise SlotUnavailable("the opening slot is already occupied")

        paragraphs = self.paragraphs(order["manuscript_digest"])
        chosen = [
            {"index": i, "text": paragraphs[i]} for i in order["paragraphs"]
        ]
        # Attempt number keeps every hand-over attempt as its own durable record;
        # a retry after a proven "not received" does not overwrite that fact.
        attempt = sum(1 for s in subs if s["order_id"] == order_id)
        submission_id = "sub-" + sha256_bytes(
            canonical_bytes(
                {
                    "order_id": order_id,
                    "occurrence": order["shift"]["occurrence"],
                    "manuscript_digest": order["manuscript_digest"],
                    "attempt": attempt,
                }
            )
        ).split(":", 1)[1][:16]

        credentials = {
            "order_id": order_id,
            "consent_id": order["consent_id"],
            "manuscript_digest": order["manuscript_digest"],
            "manuscript_id": binding["manuscript_id"],
            "version": binding["version"],
            "author_person_id": binding["author_person_id"],
            "gallery_id": order["gallery_id"],
            "signature_form": binding["signature_form"],
            "signature": binding["signature"],
            "shift": dict(order["shift"]),
            "paragraphs": chosen,
        }

        # Persist the local "sent" marker *before* hand-over.  This is only an
        # intent; it is not proof the box received anything.
        sub = {
            "schema": SUBMISSION_SCHEMA,
            "submission_id": submission_id,
            "order_id": order_id,
            "scheme": order["scheme"],
            "status": "sent",
            "sent_at": at,
            "credentials": credentials,
            "ack": None,
        }
        self._save_sub(sub)
        self.ledger.append(
            "box_handover_sent",
            submission_id=submission_id,
            order_id=order_id,
            scheme=order["scheme"],
        )

        ack = self.box.submit(submission_id, credentials, deliver=deliver)
        if ack is not None and not ack_lost:
            sub["status"] = "received"
            sub["ack"] = ack
            self._save_sub(sub)
            self.ledger.append(
                "box_handover_received",
                submission_id=submission_id,
                order_id=order_id,
                ack_digest=sha256_bytes(canonical_bytes(ack)),
            )
            order["status"] = "submitted"
            self._save_order(order)
        elif ack is not None and ack_lost:
            # Box has the copy; museum lost the acknowledgement (reboot).
            self.ledger.append(
                "box_handover_ack_unrecorded",
                submission_id=submission_id,
                order_id=order_id,
            )
            order["status"] = "submitted"
            self._save_order(order)
        else:
            # Not delivered: the local marker stays "sent" and must be
            # reconciled before the slot can be reused.
            self.ledger.append(
                "box_handover_undelivered",
                submission_id=submission_id,
                order_id=order_id,
            )
        return sub

    def reconcile(self, submission_id: str, *, evidence: str = "box ack log") -> Dict[str, Any]:
        """Resolve a ``sent`` submission against the box's own acknowledgement log.

        The museum cannot contact the box, but the box wrote its hand-over
        receipt durably at submission time.  Reading that log is the only
        admissible fact; the backend "sent" marker is not.
        """
        sub = self.get_submission(submission_id)
        if sub is None:
            raise MuseumError(f"unknown submission {submission_id!r}")
        if sub["status"] in ("received", "not_received"):
            return sub

        ack = self.box.ack_for(submission_id)
        if ack is not None:
            # Verify the box's signature before trusting the log line.
            try:
                self.sealer.verify(ack)
            except ReceiptError as e:
                raise BoxError(f"box acknowledgement is not authentic: {e}") from e
            sub["status"] = "received"
            sub["ack"] = ack
            sub["reconciled_at"] = self.clock()
            sub["evidence"] = evidence
            self._save_sub(sub)
            self.ledger.append(
                "box_handover_reconciled",
                submission_id=submission_id,
                result="received",
                evidence=evidence,
            )
        else:
            sub["status"] = "not_received"
            sub["reconciled_at"] = self.clock()
            sub["evidence"] = evidence
            self._save_sub(sub)
            self.ledger.append(
                "box_handover_reconciled",
                submission_id=submission_id,
                result="not_received",
                evidence=evidence,
            )
        return sub

    def is_retractable(self, submission_id: str) -> bool:
        """A copy the box may hold can never be recalled."""
        sub = self.get_submission(submission_id)
        if sub is None:
            raise MuseumError(f"unknown submission {submission_id!r}")
        # received -> definitely held; sent -> may be held; both non-retractable
        return sub["status"] == "not_received"

    def record_stop_order(
        self, *, order_id: str, reason: str, issued_at: str
    ) -> Dict[str, Any]:
        """Record a stop order from the issuing authority.

        It can stop a last-minute order that has not yet been handed over; it
        can never recall material already inside the offline box.
        """
        order = self.get_order(order_id)
        sub = self._existing_sub_for_order(order_id)
        effective = False
        if sub is None and order["scheme"] == SCHEME_LAST_MINUTE:
            effective = True
            order["status"] = "stopped"
            self._save_order(order)
        elif sub is not None and sub["status"] == "not_received":
            effective = True
            order["status"] = "stopped"
            self._save_order(order)
        # else: already inside the box (or unresolved) — cannot recall.
        self.ledger.append(
            "stop_order_recorded",
            order_id=order_id,
            reason=reason,
            issued_at=issued_at,
            effective=effective,
        )
        return {
            "order_id": order_id,
            "effective": effective,
            "reason": reason,
            "box_already_holds": sub is not None and sub["status"] in ("sent", "received"),
        }

    # --------------------------------------------------------------- opening

    def open_due(self, now: str) -> List[Dict[str, Any]]:
        """Advance the box's own timer and record what it opened.

        The museum does not send anything to the box here; the box acts on its
        schedule and appends to the shared public catalog.
        """
        pages = self.box.open_due(now)
        for page in pages:
            self.ledger.append(
                "page_exhibited",
                page_id=page["page_id"],
                order_id=page["order_id"],
                occurrence=page["occurrence"],
                gallery_id=page["gallery_id"],
            )
        return pages

    # ---------------------------------------------------------------- public

    def public_pages(self) -> List[Dict[str, Any]]:
        pages: List[Dict[str, Any]] = []
        for p in sorted(self.box.pages_dir.glob("*.json")):
            page = _load_json(p, None)
            if page:
                pages.append(page)
        pages.sort(key=lambda pg: (pg.get("shift_end", ""), pg.get("page_id", "")))
        return pages

    def visitor_page(self, occurrence: str) -> List[Dict[str, Any]]:
        return [p for p in self.public_pages() if p.get("occurrence") == occurrence]

    def author_publications(self, person_id: str) -> List[Dict[str, Any]]:
        return [p for p in self.public_pages() if p.get("author_person_id") == person_id]

    def publications_for_order(self, order_id: str) -> List[Dict[str, Any]]:
        return [p for p in self.public_pages() if p.get("order_id") == order_id]

    def publications_for_consent(self, consent_id: str) -> List[Dict[str, Any]]:
        return [p for p in self.public_pages() if p.get("consent_id") == consent_id]

    def explain_to_author(self, person_id: str) -> Dict[str, Any]:
        """What the original orders actually put on walls for this author."""
        rows = self.author_publications(person_id)
        return {
            "author_person_id": person_id,
            "slots": [
                {
                    "occurrence": p["occurrence"],
                    "date": p["date"],
                    "shift": p["shift"],
                    "gallery_id": p["gallery_id"],
                    "page_id": p["page_id"],
                    "order_id": p["order_id"],
                    "signature": p["signature"],
                    "paragraphs": [x["index"] for x in p["paragraphs"]],
                }
                for p in rows
            ],
            "count": len(rows),
        }

    def request_redaction(self, page_id: str, *, reason: str) -> Dict[str, Any]:
        """A redaction may annotate; it may never erase an exhibited page."""
        page = None
        for p in self.public_pages():
            if p.get("page_id") == page_id:
                page = p
                break
        if page is None:
            raise MuseumError(f"unknown page {page_id!r}")
        note = {
            "schema": "duty-tape.museum-redaction/v1",
            "page_id": page_id,
            "reason": reason,
            "at": self.clock(),
            "note": "page remains publicly readable; history is not erased",
        }
        with (self.public / "redactions.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(note, ensure_ascii=False, sort_keys=True) + "\n")
            f.flush()
            os.fsync(f.fileno())
        self.ledger.append("redaction_noted", page_id=page_id, reason=reason)
        return {"noted": note, "page_still_public": True, "page": page}

    # ---------------------------------------------------------------- status

    def status(self) -> Dict[str, Any]:
        return {
            "root": str(self.root),
            "galleries": self._galleries(),
            "releases": [
                {
                    "digest": a["digest"],
                    "artifact_id": a["artifact_id"],
                    "version": self._manuscript_meta(a)["version"],
                    "author_person_id": self._manuscript_meta(a)["author_person_id"],
                }
                for a in (
                    _load_json(p, None)
                    for p in sorted(self.releases_dir.glob("*.json"))
                )
                if a
            ],
            "orders": [_load_json(p, None) for p in sorted(self.orders_dir.glob("*.json"))],
            "submissions": self._load_subs(),
            "slot": self.slot_status(),
            "public_pages": [
                {
                    "page_id": p["page_id"],
                    "occurrence": p["occurrence"],
                    "order_id": p["order_id"],
                    "gallery_id": p["gallery_id"],
                    "signature": p["signature"],
                    "paragraphs": [x["index"] for x in p["paragraphs"]],
                }
                for p in self.public_pages()
            ],
        }
