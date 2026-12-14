"""Tests for PostgreSQL-backed auth, Amazon SES OTP verification, gesture storage, and route protection."""

from contextlib import contextmanager
import json
import os
import re
import smtplib
import unittest
from unittest.mock import MagicMock, patch

from botocore.exceptions import ClientError

import app as silexa_app
import auth
import db
import monitoring


class FakePostgreSQLStore:
    """In-memory mock of PostgreSQL users and gestures tables for unit tests."""

    def __init__(self):
        self.users = {}
        self.next_user_id = 1
        self.gestures = []
        self.next_gesture_id = 1

    @contextmanager
    def connection(self, database_override=None, autocommit=False):
        store = self

        class FakeCursor:
            def __init__(self):
                self._one = None
                self._all = []

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def execute(self, query, params=None):
                q = " ".join(query.strip().split())
                params = params or ()
                if q.startswith("CREATE TABLE") or q.startswith("CREATE INDEX"):
                    return
                if q.startswith("SELECT 1"):
                    self._one = {"?column?": 1}
                elif q.startswith("SELECT id, is_verified FROM users WHERE email ="):
                    user = store.users.get(params[0])
                    self._one = (
                        {"id": user["id"], "is_verified": user["is_verified"]}
                        if user
                        else None
                    )
                elif (
                    q.startswith("SELECT * FROM users WHERE email =")
                    or q.startswith("SELECT id, full_name, email, password_hash, is_verified FROM users WHERE email =")
                    or q.startswith("SELECT id, email, password_hash, is_verified FROM users WHERE email =")
                ):
                    self._one = store.users.get(params[0])
                elif q.startswith("SELECT id, full_name, is_verified FROM users WHERE email ="):
                    user = store.users.get(params[0])
                    self._one = (
                        {
                            "id": user["id"],
                            "full_name": user["full_name"],
                            "is_verified": user["is_verified"],
                        }
                        if user
                        else None
                    )
                elif q.startswith("INSERT INTO users"):
                    full_name, email, password_hash, otp_hash, otp_expires_at = params
                    store.users[email] = {
                        "id": store.next_user_id,
                        "full_name": full_name,
                        "email": email,
                        "password_hash": password_hash,
                        "is_verified": False,
                        "otp_hash": otp_hash,
                        "otp_expires_at": otp_expires_at,
                    }
                    store.next_user_id += 1
                elif q.startswith("UPDATE users SET full_name ="):
                    full_name, password_hash, otp_hash, otp_expires_at, uid = params
                    for u in store.users.values():
                        if u["id"] == uid:
                            u["full_name"] = full_name
                            u["password_hash"] = password_hash
                            u["otp_hash"] = otp_hash
                            u["otp_expires_at"] = otp_expires_at
                elif q.startswith("UPDATE users SET is_verified = TRUE"):
                    uid = params[0]
                    for u in store.users.values():
                        if u["id"] == uid:
                            u["is_verified"] = True
                            u["otp_hash"] = None
                            u["otp_expires_at"] = None
                elif q.startswith("UPDATE users SET otp_hash ="):
                    otp_hash, otp_expires_at, uid = params
                    for u in store.users.values():
                        if u["id"] == uid:
                            u["otp_hash"] = otp_hash
                            u["otp_expires_at"] = otp_expires_at
                elif q.startswith("UPDATE users SET password_hash ="):
                    password_hash, uid = params
                    for u in store.users.values():
                        if u["id"] == uid:
                            u["password_hash"] = password_hash
                elif q.startswith("INSERT INTO gestures"):
                    landmarks, label, user_id = params
                    store.gestures.append(
                        {
                            "id": store.next_gesture_id,
                            "landmarks": list(landmarks),
                            "label": label,
                            "user_id": user_id,
                        }
                    )
                    store.next_gesture_id += 1
                elif q.startswith("SELECT DISTINCT label FROM gestures"):
                    labels = sorted({g["label"] for g in store.gestures})
                    self._all = [{"label": lbl} for lbl in labels]
                elif q.startswith("SELECT landmarks, label FROM gestures"):
                    self._all = [
                        {"landmarks": g["landmarks"], "label": g["label"]}
                        for g in store.gestures
                    ]

            def fetchone(self):
                return self._one

            def fetchall(self):
                return self._all

        class FakeConn:
            def cursor(self):
                return FakeCursor()

            def commit(self):
                pass

        yield FakeConn()


class AuthPostgresAmazonSESTests(unittest.TestCase):
    def setUp(self):
        self.store = FakePostgreSQLStore()
        self.db_patch = patch("db.get_connection", side_effect=self.store.connection)
        self.db_patch.start()

        os.environ["AWS_ACCESS_KEY_ID"] = "test-access-key"
        os.environ["AWS_SECRET_ACCESS_KEY"] = "test-secret-key"
        os.environ["AWS_REGION"] = "us-east-1"
        os.environ["SES_SENDER_EMAIL"] = "noreply@example.com"
        os.environ["EMAIL_PROVIDER"] = "auto"
        os.environ.pop("APPS_SCRIPT_WEBHOOK_URL", None)
        os.environ.pop("APPS_SCRIPT_SECRET", None)
        os.environ.pop("SMTP_EMAIL", None)
        os.environ.pop("SMTP_APP_PASSWORD", None)

        silexa_app.initialize_model()
        silexa_app.app.config["TESTING"] = True
        self.client = silexa_app.app.test_client()

    def tearDown(self):
        self.db_patch.stop()

    def test_protected_routes_require_login(self):
        for route in ["/detect", "/collect", "/letter-to-sign", "/voice-to-sign"]:
            resp = self.client.get(route)
            self.assertEqual(resp.status_code, 302)
            self.assertIn("/login", resp.headers["Location"])

        for api_route in ["/api/predict", "/api/save_gesture", "/api/retrain"]:
            resp = self.client.post(api_route, json={})
            self.assertEqual(resp.status_code, 401)
            self.assertFalse(resp.get_json()["success"])

    def test_public_pages_accessible(self):
        for route in ["/", "/about", "/login", "/register", "/verify-otp", "/forgot-password"]:
            resp = self.client.get(route)
            self.assertEqual(resp.status_code, 200)

    def test_seo_robots_sitemap_and_google_verification_meta(self):
        with patch.dict(
            os.environ,
            {
                "APP_BASE_URL": "https://silexa-demo.duckdns.org",
                "GOOGLE_SITE_VERIFICATION": "verify-token-123",
            },
            clear=False,
        ):
            robots = self.client.get("/robots.txt")
            self.assertEqual(robots.status_code, 200)
            self.assertIn("text/plain", robots.content_type)
            self.assertIn(b"Sitemap: https://silexa-demo.duckdns.org/sitemap.xml", robots.data)
            self.assertIn(b"Disallow: /api/", robots.data)

            sitemap = self.client.get("/sitemap.xml")
            self.assertEqual(sitemap.status_code, 200)
            self.assertIn("application/xml", sitemap.content_type)
            self.assertIn(b"<loc>https://silexa-demo.duckdns.org/</loc>", sitemap.data)
            self.assertIn(b"<loc>https://silexa-demo.duckdns.org/about</loc>", sitemap.data)

            home = self.client.get("/")
            self.assertEqual(home.status_code, 200)
            self.assertIn(b'name="google-site-verification" content="verify-token-123"', home.data)
            self.assertIn(b'rel="canonical" href="https://silexa-demo.duckdns.org/"', home.data)

    def test_health_endpoint_and_cloudwatch_metrics(self):
        health = self.client.get("/health")
        self.assertEqual(health.status_code, 200)
        payload = health.get_json()
        self.assertEqual(payload["status"], "healthy")
        self.assertEqual(payload["database"], "ok")
        self.assertTrue(payload["model_loaded"])

        # CloudWatch disabled by default -> safe no-op
        with patch.dict(os.environ, {"CLOUDWATCH_ENABLED": "false"}, clear=False):
            self.assertFalse(monitoring.emit_metric("PredictionCount", 1.0, async_send=False))

        # CloudWatch enabled -> sends PutMetricData
        with patch("monitoring.boto3.client") as mock_cw_factory:
            mock_cw = MagicMock()
            mock_cw_factory.return_value = mock_cw
            with patch.dict(
                os.environ,
                {
                    "CLOUDWATCH_ENABLED": "true",
                    "CLOUDWATCH_NAMESPACE": "SILEXA/Test",
                    "AWS_REGION": "us-east-1",
                },
                clear=False,
            ):
                sent = monitoring.emit_metric(
                    "PredictionCount", 1.0, "Count", {"Route": "/api/predict"}, async_send=False
                )
                self.assertTrue(sent)
                mock_cw.put_metric_data.assert_called_once()
                cw_kwargs = mock_cw.put_metric_data.call_args.kwargs
                self.assertEqual(cw_kwargs["Namespace"], "SILEXA/Test")
                self.assertEqual(cw_kwargs["MetricData"][0]["MetricName"], "PredictionCount")

    def test_missing_ses_config_reports_clear_error(self):
        with patch.dict(os.environ, {"SES_SENDER_EMAIL": ""}, clear=False):
            resp = self.client.post(
                "/register",
                data={
                    "full_name": "Test User",
                    "email": "user@example.com",
                    "password": "password123",
                    "confirm_password": "password123",
                },
                follow_redirects=True,
            )
            self.assertEqual(resp.status_code, 200)
            self.assertIn(b"Amazon SES is not configured", resp.data)

    def test_global_aws_region_rejected_with_clear_error(self):
        with patch.dict(os.environ, {"AWS_REGION": "global"}, clear=False):
            resp = self.client.post(
                "/register",
                data={
                    "full_name": "Test User",
                    "email": "user@example.com",
                    "password": "password123",
                    "confirm_password": "password123",
                },
                follow_redirects=True,
            )
            self.assertEqual(resp.status_code, 200)
            self.assertIn(b"AWS_REGION cannot be &#39;global&#39;", resp.data)

    @patch("auth.urllib_request.urlopen")
    @patch("auth.boto3.client")
    def test_auto_mode_uses_apps_script_https_for_gmail_sender(
        self, mock_boto_client, mock_urlopen
    ):
        mock_resp = MagicMock()
        mock_resp.read.return_value = b'{"ok": true}'
        mock_urlopen.return_value.__enter__.return_value = mock_resp

        with patch.dict(
            os.environ,
            {
                "SES_SENDER_EMAIL": "sender@gmail.com",
                "APPS_SCRIPT_WEBHOOK_URL": "https://script.google.com/macros/s/test123/exec",
                "APPS_SCRIPT_SECRET": "my-secret",
                "EMAIL_PROVIDER": "auto",
            },
            clear=False,
        ):
            resp = self.client.post(
                "/register",
                data={
                    "full_name": "GAS User",
                    "email": "recipient@gmail.com",
                    "password": "password123",
                    "confirm_password": "password123",
                },
                follow_redirects=False,
            )
            self.assertEqual(resp.status_code, 302)
            self.assertIn("/verify-otp", resp.headers["Location"])

        mock_boto_client.assert_not_called()
        req_obj = mock_urlopen.call_args.args[0]
        sent_payload = json.loads(req_obj.data.decode("utf-8"))
        self.assertEqual(sent_payload["secret"], "my-secret")
        self.assertEqual(sent_payload["to"], "recipient@gmail.com")
        otp_code = re.search(r"\b(\d{6})\b", sent_payload["textBody"]).group(1)

        verify_resp = self.client.post(
            "/verify-otp",
            data={"email": "recipient@gmail.com", "otp_code": otp_code},
            follow_redirects=False,
        )
        self.assertEqual(verify_resp.status_code, 302)
        self.assertTrue(self.store.users["recipient@gmail.com"]["is_verified"])

    @patch("auth.urllib_request.urlopen")
    def test_apps_script_html_login_page_reports_clear_error(self, mock_urlopen):
        mock_resp = MagicMock()
        mock_resp.read.return_value = b"<html><title>Sign in - Google Accounts</title>accounts.google.com</html>"
        mock_urlopen.return_value.__enter__.return_value = mock_resp

        with patch.dict(
            os.environ,
            {
                "EMAIL_PROVIDER": "apps_script",
                "APPS_SCRIPT_WEBHOOK_URL": "https://script.google.com/macros/s/test123/exec",
                "APPS_SCRIPT_SECRET": "my-secret",
            },
            clear=False,
        ):
            resp = self.client.post(
                "/register",
                data={
                    "full_name": "HTML Error User",
                    "email": "user@example.com",
                    "password": "password123",
                    "confirm_password": "password123",
                },
                follow_redirects=True,
            )
            self.assertEqual(resp.status_code, 200)
            self.assertIn(b"Who has access: Anyone", resp.data)

    @patch("auth.smtplib.SMTP")
    @patch("auth.boto3.client")
    def test_auto_mode_uses_gmail_smtp_when_sender_is_gmail_and_app_password_set(
        self, mock_boto_client, mock_smtp_cls
    ):
        mock_smtp = MagicMock()
        mock_smtp_cls.return_value.__enter__.return_value = mock_smtp

        with patch.dict(
            os.environ,
            {
                "SES_SENDER_EMAIL": "sender@gmail.com",
                "SMTP_EMAIL": "sender@gmail.com",
                "SMTP_APP_PASSWORD": "abcd efgh ijkl mnop",
                "EMAIL_PROVIDER": "auto",
            },
            clear=False,
        ):
            resp = self.client.post(
                "/register",
                data={
                    "full_name": "Gmail User",
                    "email": "recipient@gmail.com",
                    "password": "password123",
                    "confirm_password": "password123",
                },
                follow_redirects=False,
            )
            self.assertEqual(resp.status_code, 302)
            self.assertIn("/verify-otp", resp.headers["Location"])

        mock_boto_client.assert_not_called()
        mock_smtp_cls.assert_called_once_with("smtp.gmail.com", 587, timeout=15)
        mock_smtp.login.assert_called_once_with("sender@gmail.com", "abcdefghijklmnop")
        sent_msg = mock_smtp.send_message.call_args.args[0]
        self.assertEqual(sent_msg["To"], "recipient@gmail.com")
        otp_code = re.search(r"\b(\d{6})\b", sent_msg.get_body(preferencelist=("plain",)).get_content()).group(1)

        verify_resp = self.client.post(
            "/verify-otp",
            data={"email": "recipient@gmail.com", "otp_code": otp_code},
            follow_redirects=False,
        )
        self.assertEqual(verify_resp.status_code, 302)
        self.assertTrue(self.store.users["recipient@gmail.com"]["is_verified"])

    @patch("auth.smtplib.SMTP")
    @patch("auth.boto3.client")
    def test_ses_error_falls_back_to_gmail_smtp(self, mock_boto_client, mock_smtp_cls):
        mock_ses = MagicMock()
        mock_ses.send_email.side_effect = ClientError(
            {"Error": {"Code": "MessageRejected", "Message": "Email address is not verified."}},
            "SendEmail",
        )
        mock_boto_client.return_value = mock_ses
        mock_smtp = MagicMock()
        mock_smtp_cls.return_value.__enter__.return_value = mock_smtp

        with patch.dict(
            os.environ,
            {
                "SES_SENDER_EMAIL": "noreply@example.com",
                "SMTP_EMAIL": "sender@gmail.com",
                "SMTP_APP_PASSWORD": "abcdefghijklmnop",
                "EMAIL_PROVIDER": "auto",
            },
            clear=False,
        ):
            resp = self.client.post(
                "/register",
                data={
                    "full_name": "Fallback User",
                    "email": "anyuser@yahoo.com",
                    "password": "password123",
                    "confirm_password": "password123",
                },
                follow_redirects=False,
            )
            self.assertEqual(resp.status_code, 302)
            self.assertIn("/verify-otp", resp.headers["Location"])

        mock_ses.send_email.assert_called_once()
        mock_smtp.send_message.assert_called_once()

    @patch("auth.smtplib.SMTP")
    def test_gmail_smtp_auth_error_reports_helpful_message(self, mock_smtp_cls):
        mock_smtp = MagicMock()
        mock_smtp.login.side_effect = smtplib.SMTPAuthenticationError(535, b"Bad credentials")
        mock_smtp_cls.return_value.__enter__.return_value = mock_smtp

        with patch.dict(
            os.environ,
            {
                "EMAIL_PROVIDER": "smtp",
                "SMTP_EMAIL": "sender@gmail.com",
                "SMTP_APP_PASSWORD": "wrongpassword",
            },
            clear=False,
        ):
            resp = self.client.post(
                "/register",
                data={
                    "full_name": "Bad Auth User",
                    "email": "user@example.com",
                    "password": "password123",
                    "confirm_password": "password123",
                },
                follow_redirects=True,
            )
            self.assertEqual(resp.status_code, 200)
            self.assertIn(b"16-character Google App Password", resp.data)

    @patch("auth.boto3.client")
    def test_itsdangerous_one_click_verification_and_tamper_rejection(self, mock_boto_client):
        mock_ses = MagicMock()
        mock_boto_client.return_value = mock_ses

        resp = self.client.post(
            "/register",
            data={
                "full_name": "Token User",
                "email": "tokenuser@example.com",
                "password": "password123",
                "confirm_password": "password123",
            },
            follow_redirects=False,
        )
        self.assertEqual(resp.status_code, 302)
        text_body = mock_ses.send_email.call_args.kwargs["Message"]["Body"]["Text"]["Data"]
        token_match = re.search(r"/verify-token/([^\s]+)", text_body)
        self.assertIsNotNone(token_match)
        token = token_match.group(1)

        # Tampered token must fail
        tampered = self.client.get(f"/verify-token/{token}tampered", follow_redirects=True)
        self.assertIn(b"Invalid or tampered verification link", tampered.data)
        self.assertFalse(self.store.users["tokenuser@example.com"]["is_verified"])

        # Verification token cannot be reused as a password reset token (different salt)
        cross_salt = self.client.get(f"/reset-password/{token}", follow_redirects=True)
        self.assertIn(b"Invalid or tampered", cross_salt.data)

        # Valid signed token verifies account
        verify_resp = self.client.get(f"/verify-token/{token}", follow_redirects=False)
        self.assertEqual(verify_resp.status_code, 302)
        self.assertIn("/login", verify_resp.headers["Location"])
        self.assertTrue(self.store.users["tokenuser@example.com"]["is_verified"])

    @patch("auth.boto3.client")
    def test_itsdangerous_password_reset_single_use_flow(self, mock_boto_client):
        mock_ses = MagicMock()
        mock_boto_client.return_value = mock_ses

        # Register and verify first
        self.client.post(
            "/register",
            data={
                "full_name": "Reset User",
                "email": "reset@example.com",
                "password": "oldpassword",
                "confirm_password": "oldpassword",
            },
        )
        verify_body = mock_ses.send_email.call_args.kwargs["Message"]["Body"]["Text"]["Data"]
        verify_token = re.search(r"/verify-token/([^\s]+)", verify_body).group(1)
        self.client.get(f"/verify-token/{verify_token}")

        # Request password reset
        forgot_resp = self.client.post(
            "/forgot-password",
            data={"email": "reset@example.com"},
            follow_redirects=False,
        )
        self.assertEqual(forgot_resp.status_code, 302)
        self.assertIn("/login", forgot_resp.headers["Location"])

        reset_body = mock_ses.send_email.call_args.kwargs["Message"]["Body"]["Text"]["Data"]
        reset_token = re.search(r"/reset-password/([^\s]+)", reset_body).group(1)

        # Reset password with valid signed token
        reset_resp = self.client.post(
            f"/reset-password/{reset_token}",
            data={"password": "newpassword123", "confirm_password": "newpassword123"},
            follow_redirects=False,
        )
        self.assertEqual(reset_resp.status_code, 302)
        self.assertIn("/login", reset_resp.headers["Location"])

        # Old reset token is invalidated after password change
        reuse_resp = self.client.get(f"/reset-password/{reset_token}", follow_redirects=True)
        self.assertIn(b"already been used", reuse_resp.data)

        # Login with new password works
        login_resp = self.client.post(
            "/login",
            data={"email": "reset@example.com", "password": "newpassword123"},
            follow_redirects=False,
        )
        self.assertEqual(login_resp.status_code, 302)
        self.assertEqual(login_resp.headers["Location"], "/")

    @patch("auth.boto3.client")
    def test_full_postgres_ses_otp_and_gesture_save_flow(self, mock_boto_client):
        mock_ses = MagicMock()
        mock_boto_client.return_value = mock_ses

        # 1. Register user -> saves in PostgreSQL + sends 6-digit OTP via Amazon SES
        resp = self.client.post(
            "/register",
            data={
                "full_name": "Jane Doe",
                "email": "jane@example.com",
                "password": "secret123",
                "confirm_password": "secret123",
            },
            follow_redirects=False,
        )
        self.assertEqual(resp.status_code, 302)
        self.assertIn("/verify-otp", resp.headers["Location"])
        self.assertIn("jane@example.com", self.store.users)
        self.assertFalse(self.store.users["jane@example.com"]["is_verified"])

        send_kwargs = mock_ses.send_email.call_args.kwargs
        text_body = send_kwargs["Message"]["Body"]["Text"]["Data"]
        otp_code = re.search(r"\b(\d{6})\b", text_body).group(1)

        # 2. Unverified user cannot log in yet
        login_before = self.client.post(
            "/login",
            data={"email": "jane@example.com", "password": "secret123"},
            follow_redirects=False,
        )
        self.assertEqual(login_before.status_code, 302)
        self.assertIn("/verify-otp", login_before.headers["Location"])

        # 3. Wrong OTP fails, resend sends new OTP
        bad_verify = self.client.post(
            "/verify-otp",
            data={"email": "jane@example.com", "otp_code": "000000" if otp_code != "000000" else "999999"},
            follow_redirects=True,
        )
        self.assertIn(b"Invalid verification code", bad_verify.data)

        resend_resp = self.client.post(
            "/resend-otp",
            data={"email": "jane@example.com"},
            follow_redirects=False,
        )
        self.assertEqual(resend_resp.status_code, 302)
        resent_text = mock_ses.send_email.call_args.kwargs["Message"]["Body"]["Text"]["Data"]
        otp_code = re.search(r"\b(\d{6})\b", resent_text).group(1)

        # 4. Valid OTP verifies user in PostgreSQL and redirects to /login
        good_verify = self.client.post(
            "/verify-otp",
            data={"email": "jane@example.com", "otp_code": otp_code},
            follow_redirects=False,
        )
        self.assertEqual(good_verify.status_code, 302)
        self.assertIn("/login", good_verify.headers["Location"])
        self.assertTrue(self.store.users["jane@example.com"]["is_verified"])

        # 5. Verified user logs in -> redirects to home page ('/') and accesses protected pages & APIs
        login_after = self.client.post(
            "/login",
            data={"email": "jane@example.com", "password": "secret123"},
            follow_redirects=False,
        )
        self.assertEqual(login_after.status_code, 302)
        self.assertEqual(login_after.headers["Location"], "/")

        home_page = self.client.get("/")
        self.assertEqual(home_page.status_code, 200)
        self.assertIn(b"Jane Doe", home_page.data)

        for route in ["/detect", "/collect", "/letter-to-sign", "/voice-to-sign"]:
            page = self.client.get(route)
            self.assertEqual(page.status_code, 200)
            self.assertIn(b"Jane Doe", page.data)

        api_resp = self.client.post("/api/predict", json={"landmarks": [0.5] * 42})
        self.assertEqual(api_resp.status_code, 200)
        self.assertTrue(api_resp.get_json()["success"])

        save_resp = self.client.post(
            "/api/save_gesture",
            json={"landmarks": [0.25] * 42, "label": "HelloTest"},
        )
        self.assertEqual(save_resp.status_code, 200)
        self.assertEqual(save_resp.get_json()["storage"], "postgresql")
        self.assertEqual(len(self.store.gestures), 1)
        self.assertEqual(self.store.gestures[0]["label"], "HelloTest")
        self.assertEqual(self.store.gestures[0]["user_id"], 1)

        # 6. Logout clears session
        logout_resp = self.client.get("/logout", follow_redirects=False)
        self.assertEqual(logout_resp.status_code, 302)
        self.assertIn("/login", logout_resp.headers["Location"])
        self.assertEqual(self.client.get("/detect").status_code, 302)


if __name__ == "__main__":
    unittest.main(verbosity=2)
