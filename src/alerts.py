"""Alert formatting and delivery (Telegram Bot API, SMTP Email, or console fallback).

Reads credentials strictly from environment / git-ignored .env via python-dotenv.
Never logs secrets. Never places orders.
"""

from __future__ import annotations

import os
import smtplib
from email.message import EmailMessage
from typing import Any

import requests
from dotenv import load_dotenv

load_dotenv()


def format_paper_alert(record: dict[str, Any]) -> str:
    """Format an alert containing every required signal, Greek, cost, exit, and AI-check field."""
    ai = record.get("ai_check") or {}
    verdict = str(ai.get("verdict", "BLOCK")).upper()
    evidence = ai.get("evidence") or []
    ev_lines = "\n".join(f"  - {e}" for e in evidence[:5]) if evidence else f"  - {ai.get('reason', 'none')}"
    gap_pct = record.get("coindcx_vs_deribit_gap_pct")
    gap_str = f"{gap_pct:+.2f}%" if gap_pct is not None else "n/a (Deribit quote unavailable)"

    lines = [
        "[PAPER TRADE ONLY — NO STRATEGY HAS PASSED; DO NOT PLACE REAL ORDERS]",
        f"Strategy: {record['strategy_id']} | AI Gate: {verdict}",
        f"Contract: BTC {record['opt_type'].upper()} | Strike: ${record['strike']:,.0f} | Expiry: {record['expiry_date']} 08:00 UTC (1:30 pm IST)",
        f"Action: BUY TO OPEN 1 lot (0.01 BTC) — Max Limit Price: ${record['max_limit_price_usd']:,.2f}/BTC",
        f"Manual App Quote: bid ${record['bid_usd']:,.2f} / ask ${record['ask_usd']:,.2f} | Spread: {record['spread_pct']:.2f}%",
        f"Cost in INR (incl. fee+GST): ₹{record['total_cost_inr']:.2f} (fee ₹{record['entry_fee_inr']:.2f}) | Spot: ${record['spot_usd']:,.2f}",
        f"Greeks (per 0.01 BTC lot): delta {record['delta']:+.3f} | theta ₹{record['theta_inr_day']:.1f}/day | vega ₹{record['vega_inr_pt']:.1f}/pt | IV {record['iv_pct']:.1f}% | RV30 {record['rv30_pct']:.1f}%",
        f"Breakeven at expiry: ${record['be_gross_usd']:,.0f} (before fees) / ${record['be_net_usd']:,.0f} (after entry fee)",
        f"CoinDCX vs Deribit Mid Gap: {gap_str} | Deribit ref: {record.get('deribit_instrument', 'n/a')}",
        f"Exit Plan: {record['exit_date_utc']} | Exit price: {record['exit_price_rule']} | Reason: {record['exit_reason']}",
        f"Paper Bankroll Remaining After Entry: ₹{record['paper_equity_after_entry_inr']:.2f} (start ₹5,000; never average down or size up)",
        f"AI Event Check ({ai.get('model', 'n/a')}): {verdict} (confidence: {ai.get('confidence', 'n/a')})",
        ev_lines,
    ]
    return "\n".join(lines)


def send_telegram(message: str, token: str | None = None, chat_id: str | None = None, timeout: int = 15) -> tuple[bool, str]:
    tok = token if token is not None else os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    cid = chat_id if chat_id is not None else os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not tok or not cid:
        return False, "telegram_not_configured"
    url = f"https://api.telegram.org/bot{tok}/sendMessage"
    try:
        resp = requests.post(url, json={"chat_id": cid, "text": message}, timeout=timeout)
        if resp.status_code == 200 and resp.json().get("ok"):
            return True, "telegram_sent"
        return False, f"telegram_http_{resp.status_code}"
    except Exception as exc:  # noqa: BLE001
        return False, f"telegram_error_{type(exc).__name__}"


def send_email(subject: str, body: str, timeout: int = 15) -> tuple[bool, str]:
    host = os.getenv("SMTP_HOST", "").strip()
    port_s = os.getenv("SMTP_PORT", "587").strip()
    user = os.getenv("SMTP_USER", "").strip()
    password = os.getenv("SMTP_PASSWORD", "").strip()
    to_addr = os.getenv("ALERT_EMAIL_TO", "").strip()
    if not (host and user and password and to_addr):
        return False, "email_not_configured"
    try:
        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = user
        msg["To"] = to_addr
        msg.set_content(body)
        with smtplib.SMTP(host, int(port_s), timeout=timeout) as srv:
            srv.starttls()
            srv.login(user, password)
            srv.send_message(msg)
        return True, "email_sent"
    except Exception as exc:  # noqa: BLE001
        return False, f"email_error_{type(exc).__name__}"


def dispatch_alert(subject: str, message: str, channel: str = "auto") -> dict[str, Any]:
    """Send via configured channel ('telegram' | 'email' | 'both' | 'console' | 'auto')."""
    results: dict[str, str] = {}
    if channel in ("telegram", "both", "auto"):
        ok, status = send_telegram(message)
        results["telegram"] = status
        if channel == "auto" and ok:
            return {"delivered": True, "channels": results}
    if channel in ("email", "both", "auto"):
        ok, status = send_email(subject, message)
        results["email"] = status
        if channel == "auto" and ok:
            return {"delivered": True, "channels": results}
    if channel == "console" or not any(v.endswith("_sent") for v in results.values()):
        results["console"] = "printed"
        return {"delivered": channel == "console", "channels": results}
    return {"delivered": True, "channels": results}
