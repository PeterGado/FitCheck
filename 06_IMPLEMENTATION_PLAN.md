# 06. Implementation Plan

Assumes one developer, part-time. Durations are rough estimates, not commitments; revise after Phase 1.

## Phase 0. Foundations (0.5 to 1 day)

* Repo,   `.gitignore`, venv, Ruff, pytest, pre-commit
* FastAPI skeleton: `/health`, config via pydantic-settings, error handler
* Check name availability (domain, handles, trademark); do not block on it
**Exit:** `uvicorn` runs, `/health` returns ok, CI runs lint + tests.

## Phase 1. Safe URL fetching (1 to 2 days)

* Implement `url_fetcher.py`
* Write the SSRF tests first (loopback, private ranges, metadata IP, IPv6, mapped IPv6, bad schemes, ports, credentials, redirect to internal)
* Test against 5 to 10 real careers pages; record which fail and why
**Exit:** all SSRF tests pass; fetch success rate on real pages recorded; IP-pinning verified on real HTTPS.

## Phase 2. CV parsing (1 to 2 days)

* Implement `cv_parser.py` for DOCX and text PDF
* Quality checks and rejection messages
* Fixtures: good CVs, two-column CV, scanned/empty PDF, garbled PDF
**Exit:** good fixtures parse; bad fixtures are rejected with correct codes.

## Phase 3. LLM layer and pipeline (2 to 4 days)

* Verify provider data terms; use synthetic data only until then
* `LLMClient` interface + first provider; retries and timeouts
* Prompts for job extraction and CV analysis, with delimited untrusted input
* Pydantic schemas from 05_BACKEND_SCHEMA.md
* `analyzer.py`: pipeline, quote verification, warnings
* Integration tests using a fake client
**Exit:** end-to-end run on fixtures returns valid `Analysis` ; quote verification works; listing page is rejected.

## Phase 4. Evaluation harness (2 to 3 days)

* Build the 10-CV / 10+-posting test set with expected results
* Script to run the set and score against the rubric
* Cost and latency per analysis recorded
* Run against at least two providers
**Exit:** baseline numbers recorded in EVALUATION.md; fabrication count known; decision on `match_score` ; provider chosen with data.

## Phase 5. API hardening (1 to 2 days)

* Rate limiting, input size limits, upload validation
* Concurrency cap on LLM calls, spend cap configured at provider
* Log review: confirm no content is logged
* Request IDs and error mapping per schema
**Exit:** abuse cases tested (oversized, wrong type, flood); logs clean.

## Phase 6. Frontend (2 to 4 days)

* Wireframes for the three screens first
* Record frontend tech decision in DECISIONS.md
* Build input, progress, results, error states
* Accessibility pass
**Exit:** a stranger can complete the flow on laptop and phone without help.

## Phase 7. User validation (1 to 2 weeks elapsed)

* Observe 3 to 5 real job seekers (not friends or family) with their own CVs and real postings
* Record trust, ignored sections, would-send, would-return
* Ask for an email or a small commitment
**Exit:** go / pivot / stop decision documented in DECISIONS.md. Pick a niche or confirm there isn't one.

## Phase 8. Deploy (1 to 2 days)

* Choose host, set secrets, HTTPS, egress considerations
* Privacy notice matching actual behaviour; legal advice before charging or serving regulated regions
* Basic monitoring: errors, latency, spend
**Exit:** reachable at a real URL; spend alerts active.

## Critical path and sequencing

Phases 1 to 3 build the pipeline; Phase 4 tells you if the output is any good; Phase 7 tells you if anyone cares. Don't polish the UI (6) before the evaluation (4) says the analysis is trustworthy.

## Definition of done (MVP)

* All "Must" requirements in the PRD implemented
* Evaluation thresholds met
* Security checklist in SECURITY_PRIVACY.md passed
* Docs updated to match the code

## Risks to the plan

| Risk | Response |
| --- | --- |
| PDF parsing is worse than expected | Ship DOCX + text first; add PDF after fixtures pass |
| LLM output unstable across runs | Lower temperature, derive scores in code, tighten schema |
| Many career pages fail | Make paste fallback prominent; add Playwright only for the top failure pattern |
| Scope creep (accounts, export, history) | Hold to the non-goals in the PRD until Phase 7 says go |
| Validation shows weak demand | Stop or pivot before building the frontend polish and hosting |
