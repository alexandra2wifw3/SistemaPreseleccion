from flask import (
    Blueprint, render_template, request,
    redirect, url_for, session, flash, abort
)
from services.db import conexion
from services.cierre_automatico import cerrar_vencidas, solicitar_analisis
from services.trazabilidad import registrar
from services.utilidades import hoy_ecuador
from routes.auth import login_requerido
from datetime import date

vacantes_bp = Blueprint("vacantes", __name__)


def _cerrar_vencidas_y_analizar(conn):
    """
    Cierra las vacantes vencidas (fecha de Ecuador, no UTC) y, si se cerró
    alguna, pide el análisis de inmediato. El proceso de cierre automático
    ya lo hace al encender y cada cierto tiempo; esto solo evita esperar a
    la próxima revisión cuando alguien abre la página justo después.
    """
    if cerrar_vencidas(conn):
        solicitar_analisis()


# -- GET / — Lista pública de vacantes abiertas ----------------------------
@vacantes_bp.route("/")
def index():
    with conexion() as conn:
        _cerrar_vencidas_y_analizar(conn)
        cur = conn.cursor()

        # Traer solo las abiertas
        cur.execute("""
            SELECT v.*, r.nombre AS nombre_reclutador,
                   COUNT(p.id_postulante) AS total_postulantes
            FROM vacante v
            JOIN reclutador r ON r.id_reclutador = v.id_reclutador
            LEFT JOIN postulante p ON p.id_vacante = v.id_vacante
            WHERE v.estado = 'abierta'
            GROUP BY v.id_vacante, r.nombre
            ORDER BY v.fecha_cierre ASC
        """)
        vacantes = cur.fetchall()
        cur.close()

    return render_template("public/vacantes.html", vacantes=vacantes)


# -- GET /vacante/<id> — Detalle público de una vacante ----------------------------
@vacantes_bp.route("/vacante/<int:id_vacante>")
def detalle(id_vacante):
    with conexion() as conn:
        cur = conn.cursor()
        cur.execute("""
            SELECT v.*, r.nombre AS nombre_reclutador
            FROM vacante v
            JOIN reclutador r ON r.id_reclutador = v.id_reclutador
            WHERE v.id_vacante = %s
        """, (id_vacante,))
        vacante = cur.fetchone()
        cur.close()

    if not vacante:
        abort(404)

    # Cerrada si venció la fecha o si el reclutador la cerró manualmente
    vencida        = vacante["fecha_cierre"] < hoy_ecuador()
    cerrada_manual = vacante["estado"] != "abierta" and not vencida

    return render_template(
        "public/formulario.html",
        vacante=vacante,
        expirada=vencida or cerrada_manual,
        cerrada_manual=cerrada_manual
    )


# -- GET /reclutador/vacantes — Panel del reclutador ----------------------------
@vacantes_bp.route("/reclutador/vacantes")
@login_requerido
def admin_vacantes():
    with conexion() as conn:
        _cerrar_vencidas_y_analizar(conn)
        cur = conn.cursor()
        cur.execute("""
            SELECT v.*,
                   COUNT(p.id_postulante)                          AS total_postulantes,
                   COUNT(CASE WHEN p.estado='aprobado'  THEN 1 END) AS aprobados,
                   COUNT(CASE WHEN p.estado='rechazado' THEN 1 END) AS rechazados,
                   COUNT(CASE WHEN p.estado='pendiente' THEN 1 END) AS pendientes
            FROM vacante v
            LEFT JOIN postulante p ON p.id_vacante = v.id_vacante
            WHERE v.id_reclutador = %s
            GROUP BY v.id_vacante
            ORDER BY v.created_at DESC
        """, (session["reclutador_id"],))
        vacantes = cur.fetchall()
        cur.close()

    return render_template(
        "reclutador/vacantes.html",
        vacantes=vacantes,
        hoy=hoy_ecuador()
    )


# -- GET /reclutador/vacante/nueva — Formulario nueva vacante ----------------------------
@vacantes_bp.route("/reclutador/vacante/nueva", methods=["GET"])
@login_requerido
def nueva_vacante():
    return render_template("reclutador/vacante_new.html")


# -- POST /reclutador/vacante/nueva — Guardar vacante ----------------------------
@vacantes_bp.route("/reclutador/vacante/nueva", methods=["POST"])
@login_requerido
def nueva_vacante_post():
    titulo       = request.form.get("titulo", "").strip()
    descripcion  = request.form.get("descripcion", "").strip()
    requisitos   = request.form.get("requisitos", "").strip()
    fecha_cierre = request.form.get("fecha_cierre", "")

    if not titulo or not fecha_cierre:
        flash("El título y la fecha de cierre son obligatorios.", "error")
        return render_template("reclutador/vacante_new.html")

    # Validar que la fecha sea futura
    try:
        fc = date.fromisoformat(fecha_cierre)
        if fc <= hoy_ecuador():
            flash("La fecha de cierre debe ser futura.", "error")
            return render_template("reclutador/vacante_new.html")
    except ValueError:
        flash("Fecha inválida.", "error")
        return render_template("reclutador/vacante_new.html")

    with conexion() as conn:
        cur = conn.cursor()
        cur.execute("""
            INSERT INTO vacante
                (titulo, descripcion, requisitos, fecha_cierre, id_reclutador)
            VALUES (%s, %s, %s, %s, %s)
        """, (titulo, descripcion, requisitos, fecha_cierre,
              session["reclutador_id"]))
        conn.commit()
        cur.close()

    flash(f"Vacante '{titulo}' creada correctamente.", "success")
    return redirect(url_for("vacantes.admin_vacantes"))


# -- POST /reclutador/vacante/<id>/cerrar — Cerrar manualmente ----------------------------
@vacantes_bp.route("/reclutador/vacante/<int:id_vacante>/cerrar", methods=["POST"])
@login_requerido
def cerrar_vacante(id_vacante):
    with conexion() as conn:
        cur = conn.cursor()
        cur.execute("""
            UPDATE vacante SET estado = 'cerrada'
            WHERE id_vacante = %s AND id_reclutador = %s
            RETURNING titulo
        """, (id_vacante, session["reclutador_id"]))
        vacante = cur.fetchone()
        conn.commit()
        cur.close()

    # Solo el reclutador que creó la vacante puede cerrarla
    if not vacante:
        abort(404)

    registrar("cierre_vacante", "ok", id_vacante=id_vacante,
              id_reclutador=session["reclutador_id"], origen="reclutador",
              detalle=f"Vacante «{vacante['titulo']}» cerrada manualmente por "
                      f"{session.get('reclutador_nombre') or 'el reclutador'}")

    # El análisis de los postulantes corre en segundo plano: la página de
    # resultados muestra el avance y se actualiza sola hasta terminar.
    solicitar_analisis(id_vacante)
    flash("Vacante cerrada. El sistema está analizando a los postulantes; "
          "el ranking se completa en esta página a medida que terminan.", "success")
    return redirect(url_for("dashboard.resultados", id_vacante=id_vacante))
