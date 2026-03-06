import logging

from flask import Flask, request, jsonify, redirect, url_for
from flask_wtf.csrf import CSRFProtect, generate_csrf

from config import WEB_PORT, FLASK_DEBUG, SECRET_KEY

# ── Logging centralizado ──
logging.basicConfig(
    level=logging.DEBUG if FLASK_DEBUG else logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)

# ── Flask app ──
app = Flask(__name__)
app.secret_key = SECRET_KEY
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
csrf = CSRFProtect(app)


# ── Global middleware ──
@app.before_request
def check_auth():
    """Protege todas las rutas excepto login y estáticos."""
    open_paths = ("/login", "/static/", "/healthz")
    if any(request.path.startswith(p) for p in open_paths):
        return
    from flask import session
    if not session.get("authenticated"):
        if request.is_json or request.path.startswith("/api/"):
            return jsonify({"error": "No autorizado"}), 401
        return redirect(url_for("auth.login"))


@app.after_request
def no_cache_authenticated(response):
    """Evita que el navegador cachee páginas autenticadas."""
    if not request.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    response.set_cookie("csrf_token", generate_csrf(), samesite="Lax", httponly=False)
    return response


# ── Register blueprints ──
from blueprints.auth import auth_bp
from blueprints.dashboard import dashboard_bp
from blueprints.historico import historico_bp
from blueprints.workspace import workspace_bp
from blueprints.stellar import stellar_bp
from blueprints.contraste import contraste_bp
from blueprints.settings_bp import settings_bp

app.register_blueprint(auth_bp)
app.register_blueprint(dashboard_bp)
app.register_blueprint(historico_bp)
app.register_blueprint(workspace_bp)
app.register_blueprint(stellar_bp)
app.register_blueprint(contraste_bp)
app.register_blueprint(settings_bp)

# ── Start background threads (imported for side-effect) ──
import services.auto_assign   # noqa: F401 — starts worker thread
import services.reminders      # noqa: F401 — starts reminder thread


if __name__ == "__main__":
    print(f"=== OTRS BOT - Asignador de Tickets ===")
    print(f"Abre http://localhost:{WEB_PORT} en tu navegador")
    app.run(host="0.0.0.0", port=WEB_PORT, debug=FLASK_DEBUG, use_reloader=False)
