#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os
import json
import argparse
import sys
from typing import Optional, Tuple

import schwabdev


def _norm_digits(s: str) -> str:
    return "".join(ch for ch in str(s) if ch.isdigit())


def _last4(s: str) -> str:
    d = _norm_digits(s)
    return d[-4:] if len(d) >= 4 else d

   
def _log(msg: str) -> None:
    pass   # disable logging completely

def _load_acct_map(path: str) -> dict:
    try:
        with open(path, "r", encoding="utf-8") as f:
            m = json.load(f)
        if isinstance(m, dict):
            return {str(k).upper(): str(v) for k, v in m.items()}
    except Exception:
        pass
    return {}


def _json_stdout(payload: dict) -> None:
    print(json.dumps(payload, separators=(",", ":")))


def select_account_hash(
    client,
    acct_arg: str = "",
    acct_file: str = r"C:\temp\acct.json",
    acct_hash_arg: str = "",
) -> Tuple[str, str]:
    linked = client.account_linked().json()
    if not isinstance(linked, list) or not linked:
        raise RuntimeError("No linked accounts returned by Schwab.")

    accounts = []
    for node in linked:
        accnum = str(node.get("accountNumber") or node.get("accountId") or "")
        hval = str(node.get("hashValue") or node.get("hash") or "")
        disp = str(node.get("displayName") or node.get("description") or accnum)
        accounts.append({"num": accnum, "hash": hval, "disp": disp})

    if acct_hash_arg:
        wanted_hash = acct_hash_arg.strip().upper()
        for a in accounts:
            if a["hash"].upper() == wanted_hash:
                return a["hash"], f"{a['num']} {a['disp']}".strip()
        raise RuntimeError(f"Account hash not found: {acct_hash_arg}")

    acct_arg = (acct_arg or os.getenv("ACCT") or os.getenv("ACCOUNT") or "").strip()

    if acct_arg:
        amap = _load_acct_map(acct_file)
        mapped = amap.get(acct_arg.upper())
        if mapped:
            acct_arg = mapped.strip()

    if not acct_arg:
        a0 = accounts[0]
        return a0["hash"], f"{a0['num']} {a0['disp']}".strip()

    wanted_digits = _norm_digits(acct_arg)
    wanted_last4 = _last4(wanted_digits)
    wanted_upper = acct_arg.upper()

    best = None
    best_score = -1

    for a in accounts:
        score = 0
        anum = _norm_digits(a["num"])

        if wanted_digits and anum == wanted_digits:
            score = 100
        elif wanted_digits and _last4(anum) == wanted_last4:
            score = 80
        elif wanted_upper and a["disp"].upper() == wanted_upper:
            score = 60

        if score > best_score:
            best = a
            best_score = score

    if not best:
        raise RuntimeError(f"Could not match account for: {acct_arg}")

    return best["hash"], f"{best['num']} {best['disp']}".strip()


def build_order(
    symbol: str,
    instruction: str = "BUY",
    qty: float = 1,
    order_type: str = "MARKET",
    price: Optional[float] = None,
    session: str = "NORMAL",
    duration: str = "DAY",
) -> dict:
    order_type = order_type.upper()
    if order_type == "LIMIT" and price is None:
        raise ValueError("LIMIT order requires --price")

    order = {
        "orderType": "LIMIT" if order_type == "LIMIT" else "MARKET",
        "session": session.upper(),
        "duration": duration.upper(),
        "orderStrategyType": "SINGLE",
        "orderLegCollection": [
            {
                "instruction": instruction.upper(),
                "quantity": float(qty),
                "instrument": {
                    "symbol": symbol.upper(),
                    "assetType": "EQUITY",
                },
            }
        ],
    }

    if order["orderType"] == "LIMIT":
        order["price"] = float(price)

    return order


def fetch_order_by_id(client, acct_hash: str, order_id: str) -> dict:
    try:
        resp = client.order_details(acct_hash, order_id)
    except Exception as e:
        return {
            "ok": False,
            "error": f"Schwab call failed: {e}",
            "order_id": order_id,
        }

    status = getattr(resp, "status_code", None)
    raw_text = getattr(resp, "text", "") or ""

    if status is not None and status >= 400:
        return {
            "ok": False,
            "error": "Schwab returned error status",
            "status": status,
            "body": raw_text[:500],
            "order_id": order_id,
        }

    if not raw_text or raw_text.strip() == "":
        return {
            "ok": False,
            "error": "Empty response from Schwab",
            "status": status,
            "order_id": order_id,
        }

    if raw_text.lstrip().startswith("<"):
        return {
            "ok": False,
            "error": "HTML response (not JSON)",
            "status": status,
            "body": raw_text[:500],
            "order_id": order_id,
        }

    try:
        data = resp.json()
    except Exception as e:
        return {
            "ok": False,
            "error": f"JSON decode failed: {e}",
            "status": status,
            "body": raw_text[:500],
            "order_id": order_id,
        }

    return {
        "ok": True,
        "method_used": "order_details",
        "http_status": status,
        "order_id": order_id,
        "data": data,
    }


def summarize_order(data: dict) -> dict:
    symbol = None
    side = None
    filled_qty = data.get("filledQuantity")
    remaining_qty = data.get("remainingQuantity")
    status = data.get("status")
    order_id = data.get("orderId")
    entered_time = data.get("enteredTime")
    close_time = data.get("closeTime")
    fill_price = None

    legs = data.get("orderLegCollection") or []
    if legs:
        leg0 = legs[0]
        side = leg0.get("instruction")
        instrument = leg0.get("instrument") or {}
        symbol = instrument.get("symbol")

    acts = data.get("orderActivityCollection") or []
    if acts:
        exec_legs = acts[0].get("executionLegs") or []
        if exec_legs:
            fill_price = exec_legs[0].get("price")

    return {
        "order_id": order_id,
        "symbol": symbol,
        "side": side,
        "status": status,
        "filled_qty": filled_qty,
        "remaining_qty": remaining_qty,
        "fill_price": fill_price,
        "entered_time": entered_time,
        "close_time": close_time,
    }

from datetime import datetime, timedelta

def list_orders(client, acct_hash: str) -> dict:
    try:
        # Use naive UTC datetimes so schwabdev formats them correctly
        now = datetime.utcnow()
        from_time = now - timedelta(days=30)

        resp = client.account_orders(acct_hash, 100, from_time, now)
    except Exception as e:
        return {
            "ok": False,
            "error": f"Schwab call failed: {e}",
        }

    status = getattr(resp, "status_code", None)
    raw_text = getattr(resp, "text", "") or ""

    if status is not None and status >= 400:
        return {
            "ok": False,
            "error": "Schwab returned error status",
            "status": status,
            "body": raw_text[:500],
        }

    try:
        data = resp.json()
    except Exception as e:
        return {
            "ok": False,
            "error": f"JSON decode failed: {e}",
            "status": status,
            "body": raw_text[:500],
        }

    if not isinstance(data, list):
        return {
            "ok": False,
            "error": "Unexpected orders payload shape",
            "status": status,
            "body": str(data)[:500],
        }

    orders = []

    for o in data:
        if not isinstance(o, dict):
            continue

        legs = o.get("orderLegCollection") or []
        leg0 = legs[0] if legs else {}
        instr = str(leg0.get("instruction") or "")
        instrument = leg0.get("instrument") or {}

        quantity = leg0.get("quantity")
        if quantity is None:
            quantity = o.get("quantity")

        orders.append({
            "order_id": o.get("orderId"),
            "symbol": instrument.get("symbol"),
            "side": instr,
            "status": o.get("status"),
            "quantity": quantity,
            "filled_quantity": o.get("filledQuantity"),
            "remaining_quantity": o.get("remainingQuantity"),
            "order_type": o.get("orderType"),
            "price": o.get("price"),
            "session": o.get("session"),
            "duration": o.get("duration"),
            "entered_time": o.get("enteredTime"),
            "close_time": o.get("closeTime"),
        })

    return {
        "ok": True,
        "http_status": status,
        "orders": orders,
    }
    
def parse_order_id_from_response(resp) -> Optional[str]:
    try:
        headers = getattr(resp, "headers", None)
        if not headers:
            return None
        location = headers.get("location") or headers.get("Location")
        if not location:
            return None
        return str(location).rstrip("/").split("/")[-1]
    except Exception:
        return None





def parse_args():
    ap = argparse.ArgumentParser(
        description="Place a simple equity order on a specific Schwab account."
    )

    ap.add_argument("symbol", nargs="?", help="Ticker symbol (not required for --get-order / --get-orders)")
    ap.add_argument("--qty", type=float, default=1, help="Quantity (shares)")
    ap.add_argument("--side", default="BUY", choices=["BUY", "SELL"], help="Order side")
    ap.add_argument("--type", default="MARKET", choices=["MARKET", "LIMIT"], help="Order type")
    ap.add_argument("--price", type=float, help="Limit price (if --type LIMIT)")
    ap.add_argument("--session", default="NORMAL", choices=["NORMAL", "SEAMLESS"], help="Trading session")
    ap.add_argument("--duration", default="DAY", choices=["DAY", "GOOD_TILL_CANCEL"], help="Order duration")

    ap.add_argument("--acct", help="Account nickname / number / last4 / display name")
    ap.add_argument("--acct-file", default=r"C:\temp\acct.json", help="Account nickname map JSON")
    ap.add_argument("--acct-hash", help="Account hash (overrides --acct)")

    ap.add_argument("--tokens-file", default=r"C:\temp\tokens.txt")
    ap.add_argument("--callback-url", default="https://127.0.0.1")

    ap.add_argument("--get-order", action="store_true", help="Fetch order by ID instead of placing order")
    ap.add_argument("--order-id", help="Order ID to fetch")
    ap.add_argument("--get-orders", action="store_true", help="List broker orders")
    ap.add_argument("--skip-lookup", action="store_true", help="After place, do not fetch order details")

    return ap.parse_args()


def main():
    a = parse_args()

    app_key = os.getenv("app_key")
    app_secret = os.getenv("app_secret")
    if not app_key or not app_secret:
        raise RuntimeError("Set env vars app_key and app_secret.")

    client = schwabdev.Client(app_key, app_secret, a.callback_url, a.tokens_file)

    _log("[INFO] Initializing Schwab client / refreshing tokens if needed")
    client.update_tokens_auto()

    acct_hash, acct_label = select_account_hash(
        client,
        acct_arg=a.acct or "",
        acct_file=a.acct_file,
        acct_hash_arg=a.acct_hash,
    )
    _log(f"[ACCT] Using: {acct_label}")

    if a.get_orders:
        result = list_orders(client, acct_hash)
        if result.get("ok"):
            _json_stdout({
                "ok": True,
                "mode": "orders",
                "acct": acct_label,
                "result": result,
                "orders": result.get("orders", []),
            })
        else:
            _json_stdout({
                "ok": False,
                "mode": "orders",
                "acct": acct_label,
                **result,
            })
        return

    if a.get_order:
        if not a.order_id:
            raise RuntimeError("--get-order requires --order-id")

        result = fetch_order_by_id(client, acct_hash, a.order_id)

        if not result.get("ok"):
            _json_stdout(result)
            return

        summary = summarize_order(result["data"])

        _json_stdout({
            "ok": True,
            "mode": "lookup",
            "order_id": a.order_id,
            "acct": acct_label,
            "result": result,
            "summary": summary,
        })
        return

    if not a.symbol:
        raise RuntimeError("symbol is required unless --get-order or --get-orders is used")

    order = build_order(
        symbol=a.symbol,
        instruction=a.side,
        qty=a.qty,
        order_type=a.type,
        price=a.price,
        session=a.session,
        duration=a.duration,
    )

    _log(
        f"[ORDER] submitting symbol={a.symbol.upper()} side={a.side.upper()} "
        f"qty={float(a.qty)} type={a.type.upper()} acct={acct_label}"
    )

    resp = client.order_place(acct_hash, order)

    status = getattr(resp, "status_code", None)
    raw_text = getattr(resp, "text", "") or ""
    order_id = parse_order_id_from_response(resp)

    _log(f"[ORDER] HTTP status: {status}")
    if order_id:
        _log(f"[ORDER] id: {order_id}")

    ok_http = status is not None and 200 <= status < 300

    if not ok_http:
        _json_stdout({
            "ok": False,
            "mode": "place",
            "acct": acct_label,
            "symbol": a.symbol.upper(),
            "side": a.side.upper(),
            "qty": float(a.qty),
            "http_status": status,
            "order_id": order_id,
            "error": "order_place failed",
            "body": raw_text[:500],
        })
        return

    payload = {
        "ok": True,
        "mode": "place",
        "acct": acct_label,
        "symbol": a.symbol.upper(),
        "side": a.side.upper(),
        "qty": float(a.qty),
        "order_type": a.type.upper(),
        "http_status": status,
        "order_id": order_id,
    }

    if a.type.upper() == "LIMIT":
        payload["price"] = float(a.price)

    if order_id and not a.skip_lookup:
        details = fetch_order_by_id(client, acct_hash, order_id)
        payload["lookup"] = details
        if details.get("ok") and isinstance(details.get("data"), dict):
            payload["summary"] = summarize_order(details["data"])

    _json_stdout(payload)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        _json_stdout({
            "ok": False,
            "error": str(e),
        })
        raise SystemExit(1)