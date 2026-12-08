"""Standard-library ThreadingHTTPServer exposing smelter_furnace_rag JSON API routes."""

from __future__ import annotations

import argparse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import sys
from typing import Any
from urllib.parse import urlparse

from smelter_furnace_rag.charge_cite_ledger import LedgerError
from smelter_furnace_rag.clearance_grant_vault import ClearanceGrantError
from smelter_furnace_rag.flash_rev_resolver import RevisionCycleError, RevisionValidationError
from smelter_furnace_rag.furnace_ground_check import GroundingError
from smelter_furnace_rag.matte_dialog_lexer import DialogLexerError
from smelter_furnace_rag.slag_clause_fuser import FusionError
from smelter_furnace_rag.smelter_edition_vault import EditionValidationError, StaleEditionVersionError
from smelter_furnace_rag.smelter_rag_eval import EvalError
from smelter_furnace_rag.smelter_wal_db import StorageValidationError
from smelter_furnace_rag.smelter_workflow import SmelterWorkflow
from smelter_furnace_rag.workshop_acl_pruner import AclPolicyError, WorkshopAccessContext

ROUTE_CATALOG: list[dict[str, str]] = [
    {"method": "GET", "path": "/healthz", "description": "Service health, WAL mode, and active config_hash"},
    {"method": "GET", "path": "/routes", "description": "List all registered HTTP JSON endpoints"},
    {"method": "POST", "path": "/api/rag/ask", "description": "Multi-turn dialog lexing, ACL pruning, revision DAG, RRF fusion, and grounded checklist"},
    {"method": "POST", "path": "/api/rag/maintenance-checklist", "description": "Issue contractor-safe public maintenance steps with step-level secret isolation and overreach interception"},
    {"method": "POST", "path": "/api/rag/acl-prune", "description": "Pre-retrieval workshop process-classification ACL pruning"},
    {"method": "POST", "path": "/api/rag/ground", "description": "Sentence-level checklist grounding verification and free-energy refusal"},
    {"method": "GET", "path": "/api/editions/state", "description": "Inspect active SOP/ACL edition version, config_hash, and history"},
    {"method": "POST", "path": "/api/editions/publish", "description": "Optimistic-locked edition publish with 3-module cache invalidation"},
    {"method": "POST", "path": "/api/editions/revoke", "description": "Optimistic-locked SOP revision revocation with cache invalidation"},
    {"method": "POST", "path": "/api/clearance/grant", "description": "Grant a special clearance strictly scoped to operator, workshop zone, and classification"},
    {"method": "POST", "path": "/api/clearance/revoke", "description": "Revoke a scoped clearance; all instances enforce it on their next ask"},
    {"method": "GET", "path": "/api/clearance/state", "description": "Inspect clearance head version, active grants, and cache diagnostics"},
    {"method": "POST", "path": "/api/eval/rag", "description": "Offline Recall@k, MRR, citation faithfulness, and empty-set evaluation"},
    {"method": "GET", "path": "/api/ledger/chain", "description": "Verify and retrieve SHA-256 hash-chained citation and ACL audit ledger"},
]


class BadRequestError(ValueError):
    """Raised when HTTP JSON requests are malformed or missing required fields."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


def create_handler_class(workflow: SmelterWorkflow) -> type[BaseHTTPRequestHandler]:
    """Bind a ThreadingHTTPRequestHandler subclass to a SmelterWorkflow instance."""

    class SmelterHttpHandler(BaseHTTPRequestHandler):
        server_version = "SmelterFurnaceRag/0.1"

        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, status: int, payload: Any) -> None:
            body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_error_json(self, status: int, code: str, message: str) -> None:
            self._send_json(status, {"error": {"code": code, "message": message}})

        def _read_json_object(self) -> dict[str, Any]:
            raw_len = self.headers.get("Content-Length")
            if raw_len is None:
                raise BadRequestError("MISSING_CONTENT_LENGTH", "Content-Length header is required")
            try:
                length = int(raw_len)
            except ValueError as exc:
                raise BadRequestError("INVALID_CONTENT_LENGTH", "Content-Length must be an integer") from exc
            if length <= 0:
                raise BadRequestError("EMPTY_BODY", "Request body must be non-empty JSON")
            raw_bytes = self.rfile.read(length)
            try:
                decoded = json.loads(raw_bytes.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise BadRequestError("INVALID_JSON", f"Malformed JSON payload: {exc}") from exc
            if not isinstance(decoded, dict):
                raise BadRequestError("JSON_OBJECT_REQUIRED", "Request JSON body must be an object")
            return decoded

        def do_GET(self) -> None:
            path = urlparse(self.path).path
            try:
                if path == "/healthz":
                    state = workflow.vault_service.get_state()
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "status": "ok",
                            "service": "smelter_furnace_rag",
                            "active_version": state.active_version,
                            "config_hash": state.config_hash,
                            "wal_mode": state.wal_mode,
                        },
                    )
                    return

                if path == "/routes":
                    self._send_json(HTTPStatus.OK, {"routes": ROUTE_CATALOG})
                    return

                if path == "/api/editions/state":
                    state = workflow.vault_service.get_state()
                    payload = state.to_dict()
                    payload["cache_stats"] = {
                        "workshop_acl_pruner": workflow.acl_service.cache_stats(),
                        "flash_rev_resolver": workflow.rev_service.cache_stats(),
                        "charge_cite_ledger": workflow.ledger_service.cache_stats(),
                        "clearance_grant_vault": workflow.clearance_service.cache_stats(),
                    }
                    self._send_json(HTTPStatus.OK, payload)
                    return

                if path == "/api/clearance/state":
                    state = workflow.clearance_service.sync()
                    payload = state.to_dict()
                    payload["all_grants"] = [g.to_dict() for g in workflow.clearance_service.list_grants()]
                    payload["cache_stats"] = workflow.clearance_service.cache_stats()
                    self._send_json(HTTPStatus.OK, payload)
                    return

                if path == "/api/ledger/chain":
                    summary = workflow.ledger_service.summarize_cached()
                    self._send_json(HTTPStatus.OK, summary)
                    return

                self._send_error_json(HTTPStatus.NOT_FOUND, "NOT_FOUND", f"Unknown GET route: {path}")
            except (LedgerError, StorageValidationError) as exc:
                self._send_error_json(HTTPStatus.BAD_REQUEST, "BAD_REQUEST", str(exc))
            except Exception as exc:
                self._send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, "INTERNAL_ERROR", str(exc))

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            try:
                body = self._read_json_object()

                if path == "/api/rag/ask":
                    dialog = body.get("turns") if "turns" in body else body.get("dialog", body.get("question"))
                    if dialog is None:
                        raise BadRequestError("MISSING_DIALOG", "Field 'turns', 'dialog', or 'question' is required")
                    user_role = str(body.get("user_role") or "").strip()
                    workshop_zone = str(body.get("workshop_zone") or "").strip()
                    if not user_role or not workshop_zone:
                        raise BadRequestError("MISSING_ACL_CONTEXT", "'user_role' and 'workshop_zone' are required")
                    result = workflow.ask_pipeline(
                        dialog=dialog,
                        user_role=user_role,
                        workshop_zone=workshop_zone,
                        operator_id=str(body.get("operator_id") or "http_operator"),
                        query_utc=body.get("query_utc"),
                        top_k=int(body.get("top_k", 5)),
                        candidate_checklist=body.get("candidate_checklist"),
                        documents_override=body.get("documents"),
                    )
                    self._send_json(HTTPStatus.OK, result)
                    return

                if path == "/api/rag/maintenance-checklist":
                    dialog = body.get("turns") if "turns" in body else body.get("dialog", body.get("question"))
                    if dialog is None:
                        raise BadRequestError("MISSING_DIALOG", "Field 'turns', 'dialog', or 'question' is required")
                    user_role = str(body.get("user_role") or "").strip()
                    workshop_zone = str(body.get("workshop_zone") or "").strip()
                    if not user_role or not workshop_zone:
                        raise BadRequestError("MISSING_ACL_CONTEXT", "'user_role' and 'workshop_zone' are required")
                    result = workflow.ask_pipeline(
                        dialog=dialog,
                        user_role=user_role,
                        workshop_zone=workshop_zone,
                        operator_id=str(body.get("operator_id") or "http_contractor"),
                        query_utc=body.get("query_utc"),
                        top_k=int(body.get("top_k", 5)),
                        documents_override=body.get("documents"),
                    )
                    # Contractor payload only exposes the public sheet and interception diagnostics.
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "config_hash": result["config_hash"],
                            "clearance_version": result["clearance_version"],
                            "query_utc": result["query_utc"],
                            "maintenance_checklist": result["maintenance_checklist"],
                            "acl_prune": {
                                "permitted_doc_ids": result["acl_prune"]["permitted_doc_ids"],
                                "blocked_step_count": result["acl_prune"]["blocked_step_count"],
                                "blocked_steps": result["acl_prune"]["blocked_steps"],
                                "applied_clearance_overrides": result["acl_prune"]["applied_clearance_overrides"],
                            },
                            "ledger_entry_id": (result["ledger_entry"] or {}).get("entry_id"),
                            "overreach_ledger_entry_id": (result["overreach_ledger_entry"] or {}).get("entry_id"),
                        },
                    )
                    return

                if path == "/api/rag/acl-prune":
                    user_role = str(body.get("user_role") or "").strip()
                    workshop_zone = str(body.get("workshop_zone") or "").strip()
                    if not user_role or not workshop_zone:
                        raise BadRequestError("MISSING_ACL_CONTEXT", "'user_role' and 'workshop_zone' are required")
                    docs = body.get("documents")
                    if docs is None:
                        docs = workflow.vault_service.get_state().corpus.get("documents", [])
                    if not isinstance(docs, list):
                        raise BadRequestError("INVALID_DOCUMENTS", "'documents' must be a list")
                    res = workflow.acl_service.prune(
                        WorkshopAccessContext(
                            user_role=user_role,
                            workshop_zone=workshop_zone,
                            operator_id=str(body.get("operator_id") or "http_operator"),
                        ),
                        docs,
                    )
                    self._send_json(HTTPStatus.OK, res.to_dict())
                    return

                if path == "/api/rag/ground":
                    query_terms = body.get("query_terms")
                    clauses = body.get("permitted_clauses")
                    if not isinstance(query_terms, list) or not isinstance(clauses, list):
                        raise BadRequestError(
                            "INVALID_GROUND_INPUT",
                            "'query_terms' and 'permitted_clauses' must be lists",
                        )
                    logits = body.get("explicit_logits")
                    if logits is not None and not isinstance(logits, list):
                        raise BadRequestError("INVALID_LOGITS", "'explicit_logits' must be a list of numbers")
                    report = workflow.ground_service.verify_checklist(
                        query_terms=[str(t) for t in query_terms],
                        permitted_clauses=clauses,
                        candidate_checklist=body.get("candidate_checklist"),
                        explicit_logits=[float(x) for x in logits] if logits is not None else None,
                        acl_blocked_all=bool(body.get("acl_blocked_all", False)),
                    )
                    self._send_json(HTTPStatus.OK, report.to_dict())
                    return

                if path == "/api/editions/publish":
                    if "expected_version" not in body:
                        raise BadRequestError("MISSING_EXPECTED_VERSION", "'expected_version' is required")
                    try:
                        expected_ver = int(body["expected_version"])
                    except (TypeError, ValueError) as exc:
                        raise BadRequestError("INVALID_EXPECTED_VERSION", "'expected_version' must be an int") from exc
                    receipt = workflow.vault_service.publish_edition(
                        expected_version=expected_ver,
                        new_policy=body.get("policy"),
                        new_corpus=body.get("corpus"),
                        actor=str(body.get("actor") or "http_operator"),
                        reason=str(body.get("reason") or "http publish"),
                    )
                    self._send_json(HTTPStatus.OK, receipt.to_dict())
                    return

                if path == "/api/editions/revoke":
                    if "expected_version" not in body:
                        raise BadRequestError("MISSING_EXPECTED_VERSION", "'expected_version' is required")
                    try:
                        expected_ver = int(body["expected_version"])
                    except (TypeError, ValueError) as exc:
                        raise BadRequestError("INVALID_EXPECTED_VERSION", "'expected_version' must be an int") from exc
                    receipt = workflow.vault_service.revoke_revision(
                        expected_version=expected_ver,
                        doc_id=body.get("doc_id"),
                        revision_id=body.get("revision_id"),
                        actor=str(body.get("actor") or "http_operator"),
                        reason=str(body.get("reason") or "http revoke"),
                    )
                    self._send_json(HTTPStatus.OK, receipt.to_dict())
                    return

                if path == "/api/clearance/grant":
                    required = ("operator_id", "user_role", "workshop_zone", "classification")
                    missing = [name for name in required if not str(body.get(name) or "").strip()]
                    if missing:
                        raise BadRequestError(
                            "MISSING_CLEARANCE_SCOPE",
                            f"Fields {', '.join(missing)} are required and must be non-empty",
                        )
                    receipt = workflow.grant_clearance(
                        operator_id=str(body["operator_id"]),
                        user_role=str(body["user_role"]),
                        workshop_zone=str(body["workshop_zone"]),
                        classification=str(body["classification"]),
                        granted_by=str(body.get("granted_by") or "http_clearance_admin"),
                        reason=str(body.get("reason") or "http clearance grant"),
                    )
                    self._send_json(HTTPStatus.OK, receipt)
                    return

                if path == "/api/clearance/revoke":
                    required = ("operator_id", "workshop_zone", "classification")
                    missing = [name for name in required if not str(body.get(name) or "").strip()]
                    if missing:
                        raise BadRequestError(
                            "MISSING_CLEARANCE_SCOPE",
                            f"Fields {', '.join(missing)} are required and must be non-empty",
                        )
                    receipt = workflow.revoke_clearance(
                        operator_id=str(body["operator_id"]),
                        workshop_zone=str(body["workshop_zone"]),
                        classification=str(body["classification"]),
                        revoked_by=str(body.get("revoked_by") or "http_clearance_admin"),
                        reason=str(body.get("reason") or "http clearance revoke"),
                    )
                    self._send_json(HTTPStatus.OK, receipt)
                    return

                if path == "/api/eval/rag":
                    cases = body.get("cases")
                    if not isinstance(cases, list):
                        raise BadRequestError("INVALID_CASES", "'cases' must be a list")
                    k_val = int(body.get("k", 3))
                    summary = workflow.eval_service.evaluate(cases, k=k_val)
                    self._send_json(HTTPStatus.OK, summary.to_dict())
                    return

                self._send_error_json(HTTPStatus.NOT_FOUND, "NOT_FOUND", f"Unknown POST route: {path}")
            except StaleEditionVersionError as exc:
                self._send_error_json(HTTPStatus.CONFLICT, "STALE_EDITION_VERSION", str(exc))
            except (
                BadRequestError,
                DialogLexerError,
                AclPolicyError,
                RevisionValidationError,
                RevisionCycleError,
                FusionError,
                GroundingError,
                EditionValidationError,
                EvalError,
                LedgerError,
                ClearanceGrantError,
                StorageValidationError,
                TypeError,
                ValueError,
            ) as exc:
                code = exc.code if isinstance(exc, BadRequestError) else type(exc).__name__.upper()
                self._send_error_json(HTTPStatus.BAD_REQUEST, code, str(exc))
            except Exception as exc:
                self._send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, "INTERNAL_ERROR", str(exc))

    return SmelterHttpHandler


def build_server(
    host: str = "0.0.0.0",
    port: int = 8000,
    db_path: str | None = None,
    policy_path: str | None = None,
    seed_path: str | None = None,
) -> ThreadingHTTPServer:
    """Create a configured ThreadingHTTPServer instance."""
    workflow = SmelterWorkflow(db_path=db_path, policy_path=policy_path, seed_path=seed_path)
    handler_cls = create_handler_class(workflow)
    return ThreadingHTTPServer((host, port), handler_cls)


def main(argv: list[str] | None = None) -> int:
    """Start the HTTP server blocking until interrupted."""
    parser = argparse.ArgumentParser(description="Start smelter_furnace_rag HTTP JSON server")
    parser.add_argument("--host", default=os.environ.get("SMELTER_RAG_HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("SMELTER_RAG_PORT", "8000")))
    parser.add_argument("--db", default=None)
    parser.add_argument("--policy", default=None)
    parser.add_argument("--seed", default=None)
    args = parser.parse_args(argv)

    server = build_server(
        host=args.host,
        port=args.port,
        db_path=args.db,
        policy_path=args.policy,
        seed_path=args.seed,
    )
    print(f"smelter_furnace_rag listening on http://{args.host}:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
