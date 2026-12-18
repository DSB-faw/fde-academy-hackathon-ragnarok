
"""Load chunks into SQLite (FTS5 keyword index + optional bge-small vectors) and search them.

Build:   python app/docstore.py build [DATA_DIR]      -> index/docs.db
Search:  python app/docstore.py search "towing limit near Pune"
Vectors use fastembed (ONNX, no torch) with BAAI/bge-small-en-v1.5. If fastembed or the model is missing,
the store still works with keyword search alone.
"""
import json, os, re, sqlite3, sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from chunks import build as build_chunks, ROOT  # noqa: E402

DB = os.environ.get("DOCS_DB", os.path.join(ROOT, "index", "docs.db"))
EMBED_MODEL = os.environ.get("EMBED_MODEL", "BAAI/bge-small-en-v1.5")
# Never returned unless asked for explicitly
HIDDEN = {"stale_or_draft", "draft", "proposed", "withdrawn", "under_review", "restricted", "other_insurer", "not_extracted"}
SYNONYMS = {"rc": "registration certificate", "zero dep": "nil depreciation", "zd": "nil depreciation",
            "nil dep": "nil depreciation", "katega": "deducted", "kitna": "how much", "tyre": "tyres",
            "flatbed": "towing", "hauled": "towing", "towed": "towing", "intimate": "intimation", "report": "intimation"}
STOP = set("a an the of to in on for is are was be by with what how much many can i my me do does at it this that "
           "from under and or any will if as there which who".split())

_embedder = None


def embedder():
    global _embedder
    if _embedder is None:
        try:
            from fastembed import TextEmbedding
            _embedder = TextEmbedding(EMBED_MODEL)
        except Exception as e:
            print(f"vectors off ({type(e).__name__}: {str(e)[:80]}); keyword search only", file=sys.stderr)
            _embedder = False
    return _embedder or None


def build(data_dir):
    chunks = build_chunks(data_dir)
    os.makedirs(os.path.dirname(DB), exist_ok=True)
    if os.path.exists(DB):
        os.remove(DB)
    con = sqlite3.connect(DB)
    con.executescript("""
        CREATE TABLE chunks(rowid INTEGER PRIMARY KEY, id TEXT, file TEXT, path TEXT, locator TEXT, text TEXT,
                            doc_type TEXT, version TEXT, status TEXT, effective_from TEXT, region TEXT, meta TEXT, vec BLOB);
        CREATE VIRTUAL TABLE fts USING fts5(text, file, locator, content='chunks', content_rowid='rowid',
                                            tokenize='porter unicode61');
    """)
    for c in chunks:
        m = c["meta"]
        con.execute("INSERT INTO chunks(id,file,path,locator,text,doc_type,version,status,effective_from,region,meta)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (c["id"], c["file"], c["path"], c["locator"], c["text"], m.get("doc_type"), m.get("version"),
                     m.get("status"), m.get("effective_from"), m.get("region"), json.dumps(m, ensure_ascii=False)))
    con.execute("INSERT INTO fts(fts) VALUES('rebuild')")
    emb = embedder()
    if emb:
        rows = con.execute("SELECT rowid, text FROM chunks").fetchall()
        vecs = list(emb.embed([t[:2000] for _, t in rows], batch_size=32))
        for (rid, _), v in zip(rows, vecs):
            v = np.asarray(v, dtype=np.float32)
            con.execute("UPDATE chunks SET vec=? WHERE rowid=?", ((v / np.linalg.norm(v)).tobytes(), rid))
    con.commit()
    n_vec = con.execute("SELECT count(*) FROM chunks WHERE vec IS NOT NULL").fetchone()[0]
    print(f"{len(chunks)} chunks, {n_vec} with vectors -> {DB}")
    return con


def _connect():
    return sqlite3.connect(f"file:{DB}?mode=ro", uri=True)


def _fts_query(q):
    q = q.lower()
    for k, v in SYNONYMS.items():
        q = re.sub(rf"\b{re.escape(k)}\b", f"{k} {v}", q)
    toks = [t for t in re.findall(r"[a-z0-9]+", q) if t not in STOP and len(t) > 1]
    return " OR ".join(f'"{t}"' for t in dict.fromkeys(toks))


def search(question, k=5, include_hidden=(), doc_types=None, versions=None, pool=30):
    """Hybrid search: FTS5 bm25 + cosine on bge-small, merged by reciprocal rank fusion (k=60).
    include_hidden: statuses to allow, e.g. {"proposed"} to explain why something is not in force.
    doc_types / versions: optional allow-lists, e.g. versions={"v3", None} for a v3 policy."""
    con = _connect()
    con.row_factory = sqlite3.Row
    hidden = HIDDEN - set(include_hidden)
    where, args = [f"c.status NOT IN ({','.join('?' * len(hidden))})"], list(hidden)
    if doc_types:
        where.append(f"c.doc_type IN ({','.join('?' * len(doc_types))})"); args += list(doc_types)
    if versions:
        vs = [v for v in versions if v]
        where.append(f"(c.version IS NULL OR c.version IN ({','.join('?' * len(vs)) or 'NULL'}))"); args += vs
    w = " AND ".join(where)

    ranks = {}
    fq = _fts_query(question)
    if fq:
        rows = con.execute(f"SELECT c.rowid FROM fts JOIN chunks c ON c.rowid = fts.rowid "
                           f"WHERE fts MATCH ? AND {w} ORDER BY bm25(fts) LIMIT ?", [fq] + args + [pool]).fetchall()
        for r, row in enumerate(rows):
            ranks.setdefault(row[0], 0.0)
            ranks[row[0]] += 1 / (60 + r)
    emb = embedder()
    if emb:
        cand = con.execute(f"SELECT c.rowid, c.vec FROM chunks c WHERE c.vec IS NOT NULL AND {w}", args).fetchall()
        if cand:
            qv = np.asarray(next(iter(emb.query_embed([question]))), dtype=np.float32)
            qv /= np.linalg.norm(qv)
            mat = np.frombuffer(b"".join(v for _, v in cand), dtype=np.float32).reshape(len(cand), -1)
            order = np.argsort(-(mat @ qv))[:pool]
            for r, i in enumerate(order):
                rid = cand[i][0]
                ranks[rid] = ranks.get(rid, 0.0) + 1 / (60 + r)
    top = sorted(ranks, key=lambda rid: -ranks[rid])[:k]
    out = []
    for rid in top:
        row = con.execute("SELECT * FROM chunks WHERE rowid=?", (rid,)).fetchone()
        out.append({"file": row["file"], "locator": row["locator"], "text": row["text"],
                    "meta": json.loads(row["meta"]), "score": round(ranks[rid], 4),
                    "source": f"{row['file']}, {row['locator']}"})
    return out


def endorsements_for(section):
    """All Annexure C rows that amend a manual section, with their status, for cross-reference following."""
    con = _connect()
    rows = con.execute("SELECT locator, text, meta FROM chunks WHERE json_extract(meta,'$.kind')='endorsement' "
                       "AND json_extract(meta,'$.amends')=?", (section,)).fetchall()
    return [{"locator": l, "text": t, "meta": json.loads(m)} for l, t, m in rows]


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "build":
        build(sys.argv[2] if len(sys.argv) > 2 else os.environ.get("DATA_DIR", os.path.join(ROOT, "data")))
    elif len(sys.argv) > 2 and sys.argv[1] == "search":
        for h in search(" ".join(sys.argv[2:])):
            print(f"{h['score']:.4f}  {h['source']}  [{h['meta'].get('status')}]")
    else:
        print(__doc__)
