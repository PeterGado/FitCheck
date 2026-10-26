# Project Structure

```sh
FitCheck/
├── app/
│   ├── main.py              # FastAPI app, router registration
│   ├── config.py            # Settings via pydantic-settings
│   ├── api/
│   │   └── routes.py        # POST /analyze
│   ├── schemas/
│   │   ├── job.py           # Extracted job description model
│   │   └── analysis.py      # Final analysis output model
│   ├── services/
│   │   ├── url_fetcher.py   # SSRF-safe fetch + HTML-to-text
│   │   ├── cv_parser.py     # DOCX/PDF to text, reject bad extractions
│   │   ├── llm_client.py    # Provider-agnostic interface
│   │   └── analyzer.py      # Orchestrates the pipeline
│   └── prompts/
│       ├── extract_job.txt
│       └── analyze_cv.txt
├── tests/
│   ├── fixtures/            # Synthetic CVs and saved job pages
│   └── test_*.py
├── .env.example
├── .gitignore
└── requirements.txt
```
