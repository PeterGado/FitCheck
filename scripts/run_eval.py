"""Run the evaluation set through the real analysis pipeline and score it.

Usage:
    python -m scripts.run_eval --provider lexical
    python -m scripts.run_eval --provider google --runs 3

The `lexical` provider is a deterministic keyword baseline bundled with the
harness. `google` calls the configured provider and needs FITCHECK_LLM_API_KEY.

A session can be stopped at any point (`--budget`) and resumed (`--resume`) from
the same `--out` directory, which is how a 3-run comparison gets collected on a
free tier whose daily quota will not cover it in one go.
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

# Model calls per attempt: extract the posting, then analyse the CV.
CALLS_PER_RUN = 2
# Model calls for the raw (pre-verification) fabrication check.
CALLS_PER_RAW = 2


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
    """Wraps a client to record call count and prompt/output sizes."""

    def __init__(self, inner):
        self.inner = inner
        self.calls = 0
        self.prompt_chars = 0
        self.output_chars = 0

    async def generate(self, system: str, user: str, schema: type):
        # Counted before the await: a call that fails still spends quota.
        self.calls += 1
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
    run_count: int = 0
    consistent: bool = True
    error: str | None = None
    error_detail: str = ""


@dataclass
class RunRecord:
    """One pass over one pair, kept so runs can be merged across sessions."""

    matched: list[str]
    gaps: list[str]
    latency_ms: float
    delivered_fabrications: int
    match: Counts
    gap: Counts

    def as_dict(self) -> dict:
        return {
            "matched": self.matched,
            "gaps": self.gaps,
            "latency_ms": round(self.latency_ms, 1),
            "delivered_fabrications": self.delivered_fabrications,
            "match": {"tp": self.match.tp, "fp": self.match.fp, "fn": self.match.fn},
            "gap": {"tp": self.gap.tp, "fp": self.gap.fp, "fn": self.gap.fn},
        }

    @classmethod
    def from_dict(cls, data: dict) -> RunRecord:
        return cls(
            matched=list(data["matched"]),
            gaps=list(data["gaps"]),
            latency_ms=float(data["latency_ms"]),
            delivered_fabrications=int(data["delivered_fabrications"]),
            match=Counts(**data["match"]),
            gap=Counts(**data["gap"]),
        )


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


async def measure_run(
    pair: Pair,
    client,
    blob: bytes,
    posting_text: str,
    cv_text: str,
    requirements: list[str],
) -> RunRecord:
    """One analysis pass, scored. Raises AnalysisError like the pipeline does."""
    started = time.perf_counter()
    analysis = await run_analysis(
        blob,
        f"{pair.cv_path.stem}.docx",
        job_text=posting_text,
        llm_client=client,
    )
    latency_ms = (time.perf_counter() - started) * 1000
    matched = [m.requirement for m in analysis.matched]
    return RunRecord(
        matched=matched,
        gaps=[g.requirement for g in analysis.gaps],
        latency_ms=latency_ms,
        delivered_fabrications=count_fabrications(analysis, cv_text),
        match=score_requirements(pair.expected_matched, matched),
        gap=score_requirements(
            expected_gaps(requirements, pair.expected_matched),
            [g.requirement for g in analysis.gaps],
        ),
    )


def pair_result(pair: Pair, entry: dict, requirements: list[str]) -> PairResult:
    """Fold one pair's recorded runs into the shape the report uses.

    Precision/recall come from the **last** recorded run, so the numbers stay
    comparable with earlier single-run results; every run feeds consistency.
    """
    runs = [RunRecord.from_dict(item) for item in entry.get("runs", [])]
    result = PairResult(
        id=pair.id,
        set=pair.set,
        requirements=len(requirements),
        raw_fabrications=entry.get("raw_fabrications"),
        run_count=len(runs),
        error=entry.get("error"),
        error_detail=entry.get("error_detail", ""),
    )
    if not runs:
        return result
    result.delivered_fabrications = sum(item.delivered_fabrications for item in runs)
    result.latency_ms = statistics.fmean([item.latency_ms for item in runs])
    result.match = runs[-1].match
    result.gap = runs[-1].gap
    result.consistent = len({frozenset(item.matched) for item in runs}) == 1
    return result


# ─── Session state (resumable) ───────────────────────────────────────────────

def new_state(provider: str, model: str, runs_target: int) -> dict:
    return {
        "provider": provider,
        "model": model,
        "runs_target": runs_target,
        "sessions": [],
        "pairs": {},
        "rejections": {},
    }


def load_state(path: Path) -> dict | None:
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def save_state(out_dir: Path, state: dict) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "state.json").write_text(json.dumps(state, indent=2), encoding="utf-8")


def pair_entry(state: dict, pair_id: str) -> dict:
    return state["pairs"].setdefault(
        pair_id,
        {"runs": [], "raw_fabrications": None, "raw_done": False, "error": None,
         "error_detail": ""},
    )


# ─── Reporting ───────────────────────────────────────────────────────────────

def _pct(value: float) -> str:
    return f"{value * 100:.1f}%"


def summarise(results: list[PairResult], runs: int = 1) -> dict[str, float | int | None]:
    ok = [r for r in results if r.error is None and r.run_count > 0]
    match = Counts()
    gap = Counts()
    for item in ok:
        match.add(item.match)
        gap.add(item.gap)
    latencies = [item.latency_ms for item in ok]
    multi = [r for r in ok if r.run_count >= 2]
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
        "runs_min": min((i.run_count for i in ok), default=0),
        "runs_max": max((i.run_count for i in ok), default=0),
        # Agreement needs at least two runs of the same pair.
        "consistent": sum(1 for i in multi if i.consistent) if multi else None,
        "consistent_of": len(multi),
        "latency_mean_ms": statistics.fmean(latencies) if latencies else 0.0,
        "latency_p95_ms": percentile(latencies, 0.95),
    }


def format_summary(title: str, stats: dict[str, float | int | None]) -> str:
    consistent = stats["consistent"]
    consistent_text = (
        "not measured (single run)"
        if consistent is None
        else f"{consistent} / {stats['consistent_of']} pairs run 2+ times"
    )
    return "\n".join(
        [
            f"### {title}",
            "",
            "| Metric | Value |",
            "| --- | --- |",
            f"| Pairs scored / errors | {stats['scored']} / {stats['errors']} |",
            f"| Runs recorded per pair (min / max) | "
            f"{stats['runs_min']} / {stats['runs_max']} |",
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
        "| Pair | Set | Req. | Runs | Match TP/FP/FN | Gap TP/FP/FN | Raw fab. "
        "| Rewrite quality | Gap correctness | Verdict |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for item in results:
        if item.error:
            detail = item.error_detail.replace("|", "/")[:120]
            lines.append(
                f"| {item.id} | {item.set} | {item.requirements} | {item.run_count} | "
                f"error: {item.error} — {detail} | | | | | |"
            )
            continue
        lines.append(
            f"| {item.id} | {item.set} | {item.requirements} | {item.run_count} | "
            f"{item.match.tp}/{item.match.fp}/{item.match.fn} | "
            f"{item.gap.tp}/{item.gap.fp}/{item.gap.fn} | "
            f"{item.raw_fabrications if item.raw_fabrications is not None else 'n/a'} | "
            "`[ ]` | `[ ]` | `[ ]` |"
        )
    return "\n".join(lines) + "\n"


# ─── Entry point ─────────────────────────────────────────────────────────────

def _prepare_state(args: argparse.Namespace, model: str, out_dir: Path) -> dict:
    """Load the state to continue, or check that a fresh session may start."""
    if not args.resume:
        state = new_state(args.provider, model, args.runs)
        save_state(out_dir, state)
        return state

    state = load_state(out_dir / "state.json")
    if state is None:
        raise SystemExit(f"no state.json in {out_dir}; run without --resume first")
    if state["provider"] != args.provider or state["model"] != model:
        raise SystemExit(
            f"that directory holds {state['provider']}/{state['model']}, not "
            f"{args.provider}/{model}; use a fresh --out to avoid mixing models"
        )
    if args.runs != state["runs_target"]:
        raise SystemExit(
            f"--runs {args.runs} conflicts with the {state['runs_target']} runs "
            "already being collected there"
        )
    return state


async def run(args: argparse.Namespace) -> int:
    pairs, rejections = load_dataset()
    wanted = {s.strip() for s in args.sets.split(",") if s.strip()}
    pairs = [p for p in pairs if p.set in wanted]
    if args.limit:
        pairs = pairs[: args.limit]

    inner, model = build_client(args.provider)
    client = CountingClient(inner)

    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    if args.resume and not args.out:
        raise SystemExit("--resume needs --out DIR (the directory of an earlier session)")
    out_dir = Path(args.out) if args.out else ROOT / "eval-results" / stamp
    state = _prepare_state(args, model, out_dir)

    def remaining() -> float:
        return float("inf") if args.budget <= 0 else max(0, args.budget - client.calls)

    session = {"started": stamp, "calls": 0, "stopped": None}
    consecutive_errors = 0
    requirements_by_pair: dict[str, list[str]] = {}

    for pair in pairs:
        posting_text = pair.job_path.read_text(encoding="utf-8")
        requirements = parse_requirements(posting_text)
        requirements_by_pair[pair.id] = requirements
        entry = pair_entry(state, pair.id)

        needed = max(0, state["runs_target"] - len(entry["runs"]))
        needs_raw = not args.no_raw and not entry["raw_done"]
        if needed == 0 and not needs_raw:
            print(f"  {pair.id}: cached ({len(entry['runs'])} runs)")
            continue
        if remaining() < CALLS_PER_RUN:
            session["stopped"] = "budget"
            break

        cv_text = pair.cv_path.read_text(encoding="utf-8")
        blob = cv_bytes(pair.cv_path)

        while needed > 0 and remaining() >= CALLS_PER_RUN:
            try:
                record = await measure_run(
                    pair, client, blob, posting_text, cv_text, requirements
                )
            except AnalysisError as exc:
                entry["error"] = exc.code
                entry["error_detail"] = str(exc)[:300]
                save_state(out_dir, state)
                print(f"  {pair.id}: error {exc.code}")
                consecutive_errors += 1
                break
            consecutive_errors = 0
            entry["runs"].append(record.as_dict())
            entry["error"] = None
            entry["error_detail"] = ""
            save_state(out_dir, state)
            needed -= 1
            print(f"  {pair.id}: run {len(entry['runs'])}/{state['runs_target']} ok")
            if args.pause:
                await asyncio.sleep(args.pause)

        if consecutive_errors >= 2:
            session["stopped"] = "repeated errors (likely quota)"
            break
        if remaining() < CALLS_PER_RUN:
            session["stopped"] = "budget"
            break

        if needs_raw and remaining() >= CALLS_PER_RAW:
            raw = await raw_analysis(client, posting_text, cv_text)
            entry["raw_fabrications"] = None if raw is None else count_fabrications(raw, cv_text)
            entry["raw_done"] = True
            save_state(out_dir, state)

    if session["stopped"] is None:
        for case in rejections:
            if case.id in state["rejections"]:
                continue
            if remaining() < 1:
                session["stopped"] = "budget"
                break
            posting_text = case.job_path.read_text(encoding="utf-8")
            try:
                await run_analysis(
                    cv_bytes(case.cv_path),
                    f"{case.cv_path.stem}.docx",
                    job_text=posting_text,
                    llm_client=client,
                )
            except AnalysisError as exc:
                observed = exc.code
            else:
                observed = "no_error"
            state["rejections"][case.id] = {
                "observed": observed,
                "correct": observed == case.expected_error,
            }
            save_state(out_dir, state)

    results = [
        pair_result(pair, state["pairs"].get(pair.id, {}), requirements_by_pair.get(pair.id, []))
        for pair in pairs
    ]
    rejection_results = [
        (case_id, item["observed"], item["correct"])
        for case_id, item in state["rejections"].items()
    ]

    stats = summarise(results, state["runs_target"])
    dev = summarise([r for r in results if r.set == "dev"], state["runs_target"])
    holdout = summarise([r for r in results if r.set == "holdout"], state["runs_target"])

    prompt_tokens = estimate_tokens(client.prompt_chars)
    output_tokens = estimate_tokens(client.output_chars)
    cost = estimate_cost_usd(prompt_tokens, output_tokens, args.price_in, args.price_out)

    session["calls"] = client.calls
    state["sessions"].append(session)
    save_state(out_dir, state)

    incomplete = [
        r.id for r in results
        if r.run_count < state["runs_target"] or (not args.no_raw and r.raw_fabrications is None)
    ]

    summary = "\n".join(
        [
            f"# Evaluation run {stamp}",
            "",
            f"- Provider: `{args.provider}` ({model})",
            f"- Runs per pair, target: {state['runs_target']}",
            f"- Sessions so far: {len(state['sessions'])} "
            f"({', '.join(s['started'] for s in state['sessions'])})",
            f"- Calls this session: {client.calls}",
            f"- Sets: {', '.join(sorted(wanted))}",
            f"- Estimated prompt / output tokens: {prompt_tokens} / {output_tokens}",
            f"- Estimated cost: ${cost:.4f}"
            + (" (lexical baseline makes no paid calls)" if args.provider == "lexical" else ""),
            "",
            f"- Incomplete pairs: {len(incomplete)}"
            + (f" ({', '.join(incomplete[:8])}{'…' if len(incomplete) > 8 else ''})"
               if incomplete else ""),
            f"- Stopped: {session['stopped'] or 'not stopped'}",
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
                "runs_target": state["runs_target"],
                "sessions": state["sessions"],
                "summary": stats,
                "dev": dev,
                "holdout": holdout,
                "pairs": [
                    r.__dict__ | {"match": r.match.__dict__, "gap": r.gap.__dict__}
                    for r in results
                ],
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
    if incomplete:
        print(
            f"{len(incomplete)} pair(s) still below {state['runs_target']} runs. "
            "Continue with the same command plus "
            f"--resume --out {out_dir}"
        )
    return 0


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", default="lexical", choices=["lexical", "google"])
    parser.add_argument("--runs", type=int, default=1, help="total repeats per pair")
    parser.add_argument("--sets", default="dev,holdout")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--out", default=None)
    parser.add_argument("--no-raw", action="store_true", help="skip raw fabrication check")
    parser.add_argument(
        "--pause", type=float, default=0.0, help="seconds to wait between pairs (rate limits)"
    )
    parser.add_argument(
        "--budget",
        type=int,
        default=0,
        help="model calls allowed this session (0 = unlimited); stops cleanly",
    )
    parser.add_argument(
        "--resume", action="store_true", help="continue the state in --out instead of starting over"
    )
    parser.add_argument("--price-in", type=float, default=0.0, help="USD per 1M input tokens")
    parser.add_argument("--price-out", type=float, default=0.0, help="USD per 1M output tokens")
    return parser.parse_args(argv)


if __name__ == "__main__":
    sys.exit(asyncio.run(run(parse_args(sys.argv[1:]))))
