#!/usr/bin/env python
"""快速前向模型（pipeline/fast_forward.py）的計時與重新加權等價性檢查。

做四件事，結果寫進 results/fast_forward_benchmark.json：
1. 計時：舊 JointModel 單次評估 vs 新模型外層（set_outer）與內層（log_likelihood）。
2. 等價性：重新加權的 Hess 圖 vs 直接從目標 IMF 抽樣（提議分布＝目標）的 Hess 圖。
   基準是兩個不同種子的直接抽樣之間的差距（純蒙地卡羅雜訊）。
   **這只驗證加權的數學，不驗證「跟 mcluster 一致」**——那要拿真的 mcluster
   輸出比對，另做。
3. 有效樣本數（ESS）隨 alpha 的變化。
4. 用 1 個外層點的實測時間外推完整網格耗時（外推值，不是實測）。

用法：python scripts/diagnostics/fast_forward_benchmark.py [--n-pair 100000]
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "scripts" / "core"))

from pipeline import config as cfgmod, isochrones as isomod   # noqa: E402
from pipeline import joint_fit, selection as selmod           # noqa: E402
from pipeline.fast_forward import FastModel                   # noqa: E402
from pipeline.table_compat import Table                       # noqa: E402
from measure_overconfidence import GRID                       # noqa: E402
from injection_recovery import COARSE                         # noqa: E402

# 參考點：p2_final2_v3 headline 附近（logage, A_V, f_bin, alpha, MH, q_gamma, dav）
THETA0 = (8.03, 0.33, 0.55, 2.38, -0.01, -0.5, 0.5)
DAV_AXIS_C = np.arange(0.0, 0.61, 0.15)      # fit_real 設定 C 的 dav 軸


def confirmed_non_members() -> np.ndarray:
    """讀 step5_imf.CONFIRMED_NON_MEMBER_IDS，但不 import step5_imf。

    step5_imf 會 import astropy，原生 ARM64 Python 裝不起來（pyerfa 沒有
    wheel）；計時必須在原生 ARM64 跑才有意義，所以直接從原始碼解析這份
    名單，名單仍只有 step5_imf 一個出處。
    """
    import ast
    tree = ast.parse((HERE / "pipeline/step5_imf.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
                getattr(t, "id", None) == "CONFIRMED_NON_MEMBER_IDS" for t in node.targets):
            return np.array(sorted(ast.literal_eval(node.value)), np.int64)
    raise RuntimeError("step5_imf.py 裡找不到 CONFIRMED_NON_MEMBER_IDS")


def load_base(n_syn):
    cfg = cfgmod.load()
    c3 = cfg.step3_age
    clean = Table.read(HERE / "data/cmd_members.csv", format="csv")
    clean = clean[~np.isin(np.asarray(clean["source_id"], np.int64),
                           confirmed_non_members())]
    errmodel = dict(np.load(HERE / "data/errmodel.npz"))
    grid = isomod.load_grid(isomod.CACHE / GRID)
    plx = np.asarray(clean["parallax"], float)
    dm = 5.0 * np.log10(1000.0 / (np.median(plx) - c3.parallax_zero_point)) - 5.0
    color = np.asarray(clean["bp_rp"], float)
    mag = np.asarray(clean["phot_g_mean_mag"], float)
    ok = np.isfinite(color) & np.isfinite(mag)
    cfg._data["step3_age"]["n_synthetic"] = n_syn
    base = joint_fit.JointModel(cfg, color[ok], mag[ok], grid, errmodel, dm)
    base.selection = selmod.load(HERE / "data/selection.npz")
    return base


def timeit(fn, reps):
    t = time.perf_counter()
    for _ in range(reps):
        out = fn()
    return (time.perf_counter() - t) / reps, out


def tv(h1, h2):
    return 0.5 * float(np.abs(h1 - h2).sum())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n-single", type=int, default=100_000)
    ap.add_argument("--n-pair", type=int, default=100_000)
    ap.add_argument("--n-massive", type=int, default=10_000)
    ap.add_argument("--old-n-syn", type=int, default=40_000)
    ap.add_argument("--out", default="results/fast_forward_benchmark.json")
    args = ap.parse_args()
    report = {"args": vars(args), "theta0": THETA0}
    t_start = time.perf_counter()

    base = load_base(args.old_n_syn)
    logage, av, fbin, alpha, mh, _, dav = THETA0

    # ── 1. 計時 ──
    t_old, ll_old = timeit(lambda: base.log_likelihood(np.array(THETA0)), 5)
    t_init, fm = timeit(lambda: FastModel(base, args.n_single, args.n_pair,
                                          args.n_massive), 1)
    t_outer, ok = timeit(lambda: fm.set_outer(logage, mh, av, dav), 5)
    assert ok, "參考點沒有等時線"
    t_inner, ll_fast = timeit(lambda: fm.log_likelihood(alpha, 1.3, fbin), 200)
    alphas = np.arange(1.50, 3.201, 0.20)
    fbins = np.arange(0.15, 0.951, 0.10)
    t_grid = time.perf_counter()
    inner_ll = np.array([[fm.log_likelihood(a, 1.3, f) for f in fbins] for a in alphas])
    t_grid = time.perf_counter() - t_grid
    report["timing_s"] = {
        "old_joint_model_per_eval": t_old, "fast_init": t_init,
        "fast_set_outer": t_outer, "fast_inner_per_eval": t_inner,
        "fast_inner_grid_9x9": t_grid,
    }
    report["lnL_at_theta0"] = {"old_q_gamma_model": float(ll_old),
                               "fast_mcluster_matched": float(ll_fast)}
    i, j = np.unravel_index(np.nanargmax(inner_ll), inner_ll.shape)
    report["inner_grid_best_at_outer0"] = {"alpha": float(alphas[i]),
                                           "f_bin": float(fbins[j]),
                                           "lnL": float(inner_ll[i, j])}

    # ── 2. 等價性：重新加權 vs 直接抽樣 ──
    eq = {}
    for a_t in (2.3, 2.8, 1.7):
        direct = [FastModel(base, args.n_single, args.n_pair, args.n_massive,
                            seed=s, prop_center=(1.3, a_t), prop_mix=0.0)
                  for s in (1, 2)]
        hd = []
        for d in direct:
            d.set_outer(logage, mh, av, dav)
            hd.append(d.model_hess(a_t, 1.3, fbin))
        h_rw = fm.model_hess(a_t, 1.3, fbin)
        eq[f"alpha_{a_t}"] = {
            "tv_reweighted_vs_direct1": tv(h_rw, hd[0]),
            "tv_reweighted_vs_direct2": tv(h_rw, hd[1]),
            "tv_direct1_vs_direct2_noise_baseline": tv(hd[0], hd[1]),
        }
    report["equivalence"] = eq

    # ── 3. ESS ──
    report["ess"] = {f"alpha_{a:.1f}": {k: float(v) for k, v in
                                       fm.weights(a, 1.3, fbin)[1].items()}
                     for a in (1.5, 2.3, 3.2)}

    # ── 4. 外推完整網格（外推值）──
    n_outer = len(COARSE[0]) * len(COARSE[1]) * len(COARSE[4]) * len(DAV_AXIS_C)
    n_inner = len(alphas) * len(fbins)
    n_old = (len(COARSE[0]) * len(COARSE[1]) * len(COARSE[2]) * len(COARSE[3])
             * len(COARSE[4]) * len(COARSE[5]) * len(DAV_AXIS_C))
    report["extrapolated_coarse_grid_single_core_hours"] = {
        "n_outer": n_outer, "n_inner_per_outer": n_inner, "n_old_evals": n_old,
        "fast": n_outer * (t_outer + n_inner * t_inner) / 3600,
        "old": n_old * t_old / 3600,
        "note": "只算粗網格一輪、單核；不含精修輪。外推值，非實測",
    }
    report["total_wall_s"] = time.perf_counter() - t_start

    out = HERE / args.out
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
