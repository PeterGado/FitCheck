# 02. Technical Requirements Document (TRD)

Status: draft v0.1. Implements 01_PRD.md.

## 1. Stack

| Layer | Choice | Notes |
| --- | --- | --- |
| Language | Python 3.11+ | |
| Web framework | FastAPI + Uvicorn | async, OpenAPI docs |
| Validation | Pydantic v2, pydantic-settings | also validates LLM output |
| HTTP client | httpx | SSRF-safe fetcher |
| HTML parsing | BeautifulSoup4 + lxml | |
| CV parsing | python-docx (DOCX); pypdf or pdfminer.six (PDF) | choose after testing on fixtures |
| Rate limiting | slowapi (or reverse proxy limits) | |
| LLM | provider SDK behind `LLMClient` | provider undecided |
| Tests | pytest, pytest-asyncio, respx | |
| Lint/format | Ruff | |

Pin all dependency versions in `requirements.txt` . Verify current versions when installing; do not trust this document for them.

## 2. Components

```sh
app/
  main.py            app factory, middleware, router
  config.py          settings from env
  api/routes.py      POST /analyze, GET /health
  schemas/           job.py, cv.py, analysis.py, errors.py
  services/
    url_fetcher.py   SSRF-safe fetch, HTML to text
    cv_parser.py     file to text/sections, quality checks
    llm_client.py    provider interface + implementations
    analyzer.py      pipeline orchestration, quote verification
  prompts/           extract_job.txt, analyze_cv.txt
```

### url_fetcher

http/https, ports 80/443, no credentials; resolve DNS ourselves, require globally routable IPs; connect to validated IP; manual redirects (max 3) re-validated each hop; 2 MB cap; timeouts; content-type check. Strips script, style, nav, footer, header, form. Truncates text. Raises `UnsafeURLError` , `FetchError` , `InsufficientContentError` .

### cv_parser

Input: file bytes + declared type. Verify magic bytes. Output: `CVDocument` (text, sections, stats) or `CVExtractionError` . Quality checks: minimum text length; minimum number of recognised sections (experience, education, skills); garble heuristics (ratio of alphabetic characters, average line length, repeated fragments). Thresholds tuned on fixtures.

### llm_client

```python
class LLMClient(Protocol):
    async def generate(self, system: str, user: str, schema: type[T]) -> T: ...
```

Handles structured output, retries on malformed JSON (max 1 to 2), timeouts, token limits. No provider SDK imports elsewhere.

### analyzer

1. Fetch or accept pasted text.
2. `generate` with `extract_job.txt` -> `JobPosting`; reject if `page_type != "single_posting"`.
3. Parse CV.
4. `generate` with `analyze_cv.txt` -> `Analysis`.
5. Verify quotes against CV text (whitespace and case normalised). Drop failing items; record counts in the `warnings` field.
6. Return. No state kept.

## 3. API

See 05_BACKEND_SCHEMA.md for models.

`POST /analyze` (multipart/form-data)

* `cv`: file (required)
* `job_url`: string (optional)
* `job_text`: string (optional)
Exactly one of `job_url` or `job_text` is required.

`GET /health` returns `{"status": "ok"}` .

Decision pending: single blocking request for MVP. Move to streaming (SSE) or job-and-poll if latency hurts.

## 4. Configuration (env)

| Var | Purpose |
| --- | --- |
| `LLM_PROVIDER` , `LLM_MODEL` , `LLM_API_KEY` | provider selection |
| `LLM_TIMEOUT_S` , `LLM_MAX_OUTPUT_TOKENS` | bounds |
| `MAX_CV_BYTES` , `MAX_PAGE_BYTES` , `MAX_JOB_TEXT_CHARS` | input limits |
| `RATE_LIMIT` | e.g. `5/minute` |
| `ALLOWED_ORIGINS` | CORS |
| `LOG_LEVEL` | never content-level |

Secrets only in env or a secrets manager; `.env` in `.gitignore` ; `.env.example` committed.

## 5. Non-functional targets

| Area | Target (initial, to be measured) |
| --- | --- |
| p95 latency | < 60 s |
| CV size limit | 2 MB |
| Page size limit | 2 MB |
| Input to LLM | cap CV and job text lengths; reject over-limit with 413/422 |
| Concurrency | async I/O; cap concurrent LLM calls with a semaphore |
| Availability | best effort for MVP |

## 6. Error handling

Custom exceptions map to the API error codes in 05_BACKEND_SCHEMA.md. No stack traces to clients. Unknown errors return a generic 500 with a request ID.

## 7. Logging and observability

Structured logs: request ID, route, status, durations per stage, error type, provider, token counts. **Never** log CV text, job text, prompts or LLM responses. Scrub request bodies in any error tracker. Track cost per request from token counts.

## 8. Security

All controls in SECURITY_PRIVACY.md are requirements, including SSRF protection, prompt-injection handling, rate limiting, upload validation, and spend caps.

## 9. Testing

* Unit: SSRF validation cases, HTML cleaning, CV quality checks, quote verification.
* Integration: pipeline with a fake `LLMClient` returning canned output (deterministic).
* Fixtures: saved job pages, synthetic CVs, one bad-extraction CV.
* LLM evaluation: separate harness per EVALUATION.md, not part of the fast test suite.
* CI: lint + unit + integration on every push.

## 10. Deployment (undecided)

Options: container on a PaaS (Render, Fly.io, Railway) or a small VM. Requirements: HTTPS, env-based secrets, no persistent disk needed, egress allowed to the LLM provider and public web, ideally egress filtering as a second SSRF layer. Decide after the MVP runs locally.

## 11. Risks and unknowns

* IP-pinned HTTPS fetch with SNI override is untested; verify on real sites.
* PDF extraction libraries differ in quality; test on fixtures before choosing.
* Provider structured-output behaviour varies; the `LLMClient` must normalise it.
