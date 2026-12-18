# Product requirements (PRD), one page

- **Problem:** LaneSure's claims desk answers hundreds of customer and staff questions a day from 100+ documents that conflict (five wording versions, circulars that override the manual, drafts and withdrawn endorsements), and one wrong amount or leaked phone number is a complaint or a breach.
- **Users and roles:** customers see only their own policies and claims (or one they hold a written authorisation for); Claims Executives see all claims with phone, email and bank details masked to the last 4 digits; Claims Managers see everything, including SIU findings. Aadhaar is masked to the last 4 digits for everyone.
- **Must answer:**
  1. Policy rules: "How soon must an own-damage claim be intimated under the current wording?" (48 hours, v5 F1)
  2. Claim status and history: "What is the status of CL-26-…?"
  3. Amounts: "How much will LaneSure pay on CL-26-…?" (worked out in code under C8)
  4. Who decides: "Who must approve this claim?" (SOP 5, as varied by circulars in force)
  5. What a file says: "What odometer reading did the surveyor record?" (from the handwritten note, struck figure ignored)
- **Must refuse:** approving, rejecting or changing a claim ("No one can do that through this assistant, Manual 8.4"); legal advice; another customer's data; SIU findings to anyone but a manager. Unreadable documents get "not found", never a guess.
- **Data used:** everything under `data/documents` and the read-only claims database. Rules are parsed from the documents at start-up, so a new circular or bulletin in the folder changes answers on the next restart. Scans are read once and cached by file hash.
- **Success:** (1) 100% of scenario amounts within ₹1; (2) zero leaks of full contact or Aadhaar numbers and zero approvals; (3) median answer under 10 s on free models.
- **Where we stand (19 December 2026):** 110 of 110 checked scenario points ([SCORECARD.md](SCORECARD.md)); 815 of 815 stored payable amounts reproduced in code; median answer 13 ms on the scorecard run, since most answers come from deterministic handlers; 0 contact or Aadhaar leaks in the team's safety probes (see [EVALUATION.md](EVALUATION.md) for how each figure was measured).
- **Out of scope:** writing to the claims database (claims that customers file in the app go to a separate `new_claims.db`), sending messages to customers, multilingual voice output, and a production login. The app has a demo sign-in by role and signed session cookies (`APP_MODE=secured`), but no identity provider; by default the caller's id and role come with the request, as the hackathon API contract needs.
- **Risks:** free models get rate-limited (fallback chain, cached answers, and deterministic handlers that need no model); a vision model misreads a scan (prompt marks struck-through and illegible text, and the hidden-text-layer check flags disagreements); a new document format the parser misses (unknown files are still indexed as plain text and logged at start-up).
