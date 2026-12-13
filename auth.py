"""Authentication, PostgreSQL user operations, and Amazon SES / Apps Script / Gmail SMTP OTP helpers."""

from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
import json
import os
import re
import secrets
import smtplib
from typing import Callable, Optional, Tuple
from urllib import error as urllib_error
from urllib import request as urllib_request

import boto3
from botocore.exceptions import BotoCoreError, ClientError
from dotenv import load_dotenv
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
import psycopg
from werkzeug.security import check_password_hash, generate_password_hash

import db

load_dotenv()

OTP_EXPIRY_MINUTES = 10
EMAIL_TOKEN_MAX_AGE_SECONDS = OTP_EXPIRY_MINUTES * 60
PASSWORD_RESET_EXPIRY_MINUTES = 15
PASSWORD_RESET_MAX_AGE_SECONDS = PASSWORD_RESET_EXPIRY_MINUTES * 60
EMAIL_VERIFY_SALT = "silexa-email-verify"
PASSWORD_RESET_SALT = "silexa-password-reset"
EMAIL_REGEX = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _get_serializer() -> URLSafeTimedSerializer:
    secret_key = os.getenv("FLASK_SECRET_KEY", "silexa-local-dev-secret-key")
    return URLSafeTimedSerializer(secret_key)


def generate_timed_token(payload: dict, salt: str) -> str:
    """Create a cryptographically signed, timestamped URL-safe token via itsdangerous."""
    return _get_serializer().dumps(payload, salt=salt)


def verify_timed_token(
    token: str, salt: str, max_age: int
) -> Tuple[Optional[dict], Optional[str]]:
    """Verify an itsdangerous token's signature and expiration age."""
    try:
        data = _get_serializer().loads(token, salt=salt, max_age=max_age)
        return data, None
    except SignatureExpired:
        return None, "This verification link has expired. Please request a new one."
    except BadSignature:
        return None, "Invalid or tampered verification link."


def init_db() -> None:
    """Initialize PostgreSQL tables (users and gestures)."""
    db.init_db()


def generate_otp() -> str:
    """Return a cryptographically random 6-digit OTP string."""
    return f"{secrets.randbelow(1_000_000):06d}"


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _ensure_utc(dt_value) -> datetime:
    if isinstance(dt_value, str):
        parsed = datetime.fromisoformat(dt_value)
    else:
        parsed = dt_value
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed


FREE_WEBMAIL_DOMAINS = {
    "gmail.com",
    "googlemail.com",
    "yahoo.com",
    "outlook.com",
    "hotmail.com",
    "live.com",
}


def _build_otp_bodies(
    full_name: str,
    otp_code: str,
    verification_url: Optional[str] = None,
) -> Tuple[str, str, str]:
    """Return (subject, text_body, html_body) for the OTP + optional signed link email."""
    subject = "SILEXA - Your Email Verification Code"
    link_text = (
        f"\nOr click this link to verify immediately:\n{verification_url}\n"
        if verification_url
        else ""
    )
    link_html = (
        f"""
          <p style="text-align: center; margin: 22px 0;">
            <a href="{verification_url}"
               style="background: #667eea; color: #ffffff; text-decoration: none; padding: 12px 24px; border-radius: 50px; font-weight: 600; display: inline-block;">
              Verify Email in One Click
            </a>
          </p>
        """
        if verification_url
        else ""
    )
    text_body = (
        f"Hi {full_name},\n\n"
        f"Your SILEXA verification code is: {otp_code}\n"
        f"{link_text}\n"
        f"This code/link expires in {OTP_EXPIRY_MINUTES} minutes.\n"
        "If you did not request this, you can safely ignore this email.\n"
    )
    html_body = f"""
    <html>
      <body style="font-family: 'Segoe UI', Arial, sans-serif; color: #333; line-height: 1.6;">
        <div style="max-width: 520px; margin: 0 auto; padding: 24px; border: 1px solid #e5e7eb; border-radius: 12px;">
          <h2 style="color: #667eea; margin-top: 0;">SILEXA Account Verification</h2>
          <p>Hi <strong>{full_name}</strong>,</p>
          <p>Use the 6-digit verification code below to verify your SILEXA account:</p>
          <div style="font-size: 32px; font-weight: bold; letter-spacing: 6px; color: #4c51bf; background: #f5f7ff; padding: 14px 20px; text-align: center; border-radius: 8px; margin: 20px 0;">
            {otp_code}
          </div>
          {link_html}
          <p style="font-size: 14px; color: #666;">This code/link expires in {OTP_EXPIRY_MINUTES} minutes.</p>
          <p style="font-size: 12px; color: #999;">If you did not register on SILEXA, please ignore this message.</p>
        </div>
      </body>
    </html>
    """
    return subject, text_body, html_body


def _build_password_reset_bodies(full_name: str, reset_url: str) -> Tuple[str, str, str]:
    """Return (subject, text_body, html_body) for the signed password reset email."""
    subject = "SILEXA - Reset Your Password"
    text_body = (
        f"Hi {full_name},\n\n"
        f"We received a request to reset your SILEXA password.\n"
        f"Click the link below to set a new password (expires in {PASSWORD_RESET_EXPIRY_MINUTES} minutes):\n\n"
        f"{reset_url}\n\n"
        "If you did not request a password reset, you can safely ignore this email.\n"
    )
    html_body = f"""
    <html>
      <body style="font-family: 'Segoe UI', Arial, sans-serif; color: #333; line-height: 1.6;">
        <div style="max-width: 520px; margin: 0 auto; padding: 24px; border: 1px solid #e5e7eb; border-radius: 12px;">
          <h2 style="color: #667eea; margin-top: 0;">Reset Your SILEXA Password</h2>
          <p>Hi <strong>{full_name}</strong>,</p>
          <p>Click the button below to choose a new password for your SILEXA account:</p>
          <p style="text-align: center; margin: 24px 0;">
            <a href="{reset_url}"
               style="background: #667eea; color: #ffffff; text-decoration: none; padding: 12px 26px; border-radius: 50px; font-weight: 600; display: inline-block;">
              Reset Password
            </a>
          </p>
          <p style="font-size: 14px; color: #666;">This link expires in {PASSWORD_RESET_EXPIRY_MINUTES} minutes.</p>
          <p style="font-size: 12px; color: #999;">If you did not request this reset, please ignore this email.</p>
        </div>
      </body>
    </html>
    """
    return subject, text_body, html_body


def _send_via_ses(
    recipient_email: str, subject: str, text_body: str, html_body: str
) -> Tuple[bool, str]:
    """Send an email using Amazon SES (boto3)."""
    aws_access_key_id = os.getenv("AWS_ACCESS_KEY_ID", "").strip()
    aws_secret_access_key = os.getenv("AWS_SECRET_ACCESS_KEY", "").strip()
    aws_region = os.getenv("AWS_REGION", "").strip()
    sender_email = os.getenv("SES_SENDER_EMAIL", "").strip()
    aws_session_token = os.getenv("AWS_SESSION_TOKEN", "").strip() or None

    missing = [
        name
        for name, val in [
            ("AWS_ACCESS_KEY_ID", aws_access_key_id),
            ("AWS_SECRET_ACCESS_KEY", aws_secret_access_key),
            ("AWS_REGION", aws_region),
            ("SES_SENDER_EMAIL", sender_email),
        ]
        if not val
    ]
    if missing:
        return (
            False,
            "Amazon SES is not configured. Missing environment variable(s): "
            + ", ".join(missing),
        )
    if aws_region.lower() == "global":
        return (
            False,
            "AWS_REGION cannot be 'global'. IAM is global, but Amazon SES is regional—set AWS_REGION in .env to the region where your SES sender email is verified (e.g., us-east-1, ap-south-1, eu-west-1).",
        )

    try:
        client = boto3.client(
            "ses",
            region_name=aws_region,
            aws_access_key_id=aws_access_key_id,
            aws_secret_access_key=aws_secret_access_key,
            aws_session_token=aws_session_token,
        )
        client.send_email(
            Source=sender_email,
            Destination={"ToAddresses": [recipient_email]},
            Message={
                "Subject": {"Data": subject, "Charset": "UTF-8"},
                "Body": {
                    "Text": {"Data": text_body, "Charset": "UTF-8"},
                    "Html": {"Data": html_body, "Charset": "UTF-8"},
                },
            },
        )
        return True, "Email sent via Amazon SES."
    except ClientError as exc:
        err_msg = exc.response.get("Error", {}).get("Message", str(exc))
        return False, f"Amazon SES error: {err_msg}"
    except BotoCoreError as exc:
        return False, f"Amazon SES connection error: {exc}"


def _send_via_gmail_smtp(
    recipient_email: str, subject: str, text_body: str, html_body: str
) -> Tuple[bool, str]:
    """Send an email using Gmail SMTP (smtp.gmail.com:587) with an App Password."""
    smtp_email = (os.getenv("SMTP_EMAIL") or os.getenv("SES_SENDER_EMAIL") or "").strip()
    smtp_password = os.getenv("SMTP_APP_PASSWORD", "").replace(" ", "").strip()

    if not smtp_email or not smtp_password:
        return (
            False,
            "Gmail SMTP is not configured. Set SMTP_EMAIL and SMTP_APP_PASSWORD in .env.",
        )

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = smtp_email
    msg["To"] = recipient_email
    msg.set_content(text_body)
    msg.add_alternative(html_body, subtype="html")

    try:
        with smtplib.SMTP("smtp.gmail.com", 587, timeout=15) as server:
            server.ehlo()
            server.starttls()
            server.ehlo()
            server.login(smtp_email, smtp_password)
            server.send_message(msg)
        return True, "Email sent via Gmail SMTP."
    except smtplib.SMTPAuthenticationError:
        return (
            False,
            "Gmail SMTP authentication failed. Make sure SMTP_APP_PASSWORD in .env is a 16-character Google App Password (not your regular Gmail password).",
        )
    except (smtplib.SMTPException, OSError) as exc:
        return False, f"Gmail SMTP error: {exc}"


def _send_via_apps_script(
    recipient_email: str, subject: str, text_body: str, html_body: str
) -> Tuple[bool, str]:
    """Send an email over HTTPS (port 443) via a deployed Google Apps Script Web App."""
    webhook_url = os.getenv("APPS_SCRIPT_WEBHOOK_URL", "").strip()
    webhook_secret = os.getenv("APPS_SCRIPT_SECRET", "").strip()

    if not webhook_url:
        return (
            False,
            "Google Apps Script is not configured. Set APPS_SCRIPT_WEBHOOK_URL in .env.",
        )

    payload = json.dumps(
        {
            "secret": webhook_secret,
            "to": recipient_email,
            "subject": subject,
            "textBody": text_body,
            "htmlBody": html_body,
        }
    ).encode("utf-8")

    req = urllib_request.Request(
        webhook_url,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    try:
        with urllib_request.urlopen(req, timeout=15) as resp:
            raw_body = resp.read().decode("utf-8", errors="replace").strip()
    except urllib_error.HTTPError as exc:
        return False, f"Apps Script HTTP error {exc.code}: {exc.reason}"
    except (urllib_error.URLError, OSError) as exc:
        return False, f"Apps Script connection error: {exc}"

    if raw_body.startswith("<") or "accounts.google.com" in raw_body:
        return (
            False,
            "Apps Script returned an HTML sign-in page. Redeploy the Web App with 'Execute as: Me' and 'Who has access: Anyone'.",
        )

    try:
        data = json.loads(raw_body)
    except json.JSONDecodeError:
        return False, f"Unexpected response from Apps Script: {raw_body[:120]}"

    if data.get("ok"):
        return True, "Email sent via Gmail (Google Apps Script HTTPS)."
    return False, f"Apps Script error: {data.get('error', 'Unknown error')}"


def _is_free_webmail_sender(sender_email: str) -> bool:
    _, _, domain = sender_email.strip().lower().partition("@")
    return domain in FREE_WEBMAIL_DOMAINS


def _dispatch_email(
    recipient_email: str, subject: str, text_body: str, html_body: str
) -> Tuple[bool, str]:
    """Dispatch an email via Amazon SES, Google Apps Script HTTPS, or Gmail SMTP."""
    provider = os.getenv("EMAIL_PROVIDER", "auto").strip().lower() or "auto"
    apps_script_configured = bool(os.getenv("APPS_SCRIPT_WEBHOOK_URL", "").strip())
    smtp_configured = bool(
        (os.getenv("SMTP_EMAIL") or os.getenv("SES_SENDER_EMAIL") or "").strip()
        and os.getenv("SMTP_APP_PASSWORD", "").strip()
    )
    ses_sender = os.getenv("SES_SENDER_EMAIL", "").strip()

    if provider in ("apps_script", "apps-script", "gas"):
        return _send_via_apps_script(recipient_email, subject, text_body, html_body)

    if provider in ("smtp", "gmail"):
        return _send_via_gmail_smtp(recipient_email, subject, text_body, html_body)

    if provider == "ses":
        return _send_via_ses(recipient_email, subject, text_body, html_body)

    if not ses_sender or _is_free_webmail_sender(ses_sender):
        if apps_script_configured:
            return _send_via_apps_script(recipient_email, subject, text_body, html_body)
        if smtp_configured:
            return _send_via_gmail_smtp(recipient_email, subject, text_body, html_body)

    ses_ok, ses_msg = _send_via_ses(recipient_email, subject, text_body, html_body)
    if ses_ok:
        return True, ses_msg

    if apps_script_configured and os.getenv("AWS_REGION", "").strip().lower() != "global":
        gas_ok, gas_msg = _send_via_apps_script(recipient_email, subject, text_body, html_body)
        if gas_ok:
            return True, gas_msg
        return False, f"{ses_msg} | Fallback failed: {gas_msg}"

    if smtp_configured and os.getenv("AWS_REGION", "").strip().lower() != "global":
        smtp_ok, smtp_msg = _send_via_gmail_smtp(recipient_email, subject, text_body, html_body)
        if smtp_ok:
            return True, smtp_msg
        return False, f"{ses_msg} | Fallback failed: {smtp_msg}"

    return False, ses_msg


def send_otp_email(
    recipient_email: str,
    full_name: str,
    otp_code: str,
    verification_url: Optional[str] = None,
) -> Tuple[bool, str]:
    """Send a 6-digit OTP and optional signed verification link."""
    subject, text_body, html_body = _build_otp_bodies(
        full_name, otp_code, verification_url=verification_url
    )
    return _dispatch_email(recipient_email, subject, text_body, html_body)


def register_user(
    full_name: str,
    email: str,
    password: str,
    verification_url_builder: Optional[Callable[[str], str]] = None,
) -> Tuple[bool, str]:
    """Create or update an unverified user in PostgreSQL and send an OTP + signed verification link."""
    clean_name = full_name.strip()
    clean_email = email.strip().lower()

    if not clean_name:
        return False, "Full name is required."
    if not EMAIL_REGEX.match(clean_email):
        return False, "Please enter a valid email address."
    if len(password) < 6:
        return False, "Password must be at least 6 characters long."

    otp_code = generate_otp()
    otp_hash = generate_password_hash(otp_code)
    password_hash = generate_password_hash(password)
    expires_at = _utc_now() + timedelta(minutes=OTP_EXPIRY_MINUTES)
    verify_token = generate_timed_token(
        {"email": clean_email, "purpose": "verify"}, EMAIL_VERIFY_SALT
    )
    verification_url = (
        verification_url_builder(verify_token) if verification_url_builder else None
    )

    try:
        db.init_db()
        with db.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id, is_verified FROM users WHERE email = %s;",
                    (clean_email,),
                )
                existing = cur.fetchone()

                if existing and existing["is_verified"]:
                    return False, "An account with this email already exists. Please log in."

                sent, msg = send_otp_email(
                    clean_email,
                    clean_name,
                    otp_code,
                    verification_url=verification_url,
                )
                if not sent:
                    return False, msg

                if existing:
                    cur.execute(
                        """
                        UPDATE users
                        SET full_name = %s, password_hash = %s, otp_hash = %s, otp_expires_at = %s
                        WHERE id = %s;
                        """,
                        (clean_name, password_hash, otp_hash, expires_at, existing["id"]),
                    )
                else:
                    cur.execute(
                        """
                        INSERT INTO users (full_name, email, password_hash, is_verified, otp_hash, otp_expires_at)
                        VALUES (%s, %s, %s, FALSE, %s, %s);
                        """,
                        (clean_name, clean_email, password_hash, otp_hash, expires_at),
                    )
            conn.commit()
    except psycopg.Error as exc:
        return (
            False,
            f"PostgreSQL connection error: {exc}. Configure DATABASE_URL in .env and run setup_postgres.py.",
        )

    return True, f"A 6-digit verification code and one-click link have been sent to {clean_email}."


def verify_user_otp(email: str, otp_code: str) -> Tuple[bool, str]:
    """Verify the 6-digit OTP for a registered user in PostgreSQL."""
    clean_email = email.strip().lower()
    clean_otp = otp_code.strip()

    if not clean_email or not clean_otp:
        return False, "Email and 6-digit OTP code are required."

    try:
        db.init_db()
        with db.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM users WHERE email = %s;", (clean_email,))
                user = cur.fetchone()

                if not user:
                    return False, "No account found for that email address."
                if user["is_verified"]:
                    return True, "Account is already verified. You can log in."
                if not user["otp_hash"] or not user["otp_expires_at"]:
                    return False, "No active verification code. Please request a new OTP."

                expires_at = _ensure_utc(user["otp_expires_at"])
                if _utc_now() > expires_at:
                    return False, "Verification code has expired. Please request a new OTP."

                if not check_password_hash(user["otp_hash"], clean_otp):
                    return False, "Invalid verification code. Please check your email and try again."

                cur.execute(
                    """
                    UPDATE users
                    SET is_verified = TRUE, otp_hash = NULL, otp_expires_at = NULL
                    WHERE id = %s;
                    """,
                    (user["id"],),
                )
            conn.commit()
    except psycopg.Error as exc:
        return (
            False,
            f"PostgreSQL connection error: {exc}. Configure DATABASE_URL in .env and run setup_postgres.py.",
        )

    return True, "Email verified! You can now log in."


def verify_user_token(token: str) -> Tuple[bool, str]:
    """Verify an account using a signed itsdangerous email verification token."""
    data, err = verify_timed_token(
        token, salt=EMAIL_VERIFY_SALT, max_age=EMAIL_TOKEN_MAX_AGE_SECONDS
    )
    if err or not data or data.get("purpose") != "verify":
        return False, err or "Invalid or tampered verification link."

    clean_email = str(data.get("email", "")).strip().lower()
    if not clean_email:
        return False, "Invalid verification token payload."

    try:
        db.init_db()
        with db.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT id, is_verified FROM users WHERE email = %s;", (clean_email,))
                user = cur.fetchone()

                if not user:
                    return False, "No account found for that verification link."
                if user["is_verified"]:
                    return True, "Account is already verified. You can log in."

                cur.execute(
                    """
                    UPDATE users
                    SET is_verified = TRUE, otp_hash = NULL, otp_expires_at = NULL
                    WHERE id = %s;
                    """,
                    (user["id"],),
                )
            conn.commit()
    except psycopg.Error as exc:
        return (
            False,
            f"PostgreSQL connection error: {exc}. Configure DATABASE_URL in .env and run setup_postgres.py.",
        )

    return True, "Email verified via signed link! You can now log in."


def resend_user_otp(
    email: str,
    verification_url_builder: Optional[Callable[[str], str]] = None,
) -> Tuple[bool, str]:
    """Generate and send a fresh OTP + signed verification link for an unverified user."""
    clean_email = email.strip().lower()
    if not clean_email:
        return False, "Email address is required."

    try:
        db.init_db()
        with db.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id, full_name, is_verified FROM users WHERE email = %s;",
                    (clean_email,),
                )
                user = cur.fetchone()

                if not user:
                    return False, "No account found for that email address."
                if user["is_verified"]:
                    return False, "This account is already verified. Please log in."

                otp_code = generate_otp()
                otp_hash = generate_password_hash(otp_code)
                expires_at = _utc_now() + timedelta(minutes=OTP_EXPIRY_MINUTES)
                verify_token = generate_timed_token(
                    {"email": clean_email, "purpose": "verify"}, EMAIL_VERIFY_SALT
                )
                verification_url = (
                    verification_url_builder(verify_token) if verification_url_builder else None
                )

                sent, msg = send_otp_email(
                    clean_email,
                    user["full_name"],
                    otp_code,
                    verification_url=verification_url,
                )
                if not sent:
                    return False, msg

                cur.execute(
                    "UPDATE users SET otp_hash = %s, otp_expires_at = %s WHERE id = %s;",
                    (otp_hash, expires_at, user["id"]),
                )
            conn.commit()
    except psycopg.Error as exc:
        return (
            False,
            f"PostgreSQL connection error: {exc}. Configure DATABASE_URL in .env and run setup_postgres.py.",
        )

    return True, f"A new 6-digit verification code and link have been sent to {clean_email}."


def request_password_reset(
    email: str,
    reset_url_builder: Callable[[str], str],
) -> Tuple[bool, str]:
    """Send a signed itsdangerous password-reset link if the verified account exists."""
    clean_email = email.strip().lower()
    if not EMAIL_REGEX.match(clean_email):
        return False, "Please enter a valid email address."

    try:
        db.init_db()
        with db.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id, full_name, email, password_hash, is_verified FROM users WHERE email = %s;",
                    (clean_email,),
                )
                user = cur.fetchone()
    except psycopg.Error as exc:
        return (
            False,
            f"PostgreSQL connection error: {exc}. Configure DATABASE_URL in .env and run setup_postgres.py.",
        )

    if not user:
        return (
            True,
            "If an account exists for that email, a password reset link has been sent.",
        )

    if not user["is_verified"]:
        return False, "Please verify your email address before resetting your password."

    token = generate_timed_token(
        {
            "email": user["email"],
            "pw": user["password_hash"][-16:],
            "purpose": "reset",
        },
        PASSWORD_RESET_SALT,
    )
    reset_url = reset_url_builder(token)
    subject, text_body, html_body = _build_password_reset_bodies(
        user["full_name"], reset_url
    )
    sent, msg = _dispatch_email(user["email"], subject, text_body, html_body)
    if not sent:
        return False, msg

    return True, f"A password reset link has been sent to {clean_email}."


def validate_password_reset_token(token: str) -> Tuple[bool, Optional[dict], str]:
    """Validate an itsdangerous password-reset token and ensure it has not been used."""
    data, err = verify_timed_token(
        token, salt=PASSWORD_RESET_SALT, max_age=PASSWORD_RESET_MAX_AGE_SECONDS
    )
    if err or not data or data.get("purpose") != "reset":
        return False, None, err or "Invalid or tampered password reset link."

    clean_email = str(data.get("email", "")).strip().lower()
    pw_fingerprint = data.get("pw", "")
    if not clean_email or not pw_fingerprint:
        return False, None, "Invalid password reset token."

    try:
        db.init_db()
        with db.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id, email, password_hash, is_verified FROM users WHERE email = %s;",
                    (clean_email,),
                )
                user = cur.fetchone()
    except psycopg.Error as exc:
        return (
            False,
            None,
            f"PostgreSQL connection error: {exc}. Configure DATABASE_URL in .env and run setup_postgres.py.",
        )

    if not user or not user["is_verified"] or user["password_hash"][-16:] != pw_fingerprint:
        return (
            False,
            None,
            "This password reset link is invalid or has already been used.",
        )

    return True, {"id": user["id"], "email": user["email"]}, "OK"


def reset_password_with_token(token: str, new_password: str) -> Tuple[bool, str]:
    """Reset the user's password after validating the signed itsdangerous token."""
    if len(new_password) < 6:
        return False, "Password must be at least 6 characters long."

    ok, user, err_msg = validate_password_reset_token(token)
    if not ok or not user:
        return False, err_msg

    new_hash = generate_password_hash(new_password)
    try:
        with db.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE users SET password_hash = %s WHERE id = %s;",
                    (new_hash, user["id"]),
                )
            conn.commit()
    except psycopg.Error as exc:
        return (
            False,
            f"PostgreSQL connection error: {exc}. Configure DATABASE_URL in .env and run setup_postgres.py.",
        )

    return True, "Your password has been reset. You can now log in."


def authenticate_user(
    email: str,
    password: str,
) -> Tuple[str, Optional[dict], Optional[str]]:
    """Authenticate email & password against PostgreSQL. Returns (status, user_dict, message)."""
    clean_email = email.strip().lower()
    if not clean_email or not password:
        return "invalid", None, "Email and password are required."

    try:
        db.init_db()
        with db.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM users WHERE email = %s;", (clean_email,))
                user = cur.fetchone()
    except psycopg.Error as exc:
        return (
            "invalid",
            None,
            f"PostgreSQL connection error: {exc}. Configure DATABASE_URL in .env and run setup_postgres.py.",
        )

    if not user or not check_password_hash(user["password_hash"], password):
        return "invalid", None, "Invalid email or password."

    user_dict = {
        "id": user["id"],
        "full_name": user["full_name"],
        "email": user["email"],
        "is_verified": bool(user["is_verified"]),
    }

    if not user["is_verified"]:
        return (
            "unverified",
            user_dict,
            "Your email is not verified yet. Please enter the OTP sent via Amazon SES.",
        )

    return "ok", user_dict, None
