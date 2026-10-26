# 03. App Flow

## 1. Happy path (user view)

1. User opens FitCheck. Sees a short explanation and a privacy line ("Your CV is analysed and then discarded").
2. Uploads CV (DOCX or PDF).
3. Enters a job posting URL, or switches to "Paste the job description".
4. Clicks Analyze.
5. Sees progress: fetching the posting, reading your CV, analysing.
6. Sees results: summary, matched requirements, gaps, suggested rewrites.
7. Copies suggestions they accept into their own CV. Starts a new analysis or ends.

## 2. System flow

```mermaid
flowchart TD
    A[POST /analyze] --> B{Valid input?}
    B -- no --> E1[400/413/422 error]
    B -- yes --> C{job_url or job_text}
    C -- url --> D[SSRF-safe fetch]
    D -- unsafe --> E2[400 unsafe URL]
    D -- fetch failed or too little text --> E3[422 page unreadable: paste description]
    D -- ok --> F[LLM: extract JobPosting]
    C -- text --> F
    F -- listing page or not a job --> E4[422 give the specific vacancy link]
    F -- ok --> G[Parse CV]
    G -- poor extraction --> E5[422 CV unreadable: reason]
    G -- ok --> H[LLM: analyse CV vs job]
    H -- invalid output after retry --> E6[502 analysis failed]
    H -- ok --> I[Verify quotes in CV text]
    I --> J[Return Analysis + warnings]
    J --> K[Discard all data]
```

## 3. Screens and states

| State | Trigger | What the user sees |
| --- | --- | --- |
| Empty | page load | form, privacy line |
| Ready | CV chosen and job input filled | Analyze enabled |
| Validating | submit | button disabled, brief spinner |
| In progress | request running | staged progress text; cancel option |
| Results | 200 | results view |
| Results with warnings | 200 with `warnings` | results plus a notice (e.g. "2 suggestions removed because they could not be verified") |
| Error: URL unsafe/invalid | 400 | "That link can't be used." Keep form data. |
| Error: page unreadable | 422 `page_unreadable` | "We couldn't read that page." Show paste-description field prominently. |
| Error: listing page | 422 `not_single_posting` | "That looks like a list of jobs. Open the specific vacancy and paste its link." |
| Error: CV unreadable | 422 `cv_unreadable` | Reason and fix: single column, text-based PDF, or DOCX |
| Error: too large | 413 | size limit stated |
| Error: rate limited | 429 | "Too many requests, try again in N seconds" |
| Error: provider/server | 502/500 | generic message, retry button, request ID |

## 4. Edge cases

- User provides both URL and pasted text: reject with 422 asking for one.
- Page text is mostly cookie banner or login prompt: treated as insufficient content.
- Job in a language other than the CV's: analysis proceeds but add a warning.
- CV contains instructions aimed at the model: treated as data; output is still schema-validated.
- User navigates away mid-request: server cancels the LLM call if possible.
- Very short job description: warn that analysis may be shallow.

## 5. Not in the flow (MVP)

Sign up, sign in, save, history, payment, export of a finished CV.
