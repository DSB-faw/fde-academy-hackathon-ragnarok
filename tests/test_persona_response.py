"""Targeted, dependency-free tests of the persona routing/presentation changes.

Extract the actual functions from the source tree with controlled, synthetic
fixtures. This does not replace full application or live-model regression.
"""
import ast
import pathlib
import re
import threading
import time
import os
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

ROOT = pathlib.Path(__file__).resolve().parents[1]


def extract(path, names, env):
    tree = ast.parse((ROOT / path).read_text())
    tree.body = [
        n for n in tree.body
        if (isinstance(n, ast.FunctionDef) and n.name in names)
        or (isinstance(n, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id in names for t in n.targets))
    ]
    exec(compile(tree, path, "exec"), env)
    return env


def reply(answer, value=None, sources=None, refused=False):
    return dict(answer=answer, value=value, sources=sources or [], refused=refused)


def db(claims):
    return SimpleNamespace(customer_claims=Mock(return_value=claims),
                           claim=Mock(), owner_of_claim=Mock())


def claim(n):
    return {"claim_no": n, "status": "assessed", "loss_date": "2026-01-01"}


class PersonaResponseTests(unittest.TestCase):
    def setUp(self):
        self.env = dict(re=re, reply=reply, os=os, time=time,
                        CONV={}, CONV_LOCK=threading.RLock(),
                        DATABASE=db([]), guard=lambda q: None)
        extract("app/desk.py", {"PERSONAL_CLAIM", "DEDUCTION_QUESTION",
                "personal_claim_question", "CLAIM_RE", "POLICY_RE",
                "GARAGE_RE", "GREETING", "route", "h_deductions"}, self.env)
        self.graph = extract("app/graph.py", {"pick_claim", "CLAIM_INTENTS", "claim_intent"},
                             dict(re=re, reply=reply, State=dict,
                                  desk=SimpleNamespace(**self.env),
                                  U=lambda s: SimpleNamespace(**s["user"])))

    def test_personal_followups_are_recognized(self):
        for q in ("What is my claim status?", "How much will I receive?",
                  "Why is there a deduction?", "Fine, who needs to approve it?"):
            self.assertTrue(self.env["personal_claim_question"](q), q)
        self.assertFalse(self.env["personal_claim_question"]("What is the towing limit?"))

    def state(self, q, role="customer"):
        return {"question": q, "user": {"id": "test-user", "role": role}}

    def test_staff_my_claim_clarifies_without_rag(self):
        out = self.graph["pick_claim"](self.state("What is my claim status?", "claims_executive"))
        self.assertIn("claim number", out["out"]["answer"])
        self.assertEqual(out["out"]["sources"], [])
        self.env["DATABASE"].customer_claims.assert_not_called()

    def test_single_customer_claim_selected(self):
        self.env["DATABASE"].customer_claims.return_value = [claim("CL-26-0000001")]
        out = self.graph["pick_claim"](self.state("How much will I receive?"))
        self.assertEqual(out["claim_no"], "CL-26-0000001")
        self.env["DATABASE"].customer_claims.assert_called_once_with("test-user")

    def test_multiple_customer_claims_clarify(self):
        self.env["DATABASE"].customer_claims.return_value = [claim("CL-26-0000001"), claim("CL-26-0000002")]
        out = self.graph["pick_claim"](self.state("What is my claim status?"))
        self.assertIn("Which one", out["out"]["answer"])
        self.assertNotIn("claim_no", out)

    def test_no_customer_claim_does_not_search_documents(self):
        out = self.graph["pick_claim"](self.state("How much will I receive?"))
        self.assertEqual(out["out"]["value"], "not_found")
        self.assertNotIn("claim_no", out)

    def test_plain_desk_staff_clarification(self):
        req = SimpleNamespace(question="Fine, who needs to approve it?",
            user=SimpleNamespace(id="staff", role="claims_executive"), conversation_id="test")
        out = self.env["route"](req)
        self.assertIn("claim number", out["answer"])
        self.assertEqual(out["sources"], [])
        self.env["DATABASE"].customer_claims.assert_not_called()

    def test_followup_intents(self):
        self.assertEqual(self.graph["claim_intent"]("Fine, who needs to approve it?"), "approver")
        self.assertEqual(self.graph["claim_intent"]("Why is there a deduction?"), "deductions")

    def test_deduction_uses_engine_evidence(self):
        self.env["ENGINE"] = SimpleNamespace(payable=Mock(return_value={
            "steps": ["verified calculation explanation"], "sources": ["governing policy"]}))
        out = self.env["h_deductions"](claim("CL-26-0000001"), None)
        self.assertEqual(out["answer"], "verified calculation explanation")
        self.assertEqual(out["sources"], ["governing policy"])
        self.env["ENGINE"].payable.assert_called_once_with("CL-26-0000001")

    def test_both_chat_pages_keep_machine_values_out_of_ui(self):
        for path in ("app/index.html", "app/static/index.html"):
            html = (ROOT / path).read_text()
            self.assertIn("j.answer", html)
            self.assertIn("j.sources", html)
            self.assertNotIn("j.value", html)


if __name__ == "__main__":
    unittest.main()
