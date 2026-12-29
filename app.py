from flask import Flask, request, session, jsonify, render_template, flash, redirect
from dotenv import load_dotenv
import hmac
import os
import secrets

load_dotenv()

from services.utilidades import formato_fecha
from services.validacion import MAX_PAGINAS_CV
from services.trazabilidad import registrar

app = Flask(__name__)

# ── Configuración ─────────────────────────────────────────────────
# Sin SECRET_KEY no se usa una clave fija conocida (estaba en el repositorio
# público y permitiría falsificar sesiones): se genera una aleatoria. Las
# sesiones se pierden al reiniciar, así que en Render debe configurarse.
_secret_key = os.getenv("SECRET_KEY")
if not _secret_key:
    print("[app] ADVERTENCIA: SECRET_KEY no está configurada; se usa una clave temporal.")
    _secret_key = secrets.token_hex(32)
app.secret_key = _secret_key

# Tamaño máximo de la hoja de vida (MB)
MAX_PDF_MB = int(os.getenv("MAX_PDF_MB", "5"))
app.config["MAX_CONTENT_LENGTH"] = MAX_PDF_MB * 1024 * 1024

app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
# Render define la variable RENDER; ahí el sitio va por HTTPS
app.config["SESSION_COOKIE_SECURE"] = bool(os.getenv("RENDER"))

app.jinja_env.filters["fecha"] = formato_fecha
app.jinja_env.globals["MAX_PDF_MB"] = MAX_PDF_MB
app.jinja_env.globals["MAX_PAGINAS_CV"] = MAX_PAGINAS_CV


# ── Protección CSRF ───────────────────────────────────────────────
# Cada sesión recibe un token aleatorio que los formularios envían como campo
# oculto (csrf_token) y las peticiones fetch como cabecera X-CSRFToken.
# Una petición POST sin el token correcto se rechaza: así otro sitio no puede
# enviar formularios (cerrar vacantes, eliminar reclutadores…) en nombre de un
# usuario con sesión iniciada.
def csrf_token():
    if "_csrf_token" not in session:
        session["_csrf_token"] = secrets.token_urlsafe(32)
    return session["_csrf_token"]

app.jinja_env.globals["csrf_token"] = csrf_token


def _quiere_json():
    return (request.path.startswith("/postular/")
            or request.path.endswith("/procesar")
            or request.accept_mimetypes.best == "application/json")


@app.before_request
def verificar_csrf():
    if request.method not in ("POST", "PUT", "PATCH", "DELETE"):
        return None
    esperado = session.get("_csrf_token")
    enviado  = request.headers.get("X-CSRFToken") or request.form.get("csrf_token")
    if esperado and enviado and hmac.compare_digest(esperado, enviado):
        return None

    mensaje = "Tu sesión expiró o el formulario no es válido. Recarga la página e intenta de nuevo."
    if _quiere_json():
        return jsonify({"error": mensaje}), 400
    flash(mensaje, "error")
    return redirect(request.referrer or "/")


# ── Páginas de error ──────────────────────────────────────────────
@app.errorhandler(404)
def no_encontrado(e):
    if _quiere_json():
        return jsonify({"error": "No encontrado."}), 404
    return render_template("404.html"), 404


@app.errorhandler(413)
def archivo_muy_grande(e):
    mensaje = f"El archivo supera el tamaño máximo permitido ({MAX_PDF_MB} MB)."
    if request.path.startswith("/postular/"):
        registrar("postulacion", "rechazada",
                  id_vacante=(request.view_args or {}).get("id_vacante"), detalle=mensaje)
    if _quiere_json():
        return jsonify({"error": mensaje}), 413
    flash(mensaje, "error")
    return redirect(request.referrer or "/")


# ── Registrar Blueprints ──────────────────────────────────────────
from routes.admin       import admin_bp
from routes.auth        import auth_bp
from routes.vacantes    import vacantes_bp
from routes.postulantes import postulantes_bp
from routes.dashboard   import dashboard_bp
app.register_blueprint(admin_bp)
app.register_blueprint(auth_bp)
app.register_blueprint(vacantes_bp)
app.register_blueprint(postulantes_bp)
app.register_blueprint(dashboard_bp)


# ── Cierre automático de vacantes ─────────────────────────────────
# Al encender el sistema se cierran las vacantes cuya fecha límite ya pasó y
# se analiza a sus postulantes; después se revisa cada CIERRE_AUTO_MINUTOS.
# Con el modo debug, Flask carga este archivo dos veces (un proceso vigila
# los cambios y otro atiende las peticiones): el hilo solo se inicia en el
# que atiende las peticiones.
def _es_proceso_vigilante_de_flask():
    debug = os.getenv("FLASK_DEBUG", "false").strip().lower() in ("1", "true", "yes")
    return debug and os.environ.get("WERKZEUG_RUN_MAIN") != "true"


from services import cierre_automatico
if cierre_automatico.ACTIVO and not _es_proceso_vigilante_de_flask():
    cierre_automatico.iniciar()


# ── Punto de entrada ──────────────────────────────────────────────
if __name__ == "__main__":
    app.run(
        debug=os.getenv("FLASK_DEBUG", "false").lower() == "true",
        host="0.0.0.0",
        port=int(os.getenv("PORT", 5000))
    )
