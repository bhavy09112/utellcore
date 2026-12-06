"""Honest ranges, not single guesses. Empirical split-conformal-style quantiles over supplier history,
with an explicit abstain when the history is too short to support a range."""
from __future__ import annotations

import math
from datetime import timedelta

MIN_N = 8


def _q(sorted_vals: list[float], p: float) -> float:
    n = len(sorted_vals)
    k = min(n, max(1, math.ceil((n + 1) * p)))      # conformal quantile index
    return float(sorted_vals[k - 1])


def replacement_eta(store, vendor: str, needed_by_iso: str | None = None, series: str = "accessory") -> dict:
    hist = (store.supplier_history["series"].get(vendor) or {}).get(series, [])
    base = {"vendor": vendor, "n_history": len(hist), "method": "empirical split-conformal quantiles (80% interval)",
            "history_is_synthetic": bool(store.supplier_history.get("synthetic")), "unit": "days from shortage report to replacement arrival"}
    if len(hist) < MIN_N:
        return {**base, "abstained": True, "reason": f"only {len(hist)} past cases for {vendor}; need >= {MIN_N} for a defensible range. Ask the vendor for a committed date."}
    s = sorted(hist)
    lo, mid, hi = _q(s, 0.10), _q(s, 0.50), _q(s, 0.90)
    out = {**base, "abstained": False, "days_low": lo, "days_median": mid, "days_high": hi,
           "arrival_window": [(store.as_of + timedelta(days=lo)).date().isoformat(), (store.as_of + timedelta(days=hi)).date().isoformat()]}
    if needed_by_iso:
        from .engine import parse_when
        need = parse_when(needed_by_iso)
        if need:
            avail = (need - store.as_of.replace(tzinfo=None)).total_seconds() / 86400
            on_time = sum(1 for v in s if v <= avail) / len(s)
            out.update(needed_by=needed_by_iso, days_available=round(avail, 1), p_arrives_in_time=round(on_time, 2),
                       note="P(on time) is the share of past cases that arrived within the days available; it is a frequency, not a promise.")
    return out
