# 05. Backend Schema

The service is stateless: **no database, no tables**. This document defines the API contracts and in-memory data models. If persistence is ever added, this document gets a data-store section and DECISIONS.md gets an entry.

## 1. Request

`POST /analyze` , `multipart/form-data`

| Field | Type | Required | Rules |
| --- | --- | --- | --- |
| `cv` | file | yes | DOCX or PDF; magic bytes checked; max `MAX_CV_BYTES` |
| `job_url` | string | one of | http/https; passes SSRF validation |
| `job_text` | string | one of | max `MAX_JOB_TEXT_CHARS` ; min length enforced |

Exactly one of `job_url` / `job_text` .

A whole request larger than `MAX_CV_BYTES + 4 × MAX_JOB_TEXT_CHARS` (plus multipart overhead) is refused with 413 before the body is parsed, so an oversized upload costs the client its bandwidth and nothing else.

## 2. Internal models

```python
from enum import Enum
from pydantic import BaseModel, Field

class PageType(str, Enum):
    single_posting = "single_posting"
    listing = "listing"
    not_a_job = "not_a_job"

class JobRequirement(BaseModel):
    text: str
    category: str = Field(description="skill | experience | education | certification | other")
    mandatory: bool

class JobPosting(BaseModel):
    page_type: PageType
    title: str | None = None
    company: str | None = None
    location: str | None = None
    responsibilities: list[str] = []
    requirements: list[JobRequirement] = []
    keywords: list[str] = []

class CVSection(BaseModel):
    name: str          # e.g. "experience", "education", "skills"
    text: str

class CVDocument(BaseModel):
    text: str
    sections: list[CVSection]
    char_count: int
```

## 3. Response model

```python
class Severity(str, Enum):
    critical = "critical"
    important = "important"
    nice_to_have = "nice_to_have"

class MatchedRequirement(BaseModel):
    requirement: str
    evidence_quote: str     # verbatim from CV; verified in code

class Gap(BaseModel):
    requirement: str
    severity: Severity
    suggestion: str         # question or action; never an invented claim

class Rewrite(BaseModel):
    original_text: str      # verbatim CV bullet; verified in code
    suggested_text: str
    reason: str

class Analysis(BaseModel):
    job_title: str | None
    company: str | None
    matched: list[MatchedRequirement]
    gaps: list[Gap]
    rewrites: list[Rewrite]
    match_score: int | None = Field(default=None, ge=0, le=100)  # only if proven stable
    warnings: list[str] = []
```

### Validation rules (enforced in code, not by the LLM)

1. `evidence_quote` and `original_text` must appear in `CVDocument.text` after normalising whitespace and case. Failing items are dropped and reported in `warnings`.
2. `suggested_text` must not introduce numbers, tool names or employers absent from the CV. Initial check: extract numerals and capitalised tokens from the suggestion and compare to the original and CV text; flag unmatched. Heuristic, so also covered by manual review in EVALUATION.md.
3. Every `Gap.requirement` should correspond to a `JobPosting.requirements` entry.
4. If `page_type != single_posting`, the analysis step does not run.

## 4. Errors

```python
class ErrorCode(str, Enum):
    invalid_input = "invalid_input"
    unsafe_url = "unsafe_url"
    page_unreadable = "page_unreadable"
    not_single_posting = "not_single_posting"
    cv_unreadable = "cv_unreadable"
    file_too_large = "file_too_large"
    rate_limited = "rate_limited"
    analysis_failed = "analysis_failed"
    internal_error = "internal_error"

class ErrorResponse(BaseModel):
    code: ErrorCode
    message: str            # user-safe
    hint: str | None = None # recovery action, e.g. "paste the description"
    request_id: str
```

| Situation | HTTP | `code` |
|---|---|---|
| Missing/invalid fields, both or neither job input | 422 | `invalid_input` |
| Private/internal/disallowed URL | 400 | `unsafe_url` |
| Fetch failed or too little text | 422 | `page_unreadable` |
| Listing or non-job page | 422 | `not_single_posting` |
| CV extraction too poor | 422 | `cv_unreadable` |
| CV or whole request over limit | 413 | `file_too_large` |
| Rate limit | 429 | `rate_limited` |
| LLM failed or invalid output after retry | 502 | `analysis_failed` |
| Anything else | 500 | `internal_error` |

## 5. Example response (abridged, synthetic)

```json
{
  "job_title": "Data Analyst",
  "company": "Example Co",
  "matched": [
    {"requirement": "SQL", "evidence_quote": "Wrote SQL queries for weekly sales reports"}
  ],
  "gaps": [
    {"requirement": "Power BI", "severity": "important",
     "suggestion": "Do you have Power BI experience? If so, add where you used it."}
  ],
  "rewrites": [
    {"original_text": "Made reports for the sales team",
     "suggested_text": "Produced weekly sales reports for the sales team",
     "reason": "Uses the posting's wording ('produce reports') without adding new claims."}
  ],
  "match_score": null,
  "warnings": []
}
```

## 6. Versioning

Prefix routes with `/v1` once there are external consumers. Additive changes only within a version.
