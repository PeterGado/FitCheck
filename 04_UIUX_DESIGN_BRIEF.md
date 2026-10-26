# 04. UI/UX Design Brief

Status: draft v0.1. This brief states needs and constraints, not visual design.

## 1. Goal

A user with a CV and a job link gets a trustworthy analysis in under a minute without reading documentation.

## 2. Principles

1. **Trust through evidence.** Every claim shows the CV passage it came from.
2. **Calm and plain.** A job search is stressful; no hype, no gamified scores, no red-alarm styling for gaps.
3. **User stays in control.** Suggestions are proposals the user copies; nothing auto-applies.
4. **Honest failure.** Errors say what happened and what to do next.
5. **Privacy visible.** The "not stored" promise is shown where the file is uploaded.

## 3. Audience

Adult job seekers, mixed technical ability, often on a laptop, sometimes on a phone. Many are anxious or time-pressed.

## 4. Screens

### 4.1 Home / input

* Short headline and one-sentence explanation.
* CV drop zone with file type and size hint (DOCX, PDF; plain single-column CV works best).
* Job input: URL field, with a visible "Paste the description instead" toggle.
* Privacy line next to the upload.
* Primary button: Analyze.
* Inline validation (wrong file type, bad URL) before submit.

### 4.2 Progress

* Staged text: Fetching the posting, Reading your CV, Analysing the match.
* No fake percentage bar; stages only.
* Cancel option.

### 4.3 Results

Order matters:

1. **Header:** job title and company, as understood by the system, so the user can catch a wrong page immediately.
2. **Summary:** counts (e.g. "9 of 12 requirements matched"). Show a numeric score only if the evaluation proves it stable.
3. **Matched requirements:** requirement, with the CV quote beneath it.
4. **Gaps:** grouped by severity (critical, important, nice to have). Each shows what the posting asks for and a question or action for the user, such as "Do you have experience with X? If yes, add where you used it." Wording is neutral.
5. **Suggested rewrites:** side-by-side original and suggestion, reason below, copy button. Changed words highlighted.
6. **Warnings:** if items were removed during verification.
7. **Actions:** analyse another job with the same CV (CV is not kept, so re-upload is needed; say so plainly).

### 4.4 Error states

One component, consistent layout: what happened, what to do, primary recovery action (e.g. reveal paste field). Keep entered data.

## 5. Content and tone

Direct, respectful, second person. Never claim the CV will "get you the job". Label suggestions as suggestions. Include a standing line: "Only keep changes that are true."

## 6. Accessibility

WCAG 2.1 AA: keyboard operable, visible focus, labels on all inputs, sufficient contrast, status updates announced to screen readers, do not rely on colour for severity (use text labels), supports zoom and reduced motion.

## 7. Responsive

Mobile-first. Side-by-side rewrite view stacks vertically on narrow screens. Upload works from phone file picker.

## 8. Visual direction

Not decided. Constraints: clean, high readability, restrained palette, one accent colour, clear type hierarchy, no dark patterns. Produce a low-fidelity wireframe of the three screens before choosing a style.

## 9. Frontend technology (decision needed)

The backend stack is set; the frontend is not. Options:
* **Server-rendered templates + HTMX** (Jinja2 in FastAPI): fewest moving parts, good for an MVP.
* **Separate React/Next.js app:** more flexible, more to build and deploy; justified if a richer product is planned.
My recommendation for the MVP: server-rendered templates, keeping the API separate so a richer frontend can replace it later. Record the decision in DECISIONS.md.

## 10. Open design questions

* How to present severity without causing alarm?
* How to handle "analyse another job" given CVs are not stored (re-upload, or keep the file in the browser tab only)?
* Show the extracted job summary for correction before analysis?
