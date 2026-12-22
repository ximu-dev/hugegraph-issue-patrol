"""Command-line interface matching Frozen Specification v1.2 command contracts."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence

from patrol.cache import PatrolCache
from patrol.collector import collect_online_backlog
from patrol.config import DEFAULT_MAX_EXPANDED_ITEMS, DEFAULT_STALE_DAYS, load_config
from patrol.dataset import (
    collect_stratified_historical_samples,
    export_annotation_csv,
    import_gold_from_csv,
    load_dataset_jsonl,
    write_snapshots_jsonl,
)
from patrol.evaluator import run_offline_evaluation, write_evaluation_report
from patrol.feedback import (
    RuleRegistry,
    create_rule_proposal,
    load_feedback_csv,
    render_simulated_feedback_report,
    replay_rule_proposal,
)
from patrol.github_client import GitHubReadOnlyClient
from patrol.llm import OpenAICompatibleLLMClient
from patrol.pipeline import classify_snapshot
from patrol.reporting import generate_patrol_report_and_feedback
from patrol.rules import load_ruleset
from patrol.schemas import (
    Feedback,
    LabeledSample,
    Prediction,
    RuleDefinition,
    Snapshot,
)

SUBCOMMANDS: frozenset[str] = frozenset(
    {
        "evaluate",
        "collect-samples",
        "import-gold",
        "simulate-feedback",
    }
)


def _cmd_online_patrol(args: argparse.Namespace) -> int:
    config = load_config(
        cache_dir=Path(args.cache_dir) if args.cache_dir else None,
        rules_path=Path(args.rules) if args.rules else None,
    )
    ruleset = load_ruleset(config.rules_path, allow_unapproved=False)
    cache = PatrolCache(config.cache_dir)

    prior_feedback: dict[int, Feedback] = {}
    if args.prior_feedback:
        fb_path = Path(args.prior_feedback)
        if fb_path.exists():
            for fb in load_feedback_csv(fb_path):
                if fb.action in ("confirm", "correct"):
                    prior_feedback[fb.issue_number] = fb

    with GitHubReadOnlyClient(
        token=config.github_token,
        timeout_seconds=config.request_timeout_seconds,
        max_retries=config.max_retries,
        allow_doc_repo=False,
    ) as gh:
        collection = collect_online_backlog(
            gh,
            repo=args.repo,
            limit=args.limit,
            stale_days=args.stale_days,
        )

    use_llm = not args.rules_only
    pairs: list[tuple[Snapshot, Prediction]] = []
    with OpenAICompatibleLLMClient(config) as llm_client:
        for snap in collection.snapshots:
            pred = classify_snapshot(
                snap,
                ruleset=ruleset,
                config=config,
                cache=cache,
                namespace="online",
                use_llm=use_llm,
                llm_client=llm_client if use_llm else None,
                prior_feedback=prior_feedback,
            )
            pairs.append((snap, pred))

    output_dir = Path(args.output_dir)
    report_path = output_dir / "report.md"
    feedback_csv_path = output_dir / "feedback.csv"
    summary = generate_patrol_report_and_feedback(
        repo=collection.repo,
        run_time=collection.run_time,
        cutoff_time=collection.cutoff_time,
        query_params=collection.query_params,
        pairs=pairs,
        report_path=report_path,
        feedback_csv_path=feedback_csv_path,
        prior_feedback=prior_feedback,
        max_expanded=args.max_expanded,
        pagination_complete=collection.pagination_complete,
        pagination_error=collection.pagination_error,
    )

    if args.save_snapshots:
        write_snapshots_jsonl(
            [LabeledSample(snapshot=s, gold=None) for s, _ in pairs],
            Path(args.save_snapshots),
        )

    print(
        f"Patrol completed for {collection.repo}: processed={summary.total_processed}, "
        f"LIKELY_FIXED={summary.likely_fixed_count}, NEEDS_INFO={summary.needs_info_count}, "
        f"VALID={summary.valid_count}, ABSTAIN={summary.abstain_count}, "
        f"incomplete={summary.incomplete_count}, expanded={summary.expanded_count}."
    )
    print(f"Generated: {report_path} and {feedback_csv_path}")
    return 0


def _cmd_evaluate(args: argparse.Namespace) -> int:
    dataset_path = Path(args.dataset)
    if not dataset_path.exists():
        print(f"ERROR: Dataset file not found: {dataset_path}", file=sys.stderr)
        return 2

    config = load_config(
        cache_dir=Path(args.cache_dir) if args.cache_dir else None,
        rules_path=Path(args.rules) if args.rules else None,
    )
    ruleset_r0 = load_ruleset(config.rules_path, allow_unapproved=False)
    ruleset_r1 = (
        load_ruleset(Path(args.rules_r1), allow_unapproved=False)
        if args.rules_r1
        else None
    )
    cache = PatrolCache(config.cache_dir)
    samples = load_dataset_jsonl(dataset_path)
    groups = [g.strip().upper() for g in args.groups.split(",") if g.strip()]

    # STRICTLY OFFLINE: GitHub client is never instantiated or called here.
    with OpenAICompatibleLLMClient(config) as llm_client:
        results, warnings = run_offline_evaluation(
            samples=samples,
            groups=groups,
            ruleset_r0=ruleset_r0,
            ruleset_r1=ruleset_r1,
            config=config,
            cache=cache,
            llm_client=llm_client,
        )

    output_path = Path(args.output)
    write_evaluation_report(
        dataset_path=dataset_path,
        samples=samples,
        results=results,
        integrity_warnings=warnings,
        config=config,
        output_path=output_path,
    )
    print(f"Offline evaluation completed for groups={groups} on {len(samples)} snapshots.")
    for grp, res in results.items():
        print(
            f"  Group {grp}: labeled={res.labeled_count}, "
            f"acc={res.full_sample_accuracy.format()}, "
            f"coverage={res.coverage.format()}, "
            f"llm_calls={res.actual_llm_calls}"
        )
    print(f"Generated: {output_path}")
    return 0


def _cmd_collect_samples(args: argparse.Namespace) -> int:
    if Path(args.output_snapshots).exists() or Path(args.output_csv).exists():
        print("Choose new --output-snapshots and --output-csv paths to protect existing data.",
              file=sys.stderr)
        return 2
    config = load_config()
    with GitHubReadOnlyClient(
        token=config.github_token,
        timeout_seconds=config.request_timeout_seconds,
        max_retries=config.max_retries,
        allow_doc_repo=False,
    ) as gh:
        stratified = collect_stratified_historical_samples(
            gh,
            repo=args.repo,
            target_count=args.limit,
        )

    samples = [LabeledSample(snapshot=snap, gold=None) for _, snap in stratified]
    snapshots_path = Path(args.output_snapshots)
    csv_path = Path(args.output_csv)
    write_snapshots_jsonl(samples, snapshots_path)
    export_annotation_csv(stratified, csv_path)

    print(
        f"Collected {len(stratified)} real historical snapshots from {args.repo} "
        f"(zero Gold answers fabricated)."
    )
    print(f"Snapshots saved to: {snapshots_path}")
    print(f"Annotation spreadsheet saved to: {csv_path}")
    return 0


def _cmd_import_gold(args: argparse.Namespace) -> int:
    total, labeled, excluded = import_gold_from_csv(
        snapshots_jsonl_path=Path(args.snapshots),
        csv_path=Path(args.csv),
        output_jsonl_path=Path(args.output),
    )
    print(
        f"Imported Gold annotations into {args.output}: "
        f"total={total}, labeled={labeled}, excluded={excluded}, "
        f"unlabeled={total - labeled - excluded}."
    )
    return 0


def _cmd_simulate_feedback(args: argparse.Namespace) -> int:
    fixture_path = Path(args.fixture)
    if not fixture_path.exists():
        print(f"ERROR: Fixture file not found: {fixture_path}", file=sys.stderr)
        return 2

    raw = json.loads(fixture_path.read_text(encoding="utf-8"))
    samples = [LabeledSample.model_validate(item) for item in raw["samples"]]
    feedback_rec = Feedback.model_validate(raw["simulated_feedback"])
    if feedback_rec.source != "simulated":
        raise ValueError("Demo fixture feedback must explicitly set source='simulated'")
    candidate_rule = RuleDefinition.model_validate(raw["candidate_rule"])
    base_rules_path = Path(args.rules) if args.rules else Path(raw.get("base_rules", "rules/r0.yaml"))

    config = load_config(
        cache_dir=Path(args.cache_dir) if args.cache_dir else Path(".patrol_cache/sim_demo"),
        rules_path=base_rules_path,
    )
    cache = PatrolCache(config.cache_dir)
    # Isolate each run. Never remove an existing user-selected directory.
    state_root = Path(args.state_dir)
    state_root.mkdir(parents=True, exist_ok=True)
    state_dir = Path(tempfile.mkdtemp(prefix="run-", dir=state_root))
    registry = RuleRegistry(state_dir=state_dir, initial_active_path=base_rules_path)
    active_ruleset = registry.get_active_ruleset()

    proposal, candidate_ruleset = create_rule_proposal(
        base_ruleset=active_ruleset,
        candidate_rule=candidate_rule,
        source_feedback=[feedback_rec],
        new_version=str(raw.get("candidate_version", "r0.2-sim")),
        scope=str(raw.get("scope", "Simulated demo scope")),
    )
    registry.save_candidate(candidate_ruleset)

    # Verify candidate rule has NOT changed the active version prior to approval.
    active_before_approval = registry.get_active_ruleset().version
    assert active_before_approval == active_ruleset.version

    proposal, per_sample = replay_rule_proposal(
        proposal=proposal,
        active_ruleset=active_ruleset,
        candidate_ruleset=candidate_ruleset,
        samples=samples,
        config=config,
        cache=cache,
        use_llm=False,
        trigger_issue_numbers=[feedback_rec.issue_number],
    )

    approved_proposal, approved_ruleset = registry.approve_proposal(
        proposal=proposal,
        candidate_ruleset=candidate_ruleset,
        expected_content_hash=proposal.content_hash,
        approver=str(raw.get("demo_approver", "simulated-maintainer-demo")),
        approved_at=datetime.now(timezone.utc),
    )
    active_after_approval = registry.get_active_ruleset().version
    assert active_after_approval == approved_ruleset.version

    rolled_back = registry.rollback()
    active_after_rollback = rolled_back.version
    assert active_after_rollback == active_before_approval

    output_path = Path(args.output)
    render_simulated_feedback_report(
        proposal=approved_proposal,
        feedback_record=feedback_rec,
        active_before_approval=active_before_approval,
        active_after_approval=active_after_approval,
        active_after_rollback=active_after_rollback,
        per_sample=per_sample,
        output_path=output_path,
    )
    print(
        f"[SIMULATED FEEDBACK DEMO] Completed: pre-approval={active_before_approval}, "
        f"approved={active_after_approval}, rolled-back={active_after_rollback}."
    )
    print(f"Generated: {output_path}")
    return 0


def _build_online_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m patrol",
        description="Read-only Apache HugeGraph issue backlog patrol (Demo v1.2).",
    )
    parser.add_argument(
        "--repo",
        default="apache/hugegraph",
        help="Target GitHub repository in owner/name format (default: apache/hugegraph).",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=50,
        help="Maximum filtered open stale issues to inspect (default: 50).",
    )
    parser.add_argument(
        "--stale-days",
        type=int,
        default=DEFAULT_STALE_DAYS,
        help="Calendar days before patrol UTC midnight cutoff (default: 90).",
    )
    parser.add_argument(
        "--max-expanded",
        type=int,
        default=DEFAULT_MAX_EXPANDED_ITEMS,
        help="Maximum priority recommendations expanded in report.md (default: 10).",
    )
    parser.add_argument(
        "--output-dir",
        default=".",
        help="Output directory for report.md and feedback.csv (default: current directory).",
    )
    parser.add_argument(
        "--rules",
        default=None,
        help="Path to approved rules YAML file (default: rules/r0.yaml).",
    )
    parser.add_argument(
        "--cache-dir",
        default=None,
        help="Cache directory path (default: .patrol_cache).",
    )
    parser.add_argument(
        "--prior-feedback",
        default=None,
        help="Optional prior feedback CSV to suppress confirmed items or preserve corrections.",
    )
    parser.add_argument(
        "--rules-only",
        action="store_true",
        help="Run deterministic rules only without calling LLM.",
    )
    parser.add_argument(
        "--save-snapshots",
        default=None,
        help="Optional path to save collected online snapshots as JSONL.",
    )
    return parser


def _build_subcommand_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m patrol",
        description="HugeGraph Issue Backlog Patrol CLI (Demo v1.2).",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    # evaluate
    eval_p = subparsers.add_parser(
        "evaluate",
        help="Run offline historical replay evaluation on labeled snapshots (no GitHub API calls).",
    )
    eval_p.add_argument(
        "--dataset",
        required=True,
        help="Path to historical snapshot JSONL dataset (e.g. data/demo.jsonl).",
    )
    eval_p.add_argument(
        "--groups",
        default="A,B",
        help="Comma-separated evaluation groups (default: A,B).",
    )
    eval_p.add_argument(
        "--rules",
        default=None,
        help="Path to baseline ruleset R0 YAML (default: rules/r0.yaml).",
    )
    eval_p.add_argument(
        "--rules-r1",
        default=None,
        help="Optional path to approved real-feedback ruleset R1 YAML (only for formal Group C).",
    )
    eval_p.add_argument(
        "--cache-dir",
        default=None,
        help="Cache directory path (default: .patrol_cache).",
    )
    eval_p.add_argument(
        "--output",
        default="evaluation.md",
        help="Output Markdown report path (default: evaluation.md).",
    )

    # collect-samples
    col_p = subparsers.add_parser(
        "collect-samples",
        help="Collect real stratified historical snapshots and export blank annotation CSV.",
    )
    col_p.add_argument("--repo", default="apache/hugegraph")
    col_p.add_argument("--limit", type=int, default=40)
    col_p.add_argument("--output-snapshots", default="data/demo_snapshots.jsonl")
    col_p.add_argument("--output-csv", default="data/annotation_sheet.csv")

    # import-gold
    imp_p = subparsers.add_parser(
        "import-gold",
        help="Merge manually annotated Gold CSV rows with frozen snapshots into demo.jsonl.",
    )
    imp_p.add_argument("--snapshots", default="data/demo_snapshots.jsonl")
    imp_p.add_argument("--csv", default="data/annotation_sheet.csv")
    imp_p.add_argument("--output", default="data/demo.jsonl")

    # simulate-feedback
    sim_p = subparsers.add_parser(
        "simulate-feedback",
        help="Demonstrate simulated feedback -> candidate rule -> replay -> approval & rollback.",
    )
    sim_p.add_argument(
        "--fixture",
        default="data/fixtures/simulated_feedback_demo.json",
        help="Path to explicitly labeled simulated feedback fixture JSON.",
    )
    sim_p.add_argument("--rules", default=None)
    sim_p.add_argument("--cache-dir", default=None)
    sim_p.add_argument("--state-dir", default=".patrol_cache/sim_rule_registry")
    sim_p.add_argument(
        "--reset-state",
        action="store_true",
        default=False,
        help="Compatibility flag. Each run already starts in a fresh subdirectory.",
    )
    sim_p.add_argument("--output", default="simulated_feedback_report.md")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint supporting both `python -m patrol --repo ...` and subcommands."""
    raw_args = list(sys.argv[1:] if argv is None else argv)
    if raw_args and raw_args[0] in SUBCOMMANDS:
        parser = _build_subcommand_parser()
        args = parser.parse_args(raw_args)
        if args.command == "evaluate":
            return _cmd_evaluate(args)
        if args.command == "collect-samples":
            return _cmd_collect_samples(args)
        if args.command == "import-gold":
            return _cmd_import_gold(args)
        if args.command == "simulate-feedback":
            return _cmd_simulate_feedback(args)
        return 2

    parser = _build_online_parser()
    args = parser.parse_args(raw_args)
    return _cmd_online_patrol(args)
