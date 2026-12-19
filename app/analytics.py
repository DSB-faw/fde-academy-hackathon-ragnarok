
"""Run the team's analytics queries (app/analytics.sql) for the dashboard, read-only.

Each query in the file starts with a header comment like "-- A1. Headline numbers".
Lines of comment right under the header become the query's note.
D0 is run as a TEMP view on each connection, so the database itself is never changed.

Who sees what:
  claims_executive: section A (KPIs), with fraud columns removed.
  claims_manager:   sections A to D (KPIs, rule checks, fraud and grievances, amount rules).
  customer:         nothing.
"""
import os, re, functools
import db

HERE = os.path.dirname(os.path.abspath(__file__))
SQL_FILE = os.path.join(HERE, "analytics.sql")
SECTIONS = {
    "A": "Claims KPIs",
    "B": "Rule checks",
    "C": "Fraud and grievances",
    "D": "Amount rules",
}
ROLE_SECTIONS = {"claims_executive": {"A"}, "claims_manager": {"A", "B", "C", "D"}}
ROW_LIMIT = 200
HEADER = re.compile(r"^--\s+([A-D]\d+[a-z]?)\.\s+(.*)$")


@functools.lru_cache(maxsize=1)
def queries():
    """Return [(id, title, note, sql)] in file order. D0 comes back as the view setup."""
    out, cur = [], None
    for line in open(SQL_FILE, encoding="utf-8"):
        line = line.rstrip("\n")
        m = HEADER.match(line)
        if m:
            if cur:
                out.append(cur)
            cur = {"id": m.group(1), "title": m.group(2).strip(), "note": [], "sql": []}
            continue
        if cur is None:
            continue
        s = line.strip()
        if s.startswith("--"):
            if s.startswith("-- ====") or s.startswith("-- SECTION"):
                out.append(cur); cur = None
            elif not cur["sql"]:
                cur["note"].append(s.lstrip("-").strip())
            continue
        cur["sql"].append(line)
    if cur:
        out.append(cur)
    result = []
    for q in out:
        sql = "\n".join(q["sql"]).strip().rstrip(";").strip()
        if sql:
            result.append((q["id"], q["title"], " ".join(n for n in q["note"] if n), sql))
    return result


def _view_sql():
    for qid, _, _, sql in queries():
        if qid == "D0":
            return sql
    return None


def run(data_dir, role):
    allowed = ROLE_SECTIONS.get(role)
    if not allowed:
        raise PermissionError("The dashboard is for claims staff only.")
    con = db.connect_live(data_dir)  # claims shows staff decisions; the database itself stays read-only
    try:
        view = _view_sql()
        if "D" in allowed and view:
            con.execute(view)  # CREATE TEMP VIEW: lives only in this connection
        sections = {k: {"key": k, "title": SECTIONS[k], "queries": []} for k in SECTIONS if k in allowed}
        for qid, title, note, sql in queries():
            sec = qid[0]
            if qid == "D0" or sec not in allowed:
                continue
            item = {"id": qid, "title": title, "note": note}
            try:
                cur = con.execute(sql)
                cols = [d[0] for d in cur.description]
                rows = cur.fetchall()
                keep = [i for i, c in enumerate(cols)
                        if role == "claims_manager" or ("fraud" not in c.lower() and "flag" not in c.lower())]
                item["columns"] = [cols[i] for i in keep]
                item["total"] = len(rows)
                item["rows"] = [[r[i] for i in keep] for r in rows[:ROW_LIMIT]]
                item["check"] = sec in ("B", "D") and qid not in ("B3", "B14", "D1b", "D2", "D9")
            except Exception as e:  # one broken query should not take the page down
                item["error"] = str(e)
            sections[sec]["queries"].append(item)
        return {"role": role, "sections": [sections[k] for k in SECTIONS if k in sections]}
    finally:
        con.close()


if __name__ == "__main__":
    import sys, json
    data = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "..", "data")
    for role in ("claims_executive", "claims_manager"):
        r = run(data, role)
        print("==", role)
        for s in r["sections"]:
            for q in s["queries"]:
                print(f"  {q['id']:4} {q.get('error') or str(q['total'])+' rows'}  cols={len(q.get('columns',[]))}")
