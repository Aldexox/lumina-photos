import base64
import hashlib
import hmac
import secrets
import smtplib
import time
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from email.message import EmailMessage

from fastapi import HTTPException

from .config import (
    OTP_TTL_SECONDS,
    SECRET_KEY,
    SMTP_FROM,
    SMTP_HOST,
    SMTP_PASS,
    SMTP_PORT,
    SMTP_USER,
    TWILIO_ACCOUNT_SID,
    TWILIO_AUTH_TOKEN,
    TWILIO_FROM_NUMBER,
)
from .db import db_cursor


def _hash_otp(identifier: str, purpose: str, code: str) -> str:
    msg = f"{identifier}:{purpose}:{code}".encode("utf-8")
    return hmac.new(SECRET_KEY.encode("utf-8"), msg, hashlib.sha256).hexdigest()


def _send_email_otp(email: str, code: str, purpose: str) -> bool:
    if not (SMTP_HOST and SMTP_USER and SMTP_PASS):
        return False
    msg = EmailMessage()
    msg["Subject"] = f"Your Lumina Photos verification code: {code}"
    msg["From"] = SMTP_FROM
    msg["To"] = email
    action = "verify your new account" if purpose == "register" else "sign in"
    msg.set_content(
        f"Your Lumina Photos one-time code to {action} is:\n\n"
        f"    {code}\n\n"
        f"This code expires in 5 minutes. Never share it with anyone."
    )
    with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=10) as server:
        server.starttls()
        server.login(SMTP_USER, SMTP_PASS)
        server.send_message(msg)
    return True


def _send_sms_otp(phone: str, code: str, purpose: str) -> bool:
    if not (TWILIO_ACCOUNT_SID and TWILIO_AUTH_TOKEN and TWILIO_FROM_NUMBER):
        return False
    url = f"https://api.twilio.com/2010-04-01/Accounts/{TWILIO_ACCOUNT_SID}/Messages.json"
    body = urllib.parse.urlencode(
        {
            "To": phone,
            "From": TWILIO_FROM_NUMBER,
            "Body": f"Lumina Photos OTP ({purpose}): {code}. Valid for 5 minutes.",
        }
    ).encode("utf-8")
    creds = base64.b64encode(f"{TWILIO_ACCOUNT_SID}:{TWILIO_AUTH_TOKEN}".encode("utf-8")).decode("ascii")
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Authorization": f"Basic {creds}",
            "Content-Type": "application/x-www-form-urlencoded",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        return 200 <= resp.status < 300


def issue_otp(kind: str, identifier: str, purpose: str) -> str:
    """Generate, store, and deliver a 6-digit OTP. Returns delivery channel ('email', 'sms', or 'console')."""
    now_ts = int(time.time())
    with db_cursor() as cur:
        cur.execute(
            "SELECT expires_at FROM otp_codes "
            "WHERE identifier = ? AND purpose = ? AND used = 0 "
            "ORDER BY expires_at DESC LIMIT 1",
            (identifier, purpose),
        )
        recent = cur.fetchone()
        if recent and (recent["expires_at"] - OTP_TTL_SECONDS) > (now_ts - 20):
            raise HTTPException(
                status_code=429,
                detail="Please wait 20 seconds before requesting another OTP.",
            )

    code = f"{secrets.randbelow(900000) + 100000}"
    code_hash = _hash_otp(identifier, purpose, code)
    expires_at = now_ts + OTP_TTL_SECONDS
    now_iso = datetime.now(timezone.utc).isoformat()

    with db_cursor() as cur:
        cur.execute(
            "UPDATE otp_codes SET used = 1 WHERE identifier = ? AND purpose = ? AND used = 0",
            (identifier, purpose),
        )
        cur.execute(
            """
            INSERT INTO otp_codes (id, identifier, purpose, code_hash, expires_at, attempts, used, created_at)
            VALUES (?, ?, ?, ?, ?, 0, 0, ?)
            """,
            (uuid.uuid4().hex, identifier, purpose, code_hash, expires_at, now_iso),
        )

    if kind == "email" and _send_email_otp(identifier, code, purpose):
        return "email"
    if kind == "phone" and _send_sms_otp(identifier, code, purpose):
        return "sms"

    # Dev/local fallback when SMTP or Twilio is not configured
    print(f"[LUMINA OTP] {purpose.upper()} code for {identifier}: {code}", flush=True)
    return "console"


def verify_otp(identifier: str, purpose: str, code: str) -> None:
    cleaned = code.strip()
    if not cleaned.isdigit() or len(cleaned) != 6:
        raise HTTPException(status_code=400, detail="Enter the 6-digit OTP code.")

    now_ts = int(time.time())
    with db_cursor() as cur:
        cur.execute(
            "SELECT id, code_hash, expires_at, attempts FROM otp_codes "
            "WHERE identifier = ? AND purpose = ? AND used = 0 "
            "ORDER BY expires_at DESC LIMIT 1",
            (identifier, purpose),
        )
        row = cur.fetchone()
        if not row:
            raise HTTPException(status_code=400, detail="No active OTP found. Please request a new code.")
        if row["expires_at"] < now_ts:
            cur.execute("UPDATE otp_codes SET used = 1 WHERE id = ?", (row["id"],))
            raise HTTPException(status_code=400, detail="OTP expired. Please request a new code.")
        if row["attempts"] >= 5:
            cur.execute("UPDATE otp_codes SET used = 1 WHERE id = ?", (row["id"],))
            raise HTTPException(status_code=429, detail="Too many wrong OTP attempts. Request a new code.")

        expected = _hash_otp(identifier, purpose, cleaned)
        if not hmac.compare_digest(expected, row["code_hash"]):
            cur.execute("UPDATE otp_codes SET attempts = attempts + 1 WHERE id = ?", (row["id"],))
            raise HTTPException(status_code=400, detail="Incorrect OTP code.")

        cur.execute("UPDATE otp_codes SET used = 1 WHERE id = ?", (row["id"],))
