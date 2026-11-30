"""Usage registration (使用登记) -- signed after a layout is truly issued.

Once the edition manifest and the approved plates exist, the sample station
registers, per issued layout:

  * which face may be used (允许从哪一面使用),
  * every measurement zone's orientation in the original plate
    (各测区在原片的朝向),
  * the evidence an on-site check may use to tell front from back
    (供现场确认正反面的依据): registered orientation-witness sites
    (scheme A), the protected-patch chirality reference, and the binding-clip
    reading convention (scheme B).

The registration is Ed25519-signed by the publisher and bound to the signed
edition manifest by hash, so a permit cannot be transplanted onto another
run, and a visually similar reissue (视图相似) is not covered by the old
permission.  It never modifies the protected colour patches.
"""
from . import ed25519
from .common import canonical_bytes, sha256_hex
from .zones import build_zones, BINDING_EDGE, COLUMN_PX, FIXTURE_W, FIXTURE_H

FORMAT = "platedoc-usage-v1"

DEFAULT_CLIP = {
    "edge": BINDING_EDGE,
    "front_reading": "notch-left",
    "back_reading": "notch-right",
    "requires_clip_state": "closed",
    "requires_fixture_orientation": True,
}


def manifest_hash(manifest):
    return sha256_hex(canonical_bytes(manifest))


def build_usage_registration(layouts, manifest, plate_hashes, key_seed,
                             zone_plan=None, issued="2026-11-30"):
    """layouts: [{comp, edition, allowed_face, evidence_scheme,
                  witness_sites, protected_chirality, binding_clip}]
    plate_hashes: {"c0_e0": sha256, ...} of the actually issued plates.
    Returns {"registration":..., "signature_hex":..., "public_key_hex":...}.
    """
    seed, pub = ed25519.keygen(key_seed)
    out_layouts = {}
    for lay in sorted(layouts, key=lambda l: (l["comp"], l["edition"])):
        lid = "c%d_e%d" % (lay["comp"], lay["edition"])
        out_layouts[lid] = {
            "comp": lay["comp"],
            "edition": lay["edition"],
            "allowed_face": lay.get("allowed_face", "front"),
            "evidence_scheme": lay.get("evidence_scheme", "A"),
            "face_evidence": {
                "witnesses": lay.get("witness_sites", []),
                "protected_chirality": lay.get("protected_chirality"),
                "binding_clip": lay.get("binding_clip", DEFAULT_CLIP),
            },
            "plate_sha256": plate_hashes.get(lid),
        }
    reg = {
        "format": FORMAT,
        "issued": issued,
        "publisher": "教学纹样发行社 (fictional)",
        "public_key": pub.hex(),
        "manifest_sha256": manifest_hash(manifest),
        "binding_edge": BINDING_EDGE,
        "column_px": COLUMN_PX,
        "fixture": {"width": FIXTURE_W, "height": FIXTURE_H,
                    "slot_offset": [0, 0]},
        "zones": build_zones(zone_plan),
        "layouts": out_layouts,
    }
    body = canonical_bytes(reg)
    sig = ed25519.sign(seed, pub, body)
    return {"registration": reg, "signature_hex": sig.hex(),
            "public_key_hex": pub.hex()}


def verify_usage_registration(reg, signature_hex, manifest=None):
    """Signature must verify and (if given) the manifest hash must match."""
    try:
        pub = bytes.fromhex(reg["public_key"])
        body = canonical_bytes(reg)
        if not ed25519.verify(pub, body, bytes.fromhex(signature_hex)):
            return False
    except Exception:
        return False
    if manifest is not None and \
            reg.get("manifest_sha256") != manifest_hash(manifest):
        return False
    return True


def layout_entry(reg, comp, edition):
    return reg.get("layouts", {}).get("c%d_e%d" % (comp, edition))


def layout_id(comp, edition):
    return "c%d_e%d" % (comp, edition)
