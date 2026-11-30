#!/usr/bin/env python3
"""Build the serial rights/usage layer: catalogue, grants, ledger, both routes.

The fictional serial is ``栖霞丛刊`` (QIXIA SERIES), compiling short pieces into
bound volumes across two libraries (LIB-H1, LIB-H2).

Pieces:
  * 甲 JUAN-JIA  -- prose. Its own ``body`` is readable under its own grant. It is
    *also* borrowed by 丙 twice, at two independent use locations: a title-head
    quote (grant group grp-title) and an endnote (grp-endnote). And 甲's whole
    text is appended in an *unrelated* volume B under a separate grant.
  * 乙 JUAN-YI   -- independently authorized prose (own body).
  * 丙 JUAN-BING -- editorial note; own body readable; two 甲 quotation uses.
  * 丁 JUAN-DING -- a newly added work with two same-title editions
    (DING-ED-V1 / DING-ED-V2, one character apart) delivered to another library.

Volumes (all bound compilations):
  A (LIB-H1): 甲 body, 乙 body, 丙 body, 丙 title quote, 丙 endnote
  B (LIB-H2): 甲 body, whole-text appendix of 甲 (separate grant)
  C (LIB-H1): 甲 body, another title quote of 甲
  D (LIB-H2): 丁 body (new work), another title quote of 甲  -- "another library
              takes delivery" of the newly added work

Revocation timeline: the single upstream revocation of grant G-TITLE (甲's
title-head quotation authorization) must close the title use in *all three*
volumes that carry it (A, C, D), while 甲's body, 乙's body, 丙's own body, 丙's
endnote, and the unrelated whole-text appendix in volume B stay readable.  The
library never rejects the whole volume.

Same-title editions: grants bind JIA-ED-V1 / DING-ED-V1 by exact digest.
Supplying V2 of either is a pending edition-mismatch, never a title guess.

Both delivery routes consume the same signed ledger:

  * eager route: signed issue-time ``usage-chain`` per block, plus a signed
    local ``local-revocation-update`` written along each held copy;
  * lazy route: per-editorial-operation nodes; recomputation at every open.
"""
from __future__ import annotations

import hashlib
import shutil
from pathlib import Path
from typing import Any

from .common import DELIVERABLES, TRUST_DIR, read_json, write_json, write_signed_json
from .scenario import private_key
from rights_engine import resolve_fragment

RIGHTS_BUNDLE = DELIVERABLES / "bundles" / "rights-serial-usage"

# ------------------------------- piece texts --------------------------------

JIA_BODY = """\
甲篇·栖霞旧闻（虚构）

栖霞渡口旧有石桥，桥成于淳熙间。桥柱刻文，多漫漶不可辨，惟“永安”二字尚存。
往岁水涨，桥面尽没，舟人犹指桥址为记。今岸旁民居渐稠，古桥犹存其名。
"""
JIA_TITLE_FRAGMENT = "栖霞渡口旧有石桥"
JIA_ENDNOTE_FRAGMENT = "桥柱刻文，多漫漶不可辨"

YI_BODY = """\
乙篇·县图杂记（虚构）

县图旧在治平寺壁，岁久漫漶。后移置学宫，别为一室，题为“观海”。
每岁仲春晒书，士人多往观焉。卷帙虽残，目录尚可稽考。
"""

BING_BODY = """\
丙篇·编者识语（虚构）

本辑所收，多里巷旧闻。甲篇言永安桥事，采录先贤之文，以为题引。
其末复引桥柱刻文一节，附于注中，以备参证。
"""

JIA_V1 = JIA_BODY
JIA_V2 = JIA_BODY.replace("古桥犹存其名", "古桥only存其名")

DING_BODY_V1 = """\
丁篇·新收杂咏（虚构）

新收丁氏诗稿一帙，中有咏桥之作，与甲篇互证。
其句云“渡头残石认前朝”，盖亦有所本。
"""
DING_BODY_V2 = DING_BODY_V1.replace("渡头残石认前朝", "渡头残石认前潮")


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _write_text(path: Path, text: str) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return _sha(text)


def _signed(bundle: Path, rel: str, data: dict[str, Any], key_id: str,
            aid: str, rights_artifacts: dict[str, str]) -> None:
    write_signed_json(bundle / rel, data, key_id, private_key(key_id))
    rights_artifacts[aid] = rel


def build() -> Path:
    bundle = RIGHTS_BUNDLE
    if bundle.exists():
        shutil.rmtree(bundle)
    (bundle / "trust").mkdir(parents=True, exist_ok=True)
    for name in ("anchors.json", "keys.json", "FINGERPRINTS.txt"):
        src = TRUST_DIR / name
        assert src.is_file(), "run ensure_authorities first"
        (bundle / "trust" / name).write_bytes(src.read_bytes())
    for pub in TRUST_DIR.glob("*.pub.pem"):
        (bundle / "trust" / pub.name).write_bytes(pub.read_bytes())

    rights_artifacts: dict[str, str] = {}

    # ---- exact source editions (both same-title editions on hand) --------
    def ed(pid, text, edition, rel, title):
        return {pid: {"body_rel": rel, "body_sha256": _write_text(bundle / rel, text),
                      "edition": edition, "title": title}}

    editions_meta: dict[str, dict[str, Any]] = {}
    editions_meta.update(ed("JIA-ED-V1", JIA_V1, "v1", "texts/JIA-v1.txt", "甲篇·栖霞旧闻"))
    editions_meta.update(ed("JIA-ED-V2", JIA_V2, "v2", "texts/JIA-v2.txt", "甲篇·栖霞旧闻"))
    editions_meta.update(ed("YI-ED-V1", YI_BODY, "v1", "texts/YI-v1.txt", "乙篇·县图杂记"))
    editions_meta.update(ed("BING-ED-V1", BING_BODY, "v1", "texts/BING-v1.txt", "丙篇·编者识语"))
    editions_meta.update(ed("DING-ED-V1", DING_BODY_V1, "v1", "texts/DING-v1.txt", "丁篇·新收杂咏"))
    editions_meta.update(ed("DING-ED-V2", DING_BODY_V2, "v2", "texts/DING-v2.txt", "丁篇·新收杂咏"))

    pieces = {
        "JUAN-JIA": {"title": "甲篇·栖霞旧闻", **editions_meta["JIA-ED-V1"]},
        "JUAN-YI": {"title": "乙篇·县图杂记", **editions_meta["YI-ED-V1"]},
        "JUAN-BING": {"title": "丙篇·编者识语", **editions_meta["BING-ED-V1"]},
        "JUAN-DING": {"title": "丁篇·新收杂咏", **editions_meta["DING-ED-V1"]},
        # all addressable editions (source binding + substitutions)
        "JIA-ED-V1": editions_meta["JIA-ED-V1"],
        "JIA-ED-V2": editions_meta["JIA-ED-V2"],
        "YI-ED-V1": editions_meta["YI-ED-V1"],
        "BING-ED-V1": editions_meta["BING-ED-V1"],
        "DING-ED-V1": editions_meta["DING-ED-V1"],
        "DING-ED-V2": editions_meta["DING-ED-V2"],
    }

    grants = [
        {"grant_id": "G-JIA-BODY", "grant_group": "grp-jia-body", "use_kind": "body",
         "issuer_piece": "JUAN-JIA", "source_piece": "JIA-ED-V1", "fragment": None,
         "scope": "own body text, any volume"},
        {"grant_id": "G-YI-BODY", "grant_group": "grp-yi-body", "use_kind": "body",
         "issuer_piece": "JUAN-YI", "source_piece": "YI-ED-V1", "fragment": None,
         "scope": "own body text, any volume"},
        {"grant_id": "G-BING-BODY", "grant_group": "grp-bing-body", "use_kind": "body",
         "issuer_piece": "JUAN-BING", "source_piece": "BING-ED-V1", "fragment": None,
         "scope": "own body text, any volume"},
        {"grant_id": "G-DING-BODY", "grant_group": "grp-ding-body", "use_kind": "body",
         "issuer_piece": "JUAN-DING", "source_piece": "DING-ED-V1", "fragment": None,
         "scope": "own body text of the newly added work"},
        {"grant_id": "G-TITLE", "grant_group": "grp-title", "use_kind": "title-head-quote",
         "issuer_piece": "JUAN-BING", "source_piece": "JIA-ED-V1",
         "fragment": JIA_TITLE_FRAGMENT, "scope": "short title-head quotation of 甲"},
        {"grant_id": "G-ENDNOTE", "grant_group": "grp-endnote", "use_kind": "endnote",
         "issuer_piece": "JUAN-BING", "source_piece": "JIA-ED-V1",
         "fragment": JIA_ENDNOTE_FRAGMENT, "scope": "one endnote quotation of 甲"},
        {"grant_id": "G-APPENDIX", "grant_group": "grp-appendix",
         "use_kind": "appendix-fulltext", "issuer_piece": "JUAN-JIA",
         "source_piece": "JIA-ED-V1", "fragment": None,
         "scope": "whole 甲 text appended in unrelated volume B only"},
    ]

    def blk(bid, piece, use, source, group, loc):
        return {"block_id": bid, "piece_id": piece, "use_kind": use,
                "source_piece": source, "grant_group": group, "location": loc}

    volumes = {
        "VOLUME-DENGYING-A": {
            "title": "登瀛合订本·甲辑", "library": "LIB-H1",
            "blocks": [
                blk("A-JIA-BODY", "JUAN-JIA", "body", "JIA-ED-V1", "grp-jia-body", "pp.1-2"),
                blk("A-YI-BODY", "JUAN-YI", "body", "YI-ED-V1", "grp-yi-body", "pp.3-4"),
                blk("A-BING-BODY", "JUAN-BING", "body", "BING-ED-V1", "grp-bing-body", "p.5"),
                blk("A-BING-TITLE", "JUAN-BING", "title-head-quote", "JIA-ED-V1",
                    "grp-title", "p.5 title head"),
                blk("A-BING-ENDNOTE", "JUAN-BING", "endnote", "JIA-ED-V1",
                    "grp-endnote", "p.6 endnote 1"),
            ],
        },
        "VOLUME-DENGYING-B": {
            "title": "登瀛合订本·乙辑", "library": "LIB-H2",
            "blocks": [
                blk("B-JIA-BODY", "JUAN-JIA", "body", "JIA-ED-V1", "grp-jia-body", "pp.1-2"),
                blk("B-APPENDIX", "JUAN-JIA", "appendix-fulltext", "JIA-ED-V1",
                    "grp-appendix", "appendix"),
            ],
        },
        "VOLUME-DENGYING-C": {
            "title": "登瀛合订本·丙辑", "library": "LIB-H1",
            "blocks": [
                blk("C-JIA-BODY", "JUAN-JIA", "body", "JIA-ED-V1", "grp-jia-body", "pp.1-2"),
                blk("C-BING-TITLE", "JUAN-BING", "title-head-quote", "JIA-ED-V1",
                    "grp-title", "p.3 title head"),
            ],
        },
        "VOLUME-DENGYING-D": {
            "title": "登瀛合订本·丁辑（新收）", "library": "LIB-H2",
            "blocks": [
                blk("D-DING-BODY", "JUAN-DING", "body", "DING-ED-V1", "grp-ding-body", "pp.1-2"),
                blk("D-BING-TITLE", "JUAN-BING", "title-head-quote", "JIA-ED-V1",
                    "grp-title", "p.3 title head"),
            ],
        },
    }

    contracts = {
        "CONTRACT-READER-A": {
            "contract_id": "CONTRACT-READER-A", "reader": "读者-甲", "library": "LIB-H1",
            "volume_id": "VOLUME-DENGYING-A",
            "effective_from": "2026-01-01T00:00:00Z", "effective_to": "2026-12-31T23:59:59Z",
            "allowed_piece_ids": [], "use_kinds": [], "whole_items": True,
            "note": "full reading contract for volume A"},
        "CONTRACT-MAIN-ONLY": {
            "contract_id": "CONTRACT-MAIN-ONLY", "reader": "读者-乙", "library": "LIB-H1",
            "volume_id": "VOLUME-DENGYING-A",
            "effective_from": "2026-01-01T00:00:00Z", "effective_to": "2026-12-31T23:59:59Z",
            "allowed_piece_ids": ["JUAN-YI"], "use_kinds": ["body"], "whole_items": False,
            "note": "main-piece-only contract; cannot read 丙's appended matter"},
        "CONTRACT-READER-B": {
            "contract_id": "CONTRACT-READER-B", "reader": "读者-丙", "library": "LIB-H2",
            "volume_id": "VOLUME-DENGYING-B",
            "effective_from": "2026-01-01T00:00:00Z", "effective_to": "2026-12-31T23:59:59Z",
            "allowed_piece_ids": [], "use_kinds": [], "whole_items": True,
            "note": "full reading contract for volume B"},
        "CONTRACT-READER-C": {
            "contract_id": "CONTRACT-READER-C", "reader": "读者-丁", "library": "LIB-H1",
            "volume_id": "VOLUME-DENGYING-C",
            "effective_from": "2026-01-01T00:00:00Z", "effective_to": "2026-12-31T23:59:59Z",
            "allowed_piece_ids": [], "use_kinds": [], "whole_items": True,
            "note": "full reading contract for volume C"},
        "CONTRACT-READER-D": {
            "contract_id": "CONTRACT-READER-D", "reader": "读者-戊", "library": "LIB-H2",
            "volume_id": "VOLUME-DENGYING-D",
            "effective_from": "2026-01-01T00:00:00Z", "effective_to": "2026-12-31T23:59:59Z",
            "allowed_piece_ids": [], "use_kinds": [], "whole_items": True,
            "note": "reading contract for the newly added work at the receiving library"},
    }

    holdings = {
        "LIB-H1": {
            "VOLUME-DENGYING-A": {"copies": [
                {"copy_id": "A-COPY-EARLY", "batch": "early-loan",
                 "received_at": "2025-06-01T09:00:00Z", "loaned_before": True},
                {"copy_id": "A-COPY-LATER", "batch": "later-unloaned",
                 "received_at": "2026-05-01T09:00:00Z", "loaned_before": False},
            ]},
            "VOLUME-DENGYING-C": {"copies": [
                {"copy_id": "C-COPY-EARLY", "batch": "early-loan",
                 "received_at": "2025-06-01T09:00:00Z", "loaned_before": True},
            ]},
        },
        "LIB-H2": {
            "VOLUME-DENGYING-B": {"copies": [
                {"copy_id": "B-COPY-EARLY", "batch": "early-loan",
                 "received_at": "2025-06-01T09:00:00Z", "loaned_before": True},
            ]},
            "VOLUME-DENGYING-D": {"copies": [
                {"copy_id": "D-COPY-NEW", "batch": "new-addition",
                 "received_at": "2026-04-01T09:00:00Z", "loaned_before": False},
            ]},
        },
    }

    catalogue = {
        "type": "rights-catalogue", "schema": "archive-coop-rights/1",
        "serial_id": "QIXIA-SERIES", "catalogue_id": "CAT-QIXIA-2026-11",
        "generated_at": "2026-11-27T08:00:00Z",
        "pieces": pieces, "editions": editions_meta, "volumes": volumes,
        "grants": grants, "contracts": contracts, "holdings": holdings,
        "scenarios": scenarios(),
    }
    _signed(bundle, "catalogue.json", catalogue, "rights-owner-2026",
            "catalogue", rights_artifacts)

    for g in grants:
        _signed(bundle, f"grants/{g['grant_id']}.json", {"type": "permission-layer", **g},
                "rights-owner-2026", g["grant_id"], rights_artifacts)

    ledger_entries, issued = _build_ledger(bundle, rights_artifacts)
    _build_eager(bundle, catalogue, issued, rights_artifacts)
    _build_lazy(bundle, ledger_entries, rights_artifacts)
    _build_issues(bundle, catalogue, rights_artifacts)
    _build_holdings(bundle, catalogue, rights_artifacts)
    _build_reader_record(bundle, rights_artifacts)
    _copy_toolchain(bundle)
    _write_manifest(bundle, rights_artifacts)
    _zip(bundle)
    build_appendix_revoked_variant(bundle)
    build_eager_stale_variant(bundle)
    return bundle


def build_eager_stale_variant(src: Path) -> Path:
    """Signed variant with the same upstream revocation but NO local closure
    update propagated to the held copies.

    This is the honest difference between the two routes: the lazy route
    recomputes from the ledger and closes the title use; the eager route only
    knows what it journalled and locally synced, so it still reports the title
    use as readable.  A consumer running both routes sees them diverge and is
    warned that the eager copy is stale.
    """
    import shutil as _sh
    dst = src.parent / "rights-serial-eager-stale"
    if dst.exists():
        _sh.rmtree(dst)
    _sh.copytree(src, dst)
    # Remove only local closure artifacts and their manifest references; the
    # upstream ledger revocation stays, so the lazy route still closes G-TITLE.
    for p in (dst / "eager" / "local-revocations").glob("*.json"):
        p.unlink()
    man_path = dst / "manifest.json"
    man = read_json(man_path)
    man["rights_artifacts"] = {
        aid: rel for aid, rel in man["rights_artifacts"].items()
        if not rel.startswith("eager/local-revocations/")
    }
    man["case_id"] = "QIXIA-SERIAL-RIGHTS-USAGE-eager-stale"
    write_json(man_path, man)
    _zip(dst)
    return dst


def build_appendix_revoked_variant(src: Path) -> Path:
    """Signed inverse variant: revoke the UNRELATED appendix grant instead of
    the title grant.  Volume B's appendix must close; A's body/endnote and B's
    own 甲 body must stay readable.  Both routes get matching local closure."""
    import shutil as _sh
    dst = src.parent / "rights-serial-appendix-revoked"
    if dst.exists():
        _sh.rmtree(dst)
    _sh.copytree(src, dst)

    # Re-sign the ledger with an appended, committed appendix revocation.
    ledger_path = dst / "ledger.json"
    env = read_json(ledger_path)
    entries = env["data"]["entries"]
    at = "2026-08-03T09:00:00Z"
    entries.append({
        "index": len(entries), "kind": "grant-revoked", "ref": "G-APPENDIX",
        "commitment": "sha256:" + hashlib.sha256(
            f"grant-revoked:G-APPENDIX:{at}".encode("utf-8")).hexdigest(),
        "at": at, "summary": "rights owner recalls the unrelated whole-text appendix",
        "issued_by": "owner",
    })
    write_signed_json(ledger_path, env["data"], "rights-registry-2026",
                      private_key("rights-registry-2026"))

    # Local closure for the eager route: close the appendix group in volume B.
    closure = {
        "type": "local-revocation-update", "update_id": "LOCAL-REV-H2-B-0001",
        "library": "LIB-H2", "volume_id": "VOLUME-DENGYING-B",
        "copy_ids": ["B-COPY-EARLY"], "grant_group": "grp-appendix",
        "grant_id": "G-APPENDIX", "closed_at": "2026-08-04T09:00:00Z",
        "basis": "upstream appendix revocation propagated to held volume B copy",
    }
    closure_rel = "eager/local-revocations/LOCAL-REV-H2-B-0001.json"
    write_signed_json(dst / closure_rel, closure, "library-h2-2026",
                      private_key("library-h2-2026"))

    # Scenario set for the inverse case.  Note the base ledger already carries
    # the title revocation, so A keeps the title use closed here; the point is
    # that revoking the appendix closes ONLY B-APPENDIX while every other part
    # in both volumes survives.
    from rights_constants import scenario, expect
    inv = [
        scenario("A-appendix-revoked-inverse", volume_id="VOLUME-DENGYING-A",
                 contract_id="CONTRACT-READER-A", library_id="LIB-H1",
                 copy_id="A-COPY-EARLY", at="2026-09-01T09:00:00Z",
                 expected=expect(readable=["A-JIA-BODY", "A-YI-BODY", "A-BING-BODY",
                                           "A-BING-ENDNOTE"],
                                 closed=["A-BING-TITLE"], pending=[], denied=[]),
                 note="revoking the unrelated appendix leaves volume A's body/endnote "
                      "and 丙 unchanged"),
        scenario("B-appendix-revoked-inverse", volume_id="VOLUME-DENGYING-B",
                 contract_id="CONTRACT-READER-B", library_id="LIB-H2",
                 copy_id="B-COPY-EARLY", at="2026-09-01T09:00:00Z",
                 expected=expect(readable=["B-JIA-BODY"], closed=["B-APPENDIX"],
                                 pending=[], denied=[]),
                 note="only the appendix closes; 甲's own body in the same volume stays"),
    ]
    cat_path = dst / "catalogue.json"
    cenv = read_json(cat_path)
    cenv["data"]["scenarios"] = inv
    cenv["data"]["catalogue_id"] = "CAT-QIXIA-2026-11-appendix-revoked"
    write_signed_json(cat_path, cenv["data"], "rights-owner-2026",
                      private_key("rights-owner-2026"))

    man_path = dst / "manifest.json"
    man = read_json(man_path)
    man["rights_artifacts"]["local-rev-B-appendix"] = closure_rel
    man["case_id"] = "QIXIA-SERIAL-RIGHTS-USAGE-appendix-revoked"
    write_json(man_path, man)
    _zip(dst)
    return dst


def _zip(bundle: Path) -> None:
    base = bundle.parent / bundle.name
    Path(shutil.make_archive(str(base), "zip", root_dir=bundle.parent,
                             base_dir=bundle.name))


def _copy_toolchain(bundle: Path) -> None:
    """Copy the self-contained engine + verifier + policy into the bundle so a
    stranger can verify offline from the extracted directory only.  Also publish
    the same toolchain at the deliverables root for direct use."""
    import shutil as _sh
    here = Path(__file__).resolve().parent.parent
    names = ("rights_crypto.py", "rights_engine.py", "rights_eager.py",
             "rights_dual.py", "rights_constants.py", "verify_rights.py")
    for name in names:
        _sh.copy2(here / name, bundle / name)
        _sh.copy2(here / name, DELIVERABLES / name)
    (bundle / "verify_rights.py").chmod(0o755)
    (DELIVERABLES / "verify_rights.py").chmod(0o755)
    _sh.copy2(DELIVERABLES / "policy.json", bundle / "policy.json")


# ------------------------------- ledger -------------------------------------

LEDGER_ORDER = [
    ("grant-issued", "G-JIA-BODY", "2025-06-01T09:00:00Z", "registry",
     "issuance of 甲 body authorization"),
    ("grant-issued", "G-YI-BODY", "2025-06-01T09:05:00Z", "registry",
     "issuance of 乙 body authorization"),
    ("grant-issued", "G-BING-BODY", "2025-06-01T09:10:00Z", "registry",
     "issuance of 丙 body authorization"),
    ("grant-issued", "G-ENDNOTE", "2025-06-02T09:00:00Z", "registry",
     "issuance of 丙 endnote authorization over 甲"),
    ("grant-issued", "G-APPENDIX", "2025-06-02T09:10:00Z", "registry",
     "issuance of 甲 whole-text appendix authorization for volume B"),
    ("grant-issued", "G-DING-BODY", "2026-03-01T09:00:00Z", "registry",
     "issuance of 丁 body authorization for the newly added work"),
    # The title grant is authored by the editor and entered into the ledger
    # only later (the eager route syncs this into its own local channel).
    ("grant-issued", "G-TITLE", "2026-05-20T10:00:00Z", "editor",
     "editor inserts a new title-head citation of 甲 in the bound volumes"),
]


def _build_ledger(bundle: Path, rights_artifacts: dict[str, str]):
    entries: list[dict[str, Any]] = []
    issued: dict[str, dict[str, Any]] = {}
    for i, (kind, gid, at, by, summary) in enumerate(LEDGER_ORDER):
        commitment = "sha256:" + hashlib.sha256(
            f"{kind}:{gid}:{at}:{by}".encode("utf-8")).hexdigest()
        ev = {"index": i, "kind": kind, "ref": gid, "commitment": commitment,
              "at": at, "summary": summary, "issued_by": by}
        entries.append(ev)
        issued[gid] = ev
    i = len(entries)
    at = "2026-08-01T09:00:00Z"
    gid = "G-TITLE"
    entries.append({
        "index": i, "kind": "grant-revoked", "ref": gid,
        "commitment": "sha256:" + hashlib.sha256(
            f"grant-revoked:{gid}:{at}".encode("utf-8")).hexdigest(),
        "at": at, "summary": "rights owner recalls 甲's title-head quotation authorization",
        "issued_by": "owner",
    })
    ledger = {"type": "registry-ledger", "schema": "archive-coop-rights/1",
              "ledger_id": "LEDGER-QIXIA-2026", "closed_at": "2026-10-15T23:59:59Z",
              "entries": entries}
    _signed(bundle, "ledger.json", ledger, "rights-registry-2026", "ledger",
            rights_artifacts)
    return entries, issued


# Issue-completion times for eager chains (default = first issue).
_ISSUE_TIMES = {
    "A-BING-TITLE": "2026-05-21T09:00:00Z",
    "C-BING-TITLE": "2026-05-21T09:00:00Z",
    "D-BING-TITLE": "2026-05-21T09:00:00Z",
    "D-DING-BODY": "2026-03-05T09:00:00Z",
}
_DEFAULT_ISSUE = "2026-01-15T09:00:00Z"


def _grant_for_block(catalogue: dict[str, Any], block: dict[str, Any]) -> dict[str, Any]:
    for g in catalogue["grants"]:
        if g["grant_group"] == block["grant_group"]:
            return g
    raise KeyError(block["grant_group"])


def _build_eager(bundle: Path, catalogue: dict[str, Any], issued: dict[str, dict],
                 rights_artifacts: dict[str, str]) -> None:
    idx = 0
    for vol_id, vol in catalogue["volumes"].items():
        for block in vol["blocks"]:
            src = block["source_piece"]
            meta = catalogue["pieces"][src]
            body_text = (bundle / meta["body_rel"]).read_text(encoding="utf-8")
            grant = _grant_for_block(catalogue, block)
            frag = grant.get("fragment") if block["use_kind"] not in (
                "body", "appendix-fulltext") else None
            span = resolve_fragment(body_text, frag)
            chain = {
                "type": "usage-chain",
                "chain_key": f"{block['piece_id']}|{block['use_kind']}",
                "volume_id": vol_id, "block_id": block["block_id"],
                "grant_group": block["grant_group"], "grant_id": grant["grant_id"],
                "use_kind": block["use_kind"], "issuer_piece": block["piece_id"],
                "source_piece": src, "source_edition": meta["edition"],
                "source_sha256": meta["body_sha256"], "fragment": frag,
                "lines": [span["line_start"], span["line_end"]] if span else None,
                "ledger_event_index": issued[grant["grant_id"]]["index"],
                "ledger_commitment": issued[grant["grant_id"]]["commitment"],
                "issue_order_index": idx,
                "issue_time": _ISSUE_TIMES.get(block["block_id"], _DEFAULT_ISSUE),
                "complete": span is not None,
            }
            rel = f"eager/journal/{idx:02d}-{block['block_id']}.json"
            _signed(bundle, rel, chain, "rights-owner-2026",
                    f"chain-{block['block_id']}", rights_artifacts)
            idx += 1

    # Local revocation closure updates written along each held volume's copies
    # of the title-quote group (A and C in H1, D in H2).  Volume B has no title
    # block, so it gets none and its unrelated appendix stays live.
    for lib, vol_id, key, upd in (
        ("LIB-H1", "VOLUME-DENGYING-A", "library-h1-2026", "LOCAL-REV-H1-A-0001"),
        ("LIB-H1", "VOLUME-DENGYING-C", "library-h1-2026", "LOCAL-REV-H1-C-0001"),
        ("LIB-H2", "VOLUME-DENGYING-D", "library-h2-2026", "LOCAL-REV-H2-D-0001"),
    ):
        closure = {
            "type": "local-revocation-update", "update_id": upd,
            "library": lib, "volume_id": vol_id,
            "copy_ids": [c["copy_id"] for c in
                         catalogue["holdings"][lib][vol_id]["copies"]],
            "grant_group": "grp-title", "grant_id": "G-TITLE",
            "closed_at": "2026-08-02T09:00:00Z",
            "basis": f"upstream grant revocation propagated to held copies of {vol_id}",
        }
        _signed(bundle, f"eager/local-revocations/{upd}.json", closure, key,
                f"local-rev-{vol_id}", rights_artifacts)


def _build_lazy(bundle: Path, ledger_entries: list[dict[str, Any]],
                rights_artifacts: dict[str, str]) -> None:
    for ev in ledger_entries:
        node = {"type": "editorial-operation-node",
                "operation_id": f"OP-{ev['index']:03d}-{ev['ref']}",
                "event": ev, "committed_at": ev["at"]}
        key = "rights-registry-2026" if ev["issued_by"] != "editor" else "clerk-li-2025"
        rel = f"lazy/nodes/{ev['index']:02d}-{ev['ref']}.json"
        _signed(bundle, rel, node, key, f"op-{ev['index']}", rights_artifacts)


def _build_issues(bundle: Path, catalogue: dict[str, Any],
                  rights_artifacts: dict[str, str]) -> None:
    issues = {
        "VOLUME-DENGYING-A": ("PUB-QIXIA-A-2026-01", "first-issue 2026-01"),
        "VOLUME-DENGYING-B": ("PUB-QIXIA-B-2026-01", "first-issue 2026-01"),
        "VOLUME-DENGYING-C": ("PUB-QIXIA-C-2026-01", "first-issue 2026-01"),
        "VOLUME-DENGYING-D": ("PUB-QIXIA-D-2026-04", "new-addition 2026-04"),
    }
    for vol_id, (rec_id, issue) in issues.items():
        compiled = [{"block_id": b["block_id"],
                     "grant_id": _grant_for_block(catalogue, b)["grant_id"]}
                    for b in catalogue["volumes"][vol_id]["blocks"]]
        rec = {"type": "publication-record", "schema": "archive-coop-rights/1",
               "record_id": rec_id, "volume_id": vol_id, "edition_issue": issue,
               "issued_at": "2026-01-15T09:00:00Z" if vol_id != "VOLUME-DENGYING-D"
                            else "2026-04-10T09:00:00Z",
               "compiled_from": compiled,
               "statement": "Every editorial use location is backed by a complete "
                            "issue-time usage chain; the volume was printed only "
                            "after all chains applicable to its issue were complete."}
        key = "editor-review-2026"
        _signed(bundle, f"issue/publication-record-{vol_id[-1]}.json", rec, key,
                f"pub-{vol_id[-1]}", rights_artifacts)


def _build_holdings(bundle: Path, catalogue: dict[str, Any],
                    rights_artifacts: dict[str, str]) -> None:
    for lib, key in (("LIB-H1", "library-h1-2026"), ("LIB-H2", "library-h2-2026")):
        for vol_id, holding in (catalogue["holdings"].get(lib) or {}).items():
            rec = {"type": "holding-record", "schema": "archive-coop-rights/1",
                   "library": lib, "volume_id": vol_id, "copies": holding["copies"],
                   "recorded_at": "2026-05-02T09:00:00Z"}
            _signed(bundle, f"holdings/{lib}-{vol_id}.json", rec, key,
                    f"holding-{lib}-{vol_id}", rights_artifacts)
            for c in holding["copies"]:
                rc = {"type": "library-delivery-receipt",
                      "schema": "archive-coop-rights/1", "library": lib,
                      "volume_id": vol_id, "copy_id": c["copy_id"],
                      "batch": c["batch"], "received_at": c["received_at"],
                      "held_physically": True}
                _signed(bundle, f"holdings/receipts/{lib}-{c['copy_id']}.json", rc,
                        key, f"receipt-{c['copy_id']}", rights_artifacts)


def _build_reader_record(bundle: Path, rights_artifacts: dict[str, str]) -> None:
    """A reader's own real access record for one actual opening of volume A
    before the revocation (the reader can look up this record)."""
    rec = {
        "type": "reader-access-record", "schema": "archive-coop-rights/1",
        "record_id": "READER-A-OPEN-0001", "reader": "读者-甲",
        "library": "LIB-H1", "volume_id": "VOLUME-DENGYING-A",
        "copy_id": "A-COPY-EARLY", "opened_at": "2026-06-01T09:00:00Z",
        "readable_blocks": [
            {"block_id": "A-JIA-BODY", "grant_id": "G-JIA-BODY",
             "source_piece": "JIA-ED-V1", "lines": [3, 5]},
            {"block_id": "A-YI-BODY", "grant_id": "G-YI-BODY",
             "source_piece": "YI-ED-V1", "lines": [3, 4]},
            {"block_id": "A-BING-BODY", "grant_id": "G-BING-BODY",
             "source_piece": "BING-ED-V1", "lines": [3, 4]},
            {"block_id": "A-BING-TITLE", "grant_id": "G-TITLE",
             "source_piece": "JIA-ED-V1", "lines": [3, 3]},
            {"block_id": "A-BING-ENDNOTE", "grant_id": "G-ENDNOTE",
             "source_piece": "JIA-ED-V1", "lines": [3, 3]},
        ],
        "statement": "This is the reader's own record of an actual physical read; "
                     "later revocation does not erase it.",
    }
    _signed(bundle, "reader-records/READER-A-OPEN-0001.json", rec,
            "library-h1-2026", "reader-record-1", rights_artifacts)


def _write_manifest(bundle: Path, rights_artifacts: dict[str, str]) -> None:
    manifest = {
        "schema": "archive-coop-manifest/1",
        "case_id": "QIXIA-SERIAL-RIGHTS-USAGE",
        "title": "Serial rights/usage layer: independently readable fragments",
        "claim": "rights-usage",
        "cutoff": None,
        "catalogue": "catalogue.json",
        "policy": "policy.json",
        "trust_dir": "trust",
        "artifacts": [],
        "rights_artifacts": rights_artifacts,
    }
    write_json(bundle / "manifest.json", manifest)


# ------------------------------- scenarios ----------------------------------

T_BEFORE_REV = "2026-06-01T09:00:00Z"
T_AFTER_REV = "2026-09-01T09:00:00Z"


def scenarios() -> list[dict[str, Any]]:
    from rights_constants import scenario, expect

    full_a = dict(readable=["A-JIA-BODY", "A-YI-BODY", "A-BING-BODY",
                            "A-BING-TITLE", "A-BING-ENDNOTE"],
                  closed=[], pending=[], denied=[])
    return [
        scenario("A-normal-before-revocation", volume_id="VOLUME-DENGYING-A",
                 contract_id="CONTRACT-READER-A", library_id="LIB-H1",
                 copy_id="A-COPY-EARLY", at=T_BEFORE_REV, expected=expect(**full_a),
                 note="reader opens 甲 body and 丙's legal quotations normally"),

        scenario("A-after-title-revocation", volume_id="VOLUME-DENGYING-A",
                 contract_id="CONTRACT-READER-A", library_id="LIB-H1",
                 copy_id="A-COPY-EARLY", at=T_AFTER_REV,
                 expected=expect(readable=["A-JIA-BODY", "A-YI-BODY", "A-BING-BODY",
                                           "A-BING-ENDNOTE"],
                                 closed=["A-BING-TITLE"], pending=[], denied=[]),
                 note="revoking only 甲's title-quote authorization closes one 丙 "
                      "use; the endnote and 甲 body remain (no whole-volume refusal)"),

        scenario("B-after-title-revocation-unaffected", volume_id="VOLUME-DENGYING-B",
                 contract_id="CONTRACT-READER-B", library_id="LIB-H2",
                 copy_id="B-COPY-EARLY", at=T_AFTER_REV,
                 expected=expect(readable=["B-JIA-BODY", "B-APPENDIX"], closed=[],
                                 pending=[], denied=[]),
                 note="the unrelated whole-text appendix in another volume survives"),

        scenario("A-later-unloaned-copy-after-revocation",
                 volume_id="VOLUME-DENGYING-A", contract_id="CONTRACT-READER-A",
                 library_id="LIB-H1", copy_id="A-COPY-LATER", at=T_AFTER_REV,
                 expected=expect(readable=["A-JIA-BODY", "A-YI-BODY", "A-BING-BODY",
                                           "A-BING-ENDNOTE"],
                                 closed=["A-BING-TITLE"], pending=[], denied=[]),
                 note="later un-loaned batch judged identically from its delivery receipt"),

        scenario("A-later-copy-before-delivery-pending",
                 volume_id="VOLUME-DENGYING-A", contract_id="CONTRACT-READER-A",
                 library_id="LIB-H1", copy_id="A-COPY-LATER", at="2026-03-01T09:00:00Z",
                 expected=expect(readable=[], closed=[],
                                 pending=["A-JIA-BODY", "A-YI-BODY", "A-BING-BODY",
                                          "A-BING-TITLE", "A-BING-ENDNOTE"], denied=[]),
                 note="copy not yet physically delivered: pending-to-fill, not erased"),

        scenario("A-early-loan-before-new-citation", volume_id="VOLUME-DENGYING-A",
                 contract_id="CONTRACT-READER-A", library_id="LIB-H1",
                 copy_id="A-COPY-EARLY", at="2026-01-20T09:00:00Z",
                 expected=expect(readable=["A-JIA-BODY", "A-YI-BODY", "A-BING-BODY",
                                           "A-BING-ENDNOTE"],
                                 closed=[], pending=["A-BING-TITLE"], denied=[]),
                 note="before the new title citation was authored, its use is pending; "
                      "later it becomes readable (early loan, citation added later)"),

        scenario("A-main-only-contract-blocks-appended",
                 volume_id="VOLUME-DENGYING-A", contract_id="CONTRACT-MAIN-ONLY",
                 library_id="LIB-H1", copy_id="A-COPY-EARLY", at=T_AFTER_REV,
                 expected=expect(readable=["A-YI-BODY"], closed=[], pending=[],
                                 denied=["A-JIA-BODY", "A-BING-BODY", "A-BING-TITLE",
                                         "A-BING-ENDNOTE"]),
                 note="a main-piece-only in-library contract blocks 丙's appended "
                      "matter even though a full reader could read it"),

        scenario("A-same-title-wrong-edition-pending",
                 volume_id="VOLUME-DENGYING-A", contract_id="CONTRACT-READER-A",
                 library_id="LIB-H1", copy_id="A-COPY-EARLY", at=T_AFTER_REV,
                 substitutions={"JIA-ED-V1": "JIA-ED-V2"},
                 expected=expect(readable=["A-YI-BODY", "A-BING-BODY"],
                                 closed=["A-BING-TITLE"],
                                 pending=["A-JIA-BODY", "A-BING-ENDNOTE"], denied=[]),
                 note="version-2 「only」 edition shares 甲's title; grants bind "
                      "version-1 by digest, so 甲 uses are pending, never guessed"),

        scenario("C-title-revoked-body-survives", volume_id="VOLUME-DENGYING-C",
                 contract_id="CONTRACT-READER-C", library_id="LIB-H1",
                 copy_id="C-COPY-EARLY", at=T_AFTER_REV,
                 expected=expect(readable=["C-JIA-BODY"], closed=["C-BING-TITLE"],
                                 pending=[], denied=[]),
                 note="same authorization changes in a third bound volume; its body survives"),

        scenario("D-new-work-through-receiving-library", volume_id="VOLUME-DENGYING-D",
                 contract_id="CONTRACT-READER-D", library_id="LIB-H2",
                 copy_id="D-COPY-NEW", at=T_BEFORE_REV,
                 expected=expect(readable=["D-DING-BODY", "D-BING-TITLE"], closed=[],
                                 pending=[], denied=[]),
                 note="newly added work with both same-title editions on file reads "
                      "through the receiving library's contract"),

        scenario("D-new-work-at-delivery-instant", volume_id="VOLUME-DENGYING-D",
                 contract_id="CONTRACT-READER-D", library_id="LIB-H2",
                 copy_id="D-COPY-NEW", at="2026-04-01T09:00:00Z",
                 expected=expect(readable=["D-DING-BODY"], closed=[],
                                 pending=["D-BING-TITLE"], denied=[]),
                 note="at the receiving library's delivery instant the new work is "
                      "readable; the new title citation is still pending its chain"),

        scenario("D-new-work-same-title-wrong-edition-pending",
                 volume_id="VOLUME-DENGYING-D", contract_id="CONTRACT-READER-D",
                 library_id="LIB-H2", copy_id="D-COPY-NEW", at=T_BEFORE_REV,
                 substitutions={"DING-ED-V1": "DING-ED-V2"},
                 expected=expect(readable=["D-BING-TITLE"], closed=[],
                                 pending=["D-DING-BODY"], denied=[]),
                 note="new work's other same-title edition is pending, not matched by title"),

        scenario("D-new-work-after-title-revocation", volume_id="VOLUME-DENGYING-D",
                 contract_id="CONTRACT-READER-D", library_id="LIB-H2",
                 copy_id="D-COPY-NEW", at=T_AFTER_REV,
                 expected=expect(readable=["D-DING-BODY"], closed=["D-BING-TITLE"],
                                 pending=[], denied=[]),
                 note="the same title authorization change also closes D's title use in "
                      "the third volume; the new work's own body still reads"),

        scenario("B-stable-before-revocation", volume_id="VOLUME-DENGYING-B",
                 contract_id="CONTRACT-READER-B", library_id="LIB-H2",
                 copy_id="B-COPY-EARLY", at=T_BEFORE_REV,
                 expected=expect(readable=["B-JIA-BODY", "B-APPENDIX"], closed=[],
                                 pending=[], denied=[]),
                 note="volume B stable across the volume-A revocation window"),
    ]
