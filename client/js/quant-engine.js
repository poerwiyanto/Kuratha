/* Kuratha On-Device Quant Engine (GARCH(1,1) Student-t, Block Bootstrap, t-Copula Monte Carlo, Backtest, 1998/2008 Stress, Correlations & Daily Risk) */

const DEFAULT_REALISTIC_HAIRCUTS = {
  idx_equity: -5.0,
  us_equity: -6.0,
  gold_bars: -3.0,
  fx_reserve: -1.0
};

function _mulberry32(seed) {
  let a = seed >>> 0;
  return function () {
    a |= 0; a = (a + 0x6D2B79F5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

function _randn(rng) {
  let u = 0, v = 0;
  while (u === 0) u = rng();
  while (v === 0) v = rng();
  return Math.sqrt(-2.0 * Math.log(u)) * Math.cos(2.0 * Math.PI * v);
}

function _randChiSquare(rng, df) {
  const k = Math.max(2, Math.round(df));
  let s = 0;
  for (let i = 0; i < k; i++) { const z = _randn(rng); s += z * z; }
  return s;
}

function _percentile(sortedArr, p) {
  if (!sortedArr.length) return 0;
  const idx = (p / 100) * (sortedArr.length - 1);
  const lo = Math.floor(idx), hi = Math.ceil(idx);
  if (lo === hi) return sortedArr[lo];
  return sortedArr[lo] + (idx - lo) * (sortedArr[hi] - sortedArr[lo]);
}

function _mean(arr) {
  return arr.length ? arr.reduce((a, b) => a + b, 0) / arr.length : 0;
}

function _std(arr) {
  if (arr.length < 2) return 0;
  const m = _mean(arr);
  const v = arr.reduce((a, x) => a + (x - m) * (x - m), 0) / (arr.length - 1);
  return Math.sqrt(Math.max(0, v));
}

function _cholesky(mat) {
  const n = mat.length;
  const L = Array.from({ length: n }, () => new Array(n).fill(0));
  for (let i = 0; i < n; i++) {
    for (let j = 0; j <= i; j++) {
      let sum = 0;
      for (let k = 0; k < j; k++) sum += L[i][k] * L[j][k];
      if (i === j) {
        L[i][j] = Math.sqrt(Math.max(1e-6, mat[i][i] - sum));
      } else {
        L[i][j] = (mat[i][j] - sum) / Math.max(1e-6, L[j][j]);
      }
    }
  }
  return L;
}

/* Lightweight Quasi-MLE GARCH(1,1) Student-t fitter for daily or monthly returns */
function _fitGarch11(returns, annFactor = 252) {
  const n = returns.length;
  const mu = _mean(returns);
  const eps = returns.map(r => r - mu);
  const varUncond = Math.max(1e-10, eps.reduce((a, e) => a + e * e, 0) / Math.max(1, n - 1));
  const stdUncond = Math.sqrt(varUncond);
  if (stdUncond < 1e-4 || n < 30) {
    return {
      model: 'low_vol_cash', alpha: 0.05, beta: 0.85, omega: 0.1 * varUncond,
      nu: 10.0, varUncond, hNext: varUncond, mu,
      volNowAnnPct: Number((stdUncond * Math.sqrt(annFactor) * 100).toFixed(2)),
      volLrAnnPct: Number((stdUncond * Math.sqrt(annFactor) * 100).toFixed(2)),
      regime_label: 'Low-vol cash'
    };
  }

  let bestLL = -Infinity;
  let best = { alpha: 0.07, beta: 0.88, hNext: varUncond };
  const alphas = [0.03, 0.06, 0.09, 0.13];
  const betas = [0.78, 0.84, 0.89, 0.92];

  for (const a of alphas) {
    for (const b of betas) {
      if (a + b >= 0.97) continue;
      const omega = (1 - a - b) * varUncond;
      let h = varUncond;
      let ll = 0;
      for (let t = 0; t < n; t++) {
        ll += -0.5 * (Math.log(Math.max(1e-12, h)) + (eps[t] * eps[t]) / Math.max(1e-12, h));
        h = Math.max(1e-10, omega + a * eps[t] * eps[t] + b * h);
      }
      if (ll > bestLL) {
        bestLL = ll;
        best = { alpha: a, beta: b, hNext: Math.min(h, 25 * varUncond) };
      }
    }
  }
  const omega = Math.max(1e-10, (1 - best.alpha - best.beta) * varUncond);
  const volNow = Math.sqrt(best.hNext * annFactor) * 100;
  const volLr = Math.sqrt(varUncond * annFactor) * 100;
  const ratio = volLr > 1e-6 ? volNow / volLr : 1.0;
  const regime = ratio < 0.8 ? 'Calm' : ratio <= 1.2 ? 'Normal' : ratio <= 1.6 ? 'Elevated' : 'Storm';

  return {
    model: 'GARCH(1,1)-t',
    alpha: best.alpha,
    beta: best.beta,
    omega,
    nu: 7.0,
    varUncond,
    hNext: best.hNext,
    mu,
    volNowAnnPct: Number(volNow.toFixed(2)),
    volLrAnnPct: Number(volLr.toFixed(2)),
    vol_ratio: Number(ratio.toFixed(2)),
    regime_label: regime
  };
}

function computeSeriesRiskMetrics(prices) {
  const clean = (prices || []).filter(v => v !== null && isFinite(v) && v > 0);
  if (clean.length < 5) return { obs: clean.length, ann_vol_pct: 0, sortino_ratio: 0, max_drawdown_pct: 0, current_drawdown_pct: 0, worst_1d_pct: 0, cvar_95_daily_pct: 0, garch: { model: 'insufficient', regime_label: 'N/A', vol_now_ann_pct: 0, vol_lr_ann_pct: 0 } };
  const rets = [];
  for (let i = 1; i < clean.length; i++) rets.push(clean[i] / clean[i - 1] - 1);
  const annVol = _std(rets) * Math.sqrt(252) * 100;
  const meanAnn = _mean(rets) * 252;
  const downRets = rets.filter(r => r < 0);
  const downDev = downRets.length > 1 ? Math.sqrt(downRets.reduce((a, r) => a + r * r, 0) / rets.length) * Math.sqrt(252) : 0;
  const sortino = downDev > 1e-6 ? (meanAnn - 0.04) / downDev : 0;

  let peak = clean[0], maxDd = 0;
  for (const p of clean) { peak = Math.max(peak, p); maxDd = Math.min(maxDd, (p / peak - 1) * 100); }
  const curDd = (clean[clean.length - 1] / peak - 1) * 100;
  const sortedR = [...rets].sort((a, b) => a - b);
  const worst1d = sortedR[0] * 100;
  const k5 = Math.max(1, Math.ceil(0.05 * sortedR.length));
  const cvar95 = _mean(sortedR.slice(0, k5)) * 100;
  const g = _fitGarch11(rets, 252);

  return {
    obs: clean.length,
    ann_vol_pct: Number(annVol.toFixed(2)),
    sortino_ratio: Number(sortino.toFixed(2)),
    max_drawdown_pct: Number(maxDd.toFixed(2)),
    current_drawdown_pct: Number(curDd.toFixed(2)),
    worst_1d_pct: Number(worst1d.toFixed(2)),
    cvar_95_daily_pct: Number(cvar95.toFixed(2)),
    garch: {
      model: g.model,
      regime_label: g.regime_label,
      vol_now_ann_pct: g.volNowAnnPct,
      vol_lr_ann_pct: g.volLrAnnPct,
      vol_ratio: g.vol_ratio || 1.0
    }
  };
}

function computePortfolioRiskMetrics(marketBundle, weightsMap, currency = 'IDR', prof = {}) {
  const dailyIdr = marketBundle?.daily_idr || {};
  const dDates = marketBundle?.daily_dates || [];
  if (!dDates.length) return { currency, active: null, risk_attribution: [], basis: 'holdings' };

  const nDays = Math.min(260, dDates.length);
  const startIdx = dDates.length - nDays;
  const idrDailyRate = (Math.pow(1 + ((Number(prof.idr_cash_rate_pct ?? 3.0) * (1 - Number(prof.deposit_tax_pct ?? 20) / 100)) / 100), 1 / 252) - 1);

  const proxyCol = {
    cash_idr: null,
    fx_reserve: 'sgdidr',
    gold_bars: 'gold_antam_idr',
    rdpu: 'rdpu_rd205',
    corp_rdpt: 'rdpt_corp_rd1763',
    gov_bonds: 'rdpt_sbn_rd13',
    idx_equity: 'idx_jkse',
    us_equity: dailyIdr.SPY ? 'SPY' : (dailyIdr.VOO ? 'VOO' : null)
  };

  const activeSleeves = Object.entries(weightsMap || {}).filter(([, w]) => w > 0.001);
  const fxCol = currency !== 'IDR' ? dailyIdr[`${currency.toLowerCase()}idr`] : null;

  const sleeveRets = {};
  const validSleeves = [];
  for (const [sl, w] of activeSleeves) {
    const col = proxyCol[sl];
    const rArr = [];
    if (sl === 'cash_idr') {
      for (let t = startIdx + 1; t < dDates.length; t++) {
        let r = idrDailyRate;
        if (fxCol && fxCol[t] > 0 && fxCol[t - 1] > 0) r = (1 + r) / (fxCol[t] / fxCol[t - 1]) - 1;
        rArr.push(r);
      }
      sleeveRets[sl] = rArr;
      validSleeves.push([sl, w]);
    } else if (col && dailyIdr[col]) {
      const ser = dailyIdr[col];
      for (let t = startIdx + 1; t < dDates.length; t++) {
        const p0 = ser[t - 1], p1 = ser[t];
        let r = (p0 > 0 && p1 > 0) ? (p1 / p0 - 1) : 0;
        if (fxCol && fxCol[t] > 0 && fxCol[t - 1] > 0) r = (1 + r) / (fxCol[t] / fxCol[t - 1]) - 1;
        rArr.push(r);
      }
      sleeveRets[sl] = rArr;
      validSleeves.push([sl, w]);
    }
  }

  const wSum = validSleeves.reduce((a, [, w]) => a + w, 0) || 1;
  const nR = Math.max(0, nDays - 1);
  const portRets = new Array(nR).fill(0);
  for (let t = 0; t < nR; t++) {
    let rp = 0;
    for (const [sl, w] of validSleeves) rp += (w / wSum) * sleeveRets[sl][t];
    portRets[t] = rp;
  }
  const portPrices = [100];
  for (const r of portRets) portPrices.push(portPrices[portPrices.length - 1] * (1 + r));
  const activeMetrics = computeSeriesRiskMetrics(portPrices);

  // Euler 95% CVaR crash-risk attribution
  const indexed = portRets.map((r, i) => ({ r, i })).sort((a, b) => a.r - b.r);
  const k5 = Math.max(1, Math.ceil(0.05 * indexed.length));
  const tailIdx = indexed.slice(0, k5).map(x => x.i);
  const rawContrib = validSleeves.map(([sl, w]) => {
    const wn = w / wSum;
    const avgTail = _mean(tailIdx.map(i => sleeveRets[sl][i]));
    return { sleeve: sl, label: SLEEVE_LABELS[sl] || sl, weight_pct: Number((wn * 100).toFixed(1)), tail_loss: Math.max(0, -wn * avgTail) };
  });
  const totLoss = rawContrib.reduce((a, x) => a + x.tail_loss, 0) || 1e-9;
  const attribution = rawContrib.map(x => ({
    sleeve: x.sleeve,
    label: x.label,
    weight_pct: x.weight_pct,
    risk_share_pct: Number(((x.tail_loss / totLoss) * 100).toFixed(1))
  })).sort((a, b) => b.risk_share_pct - a.risk_share_pct);

  return {
    currency,
    basis: 'holdings',
    covered_weight_pct: Number((wSum * 100).toFixed(1)),
    active: activeMetrics,
    risk_attribution: attribution
  };
}

function buildCustomReturnsFrame(marketBundle, opts = {}) {
  const curr = String(opts.currency || 'IDR').toUpperCase();
  const src = curr === 'SGD' ? (marketBundle?.ret_sgd || {}) : (marketBundle?.ret_idr || {});
  const dates = marketBundle?.monthly_dates || [];
  const n = dates.length;
  if (!n) return { dates: [], cols: {} };

  const taxMult = Math.max(0, 1 - Number(opts.deposit_tax_pct ?? 20) / 100);
  const sgdM = Math.pow(1 + Math.max(0, Number(opts.fx_sgd_rate_pct ?? 0.25)) * taxMult / 100, 1 / 12) - 1;
  const usdM = Math.pow(1 + Math.max(0, Number(opts.fx_usd_rate_pct ?? 2.50)) * taxMult / 100, 1 / 12) - 1;
  const idrM = Math.pow(1 + Math.max(0, Number(opts.idr_cash_rate_pct ?? 3.00)) * taxMult / 100, 1 / 12) - 1;

  const fxWeights = opts.fx_weights && Object.keys(opts.fx_weights).length ? opts.fx_weights : { sgd: 0.5, usd: 0.5 };
  const fxWtot = Object.values(fxWeights).reduce((a, b) => a + b, 0) || 1;
  const sgdCash = src.sgd_cash_idr || new Array(n).fill(0);
  const usdCash = src.usd_cash_idr || new Array(n).fill(0);

  const fxSer = new Array(n).fill(0);
  for (let i = 0; i < n; i++) {
    let v = 0;
    for (const [c, w] of Object.entries(fxWeights)) {
      const wn = w / fxWtot;
      if (c === 'sgd') v += wn * ((1 + (sgdCash[i] || 0)) * (1 + sgdM) - 1);
      else v += wn * ((1 + (usdCash[i] || 0)) * (1 + usdM) - 1);
    }
    fxSer[i] = v;
  }

  const retIdrSgd = marketBundle?.ret_idr?.sgd_cash_idr || new Array(n).fill(0);
  const cashIdrSer = new Array(n).fill(idrM).map((r, i) =>
    curr === 'SGD' ? ((1 + r) / Math.max(1e-6, 1 + (retIdrSgd[i] || 0)) - 1) : r
  );

  const idxJkse = src.idx_jkse || new Array(n).fill(0);
  const idxSer = opts.idx_mode === 'jkse_div' ? idxJkse.map(r => (r || 0) + 0.03 / 12) : idxJkse.map(r => r || 0);
  const goldSer = (src.gold_antam_idr || new Array(n).fill(0)).map(r => r || 0);
  const rdpuSer = (src.rdpu_rd205 || new Array(n).fill(0)).map(r => r || 0);
  const rdptSer = (src.rdpt_corp_rd1763 || new Array(n).fill(0)).map(r => r || 0);
  const govSer = (src.rdpt_sbn_rd13 || src.rdpt_corp_rd1763 || new Array(n).fill(0)).map(r => r || 0);
  const usSer = (src.us_spy_idr || src.idx_jkse || new Array(n).fill(0)).map(r => r || 0);

  return {
    dates,
    cols: {
      cash_idr: cashIdrSer,
      fx_reserve: fxSer,
      gold_bars: goldSer,
      rdpu: rdpuSer,
      corp_rdpt: rdptSer,
      gov_bonds: govSer,
      idx_equity: idxSer,
      us_equity: usSer
    }
  };
}

function runWindTunnelLocal(frame, weightsMap, opts = {}) {
  const curr = String(opts.currency || 'IDR').toUpperCase();
  const initAmt = Number(opts.initial_lump_sum ?? 100_000_000);
  const moTop = Number(opts.monthly_top_up ?? 0);
  const horizonY = Math.max(1, Math.min(30, Number(opts.horizon_years ?? 10)));
  const nPaths = Math.max(400, Math.min(3000, Number(opts.n_paths ?? 1500)));
  const nMonths = horizonY * 12;
  const haircuts = opts.apply_realistic_haircuts ? DEFAULT_REALISTIC_HAIRCUTS : {};

  const activeCols = Object.keys(weightsMap).filter(c => weightsMap[c] > 0 && frame.cols[c]);
  const wSum = activeCols.reduce((a, c) => a + weightsMap[c], 0) || 1;
  const wVec = activeCols.map(c => weightsMap[c] / wSum);
  const T = frame.dates.length;
  const mat = activeCols.map(c => {
    const hcM = (Number(haircuts[c] || 0) / 100) / 12;
    return frame.cols[c].map(v => (v || 0) + hcM);
  });

  // Fit GARCH(1,1) + Correlation Cholesky for t-Copula engine
  const nA = activeCols.length;
  const gFits = mat.map(arr => _fitGarch11(arr, 12));
  const corr = Array.from({ length: nA }, (_, i) => Array.from({ length: nA }, (_, j) => {
    if (i === j) return 1.0;
    const xi = mat[i], xj = mat[j];
    const mi = _mean(xi), mj = _mean(xj);
    let cov = 0, vi = 0, vj = 0;
    for (let t = 0; t < T; t++) {
      const di = xi[t] - mi, dj = xj[t] - mj;
      cov += di * dj; vi += di * di; vj += dj * dj;
    }
    return (vi > 1e-12 && vj > 1e-12) ? Math.max(-0.95, Math.min(0.95, cov / Math.sqrt(vi * vj))) : 0;
  }));
  const L = _cholesky(corr);

  const simulateEngine = (mode, seed) => {
    const rng = _mulberry32(seed);
    const yrTotals = Array.from({ length: horizonY + 1 }, () => new Float64Array(nPaths));
    const finalW = new Float64Array(nPaths);
    const maxDds = new Float64Array(nPaths);
    const blockSz = 6;
    const nu = 7.0;

    for (let p = 0; p < nPaths; p++) {
      const hVal = wVec.map(w => initAmt * w);
      yrTotals[0][p] = initAmt;
      let twr = 1.0, peakTwr = 1.0, mdd = 0.0;
      const hCur = gFits.map(g => g.hNext);
      let blkStart = Math.floor(rng() * Math.max(1, T - blockSz));
      let blkPos = 0;

      for (let m = 0; m < nMonths; m++) {
        const stepR = new Array(nA);
        if (mode === 'bb') {
          if (blkPos >= blockSz) { blkStart = Math.floor(rng() * Math.max(1, T - blockSz)); blkPos = 0; }
          const idx = Math.min(T - 1, blkStart + blkPos);
          blkPos++;
          for (let a = 0; a < nA; a++) stepR[a] = mat[a][idx];
        } else {
          const zG = Array.from({ length: nA }, () => _randn(rng));
          const chi = _randChiSquare(rng, nu);
          const scaleT = Math.sqrt((nu - 2) / Math.max(1e-6, chi));
          for (let a = 0; a < nA; a++) {
            let y = 0;
            for (let k = 0; k <= a; k++) y += L[a][k] * zG[k];
            const eps = Math.sqrt(hCur[a]) * y * scaleT;
            stepR[a] = Math.max(-0.55, Math.min(0.80, gFits[a].mu + eps));
            hCur[a] = Math.max(1e-10, Math.min(25 * gFits[a].varUncond, gFits[a].omega + gFits[a].alpha * eps * eps + gFits[a].beta * hCur[a]));
          }
        }

        let totBefore = 0, totAfter = 0;
        for (let a = 0; a < nA; a++) { totBefore += hVal[a]; hVal[a] *= (1 + stepR[a]); totAfter += hVal[a]; }
        const rp = totBefore > 1e-9 ? (totAfter / totBefore - 1) : 0;
        twr *= (1 + rp);
        peakTwr = Math.max(peakTwr, twr);
        mdd = Math.min(mdd, (twr / peakTwr - 1) * 100);

        if (moTop > 0) {
          let defSum = 0;
          const defs = new Array(nA);
          for (let a = 0; a < nA; a++) { defs[a] = Math.max(0, (totAfter + moTop) * wVec[a] - hVal[a]); defSum += defs[a]; }
          for (let a = 0; a < nA; a++) hVal[a] += moTop * (defSum > 1e-9 ? defs[a] / defSum : wVec[a]);
        }
        if ((m + 1) % 12 === 0) {
          let totNow = 0;
          for (let a = 0; a < nA; a++) totNow += hVal[a];
          let breach = false;
          for (let a = 0; a < nA; a++) if (Math.abs(hVal[a] / Math.max(1e-9, totNow) - wVec[a]) > 0.05) breach = true;
          if (breach) for (let a = 0; a < nA; a++) hVal[a] = totNow * wVec[a];
          yrTotals[(m + 1) / 12][p] = totNow;
        }
      }
      let fin = 0;
      for (let a = 0; a < nA; a++) fin += hVal[a];
      finalW[p] = fin;
      maxDds[p] = mdd;
    }

    const sortedFin = Array.from(finalW).sort((a, b) => a - b);
    const sortedDd = Array.from(maxDds).sort((a, b) => a - b);
    const k5 = Math.max(1, Math.ceil(0.05 * nPaths));
    const totalCash = initAmt + moTop * nMonths;
    const dec = curr === 'IDR' ? 0 : 2;
    const rnd = v => Number(v.toFixed(dec));
    const fan = { p10: [], p50: [], p90: [] };
    for (let y = 0; y <= horizonY; y++) {
      const s = Array.from(yrTotals[y]).sort((a, b) => a - b);
      fan.p10.push(rnd(_percentile(s, 10)));
      fan.p50.push(rnd(_percentile(s, 50)));
      fan.p90.push(rnd(_percentile(s, 90)));
    }
    return {
      metrics: {
        median_final_wealth: rnd(_percentile(sortedFin, 50)),
        p10_final_wealth: rnd(_percentile(sortedFin, 10)),
        p90_final_wealth: rnd(_percentile(sortedFin, 90)),
        cvar_95_terminal_wealth: rnd(_mean(sortedFin.slice(0, k5))),
        prob_loss_vs_cash_pct: Number(((sortedFin.filter(v => v < totalCash).length / nPaths) * 100).toFixed(1)),
        median_max_drawdown_pct: Number(_percentile(sortedDd, 50).toFixed(2)),
        cvar_95_max_drawdown_pct: Number(_mean(sortedDd.slice(0, k5)).toFixed(2))
      },
      fan,
      finalW: sortedFin
    };
  };

  const bb = simulateEngine('bb', 42);
  const ga = simulateEngine('garch', 43);
  const totalCash = initAmt + moTop * nMonths;
  const comb = [...bb.finalW, ...ga.finalW].sort((a, b) => a - b);
  const lo = Math.min(totalCash * 0.9, _percentile(comb, 0.5));
  const hi = Math.max(lo + 1, totalCash * 1.1, _percentile(comb, 99.5));
  const nBins = 24;
  const step = (hi - lo) / nBins;
  const binEdges = Array.from({ length: nBins + 1 }, (_, i) => Math.round(lo + i * step));
  const binCenters = Array.from({ length: nBins }, (_, i) => Math.round(lo + (i + 0.5) * step));
  const bbCounts = new Array(nBins).fill(0), gaCounts = new Array(nBins).fill(0);
  for (const v of bb.finalW) bbCounts[Math.min(nBins - 1, Math.max(0, Math.floor((v - lo) / step)))]++;
  for (const v of ga.finalW) gaCounts[Math.min(nBins - 1, Math.max(0, Math.floor((v - lo) / step)))]++;

  return {
    currency: curr,
    horizon_years: horizonY,
    n_paths: nPaths,
    total_cash_contributed: Math.round(totalCash),
    block_bootstrap: bb.metrics,
    garch_student_t: ga.metrics,
    fan_chart: {
      years: Array.from({ length: horizonY + 1 }, (_, y) => y === 0 ? 'Start' : `Yr ${y}`),
      cash_in: Array.from({ length: horizonY + 1 }, (_, y) => Math.round(initAmt + moTop * y * 12)),
      block_bootstrap: bb.fan,
      garch_student_t: ga.fan
    },
    histogram: { bin_edges: binEdges, bin_centers: binCenters, bb_counts: bbCounts, garch_counts: gaCounts }
  };
}

function runHistoricalBacktestLocal(dfId, dfSg, weightsMap, startAmountIdr = 100_000_000, monthlyTopUpIdr = 0) {
  const sim = (frame, startAmt, moTop) => {
    const active = Object.keys(weightsMap).filter(c => weightsMap[c] > 0 && frame.cols[c]);
    const wSum = active.reduce((a, c) => a + weightsMap[c], 0) || 1;
    const wVec = active.map(c => weightsMap[c] / wSum);
    const n = frame.dates.length;
    let w = startAmt, peak = startAmt, twr = 1.0, peakTwr = 1.0, maxDd = 0.0;
    const wealthArr = [], ddArr = [];
    for (let i = 0; i < n; i++) {
      let rp = 0;
      for (let a = 0; a < active.length; a++) rp += wVec[a] * (frame.cols[active[a]][i] || 0);
      w = w * (1 + rp) + moTop;
      twr *= (1 + rp);
      peakTwr = Math.max(peakTwr, twr);
      const dd = (twr / peakTwr - 1) * 100;
      maxDd = Math.min(maxDd, dd);
      wealthArr.push(Math.round(w));
      ddArr.push(Number(dd.toFixed(2)));
    }
    const yrs = Math.max(0.1, n / 12);
    const cagr = (Math.pow(twr, 1 / yrs) - 1) * 100;
    return {
      start_date: frame.dates[0] || '',
      end_date: frame.dates[n - 1] || '',
      years: Number(yrs.toFixed(1)),
      total_cash_contributed: Math.round(startAmt + moTop * n),
      final_wealth: Math.round(w),
      twr_cagr_pct: Number(cagr.toFixed(2)),
      max_drawdown_pct: Number(maxDd.toFixed(2)),
      wealthArr,
      ddArr
    };
  };
  const rId = sim(dfId, startAmountIdr, monthlyTopUpIdr);
  const rSg = sim(dfSg, startAmountIdr / 14250, monthlyTopUpIdr / 14250);
  return {
    weights_used: Object.fromEntries(Object.entries(weightsMap).map(([k, v]) => [k, Number((v * 100).toFixed(1))])),
    idr: { start_date: rId.start_date, end_date: rId.end_date, years: rId.years, total_cash_contributed: rId.total_cash_contributed, final_wealth: rId.final_wealth, twr_cagr_pct: rId.twr_cagr_pct, max_drawdown_pct: rId.max_drawdown_pct },
    sgd: { twr_cagr_pct: rSg.twr_cagr_pct, max_drawdown_pct: rSg.max_drawdown_pct },
    chart: { dates: dfId.dates, wealth_idr: rId.wealthArr, drawdown_idr_pct: rId.ddArr, wealth_sgd: rSg.wealthArr, drawdown_sgd_pct: rSg.ddArr }
  };
}

function runSevereCrisisStressLocal(marketBundle, weightsMap) {
  const cDates = marketBundle?.crisis_dates || [];
  const c = marketBundle?.crisis || {};
  if (!cDates.length) return { error: 'Crisis dataset unavailable in synced bundle.' };

  const evalWindow = (startDt, endDt, rdptShock, cpiShockPct) => {
    const idxs = [];
    for (let i = 0; i < cDates.length; i++) if (cDates[i] >= startDt && cDates[i] <= endDt) idxs.push(i);
    if (!idxs.length) return { idr_return_pct: 0, real_idr_return_pct: 0, sgd_return_pct: 0 };
    const colRet = col => {
      if (!c[col]) return 0;
      let prod = 1;
      for (const i of idxs) prod *= (1 + (c[col][i] || 0));
      return prod - 1;
    };
    const slRetIdr = {
      cash_idr: 0.12,
      fx_reserve: 0.5 * colRet('sgd_cash_idr') + 0.5 * colRet('usd_cash_idr'),
      gold_bars: colRet('gold_spot_idr') || colRet('gold_antam_idr'),
      rdpu: 0.10,
      corp_rdpt: rdptShock,
      gov_bonds: rdptShock * 0.5,
      idx_equity: colRet('idx_jkse'),
      us_equity: colRet('us_spy_idr') || colRet('usd_cash_idr')
    };
    const wTot = Object.values(weightsMap).reduce((a, b) => a + b, 0) || 1;
    let portIdr = 0;
    for (const [sl, w] of Object.entries(weightsMap)) portIdr += (w / wTot) * (slRetIdr[sl] ?? 0);
    const sgdFx = colRet('sgd_cash_idr');
    const portReal = (1 + portIdr) / (1 + cpiShockPct / 100) - 1;
    const portSgd = (1 + portIdr) / Math.max(0.1, 1 + sgdFx) - 1;
    return {
      idr_return_pct: Number((portIdr * 100).toFixed(2)),
      real_idr_return_pct: Number((portReal * 100).toFixed(2)),
      sgd_return_pct: Number((portSgd * 100).toFixed(2))
    };
  };

  return {
    weights_used: Object.fromEntries(Object.entries(weightsMap).map(([k, v]) => [k, Number((v * 100).toFixed(1))])),
    afc_1998_buy_and_hold: evalWindow('1997-07-01', '1998-09-30', -0.50, 95.0),
    gfc_2008_crash_only: evalWindow('2008-01-01', '2009-02-28', -0.12, 11.0)
  };
}

function analyzeCorrelationsLocal(dfId, dfSg) {
  const assets = Object.keys(dfId.cols);
  const corrMatrix = frame => {
    const out = {};
    for (const a of assets) {
      out[a] = {};
      const xa = frame.cols[a], ma = _mean(xa);
      for (const b of assets) {
        if (a === b) { out[a][b] = 1.0; continue; }
        const xb = frame.cols[b], mb = _mean(xb);
        let cov = 0, va = 0, vb = 0;
        for (let i = 0; i < xa.length; i++) {
          const da = xa[i] - ma, db = xb[i] - mb;
          cov += da * db; va += da * da; vb += db * db;
        }
        out[a][b] = (va > 1e-12 && vb > 1e-12) ? Number((cov / Math.sqrt(va * vb)).toFixed(2)) : 0.0;
      }
    }
    return out;
  };
  return { assets, corr_idr: corrMatrix(dfId), corr_sgd: corrMatrix(dfSg) };
}
