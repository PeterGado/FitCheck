# FitCheck

Upload your CV, paste a link to a job posting, and get a structured analysis of how well your CV fits the role: what matches, what is missing, and which existing bullets could be reworded. FitCheck never invents experience.

**Status:** pre-MVP, documentation stage. Working title; name not yet checked for domain, handle or trademark availability.

## How it works

1. You submit a CV (DOCX or text-based PDF) and the URL of a single job posting.
2. FitCheck fetches the page safely and extracts the job requirements.
3. FitCheck parses your CV and rejects it if extraction quality is poor.
4. An LLM compares the two and returns validated, structured JSON. Every claim cites a passage from your original CV.
5. The result is returned and all inputs are discarded.

## Stack

Python, FastAPI, Pydantic, httpx, BeautifulSoup. LLM provider is abstracted behind one interface (see `docs/DECISIONS.md`).

## Quickstart (once code exists)

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # add your provider key
uvicorn app.main:app --reload
# open http://127.0.0.1:8000/docs
```

Development rule: use **synthetic CVs only** until provider data-retention terms are verified (see `docs/SECURITY_PRIVACY.md`).

## Documentation

| Doc | Purpose |
| --- | --- |
| [docs/01_PRD.md](docs/01_PRD.md) | Product requirements: problem, users, scope, requirements, risks |
| [docs/02_TRD.md](docs/02_TRD.md) | Technical requirements: stack, components, limits, testing |
| [docs/03_APP_FLOW.md](docs/03_APP_FLOW.md) | User and system flows, screen states, edge cases |
| [docs/04_UIUX_DESIGN_BRIEF.md](docs/04_UIUX_DESIGN_BRIEF.md) | UX principles, screens, accessibility, content |
| [docs/05_BACKEND_SCHEMA.md](docs/05_BACKEND_SCHEMA.md) | API contract, data models, validation, errors |
| [docs/06_IMPLEMENTATION_PLAN.md](docs/06_IMPLEMENTATION_PLAN.md) | Phased build plan with exit criteria |
| [docs/SECURITY_PRIVACY.md](docs/SECURITY_PRIVACY.md) | Threat model, data handling rules |
| [docs/EVALUATION.md](docs/EVALUATION.md) | How output quality is measured |
| [docs/DECISIONS.md](docs/DECISIONS.md) | Decision log with reasons |
