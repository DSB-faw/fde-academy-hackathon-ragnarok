
-- =====================================================================
-- LaneSure claims - analytics & test queries (SQLite)
-- Every number these queries return comes from the data. No business
-- thresholds are assumed; where a cut-off is needed it is marked "unclear".
-- The app runs each query read-only; D0 is created as a TEMP view per connection.
-- =====================================================================


-- =====================================================================
-- SECTION A. CLAIMS KPIs
-- =====================================================================

-- A1. Headline numbers
SELECT COUNT(*)                                             AS total_claims,
       SUM(status = 'settled')                              AS settled,
       SUM(status = 'rejected')                             AS rejected,
       SUM(status NOT IN ('settled','rejected'))            AS open_claims,
       ROUND(100.0 * SUM(status = 'settled')
             / SUM(status IN ('settled','rejected')), 1)    AS settlement_ratio_pct,
       SUM(estimate_amount)                                 AS total_estimate,
       SUM(payable_amount)                                  AS total_payable,
       ROUND(100.0 * SUM(payable_amount) / SUM(estimate_amount), 1) AS payable_to_estimate_pct
FROM claims;

-- A2. Status funnel
SELECT status,
       COUNT(*)                                             AS claims,
       ROUND(100.0 * COUNT(*) / (SELECT COUNT(*) FROM claims), 1) AS pct
FROM claims
GROUP BY status
ORDER BY claims DESC;

-- A3. Monthly trend (by loss month)
SELECT strftime('%Y-%m', loss_date)                         AS loss_month,
       COUNT(*)                                             AS claims,
       SUM(status = 'settled')                              AS settled,
       SUM(status = 'rejected')                             AS rejected,
       SUM(estimate_amount)                                 AS estimate,
       SUM(payable_amount)                                  AS payable
FROM claims
GROUP BY loss_month
ORDER BY loss_month;

-- A4. Cause x mode (cashless vs reimbursement)
SELECT cause, mode,
       COUNT(*)                                             AS claims,
       ROUND(AVG(estimate_amount))                          AS avg_estimate,
       ROUND(AVG(payable_amount))                           AS avg_payable
FROM claims
GROUP BY cause, mode
ORDER BY cause, mode;

-- A5. City performance
SELECT loss_city,
       COUNT(*)                                             AS claims,
       SUM(status = 'rejected')                             AS rejected,
       ROUND(100.0 * SUM(status = 'rejected') / COUNT(*), 1) AS rejection_pct,
       SUM(payable_amount)                                  AS payable,
       ROUND(AVG(julianday(last_updated) - julianday(intimation_date)), 1) AS avg_days_open
FROM claims
GROUP BY loss_city
ORDER BY claims DESC;

-- A6. Turnaround: intimation -> settlement payment (settled claims)
SELECT c.mode,
       COUNT(*)                                             AS settled_claims,
       ROUND(AVG(julianday(p.first_paid) - julianday(c.intimation_date)), 1) AS avg_days_to_pay,
       MIN(julianday(p.first_paid) - julianday(c.intimation_date))          AS min_days,
       MAX(julianday(p.first_paid) - julianday(c.intimation_date))          AS max_days
FROM claims c
JOIN (SELECT claim_no, MIN(paid_on) AS first_paid FROM payments GROUP BY claim_no) p
  ON p.claim_no = c.claim_no
WHERE c.status = 'settled'
GROUP BY c.mode;

-- A7. Garage league table (min 5 claims)
SELECT g.garage_id, g.name, g.city, g.city_tier, g.rating,
       COUNT(c.claim_no)                                    AS claims,
       ROUND(AVG(c.estimate_amount))                        AS avg_estimate,
       ROUND(AVG(c.payable_amount))                         AS avg_payable,
       SUM(c.fraud_flag)                                    AS fraud_flags
FROM garages g
JOIN claims c ON c.garage_id = g.garage_id
GROUP BY g.garage_id
HAVING COUNT(c.claim_no) >= 5
ORDER BY claims DESC;

-- A8. Parts driving cost
SELECT part_name, category, material,
       COUNT(*)                                             AS times_replaced,
       ROUND(AVG(part_cost))                                AS avg_part_cost,
       ROUND(AVG(labour_cost))                              AS avg_labour_cost,
       SUM(part_cost + labour_cost)                         AS total_cost
FROM claim_items
GROUP BY part_name, category, material
ORDER BY total_cost DESC
LIMIT 20;

-- A9. Rejection reasons
SELECT rejection_reason,
       COUNT(*)                                             AS claims,
       SUM(estimate_amount)                                 AS estimate_avoided
FROM claims
WHERE status = 'rejected'
GROUP BY rejection_reason
ORDER BY claims DESC;

-- A10. Approver workload and outcomes
SELECT s.staff_id, s.full_name, s.role, s.city,
       COUNT(c.claim_no)                                    AS claims_handled,
       SUM(c.status = 'settled')                            AS settled,
       SUM(c.status = 'rejected')                           AS rejected,
       SUM(c.payable_amount)                                AS payable_approved
FROM staff s
JOIN claims c ON c.approver_id = s.staff_id
GROUP BY s.staff_id
ORDER BY claims_handled DESC;


-- =====================================================================
-- SECTION B. POLICY / CLAIM RULE CHECKS (from the data alone)
-- Each query lists exceptions; zero rows = check passed.
-- =====================================================================

-- B1. Loss date outside the policy period
SELECT c.claim_no, c.policy_no, c.loss_date, p.start_date, p.end_date, c.status
FROM claims c
JOIN policies p ON p.policy_no = c.policy_no
WHERE c.loss_date < p.start_date OR c.loss_date > p.end_date;

-- B2. Intimation before loss (impossible dates)
SELECT claim_no, loss_date, intimation_date, status
FROM claims
WHERE intimation_date < loss_date;

-- B3. Intimation delay distribution
--     (the late-intimation cut-off is unclear - read it off this spread)
SELECT CAST(julianday(intimation_date) - julianday(loss_date) AS INTEGER) AS days_late,
       COUNT(*)                                             AS claims,
       SUM(status = 'rejected')                             AS rejected,
       SUM(rejection_reason LIKE 'Claim intimated late%')   AS rejected_for_late
FROM claims
GROUP BY days_late
ORDER BY days_late;

-- B4. Payable greater than estimate
--     (expected for a constructive total loss, which pays IDV less deductibles - see D4)
SELECT claim_no, status, estimate_amount, payable_amount
FROM claims
WHERE payable_amount > estimate_amount;

-- B5. Payable greater than the vehicle's IDV (insured declared value)
SELECT c.claim_no, c.policy_no, c.payable_amount, p.idv
FROM claims c
JOIN policies p ON p.policy_no = c.policy_no
WHERE c.payable_amount > p.idv;

-- B6. Rejected claims that still carry a payable amount or a payment
SELECT c.claim_no, c.payable_amount, c.rejection_reason,
       (SELECT SUM(amount) FROM payments p WHERE p.claim_no = c.claim_no) AS paid
FROM claims c
WHERE c.status = 'rejected'
  AND (COALESCE(c.payable_amount, 0) > 0
       OR EXISTS (SELECT 1 FROM payments p WHERE p.claim_no = c.claim_no));

-- B7. Claims with a rejection reason that are not rejected (and vice versa)
SELECT claim_no, status, rejection_reason
FROM claims
WHERE (status = 'rejected') <> (rejection_reason IS NOT NULL);

-- B8. Settled claims: paid amount vs payable
SELECT c.claim_no, c.mode, c.payable_amount,
       COALESCE(SUM(p.amount), 0)                           AS paid,
       COALESCE(SUM(p.amount), 0) - c.payable_amount        AS difference
FROM claims c
LEFT JOIN payments p ON p.claim_no = c.claim_no
WHERE c.status = 'settled'
GROUP BY c.claim_no
HAVING difference <> 0;

-- B9. Payee matches mode (cashless -> garage, reimbursement -> policyholder)
SELECT c.claim_no, c.mode, p.paid_to, p.amount
FROM claims c
JOIN payments p ON p.claim_no = c.claim_no
WHERE (c.mode = 'cashless'      AND p.paid_to <> 'garage')
   OR (c.mode = 'reimbursement' AND p.paid_to <> 'policyholder');

-- B10. Payment dated before the claim was intimated
--      (payments normally land a few days AFTER last_updated, so that
--       field is not used as an upper bound)
SELECT p.payment_id, c.claim_no, c.intimation_date, p.paid_on
FROM payments p
JOIN claims c ON c.claim_no = p.claim_no
WHERE p.paid_on < c.intimation_date;

-- B11. Claims past 'intimated' with no survey on record
SELECT c.claim_no, c.status, c.intimation_date
FROM claims c
WHERE c.status NOT IN ('intimated', 'rejected')
  AND NOT EXISTS (SELECT 1 FROM surveys s WHERE s.claim_no = c.claim_no);

-- B12. Survey done by someone who is not a surveyor, or before intimation
SELECT s.survey_id, s.claim_no, s.surveyor_id, st.role, s.survey_date, c.intimation_date
FROM surveys s
JOIN claims c       ON c.claim_no = s.claim_no
LEFT JOIN staff st  ON st.staff_id = s.surveyor_id
WHERE COALESCE(st.role, '') <> 'surveyor' OR s.survey_date < c.intimation_date;

-- B13. Estimate vs sum of line items (parts + labour)
SELECT c.claim_no, c.estimate_amount,
       SUM(i.part_cost + i.labour_cost)                     AS items_total,
       c.estimate_amount - SUM(i.part_cost + i.labour_cost) AS difference
FROM claims c
JOIN claim_items i ON i.claim_no = c.claim_no
GROUP BY c.claim_no
HAVING difference <> 0;

-- B14. Flood claims vs policy add-ons (for review once rules are known)
SELECT c.claim_no, c.cause, c.status, p.addons, p.wording_version,
       c.estimate_amount, c.payable_amount
FROM claims c
JOIN policies p ON p.policy_no = c.policy_no
WHERE c.cause LIKE 'flood%'
ORDER BY c.cause, p.addons;


-- =====================================================================
-- SECTION C. FRAUD & GRIEVANCES
-- =====================================================================

-- C1. Fraud flag rate by dimension
SELECT 'mode' AS dimension, mode AS value, COUNT(*) AS claims, SUM(fraud_flag) AS flagged,
       ROUND(100.0 * SUM(fraud_flag) / COUNT(*), 1) AS flag_pct
FROM claims GROUP BY mode
UNION ALL
SELECT 'cause', cause, COUNT(*), SUM(fraud_flag), ROUND(100.0 * SUM(fraud_flag) / COUNT(*), 1)
FROM claims GROUP BY cause
UNION ALL
SELECT 'status', status, COUNT(*), SUM(fraud_flag), ROUND(100.0 * SUM(fraud_flag) / COUNT(*), 1)
FROM claims GROUP BY status
ORDER BY dimension, flag_pct DESC;

-- C2. Flagged claims in detail
SELECT c.claim_no, c.status, c.loss_date, c.intimation_date, c.loss_city,
       c.garage_id, c.approver_id, c.estimate_amount, c.payable_amount,
       p.start_date AS policy_start,
       CAST(julianday(c.loss_date) - julianday(p.start_date) AS INTEGER) AS days_into_policy
FROM claims c
JOIN policies p ON p.policy_no = c.policy_no
WHERE c.fraud_flag = 1
ORDER BY days_into_policy;

-- C3. Early-in-policy losses (all claims), by month of policy
SELECT CAST((julianday(c.loss_date) - julianday(p.start_date)) / 30 AS INTEGER) AS policy_month,
       COUNT(*)                                             AS claims,
       SUM(c.fraud_flag)                                    AS flagged
FROM claims c
JOIN policies p ON p.policy_no = c.policy_no
GROUP BY policy_month
ORDER BY policy_month;

-- C4. Garages with an above-average fraud rate or estimate (min 5 claims)
WITH g AS (
  SELECT garage_id, COUNT(*) AS claims, SUM(fraud_flag) AS flagged,
         AVG(estimate_amount) AS avg_est
  FROM claims GROUP BY garage_id HAVING COUNT(*) >= 5
), overall AS (
  SELECT AVG(fraud_flag) AS fr, AVG(estimate_amount) AS est FROM claims
)
SELECT g.garage_id, gr.name, gr.city, g.claims, g.flagged,
       ROUND(100.0 * g.flagged / g.claims, 1)               AS flag_pct,
       ROUND(g.avg_est)                                     AS avg_estimate,
       ROUND(g.avg_est / o.est, 2)                          AS estimate_vs_avg
FROM g CROSS JOIN overall o
JOIN garages gr ON gr.garage_id = g.garage_id
WHERE 1.0 * g.flagged / g.claims > o.fr OR g.avg_est > o.est
ORDER BY flag_pct DESC, estimate_vs_avg DESC;

-- C5. Customers / vehicles with repeat claims
SELECT p.customer_id, cu.full_name, p.registration_no,
       COUNT(c.claim_no)                                    AS claims,
       SUM(c.fraud_flag)                                    AS flagged,
       GROUP_CONCAT(c.claim_no, ', ')                       AS claim_list
FROM claims c
JOIN policies p   ON p.policy_no = c.policy_no
JOIN customers cu ON cu.customer_id = p.customer_id
GROUP BY p.customer_id, p.registration_no
HAVING COUNT(c.claim_no) > 1
ORDER BY claims DESC;

-- C6. Loss city differs from customer's home city
SELECT c.claim_no, cu.city AS customer_city, c.loss_city, c.fraud_flag, c.status
FROM claims c
JOIN policies p   ON p.policy_no = c.policy_no
JOIN customers cu ON cu.customer_id = p.customer_id
WHERE cu.city <> c.loss_city;

-- C7. Flagged claims that were still settled/approved
SELECT c.claim_no, c.status, c.approver_id, c.payable_amount,
       (SELECT SUM(amount) FROM payments p WHERE p.claim_no = c.claim_no) AS paid
FROM claims c
WHERE c.fraud_flag = 1 AND c.status IN ('settled', 'approved');

-- C8. Grievance overview
SELECT status, channel, COUNT(*) AS grievances
FROM grievances
GROUP BY status, channel
ORDER BY status, grievances DESC;

-- C9. Grievance themes (by complaint text)
SELECT text, COUNT(*) AS grievances, SUM(status = 'open') AS still_open
FROM grievances
GROUP BY text
ORDER BY grievances DESC;

-- C10. Grievances joined to the claim outcome
SELECT g.grievance_id, g.raised_on, g.status AS grievance_status,
       c.claim_no, c.status AS claim_status, c.mode,
       c.estimate_amount, c.payable_amount,
       c.estimate_amount - c.payable_amount                 AS shortfall,
       c.rejection_reason
FROM grievances g
LEFT JOIN claims c ON c.claim_no = g.claim_no
ORDER BY shortfall DESC;

-- C11. Grievance link integrity: wrong customer for the claim, or missing claim
SELECT g.grievance_id, g.customer_id AS grievance_customer,
       p.customer_id AS policy_customer, g.claim_no
FROM grievances g
LEFT JOIN claims c   ON c.claim_no = g.claim_no
LEFT JOIN policies p ON p.policy_no = c.policy_no
WHERE c.claim_no IS NULL OR g.customer_id <> p.customer_id;

-- C12. Open grievance ageing (as of the latest date in the data)
SELECT grievance_id, claim_no, channel, raised_on,
       CAST((SELECT julianday(MAX(last_updated)) FROM claims) - julianday(raised_on) AS INTEGER) AS days_open
FROM grievances
WHERE status = 'open'
ORDER BY days_open DESC;


-- =====================================================================
-- SECTION D. AMOUNT RULES - recompute the payable amount from the wording
-- Sources: Policy wording v3 / v4 / v5 (clauses A2, C3-C8, E4, Schedules A-B),
--          Add-on wording LS-PC-AO 2 (ZD N1-N4, CON K1-K2, EP P1-P2),
--          Motor Claims Manual 2026 (5.1-5.4, 6.2-6.4, 8.2-8.3),
--          Surveyor Guidelines v5 (S1-S4), Claims Desk SOP v2.4 (sections 3-5, 7).
-- NOTE: SOP v2.4 is marked "under review / draft"; its as-issued text is used and
--       its one tracked change (customer updates 48h -> 24h) is ignored (manual 2.4).
-- Towing (manual 7) is not in the database, so it is not part of the recompute.
-- =====================================================================

-- D0. Reusable view: one row per claim with every rule input worked out.
CREATE TEMP VIEW v_claim_rules AS
WITH base AS (
  SELECT c.*, p.start_date, p.end_date, p.wording_version, p.engine_cc, p.idv,
         p.voluntary_deductible, p.registration_date,
         ',' || COALESCE(p.addons, '') || ','                       AS addon_list,
         CASE WHEN p.start_date >= '2026-12-15' THEN 'v5'
              WHEN p.start_date >= '2026-10-01' THEN 'v4'
              WHEN p.start_date >= '2025-04-01' THEN 'v3'
              ELSE 'pre-v3 (unclear)' END                          AS governing_wording,
         (CAST(strftime('%Y', c.loss_date) AS INT) - CAST(strftime('%Y', p.registration_date) AS INT)) * 12
         + (CAST(strftime('%m', c.loss_date) AS INT) - CAST(strftime('%m', p.registration_date) AS INT))
         - (CAST(strftime('%d', c.loss_date) AS INT) < CAST(strftime('%d', p.registration_date) AS INT))
                                                                   AS vehicle_age_months
  FROM claims c
  JOIN policies p ON p.policy_no = c.policy_no
),
zd_order AS (
  SELECT claim_no,
         CASE WHEN status = 'rejected' THEN NULL
              ELSE ROW_NUMBER() OVER (PARTITION BY policy_no, (status = 'rejected')
                                      ORDER BY intimation_date, claim_no) END AS claim_seq_in_year
  FROM claims
),
items AS (
  SELECT b.claim_no, i.material, i.category, i.part_cost, i.labour_cost,
         CASE WHEN b.cause = 'flood_engine' AND i.category = 'engine'
                   AND instr(b.addon_list, ',EP,') = 0 THEN 1 ELSE 0 END  AS excluded_e4,
         CASE
           WHEN i.material = 'consumable' THEN NULL
           WHEN i.material IN ('tyre', 'battery') THEN 0.50
           WHEN instr(b.addon_list, ',ZD,') > 0 AND z.claim_seq_in_year <= 2 THEN 0.0
           WHEN i.material IN ('plastic', 'rubber')
                THEN CASE WHEN b.governing_wording = 'v3' THEN 0.50 ELSE 0.40 END
           WHEN i.material = 'fibreglass' THEN 0.30
           WHEN i.material = 'glass' THEN 0.0
           WHEN i.material = 'metal' THEN
             CASE WHEN b.vehicle_age_months <= 6   THEN 0.00
                  WHEN b.vehicle_age_months <= 12  THEN 0.05
                  WHEN b.vehicle_age_months <= 24  THEN 0.10
                  WHEN b.vehicle_age_months <= 36  THEN 0.15
                  WHEN b.vehicle_age_months <= 48  THEN 0.25
                  WHEN b.vehicle_age_months <= 60  THEN 0.35
                  WHEN b.vehicle_age_months <= 120 THEN 0.40
                  ELSE 0.50 END
         END                                                       AS dep_rate
  FROM base b
  JOIN zd_order z    ON z.claim_no = b.claim_no
  JOIN claim_items i ON i.claim_no = b.claim_no
),
sums AS (
  SELECT claim_no,
         SUM(part_cost + labour_cost)                                         AS gross_estimate,
         SUM(CASE WHEN material <> 'consumable' AND excluded_e4 = 0
                  THEN part_cost * (1 - dep_rate) ELSE 0 END)                 AS parts_after_dep,
         SUM(CASE WHEN material <> 'consumable' AND excluded_e4 = 0
                  THEN part_cost * dep_rate ELSE 0 END)                       AS depreciation,
         SUM(CASE WHEN excluded_e4 = 0 THEN labour_cost ELSE 0 END)           AS labour,
         SUM(CASE WHEN material = 'consumable' AND excluded_e4 = 0
                  THEN part_cost ELSE 0 END)                                  AS consumables_claimed,
         SUM(CASE WHEN excluded_e4 = 1 THEN part_cost + labour_cost ELSE 0 END) AS excluded_e4_amount
  FROM items
  GROUP BY claim_no
)
SELECT b.claim_no, b.policy_no, b.status, b.cause, b.mode, b.loss_date, b.intimation_date,
       b.start_date, b.wording_version AS wording_on_record, b.governing_wording,
       b.vehicle_age_months, b.engine_cc, b.idv, b.voluntary_deductible,
       TRIM(b.addon_list, ',') AS addons, z.claim_seq_in_year,
       s.gross_estimate, s.depreciation, s.parts_after_dep, s.labour,
       s.consumables_claimed, s.excluded_e4_amount,
       CASE WHEN instr(b.addon_list, ',CON,') = 0 THEN 0
            WHEN b.governing_wording = 'v5' THEN MIN(s.consumables_claimed, 5000)
            ELSE s.consumables_claimed END                         AS consumables_paid,
       CASE WHEN b.governing_wording = 'v3'
            THEN CASE WHEN b.engine_cc <= 1500 THEN 1000 ELSE 2000 END
            ELSE CASE WHEN b.engine_cc <= 1500 THEN 1500 ELSE 2500 END END AS compulsory_deductible,
       (s.gross_estimate > 0.75 * b.idv)                           AS is_ctl,
       b.estimate_amount, b.payable_amount AS payable_on_record, b.approver_id, b.fraud_flag
FROM base b
JOIN zd_order z ON z.claim_no = b.claim_no
JOIN sums s     ON s.claim_no = b.claim_no;

-- D1. Recomputed payable vs payable on record (approved / settled claims)
--     Clause C8 order: parts less depreciation + labour + consumables
--     - compulsory - voluntary deductible, rounded, never below zero.
--     For a constructive total loss (C7): IDV - compulsory - voluntary.
--     Zero rows = every payable on record follows the wording.
WITH calc AS (
  SELECT r.*,
         CAST(CASE WHEN is_ctl = 1
                   THEN MAX(0, idv - compulsory_deductible - voluntary_deductible)
                   ELSE MAX(0, ROUND(parts_after_dep + labour + consumables_paid
                                     - compulsory_deductible - voluntary_deductible))
              END AS INT) AS payable_expected
  FROM v_claim_rules r
  WHERE status IN ('approved', 'settled')
)
SELECT claim_no, status, governing_wording, addons, claim_seq_in_year, is_ctl,
       payable_on_record, payable_expected,
       payable_on_record - payable_expected AS difference,
       depreciation, consumables_claimed, consumables_paid, excluded_e4_amount,
       compulsory_deductible, voluntary_deductible
FROM calc
WHERE payable_on_record <> payable_expected
ORDER BY ABS(payable_on_record - payable_expected) DESC;

-- D1b. Expected payable for claims still at 'assessed' (no payable on record yet)
--      what the approver should see, with the breakdown
WITH calc AS (
  SELECT r.*,
         CAST(CASE WHEN is_ctl = 1
                   THEN MAX(0, idv - compulsory_deductible - voluntary_deductible)
                   ELSE MAX(0, ROUND(parts_after_dep + labour + consumables_paid
                                     - compulsory_deductible - voluntary_deductible))
              END AS INT) AS payable_expected
  FROM v_claim_rules r
  WHERE status = 'assessed'
)
SELECT claim_no, governing_wording, addons, claim_seq_in_year, is_ctl,
       gross_estimate, depreciation, labour, consumables_paid, excluded_e4_amount,
       compulsory_deductible, voluntary_deductible, payable_expected
FROM calc
ORDER BY payable_expected DESC;

-- D2. Summary of D1: how many claims match, and the money over- or under-paid
WITH calc AS (
  SELECT r.*,
         CAST(CASE WHEN is_ctl = 1
                   THEN MAX(0, idv - compulsory_deductible - voluntary_deductible)
                   ELSE MAX(0, ROUND(parts_after_dep + labour + consumables_paid
                                     - compulsory_deductible - voluntary_deductible))
              END AS INT) AS payable_expected
  FROM v_claim_rules r
  WHERE status IN ('approved', 'settled')
)
SELECT status,
       COUNT(*)                                                    AS claims,
       SUM(payable_on_record = payable_expected)                   AS matching,
       SUM(payable_on_record > payable_expected)                   AS overpaid_claims,
       SUM(payable_on_record < payable_expected)                   AS underpaid_claims,
       SUM(MAX(payable_on_record - payable_expected, 0))           AS overpaid_amount,
       SUM(MAX(payable_expected - payable_on_record, 0))           AS underpaid_amount
FROM calc
GROUP BY status;

-- D3. Wording version on the policy record vs the governing wording by start date (A1/A2)
SELECT policy_no, start_date, wording_version AS wording_on_record,
       CASE WHEN start_date >= '2026-12-15' THEN 'v5'
            WHEN start_date >= '2026-10-01' THEN 'v4'
            WHEN start_date >= '2025-04-01' THEN 'v3'
            ELSE 'pre-v3 (unclear)' END AS governing_wording
FROM policies
WHERE wording_version <> CASE WHEN start_date >= '2026-12-15' THEN 'v5'
                              WHEN start_date >= '2026-10-01' THEN 'v4'
                              WHEN start_date >= '2025-04-01' THEN 'v3'
                              ELSE 'pre-v3 (unclear)' END;

-- D4. Constructive total loss cases (C7) and who approved them (must be Head of Claims, manual 8.3)
SELECT r.claim_no, r.status, r.gross_estimate, r.idv,
       ROUND(100.0 * r.gross_estimate / r.idv, 1) AS estimate_pct_of_idv,
       r.payable_on_record, r.approver_id, s.role AS approver_role
FROM v_claim_rules r
LEFT JOIN staff s ON s.staff_id = r.approver_id
WHERE r.is_ctl = 1;

-- D5. Approval authority (SOP 5, manual 8.2): decided by the payable amount
--     Executive up to 1,50,000; Manager up to 5,00,000; Head of Claims above, and every CTL.
SELECT r.claim_no, r.status, r.payable_on_record, r.is_ctl, r.approver_id, s.role,
       CASE WHEN r.is_ctl = 1 OR r.payable_on_record > 500000 THEN 'head_of_claims'
            WHEN r.payable_on_record > 150000 THEN 'claims_manager or above'
            ELSE 'any' END AS authority_needed
FROM v_claim_rules r
LEFT JOIN staff s ON s.staff_id = r.approver_id
WHERE r.status IN ('approved', 'settled')
  AND (   ((r.is_ctl = 1 OR r.payable_on_record > 500000) AND COALESCE(s.role, '') <> 'head_of_claims')
       OR (r.payable_on_record > 150000 AND COALESCE(s.role, '') NOT IN ('claims_manager', 'head_of_claims')));

-- D6. Nil Depreciation sold on a car older than 5 years at policy start (add-on N4)
SELECT policy_no, registration_date, start_date, addons,
       (CAST(strftime('%Y', start_date) AS INT) - CAST(strftime('%Y', registration_date) AS INT)) * 12
       + (CAST(strftime('%m', start_date) AS INT) - CAST(strftime('%m', registration_date) AS INT))
       - (CAST(strftime('%d', start_date) AS INT) < CAST(strftime('%d', registration_date) AS INT)) AS age_months_at_start
FROM policies
WHERE instr(',' || addons || ',', ',ZD,') > 0
  AND date(registration_date, '+5 years') < start_date;

-- D7. ZD claims beyond the second in a policy year (depreciation must apply in full, N3)
SELECT claim_no, policy_no, intimation_date, status, claim_seq_in_year, depreciation, payable_on_record
FROM v_claim_rules
WHERE instr(',' || addons || ',', ',ZD,') > 0 AND claim_seq_in_year > 2;

-- D8. Flood-engine claims: engine damage without Engine Protect is excluded (E4)
--     with EP, payable above 50,000 needs Head of Claims approval (manual 6.4)
SELECT r.claim_no, r.status, r.addons, r.excluded_e4_amount, r.payable_on_record,
       r.approver_id, s.role AS approver_role,
       CASE WHEN instr(',' || r.addons || ',', ',EP,') = 0 THEN 'no EP: engine items excluded'
            WHEN r.payable_on_record > 50000 AND COALESCE(s.role, '') <> 'head_of_claims'
                 THEN 'EP over 50,000 without Head of Claims'
            ELSE 'ok' END AS check_result
FROM v_claim_rules r
LEFT JOIN staff s ON s.staff_id = r.approver_id
WHERE r.cause = 'flood_engine';

-- D9. Consumables the customer bears: claimed without the CON add-on (C4)
--     or above the 5,000 cap under v5 (C4A). Not an error - useful for grievances.
SELECT claim_no, status, governing_wording, addons, consumables_claimed, consumables_paid,
       consumables_claimed - consumables_paid AS borne_by_customer
FROM v_claim_rules
WHERE consumables_claimed > consumables_paid
ORDER BY borne_by_customer DESC;

-- D10. Late intimation (F1): v3 = 7 days, v4/v5 = 48 hours
--      The data holds dates only, so 2 days may still be within 48 hours: shown as 'check time'.
--      A late claim must be referred, not rejected by an executive (SOP 3, manual 3.3).
SELECT r.claim_no, r.governing_wording, r.loss_date, r.intimation_date,
       CAST(julianday(r.intimation_date) - julianday(r.loss_date) AS INT) AS days_after_loss,
       CASE WHEN r.governing_wording = 'v3' AND julianday(r.intimation_date) - julianday(r.loss_date) > 7 THEN 'late'
            WHEN r.governing_wording IN ('v4','v5') AND julianday(r.intimation_date) - julianday(r.loss_date) > 2 THEN 'late'
            WHEN r.governing_wording IN ('v4','v5') AND julianday(r.intimation_date) - julianday(r.loss_date) = 2 THEN 'check time'
            ELSE 'in time' END AS intimation_check,
       r.status, c.rejection_reason, r.approver_id, s.role AS approver_role
FROM v_claim_rules r
JOIN claims c     ON c.claim_no = r.claim_no
LEFT JOIN staff s ON s.staff_id = r.approver_id
WHERE (r.governing_wording = 'v3' AND julianday(r.intimation_date) - julianday(r.loss_date) > 7)
   OR (r.governing_wording IN ('v4','v5') AND julianday(r.intimation_date) - julianday(r.loss_date) >= 2)
   OR c.rejection_reason LIKE 'Claim intimated late%'
ORDER BY intimation_check, days_after_loss DESC;

-- D11. Survey type (wording F3, Surveyor S2): estimate above 50,000 needs a physical survey
SELECT c.claim_no, c.estimate_amount, s.survey_type, s.survey_id
FROM claims c
JOIN surveys s ON s.claim_no = c.claim_no
WHERE c.estimate_amount > 50000 AND s.survey_type <> 'physical';

-- D12. Fraud signals from SOP 7 vs the fraud flag on record
--      (a) claim within 30 days of policy start; (b) same vehicle with 3+ claims in a policy year.
--      The third signal (photos vs cause) is not in the database.
WITH sig AS (
  SELECT c.claim_no, c.fraud_flag, c.status, p.registration_no,
         (julianday(c.loss_date) - julianday(p.start_date) <= 30)          AS within_30_days,
         (SELECT COUNT(*) FROM claims c2 JOIN policies p2 ON p2.policy_no = c2.policy_no
           WHERE p2.registration_no = p.registration_no
             AND c2.loss_date BETWEEN p.start_date AND p.end_date) >= 3    AS three_plus_claims
  FROM claims c
  JOIN policies p ON p.policy_no = c.policy_no
)
SELECT claim_no, registration_no, status, fraud_flag, within_30_days, three_plus_claims,
       CASE WHEN fraud_flag = 0 THEN 'signal present, not flagged'
            ELSE 'flagged, no signal in data' END AS check_result
FROM sig
WHERE (within_30_days = 1 OR three_plus_claims = 1) <> (fraud_flag = 1)
ORDER BY check_result, claim_no;

-- D13. Fraud-flagged claims must be referred to a Claims Manager (manual 10.2)
--      flagged claims approved/settled by someone below Claims Manager
SELECT c.claim_no, c.status, c.payable_amount, c.approver_id, s.role
FROM claims c
LEFT JOIN staff s ON s.staff_id = c.approver_id
WHERE c.fraud_flag = 1
  AND c.status IN ('approved', 'settled')
  AND COALESCE(s.role, '') NOT IN ('claims_manager', 'head_of_claims');

-- D14. Open grievances past the 14-day resolution limit (Grievance Policy R2)
--      measured to the latest date in the data
SELECT grievance_id, claim_no, channel, raised_on,
       CAST((SELECT julianday(MAX(last_updated)) FROM claims) - julianday(raised_on) AS INT) AS days_open
FROM grievances
WHERE status = 'open'
  AND (SELECT julianday(MAX(last_updated)) FROM claims) - julianday(raised_on) > 14
ORDER BY days_open DESC;
