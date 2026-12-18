# Who built what

Four of us built this. Roles are as the team describes them; the work listed for each person comes from the git history and the merged pull requests of this repository.

| Person | Role | GitHub | What they built | Key commits and pull requests |
|---|---|---|---|---|
| Mohit | Lead FDE | @bathlamohit | The assistant in `app/`: ingest, rules parsed from the documents, the payable engine, hybrid retrieval with the cross-encoder rerank, citations, role checks and the voice page; integrating everyone's work, the Vercel deployment, the scorecard runs and the docs | a056f0e (build the assistant), cc508c6 (hybrid search), 7539911 (rerank), 402b980 and c33e299 (Vercel), merges of #2 to #7 |
| Palash | Architect / Applied AI Engineer | @palashdange | The first chat UI, sign-in by role (RBAC), the claims dashboard and analytics, the voice route, the LangGraph flow behind `/ask`, claim filing by form and chat, and sources shown under each answer | b2adb87, 570e475, a1f37f3, 4772ef1; pull requests #1, #3, #5 |
| Bharath Deepak | FDE / Applied Engineer | @Bharath-Bu28 | Security hardening and adversarial tests (`tests/`, `security-validation/`, SECURITY.md), and persona-aware answers with claim-context resolution | 6e38e7e, 2de2094; pull request #6 |
| Sagarika | Full stack engineer | **unclear, to confirm** | **unclear, to confirm**: no commit in the history carries this name | **unclear, to confirm** |

**To confirm:** pull requests #2, #4 and #7 (retrieval and safety fixes, the E4 masked-answer fix, and the live screenshots) came from the GitHub account DSB-faw; whose account that is is unclear. An earlier version of this file also listed "data cleaning, guardrails and QA" for a partner without a name.
