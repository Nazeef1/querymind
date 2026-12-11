"""Telco evaluations that need no LLM: identity matching against the generator's ground truth, and
lookup latency."""

from __future__ import annotations

import random
import statistics
import time
from collections import defaultdict
from datetime import date
from itertools import combinations
from typing import Any

from sqlalchemy import Engine, text

from .generator import TelcoDataset
from .identifiers import norm_ic, norm_msisdn
from .lookup import LookupService


def _pairs(groups: dict[Any, set[int]]) -> set[tuple[int, int]]:
    return {tuple(sorted(p)) for members in groups.values() for p in combinations(sorted(members), 2)}


def _pr(correct: int, predicted: int, expected: int) -> dict[str, float]:
    return {
        "precision": round(correct / predicted, 4) if predicted else 1.0,
        "recall": round(correct / expected, 4) if expected else 1.0,
    }


def eval_identity(engine: Engine, data: TelcoDataset) -> dict[str, Any]:
    """Score identity.customer_identity against the generator's ground truth.

    * links: every (identifier, customer) row is correct when that identifier belongs to the person
      behind the customer. Recall counts the ground-truth identifiers attached to the right person.
    * duplicates: pairs of CRM records the index merges versus pairs that are the same person.
    * baseline: how many cross-system links an exact text join finds without normalization.
    """
    with engine.connect() as conn:
        rows = conn.execute(
            text("SELECT DISTINCT customer_id, id_type, id_value FROM identity.customer_identity")
        ).fetchall()
    truth, crm_person = data.truth, data.crm_person
    by_type: dict[str, dict[str, int]] = defaultdict(lambda: {"predicted": 0, "correct": 0, "expected": 0})
    found: set[tuple[str, str]] = set()
    for customer_id, id_type, id_value in rows:
        person = crm_person.get(int(customer_id))
        ok = truth.get((id_type, id_value)) == person
        by_type[id_type]["predicted"] += 1
        by_type[id_type]["correct"] += ok
        if ok:
            found.add((id_type, id_value))
    for id_type, _ in truth:
        by_type[id_type]["expected"] += 1
    predicted = sum(v["predicted"] for v in by_type.values())
    correct = sum(v["correct"] for v in by_type.values())
    links = {
        **_pr(correct, predicted, len(truth)),
        "recall": round(len(found) / len(truth), 4),
        "predicted": predicted,
        "expected": len(truth),
        "by_type": {
            t: {**_pr(v["correct"], v["predicted"], v["expected"]), **v}
            for t, v in sorted(by_type.items())
            if t in {k[0] for k in truth}
        },
    }
    for t, v in links["by_type"].items():
        v["recall"] = round(sum(1 for k in found if k[0] == t) / v["expected"], 4) if v["expected"] else 1.0

    canon = {int(v): int(c) for c, t, v in rows if t == "crm_customer_id"}
    predicted_groups: dict[int, set[int]] = defaultdict(set)
    for crm_id, c in canon.items():
        predicted_groups[c].add(crm_id)
    true_groups: dict[int, set[int]] = defaultdict(set)
    for crm_id, person in crm_person.items():
        true_groups[person].add(crm_id)
    pred_pairs, true_pairs = _pairs(predicted_groups), _pairs(true_groups)
    duplicates = {
        **_pr(len(pred_pairs & true_pairs), len(pred_pairs), len(true_pairs)),
        "true_pairs": len(true_pairs),
        "merged_pairs": len(pred_pairs),
    }

    # exact-match baseline: the joins someone would write without knowing the formats differ
    t = data.tables
    crm_ics = {c["ic_number"] for c in t["crm"]["customers"]}
    billing_lines = {s["service_no"] for s in t["billing"]["subscriptions"]}
    crm_norm = {norm_ic(c["ic_number"]) for c in t["crm"]["customers"]}
    billing_norm = {norm_msisdn(s["service_no"]) for s in t["billing"]["subscriptions"]}

    def share(values, target) -> float:
        values = list(values)
        return round(sum(v in target for v in values) / len(values), 4) if values else 0.0

    accounts = t["billing"]["accounts"]
    sims = t["network"]["sims"]
    ports = t["porting"]["port_requests"]
    baseline = {
        "billing account -> crm (IC)": {
            "exact": share((a["id_no"] for a in accounts), crm_ics),
            "normalized": share((norm_ic(a["id_no"]) for a in accounts), crm_norm),
        },
        "network sim -> billing line (number)": {
            "exact": share((s["msisdn"] for s in sims), billing_lines),
            "normalized": share((norm_msisdn(s["msisdn"]) for s in sims), billing_norm),
        },
        "port request -> billing line (number)": {
            "exact": share((p["msisdn"] for p in ports), billing_lines),
            "normalized": share((norm_msisdn(p["msisdn"]) for p in ports), billing_norm),
        },
    }
    return {"links": links, "duplicates": duplicates, "exact_match_baseline": baseline}


def eval_latency(engine: Engine, reference_date: date, n: int = 200, seed: int = 1) -> dict[str, Any]:
    """Lookups of random identifiers as each system stores them (so every format is exercised)."""
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT id_type, source_value FROM identity.customer_identity ORDER BY id_type, source_value"
            )
        ).fetchall()
    rng = random.Random(seed)
    by_type: dict[str, list[str]] = defaultdict(list)
    for id_type, value in rows:
        by_type[id_type].append(value)
    types = sorted(by_type)
    svc = LookupService(engine, reference_date)
    svc.lookup(by_type[types[0]][0])  # warm the connection pool
    timings: dict[str, list[float]] = defaultdict(list)
    statuses: dict[str, int] = defaultdict(int)
    for i in range(n):
        id_type = types[i % len(types)]
        value = rng.choice(by_type[id_type])
        t0 = time.perf_counter()
        r = svc.lookup(value)
        timings[id_type].append((time.perf_counter() - t0) * 1000)
        statuses[r.status] += 1
    all_ms = sorted(x for v in timings.values() for x in v)

    def pct(values: list[float], q: float) -> float:
        values = sorted(values)
        return round(values[min(len(values) - 1, int(q * len(values)))], 1)

    return {
        "lookups": n,
        "status": dict(statuses),
        "p50_ms": pct(all_ms, 0.5),
        "p95_ms": pct(all_ms, 0.95),
        "max_ms": round(all_ms[-1], 1),
        "mean_ms": round(statistics.mean(all_ms), 1),
        "by_type_p50_ms": {t: pct(v, 0.5) for t, v in sorted(timings.items())},
    }
