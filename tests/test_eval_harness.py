"""Tests for the evaluation harness and dataset.

The harness itself is not part of the request path, but its scoring must be
correct or every phase after it is measured against nonsense.
"""

import asyncio
import json

import pytest

from app.schemas.analysis import Analysis, MatchedRequirement
from scripts.eval_scoring import (
    Counts,
    content_tokens,
    estimate_cost_usd,
    estimate_tokens,
    expected_gaps,
    normalise,
    parse_optional_requirements,
    parse_requirements,
    percentile,
    same_requirement,
    score_requirements,
)
from scripts.lexical_client import LexicalClient
from scripts.run_eval import (
    EVAL_DIR,
    Pair,
    RunRecord,
    count_fabrications,
    cv_bytes,
    load_dataset,
    load_state,
    pair_result,
    parse_args,
    run,
)

PAIRS_FILE = EVAL_DIR / "pairs.json"


# ─── Dataset integrity ──────────────────────────────────────────────────────

def test_dataset_loads_with_both_sets():
    pairs, rejections = load_dataset()
    assert len(pairs) >= 20
    assert {p.set for p in pairs} == {"dev", "holdout"}
    assert len(rejections) >= 1


def test_pair_ids_are_unique():
    pairs, rejections = load_dataset()
    ids = [p.id for p in pairs] + [r.id for r in rejections]
    assert len(ids) == len(set(ids))


def test_pair_files_exist_and_are_non_empty():
    pairs, rejections = load_dataset()
    for item in [*pairs, *rejections]:
        assert item.cv_path.is_file(), item.cv_path
        assert item.job_path.is_file(), item.job_path
        assert item.cv_path.read_text(encoding="utf-8").strip()
        assert item.job_path.read_text(encoding="utf-8").strip()


def test_expected_matches_are_real_requirements():
    """Every label must quote a requirement that exists in its posting."""
    pairs, _ = load_dataset()
    for pair in pairs:
        requirements = parse_requirements(pair.job_path.read_text(encoding="utf-8"))
        assert requirements, f"{pair.id}: no requirements parsed from posting"
        for label in pair.expected_matched:
            assert any(
                same_requirement(label, req) for req in requirements
            ), f"{pair.id}: label not in posting: {label!r}"


def test_rejections_expect_listing_errors():
    _, rejections = load_dataset()
    assert rejections
    assert all(r.expected_error == "not_single_posting" for r in rejections)


def test_pairs_json_is_valid_and_versioned():
    data = json.loads(PAIRS_FILE.read_text(encoding="utf-8"))
    assert data["version"] == 1
    assert isinstance(data["pairs"], list)


def test_dataset_contains_negation_pairs():
    """Keyword overlap alone must not be enough to score perfect precision."""
    pairs, _ = load_dataset()
    assert any("negation" in p.id for p in pairs)


# ─── Scoring helpers ────────────────────────────────────────────────────────

def test_normalise_collapses_whitespace():
    assert normalise("  A   B \n") == "a b"


def test_content_tokens_drops_stopwords_and_trailing_punctuation():
    tokens = content_tokens("Strong production Python experience.")
    assert "python" in tokens
    assert "production" in tokens
    assert "experience" not in tokens
    assert "strong" not in tokens


def test_content_tokens_stems_plurals():
    assert content_tokens("APIs") == content_tokens("API")


def test_parse_requirements_returns_bullets():
    posting = "Role\n\nRequirements\nFirst thing.\nSecond thing.\n\nNice to have\nThird."
    assert parse_requirements(posting) == ["First thing.", "Second thing.", "Third."]


def test_parse_optional_requirements_only_nice_to_have():
    posting = "Role\n\nRequirements\nMust.\n\nNice to have\nOptional."
    assert parse_optional_requirements(posting) == ["Optional."]


def test_parse_requirements_missing_heading_is_empty():
    assert parse_requirements("No sections here.") == []


def test_same_requirement_tolerates_rewording():
    assert same_requirement(
        "Strong production Python experience.",
        "Strong production Python experience",
    )
    assert same_requirement("SQL", "Confident writing SQL against a warehouse")
    assert not same_requirement("SQL", "Kubernetes in production")


def test_score_requirements_counts_tp_fp_fn():
    counts = score_requirements(["SQL", "Excel"], ["SQL", "Tableau"])
    assert (counts.tp, counts.fp, counts.fn) == (1, 1, 1)


def test_score_requirements_matches_duplicates_only_once():
    counts = score_requirements(["SQL"], ["SQL", "SQL"])
    assert (counts.tp, counts.fp, counts.fn) == (1, 1, 0)


def test_counts_handles_no_predictions_and_no_truth():
    # Nothing expected and nothing predicted is a perfect result.
    empty = Counts()
    assert (empty.precision, empty.recall, empty.f1) == (1.0, 1.0, 1.0)


def test_counts_penalises_predictions_with_empty_truth():
    counts = Counts(tp=0, fp=3, fn=0)
    assert counts.precision == 0.0
    assert counts.recall == 1.0
    assert counts.f1 == 0.0


def test_expected_gaps_is_complement_of_matched():
    requirements = ["SQL", "Excel", "Tableau"]
    assert expected_gaps(requirements, ["SQL"]) == ["Excel", "Tableau"]


def test_percentile_nearest_rank():
    assert percentile([10, 20, 30, 40], 0.95) == 40
    assert percentile([5], 0.5) == 5
    assert percentile([], 0.95) == 0.0


def test_cost_estimate_uses_token_prices():
    # 1M prompt tokens at $1, 1M output at $2
    assert estimate_cost_usd(1_000_000, 1_000_000, 1.0, 2.0) == pytest.approx(3.0)
    assert estimate_tokens(4) == 1


# ─── Fabrication measurement ────────────────────────────────────────────────

def test_count_fabrications_detects_invented_quote():
    cv = "Built APIs in Python for three years."
    analysis = Analysis(
        matched=[MatchedRequirement(requirement="Go", evidence_quote="Led a Go rewrite")]
    )
    assert count_fabrications(analysis, cv) == 1


def test_count_fabrications_accepts_real_quote():
    cv = "Built APIs in Python for three years."
    analysis = Analysis(
        matched=[MatchedRequirement(requirement="Python", evidence_quote="Built APIs in Python")]
    )
    assert count_fabrications(analysis, cv) == 0


# ─── Baseline client ────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_lexical_client_produces_valid_analysis_with_real_quotes():
    from app.schemas.analysis import Analysis as AnalysisModel
    from app.schemas.job import JobPosting
    from app.services.analyzer import _build_analysis_prompt, _load_prompt
    from app.services.cv_parser import parse_cv

    posting_text = (EVAL_DIR / "postings" / "job02_data_analyst.txt").read_text(encoding="utf-8")
    cv_text = parse_cv(
        cv_bytes(EVAL_DIR / "cvs" / "cv02_data_analyst.txt"), "cv.docx"
    )["text"]

    client = LexicalClient()
    posting = await client.generate(
        _load_prompt("extract_job.txt"),
        f"<job_posting>\n{posting_text}\n</job_posting>",
        JobPosting,
    )
    analysis = await client.generate(
        _build_analysis_prompt(cv_text, posting),
        "Return the analysis as JSON.",
        AnalysisModel,
    )

    assert posting.requirements
    assert analysis.matched, "baseline should match the obvious CV"
    assert count_fabrications(analysis, cv_text) == 0


# ─── Resumable sessions (free-tier split runs) ──────────────────────────────

def _pair(pair_id: str = "p1") -> Pair:
    return Pair(
        id=pair_id,
        set="dev",
        cv_path=EVAL_DIR / "cvs" / "cv01_backend.txt",
        job_path=EVAL_DIR / "postings" / "job01_backend_python.txt",
        expected_matched=[],
    )


def _record(matched: list[str]) -> dict:
    return RunRecord(
        matched=matched,
        gaps=[],
        latency_ms=10.0,
        delivered_fabrications=0,
        match=Counts(tp=1, fp=0, fn=0),
        gap=Counts(tp=1, fp=0, fn=0),
    ).as_dict()


def test_pair_result_pools_runs_for_consistency():
    agreeing = pair_result(
        _pair(), {"runs": [_record(["SQL"]), _record(["SQL"])]}, ["SQL"]
    )
    assert agreeing.run_count == 2
    assert agreeing.consistent is True

    disagreeing = pair_result(
        _pair(), {"runs": [_record(["SQL"]), _record(["SQL", "Excel"])]}, ["SQL", "Excel"]
    )
    assert disagreeing.run_count == 2
    assert disagreeing.consistent is False


def test_budget_stops_a_session_and_resume_finishes_it(tmp_path, capsys):
    base = [
        "--provider", "lexical", "--runs", "3", "--limit", "2", "--out", str(tmp_path)
    ]

    # Three calls is enough for one run (two calls) and nothing else.
    assert asyncio.run(run(parse_args([*base, "--budget", "3"]))) == 0
    first = load_state(tmp_path / "state.json")
    assert first["sessions"][0]["stopped"] == "budget"
    assert [len(entry["runs"]) for entry in first["pairs"].values()] == [1]

    assert asyncio.run(run(parse_args([*base, "--budget", "100", "--resume"]))) == 0
    merged = load_state(tmp_path / "state.json")

    assert len(merged["sessions"]) == 2
    assert all(len(entry["runs"]) == 3 for entry in merged["pairs"].values())
    assert merged["rejections"], "rejection cases run once the pairs are done"
    # The first session's run was reused, not repeated: 2 pairs x 3 runs x 2
    # calls, minus the 2 calls already spent, plus 2 raw-check calls per pair.
    assert merged["sessions"][1]["calls"] == (2 * 3 * 2 - 2) + (2 * 2)
    capsys.readouterr()


def test_resume_refuses_a_different_run_target(tmp_path, capsys):
    base = [
        "--provider", "lexical", "--runs", "2", "--limit", "1", "--out", str(tmp_path)
    ]
    assert asyncio.run(run(parse_args(base))) == 0

    with pytest.raises(SystemExit):
        asyncio.run(run(parse_args([*base, "--runs", "3", "--resume"])))
    capsys.readouterr()
