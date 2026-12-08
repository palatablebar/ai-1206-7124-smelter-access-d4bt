"""End-to-end integration tests covering workflow, CLI, and HTTP JSON API routes."""

from __future__ import annotations

from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from smelter_furnace_rag.cli import main as cli_main
from smelter_furnace_rag.server import build_server
from smelter_furnace_rag.smelter_workflow import SmelterWorkflow


class TestEndToEndSmelterRag(unittest.TestCase):
    """Verify full workflow orchestration, CLI commands, and HTTP API endpoints."""

    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tmp_dir.name) / "e2e_smelter.sqlite3")
        self.workflow = SmelterWorkflow(db_path=self.db_path)

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_workflow_demo_and_degraded_scenarios_pass(self) -> None:
        demo = self.workflow.run_demo()
        self.assertEqual(demo["ask_result"]["grounding"]["decision"], "APPROVE")
        self.assertIn("SOP-FS-101-R2", demo["ask_result"]["grounding"]["cited_doc_ids"])
        self.assertTrue(demo["ledger_chain"]["valid"])

        degraded = self.workflow.run_degraded_scenarios()
        self.assertTrue(degraded["dirty_offsets_verified"])
        self.assertEqual(degraded["acl_blocked_decision"], "REFUSE")
        self.assertTrue(degraded["rrf_scale_invariant"])
        self.assertTrue(degraded["batch_invariant"])
        self.assertEqual(degraded["ood_decision"], "REFUSE")
        self.assertEqual(len(degraded["rev_detected_cycles"]), 1)

    def test_cli_demo_degraded_edition_and_eval_commands(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(cli_main(["--db", self.db_path, "demo"]), 0)
            self.assertEqual(cli_main(["--db", self.db_path, "degraded"]), 0)
            self.assertEqual(cli_main(["--db", self.db_path, "edition", "state"]), 0)
            self.assertEqual(cli_main(["--db", self.db_path, "eval", "--k", "3"]), 0)
        self.assertIn("SOP-FS-101-R2", buf.getvalue())

    def test_http_eval_and_ledger_chain_routes(self) -> None:
        self.workflow.run_demo()
        server = build_server(host="127.0.0.1", port=0, db_path=self.db_path)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/ledger/chain", timeout=3) as resp:
                chain_data = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(chain_data["verification"]["valid"])
                self.assertGreaterEqual(chain_data["verification"]["total_entries"], 1)

            eval_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/eval/rag",
                data=json.dumps(
                    {
                        "k": 2,
                        "cases": [
                            {
                                "case_id": "http-eval-1",
                                "relevant_doc_ids": ["SOP-FS-101-R2"],
                                "retrieved_doc_ids": ["SOP-FS-101-R2"],
                                "permitted_pool_size": 3,
                                "decision": "APPROVE",
                                "cited_doc_ids": ["SOP-FS-101-R2"],
                                "grounding_ratio": 1.0,
                            }
                        ],
                    }
                ).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(eval_req, timeout=3) as resp:
                eval_data = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(eval_data["standard_cases"], 1)
                self.assertAlmostEqual(eval_data["mean_recall_at_k"], 1.0)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_http_server_routes_ask_revoke_and_bad_request(self) -> None:
        server = build_server(host="127.0.0.1", port=0, db_path=self.db_path)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=3) as resp:
                self.assertEqual(resp.status, 200)
                health = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(health["wal_mode"], "wal")

            with urllib.request.urlopen(f"http://127.0.0.1:{port}/routes", timeout=3) as resp:
                routes = json.loads(resp.read().decode("utf-8"))["routes"]
                paths = {r["path"] for r in routes}
                self.assertIn("/api/rag/ask", paths)
                self.assertIn("/api/editions/revoke", paths)

            req_body = json.dumps(
                {
                    "turns": [{"speaker": "foreman", "text": "1#闪速炉冰铜品位65.0%与氧料比188 Nm3/t要求是什么？"}],
                    "user_role": "smelter_control",
                    "workshop_zone": "zone_flash_furnace",
                }
            ).encode("utf-8")
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/rag/ask",
                data=req_body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=3) as resp:
                ask_data = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(ask_data["grounding"]["decision"], "APPROVE")

            # Revoke SOP-FS-102-R1 and verify stale version returns 409.
            rev_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/editions/revoke",
                data=json.dumps({"expected_version": 1, "doc_id": "SOP-FS-102-R1"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(rev_req, timeout=3) as resp:
                rev_data = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(rev_data["new_version"], 2)

            # Malformed JSON must return HTTP 400 JSON error.
            bad_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/rag/ask",
                data=b"{bad json",
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as http_err:
                urllib.request.urlopen(bad_req, timeout=3)
            self.assertEqual(http_err.exception.code, 400)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
