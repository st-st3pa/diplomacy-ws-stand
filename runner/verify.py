"""Сравнение результатов проверяющего с эталоном (results/reference/summary.json). Допуски -- docs/analysis-plan.md."""
import argparse, json, sys
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("--result", default="results/processed/summary.json")
ap.add_argument("--reference", default="results/reference/summary.json")
ap.add_argument("--same-hardware", action="store_true", help="железо того же класса: сравнивать абсолютные медианы")
ap.add_argument("--tol", type=float, default=0.15)
ap.add_argument("--tol-ratio", type=float, default=0.30)
a = ap.parse_args()
res = json.loads(Path(a.result).read_text()); ref = json.loads(Path(a.reference).read_text())
key = lambda r: (r["impl"], r["n"])
R = {key(r): r for r in res["summary"]}; E = {key(r): r for r in ref["summary"]}
common = sorted(set(R) & set(E))
fails = 0
def report(name, ok, detail):
    global fails
    fails += (not ok)
    print(f"{'PASS' if ok else 'FAIL'}  {name}: {detail}")
for k in common:
    r, e = R[k]["median_p95"], E[k]["median_p95"]
    if a.same_hardware:
        report(f"медиана p95 {k}", abs(r / e - 1) <= a.tol, f"{r:.2f} мс против эталона {e:.2f} мс ({r/e-1:+.1%}, допуск ±{a.tol:.0%})")
for n in sorted({k[1] for k in common}):
    for x, y in [("socketio", "ws"), ("ws", "go")]:
        if (x, n) in R and (y, n) in R and (x, n) in E and (y, n) in E:
            rr = R[(x, n)]["median_p95"] / R[(y, n)]["median_p95"]; ee = E[(x, n)]["median_p95"] / E[(y, n)]["median_p95"]
            report(f"отношение {x}/{y} при N={n}", abs(rr / ee - 1) <= a.tol_ratio, f"{rr:.2f} против эталона {ee:.2f} (допуск ±{a.tol_ratio:.0%})")
for h in ["H1(a)", "H1(b)@200", "H1(c)"]:
    if h in res.get("hypotheses", {}) and h in ref.get("hypotheses", {}):
        report(f"вывод по {h}", res["hypotheses"][h]["supported"] == ref["hypotheses"][h]["supported"],
               f"{res['hypotheses'][h]['supported']} против эталона {ref['hypotheses'][h]['supported']}")
print("ИТОГ:", "PASS" if fails == 0 else f"FAIL ({fails})")
sys.exit(1 if fails else 0)
