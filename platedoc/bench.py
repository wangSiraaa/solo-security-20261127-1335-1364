"""Bench / fixture confirmation engine (课室安装员现场确认).

The classroom installer knows only: today's bench (当日台面), which hole
holds the measurement head (哪一个孔装了测量头), the course bookings
(课程预约) and the occupied positions (已占用的位置).  An experiment order
(实验开单) is confirmed only when live evidence proves that the actual path
runs through an approved zone (实际走的是获准区):

  1. the field image must be a live partial view -- an old whole-plate image
     is never accepted as the field view (不得以旧整版替现场图);
  2. the sheet's edition must verify against a signed manifest, and the
     layout must be covered by a signed usage registration the bench holds
     (a visually similar reissue is not covered by the old permission);
  3. the face is determined from pixel evidence (mark chirality, registered
     witnesses, protected-patch chirality, binding clip) -- never from the
     publication's left/right notes or the photo's own labels;
  4. the measured seat must match the registered fixture seat, so the
     sheet's coordinates in the fixture are evidence-backed;
  5. the head's fixture position, mapped through the *determined* face, must
     land inside a measurement zone -- the mirror position is the
     observation zone and is refused (挡住误接).

On success the installer signs a class receipt (课时回单) recording the
operable virtual measurement head and the original zone.
"""
import os

from . import ed25519, faceproof, layout, usereg, witness, zones
from .common import canonical_bytes, sha256_hex
from .iohelp import load_json
from .pngcodec import read_png

HEAD_RADIUS_PX = 24
SEAT_TOL_PX = 2.0
WITNESS_TOL_PX = 3.0


# ---------------------------------------------------------------------------
# run loading (one issuance directory = one signed run)
# ---------------------------------------------------------------------------
def load_run(dirpath):
    """Load an issuance dir: manifest + signature, usage registration +
    signature, layout spec, plate paths.  Both signatures are verified."""
    manifest = load_json(os.path.join(dirpath, "edition_manifest.json"))
    with open(os.path.join(dirpath, "edition_manifest.sig")) as f:
        msig = f.read().strip()
    reg = load_json(os.path.join(dirpath, "usage_registration.json"))
    with open(os.path.join(dirpath, "usage_registration.sig")) as f:
        rsig = f.read().strip()
    spec = load_json(os.path.join(dirpath, "layout_spec.json"))
    plates = {}
    for lid in reg.get("layouts", {}):
        plates[lid] = os.path.join(dirpath, "plates", "plate_%s.png" % lid)
    return {
        "id": dirpath, "dir": dirpath,
        "manifest": manifest, "registration": reg, "spec": spec,
        "plates": plates,
        "manifest_ok": layout.verify_manifest(manifest, msig),
        "registration_ok": usereg.verify_usage_registration(reg, rsig,
                                                            manifest),
    }


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------
def pixel_hash(img):
    return sha256_hex(b"".join(bytes(px) for row in img.pixels for px in row))


def bench_keypair(bench_id):
    seed = bytes.fromhex(sha256_hex(("platedoc-bench:" + bench_id).encode()))
    return ed25519.keygen(seed)


def _rot_point(k, w, h, x, y):
    k %= 4
    if k == 0:
        return (x, y)
    if k == 1:
        return (h - 1 - y, x)
    if k == 2:
        return (w - 1 - x, h - 1 - y)
    return (y, w - 1 - x)


def _unrot_point(k, w, h, x, y):
    return _rot_point((4 - k) % 4, w, h, x, y) if k % 2 == 0 else \
        _rot_point_inv_odd(k, w, h, x, y)


def _rot_point_inv_odd(k, w, h, x, y):
    # inverse of _rot_point for odd k (dims swap under 90/270 rotation)
    if k % 4 == 1:      # forward: (x,y) -> (h-1-y, x); inverse:
        return (y, h - 1 - x)
    return (w - 1 - y, x)   # k == 3


def compose_fixture_to_original(A, b, camera, img_w, img_h):
    """Compose camera offset/rotation with the measured affine into a
    fixture->original map for the received photo.  The affine already
    carries the sheet's handedness (det<0 for a back-up load), so no
    digital mirroring is needed here."""
    k = int(camera.get("rotation_k", 0)) % 4
    cx, cy = camera.get("offset", [0, 0])
    if k % 2 == 0:
        w, h = img_w, img_h
    else:
        w, h = img_h, img_w

    def m(fx, fy):
        px, py = _rot_point(k, w, h, fx - cx, fy - cy)
        ox = A[0][0] * px + A[0][1] * py + b[0]
        oy = A[1][0] * px + A[1][1] * py + b[1]
        return (ox, oy)
    return m


def seat_residual(map_fn, face):
    """Max |map_fn(f) - T_face(f)| over the fixture corners."""
    t = zones.seat_transform(face)
    worst = 0.0
    for fx, fy in ((0, 0), (zones.FIXTURE_W - 1, 0),
                   (0, zones.FIXTURE_H - 1),
                   (zones.FIXTURE_W - 1, zones.FIXTURE_H - 1)):
        ox, oy = map_fn(fx, fy)
        ex, ey = t(fx, fy)
        worst = max(worst, ((ox - ex) ** 2 + (oy - ey) ** 2) ** 0.5)
    return worst


def photo_point_of(camera, img_w, img_h, fixture_xy):
    """Map a fixture point into the photo (camera offset + rotation)."""
    k = int(camera.get("rotation_k", 0)) % 4
    cx, cy = camera.get("offset", [0, 0])
    if k % 2 == 0:
        w, h = img_w, img_h
    else:
        w, h = img_h, img_w
    return _rot_point(k, w, h, fixture_xy[0] - cx, fixture_xy[1] - cy)


def fixture_point_of(camera, img_w, img_h, photo_xy):
    """Inverse of photo_point_of."""
    k = int(camera.get("rotation_k", 0)) % 4
    cx, cy = camera.get("offset", [0, 0])
    if k % 2 == 0:
        w, h = img_w, img_h
    else:
        w, h = img_h, img_w
    x, y = _unrot_point(k, w, h, photo_xy[0], photo_xy[1])
    return (x + cx, y + cy)


def _original_to_fixture(face, ox, oy):
    if face == "front":
        return (ox, oy)
    return (zones.FIXTURE_W - 1 - ox, oy)


# ---------------------------------------------------------------------------
# refusal / observation-request helpers
# ---------------------------------------------------------------------------
def _refuse(out, reason, **extra):
    out["result"] = "refused"
    out["reasons"].append(reason)
    out.update(extra)
    return out


def build_observation_request(order, reg_layout, reg, spec):
    """Explicit supplementary-observation request (明确的补观测请求)."""
    reqs = [{
        "kind": "edition_mark",
        "detail": "裁一片含至少一个完整印记(32px块,锚点四角齐全)的局部,"
                  "以证明版次并给出坐标基准",
    }]
    if reg_layout is not None:
        sites = reg_layout.get("face_evidence", {}).get("witnesses") or []
        if sites:
            reqs.append({
                "kind": "orientation_witness",
                "detail": "裁一片含注册定向见证的边缘局部(准改边),"
                          "三角手性可辨正反",
                "sites": [{"id": s["id"], "region": s["region"]}
                          for s in sites],
            })
        if reg_layout.get("evidence_scheme") == "B":
            reqs.append({
                "kind": "binding_clip",
                "detail": "装片时记录装订夹读数,并保住夹具朝向与开合状态",
            })
    rects = (reg or {}).get("zones") and spec.get("protected_rects")
    if rects:
        reqs.append({
            "kind": "protected_patch",
            "detail": "裁一片含辨色保护区的局部,四象限固定色序可辨正反"
                      "(辨色块只读,不可改动)",
            "regions": [list(r) for r in spec["protected_rects"]],
        })
    return reqs


# ---------------------------------------------------------------------------
# witness checks (scheme A): predicted through the registered seat
# ---------------------------------------------------------------------------
def _check_witness_sites(img, camera, sites, face, tag, out):
    """Verify every registered witness that falls inside the photo.

    Returns (votes, locked) or refuses via out on the first problem.
    """
    votes, locked = [], []
    for s in sites:
        fx, fy = _original_to_fixture(face, s["r_anchor"][0],
                                      s["r_anchor"][1])
        px, py = photo_point_of(camera, img.width, img.height, (fx, fy))
        if not (0 <= px < img.width and 0 <= py < img.height):
            continue                    # site outside this photo: skip
        w = witness.read_witness_near(img, (px, py))
        if w is None:
            _refuse(out, "%s_witness_missing" % tag,
                    detail={"site": s["id"], "expected_at": [px, py]})
            return None, None
        got_face = "front" if w["sign"] == s.get("front_sign", 1) else "back"
        votes.append(("orientation_witness:%s" % s["id"], got_face))
        # coordinate verification from the same physical piece
        mfx, mfy = fixture_point_of(camera, img.width, img.height,
                                    (w["red"][0], w["red"][1]))
        tox, toy = zones.seat_transform(face)(mfx, mfy)
        err = ((tox - s["r_anchor"][0]) ** 2 +
               (toy - s["r_anchor"][1]) ** 2) ** 0.5
        if err > WITNESS_TOL_PX:
            _refuse(out, "%s_coordinate_mismatch" % tag,
                    detail={"site": s["id"], "error_px": round(err, 3)})
            return None, None
        locked.append({"site": s["id"], "error_px": round(err, 3)})
    return votes, locked


# ---------------------------------------------------------------------------
# the confirmation itself
# ---------------------------------------------------------------------------
def confirm_order(field_img, order, bench, runs, load_event=None,
                  edge_img=None):
    """Confirm an experiment order from live evidence.

    Returns a result dict: confirmed (with signed receipt) | refused (with
    reasons) | needs_more_observation (with an explicit request).
    """
    out = {"result": None, "reasons": [], "order": dict(order),
           "bench_id": bench.get("bench_id")}

    # -- 0. the field view must not be an old whole plate ------------------
    if (field_img.width, field_img.height) == (zones.FIXTURE_W,
                                               zones.FIXTURE_H):
        fh = pixel_hash(field_img)
        for run in runs:
            for lid, path in run["plates"].items():
                if os.path.exists(path) and pixel_hash(read_png(path)) == fh:
                    return _refuse(
                        out, "stale_whole_plate",
                        detail="现场图与已发行整版 %s 完全一致;须提交现场局部"
                               "图像,不得以旧整版替现场图" % lid)

    # -- 1. edition attribution + face from affine handedness --------------
    manifests = [(r["id"], r["manifest"]) for r in runs]
    mc = faceproof.analyse_field(field_img, manifests)
    if mc == "ambiguous":
        return _refuse(out, "edition_ambiguous",
                       detail="同一裁片读出多个版次的有效印记")
    if mc is None:
        reg_layout, reg, spec = _booked_registration(order, runs)
        return {
            "result": "needs_more_observation",
            "reasons": ["no_decidable_evidence"],
            "detail": "此裁片读不出可定版的印记,也无法确认正反面",
            "observation_request": build_observation_request(
                order, reg_layout, reg, spec or {}),
            "order": dict(order), "bench_id": bench.get("bench_id"),
        }
    hits = [h for h in mc["hits"]]
    if len({(h["comp"], h["edition"]) for h in hits}) > 1:
        return _refuse(out, "edition_ambiguous")
    if len({h["run"] for h in hits}) > 1:
        return _refuse(out, "layout_registered_twice",
                       detail="同一版次出现在多个发行批次,无法唯一对应许可")
    hit = hits[0]
    run = next(r for r in runs if r["id"] == hit["run"])
    if not run["manifest_ok"] or not run["registration_ok"]:
        return _refuse(out, "registration_invalid",
                       detail="发行清单或使用登记签验失败")
    comp, edition = hit["comp"], hit["edition"]
    lid = usereg.layout_id(comp, edition)
    reg = run["registration"]
    reg_layout = usereg.layout_entry(reg, comp, edition)
    if reg_layout is None:
        return _refuse(out, "layout_not_registered",
                       detail="版面 %s 不在本台持有的使用登记内;"
                              "新片不可按旧允许运行" % lid)

    # -- 2. order vs the installer's knowledge -----------------------------
    if order.get("layout") != lid:
        return _refuse(out, "booking_mismatch",
                       detail="预约版面 %s,实际入夹为 %s"
                              % (order.get("layout"), lid))
    bookings = bench.get("bookings", [])
    if not any(b.get("course") == order.get("course")
               and b.get("slot") == order.get("slot")
               and b.get("layout") == lid for b in bookings):
        return _refuse(out, "no_booking",
                       detail="当日台面无此课程/位置/版面预约")
    if order.get("slot") in bench.get("occupied", []):
        return _refuse(out, "slot_occupied",
                       detail="位置 %s 已占用" % order.get("slot"))
    if order.get("installation_id") != bench.get("current_installation"):
        return _refuse(out, "stale_installation",
                       detail="开单的安装次别 %s 与当前安装 %s 不符"
                              % (order.get("installation_id"),
                                 bench.get("current_installation")))

    # -- 3. face from live evidence ----------------------------------------
    votes = [("edition_mark_affine", mc["face"])]
    camera = order.get("camera")
    if camera is None:
        return _refuse(out, "camera_unregistered",
                       detail="缺少本台相机对夹具的注册参数(偏移/转角)")
    composed = compose_fixture_to_original(hit["A"], hit["b"], camera,
                                           field_img.width,
                                           field_img.height)
    scheme = reg_layout.get("evidence_scheme", "A")
    evidence = {"scheme": scheme}
    if scheme == "B":
        if not load_event:
            return _refuse(out, "load_state_missing",
                           detail="方案B须保住装片时夹具的朝向和开合状态")
        if load_event.get("clip_state") != "closed":
            return _refuse(out, "clip_not_closed",
                           detail="装订夹未闭合,不可开单")
        if load_event.get("fixture_orientation_deg") is None:
            return _refuse(out, "fixture_state_missing",
                           detail="未记录夹具朝向")
        cv = faceproof.clip_vote(
            load_event,
            reg_layout["face_evidence"].get("binding_clip"))
        if cv is None:
            return _refuse(out, "clip_reading_unknown",
                           detail="装订夹读数与登记不符")
        votes.append(("binding_clip", cv))
        evidence["load_event"] = load_event
    sites = reg_layout["face_evidence"].get("witnesses") or []
    if sites:
        wvotes, locked = _check_witness_sites(
            field_img, camera, sites, mc["face"], "witness", out)
        if wvotes is None:
            return out
        votes.extend(wvotes)
        evidence["main_witnesses"] = locked
    face, all_votes = faceproof.fuse_votes(votes)
    evidence["votes"] = [[s, f] for (s, f) in all_votes]
    if face == "conflict":
        return _refuse(out, "face_evidence_conflict",
                       detail="正反证据互相矛盾: %s" % (all_votes,))
    if face is None:
        return _refuse(out, "face_unknown")

    # -- 4. permitted face --------------------------------------------------
    if face != reg_layout.get("allowed_face", "front"):
        return _refuse(out, "face_not_permitted",
                       detail="版面 %s 只许 %s 面使用,当前为 %s 面"
                              % (lid, reg_layout.get("allowed_face"), face))

    # -- 5. seat consistency ------------------------------------------------
    residual = seat_residual(composed, face)
    if residual > SEAT_TOL_PX:
        return _refuse(out, "seat_inconsistent",
                       detail="实测入座与注册座位不符,残差 %.2f px" % residual)

    # -- 6. head lands on an approved zone ----------------------------------
    hole = bench.get("holes", {}).get(order.get("head_hole"))
    if hole is None:
        return _refuse(out, "unknown_head_hole",
                       detail="未知测量头孔位 %s" % order.get("head_hole"))
    o_head = zones.map_head(face, hole)
    zone = zones.zone_at(reg["zones"], o_head[0], o_head[1])
    if zone is None:
        return _refuse(out, "head_outside_zones",
                       detail="测量头落在 %s,不在任何登记测区内" % (o_head,))
    if zone.get("role") != "measure":
        return _refuse(out, "head_on_observe_zone",
                       detail="测量头落在镜像观察区 %s(原片坐标 %s),"
                              "挡住误接" % (zone.get("name"), o_head))

    # -- 7. scheme A edge piece: lock to same sheet + same installation ----
    edge_locked = []
    if edge_img is not None:
        if not sites:
            return _refuse(out, "edge_not_applicable",
                           detail="该版面无常驻印面见证,边件无从锁定")
        edge_camera = order.get("edge_camera")
        if edge_camera is None:
            return _refuse(out, "edge_camera_unregistered")
        ev, edge_locked = _check_witness_sites(
            edge_img, edge_camera, sites, face, "edge", out)
        if ev is None:
            return out
        if not edge_locked:
            return _refuse(out, "edge_witness_missing",
                           detail="边件中未找到该版面的注册定向见证,"
                                  "无法锁到同一片同一次安装")
        if any(f != face for (_, f) in ev):
            return _refuse(out, "edge_face_conflict")

    # -- 8. confirm: sign the class receipt --------------------------------
    seed, pub = bench_keypair(bench["bench_id"])
    if pub.hex() != bench.get("bench_pubkey"):
        return _refuse(out, "bench_key_mismatch")
    receipt = {
        "format": "platedoc-receipt-v1",
        "bench_id": bench["bench_id"],
        "date": bench.get("date"),
        "course": order.get("course"),
        "slot": order.get("slot"),
        "installation_id": order.get("installation_id"),
        "layout": lid, "comp": comp, "edition": edition,
        "face": face,
        "face_evidence": [s for (s, _) in all_votes],
        "seat": {"camera": camera,
                 "max_residual_px": round(residual, 3)},
        "virtual_head": {
            "hole": order.get("head_hole"),
            "fixture_xy": list(hole),
            "original_xy": o_head,
            "radius_px": HEAD_RADIUS_PX,
            "map": face,
        },
        "zone": zone,
        "evidence_hashes": {
            "field_image_sha256": pixel_hash(field_img),
            "edge_image_sha256": pixel_hash(edge_img) if edge_img else None,
            "registration_sha256": sha256_hex(canonical_bytes(reg)),
            "manifest_sha256": reg.get("manifest_sha256"),
        },
        "edge_locked_sites": edge_locked,
        "installer": "课室安装员",
        "bench_pubkey": pub.hex(),
    }
    receipt["receipt_id"] = sha256_hex(canonical_bytes({
        "installation_id": receipt["installation_id"], "layout": lid,
        "hole": receipt["virtual_head"]["hole"],
        "field": receipt["evidence_hashes"]["field_image_sha256"],
    }))[:16]
    receipt["bench_signature"] = ed25519.sign(
        seed, pub, canonical_bytes(receipt)).hex()
    out["result"] = "confirmed"
    out["receipt"] = receipt
    out["evidence"] = evidence
    return out


def _booked_registration(order, runs):
    """Registration entry for the order's booked layout (if the bench holds
    it) -- used to make the observation request specific."""
    for run in runs:
        reg = run["registration"]
        for lid, lay in reg.get("layouts", {}).items():
            if lid == order.get("layout"):
                return lay, reg, run["spec"]
    return None, None, None


# ---------------------------------------------------------------------------
# receipt verification + the synthetic measurement
# ---------------------------------------------------------------------------
def verify_receipt(receipt):
    body = dict(receipt)
    sig = body.pop("bench_signature", None)
    if not sig:
        return False
    try:
        return ed25519.verify(bytes.fromhex(receipt["bench_pubkey"]),
                              canonical_bytes(body), bytes.fromhex(sig))
    except Exception:
        return False


def run_measurement(plate_img, receipt):
    """Start one synthetic measurement (合成测量) on the confirmed mapping.

    Uses only the receipt's virtual head + original zone against the issued
    original plate, and returns a measurement record.
    """
    zone = receipt["zone"]
    x0, y0, x1, y1 = zone["rect"]
    hx, hy = receipt["virtual_head"]["original_xy"]
    if not (x0 <= hx < x1 and y0 <= hy < y1):
        raise ValueError("virtual head is outside the receipt's zone")
    acc = [0, 0, 0]
    n = 0
    h = sha256_hex(b"".join(
        bytes(px)
        for y in range(y0, y1, 4) for px in plate_img.pixels[y][x0:x1:4]))
    for y in range(y0, y1, 4):
        for x in range(x0, x1, 4):
            px = plate_img.pixels[y][x]
            acc[0] += px[0]
            acc[1] += px[1]
            acc[2] += px[2]
            n += 1
    return {
        "format": "platedoc-measurement-v1",
        "receipt_id": receipt["receipt_id"],
        "layout": receipt["layout"],
        "zone": zone["name"],
        "head_original_xy": [hx, hy],
        "samples": n,
        "mean_rgb": [round(a / max(1, n), 2) for a in acc],
        "zone_sha256": h,
    }
