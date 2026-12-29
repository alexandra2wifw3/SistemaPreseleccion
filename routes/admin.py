from flask import (
    Blueprint, render_template, request,
    redirect, url_for, session, flash
)
from services.db import conexion
from psycopg2 import errors as pg_errors
from functools import wraps
import bcrypt

admin_bp = Blueprint("administrador", __name__)

LONGITUD_MINIMA_PASSWORD = 8


def hash_password(password):
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()

def admin_requerido(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if "admin_id" not in session:
            flash("Acceso restringido.", "warning")
            return redirect(url_for("administrador.login"))
        return f(*args, **kwargs)
    return decorated

# -- Login admin ----------------------------
@admin_bp.route("/admin/login", methods=["GET", "POST"])
def login():
    if "admin_id" in session:
        return redirect(url_for("administrador.panel"))

    if request.method == "POST":
        email    = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        with conexion() as conn:
            cur = conn.cursor()
            cur.execute("SELECT * FROM administrador WHERE email = %s", (email,))
            admin = cur.fetchone()
            cur.close()

        if not admin or not bcrypt.checkpw(password.encode(), admin["password_hash"].encode()):
            flash("Credenciales incorrectas.", "error")
            return render_template("admin/login-admin.html")

        # Se limpia la sesión anterior (incluida una posible sesión de reclutador)
        session.clear()
        session["admin_id"]     = admin["id_admin"]
        session["admin_nombre"] = admin["nombre"]
        return redirect(url_for("administrador.panel"))

    return render_template("admin/login-admin.html")

# -- Logout admin ----------------------------
@admin_bp.route("/admin/logout")
def logout():
    session.clear()
    return redirect(url_for("administrador.login"))

# -- Panel admin ----------------------------
@admin_bp.route("/admin/panel")
@admin_requerido
def panel():
    with conexion() as conn:
        cur = conn.cursor()
        cur.execute("SELECT id_reclutador, nombre, email, created_at FROM reclutador ORDER BY created_at DESC")
        reclutadores = cur.fetchall()
        cur.close()
    return render_template("admin/panel.html", reclutadores=reclutadores)

# -- Crear reclutador ----------------------------
@admin_bp.route("/admin/reclutadores/nuevo", methods=["GET", "POST"])
@admin_requerido
def nuevo_reclutador():
    if request.method == "POST":
        nombre   = request.form.get("nombre", "").strip()
        email    = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        if not nombre or not email or not password:
            flash("Completa todos los campos.", "error")
            return render_template("admin/nuevo-reclutador.html")

        if len(password) < LONGITUD_MINIMA_PASSWORD:
            flash(f"La contraseña debe tener al menos {LONGITUD_MINIMA_PASSWORD} caracteres.", "error")
            return render_template("admin/nuevo-reclutador.html")

        with conexion() as conn:
            cur = conn.cursor()
            try:
                cur.execute("""
                    INSERT INTO reclutador (nombre, email, password_hash)
                    VALUES (%s, %s, %s)
                """, (nombre, email, hash_password(password)))
                conn.commit()
            except pg_errors.UniqueViolation:
                conn.rollback()
                flash("El correo ya está registrado.", "error")
                return render_template("admin/nuevo-reclutador.html")
            except Exception as e:
                conn.rollback()
                print(f"[admin] Error creando reclutador: {e}")
                flash("No se pudo crear el reclutador. Intenta nuevamente.", "error")
                return render_template("admin/nuevo-reclutador.html")
            finally:
                cur.close()

        flash(f"Reclutador {nombre} creado correctamente.", "success")
        return redirect(url_for("administrador.panel"))

    return render_template("admin/nuevo-reclutador.html")

# -- Eliminar reclutador ----------------------------
@admin_bp.route("/admin/reclutadores/<int:id>/eliminar", methods=["POST"])
@admin_requerido
def eliminar_reclutador(id):
    with conexion() as conn:
        cur = conn.cursor()
        try:
            cur.execute("DELETE FROM reclutador WHERE id_reclutador = %s", (id,))
            conn.commit()
            flash("Reclutador eliminado.", "info")
        except pg_errors.ForeignKeyViolation:
            # La base no permite borrar un reclutador que tiene vacantes
            conn.rollback()
            flash("No se puede eliminar: el reclutador tiene vacantes registradas.", "error")
        finally:
            cur.close()
    return redirect(url_for("administrador.panel"))
