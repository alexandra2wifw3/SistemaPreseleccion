from flask import Blueprint, request, jsonify
from services.db      import conexion
from services.storage import subir_pdf, eliminar_pdf, ruta_pdf
from services.utilidades import hoy_ecuador
from services.validacion import validar_datos_postulante, validar_archivo, inspeccionar_pdf
from services.cierre_automatico import cerrar_vencidas, solicitar_analisis
from services.trazabilidad import registrar
from psycopg2 import errors as pg_errors
import traceback

postulantes_bp = Blueprint("postulantes", __name__)

MENSAJE_DUPLICADA = "Ya existe una postulación con esta cédula para esta vacante."


def _rechazar(id_vacante, mensaje, codigo):
    """
    Responde el error al postulante y lo deja en el log de trazabilidad
    (sin cédula ni nombres), para saber qué se rechazó y por qué.
    """
    registrar("postulacion", "rechazada", id_vacante=id_vacante, detalle=mensaje)
    return jsonify({"error": mensaje}), codigo


# -- POST /postular/<id_vacante> ------------------------------------------
@postulantes_bp.route("/postular/<int:id_vacante>", methods=["POST"])
def postular(id_vacante):
    # -- Datos del formulario y revisión rápida del archivo -----------------
    # (el tamaño máximo lo controla MAX_CONTENT_LENGTH en app.py)
    datos, error = validar_datos_postulante(request.form)
    if error:
        return _rechazar(id_vacante, error, 400)

    pdf = request.files.get("pdf")
    pdf_bytes = pdf.read() if pdf else b""
    error = validar_archivo(pdf.filename if pdf else "", pdf_bytes)
    if error:
        return _rechazar(id_vacante, error, 400)

    cedula = datos["cedula"]

    with conexion() as conn:
        cur = conn.cursor()
        ruta = ruta_pdf(id_vacante, cedula)
        pdf_subido = False
        try:
            # -- Verificar que la vacante existe y está abierta ----------------
            cur.execute("""
                SELECT * FROM vacante
                WHERE id_vacante = %s AND estado = 'abierta'
            """, (id_vacante,))
            vacante = cur.fetchone()

            if not vacante:
                return _rechazar(id_vacante, "Esta convocatoria no existe o ya está cerrada.", 404)

            if vacante["fecha_cierre"] < hoy_ecuador():
                # Venció y el cierre automático aún no pasó por aquí: se cierra
                # ahora y se pide su análisis
                if cerrar_vencidas(conn):
                    solicitar_analisis()
                return _rechazar(id_vacante, "La fecha de postulación ha expirado.", 403)

            # -- Verificar postulación duplicada --------------------------------
            cur.execute("""
                SELECT id_postulante FROM postulante
                WHERE cedula = %s AND id_vacante = %s
            """, (cedula, id_vacante))
            if cur.fetchone():
                return _rechazar(id_vacante, MENSAJE_DUPLICADA, 409)

            # -- Revisar el contenido del PDF -----------------------------------
            paginas, error = inspeccionar_pdf(pdf_bytes)
            if error:
                return _rechazar(id_vacante, error, 400)

            # -- Guardar postulante y subir el PDF --------------------------------
            # Primero se inserta la fila, sin confirmarla: así la cédula queda
            # reservada en esta vacante (restricción única cedula + vacante).
            # Si llega al mismo tiempo otro envío con la misma cédula, la base
            # lo hace esperar y después lo rechaza, sin que llegue a subir ni a
            # borrar el PDF de esta postulación.
            cur.execute("""
                INSERT INTO postulante
                    (cedula, nombres, apellidos, telefono, email,
                     archivo_pdf, id_vacante, estado)
                VALUES (%s, %s, %s, %s, %s, %s, %s, 'pendiente')
                RETURNING id_postulante
            """, (cedula, datos["nombres"], datos["apellidos"], datos["telefono"],
                  datos["email"], ruta, id_vacante))
            id_postulante = cur.fetchone()["id_postulante"]

            try:
                subir_pdf(id_vacante, cedula, pdf_bytes)
            except Exception as e:
                conn.rollback()
                print(f"[postular] Error subiendo PDF: {e}")
                traceback.print_exc()
                return jsonify({"error": "No se pudo guardar la hoja de vida. Intenta nuevamente en unos minutos."}), 503
            pdf_subido = True

            conn.commit()

            registrar("postulacion", "ok", id_postulante=id_postulante, id_vacante=id_vacante,
                      detalle=f"Hoja de vida recibida ({paginas} pág., {len(pdf_bytes) // 1024} KB)")
            return jsonify({
                "mensaje": "¡Postulación recibida exitosamente!",
                "cedula":  cedula,
                "nombres": f"{datos['nombres']} {datos['apellidos']}",
            })

        except pg_errors.UniqueViolation:
            # Otro envío con la misma cédula se registró justo antes. El PDF
            # de esa ruta es de esa postulación: no se toca.
            conn.rollback()
            return _rechazar(id_vacante, MENSAJE_DUPLICADA, 409)

        except Exception as e:
            conn.rollback()
            if pdf_subido:
                eliminar_pdf(ruta)
            print(f"[postular] Error inesperado: {e}")
            traceback.print_exc()
            return jsonify({"error": "Ocurrió un error al registrar la postulación. Intenta nuevamente."}), 500

        finally:
            cur.close()
