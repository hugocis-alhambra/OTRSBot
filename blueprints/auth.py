from flask import Blueprint, render_template, request, session, redirect, url_for, current_app

from config import AUTH_USER, AUTH_PASSWORD

auth_bp = Blueprint("auth", __name__)


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "GET":
        if session.get("authenticated"):
            return redirect(url_for("dashboard.index"))
        return render_template("login.html", error=None)
    username = request.form.get("username", "").strip()
    password = request.form.get("password", "")
    if username == AUTH_USER and password == AUTH_PASSWORD:
        session["authenticated"] = True
        session["user"] = username
        session.permanent = True
        return redirect(url_for("dashboard.index"))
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
