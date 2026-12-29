from flask import (
    Blueprint, render_template, redirect, url_for,
    session, jsonify, flash, abort
)
from services.db import conexion
from services.analisis import nivel_riesgo
from services.cierre_automatico import cerrar_vencidas, solicitar_analisis, en_analisis
from services.storage import url_firmada
from services.trazabilidad import registrar, historial_postulante
from services.utilidades import hoy_ecuador
from routes.auth import login_requerido
import json

dashboard_bp = Blueprint("dashboard", __name__)


def _vacante_del_reclutador(cur, id_vacante):
    """La vacante solo si pertenece al reclutador en sesión (si no, None)."""
    cur.execute("""
        SELECT * FROM vacante
        WHERE id_vacante = %s AND id_reclutador = %s
    """, (id_vacante, session["reclutador_id"]))
    return cur.fetchone()


def _vacante_cerrada(vacante):
    """El análisis se hace solo al cierre: manual o por fecha límite vencida."""
    return vacante["estado"] != "abierta" or vacante["fecha_cierre"] < hoy_ecuador()


def _candidato_del_reclutador(cur, id_postulante):
    """
    El candidato con su resultado, solo si postuló a una vacante del
    reclutador en sesión (HU-07: únicamente quien creó la vacante puede verlo).
    """
    cur.execute("""
        SELECT p.*,
               r.score_regulatorio, r.score_cv, r.score_total,
               r.licencia_tipo, r.licencia_estado, r.licencia_puntos,
               r.citaciones_pendientes, r.deuda_pendiente,
               r.detalle_json, r.procesado_at,
               v.titulo AS vacante_titulo
        FROM postulante p
        JOIN vacante v
               ON v.id_vacante = p.id_vacante
        LEFT JOIN resultado_analisis r
               ON r.id_postulante = p.id_postulante
        WHERE p.id_postulante = %s
          AND v.id_reclutador = %s
    """, (id_postulante, session["reclutador_id"]))
    return cur.fetchone()


# -- GET /reclutador — Panel principal ----------------------------
@dashboard_bp.route("/reclutador")
@dashboard_bp.route("/reclutador/dashboard")
@login_requerido
def index():
    with conexion() as conn:
        cur = conn.cursor()

        # Resumen general de todas las vacantes del reclutador
        cur.execute("""
            SELECT
                COUNT(DISTINCT v.id_vacante)                        AS total_vacantes,
                COUNT(p.id_postulante)                              AS total_postulantes,
                COUNT(CASE WHEN p.estado = 'aprobado'  THEN 1 END) AS aprobados,
                COUNT(CASE WHEN p.estado = 'rechazado' THEN 1 END) AS rechazados,
                COUNT(CASE WHEN p.estado = 'pendiente' THEN 1 END) AS pendientes
            FROM vacante v
            LEFT JOIN postulante p ON p.id_vacante = v.id_vacante
            WHERE v.id_reclutador = %s
        """, (session["reclutador_id"],))
        stats = cur.fetchone()

        # Últimas vacantes
        cur.execute("""
            SELECT v.*,
                   COUNT(p.id_postulante) AS total_postulantes
            FROM vacante v
            LEFT JOIN postulante p ON p.id_vacante = v.id_vacante
            WHERE v.id_reclutador = %s
            GROUP BY v.id_vacante
            ORDER BY v.created_at DESC
            LIMIT 5
        """, (session["reclutador_id"],))
        vacantes = cur.fetchall()
        cur.close()

    return render_template(
        "reclutador/dashboard.html",
        stats=stats,
        vacantes=vacantes,
        hoy=hoy_ecuador()
    )


# -- GET /reclutador/vacante/<id>/resultados — Ranking de candidatos ----------------------------
@dashboard_bp.route("/reclutador/vacante/<int:id_vacante>/resultados")
@login_requerido
def resultados(id_vacante):
    with conexion() as conn:
        cur = conn.cursor()

        # Verificar que la vacante pertenece al reclutador
        vacante = _vacante_del_reclutador(cur, id_vacante)
        if not vacante:
            cur.close()
            abort(404)

        # Si venció y el cierre automático aún no pasó, se cierra ahora
        if vacante["estado"] == "abierta" and vacante["fecha_cierre"] < hoy_ecuador():
            if cerrar_vencidas(conn):
                solicitar_analisis(id_vacante)
            vacante = _vacante_del_reclutador(cur, id_vacante)

        # Ranking ordenado por score. El score total tiene tope de 100, así que
        # varios postulantes pueden empatar: los empates se ordenan por el bono
        # de la hoja de vida y luego por el score regulatorio (antes decidía
        # el orden de postulación).
        cur.execute("""
            SELECT
                p.*,
                r.score_regulatorio,
                r.score_cv,
                r.score_total,
                r.licencia_tipo,
                r.licencia_estado,
                r.licencia_puntos,
                r.citaciones_pendientes,
                r.deuda_pendiente,
                r.detalle_json,
                r.procesado_at
            FROM postulante p
            LEFT JOIN resultado_analisis r
                   ON r.id_postulante = p.id_postulante
            WHERE p.id_vacante = %s
            ORDER BY r.score_total       DESC NULLS LAST,
                     r.score_cv          DESC NULLS LAST,
                     r.score_regulatorio DESC NULLS LAST,
                     p.created_at ASC
        """, (id_vacante,))
        candidatos = cur.fetchall()
        cur.close()

    # Adjuntar alertas de revisión (vienen dentro de detalle_json) y el
    # nivel de riesgo que se deriva de ellas
    for c in candidatos:
        alertas = []
        if c.get("detalle_json"):
            try:
                alertas = json.loads(c["detalle_json"]).get("alertas", [])
            except Exception:
                alertas = []
        c["alertas"] = alertas
        c["nivel_riesgo"] = nivel_riesgo(alertas) if c["score_total"] is not None else None

    # Estadísticas del ranking
    total      = len(candidatos)
    aprobados  = sum(1 for c in candidatos if c["estado"] == "aprobado")
    rechazados = sum(1 for c in candidatos if c["estado"] == "rechazado")
    pendientes = sum(1 for c in candidatos if c["estado"] == "pendiente")
    con_alertas = sum(1 for c in candidatos if c["alertas"])
    riesgo_alto = sum(1 for c in candidatos if c["nivel_riesgo"] == "alto")

    # Promedio de score (incluye a quienes obtuvieron 0)
    scores = [c["score_total"] for c in candidatos if c["score_total"] is not None]
    promedio = round(sum(scores) / len(scores), 1) if scores else 0

    stats = {
        "total":       total,
        "aprobados":   aprobados,
        "rechazados":  rechazados,
        "pendientes":  pendientes,
        "con_alertas": con_alertas,
        "riesgo_alto": riesgo_alto,
        "promedio":    promedio,
    }

    return render_template(
        "reclutador/candidatos.html",
        vacante=vacante,
        candidatos=candidatos,
        stats=stats,
        mejor=candidatos[0] if candidatos else None,
        puede_procesar=_vacante_cerrada(vacante),
        analizando=en_analisis(id_vacante)
    )


# -- GET /reclutador/candidato/<id> — Detalle de un candidato ----------------------------
@dashboard_bp.route("/reclutador/candidato/<int:id_postulante>")
@login_requerido
def detalle_candidato(id_postulante):
    with conexion() as conn:
        cur = conn.cursor()
        candidato = _candidato_del_reclutador(cur, id_postulante)
        cur.close()

    if not candidato:
        abort(404)

    historial = historial_postulante(id_postulante)

    # Parsear el JSON del detalle
    detalle = {}
    if candidato["detalle_json"]:
        try:
            detalle = json.loads(candidato["detalle_json"])
        except Exception:
            detalle = {}

    riesgo = (nivel_riesgo(detalle.get("alertas", []))
              if candidato["score_total"] is not None else None)

    return render_template(
        "reclutador/detalle_candidato.html",
        candidato=candidato,
        detalle=detalle,
        historial=historial,
        riesgo=riesgo
    )


# -- GET /reclutador/candidato/<id>/cv — Ver hoja de vida ----------------------------
# Los CV ya no se abren con una URL pública: se verifica que el candidato sea
# del reclutador, se registra el acceso y se genera un enlace temporal.
@dashboard_bp.route("/reclutador/candidato/<int:id_postulante>/cv")
@login_requerido
def ver_cv(id_postulante):
    with conexion() as conn:
        cur = conn.cursor()
        candidato = _candidato_del_reclutador(cur, id_postulante)
        if not candidato or not candidato["archivo_pdf"]:
            cur.close()
            abort(404)

        cur.close()

    try:
        url = url_firmada(candidato["archivo_pdf"])
    except Exception as e:
        print(f"[ver_cv] Error generando enlace del CV {id_postulante}: {e}")
        flash("No se pudo abrir la hoja de vida. Intenta de nuevo en unos minutos.", "error")
        return redirect(url_for("dashboard.detalle_candidato", id_postulante=id_postulante))

    registrar("ver_cv", "ok",
              id_postulante=id_postulante,
              id_vacante=candidato["id_vacante"],
              id_reclutador=session["reclutador_id"],
              origen="reclutador",
              detalle=f"{session.get('reclutador_nombre') or 'El reclutador'} abrió la hoja de vida")

    return redirect(url)


# -- POST /reclutador/vacante/<id>/procesar — Reintentar análisis ----------------------------
# El análisis corre solo al cerrar la vacante. Este botón sirve para volver a
# intentar con quienes quedaron 'pendiente' (el simulador o el almacenamiento
# no respondieron, o hubo un error), sin esperar a la próxima revisión.
@dashboard_bp.route(
    "/reclutador/vacante/<int:id_vacante>/procesar",
    methods=["POST"]
)
@login_requerido
def procesar_pendientes(id_vacante):
    with conexion() as conn:
        cur = conn.cursor()
        vacante = _vacante_del_reclutador(cur, id_vacante)
        if not vacante:
            cur.close()
            return jsonify({"error": "Vacante no encontrada."}), 404

        if not _vacante_cerrada(vacante):
            cur.close()
            return jsonify({
                "error": "La vacante sigue abierta: el análisis se realiza al cerrarla."
            }), 409

        # Si venció por fecha pero aún figura abierta, se registra el cierre
        if vacante["estado"] == "abierta":
            cerrar_vencidas(conn)
        cur.close()

    solicitar_analisis(id_vacante, reintentar_errores=True)
    return jsonify({
        "mensaje": "Análisis iniciado. La página se actualiza sola mientras avanza."
    }), 202
