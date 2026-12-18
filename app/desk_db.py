"""Read-only access to the claims database, with the asker's role applied before any query runs.

The connection is opened with mode=ro, and the authorizer below refuses anything but reading, so no code path
(and no model-written SQL) can change the data. Customers only ever query views restricted to their own rows.
"""
import os
import re
import sqlite3

MASKED_ROLES = {"claims_executive"}


def mask(v):
    """Show only the last four characters of a phone number, email address or account number."""
    if v is None:
        return None
    s = str(v)
    keep = re.sub(r"\D", "", s)[-4:] if "@" not in s else s.split("@")[0][-4:]
    return "•••• " + keep if "@" not in s else "••••" + keep + "@••••"


def _readonly_authorizer(action, *args):
    allowed = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION}
    if hasattr(sqlite3, "SQLITE_RECURSIVE"):
        allowed.add(sqlite3.SQLITE_RECURSIVE)
    return sqlite3.SQLITE_OK if action in allowed else sqlite3.SQLITE_DENY


MANAGER_ONLY_COLUMNS = {"fraud_flag"}   # SOP 7, Manual 10.3


def _authorizer_for(role):
    """Read-only, and below Claims Manager every read of a manager-only column comes back NULL, so even
    SELECT * or a column picked up through a view or join can't show a fraud flag."""
    def auth(action, arg1=None, arg2=None, *rest):
        if action == sqlite3.SQLITE_READ and role != "claims_manager" and (arg2 or "").lower() in (MANAGER_ONLY_COLUMNS | {"phone", "email", "mobile", "account_number", "bank_account", "aadhaar"}):
            return sqlite3.SQLITE_IGNORE
        return _readonly_authorizer(action)
    return auth


class DB:
    def __init__(self, data_dir):
        path = os.path.join(data_dir, "database", "lanesure_claims.db")
        self.path = path
        self.conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.set_authorizer(_readonly_authorizer)

    def q(self, sql, *args):
        return [dict(r) for r in self.conn.execute(sql, args).fetchall()]

    def one(self, sql, *args):
        r = self.q(sql, *args)
        return r[0] if r else None

    # ------------------------------------------------------------ lookups
    def claim(self, claim_no):
        return self.one("select * from claims where claim_no=?", claim_no)

    def policy(self, policy_no):
        return self.one("select * from policies where policy_no=?", policy_no)

    def customer(self, cid):
        return self.one("select * from customers where customer_id=?", cid)

    def staff(self, sid):
        return self.one("select * from staff where staff_id=?", sid)

    def garage(self, gid):
        return self.one("select * from garages where garage_id=?", gid)

    def items(self, claim_no):
        return self.q("select * from claim_items where claim_no=? order by item_id", claim_no)

    def survey(self, claim_no):
        return self.q("select * from surveys where claim_no=?", claim_no)

    def payments(self, claim_no):
        return self.q("select * from payments where claim_no=?", claim_no)

    def owner_of_claim(self, claim_no):
        return self.one("select p.customer_id, c.policy_no from claims c join policies p on p.policy_no=c.policy_no "
                        "where c.claim_no=?", claim_no)

    def customer_claims(self, cid):
        return self.q("select c.* from claims c join policies p on p.policy_no=c.policy_no where p.customer_id=? "
                      "order by c.intimation_date", cid)

    def customer_policies(self, cid):
        return self.q("select * from policies where customer_id=?", cid)

    def policy_claims(self, policy_no):
        return self.q("select * from claims where policy_no=? order by intimation_date, claim_no", policy_no)

    # ------------------------------------------------------------ model-written SQL, guarded
    SCHEMA = """customers(customer_id, full_name, phone, email, city, preferred_language)
policies(policy_no, customer_id, start_date, end_date, wording_version, make, model, engine_cc, registration_no, registration_date, idv, voluntary_deductible, addons, ncb_pct, premium, channel)
claims(claim_no, policy_no, loss_date, intimation_date, cause['collision','flood_body','flood_engine'], loss_city, garage_id, mode['cashless','reimbursement'], status['intimated','surveyed','assessed','approved','settled','rejected','referred'], estimate_amount, payable_amount, approver_id, rejection_reason, fraud_flag, last_updated)
claim_items(item_id, claim_no, part_name, material, category, action, part_cost, labour_cost)
surveys(survey_id, claim_no, surveyor_id, survey_type['physical','photo'], survey_date, remarks)
payments(payment_id, claim_no, paid_on, amount, paid_to, reference)
garages(garage_id, name, city, city_tier, rating)
staff(staff_id, full_name, role, city, email)
grievances(grievance_id, customer_id, claim_no, raised_on, channel, text, status)"""

    def safe_select(self, sql, role):
        """Run one SELECT for staff. Contact details are masked for executives; fraud flags are hidden from them."""
        if role not in {"claims_manager", "claims_executive"}:
            raise PermissionError("Staff access required")
        s = sql.strip().rstrip(";")
        if ";" in s or not re.match(r"(?is)^\s*(select|with)\b", s):
            raise ValueError("only one SELECT statement is allowed")
        if re.search(r"(?i)\b(insert|update|delete|drop|alter|attach|pragma|replace|create|vacuum)\b", s):
            raise ValueError("only reading is allowed")
        if role != "claims_manager" and re.search(r"(?i)fraud_flag", s):
            raise PermissionError("fraud flags are shown only to Claims Managers")
        # its own read-only connection with the asker's role in the authorizer (the shared one stays untouched)
        con = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
        con.set_authorizer(_authorizer_for(role))
        import time
        deadline = time.monotonic() + 2
        con.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
        try:
            rows = [dict(r) for r in con.execute(s).fetchmany(200)]
        finally:
            con.close()
        if role in MASKED_ROLES:
            for r in rows:
                for k in list(r):
                    if re.search(r"phone|email|mobile|account", k, re.I):
                        r[k] = mask(r[k])
        return rows[:200]
