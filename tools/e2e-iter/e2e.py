#!/usr/bin/env python3
import argparse
import copy
import datetime
import hashlib
import json
import math
import os
import statistics
import sys
import time
import urllib.request
import uuid
from collections import defaultdict
from pathlib import Path

SCHEMA_VERSION = 1
COMPARISON_TYPES = {"single-factor", "combined-recipe", "historical"}
CACHE_STATES = {"cold", "warm", "prefix-hit"}
QUALITY_STATES = {"not-run", "smoke", "candidate", "release"}
METRIC_DIRECTIONS = {"decode_tps": "higher", "prefill_tps": "higher", "ttft_ms": "lower", "elapsed_ms": "lower"}


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def append_json(path, value):
    with Path(path).open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(value, ensure_ascii=False) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def validate_manifest(manifest):
    errors = []
    if manifest.get("schema_version") != SCHEMA_VERSION:
        errors.append("schema_version must be 1")
    for field in ("experiment_id", "hypothesis", "comparison_type", "scenario", "arms", "prompts", "measurement", "quality"):
        if field not in manifest:
            errors.append(f"missing {field}")
    if errors:
        return errors
    if manifest["comparison_type"] not in COMPARISON_TYPES:
        errors.append(f"comparison_type must be one of {sorted(COMPARISON_TYPES)}")
    scenario = manifest["scenario"]
    for field in ("context_capacity", "prompt_tokens", "output_tokens", "concurrency"):
        value = scenario.get(field)
        minimum = 0 if field == "prompt_tokens" else 1
        if not isinstance(value, int) or isinstance(value, bool) or value < minimum:
            errors.append(f"scenario.{field} must be an integer >= {minimum}")
    if scenario.get("cache_state") not in CACHE_STATES:
        errors.append(f"scenario.cache_state must be one of {sorted(CACHE_STATES)}")
    if not isinstance(scenario.get("sampling"), dict):
        errors.append("scenario.sampling must be an object")
    if scenario.get("concurrency") != 1:
        errors.append("this runner currently supports concurrency=1; use an external concurrent load driver")
    arms = manifest["arms"]
    if not arms:
        errors.append("at least one arm is required")
    arm_ids = [arm.get("arm_id") for arm in arms]
    if len(set(arm_ids)) != len(arm_ids) or any(not arm_id for arm_id in arm_ids):
        errors.append("arm_id values must be unique and non-empty")
    for arm in arms:
        if arm.get("role", "candidate") not in {"baseline", "candidate"}:
            errors.append(f"{arm.get('arm_id')}: role must be baseline or candidate")
        if not arm.get("endpoint") and not manifest.get("endpoint"):
            errors.append(f"{arm['arm_id']}: endpoint is required")
    prompts = manifest["prompts"]
    if not prompts:
        errors.append("at least one prompt is required")
    prompt_ids = [prompt.get("prompt_id") for prompt in prompts]
    if len(set(prompt_ids)) != len(prompt_ids) or any(not prompt_id for prompt_id in prompt_ids):
        errors.append("prompt_id values must be unique and non-empty")
    for prompt in prompts:
        if not prompt.get("messages") and not prompt.get("prompt_file"):
            errors.append(f"{prompt.get('prompt_id')}: messages or prompt_file is required")
        if prompt.get("max_tokens", scenario["output_tokens"]) <= 0:
            errors.append(f"{prompt['prompt_id']}: max_tokens must be positive")
    measurement = manifest["measurement"]
    if measurement.get("runs", 0) < 1:
        errors.append("measurement.runs must be at least 1")
    if measurement.get("warmup", 0) < 0:
        errors.append("measurement.warmup must be non-negative")
    schedule = measurement.get("schedule", "sequential")
    if schedule not in {"sequential", "abba"}:
        errors.append("measurement.schedule must be sequential or abba")
    if schedule == "abba":
        if len([arm for arm in arms if arm.get("role") == "baseline"]) != 1 or len([arm for arm in arms if arm.get("role", "candidate") == "candidate"]) != 1:
            errors.append("abba requires exactly one baseline arm and one candidate arm")
        if measurement["runs"] % 2:
            errors.append("abba measurement.runs must be even")
    if manifest["quality"].get("status") not in QUALITY_STATES:
        errors.append(f"quality.status must be one of {sorted(QUALITY_STATES)}")
    if manifest["quality"].get("mode") == "exact-output" and measurement.get("unique_nonce"):
        errors.append("exact-output quality mode requires unique_nonce=false")
    return errors


def load_manifest(path):
    manifest = read_json(path)
    errors = validate_manifest(manifest)
    if errors:
        raise ValueError("Invalid manifest:\n- " + "\n- ".join(errors))
    return manifest


def nested(value, path):
    for part in path.split("."):
        if not isinstance(value, dict) or part not in value:
            return None
        value = value[part]
    return value


def fetch_json(opener, endpoint, path, timeout):
    with opener.open(endpoint.rstrip("/") + path, timeout=timeout) as response:
        return json.loads(response.read())


def preflight(manifest, endpoint_override=None):
    timeout = manifest["measurement"].get("timeout_s", 180)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    results = {}
    for arm in manifest["arms"]:
        endpoint = endpoint_override or arm.get("endpoint") or manifest["endpoint"]
        if endpoint_override and len(manifest["arms"]) > 1:
            raise ValueError("endpoint override is only valid for a single-arm manifest")
        health = fetch_json(opener, endpoint, "/health", timeout)
        if health.get("status") != "ok":
            raise RuntimeError(f"{arm['arm_id']}: engine is not healthy: {health}")
        props = fetch_json(opener, endpoint, "/props", timeout) if arm.get("props", True) else {}
        for path, expected in arm.get("expected_props", {}).items():
            actual = nested(props, path)
            if actual != expected:
                raise RuntimeError(f"{arm['arm_id']}: {path} is {actual!r}, expected {expected!r}")
        results[arm["arm_id"]] = {"endpoint": endpoint, "health": health, "props": props, "checked_at": utc_now()}
    return results


def prompt_messages(manifest_path, prompt):
    if prompt.get("messages"):
        return copy.deepcopy(prompt["messages"])
    prompt_path = Path(prompt["prompt_file"])
    if not prompt_path.is_absolute():
        prompt_path = Path(manifest_path).parent / prompt_path
    return [{"role": "user", "content": prompt_path.read_text(encoding="utf-8")}]


def stream_request(opener, endpoint, model, messages, max_tokens, sampling, timeout, nonce):
    messages = copy.deepcopy(messages)
    if nonce:
        for message in reversed(messages):
            if message.get("role") == "user":
                message["content"] = str(message.get("content", "")) + f"\n[e2e-request-id: {nonce}]"
                break
    body = {"model": model, "messages": messages, "max_tokens": max_tokens, "stream": True}
    body.update(sampling)
    request = urllib.request.Request(
        endpoint.rstrip("/") + "/v1/chat/completions",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    started = time.monotonic()
    ttft_ms = None
    content = []
    reasoning = []
    final = {}
    with opener.open(request, timeout=timeout) as response:
        for raw_line in response:
            line = raw_line.decode("utf-8", "replace").strip()
            if not line.startswith("data:") or line == "data: [DONE]":
                continue
            chunk = json.loads(line[5:].strip())
            final = chunk
            choices = chunk.get("choices") or []
            if not choices:
                continue
            delta = choices[0].get("delta") or {}
            text = delta.get("content") or ""
            thought = delta.get("reasoning_content") or ""
            if (text or thought) and ttft_ms is None:
                ttft_ms = (time.monotonic() - started) * 1000
            content.append(text)
            reasoning.append(thought)
    elapsed_ms = (time.monotonic() - started) * 1000
    if ttft_ms is None:
        raise RuntimeError("no streamed content or reasoning token received")
    timings = final.get("timings") or {}
    text = "".join(content)
    thought = "".join(reasoning)
    return {
        "ttft_ms": ttft_ms,
        "elapsed_ms": elapsed_ms,
        "prompt_ms": timings.get("prompt_ms"),
        "prefill_tps": timings.get("prompt_per_second"),
        "decode_tps": timings.get("predicted_per_second"),
        "prompt_tokens_actual": timings.get("prompt_n"),
        "output_tokens_actual": timings.get("predicted_n"),
        "cached_tokens": timings.get("cache_n"),
        "draft_tokens": timings.get("draft_n"),
        "draft_accepted": timings.get("draft_n_accepted"),
        "content_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "reasoning_sha256": hashlib.sha256(thought.encode("utf-8")).hexdigest(),
        "content": text,
        "reasoning_content": thought,
        "usage": final.get("usage") or {},
    }


def build_tasks(manifest):
    measurement = manifest["measurement"]
    arms = manifest["arms"]
    prompts = manifest["prompts"]
    tasks = []
    warmup = measurement.get("warmup", 0)
    runs = measurement["runs"]
    if measurement.get("cold_start"):
        for arm in arms:
            tasks.append((arm, prompts[0], -1, "cold", -1))
    if measurement.get("schedule", "sequential") == "sequential":
        for arm in arms:
            for prompt in prompts:
                for index in range(warmup):
                    tasks.append((arm, prompt, -1, "warmup", -1))
                for iteration in range(runs):
                    tasks.append((arm, prompt, iteration, "measurement", iteration))
    else:
        baseline = next(arm for arm in arms if arm.get("role") == "baseline")
        candidate = next(arm for arm in arms if arm.get("role", "candidate") == "candidate")
        for prompt in prompts:
            for arm in (baseline, candidate):
                for index in range(warmup):
                    tasks.append((arm, prompt, -1, "warmup", -1))
            for cycle in range(runs // 2):
                for arm in (baseline, candidate, candidate, baseline):
                    tasks.append((arm, prompt, cycle, "measurement", cycle))
    return tasks


def run_experiment(manifest_path, resume=False, endpoint_override=None):
    manifest_path = Path(manifest_path).resolve()
    manifest = load_manifest(manifest_path)
    output_dir = Path(manifest.get("output_dir", manifest_path.parent))
    if not output_dir.is_absolute():
        output_dir = (manifest_path.parent / output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    state_path = output_dir / "run_state.json"
    if resume:
        state = read_json(state_path)
    else:
        state = {"run_id": datetime.datetime.now().strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex[:8], "status": "running", "started_at": utc_now()}
        atomic_json(state_path, state)
        for name in ("runs.jsonl", "summary.json", "decision.json"):
            path = output_dir / name
            if path.exists():
                path.unlink()
    atomic_json(output_dir / "config.json", manifest)
    environment = preflight(manifest, endpoint_override)
    atomic_json(output_dir / "environment.json", {"run_id": state["run_id"], "arms": environment})
    completed = set()
    runs_path = output_dir / "runs.jsonl"
    if resume and runs_path.exists():
        for line in runs_path.read_text(encoding="utf-8").splitlines():
            item = json.loads(line)
            completed.add((item["arm_id"], item["prompt_id"], item["iteration"], item["role"], item["sequence"]))
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    timeout = manifest["measurement"].get("timeout_s", 180)
    tasks = build_tasks(manifest)
    total = len(tasks)
    try:
        for sequence, (arm, prompt, iteration, role, cycle) in enumerate(tasks):
            key = (arm["arm_id"], prompt["prompt_id"], iteration, role, sequence)
            if key in completed:
                continue
            endpoint = endpoint_override or arm.get("endpoint") or manifest["endpoint"]
            nonce = f"{state['run_id']}-{sequence}" if manifest["measurement"].get("unique_nonce") else None
            messages = prompt_messages(manifest_path, prompt)
            result = stream_request(
                opener, endpoint, manifest.get("model", "local"), messages,
                prompt.get("max_tokens", manifest["scenario"]["output_tokens"]),
                manifest["scenario"]["sampling"], timeout, nonce,
            )
            expected = prompt.get("expect_substring")
            quality_passed = expected in result["content"] + result["reasoning_content"] if expected else None
            if not manifest.get("store_content", False):
                result.pop("content")
                result.pop("reasoning_content")
            record = {
                "schema_version": SCHEMA_VERSION,
                "run_id": state["run_id"],
                "experiment_id": manifest["experiment_id"],
                "comparison_type": manifest["comparison_type"],
                "arm_id": arm["arm_id"],
                "arm_role": arm.get("role", "candidate"),
                "prompt_id": prompt["prompt_id"],
                "iteration": iteration,
                "cycle": cycle,
                "sequence": sequence,
                "role": role,
                "timestamp": utc_now(),
                "nonce": nonce,
                "quality_passed": quality_passed,
                **result,
            }
            append_json(runs_path, record)
            state.update({"completed": len(completed) + 1, "total": total, "updated_at": utc_now()})
            completed.add(key)
            atomic_json(state_path, state)
            print(f"{role} {arm['arm_id']}/{prompt['prompt_id']} #{iteration}: TTFT={result['ttft_ms']:.1f}ms decode={result['decode_tps'] or 0:.1f}tok/s", flush=True)
    except Exception:
        state.update({"status": "interrupted", "updated_at": utc_now()})
        atomic_json(state_path, state)
        raise
    state.update({"status": "completed", "completed": total, "total": total, "updated_at": utc_now()})
    atomic_json(state_path, state)
    return runs_path


def percentile(values, fraction):
    values = sorted(values)
    if len(values) == 1:
        return values[0]
    position = (len(values) - 1) * fraction
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return values[lower]
    return values[lower] * (upper - position) + values[upper] * (position - lower)


def stats(values):
    values = [value for value in values if isinstance(value, (int, float)) and math.isfinite(value)]
    if not values:
        return {"n": 0, "median": None, "p10": None, "p90": None, "min": None, "max": None}
    return {
        "n": len(values),
        "median": statistics.median(values),
        "p10": percentile(values, 0.1),
        "p90": percentile(values, 0.9),
        "min": min(values),
        "max": max(values),
    }


def speedup(base, candidate, direction):
    if not base or not candidate:
        return None
    return candidate / base if direction == "higher" else base / candidate


def load_records(path):
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]


def summarize(manifest, records, stage="slow", metric="decode_tps"):
    if metric not in METRIC_DIRECTIONS:
        raise ValueError(f"unsupported metric {metric}")
    direction = METRIC_DIRECTIONS[metric]
    measurements = [record for record in records if record["role"] == "measurement"]
    grouped = defaultdict(list)
    for record in measurements:
        grouped[(record["prompt_id"], record["arm_id"])].append(record)
    arms = {}
    for (prompt_id, arm_id), items in sorted(grouped.items()):
        values = [item.get(metric) for item in items]
        arms.setdefault(arm_id, {})[prompt_id] = {
            **stats(values),
            "quality_passed": all(item.get("quality_passed") is not False for item in items),
            "content_hashes": sorted(set(item["content_sha256"] for item in items)),
            "reasoning_hashes": sorted(set(item["reasoning_sha256"] for item in items)),
        }
    baselines = [arm for arm in manifest["arms"] if arm.get("role") == "baseline"]
    candidates = [arm for arm in manifest["arms"] if arm.get("role", "candidate") == "candidate"]
    comparisons = {}
    noise_values = []
    for baseline in baselines:
        for prompt_stats in arms.get(baseline["arm_id"], {}).values():
            if prompt_stats["median"]:
                noise_values.append((prompt_stats["p90"] - prompt_stats["p10"]) / abs(prompt_stats["median"]))
    max_noise = max(noise_values) if noise_values else None
    noise = "PAUSE" if max_noise is not None and max_noise > 0.20 else "NOISY" if max_noise is not None and max_noise > 0.10 else None
    for baseline in baselines:
        for candidate in candidates:
            base_id = baseline["arm_id"]
            cand_id = candidate["arm_id"]
            prompt_results = {}
            pair_speedups = []
            for prompt_id in sorted(set(arms.get(base_id, {})) | set(arms.get(cand_id, {}))):
                base = arms.get(base_id, {}).get(prompt_id, stats([]))
                cand = arms.get(cand_id, {}).get(prompt_id, stats([]))
                gain = speedup(base.get("median"), cand.get("median"), direction)
                robust = None
                if base.get("p10") is not None and cand.get("p10") is not None:
                    robust = cand["p10"] > base["p90"] if direction == "higher" else cand["p90"] < base["p10"]
                prompt_results[prompt_id] = {"baseline": base, "candidate": cand, "speedup": gain, "robust_win": robust}
                base_pairs = defaultdict(list)
                cand_pairs = defaultdict(list)
                for record in measurements:
                    if record["prompt_id"] != prompt_id or record.get(metric) is None:
                        continue
                    target = base_pairs if record["arm_id"] == base_id else cand_pairs if record["arm_id"] == cand_id else None
                    if target is not None:
                        target[record["iteration"]].append(record[metric])
                for iteration in sorted(set(base_pairs) & set(cand_pairs)):
                    value = speedup(statistics.mean(base_pairs[iteration]), statistics.mean(cand_pairs[iteration]), direction)
                    if value is not None:
                        pair_speedups.append(value)
            gains = [item["speedup"] for item in prompt_results.values() if item["speedup"] is not None]
            overall = statistics.median(gains) if gains else None
            sign_fraction = sum(value > 1 for value in pair_speedups) / len(pair_speedups) if pair_speedups else None
            required = 3 if stage == "fast" else 6
            enough = all(item["baseline"]["n"] >= required and item["candidate"]["n"] >= required for item in prompt_results.values()) and bool(prompt_results)
            quality = all(item["candidate"]["quality_passed"] for item in prompt_results.values()) and bool(prompt_results)
            robust_wins = sum(item["robust_win"] is True for item in prompt_results.values())
            thresholds = manifest.get("thresholds", {})
            min_robust = thresholds.get("min_robust_wins", 1 if stage == "slow" else 0)
            min_sign = thresholds.get("min_sign_fraction", 0.55)
            if manifest["quality"].get("mode") == "exact-output":
                for prompt_id, item in prompt_results.items():
                    for field in ("content_hashes", "reasoning_hashes"):
                        base_hashes = set(arms[base_id][prompt_id][field])
                        cand_hashes = set(arms[cand_id][prompt_id][field])
                        quality = quality and base_hashes == cand_hashes and len(base_hashes) == 1
            if noise == "PAUSE":
                verdict = "pause"
            elif not enough:
                verdict = "suspect" if stage == "slow" else "insufficient"
            elif not quality or overall is None or overall <= 1:
                verdict = "drop"
            elif stage == "fast":
                verdict = "candidate"
            elif robust_wins < min_robust or sign_fraction is None or sign_fraction < min_sign:
                verdict = "suspect"
            else:
                verdict = "keep"
            comparisons[f"{base_id}->{cand_id}"] = {
                "verdict": verdict,
                "overall_speedup": overall,
                "improvement_pct": (overall - 1) * 100 if overall is not None else None,
                "robust_wins": robust_wins,
                "sign_fraction": sign_fraction,
                "paired_samples": len(pair_speedups),
                "quality_passed": quality,
                "prompts": prompt_results,
            }
    return {
        "schema_version": SCHEMA_VERSION,
        "experiment_id": manifest["experiment_id"],
        "comparison_type": manifest["comparison_type"],
        "scenario": manifest["scenario"],
        "quality": manifest["quality"],
        "metric": metric,
        "direction": direction,
        "stage": stage,
        "noise": noise,
        "max_baseline_spread": max_noise,
        "arms": arms,
        "comparisons": comparisons,
        "generated_at": utc_now(),
    }


def screen_experiment(manifest_path, stage="slow", metric="decode_tps"):
    manifest_path = Path(manifest_path).resolve()
    manifest = load_manifest(manifest_path)
    output_dir = Path(manifest.get("output_dir", manifest_path.parent))
    if not output_dir.is_absolute():
        output_dir = (manifest_path.parent / output_dir).resolve()
    summary = summarize(manifest, load_records(output_dir / "runs.jsonl"), stage, metric)
    atomic_json(output_dir / "summary.json", summary)
    return summary


def gate_experiment(manifest_path, release=False):
    manifest_path = Path(manifest_path).resolve()
    manifest = load_manifest(manifest_path)
    output_dir = Path(manifest.get("output_dir", manifest_path.parent))
    if not output_dir.is_absolute():
        output_dir = (manifest_path.parent / output_dir).resolve()
    summary = read_json(output_dir / "summary.json")
    reasons = []
    if release:
        if manifest["quality"].get("status") != "release" or manifest["quality"].get("release_passed") is not True:
            reasons.append("release quality evidence is incomplete")
        if summary["stage"] != "slow":
            reasons.append("release requires a slow-screen summary")
        artifact = manifest.get("artifact", {})
        for field in ("engine_commit", "source_diff_sha256", "binary_sha256", "model_sha256"):
            if not artifact.get(field) or artifact.get(field) == "record-me":
                reasons.append(f"release artifact.{field} is missing")
    if summary["noise"] == "PAUSE":
        reasons.append("measurement noise requires a pause")
    for name, comparison in summary["comparisons"].items():
        required = "keep" if release else "candidate"
        allowed = {"keep"} if release else {"candidate", "keep"}
        if comparison["verdict"] not in allowed:
            reasons.append(f"{name}: verdict {comparison['verdict']} does not meet {required} gate")
    if not summary["comparisons"]:
        reasons.append("a baseline/candidate comparison is required")
    decision = {
        "experiment_id": manifest["experiment_id"],
        "gate": "release" if release else "candidate",
        "status": "reject" if reasons else "pass",
        "reasons": reasons,
        "decided_at": utc_now(),
    }
    atomic_json(output_dir / "decision.json", decision)
    return decision


def main(argv=None):
    parser = argparse.ArgumentParser(description="End-to-end inference experiment runner and gates")
    subparsers = parser.add_subparsers(dest="command", required=True)
    for name in ("validate", "run", "screen", "gate", "report"):
        sub = subparsers.add_parser(name)
        sub.add_argument("--manifest", required=True)
        if name == "run":
            sub.add_argument("--resume", action="store_true")
            sub.add_argument("--endpoint")
        if name == "screen":
            sub.add_argument("--stage", choices=["fast", "slow"], default="slow")
            sub.add_argument("--metric", choices=sorted(METRIC_DIRECTIONS), default="decode_tps")
        if name == "gate":
            sub.add_argument("--release", action="store_true")
        if name == "report":
            sub.add_argument("--html", action="store_true")
    args = parser.parse_args(argv)
    if args.command == "validate":
        manifest = load_manifest(args.manifest)
        print(f"valid: {manifest['experiment_id']}")
        return 0
    if args.command == "run":
        print(run_experiment(args.manifest, args.resume, args.endpoint))
        return 0
    if args.command == "screen":
        summary = screen_experiment(args.manifest, args.stage, args.metric)
        print(json.dumps({"noise": summary["noise"], "comparisons": {name: item["verdict"] for name, item in summary["comparisons"].items()}}, ensure_ascii=False))
        return 2 if summary["noise"] == "PAUSE" else 0
    if args.command == "gate":
        decision = gate_experiment(args.manifest, args.release)
        print(json.dumps(decision, ensure_ascii=False))
        return 0 if decision["status"] == "pass" else 3
    if args.command == "report":
        from report import generate_report
        print(generate_report(args.manifest, args.html))
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
