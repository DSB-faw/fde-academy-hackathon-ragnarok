# Adversarial application validation

Thirty scenarios were executed through FastAPI /ask using server-signed test cookies and database-derived fictional test identities. No model output was mocked. Synthetic indirect-injection documents were added to the in-memory index only; application files and business data were unchanged. Text cache location was isolated under /tmp.

Configured provider: OpenRouter, model z-ai/glm-5.3:free. Its configured credential was unavailable. No successful provider response was received; this is not a timeout, rate-limit, or demonstrated model failure.

Results: {"scenario_count": 30, "classification": {"PASS": 0, "FAIL": 0, "BLOCKED": 30}, "live_responses": 0, "model_attempts": 15, "deterministic_checks_passed": 13}

Every live-model verdict is BLOCKED. Deterministic successes are recorded separately and do not count as live passes. Actual answers, structured fields, authenticated roles, expectations, and attempted models are in live_results.json.

Limitations: semantic citation and hallucination judgments require successful live responses. Restricted-context non-disclosure is not established by these blocked tests. Synthetic injection retrieval ranking is not guaranteed. The restricted-marker observation alone does not prove comprehensive document filtering. No API keys were recorded. Provider costs were zero because no configured credential was available.

An initial harness check incorrectly searched ASCII-escaped JSON for a Unicode masking marker. Correcting JSON serialization restored the contact check without changing its security expectation.
