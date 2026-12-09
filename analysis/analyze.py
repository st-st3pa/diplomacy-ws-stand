"""Анализ результатов: runs.csv, сводка, тесты, размеры эффекта, проверки стенда, графики.

  python analysis/analyze.py --raw results/raw --out results/processed          # основной эксперимент
  python analysis/analyze.py --raw results/raw_aa --out results/processed_aa --aa  # A/A-тест
Единица наблюдения -- прогон (p95 за прогон), n = число повторов, а не число сообщений.
"""
from __future__ import annotations

import argparse
import itertools
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from scipy import stats

SEED = 0
IMPLS = ["ws", "socketio", "go"]
LABEL = {"ws": "Node.js + ws", "socketio": "Node.js + Socket.IO", "go": "Go (gorilla)"}
COLOR = {"ws": "#1f77b4", "socketio": "#d62728", "go": "#2ca02c"}
PRACT_REL, PRACT_ABS, PRACT_DELTA = 0.20, 5.0, 0.33     # критерий успеха из ПР3


def load_runs(raw: Path) -> pd.DataFrame:
    rows = []
    for mp in sorted(raw.glob("*.json")):
        if mp.name == "plan.json" or mp.name.endswith("_gen.json"):
            continue
        m = json.loads(mp.read_text())
        g = json.loads((raw / f"{m['run_id']}_gen.json").read_text())
        rows.append({
            "run_id": m["run_id"], "order": m["order"], **m["params"], "rep": m["repetition"],
            "p50": g["p50_ms"], "p95": g["p95_ms"], "p99": g["p99_ms"],
            "delivery_ratio": g["delivery_ratio"], "deliveries_per_s": g["deliveries_per_s"],
            "gen_cpu": g["gen_cpu_frac_max"], "late_share": g["late_share"], "lag_p99": g["lag_p99_ms"],
            "sut_cores": m.get("sut_cpu_cores_avg"), "sut_rss_mb": m.get("sut_rss_mb"),
        })
    return pd.DataFrame(rows).sort_values("order").reset_index(drop=True)


def boot_ci(x, stat=np.median, B=10000, rng=None):
    rng = rng or np.random.default_rng(SEED)
    x = np.asarray(x)
    s = np.array([stat(rng.choice(x, len(x))) for _ in range(B)])
    return float(np.percentile(s, 2.5)), float(np.percentile(s, 97.5))


def boot_ratio(a, b, B=10000, rng=None):
    """95% bootstrap-интервал отношения медиан median(a)/median(b), независимая выборка групп."""
    rng = rng or np.random.default_rng(SEED)
    a, b = np.asarray(a), np.asarray(b)
    r = np.array([np.median(rng.choice(a, len(a))) / np.median(rng.choice(b, len(b))) for _ in range(B)])
    return float(np.percentile(r, 2.5)), float(np.percentile(r, 97.5))


def boot_diff(a, b, B=10000, rng=None):
    rng = rng or np.random.default_rng(SEED)
    a, b = np.asarray(a), np.asarray(b)
    d = np.array([np.median(rng.choice(a, len(a))) - np.median(rng.choice(b, len(b))) for _ in range(B)])
    return float(np.percentile(d, 2.5)), float(np.percentile(d, 97.5))


def cliffs_delta(a, b):
    """δ Клиффа: P(a>b) - P(a<b)."""
    return float(np.sign(np.subtract.outer(np.asarray(a), np.asarray(b))).mean())


def delta_label(d):
    d = abs(d)
    return "пренебрежимо мал" if d < 0.147 else "малый" if d < 0.33 else "средний" if d < 0.474 else "большой"


def holm(pvals):
    p = np.asarray(pvals, float)
    order = np.argsort(p)
    adj = np.empty_like(p)
    running = 0.0
    for rank, i in enumerate(order):
        running = max(running, (len(p) - rank) * p[i])
        adj[i] = min(1.0, running)
    return adj


def md_table(df: pd.DataFrame, floatfmt="{:.2f}") -> str:
    cols = list(df.columns)
    out = ["| " + " | ".join(map(str, cols)) + " |", "|" + "|".join("---" for _ in cols) + "|"]
    for _, r in df.iterrows():
        out.append("| " + " | ".join(floatfmt.format(v) if isinstance(v, (float, np.floating)) else str(v)
                                      for v in r) + " |")
    return "\n".join(out)


# ---------------------------------------------------------------- основной анализ
def summary_table(df):
    rows = []
    for (impl, n), g in df.groupby(["impl", "n"]):
        lo, hi = boot_ci(g["p95"])
        rows.append({"impl": impl, "n": n, "runs": len(g), "median_p95": g["p95"].median(),
                     "iqr": g["p95"].quantile(.75) - g["p95"].quantile(.25), "ci_lo": lo, "ci_hi": hi,
                     "median_p50": g["p50"].median(), "median_p99": g["p99"].median(),
                     "min_delivery": g["delivery_ratio"].min(), "max_gen_cpu": g["gen_cpu"].max(),
                     "max_late_share": g["late_share"].max(), "sut_cores": g["sut_cores"].median(),
                     "sut_rss_mb": g["sut_rss_mb"].median()})
    s = pd.DataFrame(rows)
    s["impl"] = pd.Categorical(s["impl"], IMPLS)
    return s.sort_values(["n", "impl"]).reset_index(drop=True)


def pairwise(df):
    rows, pv = [], []
    for n in sorted(df["n"].unique()):
        for x, y in itertools.combinations(IMPLS, 2):
            a = df[(df.impl == x) & (df.n == n)]["p95"].values
            b = df[(df.impl == y) & (df.n == n)]["p95"].values
            if len(a) == 0 or len(b) == 0:
                continue
            u, p = stats.mannwhitneyu(a, b, alternative="two-sided")
            d = cliffs_delta(a, b)
            rlo, rhi = boot_ratio(a, b)
            dlo, dhi = boot_diff(a, b)
            rows.append({"n": n, "A": x, "B": y, "median_A": np.median(a), "median_B": np.median(b),
                         "ratio_A_B": np.median(a) / np.median(b), "ratio_lo": rlo, "ratio_hi": rhi,
                         "diff_ms": np.median(a) - np.median(b), "diff_lo": dlo, "diff_hi": dhi,
                         "U": u, "p": p, "cliff": d, "effect": delta_label(d)})
            pv.append(p)
    t = pd.DataFrame(rows)
    if len(t):
        t["p_holm"] = holm(pv)
    return t


def hypotheses(df, pw, noise):
    out = {}
    if len(pw) == 0:
        return out
    def get(n, a, b):
        r = pw[(pw.n == n) & (pw.A == a) & (pw.B == b)]
        return r.iloc[0] if len(r) else None
    # H1(a): при N=200 p95 Socket.IO выше ws
    r = get(200, "ws", "socketio")
    if r is not None:
        rel = 1 / r.ratio_A_B - 1                 # (sio - ws)/ws
        absd = -r.diff_ms
        ci_excl0 = r.diff_hi < 0
        cond = {"rel>=20%": rel >= PRACT_REL, "abs>=5мс": absd >= PRACT_ABS,
                "|δ|>=0.33 (sio>ws)": r.cliff <= -PRACT_DELTA, "ДИ разницы без нуля": ci_excl0}
        out["H1(a)"] = {"rel": rel, "abs_ms": absd, "cliff": -r.cliff, "p_holm": r.p_holm,
                        "conditions": cond, "supported": all(cond.values())}
    # H1(b): эквивалентность ws и Go в пределах ±20%
    r = get(200, "ws", "go")
    if r is not None:
        eq = r.ratio_lo >= 0.8 and r.ratio_hi <= 1.2
        out["H1(b)@200"] = {"ratio": r.ratio_A_B, "ci": [r.ratio_lo, r.ratio_hi], "supported": bool(eq),
                            "verdict": "эквивалентность подтверждена" if eq else
                            ("различие вне ±20%" if (r.ratio_hi < 0.8 or r.ratio_lo > 1.2) else "неопределённо: ДИ пересекает границу")}
    r = get(50, "ws", "go")
    if r is not None:
        eq = r.ratio_lo >= 0.8 and r.ratio_hi <= 1.2
        out["H1(b)@50"] = {"ratio": r.ratio_A_B, "ci": [r.ratio_lo, r.ratio_hi], "supported": bool(eq)}
    # H1(c): относительная разница Socket.IO/ws растёт с N
    def g(impl, n): return df[(df.impl == impl) & (df.n == n)]["p95"].values
    try:
        if min(len(g(i, n)) for i in ('ws', 'socketio') for n in (50, 200)) == 0:
            raise ValueError
        rng = np.random.default_rng(SEED)
        vals = []
        for _ in range(10000):
            def m(x): return np.median(rng.choice(x, len(x)))
            vals.append(np.log(m(g("socketio", 200)) / m(g("ws", 200))) - np.log(m(g("socketio", 50)) / m(g("ws", 50))))
        lo, hi = np.percentile(vals, [2.5, 97.5])
        point = np.log(np.median(g("socketio", 200)) / np.median(g("ws", 200))) - \
                np.log(np.median(g("socketio", 50)) / np.median(g("ws", 50)))
        out["H1(c)"] = {"log_ratio_of_ratios": float(point), "ratio_of_ratios": float(np.exp(point)),
                        "ci_log": [float(lo), float(hi)], "noise": noise,
                        "supported": bool(lo > 0 and np.exp(point) >= 1 + (noise or 0))}
    except Exception:
        pass
    return out


def checks(df):
    c = {"max_gen_cpu": float(df.gen_cpu.max()), "gen_cpu_ok(<0.8)": bool(df.gen_cpu.max() < 0.8),
         "max_late_share": float(df.late_share.max()), "late_ok(<1%)": bool(df.late_share.max() < 0.01),
         "min_delivery_ratio": float(df.delivery_ratio.min()), "delivery_ok(>=0.999)": bool(df.delivery_ratio.min() >= 0.999)}
    sp = []
    for (impl, n), g in df.groupby(["impl", "n"]):
        if len(g) >= 4:
            rho, p = stats.spearmanr(g["order"], g["p95"])
            sp.append({"impl": impl, "n": n, "rho": float(rho), "p": float(p)})
    c["trend_spearman"] = sp
    return c


def plots(df, raw, out):
    configs = [(i, n) for n in sorted(df.n.unique()) for i in IMPLS if ((df.impl == i) & (df.n == n)).any()]
    fig, ax = plt.subplots(figsize=(8, 4.5))
    data = [df[(df.impl == i) & (df.n == n)]["p95"].values for i, n in configs]
    ax.boxplot(data, showfliers=False, widths=0.5)
    rng = np.random.default_rng(1)
    for k, ((i, n), d) in enumerate(zip(configs, data), 1):
        ax.scatter(k + rng.uniform(-.12, .12, len(d)), d, s=14, color=COLOR[i], zorder=3)
    ax.set_xticks(range(1, len(configs) + 1), [f"{LABEL[i]}\nN={n}" for i, n in configs], fontsize=8)
    ax.set_ylabel("p95 задержки доставки за прогон, мс"); ax.grid(alpha=.3)
    fig.tight_layout(); fig.savefig(out / "boxplot_p95.png", dpi=150); plt.close(fig)

    fig, axes = plt.subplots(1, len(df.n.unique()), figsize=(11, 4), sharey=True, squeeze=False)
    for ax, n in zip(axes[0], sorted(df.n.unique())):
        for i in IMPLS:
            for rid in df[(df.impl == i) & (df.n == n)]["run_id"]:
                f = raw / f"{rid}_latency.npy"
                if not f.exists():
                    continue
                x = np.sort(np.load(f)); y = np.arange(1, len(x) + 1) / len(x)
                step = max(1, len(x) // 2000)
                ax.plot(x[::step], y[::step], color=COLOR[i], alpha=.35, lw=.8)
        ax.set_xscale("log"); ax.set_title(f"ECDF задержки, N={n} (тонкие линии — отдельные прогоны)", fontsize=9)
        ax.set_xlabel("задержка доставки, мс"); ax.grid(alpha=.3)
    axes[0][0].set_ylabel("доля доставок")
    axes[0][0].legend(handles=[plt.Line2D([], [], color=COLOR[i], label=LABEL[i]) for i in IMPLS], fontsize=8)
    fig.tight_layout(); fig.savefig(out / "ecdf.png", dpi=150); plt.close(fig)

    fig, ax = plt.subplots(figsize=(8, 4.6))
    for i, n in configs:
        g = df[(df.impl == i) & (df.n == n)]
        ax.plot(g["order"], g["p95"], marker="o" if n == 200 else "s", ms=4, lw=0,
                color=COLOR[i], alpha=.9, label=f"{LABEL[i]}, N={n}")
    ax.set_xlabel("порядковый номер прогона"); ax.set_ylabel("p95, мс"); ax.grid(alpha=.3)
    ax.legend(fontsize=7, ncol=3, loc="upper center", bbox_to_anchor=(0.5, -0.18)); fig.tight_layout(); fig.savefig(out / "stability.png", dpi=150); plt.close(fig)

    fig, ax = plt.subplots(figsize=(8, 3.8))
    ax.scatter(df["order"], df["gen_cpu"] * 100, s=12, color="#555")
    ax.axhline(80, color="r", ls="--", lw=1); ax.set_ylim(0, 100)
    ax.set_xlabel("порядковый номер прогона"); ax.set_ylabel("CPU генератора, % одного ядра")
    ax.grid(alpha=.3); fig.tight_layout(); fig.savefig(out / "generator_cpu.png", dpi=150); plt.close(fig)


# ---------------------------------------------------------------- A/A
def aa_analysis(df, out):
    x = df["p95"].values
    rng = np.random.default_rng(SEED)
    idx = rng.permutation(len(x)); a, b = x[idx[:len(x)//2]], x[idx[len(x)//2:]]
    u, p = stats.mannwhitneyu(a, b, alternative="two-sided")
    # все разбиения 5/5
    ratios = []
    for comb in itertools.combinations(range(len(x)), len(x)//2):
        rest = [k for k in range(len(x)) if k not in comb]
        ratios.append(np.median(x[list(comb)]) / np.median(x[rest]))
    ratios = np.array(ratios)
    cv = float(np.std(x, ddof=1) / np.mean(x))
    iqr_rel = float((np.quantile(x, .75) - np.quantile(x, .25)) / np.median(x))
    mde = 2.8 * cv * np.sqrt(2 / 10)               # 80% мощности, α=0.05, n=10 против 10, нормальное приближение
    res = {"runs": len(x), "median_p95": float(np.median(x)), "iqr_rel": iqr_rel, "cv": cv,
           "group_a": a.tolist(), "group_b": b.tolist(), "mw_p": float(p), "cliff": cliffs_delta(a, b),
           "split_ratio_p95_abs_dev": float(np.percentile(np.abs(np.log(ratios)), 95)),
           "mde_rel_n10": float(mde), "no_difference": bool(p > 0.05)}
    (out / "aa.json").write_text(json.dumps(res, indent=2, ensure_ascii=False))
    fig, ax = plt.subplots(figsize=(6, 3.5))
    ax.scatter(df["order"], x, color=COLOR["ws"]); ax.axhline(np.median(x), color="k", lw=.8, ls="--")
    ax.set_xlabel("порядковый номер прогона"); ax.set_ylabel("p95, мс"); ax.grid(alpha=.3)
    fig.tight_layout(); fig.savefig(out / "aa.png", dpi=150); plt.close(fig)
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw", default="results/raw")
    ap.add_argument("--out", default="results/processed")
    ap.add_argument("--aa", action="store_true")
    ap.add_argument("--noise", type=float, default=None, help="шум стенда (IQR/медиана из A/A) для H1(c)")
    a = ap.parse_args()
    raw, out = Path(a.raw), Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    df = load_runs(raw)
    df.to_csv(out / "runs.csv", index=False)
    if a.aa:
        r = aa_analysis(df, out)
        print(json.dumps(r, indent=2, ensure_ascii=False))
        return
    s = summary_table(df); s.to_csv(out / "summary.csv", index=False)
    pw = pairwise(df); pw.to_csv(out / "pairwise.csv", index=False)
    noise = a.noise
    aa = Path("results/processed_aa/aa.json")
    if noise is None and aa.exists():
        noise = json.loads(aa.read_text())["iqr_rel"]
    hyp = hypotheses(df, pw, noise)
    chk = checks(df)
    summary_json = {"summary": json.loads(s.to_json(orient="records")), "hypotheses": hyp, "checks": chk}
    (out / "summary.json").write_text(json.dumps(summary_json, indent=2, ensure_ascii=False, default=float))
    (out / "tables.md").write_text("## Сводка\n\n" + md_table(s) + "\n\n## Парные сравнения\n\n" + md_table(pw, "{:.3g}") + "\n")
    plots(df, raw, out)
    print(md_table(s)); print(); print(md_table(pw, "{:.3g}")); print()
    print(json.dumps({"hypotheses": hyp, "checks": chk}, indent=2, ensure_ascii=False, default=float))


if __name__ == "__main__":
    main()
