/* Kuratha On-Device Portfolio Valuation, Multi-Currency, Rebalance & Atomic Transaction-NAV Engine */

function resolveHoldingPriceCol(h, availCols) {
  const sym = String(h.symbol || '').trim();
  const symU = sym.toUpperCase();
  const sleeve = h.sleeve || '';
  const unit = String(h.unit_type || 'idr').toLowerCase();
  if (unit === 'idr' || sleeve === 'cash_idr') return null;

  const has = c => availCols.has(c);
  if (has(sym)) return sym;
  if (has(symU)) return symU;

  if (sleeve === 'gold_bars' || unit === 'gram') {
    return has('gold_antam_idr') ? 'gold_antam_idr' : null;
  }
  if (sleeve === 'fx_reserve') {
    const code = (unit !== 'idr' && unit.length === 3) ? unit : symU.slice(0, 3).toLowerCase();
    if (has(`${code}idr`)) return `${code}idr`;
    return null;
  }
  if (sleeve === 'idx_equity') {
    const jk = symU.endsWith('.JK') ? symU : `${symU}.JK`;
    return has(jk) ? jk : null;
  }
  if (sleeve === 'us_equity') {
    return has(symU) ? symU : null;
  }
  const cands = [
    `fund_${sym}`,
    `rdpu_${sym.toLowerCase()}`,
    `rdpt_corp_${sym.toLowerCase()}`,
    `rdpt_sbn_${sym.toLowerCase()}`
  ];
  for (const c of cands) if (has(c)) return c;
  if (sleeve === 'gov_bonds' && has('rdpt_sbn_rd13')) return 'rdpt_sbn_rd13';
  return null;
}

function _priceOnDate(dailyDates, dailyIdr, col, targetDate) {
  const arr = dailyIdr?.[col];
  if (!arr || !arr.length || !dailyDates || !dailyDates.length || !targetDate) return null;
  let idx = -1;
  for (let i = 0; i < dailyDates.length; i++) {
    if (dailyDates[i] <= targetDate) idx = i;
    else break;
  }
  if (idx < 0) idx = 0;
  return _priceAtIndex(dailyIdr, col, idx);
}

function computePortfolioSnapshot(db, marketBundle) {
  const holdings = db.listHoldings();
  const settings = db.getSettings();
  const tw = settings.target_weights || {};
  const navBaseDate = settings.nav_state?.locked ? String(settings.nav_state.base_date || '') : '';
  const latestPrices = marketBundle?.latest_prices || {};
  const fxRates = { IDR: 1.0, ...(marketBundle?.fx_rates || { SGD: 14250, USD: 16500 }) };
  const sgdidr = Number(fxRates.SGD || 14250);
  const availCols = new Set(Object.keys(latestPrices));
  const asOf = marketBundle?.as_of_date || new Date().toISOString().slice(0, 10);

  const enriched = [];
  const sleeveTotals = {};
  SLEEVE_NAMES.forEach(s => { sleeveTotals[s] = 0; });
  const fxValByCur = {};

  let totalMarket = 0;
  let totalCost = 0;
  let totalWalkAway = 0;
  const dailyDates = marketBundle?.daily_dates || [];
  const dailyIdr = marketBundle?.daily_idr || {};

  for (const h of holdings) {
    const qty = Number(h.quantity || 0);
    const unit = String(h.unit_type || 'idr').toLowerCase();
    const manualPx = h.manual_price_idr !== null && h.manual_price_idr !== undefined ? Number(h.manual_price_idr) : null;
    const priceCol = resolveHoldingPriceCol(h, availCols);

    let unitPx = 1.0;
    if (unit === 'idr') {
      unitPx = 1.0;
    } else if (manualPx !== null && manualPx > 0) {
      unitPx = manualPx;
    } else if (priceCol && latestPrices[priceCol] > 0) {
      unitPx = Number(latestPrices[priceCol]);
    } else if (h.sleeve === 'fx_reserve' && fxRates[unit.toUpperCase()] > 0) {
      unitPx = Number(fxRates[unit.toUpperCase()]);
    } else if (Number(h.avg_cost_idr) > 0) {
      unitPx = Number(h.avg_cost_idr);
    }

    const mvIdr = qty * unitPx;
    let costIdr = mvIdr;
    if (unit === 'idr') {
      costIdr = qty;
    } else if (Number(h.avg_cost_idr) > 0) {
      costIdr = qty * Number(h.avg_cost_idr);
    } else {
      // Auto-anchor cost basis to the closing price on the date the holding was set (or NAV base date)
      const hDate = String(h.updated_at || '').slice(0, 10);
      const refDate = (navBaseDate && (!hDate || navBaseDate < hDate)) ? navBaseDate : hDate;
      const colForHist = priceCol || (h.sleeve === 'fx_reserve' ? `${unit}idr` : null);
      const refPx = colForHist ? _priceOnDate(dailyDates, dailyIdr, colForHist, refDate) : null;
      costIdr = (refPx && refPx > 0) ? qty * refPx : mvIdr;
    }
    const pnlIdr = mvIdr - costIdr;
    const pnlPct = costIdr > 0 ? (pnlIdr / costIdr) * 100.0 : 0.0;

    let exitHaircut = 0.0;
    if (h.sleeve === 'gold_bars') exitHaircut = 0.095;
    else if (h.sleeve === 'idx_equity') exitHaircut = 0.0025;
    else if (h.sleeve === 'us_equity') exitHaircut = 0.005;
    const walkAway = mvIdr * (1.0 - exitHaircut);

    totalMarket += mvIdr;
    totalCost += costIdr;
    totalWalkAway += walkAway;
    if (sleeveTotals[h.sleeve] !== undefined) sleeveTotals[h.sleeve] += mvIdr;

    if (h.sleeve === 'fx_reserve' && mvIdr > 0) {
      const cCode = (unit.length === 3 && unit !== 'idr') ? unit : String(h.symbol || 'usd').slice(0, 3).toLowerCase();
      fxValByCur[cCode] = (fxValByCur[cCode] || 0) + mvIdr;
    }

    enriched.push({
      ...h,
      price_col: priceCol,
      unit_price_idr: Number(unitPx.toFixed(4)),
      market_value_idr: Math.round(mvIdr),
      cost_basis_idr: Math.round(costIdr),
      unrealized_pnl_idr: Math.round(pnlIdr),
      unrealized_pnl_pct: Number(pnlPct.toFixed(2)),
      walk_away_idr: Math.round(walkAway)
    });
  }

  const fxTot = Object.values(fxValByCur).reduce((a, b) => a + b, 0);
  const fxBreakdown = {};
  if (fxTot > 0) {
    Object.entries(fxValByCur).forEach(([c, v]) => { fxBreakdown[c] = Number((v / fxTot).toFixed(4)); });
  }

  const sleeves = SLEEVE_NAMES.map(s => {
    const val = sleeveTotals[s] || 0;
    const curPct = totalMarket > 0 ? (val / totalMarket) * 100.0 : 0.0;
    const tgtPct = Number(tw[s] || 0) * 100.0;
    const targetIdr = totalMarket * Number(tw[s] || 0);
    return {
      sleeve: s,
      label: SLEEVE_LABELS[s] || s,
      value_idr: Math.round(val),
      market_value_idr: Math.round(val),
      current_pct: Number(curPct.toFixed(2)),
      target_pct: Number(tgtPct.toFixed(2)),
      drift_pct: Number((curPct - tgtPct).toFixed(2)),
      drift_idr: Math.round(val - targetIdr)
    };
  });

  const nonIdrVal = (sleeveTotals.fx_reserve || 0) + (sleeveTotals.gold_bars || 0) + (sleeveTotals.us_equity || 0);
  const nonIdrPct = totalMarket > 0 ? (nonIdrVal / totalMarket) * 100.0 : 0.0;

  return {
    as_of_date: asOf,
    sgdidr_rate: sgdidr,
    fx_rates: fxRates,
    display_currencies: Object.keys(fxRates),
    fx_breakdown: fxBreakdown,
    total_market_idr: Math.round(totalMarket),
    total_market_sgd: Number((totalMarket / sgdidr).toFixed(2)),
    total_cost_idr: Math.round(totalCost),
    total_pnl_idr: Math.round(totalMarket - totalCost),
    total_pnl_pct: totalCost > 0 ? Number((((totalMarket - totalCost) / totalCost) * 100.0).toFixed(2)) : 0.0,
    total_unrealized_pnl_idr: Math.round(totalMarket - totalCost),
    total_unrealized_pnl_pct: totalCost > 0 ? Number((((totalMarket - totalCost) / totalCost) * 100.0).toFixed(2)) : 0.0,
    total_walk_away_idr: Math.round(totalWalkAway),
    non_idr_shield_pct: Number(nonIdrPct.toFixed(1)),
    sleeves,
    holdings: enriched
  };
}

function computeRebalancePlan(snap, monthlyTopUpIdr = 0, driftBandPct = 5.0) {
  const sleeves = snap.sleeves || [];
  const total = Number(snap.total_market_idr || 0);
  if (total <= 0) {
    return { needed: false, max_drift_pct: 0, summary: 'Add holdings to calculate drift and rebalance guidance.', actions: [] };
  }
  const maxDrift = Math.max(0, ...sleeves.map(s => Math.abs(Number(s.drift_pct || 0))));
  const needed = maxDrift > driftBandPct;
  const actions = [];
  const budget = Math.max(0, Number(monthlyTopUpIdr || 0));

  const under = sleeves.filter(s => s.drift_idr < -100000).sort((a, b) => a.drift_idr - b.drift_idr);
  const over = sleeves.filter(s => s.drift_idr > 100000).sort((a, b) => b.drift_idr - a.drift_idr);

  if (budget > 0 && under.length) {
    const totalDef = under.reduce((acc, s) => acc + Math.abs(s.drift_idr), 0);
    for (const s of under) {
      const share = Math.min(Math.abs(s.drift_idr), budget * (Math.abs(s.drift_idr) / Math.max(1, totalDef)));
      if (share >= 50000) {
        actions.push({
          sleeve: s.sleeve,
          label: s.label,
          action: 'BUY (TOP-UP)',
          amount_idr: Math.round(share),
          reason: `Underweight by ${Math.abs(s.drift_pct).toFixed(1)}% (${s.current_pct.toFixed(1)}% vs ${s.target_pct.toFixed(1)}%)`
        });
      }
    }
  } else {
    for (const s of under) {
      if (Math.abs(s.drift_pct) >= 2.0) {
        actions.push({
          sleeve: s.sleeve,
          label: s.label,
          action: 'BUY',
          amount_idr: Math.abs(s.drift_idr),
          reason: `Underweight by ${Math.abs(s.drift_pct).toFixed(1)}%`
        });
      }
    }
  }
  for (const s of over) {
    if (Math.abs(s.drift_pct) >= driftBandPct) {
      actions.push({
        sleeve: s.sleeve,
        label: s.label,
        action: 'TRIM / HOLD',
        amount_idr: Math.abs(s.drift_idr),
        reason: `Overweight by +${s.drift_pct.toFixed(1)}% (above ${driftBandPct}% band)`
      });
    }
  }
  const summary = needed
    ? `Max sleeve drift is ${maxDrift.toFixed(1)}% (band ${driftBandPct}%). Prioritize underweight sleeves with new cash first.`
    : `Portfolio is well balanced (max drift ${maxDrift.toFixed(1)}% within ${driftBandPct}% tolerance).`;
  return { needed, max_drift_pct: Number(maxDrift.toFixed(2)), summary, actions };
}

function applyTransactionToPortfolio(db, payload, marketBundle) {
  const txType = String(payload.tx_type || '').trim().toUpperCase();
  if (!TX_TYPES.includes(txType)) throw new Error(`Invalid tx_type '${txType}'.`);
  const txDate = String(payload.tx_date || '').trim() || new Date().toISOString().slice(0, 10);
  if (!/^\d{4}-\d{2}-\d{2}$/.test(txDate)) throw new Error('tx_date must be YYYY-MM-DD.');

  const snapBefore = computePortfolioSnapshot(db, marketBundle);
  const byId = {};
  snapBefore.holdings.forEach(h => { byId[Number(h.id)] = h; });

  const holdingId = payload.holding_id ? Number(payload.holding_id) : null;
  let cashHoldingId = payload.cash_holding_id ? Number(payload.cash_holding_id) : null;
  if (cashHoldingId === holdingId) cashHoldingId = null;

  let amountIdr = Math.max(0, Number(payload.amount_idr || 0));
  const feeIdr = Math.max(0, Number(payload.fee_idr || 0));
  const qtyIn = Math.max(0, Number(payload.quantity || 0));

  let sleeve = payload.sleeve || 'cash_idr';
  let symbol = String(payload.symbol || '').trim().toUpperCase();
  let qtyAbs = qtyIn;
  let qtyDelta = 0;
  let cashQtyDelta = 0;
  let newAvgCost = null;

  if (holdingId) {
    const h = byId[holdingId];
    if (!h) throw new Error(`Selected holding (id=${holdingId}) not found.`);
    sleeve = h.sleeve;
    symbol = h.symbol;
    const unitType = String(h.unit_type || 'idr').toLowerCase();
    const unitPx = unitType === 'idr' ? 1.0 : Number(h.unit_price_idr || 0);

    if (qtyIn > 0) {
      qtyAbs = qtyIn;
      if (amountIdr <= 0 && unitPx > 0) amountIdr = qtyAbs * unitPx;
    } else if (amountIdr > 0) {
      if (unitType === 'idr') qtyAbs = amountIdr;
      else if (unitPx > 0) qtyAbs = amountIdr / unitPx;
      else throw new Error(`Enter quantity for '${h.name}' (no live unit price).`);
    } else {
      throw new Error('Enter a positive amount or quantity.');
    }

    const oldQty = Number(h.quantity);
    if (txType === 'DEPOSIT' || txType === 'BUY') {
      qtyDelta = qtyAbs;
      const oldAvg = Number(h.avg_cost_idr || 0);
      if (unitType !== 'idr' && oldAvg > 0 && (oldQty + qtyAbs) > 0 && amountIdr > 0) {
        newAvgCost = (oldQty * oldAvg + amountIdr) / (oldQty + qtyAbs);
      }
    } else if (txType === 'DIVIDEND') {
      const netDiv = Math.max(0, amountIdr - feeIdr);
      if (unitType === 'idr') qtyDelta = netDiv;
      else if (qtyIn <= 0 && unitPx > 0) qtyDelta = netDiv / unitPx;
      else qtyDelta = qtyAbs;
    } else if (txType === 'WITHDRAW' || txType === 'SELL') {
      if (qtyAbs > oldQty + 1e-6) {
        throw new Error(`Insufficient balance in ${h.name}: held ${oldQty}, cannot deduct ${qtyAbs}.`);
      }
      qtyDelta = -Math.min(oldQty, qtyAbs);
    }
  } else if (amountIdr <= 0) {
    throw new Error('Enter an amount > 0.');
  }

  if (cashHoldingId && (txType === 'BUY' || txType === 'SELL')) {
    const ch = byId[cashHoldingId];
    if (!ch) throw new Error(`Selected cash holding (id=${cashHoldingId}) not found.`);
    const cUnit = String(ch.unit_type || 'idr').toLowerCase();
    const cPx = cUnit === 'idr' ? 1.0 : Number(ch.unit_price_idr || 0);
    if (cPx <= 0) throw new Error(`Cash holding '${ch.name}' has no valid unit price.`);
    if (txType === 'BUY') {
      const needed = (amountIdr + feeIdr) / cPx;
      if (needed > Number(ch.quantity) + 1e-6) {
        throw new Error(`Insufficient cash in ${ch.name}: held ${ch.quantity}, need ${needed}.`);
      }
      cashQtyDelta = -Math.min(Number(ch.quantity), needed);
    } else {
      cashQtyDelta = Math.max(0, amountIdr - feeIdr) / cPx;
    }
  } else {
    cashHoldingId = null;
  }

  if (holdingId && Math.abs(qtyDelta) > 0) db.adjustHoldingQuantity(holdingId, qtyDelta, newAvgCost);
  if (cashHoldingId && Math.abs(cashQtyDelta) > 0) db.adjustHoldingQuantity(cashHoldingId, cashQtyDelta);

  const tx = db.addTransactionRow({
    tx_date: txDate,
    tx_type: txType,
    sleeve,
    symbol,
    quantity: qtyAbs,
    amount_idr: Number(amountIdr.toFixed(2)),
    fee_idr: feeIdr,
    holding_id: holdingId,
    qty_delta: qtyDelta,
    cash_holding_id: cashHoldingId,
    cash_qty_delta: cashQtyDelta,
    notes: String(payload.notes || '').trim()
  });

  if (db.getNavState().locked) {
    const cfDelta = txType === 'DEPOSIT' ? amountIdr : (txType === 'WITHDRAW' ? -amountIdr : 0);
    const snapAfter = computePortfolioSnapshot(db, marketBundle);
    const row = db.recordNavSnapshot(txDate, snapAfter.total_market_idr, snapAfter.sgdidr_rate, cfDelta);
    if (row && Math.abs(row.unit_delta_applied || 0) > 0) {
      db.setTransactionUnitDelta(tx.id, row.unit_delta_applied);
      tx.unit_delta = row.unit_delta_applied;
    }
  }
  return tx;
}

function revertTransactionFromPortfolio(db, txId, marketBundle) {
  const tx = db.getTransaction(txId);
  if (!tx) return null;
  if (tx.holding_id && Math.abs(Number(tx.qty_delta || 0)) > 0) {
    db.adjustHoldingQuantity(tx.holding_id, -Number(tx.qty_delta));
  }
  if (tx.cash_holding_id && Math.abs(Number(tx.cash_qty_delta || 0)) > 0) {
    db.adjustHoldingQuantity(tx.cash_holding_id, -Number(tx.cash_qty_delta));
  }
  db.deleteTransactionRow(txId);
  if (db.getNavState().locked) {
    const cfDelta = tx.tx_type === 'DEPOSIT' ? -Number(tx.amount_idr) : (tx.tx_type === 'WITHDRAW' ? Number(tx.amount_idr) : 0);
    const ud = Number(tx.unit_delta || 0);
    const snapAfter = computePortfolioSnapshot(db, marketBundle);
    db.recordNavSnapshot(tx.tx_date, snapAfter.total_market_idr, snapAfter.sgdidr_rate, cfDelta, Math.abs(ud) > 0 ? -ud : null);
  }
  return tx;
}

function _priceAtIndex(dailyIdr, col, idx) {
  const arr = dailyIdr?.[col];
  if (!arr || !arr.length) return null;
  for (let i = Math.min(idx, arr.length - 1); i >= 0; i--) {
    const v = arr[i];
    if (v !== null && v !== undefined && Number.isFinite(Number(v)) && Number(v) > 0) {
      return Number(v);
    }
  }
  return null;
}

function _backfillMissedNavSnapshots(db, marketBundle, currentSnap) {
  const navState = db.getNavState();
  if (!navState.locked) return;
  const dDates = marketBundle?.daily_dates || [];
  const dailyIdr = marketBundle?.daily_idr || {};
  if (!dDates.length) return;

  const existing = db.listNavSnapshots();
  if (!existing.length) return;
  const existingDates = new Set(existing.map(s => s.date));
  const lastRecordedDate = existing[existing.length - 1].date;
  const targetEnd = currentSnap.as_of_date;
  if (!targetEnd || lastRecordedDate >= targetEnd) return;

  const holdings = db.listHoldings();
  if (!holdings.length) return;
  const availCols = new Set(Object.keys(dailyIdr));
  const latestPrices = marketBundle?.latest_prices || {};
  const fxRates = currentSnap.fx_rates || { IDR: 1.0, SGD: 14250 };

  for (let idx = 0; idx < dDates.length; idx++) {
    const dt = dDates[idx];
    if (dt <= lastRecordedDate || dt >= targetEnd || existingDates.has(dt)) continue;

    let totalIdr = 0;
    for (const h of holdings) {
      const qty = Number(h.quantity || 0);
      if (qty <= 0) continue;
      const unit = String(h.unit_type || 'idr').toLowerCase();
      const manualPx = h.manual_price_idr !== null && h.manual_price_idr !== undefined ? Number(h.manual_price_idr) : null;
      const priceCol = resolveHoldingPriceCol(h, availCols);

      let unitPx = 1.0;
      if (unit === 'idr') {
        unitPx = 1.0;
      } else if (manualPx !== null && manualPx > 0) {
        unitPx = manualPx;
      } else if (priceCol) {
        const histPx = _priceAtIndex(dailyIdr, priceCol, idx);
        unitPx = histPx || Number(latestPrices[priceCol] || h.avg_cost_idr || 0);
      } else if (h.sleeve === 'fx_reserve') {
        const fxCol = `${unit}idr`;
        const histFx = _priceAtIndex(dailyIdr, fxCol, idx);
        unitPx = histFx || Number(fxRates[unit.toUpperCase()] || h.avg_cost_idr || 0);
      } else if (Number(h.avg_cost_idr) > 0) {
        unitPx = Number(h.avg_cost_idr);
      }
      totalIdr += qty * unitPx;
    }

    if (totalIdr > 0) {
      const sgdAtDt = _priceAtIndex(dailyIdr, 'sgdidr', idx) || currentSnap.sgdidr_rate;
      db.recordNavSnapshot(dt, Math.round(totalIdr), sgdAtDt, 0);
      existingDates.add(dt);
    }
  }
}

function computeNavResponse(db, marketBundle, currency = 'IDR') {
  const snap = computePortfolioSnapshot(db, marketBundle);
  const navState = db.getNavState();
  if (navState.locked && snap.total_market_idr > 0) {
    _backfillMissedNavSnapshots(db, marketBundle, snap);
    db.recordNavSnapshot(snap.as_of_date, snap.total_market_idr, snap.sgdidr_rate);
  }
  const snaps = db.listNavSnapshots();
  const fxRates = snap.fx_rates || { IDR: 1 };
  const effCurr = fxRates[currency.toUpperCase()] ? currency.toUpperCase() : 'IDR';
  const baseNav = Number(navState.base_nav || 100);

  const mddOf = arr => {
    let peak = 0, mdd = 0;
    for (const v of arr) { peak = Math.max(peak, v); if (peak > 0) mdd = Math.min(mdd, (v / peak - 1) * 100); }
    return Number(mdd.toFixed(2));
  };

  let stats = { latest_nav_idr: null, latest_nav_selected: null, total_return_idr_pct: null, total_return_selected_pct: null, max_dd_idr_pct: null, max_dd_selected_pct: null, points: 0 };
  if (snaps.length) {
    const dDates = marketBundle?.daily_dates || [];
    const fxCol = effCurr !== 'IDR' ? (marketBundle?.daily_idr?.[`${effCurr.toLowerCase()}idr`] || null) : null;
    const fxAtDate = dt => {
      if (!fxCol || !dDates.length) return fxRates[effCurr] || 1;
      let last = fxRates[effCurr] || 1;
      for (let i = 0; i < dDates.length; i++) {
        if (dDates[i] > dt) break;
        if (fxCol[i] > 0) last = fxCol[i];
      }
      return last;
    };
    const baseFx = effCurr === 'IDR' ? 1 : fxAtDate(navState.base_date || snaps[0].date);
    snaps.forEach(x => {
      const fxD = effCurr === 'IDR' ? 1 : fxAtDate(x.date);
      x.nav_selected = effCurr === 'IDR' ? Number(x.nav_idr) : Number((Number(x.nav_idr) * (baseFx / fxD)).toFixed(4));
    });
    const navIdrArr = snaps.map(x => Number(x.nav_idr));
    const navSelArr = snaps.map(x => Number(x.nav_selected));
    stats = {
      latest_nav_idr: Number(navIdrArr[navIdrArr.length - 1].toFixed(2)),
      latest_nav_selected: Number(navSelArr[navSelArr.length - 1].toFixed(2)),
      total_return_idr_pct: Number(((navIdrArr[navIdrArr.length - 1] / baseNav - 1) * 100).toFixed(2)),
      total_return_selected_pct: Number(((navSelArr[navSelArr.length - 1] / baseNav - 1) * 100).toFixed(2)),
      max_dd_idr_pct: mddOf(navIdrArr),
      max_dd_selected_pct: mddOf(navSelArr),
      points: snaps.length
    };
  }
  return { currency: effCurr, fx_rates: fxRates, nav_state: db.getNavState(), snapshots: snaps, stats };
}
