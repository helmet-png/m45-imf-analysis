#!/usr/bin/env python
"""用快速前向模型（pipeline/fast_forward.py）對真實 M45 資料做多階段網格擬合。

對應 fit_real.py 的設定 C（選擇函數＋差異消光、dav 軸 0–0.6），但族群換成
mcluster 對齊版：沒有 q_gamma，alpha_low 預設固定 1.3（--free-lowmass 放開）。

流程
----
1. 粗網格：外層 (logage, A_V, MH, dav) 每點一個工作，平行分給 --procs 個行程；
   每個工作內把內層 (alpha, f_bin[, alpha_low]) 整片掃完，回傳最佳點。
2. 精修：照 injection_recovery.multi_stage_best 的規則，每一維在最佳點
   ±1 個格距內、格距縮小 r 倍重掃（--refines 3,3 = 兩輪）。
3. 貼牆檢查：只報告不中止（這是試跑；dav 貼牆是已知預期行為）。

每個行程自己建 JointModel + FastModel（同種子 → 逐位元相同的抽樣），
避免把大物件 pickle 進子行程。

輸出：results/fit_fast<tag>.json
用法：python scripts/core/fit_fast.py --procs 8 --refines 3,3 --tag _trial
"""
from __future__ import annotations

import argparse
import itertools
import json
import os
import sys
import time
from multiprocessing import Pool
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "scripts" / "core"))
sys.path.insert(0, str(HERE / "scripts" / "diagnostics"))

from injection_recovery import COARSE                    # noqa: E402

OUTER = ["logage", "A_V", "MH", "dav"]
DAV_AXIS = np.arange(0.0, 0.61, 0.15)                     # fit_real 設定 C
LOWMASS_AXIS = np.arange(0.3, 2.31, 0.20)

_FM = None


def _init(args):
    global _FM
    from fast_forward_benchmark import load_base           # 同一套資料載入
    from pipeline.fast_forward import FastModel
    import contextlib, io
    with contextlib.redirect_stdout(io.StringIO()):        # 每個子行程都會印一次，吞掉
        base = load_base(1000)                             # 舊模型合成星數用不到，取小值
    _FM = FastModel(base, args["n_single"], args["n_pair"], args["n_massive"],
                    seed=args["seed"])


def _eval_outer(task):
    """一個外層點：回傳 (lnP 最佳值, alpha, f_bin, alpha_low)。"""
    (logage, av, mh, dav), inner = task
    fm = _FM
    b = fm.base
    if not fm.set_outer(logage, mh, av, dav):
        return (-np.inf, np.nan, np.nan, np.nan)
    best = (-np.inf, np.nan, np.nan, np.nan)
    for alpha, fbin, alow in itertools.product(*inner):
        # q_gamma 不在新模型裡，填 0 只為湊齊 log_prior 的長度（均勻先驗，不影響值）
        lp = b.log_prior(np.array([logage, av, fbin, alpha, mh, 0.0]))
        if not np.isfinite(lp):
            continue
        ll = fm.log_likelihood(alpha, alow, fbin)
        if lp + ll > best[0]:
            best = (lp + ll, alpha, fbin, alow)
    return best


def search(pool, axes, n_proc):
    """axes = [logage, A_V, MH, dav, alpha, f_bin, alpha_low]；回傳 (最佳點, lnP, 外層點數)。"""
    outer = list(itertools.product(*axes[:4]))
    inner = axes[4:]
    res = pool.map(_eval_outer, [(o, inner) for o in outer],
                   chunksize=max(1, len(outer) // (n_proc * 8)))
    k = int(np.argmax([r[0] for r in res]))
    lnp, alpha, fbin, alow = res[k]
    best = list(outer[k]) + [alpha, fbin, alow]
    return np.array(best, float), float(lnp), len(outer)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--procs", type=int, default=os.cpu_count())
    ap.add_argument("--refines", default="3,3")
    ap.add_argument("--free-lowmass", action="store_true")
    ap.add_argument("--n-single", type=int, default=100_000)
    ap.add_argument("--n-pair", type=int, default=100_000)
    ap.add_argument("--n-massive", type=int, default=10_000)
    ap.add_argument("--seed", type=int, default=20261205)
    ap.add_argument("--tag", default="_trial")
    ap.add_argument("--smoke", action="store_true", help="每維只取 2 點，驗證流程用")
    args = ap.parse_args()
    refines = [int(x) for x in args.refines.split(",") if x.strip()]

    from fast_forward_benchmark import load_base
    base = load_base(1000)
    b = base.bounds                                         # logage, A_V, f_bin, alpha, MH, q_gamma
    names = ["logage", "A_V", "MH", "dav", "alpha", "f_bin", "alpha_low"]
    axes = [COARSE[0], COARSE[1], COARSE[4], DAV_AXIS, COARSE[3], COARSE[2],
            LOWMASS_AXIS if args.free_lowmass else np.array([1.3])]
    model_b = [b[0], b[1], b[4], (DAV_AXIS[0], DAV_AXIS[-1]), b[3], b[2],
               (LOWMASS_AXIS[0], LOWMASS_AXIS[-1])]
    bounds = []
    for i, ax in enumerate(axes):                           # 搜尋軸 ∩ 先驗
        lo, hi = max(ax.min(), model_b[i][0]), min(ax.max(), model_b[i][1])
        axes[i] = ax[(ax >= lo - 1e-9) & (ax <= hi + 1e-9)]
        bounds.append((float(lo), float(hi)))
        if args.smoke and len(axes[i]) > 2:
            axes[i] = axes[i][[len(axes[i]) // 3, 2 * len(axes[i]) // 3]]

    report = {"args": vars(args), "names": names, "bounds": bounds, "stages": []}
    t0 = time.perf_counter()
    init_args = {k: getattr(args, k) for k in ("n_single", "n_pair", "n_massive", "seed")}
    with Pool(args.procs, initializer=_init, initargs=(init_args,)) as pool:
        cur = axes
        for stage, r in enumerate([None] + refines):
            if r is not None:                               # 精修：±1 格距、格距 / r
                nxt = []
                for i, ax in enumerate(cur):
                    if len(ax) < 2:
                        nxt.append(ax)
                        continue
                    step = float(ax[1] - ax[0])
                    lo = max(best[i] - step, bounds[i][0])
                    hi = min(best[i] + step, bounds[i][1])
                    nxt.append(np.arange(lo, hi + 1e-9, step / r))
                cur = nxt
            ts = time.perf_counter()
            best, lnp, n_out = search(pool, cur, args.procs)
            n_in = int(np.prod([len(a) for a in cur[4:]]))
            st = {"stage": "coarse" if r is None else f"refine/{r}",
                  "n_outer": n_out, "n_inner_per_outer": n_in,
                  "wall_s": time.perf_counter() - ts, "lnP": lnp,
                  "best": dict(zip(names, map(float, best)))}
            report["stages"].append(st)
            print(json.dumps(st, ensure_ascii=False), flush=True)

    walls = [names[i] for i in range(len(names))
             if len(axes[i]) > 1 and min(best[i] - bounds[i][0], bounds[i][1] - best[i])
             < 0.02 * (bounds[i][1] - bounds[i][0])]
    report["best"] = dict(zip(names, map(float, best)))
    report["lnP"] = lnp
    report["at_wall"] = walls
    report["total_wall_s"] = time.perf_counter() - t0
    out = HERE / "results" / f"fit_fast{args.tag}.json"
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({k: report[k] for k in ("best", "lnP", "at_wall", "total_wall_s")},
                     indent=2, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
