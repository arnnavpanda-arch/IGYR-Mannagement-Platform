#!/usr/bin/env python3
"""
IGYR Smart Platform - Python Backend Server with Turso Cloud Database
"""

import json
import math
import os
import sys
import time
import secrets
import threading
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse
from pathlib import Path

from config import HOST, PORT, TURSO_DATABASE_URL
import turso_db
import email_service

BASE_DIR = Path(__file__).resolve().parent

# In-memory OTP storage for password reset: { email_lower: { otp, user_id, role, name, expires_at, verified } }
OTP_STORE = {}
SERVER_START_TIME = time.time()

# In-memory login rate limiter: 3 consecutive failed attempts -> 3-minute (180s) lockout
LOGIN_LOCK_SECONDS = 180
LOGIN_MAX_FAILS = 3
LOGIN_RATE_LIMIT = {}
LOGIN_RATE_LOCK = threading.Lock()

def mask_email(email: str) -> str:
    """Mask email for privacy e.g. a***b@gmail.com"""
    if not email or "@" not in email:
        return email
    parts = email.split("@", 1)
    name, domain = parts[0], parts[1]
    if len(name) <= 2:
        masked_name = name[0] + "*"
    else:
        masked_name = name[0] + "*" * (len(name) - 2) + name[-1]
    return f"{masked_name}@{domain}"

class IgyrRequestHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, directory=None, **kwargs):
        if directory is None:
            directory = str(BASE_DIR)
        super().__init__(*args, directory=directory, **kwargs)

    def end_headers(self):
        buf = b"".join(getattr(self, "_headers_buffer", []))
        if b"Cache-Control:" not in buf:
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
            self.send_header("Pragma", "no-cache")
            self.send_header("Expires", "0")
        super().end_headers()

    def _get_client_ip(self):
        """Determine client IP safely across local and reverse-proxied deployments."""
        if hasattr(self, "headers") and self.headers:
            xff = self.headers.get("X-Forwarded-For", "").strip()
            if xff:
                return xff.split(",")[0].strip()
        if hasattr(self, "client_address") and self.client_address:
            return str(self.client_address[0])
        return "unknown"

    def _normalize_path(self):
        req_path = self.path
        if hasattr(self, "headers") and self.headers:
            forwarded = (
                self.headers.get("x-forwarded-uri") or 
                self.headers.get("x-matched-path") or 
                self.headers.get("x-now-route-matches") or 
                ""
            )
            if forwarded and not forwarded.endswith(".py") and forwarded not in ("/api/index", "/api"):
                req_path = forwarded

        parsed = urlparse(req_path)
        qs = parse_qs(parsed.query)
        if "__path" in qs:
            sub = qs["__path"][0]
            if not sub.startswith("/"):
                sub = "/" + sub
            path = "/api" + sub if not sub.startswith("/api") else sub
            path = path.rstrip("/")
        else:
            path = parsed.path.rstrip("/")

        if not path.startswith("/api") and (
            path.startswith("/auth") or 
            path.startswith("/db") or 
            path.startswith("/health") or 
            path.startswith("/institutes") or 
            path.startswith("/students") or 
            path.startswith("/announcements") or 
            path.startswith("/users")
        ):
            path = "/api" + path
        return path, parsed

    def _send_json(self, data, status=HTTPStatus.OK):
        body = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
        self.send_header("Pragma", "no-cache")
        self.send_header("Expires", "0")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self):
        try:
            content_length = int(self.headers.get("Content-Length", 0))
            if content_length > 0:
                raw_data = self.rfile.read(content_length).decode("utf-8")
                return json.loads(raw_data)
        except Exception:
            pass
        return {}

    def do_OPTIONS(self):
        self.send_response(HTTPStatus.NO_CONTENT)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
        self.end_headers()

    def do_GET(self):
        path, parsed = self._normalize_path()
        query_params = parse_qs(parsed.query)

        # Health & Turso Status
        if path in ("/api/health", "/api", "/api/index"):
            try:
                # ping database
                res = turso_db.query("SELECT 1 as ping;")
                self._send_json({
                    "status": "online",
                    "database": "Local SQLite (Offline-ready)" if turso_db._USE_LOCAL_SQLITE else "Turso (libsql)",
                    "url": "local_db.sqlite" if turso_db._USE_LOCAL_SQLITE else TURSO_DATABASE_URL,
                    "ping": res[0].get("ping") if res else 1
                })
            except Exception as e:
                self._send_json({"status": "error", "error": str(e)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
            return

        # Check current login rate-limit status for client IP
        if path == "/api/auth/login-status":
            client_ip = self._get_client_ip()
            now = time.time()
            locked = False
            retry_after = 0
            with LOGIN_RATE_LOCK:
                entry = LOGIN_RATE_LIMIT.get(client_ip)
                if entry and entry.get("locked_until", 0) > now:
                    locked = True
                    retry_after = max(1, int(math.ceil(entry["locked_until"] - now)))
                elif entry and entry.get("locked_until", 0) > 0:
                    entry["locked_until"] = 0.0
                    entry["fails"] = 0
            self._send_json({"ok": True, "locked": locked, "retry_after": retry_after})
            return

        # Lightweight Public Status for Live Maintenance / Upgrade Progress Polling
        if path == "/api/soc/public-status":
            try:
                controls = turso_db.get_soc_controls()
            except Exception:
                controls = {
                    "maintenance_mode": False,
                    "maintenance_message": "We are currently performing scheduled maintenance. Please check back shortly.",
                    "maintenance_progress": 0,
                    "forgot_password_enabled": True,
                }
            self._send_json({
                "ok": True,
                "maintenance_mode": bool(controls.get("maintenance_mode")),
                "maintenance_message": controls.get("maintenance_message", ""),
                "maintenance_progress": controls.get("maintenance_progress", 0),
                "forgot_password_enabled": bool(controls.get("forgot_password_enabled", True)),
            })
            return

        # Live Telemetry for Cyber Operating Centre (SOC)
        if path == "/api/soc/telemetry":
            now = time.time()
            locked_ips = []
            with LOGIN_RATE_LOCK:
                for ip_addr, entry in list(LOGIN_RATE_LIMIT.items()):
                    if entry.get("locked_until", 0) > now:
                        locked_ips.append({
                            "ip": ip_addr,
                            "remaining_seconds": max(1, int(math.ceil(entry["locked_until"] - now)))
                        })
            active_otps = sum(1 for v in OTP_STORE.values() if v.get("expires_at", 0) > now)
            try:
                controls = turso_db.get_soc_controls()
            except Exception:
                controls = {}
            self._send_json({
                "ok": True,
                "uptime_seconds": int(now - SERVER_START_TIME),
                "database": "Local SQLite (Offline-ready)" if turso_db._USE_LOCAL_SQLITE else "Turso (libsql)",
                "active_locked_ips": locked_ips,
                "active_otp_sessions": active_otps,
                "rate_limit": {"max_attempts": LOGIN_MAX_FAILS, "lock_seconds": LOGIN_LOCK_SECONDS},
                "controls": controls,
            })
            return

        # Full Database State Sync
        if path == "/api/db":
            try:
                db_data = turso_db.get_full_db()
                self._send_json({"ok": True, "data": db_data, "version": turso_db._DB_VERSION})
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
            return

        # Default static file routing (no stale 304/cache responses)
        req_clean = parsed.path.rstrip("/")
        if req_clean in ("", "/index"):
            self.path = "/index.html"
        elif req_clean == "/dashboard":
            self.path = "/dashboard.html"

        if hasattr(self, "headers") and self.headers:
            for hdr in ("If-Modified-Since", "If-None-Match"):
                if hdr in self.headers:
                    del self.headers[hdr]

        super().do_GET()

    def do_POST(self):
        path, parsed = self._normalize_path()
        try:
            self._handle_post(path, parsed)
        except Exception as e:
            self._send_json({"ok": False, "error": f"Server error: {str(e)}"}, status=HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_post(self, path, parsed):
        body = self._read_json_body()

        # Auth: Login with SOC Maintenance, IP Blocklist, and 3-attempt -> 3-minute rate-limit lockout
        if path == "/api/auth/login":
            client_ip = self._get_client_ip()
            now = time.time()
            try:
                controls = turso_db.get_soc_controls()
            except Exception:
                controls = {"maintenance_mode": False, "maintenance_message": "", "blocked_ips": []}

            if client_ip in controls.get("blocked_ips", []):
                turso_db.log_security_event("BLOCKED_IP_ATTEMPT", "HIGH", client_ip, body.get("uid", ""), "Login blocked by SOC IP blocklist")
                self._send_json({"ok": False, "error": "Access denied by Cyber Operating Centre (SOC)."}, status=HTTPStatus.FORBIDDEN)
                return

            if controls.get("maintenance_mode"):
                turso_db.log_security_event("MAINTENANCE_BLOCKED_LOGIN", "INFO", client_ip, body.get("uid", ""), "Login attempt during Maintenance Mode")
                self._send_json({
                    "ok": False,
                    "maintenance": True,
                    "maintenance_progress": controls.get("maintenance_progress", 0),
                    "error": controls.get("maintenance_message") or "Portal is currently under maintenance."
                }, status=HTTPStatus.SERVICE_UNAVAILABLE)
                return

            with LOGIN_RATE_LOCK:
                entry = LOGIN_RATE_LIMIT.setdefault(client_ip, {"fails": 0, "locked_until": 0.0})
                if entry["locked_until"] > now:
                    remaining = max(1, int(math.ceil(entry["locked_until"] - now)))
                    self._send_json({
                        "ok": False,
                        "locked": True,
                        "retry_after": remaining,
                        "error": "Too many failed attempts."
                    }, status=HTTPStatus.TOO_MANY_REQUESTS)
                    return
                if entry["locked_until"] > 0:
                    entry["locked_until"] = 0.0
                    entry["fails"] = 0

            uid = body.get("uid", "").strip()
            pw = body.get("pw", "").strip()
            if not uid or not pw:
                self._send_json({"ok": False, "error": "Username and password required."}, status=HTTPStatus.BAD_REQUEST)
                return
            try:
                user = turso_db.authenticate_user(uid, pw, allow_admin=False)
                if user:
                    with LOGIN_RATE_LOCK:
                        LOGIN_RATE_LIMIT.pop(client_ip, None)
                    turso_db.log_security_event("LOGIN_SUCCESS", "INFO", client_ip, user["id"], f"Authenticated ({user['role']})")
                    self._send_json({"ok": True, "user": user})
                else:
                    with LOGIN_RATE_LOCK:
                        entry = LOGIN_RATE_LIMIT.setdefault(client_ip, {"fails": 0, "locked_until": 0.0})
                        entry["fails"] += 1
                        fail_count = entry["fails"]
                        if fail_count >= LOGIN_MAX_FAILS:
                            entry["locked_until"] = time.time() + LOGIN_LOCK_SECONDS
                            entry["fails"] = 0
                            turso_db.log_security_event("RATE_LIMIT_LOCKOUT", "HIGH", client_ip, uid, f"Locked for {LOGIN_LOCK_SECONDS}s after {LOGIN_MAX_FAILS} continuous failures")
                            self._send_json({
                                "ok": False,
                                "locked": True,
                                "retry_after": LOGIN_LOCK_SECONDS,
                                "error": "Too many failed attempts."
                            }, status=HTTPStatus.TOO_MANY_REQUESTS)
                            return
                    turso_db.log_security_event("LOGIN_FAILED", "WARN", client_ip, uid, f"Invalid credentials or admin blocked on public portal (attempt {fail_count}/{LOGIN_MAX_FAILS})")
                    # Strictly show only invalid credentials message on attempts 1 and 2 (no warning!)
                    self._send_json({"ok": False, "error": "Invalid ID or password."}, status=HTTPStatus.UNAUTHORIZED)
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
            return

        # Exchange Single-Use SOC Handoff Ticket for Super Admin Dashboard Session
        if path == "/api/auth/soc-exchange":
            client_ip = self._get_client_ip()
            ticket = str(body.get("ticket", "") or "").strip()
            user = turso_db.consume_soc_admin_ticket(ticket, actor_ip=client_ip)
            if user:
                self._send_json({"ok": True, "user": user})
            else:
                self._send_json({"ok": False, "error": "Invalid or expired SOC Admin login ticket."}, status=HTTPStatus.UNAUTHORIZED)
            return

        # Forgot Password: 1. Send OTP
        if path == "/api/auth/forgot-password/send-otp":
            client_ip = self._get_client_ip()
            try:
                controls = turso_db.get_soc_controls()
            except Exception:
                controls = {"forgot_password_enabled": True, "blocked_ips": []}
            if client_ip in controls.get("blocked_ips", []):
                turso_db.log_security_event("BLOCKED_IP_ATTEMPT", "HIGH", client_ip, body.get("email", ""), "OTP request blocked by SOC IP blocklist")
                self._send_json({"ok": False, "error": "Access denied by security policy."}, status=HTTPStatus.FORBIDDEN)
                return
            if not controls.get("forgot_password_enabled", True):
                turso_db.log_security_event("OTP_BLOCKED_BY_SOC", "WARN", client_ip, body.get("email", ""), "Blocked while Forgot Password disabled in SOC")
                self._send_json({"ok": False, "error": "Password recovery is currently disabled by Cyber Operating Centre (SOC)."}, status=HTTPStatus.FORBIDDEN)
                return
            email_or_id = body.get("email", "").strip()
            if not email_or_id:
                self._send_json({"ok": False, "error": "Registered Email Address or User ID is required."}, status=HTTPStatus.BAD_REQUEST)
                return
            try:
                user = turso_db.find_user_by_email(email_or_id)
                if not user:
                    self._send_json({"ok": False, "error": f"No registered account found with email/ID '{email_or_id}'. Please check spelling or contact your administrator."}, status=HTTPStatus.NOT_FOUND)
                    return

                target_email = user.get("email")
                if not target_email or "@" not in target_email:
                    self._send_json({"ok": False, "error": f"Account '{user['name']}' has no valid registered email address. Please contact your administrator."}, status=HTTPStatus.BAD_REQUEST)
                    return

                # Student monthly limit check
                if user.get("role") == "student":
                    allowed, reason = turso_db.check_student_monthly_reset_limit(user.get("last_pw_reset"))
                    if not allowed:
                        self._send_json({"ok": False, "error": reason}, status=HTTPStatus.FORBIDDEN)
                        return

                # Generate 6-digit OTP
                otp = f"{secrets.randbelow(900000) + 100000}"
                key = target_email.lower().strip()
                OTP_STORE[key] = {
                    "otp": otp,
                    "user_id": user["uid"],
                    "role": user["role"],
                    "name": user["name"],
                    "email": target_email,
                    "expires_at": time.time() + 600,  # 10 minutes
                    "verified": False
                }
                print(f"[AUTH] Generated 6-digit OTP for {target_email}: {otp}")

                # Send email via Gmail SMTP
                try:
                    email_service.send_otp_email(
                        to_email=target_email,
                        user_name=user["name"],
                        role=user["role"],
                        user_id=user["uid"],
                        otp=otp
                    )
                except Exception as mail_err:
                    print(f"[SMTP Error] Failed to send OTP to {target_email}: {mail_err}")
                    self._send_json({"ok": False, "error": f"Failed to send email: {mail_err}"}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
                    return

                turso_db.log_security_event("OTP_REQUESTED", "INFO", client_ip, user["uid"], f"OTP emailed to {mask_email(target_email)}")
                self._send_json({
                    "ok": True,
                    "message": f"Verification code sent to {mask_email(target_email)}",
                    "email": target_email,
                    "masked_email": mask_email(target_email),
                    "role": user["role"],
                    "name": user["name"],
                    "uid": user["uid"]
                })
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
            return

        # Forgot Password: 2. Verify OTP
        if path == "/api/auth/forgot-password/verify-otp":
            client_ip = self._get_client_ip()
            try:
                if not turso_db.get_soc_controls().get("forgot_password_enabled", True):
                    self._send_json({"ok": False, "error": "Password recovery is disabled by SOC."}, status=HTTPStatus.FORBIDDEN)
                    return
            except Exception:
                pass
            email = body.get("email", "").strip().lower()
            otp = body.get("otp", "").strip()
            if not email or not otp:
                self._send_json({"ok": False, "error": "Email and 6-digit OTP code are required."}, status=HTTPStatus.BAD_REQUEST)
                return

            entry = OTP_STORE.get(email)
            if not entry:
                self._send_json({"ok": False, "error": "No OTP request found for this email, or code expired. Please request a new code."}, status=HTTPStatus.BAD_REQUEST)
                return

            if time.time() > entry["expires_at"]:
                del OTP_STORE[email]
                self._send_json({"ok": False, "error": "Verification code has expired. Please request a new code."}, status=HTTPStatus.BAD_REQUEST)
                return

            if entry["otp"] != otp:
                turso_db.log_security_event("OTP_FAILED", "WARN", client_ip, entry.get("user_id", email), "Incorrect OTP entered")
                self._send_json({"ok": False, "error": "Incorrect OTP code. Please check the 6-digit code sent to your email."}, status=HTTPStatus.BAD_REQUEST)
                return

            entry["verified"] = True
            self._send_json({
                "ok": True,
                "message": "OTP verified successfully. Please enter your new password.",
                "uid": entry["user_id"],
                "name": entry["name"],
                "role": entry["role"]
            })
            return

        # Forgot Password: 3. Reset Password
        if path == "/api/auth/forgot-password/reset":
            client_ip = self._get_client_ip()
            try:
                if not turso_db.get_soc_controls().get("forgot_password_enabled", True):
                    self._send_json({"ok": False, "error": "Password recovery is disabled by SOC."}, status=HTTPStatus.FORBIDDEN)
                    return
            except Exception:
                pass
            email = body.get("email", "").strip().lower()
            otp = body.get("otp", "").strip()
            new_pw = body.get("new_pw", "").strip()
            if not email or not otp or not new_pw:
                self._send_json({"ok": False, "error": "Email, OTP, and new password are required."}, status=HTTPStatus.BAD_REQUEST)
                return

            if len(new_pw) < 4:
                self._send_json({"ok": False, "error": "Password must be at least 4 characters long."}, status=HTTPStatus.BAD_REQUEST)
                return

            entry = OTP_STORE.get(email)
            if not entry or not entry.get("verified") or entry.get("otp") != otp:
                self._send_json({"ok": False, "error": "Unauthorized reset. Please verify OTP first."}, status=HTTPStatus.UNAUTHORIZED)
                return

            if time.time() > entry["expires_at"]:
                del OTP_STORE[email]
                self._send_json({"ok": False, "error": "Session expired. Please request a new code."}, status=HTTPStatus.BAD_REQUEST)
                return

            try:
                user_id = entry["user_id"]
                is_student = (entry["role"] == "student")

                if is_student:
                    stu_rows = turso_db.query("SELECT last_pw_reset FROM students WHERE uid = ?;", [user_id])
                    if stu_rows:
                        allowed, reason = turso_db.check_student_monthly_reset_limit(stu_rows[0].get("last_pw_reset"))
                        if not allowed:
                            self._send_json({"ok": False, "error": reason}, status=HTTPStatus.FORBIDDEN)
                            return

                turso_db.update_user_password_and_record_reset(user_id, new_pw, is_student=is_student)

                try:
                    email_service.send_password_success_email(entry["email"], entry["name"], user_id)
                except Exception as e:
                    print(f"[SMTP Warning] Confirmation email error: {e}")

                del OTP_STORE[email]
                turso_db.log_security_event("PASSWORD_RESET_SUCCESS", "INFO", client_ip, user_id, "Password updated via OTP verification")
                self._send_json({
                    "ok": True,
                    "message": "Password changed successfully! You can now log in with your new password.",
                    "uid": user_id
                })
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
            return

        # Save Full Database
        if path == "/api/db/save":
            try:
                turso_db.save_full_db(body)
                self._send_json({"ok": True, "message": "Saved to Turso cloud successfully.", "version": turso_db._DB_VERSION})
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
            return

        # Save Super Admin Site Settings (About, Privacy, Policies & Social Links)
        if path == "/api/site-settings":
            try:
                saved = turso_db.save_site_settings(body if isinstance(body, dict) else {})
                self._send_json({"ok": True, "settings": saved, "version": turso_db._DB_VERSION})
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
            return

        # Clear IP rate-limit lock from SOC
        if path == "/api/soc/unlock-ip":
            target_ip = str(body.get("ip", "")).strip()
            with LOGIN_RATE_LOCK:
                if target_ip:
                    LOGIN_RATE_LIMIT.pop(target_ip, None)
                else:
                    LOGIN_RATE_LIMIT.clear()
            turso_db.log_security_event("IP_RATE_LIMIT_CLEARED", "INFO", self._get_client_ip(), "SOC", f"Unlocked IP: {target_ip or 'ALL'}")
            self._send_json({"ok": True, "unlocked": target_ip or "ALL"})
            return

        # Update Institute Logo directly
        if path == "/api/institutes/logo":
            inst_id = body.get("id", "").strip()
            logo_data = body.get("logo", "")
            if not inst_id:
                self._send_json({"ok": False, "error": "Institute ID is required."}, status=HTTPStatus.BAD_REQUEST)
                return
            try:
                turso_db.execute(
                    "UPDATE institutes SET logo = ? WHERE id = ? OR LOWER(id) = ?;",
                    [logo_data, inst_id, inst_id.lower()]
                )
                self._send_json({"ok": True, "message": "Institute logo updated successfully in Turso."})
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
            return

        # Create Institute
        if path == "/api/institutes":
            try:
                name = body.get("name", "").strip()
                inst_id = body.get("id", "").strip()
                pw = body.get("pw", "").strip()
                loc = body.get("loc", "").strip()
                det = body.get("det", "").strip()
                if not name or not inst_id or not pw:
                    self._send_json({"ok": False, "error": "Missing institute name, id or password"}, status=HTTPStatus.BAD_REQUEST)
                    return
                turso_db.execute(
                    "INSERT INTO institutes (id, name, loc, det) VALUES (?, ?, ?, ?);",
                    [inst_id, name, loc, det]
                )
                turso_db.execute(
                    "INSERT INTO users (id, pw, role, name, inst) VALUES (?, ?, 'institute', ?, ?);",
                    [inst_id, pw, name, inst_id]
                )
                self._send_json({"ok": True, "id": inst_id, "name": name})
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
            return

        # Create Announcement
        if path == "/api/announcements":
            inst = body.get("inst", "").strip()
            text = body.get("text", "").strip()
            date_str = body.get("date", "").strip()
            if not inst or not text:
                self._send_json({"ok": False, "error": "inst and text are required"}, status=HTTPStatus.BAD_REQUEST)
                return
            try:
                ann_id = turso_db.add_announcement(inst, text, date_str or datetime.now().strftime("%Y-%m-%d"))
                self._send_json({"ok": True, "id": ann_id, "message": "Announcement created successfully."})
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
            return

        # Delete Announcement
        if path == "/api/announcements/delete":
            ann_id = body.get("id")
            inst = body.get("inst")
            text = body.get("text")
            try:
                turso_db.delete_announcement(ann_id=ann_id, inst=inst, text=text)
                self._send_json({"ok": True, "message": "Announcement deleted successfully from database."})
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
            return

        # Fallback 404 for unknown POST endpoints
        self._send_json({"ok": False, "error": f"Endpoint {path} not found."}, status=HTTPStatus.NOT_FOUND)

    def do_PUT(self):
        path, parsed = self._normalize_path()
        body = self._read_json_body()

        # Update Student Details
        if path == "/api/students":
            try:
                uid = body.get("uid")
                if not uid:
                    self._send_json({"ok": False, "error": "uid required"}, status=HTTPStatus.BAD_REQUEST)
                    return
                # Update editable fields
                fields = []
                params = []
                for k in ["name", "cls", "feeType", "fee", "email", "phone", "addr", "photo", "done"]:
                    if k in body:
                        fields.append(f"{k} = ?")
                        val = 1 if (k == "done" and body[k]) else (0 if (k == "done" and not body[k]) else body[k])
                        params.append(val)
                if fields:
                    params.append(uid)
                    turso_db.execute(f"UPDATE students SET {', '.join(fields)} WHERE uid = ?;", params)
                self._send_json({"ok": True, "message": "Student updated"})
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
            return

        # Reset / Update User Password (for Super Admin resetting Institute, or Institute resetting Student)
        if path == "/api/users/password":
            try:
                user_id = body.get("id")
                new_pw = body.get("pw", "").strip()
                if not user_id or not new_pw:
                    self._send_json({"ok": False, "error": "User ID and new password are required."}, status=HTTPStatus.BAD_REQUEST)
                    return
                if user_id.lower() == "igyr":
                    hashed_pw = turso_db.hash_password(new_pw)
                    turso_db.execute("UPDATE users SET pw = ? WHERE id = 'igyr';", [hashed_pw])
                else:
                    res = turso_db.execute("UPDATE users SET pw = ? WHERE id = ? OR LOWER(id) = ?;", [new_pw, user_id, user_id.lower()])
                    if res.get("affected_row_count", 0) == 0:
                        turso_db.execute("INSERT INTO users (id, pw, role, name, inst) VALUES (?, ?, 'user', ?, ?);", [user_id, new_pw, user_id, user_id])
                self._send_json({"ok": True, "message": f"Password for {user_id} updated successfully."})
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
            return

        self._send_json({"ok": False, "error": "Method not allowed"}, status=HTTPStatus.METHOD_NOT_ALLOWED)

    def do_DELETE(self):
        path, parsed = self._normalize_path()
        params = parse_qs(parsed.query)

        # Delete Student
        if path == "/api/students":
            uid = params.get("uid", [None])[0]
            if uid:
                try:
                    turso_db.execute("DELETE FROM students WHERE uid = ?;", [uid])
                    turso_db.execute("DELETE FROM users WHERE id = ?;", [uid])
                    turso_db.invalidate_db_cache()
                    self._send_json({"ok": True, "message": f"Student {uid} deleted"})
                    return
                except Exception as e:
                    self._send_json({"ok": False, "error": str(e)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
                    return

        # Delete Teacher / Faculty Member
        if path == "/api/teachers" or path == "/api/users":
            tid = params.get("id", [None])[0] or params.get("uid", [None])[0]
            if tid:
                try:
                    turso_db.execute("DELETE FROM users WHERE id = ? AND role = 'teacher';", [tid])
                    turso_db.execute("UPDATE subjects SET teacher = '' WHERE teacher = ?;", [tid])
                    turso_db.invalidate_db_cache()
                    self._send_json({"ok": True, "message": f"Teacher {tid} deleted successfully."})
                    return
                except Exception as e:
                    self._send_json({"ok": False, "error": str(e)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
                    return

        # Delete Institute
        if path == "/api/institutes":
            inst_id = params.get("id", [None])[0]
            if inst_id:
                try:
                    turso_db.delete_institute_completely(inst_id)
                    self._send_json({"ok": True, "message": f"Institute {inst_id} and all its data wiped completely."})
                    return
                except Exception as e:
                    self._send_json({"ok": False, "error": str(e)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
                    return

        # Delete Subject
        if path == "/api/subjects":
            inst = params.get("inst", [None])[0]
            name = params.get("name", [None])[0]
            cls = params.get("cls", [None])[0]
            if inst and name:
                try:
                    turso_db.delete_subject(inst=inst, name=name, cls=cls)
                    self._send_json({"ok": True, "message": f"Subject '{name}' deleted successfully."})
                    return
                except Exception as e:
                    self._send_json({"ok": False, "error": str(e)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
                    return

        # Delete Class
        if path == "/api/classes":
            inst = params.get("inst", [None])[0]
            name = params.get("name", [None])[0]
            if inst and name:
                try:
                    turso_db.delete_class(inst=inst, name=name)
                    self._send_json({"ok": True, "message": f"Class '{name}' deleted successfully."})
                    return
                except Exception as e:
                    self._send_json({"ok": False, "error": str(e)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
                    return

        self._send_json({"ok": False, "error": "Not found"}, status=HTTPStatus.NOT_FOUND)

def run():
    # Ensure database schema is initialized on startup
    print("Connecting to Database...")
    try:
        turso_db.init_db()
        if turso_db._USE_LOCAL_SQLITE:
            print("✓ Local SQLite embedded database engine active (localhost offline-ready mode).")
        else:
            print("✓ Connected to Turso cloud successfully & verified database tables!")
    except Exception as e:
        print(f"Database initialization notice: {e}")

    server_address = (HOST, PORT)
    httpd = ThreadingHTTPServer(server_address, IgyrRequestHandler)
    print(f"============================================================")
    print(f"🚀 IGYR Python Backend Server running at http://localhost:{PORT}")
    active_engine = "Local SQLite (Offline-ready)" if turso_db._USE_LOCAL_SQLITE else f"Turso Cloud ({TURSO_DATABASE_URL})"
    print(f"🔗 Database Engine: {active_engine}")
    print(f"============================================================")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down server...")
        httpd.server_close()

if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1].isdigit():
        PORT = int(sys.argv[1])
    run()
