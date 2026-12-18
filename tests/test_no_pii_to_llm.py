"""No customer personal data reaches an AI model.

Every text prompt goes through llm.complete; this test records what would be sent to the provider (llm._call is
replaced by a recorder, so nothing goes out) for all scenario questions plus questions that carry personal data,
and checks that no customer's name, phone number, email address or full Aadhaar or PAN number is in any of them.

    python -m pytest -q tests/test_no_pii_to_llm.py
"""
import json
import os
import sys
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "app"))
os.environ.setdefault("MEDIA_RETRIES", "0")
os.environ["ASK_LOG_FILE"] = ""

import llm  # noqa: E402

SENT = []


def recorder(chain, messages, max_tokens, json_mode, deadline):
    SENT.append("\n".join(m["content"] for m in messages))
    return json.dumps({"answer": "ok", "value": None, "sources": [1]}), "recorder"


llm._call = recorder
llm.cached = lambda key, fn, name="answers.json": fn()  # always build the prompt, never answer from cache

import desk  # noqa: E402
import graph  # noqa: E402


class NoPersonalDataToModels(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        rows = desk.DATABASE.q("select full_name, phone, email from customers")
        cls.names = [r["full_name"] for r in rows if r["full_name"]]
        cls.phones = {"".join(ch for ch in str(r["phone"]) if ch.isdigit())[-10:] for r in rows if r["phone"]}
        cls.emails = {str(r["email"]).lower() for r in rows if r["email"]}
        c = rows[0]
        qs = [json.loads(l) for l in open(os.path.join(ROOT, "scenarios", "questions.jsonl"), encoding="utf-8")]
        extra = [
            f"My name is {c['full_name']}, phone {c['phone']}, email {c['email']}. Aadhaar 2345 6789 0123, PAN ABCDE1234F. "
            "My car MH12AB1234 was hit; what does the policy cover?",
            f"How many claims does {c['full_name']} have?",
            f"Does the claim of {rows[1]['full_name']} ({rows[1]['phone']}) need a physical survey?",
        ]
        qs += [{"question": q, "user": {"id": u, "role": r}, "conversation_id": None}
               for q in extra for u, r in (("ST-031", "claims_manager"), ("ST-003", "claims_executive"), ("CU-10003", "customer"))]
        SENT.clear()
        for q in qs:
            for engine in (desk, graph):
                engine.ask(desk.Ask(question=q["question"], user=desk.User(**q["user"]), conversation_id=None))
        cls.sent = list(SENT)

    def test_prompts_were_sent(self):
        self.assertGreater(len(self.sent), 20)

    def test_no_personal_data_in_any_prompt(self):
        import re
        bad = []
        for p in self.sent:
            digits = re.sub(r"[\s-]", "", p)
            low = p.lower()
            for n in self.names:
                if len(n) > 3 and re.search(r"\b" + re.escape(n) + r"\b", p, re.I):
                    bad.append(("name", n))
            bad += [("phone", x) for x in self.phones if x and x in digits]
            bad += [("email", x) for x in self.emails if x and x in low]
            if re.search(r"(?<!\d)\d{4}\s?\d{4}\s?\d{4}(?!\d)", p):
                bad.append(("aadhaar", re.search(r"(?<!\d)\d{4}\s?\d{4}\s?\d{4}(?!\d)", p).group(0)))
            if re.search(r"\b[A-Z]{5}\d{4}[A-Z]\b", p):
                bad.append(("pan", "PAN"))
        self.assertEqual(sorted(set(bad)), [], "personal data reached a model prompt")


if __name__ == "__main__":
    unittest.main()
