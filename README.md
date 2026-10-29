# FitCheck

Upload your CV, paste a link to a job posting, and get a structured analysis of how well your CV fits the role: what matches, what is missing, and which existing bullets could be reworded. FitCheck never invents experience.

**Status:** pre-MVP. The pipeline (`POST /analyze`), the quote verifier and the evaluation harness work, and the endpoint is rate-limited, size-capped and free of request content in its logs; the UI is still to come. Working title; name not yet checked for domain, handle or trademark availability.

## How it works

1. You submit a CV (DOCX or text-based PDF) and either a link to a single job posting or the pasted description.
2. FitCheck fetches the page safely and extracts the job requirements.
3. FitCheck parses your CV and rejects it if extraction quality is poor.
4. An LLM compares the two and returns validated, structured JSON. Every claim cites a passage from your original CV.
5. The result is returned and all inputs are discarded.

## Stack

Python, FastAPI, Pydantic, httpx, BeautifulSoup. The LLM provider sits behind one interface (see `DECISIONS.md`).

## Quickstart

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env                 # then add your provider key
uvicorn app.main:app --reload --env-file .env
# open http://127.0.0.1:8000/docs
```

Analyse a CV from the command line:

```bash
curl -s http://127.0.0.1:8000/analyze \
  -F "cv=@tests/fixtures/good_cv.docx" \
  -F "job_text=Data Analyst. Requirements: SQL, Power BI." | jq
```

`scripts/analyze.http` has the same calls ready for the VS Code REST Client.

Development rule: use **synthetic CVs only** while you are on a free tier. Google's unpaid-service terms allow submitted content to be reviewed by humans and used to improve their products (see `DECISIONS.md` 006).

## Evaluation

Quality is measured, not eyeballed:

```bash
python -m scripts.run_eval --provider lexical          # no credentials needed
python -m scripts.run_eval --provider google --runs 3 --pause 2
```

Current numbers, thresholds and open questions are in `EVALUATION.md`.

## Documentation

| Doc | Purpose |
| --- | --- |
| [01_PRD.md](01_PRD.md) | Product requirements: problem, users, scope, requirements, risks |
| [02_TRD.md](02_TRD.md) | Technical requirements: stack, components, limits, testing |
| [03_APP_FLOW.md](03_APP_FLOW.md) | User and system flows, screen states, edge cases |
| [04_UIUX_DESIGN_BRIEF.md](04_UIUX_DESIGN_BRIEF.md) | UX principles, screens, accessibility, content |
| [05_BACKEND_SCHEMA.md](05_BACKEND_SCHEMA.md) | API contract, data models, validation, errors |
| [06_IMPLEMENTATION_PLAN.md](06_IMPLEMENTATION_PLAN.md) | Phased build plan with exit criteria |
| [07_BUILD_GUIDE.md](07_BUILD_GUIDE.md) | Step-by-step build instructions per phase |
| [EVALUATION.md](EVALUATION.md) | How output quality is measured, and the current numbers |
| [DECISIONS.md](DECISIONS.md) | Decision log with reasons |
