"""Selective-disclosure excerpt witnesses bound to a sealed duty volume.

The audit desk is only allowed to see one excerpt page.  This module lets the
issuing desk certify that such a page is exactly the rows at known positions of
a real, already-sealed volume, projected onto an authorized column set -- while
disclosing no other row and no unapproved column.

The commitment is a two-level Merkle tree over the *real* volume body:

* ``column_leaf(name, value)`` = hash of one cell;
* ``row_root`` = Merkle root of all cells of one data row (full column order);
* ``volume_root`` = Merkle root of every data row's ``row_root`` in body order.

Because the leaves are derived from the actual body, a fabricated "audit-only"
catalog cannot reproduce ``volume_root``.  Because a proof reveals only the
requested column leaves, the audit desk learns nothing about other cells.  The
issuing desk seals the witness (positions, max disclosed columns, mandate,
dependencies) with the trusted sealer, so a different batch, a different row
position, or an excerpt that took an unauthorized column changes what is being
proved and the witness no longer fits.

Verification is offline: no network and no access to the whole volume is needed
to accept an issued excerpt.  When the whole volume is later recovered, a
terminal can additionally reverse-check the excerpt against the real body.
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Mapping, Sequence, Tuple

from .canonical import canonical_bytes, sha256_bytes
from .protocol import ProtocolError, verify_artifact
from .sealer import ReceiptError, TestSealer

EXCERPT_SCHEMA = "duty-tape.excerpt/v1"
PACKAGE_SCHEMA = "duty-tape.excerpt-package/v1"
WITNESS_SCHEMA = "duty-tape.excerpt-witness/v1"

COL_DOMAIN = b"duty-tape.excerpt-col-v1\x00"
NODE_DOMAIN = b"duty-tape.excerpt-node-v1\x00"
EMPTY_DOMAIN = b"duty-tape.excerpt-empty-v1\x00"

VERDICT_VERIFIED = "verified_source"
VERDICT_UNPROVEN = "readable_unproven"
VERDICT_MISMATCH = "mismatch"


class ExcerptError(ValueError):
    pass


# --------------------------------------------------------------------- hashes


def _h(domain: bytes, data: bytes) -> str:
    return sha256_bytes(domain + data)


def _node(left: str, right: str) -> str:
    return _h(NODE_DOMAIN, left.encode("utf-8") + b"|" + right.encode("utf-8"))


def column_leaf(name: str, value: str) -> str:
    return _h(COL_DOMAIN, canonical_bytes({"column": name, "value": value}))


def row_root(columns: Sequence[str], values: Mapping[str, str]) -> str:
    return merkle_root([column_leaf(c, values[c]) for c in columns])


# --------------------------------------------------------------------- merkle


def merkle_layers(leaves: Sequence[str]) -> List[List[str]]:
    if not leaves:
        return [[_h(EMPTY_DOMAIN, b"")]]
    layers: List[List[str]] = [list(leaves)]
    while len(layers[-1]) > 1:
        cur = list(layers[-1])
        if len(cur) % 2 == 1:
            cur.append(cur[-1])
            layers[-1] = cur  # keep the padded layer so proofs can find siblings
        layers.append([_node(cur[i], cur[i + 1]) for i in range(0, len(cur), 2)])
    return layers


def merkle_root(leaves: Sequence[str]) -> str:
    return merkle_layers(leaves)[-1][0]


def merkle_proof(leaves: Sequence[str], index: int) -> List[str]:
    if index < 0 or index >= len(leaves):
        raise ExcerptError(f"leaf index {index} out of range")
    layers = merkle_layers(leaves)
    proof: List[str] = []
    idx = index
    for depth in range(len(layers) - 1):
        layer = layers[depth]
        proof.append(layer[idx ^ 1])
        idx //= 2
    return proof


def merkle_verify(leaf: str, index: int, proof: Sequence[str], root: str) -> bool:
    cur = leaf
    idx = index
    for sibling in proof:
        if idx % 2 == 0:
            cur = _node(cur, sibling)
        else:
            cur = _node(sibling, cur)
        idx //= 2
    return cur == root


# -------------------------------------------------------------- table parsing


def parse_table(body: str) -> Tuple[List[str], List[Dict[str, str]]]:
    """Return (columns, rows) for a small canonical CSV table body."""
    reader = csv.DictReader(io.StringIO(body))
    columns = list(reader.fieldnames or [])
    rows: List[Dict[str, str]] = []
    for raw in reader:
        rows.append({c: (raw.get(c) if raw.get(c) is not None else "") for c in columns})
    return columns, rows


def volume_commitment(body: str) -> Tuple[List[str], List[Dict[str, str]], List[str], str]:
    """Compute (columns, rows, row_roots, volume_root) over the real body."""
    columns, rows = parse_table(body)
    roots = [row_root(columns, r) for r in rows]
    return columns, rows, roots, merkle_root(roots)


# ------------------------------------------------------------------- building


def _normalise_dependencies(deps: Iterable[Any]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for dep in deps:
        if isinstance(dep, dict):
            out.append(
                {
                    "kind": dep.get("kind"),
                    "artifact_id": dep.get("artifact_id"),
                    "digest": dep.get("digest"),
                }
            )
    out.sort(key=lambda d: (str(d["kind"]), str(d.get("artifact_id"))))
    return out


def build_excerpt_package(
    artifact: Dict[str, Any],
    sealer: TestSealer,
    *,
    case_id: str,
    positions: Sequence[int],
    columns: Sequence[str],
    issued_at: str,
    mode: str = "offline-package",
    approved_columns: Sequence[str] | None = None,
    mediator: str | None = None,
    signer: str = "issuing-desk",
    dependencies: Iterable[Any] | None = None,
) -> Dict[str, Any]:
    """Build an independently transportable excerpt package.

    ``columns`` is the maximum set this package may ever disclose; a later
    presentation may ask for any subset of it.  ``approved_columns`` records
    the mandate the issuing desk was acting under at signing time.
    """
    verify_artifact(artifact, sealer)  # refuse to vouch for anything unsealed

    header = artifact["header"]
    all_columns, rows, row_roots, root = volume_commitment(artifact["body"])
    if not positions:
        raise ExcerptError("at least one row position is required")
    for pos in positions:
        if pos < 0 or pos >= len(rows):
            raise ExcerptError(f"row position {pos} is outside the volume (has {len(rows)})")
    for col in columns:
        if col not in all_columns:
            raise ExcerptError(f"unknown column {col!r}")

    mandate = list(approved_columns) if approved_columns is not None else list(columns)
    if not set(columns).issubset(set(mandate)):
        raise ExcerptError("disclosed columns exceed the issuing mandate")

    if dependencies is None:
        dependencies = header.get("dependencies", ())
    deps = _normalise_dependencies(dependencies)

    payload: Dict[str, Any] = {
        "schema": WITNESS_SCHEMA,
        "case_id": case_id,
        "batch": header.get("batch"),
        "source_kind": header.get("kind"),
        "source_artifact_id": artifact.get("artifact_id"),
        "source_digest": artifact.get("digest"),
        "body_sha256": header.get("body_sha256"),
        "volume_root": root,
        "row_positions": list(positions),
        "all_columns": list(all_columns),
        "columns": list(columns),
        "mode": mode,
        "signer": signer,
        "issued_at": issued_at,
        "dependencies": deps,
        "authorization": {
            "approved_columns": mandate,
            "mediator": mediator,
        },
    }
    receipt = sealer.seal(payload)

    entries: List[Dict[str, Any]] = []
    for pos in positions:
        values = {c: rows[pos][c] for c in columns}
        column_proofs = {
            c: merkle_proof([column_leaf(x, rows[pos][x]) for x in all_columns], all_columns.index(c))
            for c in columns
        }
        entries.append(
            {
                "position": pos,
                "row_root": row_roots[pos],
                "row_proof": merkle_proof(row_roots, pos),
                "values": values,
                "column_proofs": column_proofs,
            }
        )

    return {
        "schema": PACKAGE_SCHEMA,
        "witness": receipt,
        "header": header,
        "all_columns": list(all_columns),
        "revealed_columns": list(columns),
        "positions": entries,
    }


# ----------------------------------------------------------------- verifying


@dataclass
class ExcerptVerification:
    verdict: str
    columns: List[str]
    rows: List[Dict[str, str]]
    positions: List[int]
    reasons: List[str] = field(default_factory=list)
    payload: Dict[str, Any] | None = None

    @property
    def complete(self) -> bool:
        return self.verdict == VERDICT_VERIFIED


def _as_presentable(entry_values: Mapping[str, str], cols: Sequence[str]) -> Dict[str, str]:
    return {c: entry_values.get(c, "") for c in cols}


def verify_excerpt_package(
    package: Any,
    sealer: TestSealer,
    *,
    request_columns: Sequence[str] | None = None,
    approved_columns: Sequence[str] | None = None,
    expected_case_id: str | None = None,
    expected_batch: str | None = None,
    expected_source_digest: str | None = None,
    expected_positions: Sequence[int] | None = None,
    dependency_digests: Mapping[str, str] | None = None,
) -> ExcerptVerification:
    """Verify an excerpt package, optionally re-projected onto ``request_columns``.

    ``request_columns`` is what the caller wants proved for this case (usually
    the mediation desk's current approved scope).  ``approved_columns`` is the
    total scope the caller is allowed to *view*; presented rows are clipped to
    it so a broad witness can still answer a narrower request without leaking
    the remaining columns.
    """
    reasons: List[str] = []

    def mismatch(reason: str) -> ExcerptVerification:
        return ExcerptVerification(VERDICT_MISMATCH, [], [], [], reasons + [reason])

    def unproven(reason: str) -> ExcerptVerification:
        return ExcerptVerification(VERDICT_UNPROVEN, [], [], [], reasons + [reason])

    if not isinstance(package, dict):
        return unproven("no excerpt package was supplied")
    if package.get("schema") != PACKAGE_SCHEMA:
        return mismatch("excerpt package has the wrong schema")

    witness = package.get("witness")
    if witness is None:
        return unproven("excerpt has no position witness; readable but source is not yet proved")
    try:
        payload = sealer.verify(witness)
    except ReceiptError as exc:
        return mismatch(f"witness seal is invalid: {exc}")
    if payload.get("schema") != WITNESS_SCHEMA:
        return mismatch("witness has the wrong schema")

    # --- identity / anti-substitution checks
    if expected_case_id is not None and payload.get("case_id") != expected_case_id:
        return mismatch(
            f"witness is for case {payload.get('case_id')!r}, not {expected_case_id!r}"
        )
    if expected_batch is not None and payload.get("batch") != expected_batch:
        return mismatch(
            f"witness is for batch {payload.get('batch')!r}, not {expected_batch!r}"
        )
    if expected_source_digest is not None and payload.get("source_digest") != expected_source_digest:
        return mismatch("witness binds a different source volume digest")

    if dependency_digests:
        for dep in payload.get("dependencies", []):
            kind = dep.get("kind")
            if kind in dependency_digests and dependency_digests[kind] != dep.get("digest"):
                return mismatch(
                    f"{kind} dependency has been replaced; witness binds {dep.get('digest')!r}"
                )

    all_columns: List[str] = list(payload.get("all_columns", []))
    signed_columns: List[str] = list(payload.get("columns", []))
    mandate: List[str] = list(
        (payload.get("authorization") or {}).get("approved_columns", signed_columns)
    )

    asserted = list(package.get("revealed_columns", []))
    if not set(asserted).issubset(set(mandate)):
        return mismatch("excerpt took a column that was not authorized when the witness was signed")
    if not set(asserted).issubset(set(signed_columns)):
        return mismatch("excerpt asserts a column not covered by the witness")

    request = list(request_columns) if request_columns is not None else list(asserted)
    if not set(request).issubset(set(signed_columns)):
        return unproven("requested columns are not covered by this witness; a countersign is required")

    # Asking to prove a column outside the current viewing delegation is a
    # delegation mismatch, not a content error -- refuse rather than silently
    # proving a narrower thing than was asked.
    if approved_columns is not None and not set(request).issubset(set(approved_columns)):
        return mismatch("requested columns exceed the current viewing delegation")

    # Scope the presented columns to what the caller may view.  A package signed
    # under a broader mandate can still answer a narrower view without leaking.
    view = list(request)
    if approved_columns is not None:
        allowed = set(approved_columns)
        view = [c for c in request if c in allowed]
        if len(view) != len(request):
            reasons.append("some requested columns exceed the current viewing scope and were withheld")
        if not view:
            return unproven("no requested column may be viewed under the current delegation")

    entries = package.get("positions")
    if not isinstance(entries, list) or not entries:
        return mismatch("excerpt package has no row entries")

    entries_by_pos: Dict[int, Dict[str, Any]] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            return mismatch("malformed position entry")
        pos = entry.get("position")
        if not isinstance(pos, int) or pos not in payload.get("row_positions", []):
            return mismatch("witness proves no such row position")
        entries_by_pos[pos] = entry

    if expected_positions is not None:
        if not set(entries_by_pos).issubset(set(expected_positions)):
            return mismatch("witness covers a different row position for this shift")

    volume_root = payload.get("volume_root")
    out_rows: List[Dict[str, str]] = []
    out_positions: List[int] = []
    for pos in sorted(entries_by_pos):
        entry = entries_by_pos[pos]
        values = entry.get("values")
        column_proofs = entry.get("column_proofs")
        rroot = entry.get("row_root")
        if not isinstance(values, dict) or not isinstance(column_proofs, dict):
            return mismatch("malformed row entry")
        if not merkle_verify(rroot, pos, entry.get("row_proof", []), volume_root):
            return mismatch(f"row at position {pos} does not chain to the volume root")
        for col in request:
            if col not in values or col not in column_proofs:
                return mismatch(f"missing signed value or proof for column {col!r}")
            idx = all_columns.index(col) if col in all_columns else -1
            if idx < 0:
                return mismatch(f"column {col!r} is not part of the signed volume shape")
            leaf = column_leaf(col, values[col])
            if not merkle_verify(leaf, idx, column_proofs[col], rroot):
                return mismatch(f"value for column {col!r} at position {pos} does not match the volume")
        out_rows.append(_as_presentable(values, view))
        out_positions.append(pos)

    return ExcerptVerification(
        verdict=VERDICT_VERIFIED,
        columns=view,
        rows=out_rows,
        positions=out_positions,
        reasons=reasons,
        payload=payload,
    )


def reverse_check_package(
    package: Dict[str, Any],
    artifact: Dict[str, Any],
    sealer: TestSealer,
) -> Dict[str, Any]:
    """Prove an excerpt really came from a recovered, sealed volume body.

    This is the "does the whole volume really exist" check: the excerpt must
    match the recomputed commitments of the *actual* body.  A same-looking
    audit-only catalog fails because its body (and therefore digest and roots)
    differ.
    """
    try:
        payload = sealer.verify(package.get("witness") or {})
    except ReceiptError as exc:
        return {"ok": False, "reason": f"witness seal is invalid: {exc}"}
    columns, rows, roots, root = volume_commitment(artifact["body"])
    checks: List[str] = []
    if payload.get("source_digest") != artifact.get("digest"):
        checks.append("source digest mismatch")
    if payload.get("volume_root") != root:
        checks.append("volume root mismatch")
    if payload.get("body_sha256") != artifact["header"].get("body_sha256"):
        checks.append("body hash mismatch")
    for entry in package.get("positions", []):
        pos = entry.get("position")
        if not isinstance(pos, int) or pos < 0 or pos >= len(rows):
            checks.append(f"position {pos!r} is outside the volume")
            continue
        if entry.get("row_root") != roots[pos]:
            checks.append(f"row root mismatch at position {pos}")
        for col, value in (entry.get("values") or {}).items():
            if col not in columns:
                checks.append(f"column {col!r} is not in the real body")
            elif rows[pos][col] != value:
                checks.append(f"value mismatch at position {pos}, column {col!r}")
    return {"ok": not checks, "reasons": checks, "volume_root": root, "positions": payload.get("row_positions")}


def excerpt_text(rows: Sequence[Mapping[str, str]], columns: Sequence[str]) -> str:
    """Render a CSV excerpt page for the given rows/columns (approved only)."""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(list(columns))
    for row in rows:
        writer.writerow([row.get(c, "") for c in columns])
    return buf.getvalue()


def positions_for_shift(body: str, shift: Mapping[str, str]) -> List[int]:
    """Data-row positions in ``body`` whose ``shift`` columns equal ``shift``."""
    _, rows = parse_table(body)
    out: List[int] = []
    for pos, row in enumerate(rows):
        if all(row.get(k) == v for k, v in shift.items()):
            out.append(pos)
    return out
