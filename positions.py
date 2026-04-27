#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os
import sys
import json
import math
import io
import time
import contextlib
from pathlib import Path
from typing import Dict, List, Any, Optional

import schwabdev


CACHE_FILE = Path(r"C:\temp\positions_cache.json")
TOKENS_FILE = r"C:\temp\tokens.txt"
CALLBACK_URL = "https://127.0.0.1"


def safe_float(x, default=None) -> Optional[float]:
    try:
        if x is None:
            return default
        return float(x)
    except Exception:
        return default


def first_number(*values, default=None) -> Optional[float]:
    for v in values:
        n = safe_float(v, None)
        if n is not None:
            return n
    return default


def round_or_none(x, ndigits=2):
    if x is None:
        return None
    try:
        return round(float(x), ndigits)
    except Exception:
        return None


def load_cache() -> Optional[Dict[str, Any]]:
    try:
        if CACHE_FILE.exists():
            with open(CACHE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            data["ok"] = True
            data["stale"] = True
            data["source"] = "cache"
            data["warning"] = "Showing last cached positions because live Schwab positions failed."
            return data
    except Exception:
        return None
    return None


def save_cache(data: Dict[str, Any]) -> None:
    try:
        CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        copy = dict(data)
        copy["cached_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        with open(CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(copy, f, indent=2)
    except Exception:
        pass


def fetch_linked_accounts(client) -> List[Dict[str, str]]:
    raw = client.account_linked().json()
    if not isinstance(raw, list) or not raw:
        raise RuntimeError("No linked accounts returned by Schwab.")

    out = []
    for n in raw:
        out.append({
            "num": str(n.get("accountNumber") or n.get("accountId") or ""),
            "hash": str(n.get("hashValue") or n.get("hash") or ""),
            "disp": str(n.get("displayName") or n.get("description") or "") or str(n.get("accountNumber") or "")
        })
    return out


def parse_positions_response(resp: Dict[str, Any]) -> List[Dict[str, Any]]:
    sa = resp.get("securitiesAccount", {}) or {}
    positions = sa.get("positions", []) or []

    out = []
    for p in positions:
        inst = p.get("instrument", {}) or {}
        symbol = (inst.get("symbol") or "").upper().strip()
        if not symbol:
            continue

        long_qty = safe_float(p.get("longQuantity"), 0.0) or 0.0
        market_value = safe_float(p.get("marketValue"), 0.0) or 0.0
        long_open_pnl = safe_float(p.get("longOpenProfitLoss"), 0.0) or 0.0

        if long_qty <= 0:
            continue

        cost_basis = market_value - long_open_pnl
        avg_cost = (cost_basis / long_qty) if long_qty > 0 else 0.0
        market_price = (market_value / long_qty) if long_qty > 0 else 0.0

        out.append({
            "symbol": symbol,
            "qty": long_qty,
            "avg_cost": round(avg_cost, 4),
            "market_price": round(market_price, 4),
            "market_value": round(market_value, 2),
            "cost_basis": round(cost_basis, 2),
        })

    return out


def fetch_positions(client, acct_hash: str) -> List[Dict[str, Any]]:
    resp = client.account_details(acct_hash, fields="positions").json()
    return parse_positions_response(resp)


def fetch_quote_fields(client, symbol: str):
    """
    Best-effort only. If Schwab quote is slow/bad, positions still return.
    """
    try:
        q = client.quote(symbol).json()
        d = q.get(symbol, {}).get("quote", {}) or {}
        hi = safe_float(d.get("52WeekHigh"), float("nan"))
        lo = safe_float(d.get("52WeekLow"), float("nan"))
        return hi, lo
    except Exception:
        return float("nan"), float("nan")


def parse_account_balances_response(resp: Dict[str, Any]) -> Dict[str, Optional[float]]:
    sa = resp.get("securitiesAccount", {}) or {}

    current = sa.get("currentBalances", {}) or {}
    initial = sa.get("initialBalances", {}) or {}
    projected = sa.get("projectedBalances", {}) or {}

    settled_cash = first_number(
        current.get("cashBalance"),
        current.get("settledCash"),
        initial.get("cashBalance"),
        initial.get("cashAvailable"),
    )

    cash_available = first_number(
        current.get("cashAvailableForTrading"),
        current.get("cashAvailableForWithdrawal"),
        current.get("availableFundsNonMarginableTrade"),
        current.get("availableFunds"),
        current.get("cashBalance"),
        settled_cash,
    )

    buying_power = first_number(
        current.get("buyingPower"),
        current.get("dayTradingBuyingPower"),
        current.get("availableFundsNonMarginableTrade"),
        current.get("availableFunds"),
        current.get("cashAvailableForTrading"),
        cash_available,
    )

    liquidation_value = first_number(
        current.get("liquidationValue"),
        projected.get("liquidationValue"),
        initial.get("accountValue"),
    )

    return {
        "cash_available": round_or_none(cash_available, 2),
        "settled_cash": round_or_none(settled_cash, 2),
        "buying_power": round_or_none(buying_power, 2),
        "liquidation_value": round_or_none(liquidation_value, 2),
    }


def fetch_account_balances(client, acct_hash: str) -> Dict[str, Optional[float]]:
    resp = client.account_details(acct_hash).json()
    return parse_account_balances_response(resp)


def fetch_account_snapshot(client, acct_hash: str) -> tuple[List[Dict[str, Any]], Dict[str, Optional[float]]]:
    resp = client.account_details(acct_hash, fields="positions").json()
    return parse_positions_response(resp), parse_account_balances_response(resp)


def add_optional_sum(base: Optional[float], inc: Optional[float]) -> Optional[float]:
    if base is None and inc is None:
        return None
    return round((base or 0.0) + (inc or 0.0), 2)


def build_positions() -> Dict[str, Any]:
    app_key = os.getenv("app_key")
    app_secret = os.getenv("app_secret")

    if not app_key or not app_secret:
        raise RuntimeError("Set env vars app_key and app_secret")

    client = schwabdev.Client(app_key, app_secret, CALLBACK_URL, TOKENS_FILE)
    client.update_tokens_auto()

    accounts = fetch_linked_accounts(client)

    combined: Dict[str, Dict[str, Any]] = {}
    totals: Dict[str, Optional[float]] = {
        "cash_available": 0.0,
        "settled_cash": 0.0,
        "buying_power": 0.0,
        "liquidation_value": 0.0,
    }

    for acct in accounts:
        acct_hash = acct["hash"]

        try:
            rows, balances = fetch_account_snapshot(client, acct_hash)
        except Exception:
            rows = []
            balances = {
                "cash_available": None,
                "settled_cash": None,
                "buying_power": None,
                "liquidation_value": None,
            }

        totals["cash_available"] = add_optional_sum(
            totals["cash_available"],
            balances.get("cash_available")
        )
        totals["settled_cash"] = add_optional_sum(
            totals["settled_cash"],
            balances.get("settled_cash")
        )
        totals["buying_power"] = add_optional_sum(
            totals["buying_power"],
            balances.get("buying_power")
        )
        totals["liquidation_value"] = add_optional_sum(
            totals["liquidation_value"],
            balances.get("liquidation_value")
        )

        for row in rows:
            sym = row["symbol"]
            entry = combined.setdefault(sym, {
                "symbol": sym,
                "qty": 0.0,
                "market_value": 0.0,
                "cost_basis": 0.0,
            })
            entry["qty"] += row["qty"]
            entry["market_value"] += row["market_value"]
            entry["cost_basis"] += row["cost_basis"]

    result = []
    asset_total = 0.0

    skip_52w = os.getenv("SKIP_52W", "0").strip() == "1"

    for sym in sorted(combined.keys()):
        rec = combined[sym]
        qty = rec["qty"]
        market_value = rec["market_value"]
        cost_basis = rec["cost_basis"]
        avg_cost = (cost_basis / qty) if qty > 0 else 0.0
        market_price = (market_value / qty) if qty > 0 else 0.0
        gain_loss = market_value - cost_basis
        gain_loss_pct = (gain_loss / cost_basis * 100.0) if cost_basis else 0.0

        row = {
            "symbol": sym,
            "qty": round(qty, 6),
            "avg_cost": round(avg_cost, 4),
            "market_price": round(market_price, 4),
            "market_value": round(market_value, 2),
            "cost_basis": round(cost_basis, 2),
            "gain_loss": round(gain_loss, 2),
            "gain_loss_pct": round(gain_loss_pct, 4),
        }

        if not skip_52w:
            hi, lo = fetch_quote_fields(client, sym)

            if not math.isnan(hi):
                row["week52_high"] = round(hi, 4)
                row["dist_to_52w_high_dollar"] = round(hi - market_price, 4)
                row["dist_to_52w_high_pct"] = round(((hi - market_price) / hi) * 100.0, 4) if hi else None

            if not math.isnan(lo):
                row["week52_low"] = round(lo, 4)
                row["dist_from_52w_low_dollar"] = round(market_price - lo, 4)
                row["dist_from_52w_low_pct"] = round(((market_price - lo) / lo) * 100.0, 4) if lo else None

        result.append(row)
        asset_total += market_value

    asset_total = round(asset_total, 2)

    cash_available = totals.get("cash_available")
    settled_cash = totals.get("settled_cash")
    buying_power = totals.get("buying_power")
    liquidation_value = totals.get("liquidation_value")

    if liquidation_value is None:
        total_account_value = round(asset_total + (cash_available or 0.0), 2)
    else:
        total_account_value = round(liquidation_value, 2)

    pending_buy_notional = 0.0
    free_cash_after_pending = round((cash_available or 0.0) - pending_buy_notional, 2)

    summary = {
        "market_value": asset_total,
        "cost_basis": round(sum((r.get("cost_basis") or 0.0) for r in result), 2),
        "gain_loss": round(sum((r.get("gain_loss") or 0.0) for r in result), 2),
        "gain_loss_pct": None,
        "pending_buy_notional": pending_buy_notional,
        "free_cash_after_pending": free_cash_after_pending,
    }

    if summary["cost_basis"]:
        summary["gain_loss_pct"] = round(summary["gain_loss"] / summary["cost_basis"] * 100.0, 4)

    data = {
        "ok": True,
        "count": len(result),
        "positions": result,

        "summary": summary,

        "balances": {
            "asset_total": asset_total,
            "cash_available": cash_available,
            "settled_cash": settled_cash,
            "buying_power": buying_power,
            "total_account_value": total_account_value,
        },

        "asset_total": asset_total,
        "cash_available": cash_available,
        "settled_cash": settled_cash,
        "buying_power": buying_power,
        "total_account_value": total_account_value,
        "pending_buy_notional": pending_buy_notional,
        "free_cash_after_pending": free_cash_after_pending,

        "stale": False,
        "source": "live",
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }

    save_cache(data)
    return data


def main():
    try:
        noisy_stdout = io.StringIO()
        with contextlib.redirect_stdout(noisy_stdout):
            result = build_positions()

        print(json.dumps(result, indent=2))
        sys.exit(0)

    except Exception as e:
        cached = load_cache()
        if cached:
            cached["error"] = str(e)
            print(json.dumps(cached, indent=2))
            sys.exit(0)

        print(json.dumps({
            "ok": False,
            "error": str(e),
            "stale": False,
            "source": "none"
        }))
        sys.exit(1)


if __name__ == "__main__":
    main()
