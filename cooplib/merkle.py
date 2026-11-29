"""Deterministic Merkle commitments for register absence proofs.

The register commits to a *sorted set of opaque entry keys*.  Publishing the
sorted keys (or a neighbour proof against their root) lets a verifier prove
that a particular application key is absent without learning any other
contributor's name, title, or item count: keys are one-way hashes.

Two proof shapes are implemented:

``MerkleTree``
    Standard power-of-two padded binary Merkle tree over the sorted leaves.
    ``proof(i)`` returns the sibling path.  ``verify_inclusion`` replays it.

``absence_proof`` / ``verify_absence``
    Non-membership proof for a target key: the immediate predecessor and
    successor in sorted order, each with an inclusion path, plus the claim
    that their indices are adjacent.  Because the two bytes keys bracket the
    target, no committed key can equal or straddle it.  Neighbour keys are
    hashes, so the proof discloses nothing readable about other entries.
"""
from __future__ import annotations

import bisect
import hashlib
from typing import Any

DOMAIN_LEAF = b"\x00"
DOMAIN_NODE = b"\x01"
EMPTY_LEAF = hashlib.sha256(b"\x00empty-leaf").digest()


def _h(data: bytes) -> bytes:
    return hashlib.sha256(data).digest()


def leaf_hash(key_hex: str) -> bytes:
    return _h(DOMAIN_LEAF + key_hex.encode("ascii"))


def _node(left: bytes, right: bytes) -> bytes:
    return _h(DOMAIN_NODE + left + right)


def _pad_size(n: int) -> int:
    size = 1
    while size < max(1, n):
        size <<= 1
    return size


class MerkleTree:
    """Power-of-two padded binary Merkle tree over ``keys_hex`` (sorted)."""

    def __init__(self, keys_hex: list[str]):
        self.keys = list(keys_hex)
        self.leaves = [leaf_hash(k) for k in self.keys]
        n = len(self.leaves)
        self.padded_size = _pad_size(n)
        layer = self.leaves + [EMPTY_LEAF] * (self.padded_size - n)
        self.layers: list[list[bytes]] = [layer]
        while len(layer) > 1:
            layer = [_node(layer[i], layer[i + 1]) for i in range(0, len(layer), 2)]
            self.layers.append(layer)
        self.root = self.layers[-1][0].hex()

    def proof(self, index: int) -> list[str]:
        if not 0 <= index < self.padded_size:
            raise IndexError("leaf index out of range")
        out: list[str] = []
        idx = index
        for level in self.layers[:-1]:
            sibling = idx ^ 1
            out.append(level[sibling].hex())
            idx >>= 1
        return out


def verify_inclusion(root_hex: str, key_hex: str, index: int,
                     padded_size: int, path: list[str]) -> bool:
    if index < 0 or index >= padded_size:
        return False
    if padded_size & (padded_size - 1) != 0:
        return False
    if (1 << len(path)) != padded_size:
        return False
    node = leaf_hash(key_hex)
    idx = index
    for sibling_hex in path:
        try:
            sibling = bytes.fromhex(sibling_hex)
        except ValueError:
            return False
        if idx & 1:
            node = _node(sibling, node)
        else:
            node = _node(node, sibling)
        idx >>= 1
    return idx == 0 and node.hex() == root_hex


def absence_proof(keys_sorted: list[str], target_hex: str) -> dict[str, Any]:
    """Build a non-membership proof for ``target_hex`` against sorted keys."""
    keys_sorted = list(keys_sorted)
    if keys_sorted != sorted(keys_sorted):
        raise ValueError("keys must be sorted")
    p = bisect.bisect_left(keys_sorted, target_hex)
    if p < len(keys_sorted) and keys_sorted[p] == target_hex:
        raise ValueError("target is present in the register; absence cannot be proven")
    tree = MerkleTree(keys_sorted)
    pred = None
    succ = None
    if p > 0:
        pred = {
            "index": p - 1,
            "key": keys_sorted[p - 1],
            "path": tree.proof(p - 1),
        }
    if p < len(keys_sorted):
        succ = {
            "index": p,
            "key": keys_sorted[p],
            "path": tree.proof(p),
        }
    if pred is None and succ is None:
        boundary = "empty-register"
    elif pred is None:
        boundary = "before-first"
    elif succ is None:
        boundary = "after-last"
    else:
        boundary = "between"
    return {
        "target_key": target_hex,
        "root": tree.root,
        "leaf_count": len(keys_sorted),
        "padded_size": tree.padded_size,
        "predecessor": pred,
        "successor": succ,
        "boundary": boundary,
    }


def verify_absence(proof: dict[str, Any]) -> tuple[bool, str]:
    """Return (ok, reason) for an absence proof structure."""
    try:
        target = proof["target_key"]
        root = proof["root"]
        leaf_count = int(proof["leaf_count"])
        padded_size = int(proof["padded_size"])
        pred = proof.get("predecessor")
        succ = proof.get("successor")
    except (KeyError, TypeError, ValueError) as exc:
        return False, f"malformed absence proof: {exc}"

    if leaf_count < 0:
        return False, "negative leaf count"

    if pred is None and succ is None:
        if leaf_count != 0:
            return False, "no neighbours supplied but register is non-empty"
    elif pred is None:
        if succ.get("index") != 0:
            return False, "successor is not the first committed key"
        if not (target < succ.get("key", "")):
            return False, "target is not before the first committed key"
    elif succ is None:
        if pred.get("index") != leaf_count - 1:
            return False, "predecessor is not the last committed key"
        if not (pred.get("key", "") < target):
            return False, "target is not after the last committed key"
    else:
        if succ.get("index") != pred.get("index", -2) + 1:
            return False, "predecessor and successor indices are not adjacent"
        if not (pred.get("key", "") < target < succ.get("key", "")):
            return False, "target is not strictly bracketed by its neighbours"

    for name, node in (("predecessor", pred), ("successor", succ)):
        if node is None:
            continue
        try:
            index = int(node["index"])
            key = node["key"]
            path = node["path"]
        except (KeyError, TypeError, ValueError) as exc:
            return False, f"{name} is malformed: {exc}"
        if not verify_inclusion(root, key, index, padded_size, path):
            return False, f"{name} inclusion proof does not reach the committed root"
    return True, "target key is provably absent from the committed register"
