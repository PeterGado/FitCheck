# 01. Product Requirements Document (PRD)

Status: draft v0.1. Working name: FitCheck.

## 1. Summary

FitCheck takes a user's CV and the URL of one job posting and returns a structured analysis of how well the CV fits the role: what matches, what is missing, and which existing bullets could be reworded. It never invents experience. Nothing is stored.

## 2. Problem

Tailoring a CV to a vacancy means reading the posting closely, comparing it with your CV, and rewriting by hand, for every application. Origin: the author wanted to apply to a specific role and did not want to do this manually.

## 3. Target user

Active job seekers applying to a specific role who already have a plain, single-column, ATS-friendly CV (DOCX or text-based PDF).

**Open:** a narrower niche (profession, seniority, region). "Job seekers" is a market, not a segment. Decide after the observed user tests (see 9).

## 4. Goals and non-goals

Goals (MVP)

* G1. Produce a useful, truthful fit analysis for one CV and one job posting.
* G2. Make every suggestion verifiable against the original CV.
* G3. Retain no user data.
* G4. Fail clearly, with a fallback, when a page or CV cannot be read.

Non-goals (MVP)

* Accounts, history, saved CVs, payments
* Generating or exporting a finished CV file
* Scraping LinkedIn, Indeed or similar platforms
* Per-company scrapers
* Scanned/image CVs and designed or multi-column templates
* Filling in missing experience on the user's behalf, ever

## 5. User stories

* U1. As a job seeker, I upload my CV and paste a vacancy link so I can see how well I fit without reading the whole posting.
* U2. I see which requirements my CV already covers, with the passage that proves it, so I can trust the result.
* U3. I see what is missing and how serious it is, so I know whether to apply or address the gap.
* U4. I see suggested rewrites of my own bullets, with the reason, so I can accept or reject each one.
* U5. If the link cannot be read, I can paste the job description instead.
* U6. If my CV cannot be read, I am told why and what to change.
* U7. I know my files are not kept.

## 6. Functional requirements

| ID | Requirement | Priority |
| --- | --- | --- |
| FR-1 | Accept a CV upload: DOCX or PDF, up to a size limit | Must |
| FR-2 | Accept a job posting as a URL (http/https) | Must |
| FR-3 | Accept pasted job description text as an alternative to the URL | Must |
| FR-4 | Fetch the URL safely (see SECURITY_PRIVACY.md) and convert to text | Must |
| FR-5 | Extract structured job fields (title, company, requirements, responsibilities, skills) | Must |
| FR-6 | Detect and reject listing pages or non-job pages, asking for the specific vacancy link | Must |
| FR-7 | Parse CV to text and sections; reject poor extractions with a reason | Must |
| FR-8 | Return matched requirements, each with a CV quote | Must |
| FR-9 | Return gaps with severity and a question or action; never an invented claim | Must |
| FR-10 | Return rewrites of existing bullets with original text and reason | Must |
| FR-11 | Verify in code that every quoted CV passage exists in the CV; drop or flag failures | Must |
| FR-12 | Discard all inputs and outputs after the response; do not log contents | Must |
| FR-13 | Rate limit requests per client | Must |
| FR-14 | Match score | Could, only if stable on the test set |
| FR-15 | Copy-to-clipboard per suggestion | Should |
| FR-16 | Export the analysis (e.g. Markdown) | Could |

## 7. Non-functional requirements

* **Latency:** target under 60 s end to end for p95; user sees progress during the wait. (Estimate; measure.)
* **Reliability:** every failure path returns a specific error, never a stack trace or a hang.
* **Privacy:** no persistence, no content logging, provider retention verified before real user data.
* **Cost:** cost per analysis measured and bounded by token limits and spend caps.
* **Accessibility:** WCAG 2.1 AA for the UI.
* **Quality:** thresholds in EVALUATION.md.

## 8. Success metrics

* Fabrication count on the test set: 0 after verification.
* Quote verification pass rate before the verification step: tracked, trending up.
* 3+ strangers, observed, run their own CV on a real posting; record whether they would send the result.
* Measured cost per analysis.
* Fetch success rate on a sample of real careers pages.

## 9. Assumptions and validation status

| Assumption | Status |
| --- | --- |
| Job seekers will use this repeatedly | Unvalidated. About 10 people called it a good idea; that is opinion, not usage. |
| Most target pages work with plain HTTP fetch | Unvalidated. |
| Users have ATS-friendly CVs | Unvalidated; rejection path required. |
| A sustainable price exists given LLM cost | Unknown until cost is measured. |
| Users will pay | Unknown. |

Validation plan: after the MVP works, observe 3 to 5 strangers using their own CV. Ask for something small in return (email for early access).

## 10. Risks

| Risk | Impact | Mitigation |
| --- | --- | --- |
| LLM fabricates skills or metrics | User sends false CV | Grounded schema, code-verified quotes, gaps as questions |
| Crowded market (Jobscan, Teal, Rezi, ChatGPT) | No reason to switch | Narrow niche; sharp workflow (one posting, verifiable output) |
| Career pages vary or are JS-rendered | Frequent fetch failures | LLM extraction from text, paste fallback, Playwright later |
| SSRF via URL input | Server compromise | Controls in SECURITY_PRIVACY.md |
| Prompt injection from page or CV | Manipulated analysis | Delimited untrusted input, no tools, schema validation |
| Provider retains CV data | Privacy breach | Verify terms, zero-retention option, synthetic data in dev |
| Cost or abuse at scale | Unbounded spend | Rate limits, auth, token caps, spend caps |
| Low repeat usage | No business | Test second-use intent early |

## 11. Open questions

1. Target niche?
2. Free, freemium or paid? Needs measured cost first.
3. Frontend technology (see 04_UIUX_DESIGN_BRIEF.md).
4. Is a match score worth including?
5. Which provider and model?
