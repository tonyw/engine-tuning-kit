#!/usr/bin/env python3
import copy
import json
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import e2e
import report


def manifest():
    return {
        "schema_version": 1,
        "experiment_id": "selftest",
        "hypothesis": "candidate improves decode",
        "comparison_type": "single-factor",
        "model": "mock",
        "scenario": {
            "context_capacity": 32768,
            "prompt_tokens": 8,
            "output_tokens": 8,
            "concurrency": 1,
            "cache_state": "warm",
            "sampling": {"temperature": 0},
        },
        "arms": [
            {"arm_id": "base", "role": "baseline", "endpoint": "http://127.0.0.1:8082"},
            {"arm_id": "cand", "role": "candidate", "endpoint": "http://127.0.0.1:8084"},
        ],
        "prompts": [{"prompt_id": "p", "messages": [{"role": "user", "content": "test"}], "max_tokens": 8}],
        "measurement": {"runs": 6, "warmup": 1, "schedule": "abba", "unique_nonce": False},
        "quality": {"status": "smoke", "mode": "exact-output"},
    }


def records(base_values=None, cand_values=None, pairs=True):
    base_values = base_values or [100, 101, 102, 103, 104, 105]
    cand_values = cand_values or [110, 111, 112, 113, 114, 115]
    result = []
    for arm_id, arm_role, values in (("base", "baseline", base_values), ("cand", "candidate", cand_values)):
        for index, value in enumerate(values):
            result.append({
                "role": "measurement", "arm_id": arm_id, "arm_role": arm_role, "prompt_id": "p",
                "iteration": index if pairs else index + (10 if arm_id == "cand" else 0),
                "decode_tps": value, "ttft_ms": value, "prefill_tps": 1000, "elapsed_ms": 100,
                "content_sha256": "same", "reasoning_sha256": "same", "quality_passed": True,
                "draft_tokens": 6, "draft_accepted": 3,
            })
    return result


def test_manifest_contract():
    valid = manifest()
    assert e2e.validate_manifest(valid) == []
    missing = copy.deepcopy(valid)
    del missing["scenario"]["prompt_tokens"]
    assert any("prompt_tokens" in error for error in e2e.validate_manifest(missing))
    nonce = copy.deepcopy(valid)
    nonce["measurement"]["unique_nonce"] = True
    assert any("exact-output" in error for error in e2e.validate_manifest(nonce))
    odd = copy.deepcopy(valid)
    odd["measurement"]["runs"] = 5
    assert any("must be even" in error for error in e2e.validate_manifest(odd))
    concurrent = copy.deepcopy(valid)
    concurrent["scenario"]["concurrency"] = 2
    assert any("concurrency=1" in error for error in e2e.validate_manifest(concurrent))


def test_abba_schedule():
    tasks = e2e.build_tasks(manifest())
    measured = [task for task in tasks if task[3] == "measurement"]
    assert len(measured) == 12
    assert [task[0]["arm_id"] for task in measured[:4]] == ["base", "cand", "cand", "base"]
    assert sum(task[0]["arm_id"] == "base" for task in measured) == 6
    assert sum(task[0]["arm_id"] == "cand" for task in measured) == 6


def test_slow_keep_and_pair_gate():
    summary = e2e.summarize(manifest(), records(), "slow", "decode_tps")
    comparison = summary["comparisons"]["base->cand"]
    assert comparison["verdict"] == "keep", comparison
    assert comparison["sign_fraction"] == 1
    assert comparison["robust_wins"] == 1
    missing_pairs = e2e.summarize(manifest(), records(pairs=False), "slow", "decode_tps")
    assert missing_pairs["comparisons"]["base->cand"]["verdict"] == "suspect"
    changed_reasoning = records()
    for item in changed_reasoning:
        if item["arm_id"] == "cand":
            item["reasoning_sha256"] = "different"
    mismatch = e2e.summarize(manifest(), changed_reasoning, "slow", "decode_tps")
    assert mismatch["comparisons"]["base->cand"]["verdict"] == "drop"


def test_noise_pause():
    noisy = records(base_values=[40, 160, 45, 155, 50, 150])
    summary = e2e.summarize(manifest(), noisy, "slow", "decode_tps")
    assert summary["noise"] == "PAUSE"
    assert summary["comparisons"]["base->cand"]["verdict"] == "pause"


def test_ttft_direction():
    base = [100, 101, 102, 103, 104, 105]
    cand = [80, 81, 82, 83, 84, 85]
    summary = e2e.summarize(manifest(), records(base, cand), "slow", "ttft_ms")
    assert summary["comparisons"]["base->cand"]["verdict"] == "keep"
    assert summary["comparisons"]["base->cand"]["improvement_pct"] > 20


class MockHandler(BaseHTTPRequestHandler):
    requests = 0

    def log_message(self, *args):
        pass

    def reply(self, body, content_type="application/json"):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/health":
            self.reply('{"status":"ok"}')
        elif self.path == "/props":
            self.reply('{"context_size":32768}')
        else:
            self.send_error(404)

    def do_POST(self):
        type(self).requests += 1
        length = int(self.headers.get("Content-Length", 0))
        self.rfile.read(length)
        chunks = [
            {"choices": [{"delta": {"reasoning_content": "ready"}}]},
            {"choices": [{"delta": {"content": "done"}}]},
            {"choices": [], "timings": {"prompt_n": 8, "prompt_ms": 8, "prompt_per_second": 1000, "predicted_n": 4, "predicted_ms": 40, "predicted_per_second": 100, "cache_n": 0, "draft_n": 6, "draft_n_accepted": 3}},
        ]
        body = "".join("data: " + json.dumps(chunk) + "\n\n" for chunk in chunks) + "data: [DONE]\n\n"
        self.reply(body, "text/event-stream")


def single_arm_manifest(endpoint, output_dir):
    value = manifest()
    value["arms"] = [{"arm_id": "only", "role": "candidate", "endpoint": endpoint, "expected_props": {"context_size": 32768}}]
    value["prompts"][0]["expect_substring"] = "done"
    value["measurement"].update({"runs": 1, "warmup": 1, "schedule": "sequential", "cold_start": True})
    value["scenario"]["cache_state"] = "cold"
    value["quality"] = {"status": "smoke"}
    value["output_dir"] = str(output_dir)
    return value


def test_real_stream_runner_and_report():
    MockHandler.requests = 0
    server = ThreadingHTTPServer(("127.0.0.1", 0), MockHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            endpoint = f"http://127.0.0.1:{server.server_address[1]}"
            manifest_path = root / "experiment.json"
            manifest_path.write_text(json.dumps(single_arm_manifest(endpoint, root / "out")), encoding="utf-8")
            e2e.run_experiment(manifest_path)
            assert MockHandler.requests == 3
            stored = e2e.load_records(root / "out" / "runs.jsonl")
            assert [item["role"] for item in stored] == ["cold", "warmup", "measurement"]
            assert all(item["ttft_ms"] is not None for item in stored)
            assert stored[-1]["decode_tps"] == 100
            assert stored[-1]["quality_passed"] is True
            assert all("content" not in item and "reasoning_content" not in item for item in stored)
            e2e.run_experiment(manifest_path, resume=True)
            assert MockHandler.requests == 3
            summary = e2e.screen_experiment(manifest_path, "fast", "decode_tps")
            assert summary["comparisons"] == {}
            report_path = report.generate_report(manifest_path, True)
            assert report_path.exists()
            assert (root / "out" / "report.svg").exists()
            assert (root / "out" / "report.html").exists()
            decision = e2e.gate_experiment(manifest_path, True)
            assert decision["status"] == "reject"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


if __name__ == "__main__":
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_") and callable(value)]
    for test in tests:
        test()
        print("ok", test.__name__)
    print(f"all {len(tests)} self-tests passed")
