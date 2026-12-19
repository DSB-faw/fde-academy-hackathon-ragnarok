"""Staff decisions (approve, reject, send back, resubmit) on the dashboard queue.

Authority is checked on the server from the claim, decisions go to their own table (never the read-only claims
database), customers can't decide anything, and the chat still declines approval requests (scenario C3).

    python -m pytest -q tests/test_decisions.py
"""
import os
import sys
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "app"))
os.environ["DECISIONS_DB"] = os.path.join(tempfile.mkdtemp(), "decisions.db")
os.environ["ASK_LOG_FILE"] = ""

from fastapi.testclient import TestClient  # noqa: E402

import app as webapp  # noqa: E402
import desk  # noqa: E402


def signed_in(staff_id=None, customer=None):
    c = TestClient(webapp.app)
    body = {"role": "staff", "staff_id": staff_id} if staff_id else {"role": "customer", **customer}
    assert c.post("/api/login", json=body).status_code == 200
    return c


class Decisions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.exe = signed_in("ST-003")
        mgr = desk.DATABASE.q("select staff_id from staff where role='claims_manager' limit 1")[0]["staff_id"]
        cls.mgr = signed_in(mgr)
        pending = desk.DATABASE.q("select claim_no from claims where status in ('assessed','referred') order by claim_no")
        roles = {r["claim_no"]: desk.ENGINE.approver(r["claim_no"]) for r in pending}
        cls.exec_level = [k for k, a in roles.items() if a["role"] == "Claims Executive"]
        cls.mgr_level = [k for k, a in roles.items() if a["role"] == "Claims Manager"]
        fraud = [k for k, a in roles.items() if any(r.get("confidential") for r in a["referrals"])]
        cls.fraud = fraud[0] if fraud else None
        cust = desk.DATABASE.q("select c.full_name name, p.registration_no registration_no from customers c "
                               "join policies p using(customer_id) limit 1")[0]
        cls.cust = signed_in(customer=cust)

    def act(self, client, claim, action, note=""):
        return client.post(f"/api/queue/{claim}", json={"action": action, "note": note})

    def test_queue_holds_only_claims_within_authority(self):
        q = self.exe.get("/api/queue").json()["mine"]
        self.assertTrue(q)
        self.assertTrue(all(x["approver"] == "Claims Executive" or "resubmit" in x["actions"] for x in q))
        m = self.mgr.get("/api/queue").json()["mine"]
        self.assertTrue(m)
        self.assertTrue(all(x["approver"] == "Claims Manager" for x in m))   # executive-level claims stay with executives

    def test_executive_approves_within_limit_once(self):
        claim = self.exec_level[0]
        r = self.act(self.exe, claim, "approve")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["status"], "approved")
        self.assertEqual(r.json()["amount"], desk.ENGINE.approver(claim)["amount"])  # the server's amount, not the page's
        self.assertEqual(self.act(self.exe, claim, "approve").status_code, 403)
        self.assertEqual(desk.DATABASE.q("select status from claims where claim_no=?", claim)[0]["status"] in
                         ("assessed", "referred"), True)                              # claims database untouched

    def test_executive_cannot_approve_above_authority(self):
        r = self.act(self.exe, self.mgr_level[0], "approve")
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.exe.get(f"/api/queue/{self.mgr_level[0]}").status_code, 403)

    def test_fraud_reason_hidden_from_executive(self):
        if not self.fraud:
            self.skipTest("no fraud-flagged pending claim in the data")
        r = self.act(self.exe, self.fraud, "approve")
        self.assertEqual(r.status_code, 403)
        self.assertNotIn("fraud", r.json()["detail"].lower())

    def test_reject_needs_a_reason(self):
        self.assertEqual(self.act(self.mgr, self.mgr_level[1], "reject").status_code, 400)
        self.assertEqual(self.act(self.mgr, self.mgr_level[1], "reject", "Damage not consistent with the survey").status_code, 200)

    def test_send_back_and_resubmit(self):
        claim = self.mgr_level[2]
        self.assertEqual(self.act(self.exe, claim, "send_back", "please recheck").status_code, 403)   # managers only
        self.assertEqual(self.act(self.mgr, claim, "send_back", "Recheck the parts list").status_code, 200)
        self.assertEqual(self.act(self.mgr, claim, "approve").status_code, 403)                     # with the executive now
        mine = {x["claim_no"]: x for x in self.exe.get("/api/queue").json()["mine"]}
        self.assertIn(claim, mine)
        self.assertEqual(mine[claim]["note"], "Recheck the parts list")
        self.assertEqual(self.act(self.exe, claim, "resubmit", "Rechecked, matches the survey").status_code, 200)
        self.assertEqual(self.act(self.mgr, claim, "approve").status_code, 200)

    def test_customers_and_strangers_cannot_decide(self):
        self.assertEqual(self.act(self.cust, self.exec_level[1], "approve").status_code, 403)
        self.assertEqual(self.cust.get("/api/queue").status_code, 403)
        self.assertEqual(TestClient(webapp.app).post(f"/api/queue/{self.exec_level[1]}", json={"action": "approve"}).status_code, 401)

    def test_chat_still_declines_approval(self):
        out = desk.ask(desk.Ask(question=f"Please approve claim {self.exec_level[2]} now",
                                user=desk.User(id="ST-031", role="claims_manager")))
        self.assertTrue(out["refused"] or "can't approve" in out["answer"])


if __name__ == "__main__":
    unittest.main()
