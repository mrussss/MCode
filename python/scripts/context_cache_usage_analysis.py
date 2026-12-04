"""Recompute prefix-cache usage from recorded real-provider calls.

DeepSeek reports ``prompt_tokens`` as total input tokens, with
``prompt_cache_hit_tokens`` the cached subset and
``prompt_cache_miss_tokens = prompt_tokens - prompt_cache_hit_tokens``.
Hit rate is therefore hit / prompt_tokens. ``prompt_tokens_details.cached_tokens``
duplicates the hit field and must not be added again.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import defaultdict
from pathlib import Path


def add(bucket, hit, total):
    bucket["cache_hit_tokens"] += hit
    bucket["total_input_tokens"] += total
    bucket["non_cached_input_tokens"] += total - hit


def empty():
    return {"calls": 0, "cache_hit_tokens": 0, "non_cached_input_tokens": 0, "total_input_tokens": 0}


def finish(bucket):
    total = bucket["total_input_tokens"]
    bucket["cache_hit_rate"] = bucket["cache_hit_tokens"] / total if total else None
    return bucket


def analyze(path):
    artifact = json.loads(path.read_text(encoding="utf-8"))
    totals, by_purpose, by_case, by_batch = empty(), defaultdict(empty), defaultdict(empty), {}
    by_status = defaultdict(empty)
    semantics = defaultdict(int)
    calls = 0
    for batch_index, batch in enumerate(artifact["batches"], 1):
        batch_bucket = empty()
        for call in batch.get("calls", []):
            usage = call.get("usage")
            if not usage:
                continue
            total = int(usage.get("prompt_tokens") or 0)
            hit = int(usage.get("prompt_cache_hit_tokens") or 0)
            miss = usage.get("prompt_cache_miss_tokens")
            cached_detail = int((usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
            semantics["prompt_equals_hit_plus_miss"] += int(miss is not None and total == hit + int(miss))
            semantics["cache_miss_equals_prompt_minus_hit"] += int(miss is not None and int(miss) == total - hit)
            semantics["cached_detail_equals_hit"] += int(cached_detail == hit)
            calls += 1
            for bucket in (totals, batch_bucket, by_purpose[call.get("purpose") or "unknown"],
                           by_case[call.get("case") or "unknown"],
                           by_status[call.get("status") or "unknown"]):
                bucket["calls"] += 1
                add(bucket, hit, total)
        by_batch[str(batch_index)] = finish(batch_bucket)
    return {
        "schema_version": 1,
        "source": str(path),
        "source_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "provider": artifact["batches"][0].get("provider"),
        "model": artifact["batches"][0].get("model"),
        "definition": "cache_hit_rate = prompt_cache_hit_tokens / prompt_tokens",
        "calls": calls,
        "semantics_checks": dict(semantics),
        "totals": finish(totals),
        "by_status": {key: finish(value) for key, value in sorted(by_status.items())},
        "by_purpose": {key: finish(value) for key, value in sorted(by_purpose.items())},
        "by_case": {key: finish(value) for key, value in sorted(by_case.items())},
        "by_batch": by_batch,
        "evidence_limits": [
            "Recorded before this implementation; it measures the existing baseline, not an A/B gain from Stable Prefix.",
            "prompt_tokens is total input; prompt_cache_miss_tokens equals prompt_tokens - prompt_cache_hit_tokens.",
            "prompt_tokens_details.cached_tokens duplicates prompt_cache_hit_tokens and is not added again.",
            "No real provider Usage was produced by the new offline compression run, so no new cache-rate claim is made.",
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = analyze(args.source)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"totals": report["totals"], "by_purpose": report["by_purpose"],
                      "by_status": report["by_status"],
                      "semantics_checks": report["semantics_checks"]}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()