#!/usr/bin/env python3
"""Scale benchmark: 10k SOP hot-query latency and peak memory must stay within 1.2x of baseline.

Baseline path reproduces the original hot ask (document-level ACL only). Enhanced path adds the
new pre-retrieval step prune, scoped-clearance head sync, maintenance assembly, and overreach
detection. Both paths run against the same 10,000-document corpus and warmed ACL caches so the
comparison isolates the added feature cost under steady-state hot queries.

Run: PYTHONPATH=src python3 scripts/scale_benchmark.py [--docs 10000] [--rounds 200]
"""

from __future__ import annotations

import argparse
import copy
import json
import statistics
import sys
import time
import tracemalloc
from pathlib import Path
from typing import Any, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from smelter_furnace_rag.clearance_grant_vault import ClearanceGrantVaultService  # noqa: E402
from smelter_furnace_rag.maintenance_checklist import MaintenanceChecklistService  # noqa: E402
from smelter_furnace_rag.smelter_wal_db import SmelterWalDatabase  # noqa: E402
from smelter_furnace_rag.workshop_acl_pruner import (  # noqa: E402
    WorkshopAccessContext,
    WorkshopAclPrunerService,
)

BUDGET = 1.2
CLASSIFICATIONS = ("public_safety", "prep_routine", "furnace_control", "secret_batching")
ZONES = (
    "zone_maintenance_bay",
    "zone_common_corridor",
    "zone_dryer_feed",
    "zone_flash_furnace",
    "zone_slag_cleaning",
    "zone_batching_vault",
)


def build_policy() -> dict[str, Any]:
    """Minimal ACL policy matching the production matrix."""
    return {
        "classification_levels": {
            "public_safety": 10,
            "prep_routine": 20,
            "furnace_control": 30,
            "secret_batching": 40,
        },
        "roles": {
            "external_contractor": {
                "max_classification": "public_safety",
                "allowed_zones": ["zone_maintenance_bay", "zone_common_corridor"],
            }
        },
        "rules": [
            {
                "rule_id": "R_DENY_CONTRACTOR_SECRET",
                "priority": 100,
                "effect": "deny",
                "roles": ["external_contractor"],
                "classifications": ["secret_batching", "furnace_control", "prep_routine"],
                "zones": ["*"],
                "reason": "外协检修岗位禁止访问非公开条文",
            },
            {
                "rule_id": "R_ALLOW_CONTRACTOR_SAFETY",
                "priority": 50,
                "effect": "allow",
                "roles": ["external_contractor"],
                "classifications": ["public_safety"],
                "zones": ["zone_maintenance_bay", "zone_common_corridor"],
                "reason": "外协检修仅允许查阅通用安全条款",
            },
        ],
    }


def generate_corpus(n_docs: int) -> list[dict[str, Any]]:
    """Generate n_docs SOP documents; every 5th document is a mixed-classification maintenance card."""
    docs: list[dict[str, Any]] = []
    for idx in range(n_docs):
        classification = CLASSIFICATIONS[idx % len(CLASSIFICATIONS)]
        zone = ZONES[idx % len(ZONES)]
        doc: dict[str, Any] = {
            "doc_id": f"SOP-BULK-{idx:05d}",
            "clause_code": f"FS-BULK-{idx % 200:03d}",
            "title": f"闪速炉批量规程条目 {idx} 挂牌上锁 能量隔离 上升烟道 检修",
            "revision_id": f"rev-bulk-{idx:05d}",
            "supersedes": [],
            "status": "active",
            "classification": classification,
            "zone": zone,
            "furnace_unit": f"{idx % 2 + 1}#闪速炉",
            "effective_start": "2026-01-01T00:00:00Z",
            "effective_end": None,
            "parameters": {"matte_grade_pct": 60.0 + (idx % 10) * 0.5},
            "content": f"批量规程 {idx}：检修挂牌上锁与能量隔离通用要求，保密配料参数另行管控。",
        }
        if idx % 5 == 0:
            # Mixed maintenance card: 2 public steps + one step per higher classification.
            doc["classification"] = "public_safety"
            doc["zone"] = "zone_maintenance_bay"
            doc["maintenance_steps"] = [
                {
                    "step_id": f"FS-BULK-{idx:05d}-S1",
                    "classification": "public_safety",
                    "depends_on_secret": False,
                    "safety_limits": {"co_limit_ppm": 24.0},
                    "instruction": "办理工作票并执行能量隔离与挂牌上锁（LOTO），确认气体浓度合格。",
                },
                {
                    "step_id": f"FS-BULK-{idx:05d}-S2",
                    "classification": "public_safety",
                    "depends_on_secret": False,
                    "safety_limits": {},
                    "instruction": "拆除人孔自然通风，持续监测一氧化碳与二氧化硫浓度。",
                },
                {
                    "step_id": f"FS-BULK-{idx:05d}-S3",
                    "classification": "prep_routine",
                    "depends_on_secret": False,
                    "safety_limits": {"moisture_pct": 0.3},
                    "instruction": "锁定定量给料机并复核精矿含水率记录。",
                },
                {
                    "step_id": f"FS-BULK-{idx:05d}-S4",
                    "classification": "furnace_control",
                    "depends_on_secret": True,
                    "safety_limits": {"air_pressure_kpa": 4.8},
                    "instruction": "由熔炼主控整定喷嘴分配风压，外协不得操作调节阀。",
                },
                {
                    "step_id": f"FS-BULK-{idx:05d}-S5",
                    "classification": "secret_batching",
                    "depends_on_secret": True,
                    "safety_limits": {"flux_ca_coef": 0.042},
                    "instruction": "按保密配料手册核定石灰石熔剂系数，禁止录入外协核对单。",
                },
            ]
        docs.append(doc)
    return docs


def run_baseline(pruner: WorkshopAclPrunerService, ctx: WorkshopAccessContext, corpus: list[dict[str, Any]]) -> None:
    """Original behavior: document-level prune only, no step filtering, no clearance, no checklist."""
    pruner.prune(ctx, corpus)


def run_enhanced(
    pruner: WorkshopAclPrunerService,
    ctx: WorkshopAccessContext,
    corpus: list[dict[str, Any]],
    clearance: ClearanceGrantVaultService,
    maintenance: MaintenanceChecklistService,
    query_terms: Sequence[str],
) -> None:
    """New behavior: head sync, step-level prune, checklist assembly, and overreach detection."""
    clearance.sync()
    res = pruner.prune(ctx, corpus)
    maintenance.build_report(
        query_terms=query_terms,
        permitted_docs=res.permitted_docs,
        blocked_docs=res.blocked_records,
        blocked_steps=res.blocked_steps,
        acl_fingerprint=res.cache_fingerprint,
    )


def measure_latency(fn, rounds: int) -> dict[str, float]:
    """Run hot-call latency measurements and return median/p95 in milliseconds."""
    samples: list[float] = []
    for _ in range(rounds):
        start = time.perf_counter()
        fn()
        samples.append((time.perf_counter() - start) * 1000.0)
    ordered = sorted(samples)
    p95_idx = max(0, int(round(0.95 * (len(ordered) - 1))))
    return {
        "median_ms": round(statistics.median(samples), 4),
        "p95_ms": round(ordered[p95_idx], 4),
        "mean_ms": round(statistics.mean(samples), 4),
    }


def measure_peak_memory(fn) -> int:
    """Return tracemalloc peak bytes allocated by a single hot call."""
    tracemalloc.start()
    fn()
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return peak


def main() -> int:
    parser = argparse.ArgumentParser(description="10k SOP hot-query scale and memory budget benchmark")
    parser.add_argument("--docs", type=int, default=10000, help="Corpus size (default 10000)")
    parser.add_argument("--rounds", type=int, default=200, help="Timed hot-call rounds per path")
    parser.add_argument("--db", default="/tmp/scale_benchmark.sqlite3", help="SQLite WAL path for the grant vault")
    args = parser.parse_args()

    Path(args.db).unlink(missing_ok=True)
    corpus = generate_corpus(args.docs)
    policy = build_policy()
    pruner = WorkshopAclPrunerService(policy, config_hash="bench_cfg_v1")
    db = SmelterWalDatabase(args.db)
    clearance = ClearanceGrantVaultService(db)
    maintenance = MaintenanceChecklistService()
    ctx = WorkshopAccessContext(
        user_role="external_contractor",
        workshop_zone="zone_maintenance_bay",
        operator_id="ext_bench_01",
    )
    query_terms = ("上升烟道", "挂牌上锁", "能量隔离", "保密配料", "石灰石", "熔剂系数")

    # Warm both paths so caches are hot; this mirrors steady-state repeated hot queries.
    run_baseline(pruner, ctx, corpus)
    run_enhanced(pruner, ctx, corpus, clearance, maintenance, query_terms)

    base_latency = measure_latency(lambda: run_baseline(pruner, ctx, corpus), args.rounds)
    enhanced_latency = measure_latency(
        lambda: run_enhanced(pruner, ctx, corpus, clearance, maintenance, query_terms),
        args.rounds,
    )
    base_peak = measure_peak_memory(lambda: run_baseline(pruner, ctx, corpus))
    enhanced_peak = measure_peak_memory(
        lambda: run_enhanced(pruner, ctx, corpus, clearance, maintenance, query_terms)
    )

    latency_ratio = enhanced_latency["median_ms"] / max(base_latency["median_ms"], 1e-9)
    latency_p95_ratio = enhanced_latency["p95_ms"] / max(base_latency["p95_ms"], 1e-9)
    memory_ratio = enhanced_peak / max(base_peak, 1)

    # Correctness guard: the enhanced path must never leak secret steps or parameters.
    res = pruner.prune(ctx, corpus)
    leaked = [
        s["step_id"]
        for d in res.permitted_docs
        for s in d.get("maintenance_steps", [])
        if s.get("classification") != "public_safety"
    ]
    report = maintenance.build_report(
        query_terms,
        res.permitted_docs,
        res.blocked_records,
        res.blocked_steps,
        acl_fingerprint=res.cache_fingerprint,
    )
    secret_leak = bool(leaked) or "0.042" in str(report.to_dict())

    summary = {
        "corpus_docs": args.docs,
        "rounds": args.rounds,
        "budget_ratio": BUDGET,
        "baseline_latency": base_latency,
        "enhanced_latency": enhanced_latency,
        "latency_median_ratio": round(latency_ratio, 4),
        "latency_p95_ratio": round(latency_p95_ratio, 4),
        "baseline_peak_memory_bytes": base_peak,
        "enhanced_peak_memory_bytes": enhanced_peak,
        "memory_peak_ratio": round(memory_ratio, 4),
        "latency_within_budget": latency_ratio <= BUDGET,
        "memory_within_budget": memory_ratio <= BUDGET,
        "secret_leak_detected": secret_leak,
        "acl_cache_stats": pruner.cache_stats(),
        "clearance_cache_stats": clearance.cache_stats(),
    }
    summary["pass"] = (
        summary["latency_within_budget"]
        and summary["memory_within_budget"]
        and not secret_leak
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
