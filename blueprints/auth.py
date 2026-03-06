import hmac
import time as _time
from collections import defaultdict

from flask import Blueprint, render_template, request, session, redirect, url_for, current_app

from config import AUTH_USER, AUTH_PASSWORD

auth_bp = Blueprint("auth", __name__)

# Rate limiting: máx 5 intentos por IP en 60 s
_login_attempts: dict[str, list[float]] = defaultdict(list)
_MAX_ATTEMPTS = 5
_WINDOW_SECONDS = 60


def _is_rate_limited(ip: str) -> bool:
    now = _time.monotonic()
    attempts = _login_attempts[ip]
    # Purgar entradas fuera de ventana
    _login_attempts[ip] = [t for t in attempts if now - t < _WINDOW_SECONDS]
    return len(_login_attempts[ip]) >= _MAX_ATTEMPTS


def _record_attempt(ip: str) -> None:
    _login_attempts[ip].append(_time.monotonic())


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "GET":
        if session.get("authenticated"):
            return redirect(url_for("dashboard.index"))
        return render_template("login.html", error=None)

    ip = request.remote_addr or "unknown"
    if _is_rate_limited(ip):
        return render_template("login.html",
                               error="Demasiados intentos. Espera un minuto."), 429

    username = request.form.get("username", "").strip()
    password = request.form.get("password", "")
    user_ok = hmac.compare_digest(username, AUTH_USER)
    pass_ok = hmac.compare_digest(password, AUTH_PASSWORD)
    if user_ok and pass_ok:
        session["authenticated"] = True
        session["user"] = username
        session.permanent = True
        return redirect(url_for("dashboard.index"))

    _record_attempt(ip)
    return render_template("login.html", error="Usuario o contraseña incorrectos")


@auth_bp.route("/logout")
def logout():
    session.clear()
    resp = redirect(url_for("auth.login"))
    resp.delete_cookie(
        current_app.config.get("SESSION_COOKIE_NAME", "session"),
        path=current_app.config.get("SESSION_COOKIE_PATH", "/"),
    )
    resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    return resp


@auth_bp.route("/healthz")
def healthz():
    return "ok", 200
