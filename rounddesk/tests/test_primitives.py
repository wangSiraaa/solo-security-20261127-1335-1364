"""原语、轮次钟与哈希链的单元测试。"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from rdlib.clock import RoundSchedule
from rdlib.log import AppendLog, ChainBrokenError
from rdlib.primitives import (
    EnvelopeError,
    canonical,
    decode_token,
    digest_text,
    encode_token,
    generate_secret,
    sign_envelope,
    verify_envelope,
)


class ClockTests(unittest.TestCase):
    def setUp(self) -> None:
        self.sched = RoundSchedule("office-A", 4000, 10000)

    def test_in_window_belongs_to_today_round(self) -> None:
        rid, verdict = self.sched.classify(6000)
        self.assertEqual(verdict, "in-window")
        self.assertEqual(rid, "office-A/day00000")
        self.assertEqual(self.sched.cutoff(6000), 14000)

    def test_after_cutoff_drops_to_next_round(self) -> None:
        rid, verdict = self.sched.classify(15000)
        self.assertEqual(verdict, "after-cutoff")
        self.assertEqual(rid, "office-A/day00001")

    def test_before_window_defers_to_next_round(self) -> None:
        rid, verdict = self.sched.classify(1000)
        self.assertEqual(verdict, "before-window")
        self.assertEqual(rid, "office-A/day00001")

    def test_next_day_uses_independent_round_id(self) -> None:
        # 次日同一开放时段：86400 + 6000 落在次日窗内。
        rid, verdict = self.sched.classify(86400 + 6000)
        self.assertEqual(verdict, "in-window")
        self.assertEqual(rid, "office-A/day00001")


class EnvelopeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.secret = generate_secret(self.tmp / "secret.key")
        self.key = self.secret.read_bytes()

    def test_sign_and_verify_roundtrip(self) -> None:
        env = sign_envelope({"a": 1, "中文": "值"}, key_id="k1",
                            secret=self.key)
        payload = verify_envelope(env, key_id="k1", verify_key=self.key)
        self.assertEqual(payload["中文"], "值")

    def test_tampered_payload_is_rejected(self) -> None:
        env = sign_envelope({"a": 1}, key_id="k1", secret=self.key)
        env["payload"]["a"] = 2
        with self.assertRaises(EnvelopeError):
            verify_envelope(env, key_id="k1", verify_key=self.key)

    def test_wrong_key_id_is_rejected(self) -> None:
        env = sign_envelope({"a": 1}, key_id="k1", secret=self.key)
        with self.assertRaises(EnvelopeError):
            verify_envelope(env, key_id="other", verify_key=self.key)

    def test_token_codec(self) -> None:
        env = sign_envelope({"x": digest_text("abc")}, key_id="k1",
                            secret=self.key)
        token = encode_token(env)
        self.assertEqual(decode_token(token), env)

    def test_canonical_encoding_is_stable(self) -> None:
        self.assertEqual(canonical({"b": 1, "a": 2}),
                         canonical({"a": 2, "b": 1}))


class HashChainTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.log = AppendLog(self.tmp / "events.log")

    def test_chain_replays_in_order(self) -> None:
        self.log.append(1, "a", "e1", {"n": 1})
        self.log.append(2, "a", "e2", {"n": 2})
        events = self.log.replay()
        self.assertEqual([e.seq for e in events], [1, 2])
        self.assertEqual(events[1].prev_hash, events[0].entry_hash)

    def test_tampering_a_line_breaks_chain(self) -> None:
        self.log.append(1, "a", "e1", {"n": 1})
        self.log.append(2, "a", "e2", {"n": 2})
        lines = (self.tmp / "events.log").read_text().splitlines()
        record = json.loads(lines[0])
        record["data"]["n"] = 999
        lines[0] = json.dumps(record, separators=(",", ":"))
        (self.tmp / "events.log").write_text("\n".join(lines) + "\n")
        with self.assertRaises(ChainBrokenError):
            AppendLog(self.tmp / "events.log").replay()

    def test_preview_log_is_a_separate_file(self) -> None:
        preview = AppendLog(self.tmp / "preview.log")
        before = self.log.tail_hash
        preview.append(1, "backstage", "preview-entered", {"m": "MS-3"})
        self.assertEqual(self.log.tail_hash, before)
        self.assertEqual(self.log.size, 0)
        self.assertEqual(preview.size, 1)


if __name__ == "__main__":
    unittest.main()
