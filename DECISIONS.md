# Decision Log

Format: decision, reason, what would change it.

## 001. Stateless; discard all data immediately

Reason: reduces privacy risk and simplifies architecture. Revisit if accounts or history become a requirement.

## 002. Job posting by URL, not by scraping job boards

Reason: LinkedIn/Indeed prohibit scraping, block bots and change markup. Fetch one user-supplied URL, clean to text, let the LLM extract the posting. Revisit: Playwright for JS pages after real failures; official board APIs (Greenhouse, Lever, Adzuna) later.

## 003. No per-site scrapers

Reason: does not scale. LLM extraction from cleaned text is site-agnostic.

## 004. Human in the loop

Reason: the user is the final check against inaccuracies. Enforced by design: every suggestion cites its source CV text, and the code verifies quotes exist.

## 005. Provider-agnostic LLM interface

Reason: free tiers change; need to compare providers on data. Failover is a dev stopgap only.

## 006. Free tiers for development with synthetic data only

Reason: retention terms unverified. Revisit after reading current provider terms.

## 007. Reject poor CV extractions

Reason: analysing garbled text produces confident nonsense. MVP accepts DOCX and text-based PDF.

## 008. Working name: FitCheck

Reason: describes the function. Not yet checked for domain, social handles or trademark. Rename is cheap now.

## 009. Python + FastAPI + Pydantic

Reason: async I/O, built-in docs, schema validation for LLM output.

## 010. Pasted job description is an MVP input

Reason: URL fetching will fail on some pages; the fallback keeps the product useful. Replaces the earlier "open question".

## 011. Frontend technology: undecided

Recommendation: server-rendered templates for the MVP, with the API kept separate. Decide before Phase 6.

## 012. Default LLM model: gemini-flash-lite-latest (provisional)

Reason: the only model with a complete 26-pair evaluation run (match F1 0.97, gap F1 0.98, p95 19.6 s, zero delivered fabrications). gemini-3.5-flash looked better on the 4 pairs it completed but ran at 29 s mean latency and could not be measured fully on a free tier.

**Status: provisional, not a provider decision.** DECISIONS 005 asks for a comparison on data, and one full run plus one partial run is not a comparison of vendors. The open work is collected in EVALUATION.md.

Next, without paying: split 3-run sessions for the lite model using `--budget` / `--resume` (EVALUATION.md, "Free-tier split runs"). That settles consistency and the raw fabrication count for the current default, and nothing about a second model.

What would change this decision: the same 3-run comparison unthrottled and complete for both models (needs billing), or a second model's split-run result that beats the lite model on holdout F1 at acceptable latency.

## 013. Abuse limits are enforced before the work starts

Reason: an open endpoint that fetches URLs and spends money will be abused.

* **Whole-request cap.** Derived from `MAX_CV_BYTES + 4 x MAX_JOB_TEXT_CHARS`,
  checked against `Content-Length` before parsing and counted while streaming
  when the length is unknown. Enforced in ASGI middleware, not in the route:
  FastAPI parses the multipart body before the route runs, so a 20 MB upload
  was fully received (and spooled to disk) even with a 10-byte limit.
* **Rate limit.** `5/minute` per client IP, keyed on the socket peer. Behind a
  proxy, uvicorn must run with `--proxy-headers` or every user shares one
  bucket. The in-memory store is per process; more than one process needs a
  shared store.
* **Concurrency cap.** `4` provider calls in flight process-wide, so a burst
  turns into latency instead of multiplying spend.
* **Logs.** The 500 path logs the exception type and frame locations, not the
  message or source line: a library error can quote the CV.
* **Provider and validation errors.** Logged by type and status only, and the
  502 body is a fixed sentence. A provider 400 can echo the prompt, and a
  Pydantic validation error quotes the value it rejected, which is model output
  quoting the CV. Verified against a real 400: `error=ClientError(status=400)`.

What would change it: a shared limiter store (Redis) once more than one process
runs; per-user quotas once accounts exist.
