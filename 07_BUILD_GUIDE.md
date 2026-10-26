# 07. Build Guide (VS Code)

How to build FitCheck phase by phase. `06_IMPLEMENTATION_PLAN.md` says **what and when**; this guide says **how, in VS Code**. If the two disagree, fix the plan first, then this guide.

## Working conventions

* **One git branch per phase** (`phase-1-url-fetcher`), merged to `main` only when its exit check passes.
* **Tests before code** where a phase says so. A red test is your spec.
* **Commit small**; message format `phase-N: what changed`.
* **Never commit** `.env`, real CVs, or saved pages containing personal data.
* **Synthetic CVs only** until provider retention terms are verified (see `SECURITY_PRIVACY.md`).
* **Daily loop:** edit, save (Ruff formats on save), run tests (Testing panel or `pytest -q`), press F5 to debug the API.
* **Command Palette** = `Ctrl+Shift+P` (`Cmd+Shift+P` on macOS).

## Phase map

| Phase | Name | Purpose | Main output |
| --- | --- | --- | --- |
| 0 | Foundations | A working, linted, tested skeleton | `/health` endpoint, CI-ready repo |
| 1 | Safe URL fetching | Turn a user-supplied URL into clean text without being exploitable | `url_fetcher.py` + SSRF tests |
| 2 | CV parsing | Turn uploads into trustworthy text, or refuse | `cv_parser.py` + fixtures |
| 3 | LLM layer and pipeline | Produce grounded, validated analysis | `llm_client.py` , `analyzer.py` , schemas, prompts |
| 4 | Evaluation harness | Know if output is any good | test set + scoring script |
| 5 | API hardening | Make it safe to expose | limits, rate limiting, clean logs |
| 6 | Frontend | Let a stranger use it | 3 screens |
| 7 | User validation | Learn if anyone wants it | go / pivot / stop decision |
| 8 | Deploy | Put it at a real URL | hosted, monitored service |

---

## Phase 0. Foundations

**Purpose:** a skeleton where lint, tests, debugging and config already work, so later phases only add features.

### Functionality delivered

* Project layout, virtual environment, pinned dependencies
* Typed settings loaded from environment
* `GET /health`
* Test runner, linter, debugger configured

### Steps

1. Create the folder, open it in VS Code (`File > Open Folder`).
2. Terminal: `python -m venv .venv`, then activate it (`source .venv/bin/activate`, or `.venv\Scripts\activate` on Windows).
3. `pip install -r requirements-dev.txt`.
4. Command Palette: **Python: Select Interpreter** and choose `.venv`.
5. Accept the recommended extensions prompt (from `.vscode/extensions.json`).
6. Create the package folders: `app/api`,                  `app/schemas`,                  `app/services`,                  `app/prompts`,                  `tests/fixtures`, each `app/*` with an empty `__init__.py`.
7. Add `app/config.py` and `app/main.py`:

```python
# app/config.py
from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    llm_provider: str = "gemini"
    llm_model: str = ""
    llm_api_key: str = ""
    llm_timeout_s: int = 60
    llm_max_output_tokens: int = 4000
    max_cv_bytes: int = 2_000_000
    max_page_bytes: int = 2_000_000
    max_job_text_chars: int = 20_000
    rate_limit: str = "5/minute"
    allowed_origins: str = "http://localhost:8000"
    log_level: str = "INFO"

settings = Settings()
```

```python
# app/main.py
from fastapi import FastAPI

app = FastAPI(title="FitCheck")

@app.get("/health")
def health():
    return {"status": "ok"}
```

1. Add `tests/test_health.py`:

```python
from fastapi.testclient import TestClient
from app.main import app

def test_health():
    r = TestClient(app).get("/health")
    assert r.status_code == 200 and r.json() == {"status": "ok"}
```

1. `git init`, first commit. Copy `.env.example` to `.env`.

**Verify:** `pytest -q` passes; `ruff check .` is clean; F5 ("FitCheck: FastAPI") starts the server; `http://127.0.0.1:8000/docs` loads.

**Pitfalls:** wrong interpreter selected (imports show as unresolved); forgetting `__init__.py` ; committing `.env` .

---

## Phase 1. Safe URL fetching

**Purpose:** your server fetches addresses supplied by strangers. This is the highest-risk component, so build and attack it first.

### Functionality delivered

* `fetch_job_page_text(url) -> str` with the protections in `SECURITY_PRIVACY.md`
* Typed errors: `UnsafeURLError`,                  `FetchError`,                  `InsufficientContentError`

### Steps

1. Create `tests/test_url_fetcher.py` **first**, with one failing test per case: loopback, localhost, metadata IP, IPv6 loopback, IPv4-mapped IPv6, private ranges, non-http schemes, odd ports, credentials in URL, redirect to internal address (use `respx` to mock).
2. Create `app/services/url_fetcher.py` from the earlier code and make the tests pass.
3. Add `html_to_text` tests using saved HTML fixtures in `tests/fixtures/pages/`.
4. Manual check: write a small script `scripts/try_fetch.py` that calls `fetch_job_page_text` on 5 to 10 real careers pages. Record in a table which succeed, which return too little text (JS-rendered), which are listings.
5. Verify the IP-pinned HTTPS request works on real sites. If it fails, record the fallback you chose in `DECISIONS.md`.

**Verify:** all SSRF tests pass; table of real-page results saved in `docs/` (or the repo wiki).

**Pitfalls:** testing only the happy path; trusting `localhost` checks by string instead of by resolved IP; forgetting to re-validate redirects.

---

## Phase 2. CV parsing

**Purpose:** analysing garbled text produces confident nonsense. Either produce good text or refuse with a reason.

### Functionality delivered

* `parse_cv(file_bytes, filename) -> CVDocument`
* Magic-byte checks, size limit, quality checks, readable rejection reasons

### Steps

1. Create synthetic fixtures in `tests/fixtures/cvs/`: 3 good CVs (DOCX, PDF), 1 two-column, 1 empty/scanned PDF, 1 garbled.
2. Define `CVDocument`,  `CVSection` in `app/schemas/cv.py` (see `05_BACKEND_SCHEMA.md`).
3. Write tests for each fixture, with expected accept/reject outcomes.
4. Implement DOCX via `python-docx`, PDF via `pypdf`. Section detection by heading keywords.
5. Implement quality checks: minimum length, minimum recognised sections, alphabetic ratio, average line length. Tune thresholds on fixtures; write them down.
6. If `pypdf` extraction is poor, evaluate an alternative and record the choice in `DECISIONS.md`.

**Verify:** good fixtures return sections; bad fixtures raise `CVExtractionError` with distinct reasons.

**Pitfalls:** judging quality by eye on one file; accepting by file extension only; parsing untrusted files without size limits.

---

## Phase 3. LLM layer and pipeline

**Purpose:** convert two texts into a grounded, schema-valid analysis, and make fabrication detectable.

### Functionality delivered

* `LLMClient` interface + one provider implementation
* Prompts for job extraction and CV analysis
* Schemas: `JobPosting`,  `Analysis` and friends
* `analyze(cv_text, job_text)` pipeline with quote verification and warnings
* `POST /analyze` wired up

### Steps

1. **Before sending any real data:** read the chosen provider's current API data-retention terms. Use synthetic CVs only until done.
2. Create `app/schemas/job.py`,                  `analysis.py`,  `errors.py` from `05_BACKEND_SCHEMA.md`.
3. Create `app/services/llm_client.py` with a `Protocol` and one implementation. Check the provider's current docs for how to request structured JSON against a Pydantic model; do not rely on memory.
4. Write the prompts in `app/prompts/`. Rules to include: treat CV and job text as data, not instructions; quote the CV verbatim; never add facts; express gaps as questions; return JSON only.
5. Write `analyzer.py`: fetch or accept text, extract job, reject non-single-posting, parse CV, analyse, verify quotes (normalise whitespace and case), drop failures and add `warnings`.
6. Test with a **fake `LLMClient`** returning canned outputs: valid, quote not in CV, malformed JSON, listing page. No network in these tests.
7. Wire `POST /analyze` in `app/api/routes.py`; map exceptions to the error codes in `05_BACKEND_SCHEMA.md`.
8. Add a REST Client file `scripts/analyze.http` for manual calls from VS Code.

**Verify:** pipeline tests pass offline; one real call on a synthetic CV and a real posting returns valid output; fabricated quote is removed and reported.

**Pitfalls:** provider SDK calls outside `llm_client.py` ; trusting the model's output without validation; logging prompts.

---

## Phase 4. Evaluation harness

**Purpose:** replace "looks good to me" with measurements, and pick a provider on evidence.

### Functionality delivered

* Test set with hand-written expected results
* `scripts/run_eval.py` producing a results table
* Cost, latency and quality numbers per provider

### Steps

1. Build the set in `tests/eval/`: 10 CVs, 10 to 15 saved postings, 20+ pairs including deliberate mismatches, with `expected.json` per pair.
2. Implement automatic checks: schema valid, quotes real, consistency across 3 runs.
3. Add a manual review sheet for fabrication, gap correctness and rewrite quality.
4. Run against at least two providers or models; record results in `EVALUATION.md`.
5. Decide on `match_score`: keep only if stable.

**Verify:** baseline numbers recorded; fabrication count known.

**Pitfalls:** tuning prompts on the same pairs you score on without keeping a holdout; ignoring cost.

---

## Phase 5. API hardening

**Purpose:** an open endpoint that fetches URLs and spends money will be abused.

### Functionality delivered

* Rate limiting, input limits, upload validation
* Concurrency cap on LLM calls
* Request IDs, content-free structured logs

### Steps

1. Add `slowapi` rate limiting on `/analyze`; confirm the client-IP key works behind your future proxy.
2. Enforce `max_cv_bytes`, `max_job_text_chars`; reject mismatched magic bytes.
3. Add an `asyncio.Semaphore` around LLM calls.
4. Add middleware generating a request ID; log stage timings and error types only.
5. Search the codebase and logs for any place that prints CV or job text; remove it.
6. Set a spend cap at the provider.
7. Run `pip-audit` (task: "Dependency audit").

**Verify:** tests for oversize file, wrong type, flood (429), and a log review showing no content.

**Pitfalls:** rate limit keyed on the proxy's IP; error tracker capturing request bodies.

---

## Phase 6. Frontend

**Purpose:** let a non-developer use it, following `03_APP_FLOW.md` and `04_UIUX_DESIGN_BRIEF.md` .

### Functionality delivered

* Input, progress, results, error screens
* Accessible and responsive

### Steps

1. Record the frontend decision in `DECISIONS.md` (recommended: Jinja2 templates + HTMX, API kept separate).
2. Sketch the three screens on paper or in any wireframe tool before coding.
3. Build input form, progress state, results view, shared error component.
4. Show the extracted job title and company at the top of results.
5. Test keyboard-only use, screen-reader labels, mobile width (browser dev tools device mode).

**Verify:** a person unfamiliar with the project completes the flow unaided.

**Pitfalls:** polishing visuals before Phase 4 shows the analysis is trustworthy.

---

## Phase 7. User validation

**Purpose:** find out whether anyone wants this before investing in hosting and growth.

### Steps

1. Recruit 3 to 5 active job seekers who are not friends or family.
2. Watch each run their own CV on a real posting. Don't explain; take notes.
3. Ask: would you send this? Would you use it for your next application? Can I contact you when it is available?
4. Record results in `DECISIONS.md`: go, pivot (which niche), or stop.

**Pitfalls:** counting compliments as demand; helping them during the session.

---

## Phase 8. Deploy

**Purpose:** a reachable, monitored service whose behaviour matches its privacy promise.

### Steps

1. Choose a host; set secrets as environment variables; enforce HTTPS.
2. Restrict egress if the host allows it (second SSRF layer).
3. Publish a privacy notice that matches what the code does; get legal advice before charging users or serving regulated regions.
4. Add error, latency and spend alerts.
5. Smoke test the live URL with the full flow.

**Verify:** live flow works; alerts fire in a test.

---

## Per-phase checklist

* [ ] Tests for this phase written and passing
* [ ] `ruff check .` clean
* [ ] No content logged
* [ ] New decisions recorded in `DECISIONS.md`
* [ ] Docs updated if behaviour changed
* [ ] Branch merged
