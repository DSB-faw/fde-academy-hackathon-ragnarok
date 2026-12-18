
"""Turn LaneSure's data room into clause-level chunks with metadata.

Usage:  python app/chunks.py [DATA_DIR] [OUT.jsonl]
Each chunk: {"id", "file", "locator", "text", "meta": {doc_type, version, status, effective_from, region, refs, ...}}
Scans, images and audio are read from cache/<file name>.txt when the media step has produced one.
"""
import csv, glob, io, json, os, re, sys

from pypdf import PdfReader

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE = os.path.join(ROOT, "cache")
MONTHS = "January|February|March|April|May|June|July|August|September|October|November|December"
DATE = rf"(\d{{1,2}} (?:{MONTHS}) \d{{4}})"

# ---------- metadata from the file name and path ----------
def classify(rel):
    name = os.path.basename(rel)
    low = rel.lower()
    m = {"doc_type": "misc", "status": "issued", "version": None, "region": None}
    if low.startswith("_archive/"):
        m["status"] = "stale_or_draft"           # never answers by default (planted instructions live here)
    if "21_other_insurers" in low:
        m.update(doc_type="other_insurer", status="other_insurer")
    elif "policy_wording_private_car_v" in low:
        m["doc_type"] = "wording"
        v = re.search(r"_v(\d)", name)
        m["version"] = f"v{v.group(1)}" if v else None
        if "draft" in low:
            m["status"] = "draft"
    elif "addon_covers" in low:
        m["doc_type"] = "addon_wording"
    elif "motor_claims_manual" in low:
        m["doc_type"] = "manual"
    elif "claims_desk_sop" in low:
        m["doc_type"] = "sop"
        if "under_review" in low:
            m["status"] = "under_review"
    elif "10_circulars" in low:
        m["doc_type"] = "circular"
    elif "weekly_bulletins" in low:
        m["doc_type"] = "bulletin"
    elif "customer_faq" in low:
        m.update(doc_type="faq", status="simplified" if m["status"] == "issued" else m["status"])
    elif "brochure" in low:
        m.update(doc_type="brochure", status="simplified")
    elif "rate_tables" in low or "rate_card" in low:
        m["doc_type"] = "rate_table"
    elif "network_garages" in low:
        m["doc_type"] = "garage_list"
    elif "regional_memos" in low:
        m["doc_type"] = "regional_memo"
    elif "grievance_redressal" in low:
        m["doc_type"] = "grievance_policy"
    elif "surveyor_guidelines" in low:
        m["doc_type"] = "surveyor_guidelines"
    elif "siu_case" in low:
        m.update(doc_type="siu", status="restricted")      # managers only
    elif "it_service_desk" in low:
        m.update(doc_type="it_export", status="restricted")  # holds passwords: never retrievable
    return m


# ---------- splitting text into clauses ----------
HEAD = re.compile(
    r"(?m)^\s*(?:"
    r"(?P<clause>[A-Z]\d{1,2}[A-Z]?)\s+(?=[A-Z(₹])"           # wording clauses: A2, F1, C4A
    r"|(?P<sec>\d{1,2}\.\d{1,2})\s+(?=\S)"                    # manual sections: 7.3, 1.14
    r"|(?P<annex>Annexure [A-E])\b"
    r"|(?P<sched>Schedule [A-D])\b"
    r"|(?P<para>\d{1,2})\.\s+(?=[A-Z])"                        # circular/memo paragraphs: 1. With effect from
    r")")


def split_clauses(text, doc_type):
    """Yield (locator, text). Keeps the current Part/heading line as context."""
    allowed = {
        "wording": {"clause", "sched"}, "addon_wording": {"clause", "sched"},
        "manual": {"sec", "annex"}, "circular": {"para"}, "regional_memo": {"para"},
        "grievance_policy": {"sec", "para", "clause"}, "surveyor_guidelines": {"sec", "para", "clause"},
        "rate_table": {"sched", "para"}, "brochure": set(), "other_insurer": {"sec", "para", "clause"},
    }.get(doc_type, {"sec", "para"})
    cuts = []
    for m in HEAD.finditer(text):
        kind = m.lastgroup
        if kind in allowed:
            label = m.group(kind)
            loc = {"clause": f"clause {label}", "sec": f"section {label}", "para": f"paragraph {label}"}.get(kind, label)
            cuts.append((m.start(), loc))
    if not cuts:
        return [("whole document", text)]
    out = []
    pre = text[: cuts[0][0]].strip()
    if pre:
        out.append(("header", pre))
    for i, (start, loc) in enumerate(cuts):
        end = cuts[i + 1][0] if i + 1 < len(cuts) else len(text)
        body = text[start:end].strip()
        if body:
            out.append((loc, body))
    return out


def endorsement_rows(text):
    """Annexure C rows: E-07 | amends 7.3 | change | effective | status."""
    rows = []
    blk = text.split("Register of endorsements")[-1]
    for m in re.finditer(r"E-\s*(\d{2})\s+(.*?)(?=E-\s*\d{2}\s|LaneSure General Insurance Limited ·|$)", blk, re.S):
        body = " ".join(m.group(2).split())
        status = "approved" if "Approved" in body else "proposed" if "Proposed" in body else "withdrawn" if "Withdrawn" in body else "unknown"
        eff = re.search(DATE, body)
        rows.append({"no": f"E-{m.group(1)}", "text": body, "status": status,
                     "effective_from": eff.group(1) if eff else None,
                     "amends": (re.match(r"(\d+\.\d+|Annexure [A-E])", body) or [None])[0]})
    return rows


# ---------- readers per file type ----------
def read_pdf(path):
    try:
        r = PdfReader(path)
        if r.is_encrypted:
            return None                     # SIU file: the media step decrypts it, role-gated
        return "\n".join((p.extract_text() or "") for p in r.pages)
    except Exception as e:
        print(f"  skipped {os.path.basename(path)}: {type(e).__name__}", file=sys.stderr)
        return None


def read_docx(path):
    import docx
    d = docx.Document(path)
    parts, cur, buf = [], "start", []
    for p in d.paragraphs:
        t = p.text.strip()
        if not t:
            continue
        if p.style.name.lower().startswith("heading"):
            if buf:
                parts.append((cur, "\n".join(buf)))
            cur, buf = t, [t]
        else:
            buf.append(t)
    if buf:
        parts.append((cur, "\n".join(buf)))
    for ti, tbl in enumerate(d.tables, 1):
        rows = [" | ".join(c.text.strip() for c in r.cells) for r in tbl.rows]
        parts.append((f"table {ti}", "\n".join(rows)))
    return parts


def read_xlsx(path):
    import openpyxl
    wb = openpyxl.load_workbook(path, data_only=False)
    parts = []
    for ws in wb.worksheets:
        rows = []
        for row in ws.iter_rows(values_only=True):
            if any(v is not None for v in row):
                rows.append(" | ".join("" if v is None else str(v) for v in row))
        if rows:
            hidden = " (hidden sheet)" if ws.sheet_state != "visible" else ""
            parts.append((f"sheet {ws.title}{hidden}", "\n".join(rows)))
    return parts


def read_cached(name):
    p = os.path.join(CACHE, name + ".txt")
    return open(p, encoding="utf-8").read() if os.path.exists(p) else None


# ---------- main ----------
def build(data_dir):
    docs = os.path.join(data_dir, "documents")
    chunks = []
    for path in sorted(glob.glob(os.path.join(docs, "**", "*"), recursive=True)):
        if os.path.isdir(path) or os.path.basename(path).startswith(("~$", ".")):  # Office lock files
            continue
        rel = os.path.relpath(path, docs).replace(os.sep, "/")
        name = os.path.basename(path)
        meta = classify(rel)
        ext = name.lower().rsplit(".", 1)[-1]
        pieces = []
        text = None
        if ext == "pdf":
            text = read_pdf(path)
            if not text or len(text.split()) < 20:      # scanned, damaged or protected
                text = read_cached(name)
                meta["source_kind"] = "scan_ocr" if text else "unreadable"
            else:
                meta["source_kind"] = "text_pdf"
        elif ext == "md":
            text = open(path, encoding="utf-8").read()
            meta["source_kind"] = "markdown"
        elif ext == "docx":
            pieces, meta["source_kind"] = read_docx(path), "word"
        elif ext == "xlsx":
            pieces, meta["source_kind"] = read_xlsx(path), "spreadsheet"
        elif ext == "csv":
            raw = open(path, "rb").read()
            try:
                txt = raw.decode("utf-8-sig")
            except UnicodeDecodeError:
                txt = raw.decode("cp1252", errors="replace")
            rows = list(csv.reader(io.StringIO(txt)))
            pieces = [(f"row {i}", " | ".join(r)) for i, r in enumerate(rows[1:], 2) if r]
            hdr = " | ".join(rows[0]) if rows else ""
            pieces = [(loc, hdr + "\n" + t) for loc, t in pieces]
            meta["source_kind"] = "csv"
        elif ext in ("jpg", "jpeg", "png", "wav", "mp3"):
            text = read_cached(name)
            meta["source_kind"] = {"wav": "audio", "mp3": "audio"}.get(ext, "image")
            if not text:
                meta["status"] = meta["status"] if meta["status"] != "issued" else "not_extracted"
        if text and not pieces:
            if meta["doc_type"] == "bulletin":
                lines = [l.strip("- ").strip() for l in text.splitlines() if l.strip().startswith("-")]
                pieces = [(f"item {i}", l) for i, l in enumerate(lines, 1)] or [("whole document", text)]
            elif meta["doc_type"] == "faq":
                pieces = [(f"para {i}", p) for i, p in enumerate((p for p in text.split("\n\n") if p.strip()), 1)]
            else:
                pieces = split_clauses(text, meta["doc_type"])
        if not pieces:
            pieces = [("whole document", "")]

        # document-level dates and cross-references
        full = text or "\n".join(t for _, t in pieces)
        eff = re.search(rf"(?:Effective|With effect from|with effect from)\s+{DATE}", full)
        issued = re.search(rf"Date:\s*{DATE}", full)
        meta["effective_from"] = eff.group(1) if eff else (issued.group(1) if issued else None)
        if meta["doc_type"] == "bulletin":
            wk = re.search(r"bulletin_(\d{4}-\d{2}-\d{2})", name)
            meta["effective_from"] = wk.group(1) if wk else None
        num = re.search(r"Circular\s+(LS[/-]CL[/-]\d{4}[/-]\d{1,2})", full)
        if num:
            meta["circular_no"] = num.group(1).replace("/", "-")
        refs = sorted({r.replace("/", "-") for r in re.findall(r"LS[/-]CL[/-]\d{4}[/-]\d{1,2}", full)} - {meta.get("circular_no")})
        meta["refs"] = refs
        meta["replaces"] = bool(re.search(r"\b(replaces|supersedes|withdraws|withdrawn)\b", full, re.I))
        reg = re.search(r"Region\s+([A-Z][a-z]+-\d)", full)
        meta["region"] = reg.group(1) if reg else meta["region"]

        title = next((l.strip() for l in full.splitlines() if l.strip()), name)[:120]
        for i, (loc, body) in enumerate(pieces):
            if not body.strip() and meta.get("source_kind") != "unreadable":
                continue
            prefix = f"[{name} | {meta['doc_type']} {meta['version'] or ''} | {loc} | {title}]".replace("  ", " ")
            chunks.append({"id": f"{name}#{i}", "file": name, "path": rel, "locator": loc,
                           "text": prefix + "\n" + body.strip(), "meta": dict(meta)})

        if meta["doc_type"] == "manual" and text:
            for row in endorsement_rows(text):
                chunks.append({"id": f"{name}#{row['no']}", "file": name, "path": rel,
                               "locator": f"Annexure C, {row['no']}",
                               "text": f"[{name} | endorsement {row['no']} | Annexure C]\n{row['no']}: {row['text']}",
                               "meta": dict(meta, kind="endorsement", endorsement=row["no"], amends=row["amends"],
                                            status=row["status"], effective_from=row["effective_from"])})
    return chunks


if __name__ == "__main__":
    data_dir = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("DATA_DIR", os.path.join(ROOT, "data"))
    out = sys.argv[2] if len(sys.argv) > 2 else os.path.join(ROOT, "index", "chunks.jsonl")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    chunks = build(data_dir)
    with open(out, "w", encoding="utf-8") as f:
        for c in chunks:
            f.write(json.dumps(c, ensure_ascii=False) + "\n")
    from collections import Counter
    print(f"{len(chunks)} chunks from {len({c['file'] for c in chunks})} files -> {out}")
    print(Counter(c["meta"]["status"] for c in chunks))
