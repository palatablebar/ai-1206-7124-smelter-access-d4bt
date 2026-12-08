"""Command-line interface for smelter_furnace_rag."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Sequence

from smelter_furnace_rag.smelter_wal_db import load_json_file, project_root
from smelter_furnace_rag.smelter_workflow import SmelterWorkflow


def build_parser() -> argparse.ArgumentParser:
    """Build argument parser supporting demo, degraded, ask, edition, and eval subcommands."""
    parser = argparse.ArgumentParser(
        prog="python3 -m smelter_furnace_rag.cli",
        description="Copper flash smelter SOP dialog RAG, workshop ACL, and edition governance CLI",
    )
    parser.add_argument("--db", help="Path to SQLite WAL database file")
    parser.add_argument("--policy", help="Path to smelter RAG policy JSON file")
    parser.add_argument("--seed", help="Path to flash furnace SOP seed JSON file")

    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("demo", help="Run standard multi-turn flash smelter RAG demonstration")
    subparsers.add_parser("degraded", help="Run dirty-text, ACL block, cycle/expiry, RRF, and OOD checks")

    ask_parser = subparsers.add_parser("ask", help="Execute multi-turn RAG ask pipeline")
    ask_parser.add_argument("--input", help="Path to JSON payload containing turns/dialog, role, zone")
    ask_parser.add_argument("--question", default="1#闪速炉冰铜品位65.0%与氧料比188 Nm3/t如何控制？", help="Inline question text")
    ask_parser.add_argument("--role", default="smelter_control", help="Workshop operator role")
    ask_parser.add_argument("--zone", default="zone_flash_furnace", help="Workshop zone identifier")
    ask_parser.add_argument("--operator-id", default="cli_foreman", help="Operator identifier")
    ask_parser.add_argument("--query-utc", default=None, help="ISO-8601 UTC query timestamp")
    ask_parser.add_argument("--top-k", type=int, default=5, help="Maximum retrieved clauses")

    maint_parser = subparsers.add_parser(
        "maintenance",
        help="Issue a contractor-safe maintenance checklist with step-level secret isolation",
    )
    maint_parser.add_argument("--input", help="Path to JSON payload containing turns/dialog")
    maint_parser.add_argument(
        "--question",
        default="外协检修上升烟道与精矿喷嘴，公开隔离步骤怎么做？保密配料怎么掺配？",
        help="Inline mixed public/secret maintenance question",
    )
    maint_parser.add_argument("--role", default="external_contractor", help="Workshop operator role")
    maint_parser.add_argument("--zone", default="zone_maintenance_bay", help="Workshop zone identifier")
    maint_parser.add_argument("--operator-id", default="ext_welder_01", help="Operator identifier")
    maint_parser.add_argument("--query-utc", default=None, help="ISO-8601 UTC query timestamp")

    clr_parser = subparsers.add_parser("clearance", help="Manage scoped special-clearance grants")
    clr_sub = clr_parser.add_subparsers(dest="clearance_action", required=True)
    clr_sub.add_parser("state", help="Show clearance head version, hash, and active grants")

    grant_parser = clr_sub.add_parser("grant", help="Grant clearance limited to operator, zone, classification")
    grant_parser.add_argument("--operator-id", required=True, help="Grantee operator identifier")
    grant_parser.add_argument("--role", required=True, help="Grantee workshop role")
    grant_parser.add_argument("--zone", required=True, help="Workshop zone the grant is limited to")
    grant_parser.add_argument("--classification", required=True, help="Classification the grant is limited to")
    grant_parser.add_argument("--granted-by", default="cli_clearance_admin", help="Administrator actor")
    grant_parser.add_argument("--reason", required=True, help="Grant justification")

    revoke_parser = clr_sub.add_parser("revoke", help="Revoke an operator/zone/classification scoped grant")
    revoke_parser.add_argument("--operator-id", required=True, help="Grantee operator identifier")
    revoke_parser.add_argument("--zone", required=True, help="Workshop zone the grant was limited to")
    revoke_parser.add_argument("--classification", required=True, help="Classification the grant was limited to")
    revoke_parser.add_argument("--revoked-by", default="cli_clearance_admin", help="Administrator actor")
    revoke_parser.add_argument("--reason", required=True, help="Revocation justification")

    ed_parser = subparsers.add_parser("edition", help="Inspect, publish, or revoke SOP editions")
    ed_sub = ed_parser.add_subparsers(dest="edition_action", required=True)
    ed_sub.add_parser("state", help="Show active edition version, config_hash, and history")

    pub_parser = ed_sub.add_parser("publish", help="Publish a new policy/corpus edition with optimistic lock")
    pub_parser.add_argument("--input", required=True, help="JSON file with optional 'policy' and 'corpus'")
    pub_parser.add_argument("--expected-version", type=int, required=True, help="Expected active version")
    pub_parser.add_argument("--actor", default="cli_operator", help="Operator actor name")
    pub_parser.add_argument("--reason", default="cli edition publish", help="Edition change reason")

    rev_parser = ed_sub.add_parser("revoke", help="Revoke a SOP document or revision under optimistic lock")
    rev_parser.add_argument("--doc-id", default="", help="Document ID to revoke")
    rev_parser.add_argument("--revision-id", default="", help="Revision ID to revoke")
    rev_parser.add_argument("--expected-version", type=int, required=True, help="Expected active version")
    rev_parser.add_argument("--actor", default="cli_operator", help="Operator actor name")
    rev_parser.add_argument("--reason", default="cli revision revoke", help="Revocation reason")

    eval_parser = subparsers.add_parser("eval", help="Run offline Recall@k, MRR, and faithfulness evaluation")
    eval_parser.add_argument(
        "--input",
        default=str(project_root() / "sample_data" / "smelter_eval_cases.json"),
        help="Path to evaluation dataset JSON",
    )
    eval_parser.add_argument("--k", type=int, default=3, help="Cutoff k for Recall@k")

    return parser


def _print_json(payload: Any) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def main(argv: Sequence[str] | None = None) -> int:
    """Execute CLI subcommand and return POSIX exit status code."""
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    workflow = SmelterWorkflow(db_path=args.db, policy_path=args.policy, seed_path=args.seed)

    try:
        if args.command == "demo":
            _print_json(workflow.run_demo())
            return 0

        if args.command == "degraded":
            _print_json(workflow.run_degraded_scenarios())
            return 0

        if args.command == "ask":
            if args.input:
                doc = load_json_file(Path(args.input))
                dialog = doc.get("turns") or doc.get("dialog") or doc.get("question")
                if dialog is None:
                    raise ValueError("Input JSON must contain 'turns', 'dialog', or 'question'")
                result = workflow.ask_pipeline(
                    dialog=dialog,
                    user_role=str(doc.get("user_role") or args.role),
                    workshop_zone=str(doc.get("workshop_zone") or args.zone),
                    operator_id=str(doc.get("operator_id") or args.operator_id),
                    query_utc=doc.get("query_utc") or args.query_utc,
                    top_k=int(doc.get("top_k", args.top_k)),
                )
            else:
                result = workflow.ask_pipeline(
                    dialog=args.question,
                    user_role=args.role,
                    workshop_zone=args.zone,
                    operator_id=args.operator_id,
                    query_utc=args.query_utc,
                    top_k=args.top_k,
                )
            _print_json(result)
            return 0

        if args.command == "maintenance":
            if args.input:
                doc = load_json_file(Path(args.input))
                dialog = doc.get("turns") or doc.get("dialog") or doc.get("question")
                if dialog is None:
                    raise ValueError("Input JSON must contain 'turns', 'dialog', or 'question'")
                result = workflow.ask_pipeline(
                    dialog=dialog,
                    user_role=str(doc.get("user_role") or args.role),
                    workshop_zone=str(doc.get("workshop_zone") or args.zone),
                    operator_id=str(doc.get("operator_id") or args.operator_id),
                    query_utc=doc.get("query_utc") or args.query_utc,
                )
            else:
                result = workflow.ask_pipeline(
                    dialog=args.question,
                    user_role=args.role,
                    workshop_zone=args.zone,
                    operator_id=args.operator_id,
                    query_utc=args.query_utc,
                )
            _print_json(
                {
                    "maintenance_checklist": result["maintenance_checklist"],
                    "acl_prune_summary": {
                        "permitted_doc_ids": result["acl_prune"]["permitted_doc_ids"],
                        "blocked_steps": result["acl_prune"]["blocked_steps"],
                        "applied_clearance_overrides": result["acl_prune"]["applied_clearance_overrides"],
                    },
                    "overreach_ledger_entry": result["overreach_ledger_entry"],
                }
            )
            return 0

        if args.command == "clearance":
            if args.clearance_action == "state":
                state = workflow.clearance_service.sync()
                payload = state.to_dict()
                payload["all_grants"] = [g.to_dict() for g in workflow.clearance_service.list_grants()]
                _print_json(payload)
                return 0
            if args.clearance_action == "grant":
                receipt = workflow.grant_clearance(
                    operator_id=args.operator_id,
                    user_role=args.role,
                    workshop_zone=args.zone,
                    classification=args.classification,
                    granted_by=args.granted_by,
                    reason=args.reason,
                )
                _print_json(receipt)
                return 0
            if args.clearance_action == "revoke":
                receipt = workflow.revoke_clearance(
                    operator_id=args.operator_id,
                    workshop_zone=args.zone,
                    classification=args.classification,
                    revoked_by=args.revoked_by,
                    reason=args.reason,
                )
                _print_json(receipt)
                return 0

        if args.command == "edition":
            if args.edition_action == "state":
                _print_json(workflow.vault_service.get_state().to_dict())
                return 0
            if args.edition_action == "publish":
                payload = load_json_file(Path(args.input))
                receipt = workflow.vault_service.publish_edition(
                    expected_version=args.expected_version,
                    new_policy=payload.get("policy"),
                    new_corpus=payload.get("corpus"),
                    actor=args.actor,
                    reason=args.reason,
                )
                _print_json(receipt.to_dict())
                return 0
            if args.edition_action == "revoke":
                receipt = workflow.vault_service.revoke_revision(
                    expected_version=args.expected_version,
                    doc_id=args.doc_id or None,
                    revision_id=args.revision_id or None,
                    actor=args.actor,
                    reason=args.reason,
                )
                _print_json(receipt.to_dict())
                return 0

        if args.command == "eval":
            dataset = load_json_file(Path(args.input))
            cases = dataset.get("cases", [])
            summary = workflow.eval_service.evaluate(cases, k=args.k)
            _print_json(summary.to_dict())
            return 0

        parser.error(f"Unsupported command: {args.command}")
        return 2
    except Exception as exc:
        print(json.dumps({"error": type(exc).__name__, "message": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
