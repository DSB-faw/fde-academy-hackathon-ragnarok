
"""Payable amount for an own-damage claim, worked out in code from the policy wording that governs it.

Every rate, limit and deductible is read from the wording PDFs themselves (Schedule A, Schedule B,
clauses A1, C4A and C7), so a changed wording in a new data folder is followed without code changes.
The order of steps is clause C8: parts less depreciation, plus labour, plus consumables where allowed,
less the compulsory deductible, less the voluntary deductible, rounded, never below zero.
"""
import datetime as dt
import functools
import os
import re
import sqlite3

MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august",
          "september", "october", "november", "december"]


def _date(s):
    return dt.date.fromisoformat(str(s)[:10])


def _parse_long_date(s):
    d, m, y = s.split()
    return dt.date(int(y), MONTHS.index(m.lower()) + 1, int(d))


def _num(s):
    return int(s.replace(",", ""))


# ------------------------------------------------------------ reading the wordings

@functools.lru_cache(maxsize=8)
def wordings(data_dir):
    """All private car wordings found, newest first: version, file, effective date and their rules."""
    folder = os.path.join(data_dir, "documents")
    out = []
    from pypdf import PdfReader
    for name in sorted(os.listdir(folder)):
        m = re.search(r"Policy_Wording_Private_Car_v(\d+)\.pdf$", name, re.I)
        if not m:
            continue
        try:
            text = "\n".join(p.extract_text() or "" for p in PdfReader(os.path.join(folder, name)).pages)
        except Exception:
            continue
        flat = re.sub(r"\s+", " ", text)
        eff = re.search(r"Effective (\d{1,2} \w+ \d{4})", flat)
        rules = {"version": f"v{m.group(1)}", "file": name,
                 "effective": _parse_long_date(eff.group(1)) if eff else dt.date(2000, 1, 1)}
        rules["rates"] = {
            "plastic": _pct(flat, r"Rubber, nylon and plastic parts (\d+)%", 50),
            "tyre": _pct(flat, r"Tyres, tubes and batteries (\d+)%", 50),
            "fibreglass": _pct(flat, r"Fibreglass components (\d+)%", 30),
            "glass": _pct(flat, r"Parts made of glass (\d+)%", 0),
        }
        rules["metal"] = _metal_table(flat)
        cd = re.search(r"Up to and including ([\d,]+) cc ₹([\d,]+) Above [\d,]+ cc ₹([\d,]+)", flat)
        rules["comp_ded"] = (_num(cd.group(1)), _num(cd.group(2)), _num(cd.group(3))) if cd else (1500, 1000, 2000)
        cap = re.search(r"C4A[^.]*?up to ₹([\d,]+) per claim", flat)
        rules["consumables_cap"] = _num(cap.group(1)) if cap else None
        tl = re.search(r"C7 Where the estimated cost of repair.*?exceeds (\d+)% of the IDV", flat)
        rules["total_loss_pct"] = int(tl.group(1)) if tl else 75
        out.append(rules)
    return sorted(out, key=lambda r: r["effective"], reverse=True)


def _pct(text, pattern, default):
    m = re.search(pattern, text)
    if m:
        return int(m.group(1))
    if "Nil" in pattern or "glass" in pattern:
        return 0 if re.search(r"Parts made of glass Nil", text) else default
    return default


def _metal_table(text):
    """[(upper bound in months or None, rate)] from Schedule A's metal table."""
    rows = []
    for label, rate in re.findall(r"((?:Not exceeding|Exceeding)[^%]*?) (\d+)%", text):
        label = label.lower()
        nums = re.findall(r"(\d+) (months?|years?)", label)
        bounds = [int(n) * (12 if u.startswith("year") else 1) for n, u in nums]
        if label.startswith("not exceeding"):
            upper = bounds[0] if bounds else None
        elif "not exceeding" in label:
            upper = bounds[-1]
        else:  # "Exceeding 10 years": open ended
            upper = None
        rows.append((upper, int(rate)))
    return rows or [(6, 0), (12, 5), (24, 10), (36, 15), (48, 25), (60, 35), (120, 40), (None, 50)]


def wording_for(start_date, data_dir, recorded=None):
    """The wording in force on the policy's start date (clause A1/A2 of each wording)."""
    ws = wordings(data_dir)
    for w in ws:
        if w["effective"] <= start_date:
            return w
    return next((w for w in ws if w["version"] == recorded), ws[-1] if ws else None)


# ------------------------------------------------------------ the calculation

def completed_months(start, end):
    months = (end.year - start.year) * 12 + (end.month - start.month)
    if end.day < start.day:
        months -= 1
    return max(months, 0)


def metal_rate(months, table):
    for upper, rate in table:
        if upper is None or months <= upper:
            return rate
    return table[-1][1]


def nil_dep_claim_number(con, claim):
    """Clause N3: count own-damage claims intimated in the same policy year, rejected ones not counted."""
    rows = con.execute(
        "select claim_no, intimation_date, status from claims where policy_no=? "
        "and intimation_date between ? and ? order by intimation_date, claim_no",
        (claim["policy_no"], claim["start_date"], claim["end_date"])).fetchall()
    n = 0
    for no, _, status in rows:
        if status == "rejected" and no != claim["claim_no"]:
            continue
        n += 1
        if no == claim["claim_no"]:
            return n
    return n or 1


def compute(claim_no, data_dir):
    path = os.path.join(data_dir, "database", "lanesure_claims.db")
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        cols = ["claim_no", "policy_no", "loss_date", "intimation_date", "cause", "status",
                "estimate_amount", "start_date", "end_date", "wording_version", "registration_date",
                "idv", "voluntary_deductible", "addons", "engine_cc"]
        row = con.execute(
            "select c.claim_no, c.policy_no, c.loss_date, c.intimation_date, c.cause, c.status, "
            "c.estimate_amount, p.start_date, p.end_date, p.wording_version, p.registration_date, "
            "p.idv, p.voluntary_deductible, p.addons, p.engine_cc from claims c "
            "join policies p on p.policy_no=c.policy_no where c.claim_no=?", (claim_no,)).fetchone()
        if not row:
            return None
        c = dict(zip(cols, row))
        items = con.execute("select part_name, material, category, part_cost, labour_cost from claim_items "
                            "where claim_no=?", (claim_no,)).fetchall()
        w = wording_for(_date(c["start_date"]), data_dir, c["wording_version"])
        addons = {a.strip().upper() for a in (c["addons"] or "").split(",") if a.strip()}
        months = completed_months(_date(c["registration_date"]), _date(c["loss_date"]))
        mrate = metal_rate(months, w["metal"])
        nil_dep = "ZD" in addons
        nd_number = nil_dep_claim_number(con, c) if nil_dep else 0
        nil_dep_applies = nil_dep and nd_number <= 2
        engine_excluded = (c["cause"] or "").lower() == "flood_engine" and "EP" not in addons

        steps, parts, labour, consumables, excluded = [], 0.0, 0.0, 0.0, []
        gross = 0.0
        for name, material, category, part_cost, labour_cost in items:
            gross += (part_cost or 0) + (labour_cost or 0)
            mat = (material or "").lower()
            if engine_excluded and category == "engine":
                excluded.append(name)
                continue
            if mat == "consumable":
                consumables += part_cost or 0
                continue
            if mat in ("plastic", "rubber", "nylon"):
                rate = w["rates"]["plastic"]
            elif mat in ("tyre", "tube", "battery"):
                rate = w["rates"]["tyre"]
            elif mat == "fibreglass":
                rate = w["rates"]["fibreglass"]
            elif mat == "glass":
                rate = w["rates"]["glass"]
            else:
                rate = mrate
            if nil_dep_applies and mat not in ("tyre", "tube", "battery"):
                rate = 0
            net = (part_cost or 0) * (100 - rate) / 100
            parts += net
            labour += labour_cost or 0
            steps.append((name, part_cost or 0, rate, net, labour_cost or 0))

        small, comp_low, comp_high = w["comp_ded"]
        comp = comp_low if (c["engine_cc"] or 0) <= small else comp_high
        vol = c["voluntary_deductible"] or 0
        idv = c["idv"] or 0

        if idv and gross > idv * w["total_loss_pct"] / 100:
            payable = max(round(idv - comp - vol), 0)
            return {"claim": c, "wording": w, "total_loss": True, "payable": payable, "gross": gross,
                    "comp": comp, "vol": vol, "idv": idv}

        cons_paid = 0.0
        if "CON" in addons and consumables:
            cons_paid = min(consumables, w["consumables_cap"]) if w["consumables_cap"] else consumables
        payable = max(round(parts + labour + cons_paid - comp - vol), 0)
        return {"claim": c, "wording": w, "total_loss": False, "payable": payable, "parts": parts,
                "labour": labour, "consumables": consumables, "cons_paid": cons_paid, "comp": comp,
                "vol": vol, "months": months, "metal_rate": mrate, "steps": steps, "addons": addons,
                "nil_dep": nil_dep, "nd_number": nd_number, "nil_dep_applies": nil_dep_applies,
                "excluded": excluded, "gross": gross}
    finally:
        con.close()


def rupees(n):
    n = int(round(n))
    s = str(abs(n))
    if len(s) > 3:
        head = re.sub(r"(\d)(?=(\d\d)+$)", r"\1,", s[:-3])
        s = head + "," + s[-3:]
    return ("-" if n < 0 else "") + "₹" + s


def explain(r):
    """A short, readable working, and the sources that decide it."""
    c, w = r["claim"], r["wording"]
    srcs = [f"{w['file']}, clause C8 and Schedules A and B", "database: claims, claim_items, policies"]
    if r["total_loss"]:
        text = (f"LaneSure pays {rupees(r['payable'])} on claim {c['claim_no']}, settled as a constructive total loss. "
                f"The repair estimate of {rupees(r['gross'])} is more than {w['total_loss_pct']}% of the IDV of "
                f"{rupees(r['idv'])}, so under clause C7 of wording {w['version']} LaneSure pays the IDV less the "
                f"compulsory deductible of {rupees(r['comp'])}"
                + (f" and the voluntary deductible of {rupees(r['vol'])}" if r["vol"] else "") + ".")
        srcs[0] = f"{w['file']}, clause C7"
        return text, srcs
    lines = [f"LaneSure pays {rupees(r['payable'])} on claim {c['claim_no']}, worked out under wording {w['version']}."]
    if r["nil_dep_applies"]:
        lines.append("Nil Depreciation is in force, so no depreciation is taken on the parts it covers"
                     " (tyres, tubes and batteries are still depreciated).")
        srcs.append("03_Addon_Covers_Wording.pdf, clauses N1 and N2")
    elif r["nil_dep"]:
        lines.append(f"This is claim number {r['nd_number']} in the policy year, and Nil Depreciation covers only "
                     f"the first two, so the Schedule A rates apply in full.")
        srcs.append("03_Addon_Covers_Wording.pdf, clause N3")
    else:
        lines.append(f"The car was {r['months']} months old at the loss, so metal parts lose {r['metal_rate']}%.")
    lines.append(f"Parts after depreciation: {rupees(r['parts'])}. Labour: {rupees(r['labour'])}.")
    if r["consumables"]:
        if r["cons_paid"]:
            lines.append(f"Consumables paid under the Consumables add-on: {rupees(r['cons_paid'])}.")
            srcs.append("03_Addon_Covers_Wording.pdf, clause K1")
        else:
            lines.append(f"Consumables of {rupees(r['consumables'])} are not paid, because there is no Consumables add-on (clause C4).")
    if r["excluded"]:
        lines.append(f"Not paid under exception E4, because there's no Engine Protect add-on: {', '.join(r['excluded'])}.")
    lines.append(f"Less the compulsory deductible of {rupees(r['comp'])}"
                 + (f" and the voluntary deductible of {rupees(r['vol'])}." if r["vol"] else "."))
    if "EP" in r["addons"] and (c["cause"] or "").startswith("flood_engine"):
        srcs.append("03_Addon_Covers_Wording.pdf, clause P1")
    return " ".join(lines), srcs
