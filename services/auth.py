from functools import wraps

from flask import session, request, jsonify, redirect, url_for


def require_login(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get("authenticated"):
            if request.is_json or request.path.startswith("/api/"):
                return jsonify({"error": "No autorizado"}), 401
            return redirect(url_for("auth.login"))
        return f(*args, **kwargs)
    return decorated
