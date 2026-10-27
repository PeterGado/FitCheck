"""Run the evaluation set through the real analysis pipeline and score it.

Usage:
    python -m scripts.run_eval --provider lexical
    python -m scripts.run_eval --provider google --runs 3

The `lexical` provider is a deterministic keyword baseline bundled with the
harness. `google` calls the configured provider and needs FITCHECK_LLM_API_KEY.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path

from docx import Document

from app.schemas.analysis import Analysis
from app.schemas.job import JobPosting
from app.services.analyzer import (
    AnalysisError,
    _build_analysis_prompt,
    _load_prompt,
    quote_in_text,
    run_analysis,
)
from app.services.llm_client import GoogleGenAIClient
from scripts.eval_scoring import (
    Counts,
    estimate_cost_usd,
    estimate_tokens,
    expected_gaps,
    parse_requirements,
    percentile,
    score_requirements,
)
from scripts.lexical_client import LexicalClient

ROOT = Path(__file__).resolve().parents[1]
EVAL_DIR = ROOT / "tests" / "eval"


# ─── Dataset ─────────────────────────────────────────────────────────────────

@dataclass
class Pair:
    id: str
    set: str
    cv_path: Path
    job_path: Path
    expected_matched: list[str]


@dataclass
class Rejection:
    id: str
    cv_path: Path
    job_path: Path
    expected_error: str


def load_dataset() -> tuple[list[Pair], list[Rejection]]:
    data = json.loads((EVAL_DIR / "pairs.json").read_text(encoding="utf-8"))
    pairs = [
        Pair(
            id=item["id"],
            set=item.get("set", "dev"),
            cv_path=EVAL_DIR / item["cv"],
            job_path=EVAL_DIR / item["job"],
            expected_matched=item["expected"].get("matched", []),
        )
        for item in data["pairs"]
    ]
    rejections = [
        Rejection(
            id=item["id"],
            cv_path=EVAL_DIR / item["cv"],
            job_path=EVAL_DIR / item["job"],
            expected_error=item["expected_error"],
        )
        for item in data.get("rejections", [])
    ]
    return pairs, rejections


def cv_bytes(cv_path: Path) -> bytes:
    """Wrap the plain-text CV in a DOCX so the real parser handles it."""
    document = Document()
    for line in cv_path.read_text(encoding="utf-8").splitlines():
        document.add_paragraph(line)
    buffer = BytesIO()
    document.save(buffer)
    return buffer.getvalue()


# ─── Provider wiring ─────────────────────────────────────────────────────────

class CountingClient:
    """Wraps a client to record prompt/output sizes for cost estimation."""

    def __init__(self, inner):
        self.inner = inner
        self.prompt_chars = 0
        self.output_chars = 0

    async def generate(self, system: str, user: str, schema: type):
        result = await self.inner.generate(system, user, schema)
        self.prompt_chars += len(system) + len(user)
        self.output_chars += len(result.model_dump_json())
        return result


def build_client(provider: str) -> tuple[object, str]:
    if provider == "lexical":
        return LexicalClient(), "lexical-baseline"
    if provider == "google":
        from app.config import settings

        return GoogleGenAIClient(), settings.LLM_MODEL
    raise SystemExit(f"unknown provider {provider!r}")


# ─── Per-pair measurement ────────────────────────────────────────────────────

@dataclass
class PairResult:
    id: str
    set: str
    requirements: int
    match: Counts = field(default_factory=Counts)
    gap: Counts = field(default_factory=Counts)
    delivered_fabrications: int = 0
    raw_fabrications: int | None = None
    latency_ms: float = 0.0
    consistent: bool = True
    error: str | None = None
    error_detail: str = ""


def count_fabrications(analysis: Analysis, cv_text: str) -> int:
    """Quotes and rewrite sources that do not appear in the CV."""
    bad = sum(1 for m in analysis.matched if not quote_in_text(m.evidence_quote, cv_text))
    bad += sum(
        1 for r in analysis.rewrites if not quote_in_text(r.original_text, cv_text)
    )
    return bad


async def raw_analysis(client, job_text: str, cv_text: str) -> Analysis | None:
    """Re-run generation without verification, to count raw fabrications."""
    try:
        posting = await client.generate(
            _load_prompt("extract_job.txt"),
            f"<job_posting>\n{job_text[:8000]}\n</job_posting>",
            JobPosting,
        )
        return await client.generate(
            _build_analysis_prompt(cv_text, posting),
            "Return the analysis as JSON.",
            Analysis,
        )
    except Exception:  # noqa: BLE001 - measurement must never break the run
        return None


async def run_pair(pair: Pair, client, runs: int, measure_raw: bool) -> PairResult:
    posting_text = pair.job_path.read_text(encoding="utf-8")
    requirements = parse_requirements(posting_text)
    cv_text = pair.cv_path.read_text(encoding="utf-8")
    blob = cv_bytes(pair.cv_path)

    result = PairResult(id=pair.id, set=pair.set, requirements=len(requirements))
    matched_sets: list[frozenset[str]] = []
    latencies: list[float] = []

    for _ in range(max(1, runs)):
        started = time.perf_counter()
        try:
            analysis = await run_analysis(
                blob,
                f"{pair.cv_path.stem}.docx",
                job_text=posting_text,
                llm_client=client,
            )
        except AnalysisError as exc:
            result.error = exc.code
            result.error_detail = str(exc)[:300]
            return result
        latencies.append((time.perf_counter() - started) * 1000)

        result.delivered_fabrications += count_fabrications(analysis, cv_text)
        matched_sets.append(frozenset(m.requirement for m in analysis.matched))
        result.match = score_requirements(
            pair.expected_matched, [m.requirement for m in analysis.matched]
        )
        result.gap = score_requirements(
            expected_gaps(requirements, pair.expected_matched),
            [g.requirement for g in analysis.gaps],
        )

    result.latency_ms = statistics.fmean(latencies)
    result.consistent = len(set(matched_sets)) == 1

    if measure_raw:
        raw = await raw_analysis(client, posting_text, cv_text)
        result.raw_fabrications = None if raw is None else count_fabrications(raw, cv_text)

    return result


# ─── Reporting ───────────────────────────────────────────────────────────────

def _pct(value: float) -> str:
    return f"{value * 100:.1f}%"


def summarise(results: list[PairResult], runs: int = 1) -> dict[str, float | int | None]:
    ok = [r for r in results if r.error is None]
    match = Counts()
    gap = Counts()
    for item in ok:
        match.add(item.match)
        gap.add(item.gap)
    latencies = [item.latency_ms for item in ok]
    return {
        "pairs": len(results),
        "scored": len(ok),
        "errors": len(results) - len(ok),
        "match_precision": match.precision,
        "match_recall": match.recall,
        "match_f1": match.f1,
        "gap_precision": gap.precision,
        "gap_recall": gap.recall,
        "gap_f1": gap.f1,
        "delivered_fabrications": sum(i.delivered_fabrications for i in ok),
        "raw_fabrications": sum(i.raw_fabrications or 0 for i in ok),
        # Agreement is only meaningful when a pair was run more than once.
        "consistent": sum(1 for i in ok if i.consistent) if runs > 1 else None,
        "latency_mean_ms": statistics.fmean(latencies) if latencies else 0.0,
        "latency_p95_ms": percentile(latencies, 0.95),
    }


def format_summary(title: str, stats: dict[str, float | int | None]) -> str:
    consistent = stats["consistent"]
    consistent_text = (
        "not measured (single run)" if consistent is None else f"{consistent} / {stats['scored']}"
    )
    return "\n".join(
        [
            f"### {title}",
            "",
            "| Metric | Value |",
            "| --- | --- |",
            f"| Pairs scored / errors | {stats['scored']} / {stats['errors']} |",
            f"| Matched requirements P / R / F1 | "
            f"{_pct(stats['match_precision'])} / {_pct(stats['match_recall'])} / "
            f"{_pct(stats['match_f1'])} |",
            f"| Gaps P / R / F1 | {_pct(stats['gap_precision'])} / "
            f"{_pct(stats['gap_recall'])} / {_pct(stats['gap_f1'])} |",
            f"| Fabrications delivered | {stats['delivered_fabrications']} |",
            f"| Fabrications in raw output (pre-verification) | "
            f"{stats['raw_fabrications']} |",
            f"| Consistent across runs | {consistent_text} |",
            f"| Latency mean / p95 (ms) | "
            f"{stats['latency_mean_ms']:.0f} / {stats['latency_p95_ms']:.0f} |",
            "",
        ]
    )


def format_review(results: list[PairResult]) -> str:
    lines = [
        "# Manual review sheet",
        "",
        "Mark each row after reading the analysis. `OK` means the item would be",
        "useful to a real candidate; `-` means it should have been dropped.",
        "",
        "| Pair | Set | Req. | Match TP/FP/FN | Gap TP/FP/FN | Raw fab. "
        "| Rewrite quality | Gap correctness | Verdict |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for item in results:
        if item.error:
            detail = item.error_detail.replace("|", "/")[:120]
            lines.append(
                f"| {item.id} | {item.set} | {item.requirements} | "
                f"error: {item.error} — {detail} | | | | | |"
            )
            continue
        lines.append(
            f"| {item.id} | {item.set} | {item.requirements} | "
            f"{item.match.tp}/{item.match.fp}/{item.match.fn} | "
            f"{item.gap.tp}/{item.gap.fp}/{item.gap.fn} | "
            f"{item.raw_fabrications if item.raw_fabrications is not None else 'n/a'} | "
            "`[ ]` | `[ ]` | `[ ]` |"
        )
    return "\n".join(lines) + "\n"


# ─── Entry point ─────────────────────────────────────────────────────────────

async def run(args: argparse.Namespace) -> int:
    pairs, rejections = load_dataset()
    wanted = {s.strip() for s in args.sets.split(",") if s.strip()}
    pairs = [p for p in pairs if p.set in wanted]
    if args.limit:
        pairs = pairs[: args.limit]

    inner, model = build_client(args.provider)
    client = CountingClient(inner)

    results: list[PairResult] = []
    for index, pair in enumerate(pairs):
        results.append(await run_pair(pair, client, args.runs, not args.no_raw))
        detail = f" ({results[-1].error_detail[:80]})" if results[-1].error else ""
        status = f"error {results[-1].error}{detail}" if results[-1].error else "ok"
        print(f"  {pair.id}: {status}")
        if args.pause and index < len(pairs) - 1:
            await asyncio.sleep(args.pause)

    rejection_results: list[tuple[str, str, bool]] = []
    for case in rejections:
        posting_text = case.job_path.read_text(encoding="utf-8")
        try:
            await run_analysis(
                cv_bytes(case.cv_path),
                f"{case.cv_path.stem}.docx",
                job_text=posting_text,
                llm_client=client,
            )
        except AnalysisError as exc:
            rejection_results.append(
                (case.id, exc.code, exc.code == case.expected_error)
            )
        else:
            rejection_results.append((case.id, "no_error", False))

    stats = summarise(results, args.runs)
    dev = summarise([r for r in results if r.set == "dev"], args.runs)
    holdout = summarise([r for r in results if r.set == "holdout"], args.runs)

    prompt_tokens = estimate_tokens(client.prompt_chars)
    output_tokens = estimate_tokens(client.output_chars)
    cost = estimate_cost_usd(prompt_tokens, output_tokens, args.price_in, args.price_out)

    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    out_dir = Path(args.out) if args.out else ROOT / "eval-results" / stamp
    out_dir.mkdir(parents=True, exist_ok=True)

    summary = "\n".join(
        [
            f"# Evaluation run {stamp}",
            "",
            f"- Provider: `{args.provider}` ({model})",
            f"- Runs per pair: {args.runs}",
            f"- Sets: {', '.join(sorted(wanted))}",
            f"- Estimated prompt / output tokens: {prompt_tokens} / {output_tokens}",
            f"- Estimated cost: ${cost:.4f}"
            + (" (lexical baseline makes no paid calls)" if args.provider == "lexical" else ""),
            "",
            format_summary("All scored pairs", stats),
            format_summary("Dev", dev),
            format_summary("Holdout", holdout),
            "### Listing-page rejection",
            "",
            "| Case | Observed | Correct |",
            "| --- | --- | --- |",
            *[
                f"| {case_id} | {observed} | {'yes' if ok else 'no'} |"
                for case_id, observed, ok in rejection_results
            ],
            "",
            "See `review.md` in this directory for the manual review sheet.",
            "",
        ]
    )
    (out_dir / "summary.md").write_text(summary, encoding="utf-8")
    (out_dir / "review.md").write_text(format_review(results), encoding="utf-8")
    (out_dir / "results.json").write_text(
        json.dumps(
            {
                "provider": args.provider,
                "model": model,
                "runs": args.runs,
                "summary": stats,
                "dev": dev,
                "holdout": holdout,
                "pairs": [r.__dict__ | {"match": r.match.__dict__, "gap": r.gap.__dict__}
                          for r in results],
                "rejections": [
                    {"id": i, "observed": o, "correct": c} for i, o, c in rejection_results
                ],
            },
            indent=2,
            default=str,
        ),
        encoding="utf-8",
    )

    print(summary)
    print(f"Wrote {out_dir}")
    return 0


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", default="lexical", choices=["lexical", "google"])
    parser.add_argument("--runs", type=int, default=1, help="repeats per pair")
    parser.add_argument("--sets", default="dev,holdout")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--out", default=None)
    parser.add_argument("--no-raw", action="store_true", help="skip raw fabrication check")
    parser.add_argument(
        "--pause", type=float, default=0.0, help="seconds to wait between pairs (rate limits)"
    )
    parser.add_argument("--price-in", type=float, default=0.0, help="USD per 1M input tokens")
    parser.add_argument("--price-out", type=float, default=0.0, help="USD per 1M output tokens")
    return parser.parse_args(argv)


if __name__ == "__main__":
    sys.exit(asyncio.run(run(parse_args(sys.argv[1:]))))
