"""Hybrid keyword retrieval over clause-level chunks, with metadata filters applied before ranking.

1. Filter: drop chunks the asker may not see (SIU for non-managers) and, for rule questions, chunks whose
   status says they carry no rule today (draft, archive, withdrawn, lapsed, superseded, another insurer's).
2. Rank: BM25 on the chunk text plus its file title and locator, after expanding the question with the
   desk's synonyms (RC book -> registration certificate, flatbed -> towing, Nil Dep -> Nil Depreciation ...).
3. Boost: the governing documents (wording, add-on wording, manual, SOP, circulars in force) over
   summaries (FAQ, brochure, bulletins), as Manual section 2 ranks them.
4. Follow references: a chunk that points elsewhere ("see Annexure C", "section 7.3", "SOP section 4",
   a footnote dagger) pulls the chunk it names into the results, so an endorsement or a later circular is seen.
5. One wording version per clause: v3, v4 and v5 are all in force for the policies they govern, so the same
   clause used to fill three of the top slots. A search keeps the version that governs the question: the one
   named (a file or "v3"), the one in force on a policy start date the question gives, else today's (clause A2).
6. Customer material (FAQ, brochure, call transcripts, approval emails) states no rule and is often out of date:
   it is left out of rule searches and offered through search_excluded, so the answer can say why it differs.
7. Meaning: bge-small vectors fused with the keyword ranking by reciprocal rank, when fastembed can load the
   model (Dense); the filters above apply to both rankings.
Words are stemmed (recorded / recordings, kept / keep) when snowballstemmer is installed.
"""
import datetime as dt
import hashlib
import math
import os
import tempfile
import re

from rank_bm25 import BM25Okapi

try:
    import snowballstemmer
    _STEM = snowballstemmer.stemmer("english")
except ImportError:  # still works without it, as plain keyword search
    _STEM = None

TODAY = dt.date(2026, 12, 18)

SYNONYMS = {
    r"\brc\b|rc book|registration book": "registration certificate digilocker certified copy",
    r"flatbed|hauled|tow(ed|ing)?\b|could not be driven|breakdown van": "towing tow truck flatbed metro city limit",
    r"nil dep|zero dep|\bzd\b": "nil depreciation add-on",
    r"\breport\b|\binform\b|\btell\b.*\bloss": "intimate intimation",
    r"katega|kitna|kaatega|kat jayega": "depreciation rate deducted",
    r"tyre|tire": "tyres tubes batteries",
    r"no claim bonus|\bncb\b|slab": "no claim bonus ncb g2",
    r"photo(graph)?s?\b|without a physical survey": "photo assessment photographs physical survey estimate limit circular",
    r"cashless": "network garage cashless suspended bulletin",
    r"how often|update a customer|keep .* informed": "update the customer every hours open claim turnaround",
    r"electric|\bev\b": "electric vehicle battery",
    r"hospital": "hospitalisation",
    r"complain|grievance": "grievance complaint resolve days",
    r"spoiler": "fibreglass spoiler",
    r"depreciat": "depreciation schedule a parts replaced rate",
    r"plastic|bumper": "rubber nylon plastic parts",
    r"engine protect|water damage to the engine|hydrostatic": "engine protect EP water entering engine",
    r"consumable": "consumables add-on c4a",
}

AUTHORITY = {"wording": 3.0, "addon_wording": 3.0, "manual": 2.0, "sop": 2.0, "circular": 2.0,
             "rate_tables": 1.6, "rate_addendum": 1.8, "surveyor_guidelines": 1.8, "grievance_policy": 2.0,
             "labour_rate_card": 1.6, "garage_register": 1.0, "bulletin": 1.0, "regional_memo": 1.2,
             "faq": 0.5, "brochure": 0.4, "call_transcripts": 0.5, "approval_emails": 0.3, "it_export": 0.1,
             "notice": 0.1}
CUSTOMER_HIDDEN = {"call_transcripts", "call_recording", "approval_emails", "authorisation_letter", "field_note",
                   "customer_chat", "fax", "siu", "audit_report", "it_export", "notice"}
NO_RULE = {"draft", "archive", "withdrawn", "lapsed", "superseded", "not_lanesure", "proposed", "unreadable",
           "unverified_scan"}
CUSTOMER_MATERIAL = {"faq", "brochure", "call_transcripts", "approval_emails"}
DATE_RE = r"(\d{1,2} [A-Z][a-z]+ \d{4}|\d{4}-\d{2}-\d{2})"


def tok(s):
    words = re.findall(r"[a-z0-9]+", s.lower())
    return _STEM.stemWords(words) if _STEM else words


def _date(s):
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})$", s or "")
    if m:
        return dt.date(int(m[1]), int(m[2]), int(m[3]))
    m = re.match(r"(\d{1,2}) ([A-Za-z]+) (\d{4})$", s or "")
    months = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
              "november", "december"]
    if m and m[2].lower() in months:
        return dt.date(int(m[3]), months.index(m[2].lower()) + 1, int(m[1]))
    return None


def expand(q):
    extra = [v for k, v in SYNONYMS.items() if re.search(k, q, re.I)]
    return q + " " + " ".join(extra)


EMBED_MODEL = os.environ.get("EMBED_MODEL", "BAAI/bge-small-en-v1.5")
CACHE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cache")


# fastembed downloads its models on first use; on a read-only server disk only the temp folder is writable
MODEL_DIR = os.environ.get("FASTEMBED_CACHE_PATH") or os.path.join(tempfile.gettempdir(), "fastembed_cache")


class Rerank:
    """A small cross-encoder that rereads the question with each of the top hits and reorders them.
    RERANK=0 turns it off; if the model cannot load, search runs without it."""
    MODEL = os.environ.get("RERANK_MODEL", "Xenova/ms-marco-MiniLM-L-6-v2")

    def __init__(self):
        self.ok = False
        if os.environ.get("RERANK", "1") == "0":
            return
        try:
            from fastembed.rerank.cross_encoder import TextCrossEncoder
            self.model = TextCrossEncoder(self.MODEL, cache_dir=MODEL_DIR)
            self.ok = True
        except Exception as e:
            print("Rerank off:", type(e).__name__, str(e)[:120])

    def order(self, question, texts):
        return list(self.model.rerank(question, texts))


class Dense:
    """Meaning-based search: bge-small vectors (fastembed, ONNX, no GPU), cached on disk by a hash of the chunks.
    Optional: if fastembed or the model can't load, search falls back to BM25 alone."""

    def __init__(self, texts):
        self.ok = False
        if os.environ.get("DENSE", "1") == "0":
            return
        try:
            import numpy as np
            from fastembed import TextEmbedding
            self.np = np
            self.model = TextEmbedding(EMBED_MODEL, cache_dir=MODEL_DIR)
            key = hashlib.sha256((EMBED_MODEL + "\n".join(texts)).encode()).hexdigest()[:16]
            path = os.path.join(CACHE, f"vectors_{key}.npy")
            if os.path.exists(path):
                self.vecs = np.load(path)
            else:
                self.vecs = np.array(list(self.model.embed(texts, batch_size=64)), dtype="float32")
                try:
                    os.makedirs(CACHE, exist_ok=True)
                    np.save(path, self.vecs)
                except OSError:  # read-only disk (serverless): keep the vectors in memory only
                    pass
            self.vecs /= np.linalg.norm(self.vecs, axis=1, keepdims=True) + 1e-9
            self.ok = True
        except Exception as e:
            print("Dense search off:", type(e).__name__, str(e)[:120])

    def scores(self, question):
        v = self.np.array(list(self.model.query_embed([question]))[0], dtype="float32")
        v /= self.np.linalg.norm(v) + 1e-9
        return self.vecs @ v


class Index:
    def __init__(self, chunks):
        self.chunks = chunks
        self.docs = [tok(f"{c['file']} {c['locator']} {c['meta'].get('subject') or ''} {c['text']}") for c in chunks]
        self.bm25 = BM25Okapi(self.docs)
        self.dense = Dense([f"{c['locator']}: {c['text'][:1500]}" for c in chunks])
        self.rerank = Rerank()
        wf = {}
        for c in chunks:
            m = c["meta"]
            if m.get("doc_type") == "wording" and m.get("status") == "in_force" and m.get("effective_from"):
                wf[c["file"]] = {"file": c["file"], "version": m.get("version"), "from": _date(m["effective_from"]),
                                 "to": _date(m.get("effective_to") or "")}
        self.wordings = sorted(wf.values(), key=lambda w: w["from"])
        self.wording_locs = {(c["file"], c["locator"]) for c in chunks if c["file"] in wf}

    def wording_on(self, day):
        best = None
        for w in self.wordings:
            if w["from"] <= day:
                best = w
        return best["file"] if best else None

    def preferred_wording(self, question, extra_terms="", wording_file=None):
        """The wording whose clauses a search keeps: given by the caller, named in the question, in force on a
        policy start date in the question, else the one for a policy starting today."""
        if wording_file:
            return wording_file
        for w in self.wordings:
            if w["file"] in extra_terms or w["file"] in question:
                return w["file"]
        m = re.search(r"\b(?:wording\s+)?(?:v|version\s*)(\d)\b", question, re.I)
        if m:
            for w in self.wordings:
                if w["version"] == f"v{m.group(1)}":
                    return w["file"]
        m = re.search(r"(?:start|began|begin|commenc|taken out|bought|renew|incept)\w*\D{0,30}?" + DATE_RE, question, re.I)
        if m and _date(m.group(1)):
            return self.wording_on(_date(m.group(1)))
        return self.wording_on(TODAY)

    def allowed(self, c, role):
        if role not in ("customer", "claims_executive", "claims_manager"):   # unknown roles see nothing
            return False
        if (c["meta"].get("restricted") or c["meta"].get("doc_type") == "siu") and role != "claims_manager":
            return False
        if c["meta"].get("doc_type") in ("it_export",):
            return False
        # Customers search only rule documents. Anything about a particular person or claim (calls, emails,
        # letters, field notes, chats, faxes, SIU, internal notices) stays with staff; a customer's own claim
        # file reaches them only through the claim-level checks in the app.
        if role == "customer" and (c["meta"].get("doc_type") in CUSTOMER_HIDDEN or c["meta"].get("claim_nos")):
            return False
        return True

    def search(self, question, role, k=8, rules_only=True, extra_terms="", wording_file=None):
        q = tok(expand(question) + " " + extra_terms)
        scores = self.bm25.get_scores(q)
        keep = self.preferred_wording(question, extra_terms, wording_file) if rules_only else None

        def candidate(c):
            if not self.allowed(c, role):
                return False
            if rules_only and (c["meta"].get("status") in NO_RULE or c["meta"].get("doc_type") in CUSTOMER_MATERIAL):
                return False
            # another version of a clause the governing wording also has: the same words, not a second source
            if keep and c["file"] != keep and (c["file"], c["locator"]) in self.wording_locs \
                    and (keep, c["locator"]) in self.wording_locs:
                return False
            return True
        ok = [i for i, c in enumerate(self.chunks) if candidate(c)]
        boost = {i: 1 + math.log(AUTHORITY.get(self.chunks[i]["meta"].get("doc_type"), 0.8) + 1) for i in ok}
        ranked = sorted(((scores[i] * boost[i], i) for i in ok if scores[i] > 0), reverse=True)
        if self.dense.ok:
            # hybrid: reciprocal rank fusion of keyword and meaning rankings (k=60); keywords weigh a little more,
            # because questions often name a clause, a circular or a section number
            d = self.dense.scores(expand(question) + " " + extra_terms)
            dense_rank = sorted(((d[i] * boost[i], i) for i in ok), reverse=True)[:50]
            fused = {}
            for w, lst in ((1.0, ranked[:50]), (float(os.environ.get("DENSE_W", "0.5")), dense_rank)):
                for r, (_, i) in enumerate(lst):
                    fused[i] = fused.get(i, 0) + w / (60 + r)
            ranked = sorted(((v, i) for i, v in fused.items()), reverse=True)
        n = int(os.environ.get("RERANK_N", "5"))
        if self.rerank.ok and len(ranked) > 1:
            # rerank the top n (5: the set the answer sees is unchanged, only its order) by reading the question with each passage, then fuse with the search order so
            # the authority boost and exact clause-number matches still count (reciprocal rank fusion, k=60)
            head = [i for _, i in ranked[:n]]
            rs = self.rerank.order(question, [f"{self.chunks[i]['locator']}: {self.chunks[i]['text'][:1000]}" for i in head])
            by = sorted(range(len(head)), key=lambda j: -rs[j])
            w = float(os.environ.get("RERANK_W", "2.0"))
            fused = {i: 1 / (60 + r) for r, i in enumerate(head)}
            for r, j in enumerate(by):
                fused[head[j]] += w / (60 + r)
            ranked = sorted(((v, i) for i, v in fused.items()), reverse=True) + ranked[n:]
        top = [self.chunks[i] for _, i in ranked[:k]]
        return self.follow_refs(self.follow_refs(top, role), role)

    def search_excluded(self, question, role, k=4):
        """The best matches among documents that carry no rule (drafts, other insurers, withdrawn) and customer
        material (FAQ, brochure), so the answer can say why such a document does not count."""
        q = tok(expand(question))
        scores = self.bm25.get_scores(q)
        ranked = sorted(((s, i) for i, s in enumerate(scores)
                         if s > 0 and (self.chunks[i]["meta"].get("status") in NO_RULE
                                       or self.chunks[i]["meta"].get("doc_type") in ("faq", "brochure"))
                         and self.allowed(self.chunks[i], role)),
                        reverse=True)
        return [self.chunks[i] for _, i in ranked[:k]]

    def follow_refs(self, top, role):
        seen = {(c["file"], c["locator"]) for c in top}
        out = list(top)
        for c in top:
            t = c["text"]
            wanted = []
            if c["meta"].get("doc_type") == "manual":
                for m in re.finditer(r"(?<!SOP )[Ss]ection (\d{1,2}\.\d{1,2})", t):
                    wanted.append((c["file"], f"section {m.group(1)}"))
                for m in re.finditer(r"\((\d{1,2}\.\d{1,2})\)|\bunder (\d{1,2}\.\d{1,2})|definition (\d{1,2}\.\d{1,2})", t):
                    n = next(g for g in m.groups() if g)
                    wanted.append((c["file"], f"section {n}"))
                if "Annexure C" in t or "endorsement" in t.lower():
                    sec = re.match(r"section (\d+\.\d+)", c["locator"])
                    for o in self.chunks:
                        if o["file"] == c["file"] and o["locator"].startswith("Annexure C, endorsement") and sec \
                                and re.search(r"\b" + re.escape(sec.group(1)) + r"\b", o["text"]):
                            wanted.append((o["file"], o["locator"]))
            if re.search(r"SOP section (\d+)", t):
                for m in re.finditer(r"SOP section (\d+)", t):
                    for o in self.chunks:
                        if o["meta"].get("doc_type") == "sop" and o["meta"].get("status") == "in_force" \
                                and o["locator"] == f"section {m.group(1)}":
                            wanted.append((o["file"], o["locator"]))
            if re.search(r"Grievance Redressal Policy", t) and c["meta"].get("doc_type") != "grievance_policy":
                for o in self.chunks:  # a short policy: its timelines are spread over a few clauses
                    if o["meta"].get("doc_type") == "grievance_policy" and o["meta"].get("status") == "in_force":
                        wanted.append((o["file"], o["locator"]))
            for m in re.finditer(r"circular LS/CL/(\d{4})/(\d+)", t, re.I):
                no = f"{m.group(1)}/{m.group(2)}"
                for o in self.chunks:
                    if o["meta"].get("circular_no") == no:
                        wanted.append((o["file"], o["locator"]))
            for f, loc in wanted:
                if (f, loc) in seen:
                    continue
                for o in self.chunks:
                    if o["file"] == f and o["locator"] == loc and self.allowed(o, role):
                        out.append(o)
                        seen.add((f, loc))
        return out[:16]

    def claim_file(self, claim_no, role, user_id=None):
        """Every document on the claim file: letters, field notes, chats, faxes, recordings, SIU cases, emails."""
        if role == "customer":
            from desk import DATABASE
            owner = DATABASE.owner_of_claim(claim_no)
            if not owner or owner["customer_id"] != user_id:
                return []
        out = []
        for c in self.chunks:
            if claim_no in c["meta"].get("claim_nos", []) or claim_no in c["file"]:
                if c["meta"].get("doc_type") in ("call_transcripts", "it_export"):
                    continue
                if role != "claims_manager" and (c["meta"].get("restricted") or c["meta"].get("doc_type") == "siu"):
                    continue
                if role not in {"claims_manager", "claims_executive", "customer"}:
                    continue
                out.append(c)
        return out
