"""Approval authority follows the policy (mohit, 19 Dec 2026).

SOP section 5: a Claims Executive approves a payable amount up to 1,50,000, a Claims Manager up to 5,00,000, the
Head of Claims anything above that and every constructive total loss. Manual 8.1 and 8.2: the payable amount decides,
not the estimate, as varied by a circular or regional memo in force for the region and class of claim. Late,
referred and fraud-flagged claims go to a Claims Manager whatever the amount.

    python -m pytest -q tests/test_approval_authority.py
"""
import os
import sys
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "app"))
os.environ.setdefault("DECISIONS_DB", os.path.join(tempfile.mkdtemp(), "decisions.db"))
os.environ["ASK_LOG_FILE"] = ""

import decisions  # noqa: E402
import desk  # noqa: E402

RANK = {"Claims Executive": 1, "Claims Manager": 2, "Head of Claims": 3}


class ApprovalAuthority(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        rows = desk.DATABASE.q("select claim_no from claims where status in ('assessed','referred')")
        cls.pending = {r["claim_no"]: desk.ENGINE.approver(r["claim_no"]) for r in rows}

    def test_sop_limits_are_read_from_the_sop(self):
        a = desk.ENGINE.r.approval
        self.assertEqual((a["executive"], a["manager"]), (150000, 500000))

    def test_every_pending_claim_follows_the_bands(self):
        for claim, a in self.pending.items():
            with self.subTest(claim=claim):
                if a["pay"]["total_loss"]:
                    self.assertEqual(a["role"], "Head of Claims")
                    continue
                limit = self.limit(a)
                amount = a["amount"]           # the payable amount, never the estimate (Manual 8.2)
                band = "Claims Executive" if amount <= limit else "Claims Manager" if amount <= 500000 else "Head of Claims"
                self.assertEqual(a["amount_role"], band)
                expect = "Claims Manager" if a["referrals"] and RANK[band] < 2 else band
                self.assertEqual(a["role"], expect)

    @staticmethod
    def limit(a):
        """The executive limit for this claim: SOP 5, or the circular or memo the engine applied."""
        return next((o["executive"] for o in desk.ENGINE.r.approval_overrides if o["file"] in a["why"]), 150000)

    @staticmethod
    def estimate(claim):
        return desk.DATABASE.q("select estimate_amount e from claims where claim_no=?", claim)[0]["e"] or 0

    def test_bands_use_payable_not_estimate(self):
        hit = [a for k, a in self.pending.items() if not a["pay"]["total_loss"] and not a["referrals"]
               and a["amount"] <= self.limit(a) < self.estimate(k)]
        self.assertTrue(hit, "expected a claim whose estimate is above the limit but payable is within it")
        for a in hit:
            self.assertEqual(a["role"], "Claims Executive")

    def test_circular_overrides_are_the_image_values(self):
        o = {x["file"].split("_")[0] + x.get("region", ""): x["executive"] for x in desk.ENGINE.r.approval_overrides}
        self.assertEqual(o.get("CircularWest-3"), 100000)   # the scan's image says 1,00,000; its text layer is wrong
        self.assertEqual(o.get("MemoNorth-2"), 200000)

    def test_server_refuses_approval_above_authority(self):
        exe = {"id": "ST-003", "role": "claims_executive", "name": "test"}
        above = [k for k, a in self.pending.items() if a["role"] != "Claims Executive"]
        self.assertTrue(above)
        with self.assertRaises(PermissionError):
            decisions.decide(exe, above[0], "approve", "")
        mgr = {"id": "ST-031", "role": "claims_manager", "name": "test"}
        head = [k for k, a in self.pending.items() if a["role"] == "Head of Claims"]
        if head:
            with self.assertRaises(PermissionError):
                decisions.decide(mgr, head[0], "approve", "")


if __name__ == "__main__":
    unittest.main()
