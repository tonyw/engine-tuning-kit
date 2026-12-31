import argparse
import csv
import json
import math
import os
import re
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import psutil

ROOT = Path(__file__).resolve().parent
STATIC = {
    "/": (ROOT / "index.html", "text/html; charset=utf-8"),
    "/index.html": (ROOT / "index.html", "text/html; charset=utf-8"),
    "/app.js": (ROOT / "app.js", "text/javascript; charset=utf-8"),
    "/styles.css": (ROOT / "styles.css", "text/css; charset=utf-8"),
}
METRIC_NAMES = {
    "llamacpp:prompt_tokens_total": "prompt_tokens_total",
    "llamacpp:prompt_tokens_cached_total": "prompt_cached_total",
    "llamacpp:prompt_seconds_total": "prompt_seconds_total",
    "llamacpp:prompt_tokens_seconds": "prompt_tps",
    "llamacpp:tokens_predicted_total": "predicted_tokens_total",
    "llamacpp:tokens_predicted_seconds_total": "predicted_seconds_total",
    "llamacpp:predicted_tokens_seconds": "decode_tps",
    "llamacpp:requests_processing": "requests_processing",
    "llamacpp:requests_deferred": "requests_deferred",
    "llamacpp:n_tokens_max": "context_high_water",
    "llamacpp:n_decode_total": "decode_calls_total",
    "llamacpp:n_busy_slots_per_decode": "busy_slots_per_decode",
    "llamacpp:spec_decode_num_draft_tokens_total": "draft_tokens_total",
    "llamacpp:spec_decode_num_accepted_tokens_total": "draft_accepted_total",
    "llamacpp:spec_decode_num_drafts_total": "draft_steps_total",
}


def finite(value):
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def tail_log(path, max_lines=500, max_bytes=2097152):
    file_path = Path(path)
    if not file_path.is_file():
        return {"exists": False, "path": str(file_path), "lines": [], "size": 0, "modified": None}
    size = file_path.stat().st_size
    with file_path.open("rb") as handle:
        handle.seek(max(0, size - max_bytes))
        data = handle.read()
    lines = data.decode("utf-8", "replace").splitlines()[-max_lines:]
    return {
        "exists": True,
        "path": str(file_path),
        "lines": lines,
        "size": size,
        "modified": file_path.stat().st_mtime,
    }


def experiment_snapshot(directory):
    if directory is None:
        return {"enabled": False}
    root = Path(directory)

    def load_json(name):
        path = root / name
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None

    config = load_json("config.json") or {}
    public_config = {key: value for key, value in config.items() if key != "prompts"}
    public_config["prompts"] = [
        {key: prompt.get(key) for key in ("prompt_id", "max_tokens") if key in prompt}
        for prompt in config.get("prompts", [])
    ]
    runs = []
    runs_path = root / "runs.jsonl"
    if runs_path.is_file():
        for line in tail_log(runs_path, max_lines=100, max_bytes=4194304)["lines"]:
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            item.pop("content", None)
            item.pop("reasoning_content", None)
            item.pop("nonce", None)
            runs.append(item)
    return {
        "enabled": True,
        "path": str(root),
        "config": public_config,
        "state": load_json("run_state.json"),
        "summary": load_json("summary.json"),
        "decision": load_json("decision.json"),
        "runs": runs,
    }


class Collector:
    def __init__(self, upstream):
        self.upstream = upstream.rstrip("/")
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self.gpu_cache = {"time": 0.0, "data": None}
        self.gpu_lock = threading.Lock()
        self.server_process = None
        self.started_at = time.time()
        self.task_samples = {}
        self.task_lock = threading.Lock()

    def fetch(self, path):
        request = urllib.request.Request(self.upstream + path)
        with self.opener.open(request, timeout=4) as response:
            return response.read().decode("utf-8", "replace")

    def fetch_json(self, path):
        return json.loads(self.fetch(path))

    def try_json(self, path):
        try:
            return self.fetch_json(path), None
        except Exception as exc:
            return None, str(exc)

    def gpu_stats(self):
        with self.gpu_lock:
            now = time.time()
            if self.gpu_cache["data"] is not None and now - self.gpu_cache["time"] < 1.0:
                return self.gpu_cache["data"]
            query = ",".join([
                "name", "utilization.gpu", "utilization.memory", "memory.used",
                "memory.total", "temperature.gpu", "fan.speed", "power.draw",
                "power.limit", "clocks.sm", "clocks.mem",
            ])
            try:
                output = subprocess.check_output([
                    "nvidia-smi", f"--query-gpu={query}", "--format=csv,noheader,nounits",
                ], timeout=5).decode("utf-8", "replace")
                row = next(csv.reader([output.strip().splitlines()[0]]))
                values = [item.strip() for item in row]
                data = {
                    "name": values[0],
                    "utilization_pct": finite(values[1]),
                    "memory_controller_pct": finite(values[2]),
                    "memory_used_mib": finite(values[3]),
                    "memory_total_mib": finite(values[4]),
                    "temperature_c": finite(values[5]),
                    "fan_pct": finite(values[6]),
                    "power_w": finite(values[7]),
                    "power_limit_w": finite(values[8]),
                    "clock_sm_mhz": finite(values[9]),
                    "clock_memory_mhz": finite(values[10]),
                    "error": None,
                }
            except Exception as exc:
                data = {"error": str(exc)}
            self.gpu_cache = {"time": now, "data": data}
            return data

    def find_server_process(self, port):
        if self.server_process is not None and self.server_process.is_running():
            return self.server_process
        self.server_process = None
        for process in psutil.process_iter(["name", "cmdline"]):
            try:
                if not process.info["name"] or "llama-server" not in process.info["name"].lower():
                    continue
                command = process.info["cmdline"] or []
                if "--port" in command and str(port) not in command[command.index("--port") + 1:command.index("--port") + 2]:
                    continue
                self.server_process = process
                process.cpu_percent(None)
                break
            except (psutil.Error, ValueError):
                continue
        return self.server_process

    @staticmethod
    def argument(command, name, default=None):
        try:
            return command[command.index(name) + 1]
        except (ValueError, IndexError):
            return default

    def process_stats(self, port):
        process = self.find_server_process(port)
        if process is None:
            return {}
        try:
            with process.oneshot():
                command = process.cmdline()
                memory = process.memory_info()
                return {
                    "pid": process.pid,
                    "uptime_s": max(0, time.time() - process.create_time()),
                    "cpu_pct": finite(process.cpu_percent(None)),
                    "rss_mib": memory.rss / 1048576,
                    "threads": process.num_threads(),
                    "command": command,
                    "kv_k": self.argument(command, "--cache-type-k"),
                    "kv_v": self.argument(command, "--cache-type-v"),
                    "cpu_moe_layers": self.argument(command, "--n-cpu-moe"),
                    "moe_cache_mib": self.argument(command, "--moe-cache-mib"),
                    "spec_type": self.argument(command, "--spec-type"),
                    "draft_n": self.argument(command, "--spec-draft-n-max"),
                    "load_mode": self.argument(command, "--load-mode"),
                }
        except psutil.Error as exc:
            return {"error": str(exc)}

    @staticmethod
    def system_stats():
        memory = psutil.virtual_memory()
        return {
            "cpu_name": os.environ.get("PROCESSOR_IDENTIFIER", f"{psutil.cpu_count(logical=True)} logical CPUs"),
            "cpu_pct": finite(psutil.cpu_percent(None)),
            "cpu_count": psutil.cpu_count(logical=True),
            "memory_used_gib": memory.used / 1073741824,
            "memory_total_gib": memory.total / 1073741824,
            "memory_pct": finite(memory.percent),
        }

    @staticmethod
    def parse_metrics(text):
        values = {name: 0.0 for name in METRIC_NAMES.values()}
        accepted_per_position = {}
        for line in text.splitlines():
            if not line or line.startswith("#"):
                continue
            match = re.match(r"^([^\s{]+)(?:\{([^}]*)\})?\s+([-+0-9.eE]+)", line)
            if not match:
                continue
            name, labels, raw_value = match.groups()
            value = finite(raw_value)
            if name in METRIC_NAMES:
                values[METRIC_NAMES[name]] = value
            elif name == "llamacpp:spec_decode_num_accepted_tokens_per_pos_total":
                position = re.search(r'position="(\d+)"', labels or "")
                if position:
                    accepted_per_position[int(position.group(1))] = value
        draft = values["draft_tokens_total"]
        values["draft_acceptance_pct"] = 100 * values["draft_accepted_total"] / draft if draft else None
        values["accepted_per_position"] = accepted_per_position
        return values

    @staticmethod
    def slot_stats(slot):
        next_token = slot.get("next_token") or {}
        if isinstance(next_token, list):
            next_token = next_token[0] if next_token else {}
        return {
            "id": slot.get("id"),
            "processing": bool(slot.get("is_processing")),
            "task_id": slot.get("id_task"),
            "prompt_tokens": slot.get("n_prompt_tokens"),
            "prompt_processed": slot.get("n_prompt_tokens_processed"),
            "decoded": next_token.get("n_decoded"),
            "speculative": bool(slot.get("speculative")),
        }

    def add_live_rates(self, metrics, slots):
        now = time.time()
        active = {}
        prompt_rates = []
        decode_rates = []
        for slot in slots:
            if not slot["processing"]:
                continue
            key = (slot["id"], slot["task_id"])
            prompt = slot["prompt_processed"] or 0
            decoded = slot["decoded"] or 0
            with self.task_lock:
                initial = self.task_samples.get(key)
                if initial is None:
                    initial = {"time": now, "prompt": prompt, "decoded": decoded}
                active[key] = initial
            elapsed = now - initial["time"]
            if elapsed < 1:
                continue
            if slot["prompt_tokens"] and prompt < slot["prompt_tokens"] and prompt > initial["prompt"]:
                prompt_rates.append((prompt - initial["prompt"]) / elapsed)
            if decoded > initial["decoded"]:
                decode_rates.append((decoded - initial["decoded"]) / elapsed)
        with self.task_lock:
            self.task_samples = active
        if prompt_rates:
            metrics["prompt_tps"] = sum(prompt_rates) / len(prompt_rates)
            metrics["throughput_source"] = "slots"
        if decode_rates:
            metrics["decode_tps"] = sum(decode_rates) / len(decode_rates)
            metrics["throughput_source"] = "slots"

    def snapshot(self, port):
        with ThreadPoolExecutor(max_workers=4) as executor:
            health_future = executor.submit(self.try_json, "/health")
            props_future = executor.submit(self.try_json, "/props")
            slots_future = executor.submit(self.try_json, "/slots")
            try:
                metrics_text = self.fetch("/metrics")
                metrics = self.parse_metrics(metrics_text)
                metrics_enabled = True
                metrics_error = None
            except Exception as exc:
                metrics = {name: None for name in METRIC_NAMES.values()}
                metrics.update({"draft_acceptance_pct": None, "accepted_per_position": {}})
                metrics_enabled = False
                metrics_error = str(exc)
            health, health_error = health_future.result()
            props, props_error = props_future.result()
            slots, slots_error = slots_future.result()
        props = props or {}
        slots = slots if isinstance(slots, list) else []
        slot_summaries = [self.slot_stats(slot) for slot in slots]
        self.add_live_rates(metrics, slot_summaries)
        process = self.process_stats(port)
        healthy = bool(health and health.get("status") == "ok")
        return {
            "timestamp": time.time(),
            "monitor_uptime_s": time.time() - self.started_at,
            "engine": {
                "status": "online" if healthy else "offline",
                "model_path": props.get("model_path"),
                "model_ftype": props.get("model_ftype"),
                "build": props.get("build_info"),
                "context_size": props.get("n_ctx") or props.get("default_generation_settings", {}).get("n_ctx"),
                "total_slots": props.get("total_slots"),
                "active_slots": sum(bool(slot.get("is_processing")) for slot in slots),
                "slots": slot_summaries,
                "metrics_enabled": metrics_enabled,
                "errors": [error for error in [health_error, props_error, slots_error, metrics_error] if error],
                **process,
            },
            "metrics": metrics,
            "hardware": {
                "gpu": self.gpu_stats(),
                **self.system_stats(),
            },
        }


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    collector = None
    upstream_port = 8082
    log_files = {}
    experiment_dir = None

    def log_message(self, format_string, *args):
        pass

    def send_bytes(self, body, content_type, status=200):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, value, status=200):
        self.send_bytes(json.dumps(value, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8", status)

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/api/status":
            try:
                self.send_json(self.collector.snapshot(self.upstream_port))
            except Exception as exc:
                self.send_json({"error": str(exc)}, 500)
            return
        if path == "/api/logs":
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            source = query.get("source", ["engine"])[0]
            if source not in self.log_files:
                self.send_json({"error": "unknown log source"}, 404)
                return
            try:
                lines = min(1000, max(20, int(query.get("lines", ["500"])[0])))
                self.send_json(tail_log(self.log_files[source], lines))
            except Exception as exc:
                self.send_json({"error": str(exc)}, 500)
            return
        if path == "/api/experiment":
            try:
                self.send_json(experiment_snapshot(self.experiment_dir))
            except Exception as exc:
                self.send_json({"error": str(exc)}, 500)
            return
        if path == "/health":
            self.send_json({"status": "ok"})
            return
        static = STATIC.get(path)
        if static is None:
            self.send_json({"error": "not found"}, 404)
            return
        file_path, content_type = static
        self.send_bytes(file_path.read_bytes(), content_type)


def main():
    parser = argparse.ArgumentParser(description="Local llama.cpp engine and hardware dashboard")
    parser.add_argument("--upstream", default="http://127.0.0.1:8082")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8083)
    parser.add_argument("--log-file", default=r"F:\tmp\qwen4-server.log", help="llama-server console log")
    parser.add_argument("--proxy-log", default=r"F:\tmp\proxy_watchdog.log", help="GPU proxy watchdog log")
    parser.add_argument("--experiment-dir", help="optional e2e-iter output directory")
    args = parser.parse_args()
    Handler.collector = Collector(args.upstream)
    Handler.upstream_port = args.upstream.rsplit(":", 1)[-1].split("/", 1)[0]
    Handler.log_files = {"engine": args.log_file, "proxy": args.proxy_log}
    Handler.experiment_dir = args.experiment_dir
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"Engine dashboard: http://{args.host}:{args.port} (upstream {args.upstream})", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
