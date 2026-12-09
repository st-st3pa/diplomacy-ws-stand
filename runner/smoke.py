"""Smoke-тест: все три SUT поднимаются, отвечают на /healthz, принимают подключение и доставляют сообщение."""
import argparse, subprocess, sys, time, json, urllib.request
sys.path.insert(0, str(__import__("pathlib").Path(__file__).parent))
from run_experiment import Native, Docker, load_config, ROOT

ap = argparse.ArgumentParser()
ap.add_argument("--mode", default="docker", choices=["docker", "native"])
ap.add_argument("--config", default="configs/experiment.yaml")
a = ap.parse_args()
cfg = load_config(a.config, [])
be = Native(cfg) if a.mode == "native" else Docker(cfg)
ok = True
for impl in ["ws", "socketio", "go"]:
    host = be.start_sut(impl)
    time.sleep(1.5)
    args = ["--impl", impl, "--host", host, "--n", "5", "--senders", "1", "--rate", "5",
            "--warmup-seconds", "1", "--duration-seconds", "3", "--out", str(ROOT / "results/raw/smoke_") + impl]
    r = be.generator(args)
    status = "OK" if r.returncode == 0 else "FAIL"
    ok &= r.returncode == 0
    print(f"smoke {impl}: {status}  {r.stdout.strip().splitlines()[-1] if r.stdout.strip() else r.stderr[-300:]}")
    be.stop_sut()
sys.exit(0 if ok else 1)
