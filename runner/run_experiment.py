"""Раннер: план прогонов, запуск SUT и генератора, манифест каждого прогона.

  python runner/run_experiment.py --config configs/experiment.yaml --out results/raw [--mode docker|native]
                                  [--set load.duration_seconds=15] [--resume]
"""
from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import os
import platform
import random
import shutil
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import psutil
import yaml

ROOT = Path(__file__).resolve().parents[1]
NATIVE_CMD = {
    "ws": ["node", "sut/ws-node/server.js"],
    "socketio": ["node", "sut/socketio-node/server.js"],
    "go": ["sut/go/bin/server"],
}


def sh(*args, env=None, check=True):
    r = subprocess.run(args, check=check, capture_output=True, text=True, cwd=ROOT,
                       env={**os.environ, **(env or {})})
    return r.stdout.strip()


def load_config(path, overrides):
    cfg = yaml.safe_load(Path(path).read_text())
    for item in overrides:
        key, val = item.split("=", 1)
        node = cfg
        parts = key.split(".")
        for p in parts[:-1]:
            node = node[p]
        node[parts[-1]] = yaml.safe_load(val)
    return cfg


def build_plan(cfg):
    plan = [dict(zip(cfg["factors"], combo), rep=r)
            for combo in itertools.product(*cfg["factors"].values())
            for r in range(cfg["repetitions"])]
    if cfg.get("randomize_order", True):
        random.Random(cfg["seed"]).shuffle(plan)
    return plan


def cpu_model():
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return platform.processor()


def host_info():
    return {"os": platform.platform(), "machine": platform.machine(), "cpu_model": cpu_model(),
            "cpu_count": os.cpu_count(), "ram_gb": round(psutil.virtual_memory().total / 2**30, 1),
            "python": platform.python_version(),
            "on_ac_power": (psutil.sensors_battery().power_plugged
                            if hasattr(psutil, "sensors_battery") and psutil.sensors_battery() else None)}


def file_sha256(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def env_info(mode):
    info = {"mode": mode, "host": host_info()}
    if mode == "docker":
        info["docker"] = sh("docker", "version", "--format", "{{json .}}", check=False)
        images = sh("docker", "compose", "images", "--format", "json", check=False)
        info["images"] = images
        info["image_digests"] = sh("docker", "compose", "config", "--images", check=False).split()
    else:
        info["node"] = sh("node", "--version")
        info["go"] = sh("go", "version", check=False)
        info["lockfiles_sha256"] = {
            p: file_sha256(ROOT / p) for p in
            ["uv.lock", "sut/ws-node/package-lock.json", "sut/socketio-node/package-lock.json", "sut/go/go.sum"]}
    return info


class Native:
    """Запуск без Docker (отладка и среды без Docker): процессы закрепляются через taskset."""

    def __init__(self, cfg):
        self.res = cfg["resources"]
        self.proc = None

    def start_sut(self, impl):
        cmd = ["taskset", "-c", str(self.res["sut_cpuset"])] + NATIVE_CMD[impl]
        self.proc = subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.ps = psutil.Process(self.proc.pid)
        return "127.0.0.1"

    def stop_sut(self):
        if self.proc:
            self.proc.terminate()
            self.proc.wait(timeout=10)
            self.proc = None

    def sut_cpu_sample(self):
        t = self.ps.cpu_times()
        return t.user + t.system, time.perf_counter()

    def sut_rss_mb(self):
        return self.ps.memory_info().rss / 2**20

    def generator(self, args):
        py = str(ROOT / ".venv/bin/python") if (ROOT / ".venv/bin/python").exists() else sys.executable
        cmd = ["taskset", "-c", str(self.res["load_cpuset"]), py, "load/generator.py"] + args
        return subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)


class Docker:
    def __init__(self, cfg):
        r = cfg["resources"]
        self.env = {"SUT_CPUS": str(r["sut_cpus"]), "SUT_MEM": str(r["sut_mem"]),
                    "SUT_CPUSET": str(r["sut_cpuset"]), "LOAD_CPUS": str(r["load_cpus"]),
                    "LOAD_CPUSET": str(r["load_cpuset"]),
                    "HOST_UID": str(os.getuid()), "HOST_GID": str(os.getgid())}
        self.svc = None

    def start_sut(self, impl):
        self.svc = f"sut-{impl}"
        sh("docker", "compose", "up", "-d", "--force-recreate", self.svc, env=self.env)
        # SUT в сети compose; healthz проверяет генератор изнутри сети, здесь ждём запуск контейнера
        time.sleep(3)
        self.cid = sh("docker", "compose", "ps", "-q", self.svc, env=self.env)
        return self.svc

    def stop_sut(self):
        if self.svc:
            sh("docker", "compose", "rm", "-sf", self.svc, env=self.env, check=False)
            self.svc = None

    def sut_cpu_sample(self):
        # cgroup v2: cpu.stat внутри контейнера (usage_usec)
        out = sh("docker", "exec", self.cid, "cat", "/sys/fs/cgroup/cpu.stat", check=False)
        for line in out.splitlines():
            if line.startswith("usage_usec"):
                return int(line.split()[1]) / 1e6, time.perf_counter()
        return float("nan"), time.perf_counter()

    def sut_rss_mb(self):
        out = sh("docker", "stats", "--no-stream", "--format", "{{.MemUsage}}", self.cid, env=self.env, check=False)
        try:
            v = out.split("/")[0].strip()
            num = float(''.join(c for c in v if c.isdigit() or c == '.'))
            return num * (1024 if "GiB" in v else 1)
        except ValueError:
            return float("nan")

    def generator(self, args):
        # внутри контейнера результаты пишутся в /results (= results/raw)
        args = [a.replace(str(ROOT / "results"), "/results") for a in args]
        cmd = ["docker", "compose", "--profile", "run", "run", "--rm", "load", "python", "generator.py"] + args
        return subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, env={**os.environ, **self.env})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="configs/experiment.yaml")
    ap.add_argument("--out", default="results/raw")
    ap.add_argument("--mode", choices=["docker", "native"], default="docker")
    ap.add_argument("--set", action="append", default=[], help="переопределение: ключ.подключ=значение")
    ap.add_argument("--resume", action="store_true", help="пропустить прогоны с готовым манифестом")
    a = ap.parse_args()

    cfg = load_config(a.config, a.set)
    out = (ROOT / a.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    plan = build_plan(cfg)
    (out / "plan.json").write_text(json.dumps({"config": cfg, "plan": plan}, indent=2))
    backend = Docker(cfg) if a.mode == "docker" else Native(cfg)
    env = env_info(a.mode)
    load = cfg["load"]
    mode = cfg.get("mode", "broadcast")
    git_commit = sh("git", "rev-parse", "HEAD", check=False) or "no-git"
    git_dirty = bool(sh("git", "status", "--porcelain", check=False))
    print(f"план: {len(plan)} прогонов, режим {a.mode}, git {git_commit[:8]} dirty={git_dirty}")

    for i, p in enumerate(plan, 1):
        run_id = f"{i:03d}_{p['impl']}_n{p['n']}_rep{p['rep']}"
        mpath = out / f"{run_id}.json"
        if a.resume and mpath.exists():
            continue
        print(f"[{i}/{len(plan)}] {run_id}", flush=True)
        started = datetime.now(timezone.utc).isoformat()
        host = backend.start_sut(p["impl"])
        time.sleep(1.5)
        sut_a = backend.sut_cpu_sample()
        args = ["--impl", p["impl"], "--host", host, "--n", str(p["n"]), "--mode", mode,
                "--senders", str(load["senders"]), "--rate", str(load["rate"]), "--size", str(load["size"]),
                "--warmup-seconds", str(load["warmup_seconds"]), "--duration-seconds", str(load["duration_seconds"]),
                "--drain-seconds", str(load["drain_seconds"]), "--processes", str(load["processes"]),
                "--seed", str(cfg["seed"]), "--out", str(out / run_id)]
        # окно CPU SUT: от конца подключения до конца измерения (грубая оценка по полному прогону)
        r = backend.generator(args)
        sut_b = backend.sut_cpu_sample()
        rss = backend.sut_rss_mb()
        backend.stop_sut()
        ok = r.returncode == 0
        if not ok:
            print(r.stdout[-500:], r.stderr[-1500:])
        total_s = sut_b[1] - sut_a[1]
        manifest = {
            "run_id": run_id, "order": i, "ok": ok, "params": {k: v for k, v in p.items() if k != "rep"},
            "repetition": p["rep"], "seed": cfg["seed"], "config_name": cfg["name"],
            "git_commit": git_commit, "git_dirty": git_dirty, "config_sha256": file_sha256(ROOT / a.config),
            "overrides": a.set, "load": load, "scenario_mode": mode, "resources": cfg["resources"],
            "environment": env, "started_at": started, "finished_at": datetime.now(timezone.utc).isoformat(),
            "sut_cpu_cores_avg": (sut_b[0] - sut_a[0]) / total_s if total_s > 0 else None,
            "sut_rss_mb": rss, "generator_stdout": r.stdout.strip().splitlines()[-1:] if r.stdout else [],
        }
        mpath.write_text(json.dumps(manifest, indent=2, ensure_ascii=False))
        if not ok:
            sys.exit(f"прогон {run_id} завершился с ошибкой")
        time.sleep(cfg.get("pause_seconds", 10))


if __name__ == "__main__":
    main()
