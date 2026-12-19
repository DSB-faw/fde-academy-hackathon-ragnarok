

"""Read-only access to LaneSure's claims database, with role checks.

The database is opened read-only (SQLite URI mode=ro), so nothing here can change it.
Roles: claims_manager sees everything; claims_executive sees no fraud or SIU detail;
customer gets no dashboard (customers see only their own claims, through /ask).
"""
import os, sqlite3

STAFF_ROLES = {"claims_executive", "claims_manager"}


def db_path(data_dir):
    folder = os.path.join(data_dir, "database")
    for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
        if name.endswith(".db"):
            return os.path.join(folder, name)
    raise FileNotFoundError(f"no .db file in {folder}")


def connect(data_dir):
    con = sqlite3.connect(f"file:{db_path(data_dir)}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


DECISION_STATUS = {"approve": "approved", "reject": "rejected", "send_back": "sent back", "resubmit": "resubmitted"}


def decisions_path():
    """Staff decisions live in their own SQLite file (see decisions.py), never in the claims database.

    Works the same on any host: DECISIONS_DB if set (on Cloud Run, point it at a mounted volume to keep decisions
    across restarts), else app/decisions.db, else the system temp folder when the app's folder is read-only
    (a serverless deploy), where decisions last only as long as that instance."""
    path = os.environ.get("DECISIONS_DB") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "decisions.db")
    folder = os.path.dirname(os.path.abspath(path))
    if os.path.exists(path) and os.access(path, os.W_OK) or not os.path.exists(path) and os.access(folder, os.W_OK):
        return path
    import tempfile
    return os.path.join(tempfile.gettempdir(), "lanesure_decisions.db")


def latest_decisions():
    """{claim_no: (action, at)} for each claim's latest staff decision; empty if there are none yet."""
    path = decisions_path()
    if not os.path.exists(path):
        return {}
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        rows = con.execute("select d.claim_no, d.action, d.at from decisions d join (select claim_no, max(id) id "
                           "from decisions group by claim_no) m on m.id = d.id").fetchall()
    except sqlite3.OperationalError:
        rows = []
    finally:
        con.close()
    return {r[0]: (r[1], r[2]) for r in rows}


def connect_live(data_dir):
    """A read-only connection where `claims` shows each claim's latest staff decision as its status.

    The claims database is still opened read-only: the overlay is a TEMP table and a TEMP view named claims, which
    SQLite looks up before main.claims and which last only as long as this connection. Every query that reads
    `claims` (dashboard, analytics) then sees approved, rejected, sent back or resubmitted claims as they are now."""
    con = connect(data_dir)
    latest = latest_decisions()
    if latest:
        con.execute("create temp table staff_decision (claim_no text primary key, status text, at text)")
        con.executemany("insert into temp.staff_decision values (?,?,?)",
                        [(k, DECISION_STATUS.get(a, a), (at or "")[:10]) for k, (a, at) in latest.items()])
        cols = [r[1] for r in con.execute("pragma main.table_info(claims)")]
        sel = ", ".join("coalesce(d.status, c.status) as status" if col == "status" else
                        "coalesce(d.at, c.last_updated) as last_updated" if col == "last_updated" else f"c.{col}"
                        for col in cols)
        con.execute(f"create temp view claims as select {sel} from main.claims c "
                    "left join temp.staff_decision d on d.claim_no = c.claim_no")
    return con


def _rows(con, sql, args=()):
    return [dict(r) for r in con.execute(sql, args)]


def dashboard(data_dir, role):
    if role not in STAFF_ROLES:
        raise PermissionError("The dashboard is for claims staff only.")
    con = connect_live(data_dir)
    try:
        totals = dict(con.execute("""
            select count(*) as claims,
                   sum(status not in ('settled','rejected')) as open_claims,
                   coalesce(sum(estimate_amount),0) as estimated,
                   coalesce(sum(case when status='settled' then payable_amount end),0) as paid,
                   coalesce(round(avg(julianday(intimation_date)-julianday(loss_date)),1),0) as avg_days_to_report
            from claims""").fetchone())
        out = {
            "role": role,
            "as_of": con.execute("select max(last_updated) from main.claims").fetchone()[0],
            "decisions": len(latest_decisions()),
            "totals": totals,
            "by_status": _rows(con, "select status, count(*) n from claims group by status order by n desc"),
            "by_city": _rows(con, "select loss_city city, count(*) n from claims group by loss_city order by n desc limit 8"),
            "by_mode": _rows(con, "select mode, count(*) n from claims group by mode order by n desc"),
            "by_month": _rows(con, """select substr(loss_date,1,7) month, count(*) n,
                                      coalesce(sum(case when status='settled' then payable_amount end),0) paid
                                      from claims group by month order by month"""),
            "top_garages": _rows(con, """select g.name garage, g.city, count(*) n
                                         from claims c join garages g on g.garage_id=c.garage_id
                                         group by g.garage_id order by n desc limit 6"""),
            "open_queue": _rows(con, """select claim_no, status, loss_city city, mode, estimate_amount estimate, last_updated
                                        from claims where status not in ('settled','rejected')
                                        order by last_updated desc limit 12"""),
            "grievances": _rows(con, "select status, count(*) n from grievances group by status order by n desc"),
        }
        if role == "claims_manager":
            out["fraud"] = {
                "flagged": con.execute("select count(*) from claims where fraud_flag=1").fetchone()[0],
                "claims": _rows(con, """select claim_no, status, loss_city city, estimate_amount estimate, last_updated
                                        from claims where fraud_flag=1 order by last_updated desc limit 10"""),
            }
        return out
    finally:
        con.close()


# --- Sign-in by persona (demo: pick a person, no password) --------------------------------
PERSONAS = ("claims_executive", "claims_manager", "customer")


def people(data_dir, role, limit=40):
    """People a demo user can sign in as. Customers: those with at least one claim."""
    if role not in PERSONAS:
        return []
    con = connect(data_dir)
    try:
        if role == "customer":
            return _rows(con, """select distinct cu.customer_id id, cu.full_name name, cu.city
                                 from customers cu join policies p on p.customer_id=cu.customer_id
                                 join claims c on c.policy_no=p.policy_no
                                 order by cu.customer_id limit ?""", (limit,))
        return _rows(con, "select staff_id id, full_name name, city from staff where role=? order by staff_id",
                     (role,))
    finally:
        con.close()


def _norm_name(s):
    return " ".join(str(s or "").lower().split())


def _norm_reg(s):
    return "".join(ch for ch in str(s or "").upper() if ch.isalnum())


def find_customer(data_dir, name, registration_no):
    """Sign-in for customers: their full name and the registration number of a car they insure with us.
    Both must match the same customer; names alone repeat (2,400 customers share 1,400 names)."""
    n, r = _norm_name(name), _norm_reg(registration_no)
    if not n or not r:
        return None
    con = connect(data_dir)
    try:
        rows = con.execute("select distinct cu.customer_id id, cu.full_name name, p.registration_no reg "
                           "from customers cu join policies p on p.customer_id = cu.customer_id").fetchall()
    finally:
        con.close()
    hits = {row["id"]: row["name"] for row in rows if _norm_name(row["name"]) == n and _norm_reg(row["reg"]) == r}
    if len(hits) != 1:
        return None
    cid, nm = next(iter(hits.items()))
    return {"id": cid, "name": nm, "role": "customer"}


def find_staff(data_dir, staff_id):
    """Sign-in for claims staff: their staff ID (like ST-003)."""
    sid = str(staff_id or "").strip().upper()
    if not sid.startswith("ST-"):
        return None
    person = who(data_dir, sid)
    return person if person and person["role"] in STAFF_ROLES else None


def who(data_dir, user_id):
    """Look a person up and return their role from the database, never from the browser."""
    con = connect(data_dir)
    try:
        r = con.execute("select staff_id id, full_name name, role from staff where staff_id=?", (user_id,)).fetchone()
        if r and r["role"] in ("claims_executive", "claims_manager"):
            return dict(r)
        r = con.execute("select customer_id id, full_name name from customers where customer_id=?", (user_id,)).fetchone()
        if r:
            return {**dict(r), "role": "customer"}
        return None
    finally:
        con.close()
