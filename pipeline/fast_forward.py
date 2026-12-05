"""快速前向模型：重新加權版，族群設定對齊 N-body 的 mcluster 初始條件。

為什麼有這支
------------
`joint_fit.JointModel` 每換一組參數就重新生成整批合成星，網格搜尋要
十幾小時。但 8 個參數裡，IMF 斜率與雙星比例只改變「每種星各有多少」，
不改變任何一顆星落在 CMD 的哪裡。所以：

- 外層（會移動星的位置）：logage、MH、A_V、dav —— 每點生成一次，記下
  每個「觀測點」落在 Hess 圖哪一格。
- 內層（只改比例）：alpha_high、alpha_low、f_bin —— 權重 = 目標 IMF /
  提議分布，Hess 圖 = 一次 np.bincount。

族群設定（逐項對照 mcluster a147bb5 `main.c`，N-body 指令沒傳 -p，用預設）
----------------------------------------------------------------------
- IMF：兩段冪律 0.08–0.5–150 M☉，斜率 alpha_low／alpha_high，套在**每一顆
  組成星**上（mcluster 先抽 N 顆星再配對），不是只套主星。
- 配對 pairing=3、msort=5：>=5 M☉ 的星一律成雙，伴星 = q·m1，q ~ U(0.1, 1)；
  其餘隨機配對（兩顆都從 IMF 抽，主星 = 較重那顆）。沒有 q_gamma。
- f_bin = 雙星系統數 / 系統總數（mcluster 的 -B / n_sys）。
- 週期：一般雙星 Kroupa (1995)（adis=1），>=5 M☉ 用 Sana+2012（OBperiods=2）；
  偏心率：一般為熱分布 f(e)=2e，大質量為 Sana 分布。
- 觀測：同系統投影角距 < 0.6″ 合併成一個光點（對齊 observe_snapshot.py），
  否則兩顆各自當單星進 CMD。

刻意的簡化（ponytail）
----------------------
- ponytail: 大質量星的伴星實際上是從同一池子挑出來的，會讓低質量池少掉
  那些星；這裡不扣（大質量星只佔約 0.3%）。
- ponytail: 質量超出等時線範圍的星當作不發光（上端＝已死、下端＝0.08 M☉
  附近極暗）；不做 BSE 近距雙星演化。
- ponytail: 用初始軌道分布判斷能否分辨；N-body 裡寬雙星會被動力學拆散，
  這裡看不到。
- 只實作 JointModel 的預設路徑：不支援 use_native_bprp_err、extra_scatter、
  dm_offsets、trunc_exp 差異消光，遇到會直接報錯而不是默默忽略。
"""
from __future__ import annotations

import numpy as np

from .step3_age import poisson_loglike

M_LO, M_BREAK, M_HI = 0.08, 0.5, 150.0
M_SORT = 5.0             # mcluster msort 預設
Q_MIN_MASSIVE = 0.1      # mcluster pairing=3 的 q 下限
RES_ARCSEC = 0.6         # observe_snapshot.py DEFAULT_RESOLUTION_ARCSEC


# ═══════════════ 兩段冪律：機率密度與逆變換抽樣 ═══════════════
def _seg_int(a, lo, hi):
    """∫ m^-a dm。"""
    if abs(a - 1.0) < 1e-12:
        return np.log(hi / lo)
    return (hi ** (1 - a) - lo ** (1 - a)) / (1 - a)


def bpl_norm(a_low, a_high, lo, hi):
    """兩段冪律（0.5 斷點、連續）在 [lo, hi] 的積分，以及高段係數。"""
    c_hi = M_BREAK ** (a_high - a_low)          # 讓 m=0.5 處連續
    tot = 0.0
    if lo < M_BREAK:
        tot += _seg_int(a_low, lo, min(hi, M_BREAK))
    if hi > M_BREAK:
        tot += c_hi * _seg_int(a_high, max(lo, M_BREAK), hi)
    return tot, c_hi


def bpl_pdf(m, a_low, a_high, lo, hi):
    tot, c_hi = bpl_norm(a_low, a_high, lo, hi)
    m = np.asarray(m, float)
    p = np.where(m < M_BREAK, m ** -a_low, c_hi * m ** -a_high) / tot
    return np.where((m >= lo) & (m <= hi), p, 0.0)


def bpl_sample(u, a_low, a_high, lo, hi):
    tot, c_hi = bpl_norm(a_low, a_high, lo, hi)
    u = np.asarray(u, float)
    f_low = _seg_int(a_low, lo, min(hi, M_BREAK)) / tot if lo < M_BREAK else 0.0

    def inv(v, a, a_lo, a_hi):
        if abs(a - 1.0) < 1e-12:
            return a_lo * (a_hi / a_lo) ** v
        return (a_lo ** (1 - a) + v * (a_hi ** (1 - a) - a_lo ** (1 - a))) ** (1 / (1 - a))

    out = np.empty_like(u)
    low = u < f_low
    if low.any():
        out[low] = inv(u[low] / f_low, a_low, lo, min(hi, M_BREAK))
    if (~low).any():
        out[~low] = inv((u[~low] - f_low) / (1 - f_low), a_high, max(lo, M_BREAK), hi)
    return out


def loguni_pdf(m, lo, hi):
    m = np.asarray(m, float)
    return np.where((m >= lo) & (m <= hi), 1.0 / (m * np.log(hi / lo)), 0.0)


# ═══════════════ 軌道：投影分離 ═══════════════
def _projected_sep_au(a_au, ecc, rng, n):
    """隨機軌道相位與方向下的投影分離（AU）。"""
    mean_anom = rng.uniform(0, 2 * np.pi, n)
    E = mean_anom.copy()
    for _ in range(50):                     # Kepler 方程 Newton 迭代
        E -= (E - ecc * np.sin(E) - mean_anom) / (1 - ecc * np.cos(E))
    r = a_au * (1 - ecc * np.cos(E))
    nu = 2 * np.arctan2(np.sqrt(1 + ecc) * np.sin(E / 2),
                        np.sqrt(1 - ecc) * np.cos(E / 2))
    cos_i = rng.uniform(-1, 1, n)
    omega = rng.uniform(0, 2 * np.pi, n)
    sin2 = (1 - cos_i ** 2) * np.sin(omega + nu) ** 2
    return r * np.sqrt(np.clip(1 - sin2, 0, None))


def _semimajor_au(m_tot, logp_days):
    p_yr = 10 ** logp_days / 365.25
    return (m_tot * p_yr ** 2) ** (1 / 3)


# ═══════════════ 模型 ═══════════════
class FastModel:
    """包住一個已建好的 JointModel，借用它的等時線、誤差模型、選擇函數、觀測 Hess。"""

    def __init__(self, base, n_single=100_000, n_pair=100_000, n_massive=10_000,
                 seed=20261205, prop_center=(1.3, 2.3), prop_mix=0.3):
        unsupported = {
            "use_native_bprp_err": bool(getattr(base, "use_native_bprp_err", False)),
            "dm_offsets": getattr(base, "dm_offsets", None) is not None,
            "extra_scatter": bool(getattr(base, "extra_scatter", 0.0)),
            "dav_distribution": getattr(base, "dav_distribution", "lognormal") != "lognormal",
        }
        for attr, on in unsupported.items():
            if on:
                raise NotImplementedError(f"FastModel 尚未支援 {attr}={getattr(base, attr)!r}")
        self.base = base
        self.prop_center, self.prop_mix = prop_center, prop_mix
        rng = np.random.default_rng(seed)
        d_pc = 10 ** ((base.dm + 5) / 5)
        res_au = RES_ARCSEC * d_pc

        # ↓ 低質量池（< 5 M☉）的提議分布：中心 IMF 與對數均勻的混合，
        #   alpha 偏離中心時有效樣本數才不會崩掉
        def draw_lo(n):
            u = rng.random(n)
            pick = rng.random(n) < prop_mix
            m = bpl_sample(u, *prop_center, M_LO, M_SORT)
            m[pick] = M_LO * (M_SORT / M_LO) ** u[pick]
            return m

        self.mS = draw_lo(n_single)
        ma, mb = draw_lo(n_pair), draw_lo(n_pair)
        self.mRa, self.mRb = ma, mb
        # Kroupa (1995) 週期（mcluster adis=1；lP 上限 8.43 在 u<=1 內不會觸發）
        lp = np.log10(10) + np.sqrt(45 * (np.exp(2 * rng.random(n_pair) / 2.5) - 1))
        ecc = np.sqrt(rng.random(n_pair))
        sep = _projected_sep_au(_semimajor_au(ma + mb, lp), ecc, rng, n_pair)
        self.R_resolved = sep >= res_au

        # ↓ 大質量雙星（主星 >= 5 M☉）：主星對數均勻提議，q ~ U(0.1, 1)
        self.mM1 = M_SORT * (M_HI / M_SORT) ** rng.random(n_massive)
        self.mM2 = self.mM1 * rng.uniform(Q_MIN_MASSIVE, 1.0, n_massive)
        lp_m = (0.15 ** 0.45 + (0.45 / 0.23) * rng.random(n_massive)) ** (1 / 0.45)
        p_days = 10 ** lp_m
        elim = 1 - (p_days / 10 ** 0.15) ** (-2 / 3)
        ecc_m = rng.random(n_massive) ** (1 / 0.55)
        bad = ecc_m > elim
        while bad.any():                       # 照 mcluster 的拒絕抽樣
            ecc_m[bad] = rng.random(bad.sum()) ** (1 / 0.55)
            bad = ecc_m > elim
        sep_m = _projected_sep_au(_semimajor_au(self.mM1 + self.mM2, lp_m),
                                  ecc_m, rng, n_massive)
        self.M_resolved = sep_m >= res_au

        # ↓ 提議分布的密度（算權重用）
        def g_lo(m):
            return ((1 - prop_mix) * bpl_pdf(m, *prop_center, M_LO, M_SORT)
                    + prop_mix * loguni_pdf(m, M_LO, M_SORT))
        self._gS, self._gRa, self._gRb = g_lo(self.mS), g_lo(ma), g_lo(mb)
        self._gM = loguni_pdf(self.mM1, M_SORT, M_HI)

        # ↓ 每個系統一組消光亂數；每個觀測點（單星、合併系統或分辨開的子星）
        #   一組測光雜訊與選擇函數亂數。雙星有兩個槽位：A＝合併系統或子星 a。
        def noise(n):
            return {k: rng.normal(size=n) for k in ("z_g", "z_bp", "z_rp", "z_snr")} | \
                   {"u_sel": rng.random(n)}
        self.zS_av = rng.normal(size=n_single)
        self.zR_av = rng.normal(size=n_pair)
        self.zM_av = rng.normal(size=n_massive)
        self.nzS, self.nzRa, self.nzRb = noise(n_single), noise(n_pair), noise(n_pair)
        self.nzMa, self.nzMb = noise(n_massive), noise(n_massive)
        self.outer = None

    # ─────────── 外層：生成觀測點並分格 ───────────
    def _flux(self, m, mi, tab):
        """等時線範圍外 → 不發光（ponytail：見檔頭）。"""
        f = 10 ** (-0.4 * np.interp(m, mi, tab))
        return np.where((m >= mi[0]) & (m <= mi[-1]), f, 0.0)

    def _observe(self, fg, fbp, frp, av_i, nz):
        """流量 → 加距離、消光、測光誤差、選擇函數 → Hess 格號（-1＝看不到）。"""
        b = self.base
        lit = fg > 0
        with np.errstate(divide="ignore"):
            g = -2.5 * np.log10(np.where(lit, fg, 1.0)) + b.dm + b.ext.g * av_i
            bp = -2.5 * np.log10(np.where(lit, fbp, 1.0)) + b.dm + b.ext.bp * av_i
            rp = -2.5 * np.log10(np.where(lit, frp, 1.0)) + b.dm + b.ext.rp * av_i
        # 跟 JointModel.synthesise 同一順序：G 先加雜訊，BP/RP 用加完雜訊的 G 查誤差
        from .step3_age import _interp_err
        g = g + nz["z_g"] * _interp_err(g, b.errmodel, "e_g")
        bp = bp + nz["z_bp"] * _interp_err(g, b.errmodel, "e_bp")
        rp = rp + nz["z_rp"] * _interp_err(g, b.errmodel, "e_rp")
        keep = lit & (g <= b.g_faint) & (g >= b.g_bright)
        if b.selection is not None:
            keep &= b.selection.keep(g, bp, rp, nz["z_snr"], nz["u_sel"])
        c = bp - rp
        c0, c1 = b.crange
        m0, m1 = b.mrange
        ic = np.floor((c - c0) / (c1 - c0) * b.nb_c).astype(np.int64)
        im = np.floor((g - m0) / (m1 - m0) * b.nb_m).astype(np.int64)
        ic[c == c1] = b.nb_c - 1                 # histogram2d 把右邊界算進最後一格
        im[g == m1] = b.nb_m - 1
        keep &= (ic >= 0) & (ic < b.nb_c) & (im >= 0) & (im < b.nb_m)
        return np.where(keep, ic * b.nb_m + im, -1)

    def _av(self, av, dav, z):
        if dav <= 0 or av < 1e-6:
            return np.full(len(z), av)
        s2 = np.log1p((dav / av) ** 2)
        return np.exp(np.log(av) - 0.5 * s2 + np.sqrt(s2) * z)

    def set_outer(self, logage, mh, av, dav):
        """固定外層參數，算出所有觀測點的 Hess 格號。回傳 False＝沒有等時線。"""
        iso = self.base._isochrone(logage, mh)
        if iso is None:
            self.outer = None
            return False
        mi, gi, bpi, rpi = iso

        def fl(m):
            return self._flux(m, mi, gi), self._flux(m, mi, bpi), self._flux(m, mi, rpi)

        out = {}
        out["S"] = self._observe(*fl(self.mS), self._av(av, dav, self.zS_av), self.nzS)
        for key, m1, m2, res, zav, nza, nzb in (
                ("R", self.mRa, self.mRb, self.R_resolved, self.zR_av, self.nzRa, self.nzRb),
                ("M", self.mM1, self.mM2, self.M_resolved, self.zM_av, self.nzMa, self.nzMb)):
            avi = self._av(av, dav, zav)
            fa, fb = fl(m1), fl(m2)
            merged = self._observe(*(x + y for x, y in zip(fa, fb)), avi, nza)
            a_only = self._observe(*fa, avi, nza)
            b_only = self._observe(*fb, avi, nzb)
            # 未分辨：只有合併光點；分辨開：兩顆子星各自一點
            out[key + "_m"] = np.where(res, -1, merged)
            out[key + "_a"] = np.where(res, a_only, -1)
            out[key + "_b"] = np.where(res, b_only, -1)
        # ↓ 只留看得到的點：(格號, 在串接權重向量 [wS, wR, wM] 裡的位置)，
        #   內層只要一次索引＋一次 bincount
        offsets = {"S": 0, "R": len(self.mS), "M": len(self.mS) + len(self.mRa)}
        idx, src = [], []
        for k in ("S", "R_m", "R_a", "R_b", "M_m", "M_a", "M_b"):
            ok = out[k] >= 0
            idx.append(out[k][ok])
            src.append(np.flatnonzero(ok) + offsets[k[0]])
        self.outer = (np.concatenate(idx), np.concatenate(src))
        return True

    # ─────────── 內層：只改權重 ───────────
    def weights(self, alpha_high, alpha_low, f_bin):
        """回傳三個模板的逐樣本權重（已乘上各自的系統數）與 ESS。"""
        a = (alpha_low, alpha_high)
        tot_all, _ = bpl_norm(*a, M_LO, M_HI)
        tot_lo, _ = bpl_norm(*a, M_LO, M_SORT)
        p5 = 1 - tot_lo / tot_all                       # >= 5 M☉ 的星佔比
        wS = bpl_pdf(self.mS, *a, M_LO, M_SORT) / self._gS
        wR = (bpl_pdf(self.mRa, *a, M_LO, M_SORT) / self._gRa
              * bpl_pdf(self.mRb, *a, M_LO, M_SORT) / self._gRb)
        wM = bpl_pdf(self.mM1, *a, M_SORT, M_HI) / self._gM
        # 每個系統：星數 1+f；大質量星一律成雙 → n_M；剩下的雙星隨機配對
        n_M = (1 + f_bin) * p5
        n_R = f_bin - n_M
        n_S = 1 - f_bin
        if n_R < 0:
            return None                                  # 雙星數不夠容納所有大質量星
        ess = {k: w.sum() ** 2 / (w ** 2).sum() for k, w in (("S", wS), ("R", wR), ("M", wM))}
        return (n_S * wS / wS.sum(), n_R * wR / wR.sum(), n_M * wM / wM.sum()), ess

    def model_hess(self, alpha_high, alpha_low, f_bin):
        b = self.base
        res = self.weights(alpha_high, alpha_low, f_bin)
        if res is None or self.outer is None:
            return None
        idx, src = self.outer
        w = np.concatenate(res[0])[src]
        h = np.bincount(idx, weights=w, minlength=b.nb_c * b.nb_m).reshape(b.nb_c, b.nb_m)
        s = h.sum()
        return h / s if s > 0 else None

    def log_likelihood(self, alpha_high, alpha_low, f_bin):
        h = self.model_hess(alpha_high, alpha_low, f_bin)
        if h is None:
            return -np.inf
        b = self.base
        return poisson_loglike(b.obs_h, h, b.n_obs,
                               outlier_frac=getattr(b, "outlier_frac", 0.01))
