# -*- coding: utf-8 -*-
"""B6 診斷：按顏色分段量「等時線單星序要多少 A_V 才落在觀測單星脊線上」。

headline 的 A_V=0.386 是 HR23（0.102）的 3.8 倍。這支腳本把成員依觀測
BP−RP 分段，對每個 A_V（0–1.0，間距 0.01）把等時線的單星序紅化後，算每顆
星在同一個 G 下的顏色殘差 c_obs − c_iso(G)，取每段的眾數（half-sample
mode，Bickel & Frühwirth 2006）當單星脊線的偏移，再找讓偏移歸零的 A_V。

各段要的 A_V 一致 → A_V 是真消光；只有紅端要很大的 A_V（或任何 A_V 都
歸不了零）→ 擬合出的 A_V 在補等時線該段的顏色偏差。

為什麼取眾數：未解析雙星在同一個 G 下偏紅，平均或中位數會被它們拉紅；
眾數跟著單星脊線。這不是前向模型，只看脊線位置，不看寬度。

消光係數用 config.toml 的常數（A_G/A_V=0.83、E(BP−RP)/A_V=0.45），跟前向
模型一致；有效範圍內換成 Gaia 官方係數的差見 compare_extinction_coefficients.py。

用法（isochrones/ 不進 git，worktree 裡要指向有網格的 checkout）：
    python scripts/diagnostics/av_ridge_by_colour.py
    python scripts/diagnostics/av_ridge_by_colour.py --iso-dir ../m45_membership/isochrones
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
from astropy.table import Table

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from pipeline import isochrones as isomod, step5_imf  # noqa: E402

KG, KBP, KRP = 0.83, 1.08, 0.63               # config.toml [step2_cmd]
PLX_ZP = -0.017                               # config.toml parallax_zero_point
COLS = ("G_fSBmag", "G_BP_fSBmag", "G_RP_fSBmag")
AVS = np.round(np.arange(0.0, 1.0001, 0.01), 3)
EDGES = [-0.2, 0.5, 1.0, 1.5, 2.0, 2.5, 3.0, 3.5, 4.5]
REPORT_AV = (0.0, 0.10, 0.386)

# (標籤, 成員檔, 網格檔, logAge, MH, 參考 A_V 與出處)
CASES = [
    ("M45 PARSEC-EDR3 (headline 網格)", "data/cmd_members.csv",
     "parsec_v2.0_gaiaEDR3_logt7.7-8.3s0.05_mh-0.6-0.6s0.05.dat", 8.05, 0.0,
     0.102, "HR23 AV50"),
    ("M45 PARSEC-EDR3 logAge 8.00", "data/cmd_members.csv",
     "parsec_v2.0_gaiaEDR3_logt7.7-8.3s0.05_mh-0.6-0.6s0.05.dat", 8.00, 0.0,
     0.102, "HR23 AV50"),
    ("M45 PARSEC-DR2", "data/cmd_members.csv",
     "parsec_v2.0_gaiaDR2_logt7.7-8.3s0.05_mh-0.6-0.6s0.05_renamed.dat", 8.05, 0.0,
     0.102, "HR23 AV50"),
    ("M45 MIST-DR2", "data/cmd_members.csv",
     "mist_v1.2_gaiaDR2_logt7.3-8.5_feh-0.5-0.5.dat", 8.05, 0.0,
     0.102, "HR23 AV50"),
    ("M45 BHAC15-DR2", "data/cmd_members.csv",
     "bhac15_gaia_logt7.6-8.4.dat", 8.05, 0.0, 0.102, "HR23 AV50"),
    ("Praesepe PARSEC-EDR3（無反射星雲的對照）", "data/cluster_NGC_2632_cmd_members.csv",
     "parsec_v2.0_gaiaEDR3_logt7-9.5s0.05_mh-0.2-0.2s0.1.dat", 8.55, 0.0,
     0.159, "HR23 AV50（data/hr23_NGC_2632_params.json）"),
]


def hsm(x: np.ndarray) -> float:
    """half-sample mode：反覆保留最窄的半數樣本，對雙星拖出的紅尾不敏感。"""
    x = np.sort(x)
    while len(x) > 3:
        h = (len(x) + 1) // 2
        w = x[h - 1:] - x[:len(x) - h + 1]
        i = int(np.argmin(w))
        x = x[i:i + h]
    return float(np.mean(x))


def load_members(path: Path):
    t = Table.read(path, format="csv")
    t = t[~step5_imf.exclude_confirmed_non_members(np.asarray(t["source_id"], np.int64))]
    plx = np.asarray(t["parallax"], float)
    dm = 5 * np.log10(1000 / (np.median(plx) - PLX_ZP)) - 5
    c = np.asarray(t["bp_rp"], float) if "bp_rp" in t.colnames else \
        np.asarray(t["phot_bp_mean_mag"], float) - np.asarray(t["phot_rp_mean_mag"], float)
    g = np.asarray(t["phot_g_mean_mag"], float)
    ok = np.isfinite(c) & np.isfinite(g)
    return c[ok], g[ok], float(dm)


def single_star_sequence(grid_path: Path, logage: float, mh: float):
    iso = isomod.isochrone_at(isomod.load_grid(grid_path), logage, mh)
    mi = np.asarray(iso["Mini"], float)
    gi, bpi, rpi = (np.asarray(iso[k], float) for k in COLS)
    keep = mi < 4.0                            # 只取轉折點以下（M45 轉折約 4–5 M☉）
    if "label" in iso.colnames:
        keep &= np.asarray(iso["label"], int) <= 1   # 前主序＋主序
    o = np.argsort(gi[keep])
    return (gi[keep][o], (bpi - rpi)[keep][o],
            float(np.unique(iso["logAge"])[0]), float(np.unique(iso["MH"])[0]))


def ridge_table(c, g, dm, gi, ci):
    res = np.full((len(AVS), len(EDGES) - 1), np.nan)
    nb = np.zeros(len(EDGES) - 1, int)
    for k, av in enumerate(AVS):
        gm, cm = gi + dm + KG * av, ci + (KBP - KRP) * av
        inr = (g >= gm.min()) & (g <= gm.max())
        dc = c - np.interp(g, gm, cm)
        for j in range(len(EDGES) - 1):
            s = inr & (c >= EDGES[j]) & (c < EDGES[j + 1])
            nb[j] = s.sum()
            if nb[j] >= 8:
                res[k, j] = hsm(dc[s])
    rows = []
    for j in range(len(EDGES) - 1):
        r = res[:, j]
        if np.all(np.isnan(r)):
            continue
        z = np.where(np.diff(np.sign(r)) != 0)[0]
        av0 = (float(AVS[z[0]] + (AVS[z[0] + 1] - AVS[z[0]]) * r[z[0]] / (r[z[0]] - r[z[0] + 1]))
               if len(z) else None)
        rows.append({
            "bprp_bin": [EDGES[j], EDGES[j + 1]], "n": int(nb[j]),
            "ridge_offset_mag": {f"{a:g}": float(r[int(np.argmin(abs(AVS - a)))])
                                 for a in REPORT_AV},
            # None：0–1.0 範圍內沒有任何 A_V 能讓脊線偏移歸零
            "av_zero_offset": av0,
        })
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--iso-dir", type=Path, default=isomod.CACHE)
    ap.add_argument("--out", type=Path,
                    default=ROOT / "results" / "av_ridge_by_colour.json")
    a = ap.parse_args()
    out = {"method": "half-sample mode of c_obs - c_iso(G_obs) per observed BP-RP bin",
           "ext_coeffs": {"kG": KG, "kBP": KBP, "kRP": KRP},
           "headline_av": 0.386, "cases": []}
    for label, memb, grid, la, mh, av_ref, ref_src in CASES:
        c, g, dm = load_members(ROOT / memb)
        gi, ci, la_used, mh_used = single_star_sequence(a.iso_dir / grid, la, mh)
        rows = ridge_table(c, g, dm, gi, ci)
        out["cases"].append({"label": label, "members": memb, "grid": grid,
                             "logAge": la_used, "MH": mh_used, "dm": dm, "n": int(len(c)),
                             "reference_av": av_ref, "reference_src": ref_src,
                             "bins": rows})
        print(f"\n{label}：logAge={la_used:.3f} MH={mh_used:+.2f} DM={dm:.3f} N={len(c)}"
              f"（參考 A_V={av_ref}，{ref_src}）")
        print("  BP-RP 段       N   偏移@0   偏移@0.10  偏移@0.386  歸零所需 A_V")
        for r in rows:
            o = r["ridge_offset_mag"]
            av0 = "無解" if r["av_zero_offset"] is None else f"{r['av_zero_offset']:.3f}"
            print(f"  {r['bprp_bin'][0]:4.1f}–{r['bprp_bin'][1]:<4.1f} {r['n']:5d}  "
                  f"{o['0']:+.3f}   {o['0.1']:+.3f}     {o['0.386']:+.3f}      {av0}")
    a.out.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"\n寫入 {a.out}")


if __name__ == "__main__":
    main()
