"""
Procesamiento de los postulantes pendientes de una vacante:
consulta al simulador regulatorio + análisis del CV + cálculo del score.

Lo ejecuta el proceso de cierre automático (services/cierre_automatico.py)
cuando una vacante se cierra, ya sea por fecha límite o porque el reclutador
pulsó «Cerrar vacante».

Cada postulante se guarda por separado (un error no hace perder el lote) y
cada paso queda en el archivo de trazabilidad (services/trazabilidad.py).
Antes de procesar a un postulante se bloquea su fila con
FOR UPDATE SKIP LOCKED: si dos procesos analizan la misma vacante a la vez,
nunca analizan al mismo postulante dos veces (ni gastan cuota de Gemini doble).
"""
import json
import time

from services.analisis import consultar_simulador, calcular_score
from services.cv_parser import analizar_cv, CV_IA_DELAY_SEGUNDOS
from services.storage import descargar_pdf
from services.trazabilidad import registrar


def _ms(inicio):
    return int((time.perf_counter() - inicio) * 1000)


def _procesar_postulante(cur, p, id_vacante, id_reclutador):
    """
    Procesa un postulante dentro de la transacción actual (sin commit).

    Retorna (resultado, uso_ia):
      - resultado: "procesado" o "pospuesto" (queda 'pendiente' para reintentar
        porque un servicio externo no respondió)
      - uso_ia: True si se llamó al modelo de lenguaje (para aplicar la pausa)
    """
    ids = {"id_postulante": p["id_postulante"], "id_vacante": id_vacante,
           "id_reclutador": id_reclutador}
    inicio_total = time.perf_counter()

    # -- 1. Verificación regulatoria (primero: es rápida y, si el servicio no
    #       responde, se evita gastar cuota de Gemini en este postulante) -----
    datos_simulador, verificacion = consultar_simulador(p["cedula"])
    licencia = datos_simulador.get("licencia") or {}
    registrar(
        "consulta_simulador", verificacion["estado"], **ids,
        duracion_ms=verificacion["duracion_ms"],
        detalle=verificacion["detalle"] or (
            f"Licencia {(licencia.get('tipo') or '—').strip()} "
            f"{licencia.get('estado') or '—'} · {licencia.get('puntos', '—')} pts · "
            f"{len(datos_simulador.get('pendientes') or [])} citaciones pendientes"
        ),
        datos={"cedula": p["cedula"], "http_status": verificacion["http_status"]},
    )
    if verificacion["estado"] == "error":
        return "pospuesto", False

    # -- 2. Descarga del CV desde Supabase --------------------------------
    inicio = time.perf_counter()
    try:
        pdf_bytes = descargar_pdf(p["archivo_pdf"])
    except Exception as e:
        registrar("descarga_cv", "error", **ids, duracion_ms=_ms(inicio),
                  detalle=f"{type(e).__name__}: {e}")
        return "pospuesto", False
    registrar("descarga_cv", "ok", **ids, duracion_ms=_ms(inicio),
              detalle=f"{len(pdf_bytes) // 1024} KB")

    # -- 3. Análisis del CV (Gemini, con respaldo por palabras clave) -----
    inicio = time.perf_counter()
    resultado_cv = analizar_cv(pdf_bytes)
    registrar(
        "analisis_cv", "ok" if resultado_cv.get("desglose_cv") else "error", **ids,
        duracion_ms=_ms(inicio),
        detalle=resultado_cv.get("detalle"),
        datos=resultado_cv.get("desglose_cv"),
    )

    # -- 4. Score y alertas --------------------------------------------
    resultado = calcular_score(datos_simulador, resultado_cv, p["cedula"], verificacion)
    detalle_json = json.dumps(resultado, ensure_ascii=False, default=str)

    cur.execute("""
        INSERT INTO resultado_analisis
            (id_postulante, score_regulatorio, score_cv,
             score_total, licencia_tipo, licencia_estado,
             licencia_puntos, citaciones_pendientes,
             deuda_pendiente, detalle_json)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
        ON CONFLICT (id_postulante) DO UPDATE SET
            score_regulatorio     = EXCLUDED.score_regulatorio,
            score_cv              = EXCLUDED.score_cv,
            score_total           = EXCLUDED.score_total,
            licencia_tipo         = EXCLUDED.licencia_tipo,
            licencia_estado       = EXCLUDED.licencia_estado,
            licencia_puntos       = EXCLUDED.licencia_puntos,
            citaciones_pendientes = EXCLUDED.citaciones_pendientes,
            deuda_pendiente       = EXCLUDED.deuda_pendiente,
            detalle_json          = EXCLUDED.detalle_json,
            procesado_at          = CURRENT_TIMESTAMP
    """, (
        p["id_postulante"],
        resultado["score_regulatorio"], resultado["score_cv"],
        resultado["score_total"], resultado["licencia_tipo"],
        resultado["licencia_estado"], resultado["licencia_puntos"],
        resultado["citaciones_pendientes"], resultado["deuda_pendiente"],
        detalle_json,
    ))

    cur.execute("""
        UPDATE postulante SET score_total = %s, estado = %s
        WHERE id_postulante = %s
    """, (resultado["score_total"], resultado["estado"], p["id_postulante"]))

    # Copia completa del resultado en el historial: si se vuelve a procesar,
    # resultado_analisis se sobrescribe pero esta versión queda registrada.
    registrar(
        "score", "ok", **ids,
        duracion_ms=_ms(inicio_total),
        detalle=(f"Score {resultado['score_total']} "
                 f"(regulatorio {resultado['score_regulatorio']} + CV {resultado['score_cv']}) "
                 f"→ {resultado['estado']} · riesgo {resultado['nivel_riesgo']} · "
                 f"{len(resultado['alertas'])} alerta(s)"),
        datos=resultado,
    )
    # Se intentó usar Gemini siempre que el PDF tenía texto (aunque luego se
    # haya usado el respaldo por palabras clave, por ejemplo por límite de cuota).
    return "procesado", resultado_cv.get("metodo") is not None


def _tomar_siguiente(cur, id_vacante, intentados):
    """
    Toma el siguiente postulante pendiente y bloquea su fila hasta el commit.
    SKIP LOCKED salta a los que otro proceso ya está analizando.
    """
    cur.execute("""
        SELECT id_postulante, cedula, archivo_pdf
        FROM postulante
        WHERE id_vacante = %s
          AND estado = 'pendiente'
          AND NOT (id_postulante = ANY(%s::int[]))
        ORDER BY id_postulante
        LIMIT 1
        FOR UPDATE SKIP LOCKED
    """, (id_vacante, list(intentados)))
    return cur.fetchone()


def procesar_pendientes_vacante(conn, id_vacante, id_reclutador, omitir=()):
    """
    Procesa los postulantes 'pendiente' de una vacante, uno por uno, con un
    commit después de cada postulante.

    omitir: ids de postulantes que no se deben intentar (por ejemplo, los que
            ya fallaron con error en un ciclo anterior).

    Retorna un resumen: {"total", "procesados", "pospuestos", "errores", "ids_error"}.
    """
    cur = conn.cursor()
    cur.execute("""
        SELECT COUNT(*) AS n FROM postulante
        WHERE id_vacante = %s AND estado = 'pendiente'
          AND NOT (id_postulante = ANY(%s::int[]))
    """, (id_vacante, list(omitir)))
    total = cur.fetchone()["n"]
    conn.commit()

    resumen = {"total": total, "procesados": 0, "pospuestos": 0,
               "errores": 0, "ids_error": []}
    intentados = set(omitir)
    uso_ia = False

    while True:
        # Pausa entre llamadas a Gemini para no saturar el límite del plan gratuito
        if uso_ia:
            time.sleep(CV_IA_DELAY_SEGUNDOS)
        uso_ia = False

        p = _tomar_siguiente(cur, id_vacante, intentados)
        if not p:
            conn.commit()
            break
        intentados.add(p["id_postulante"])

        try:
            resultado, uso_ia = _procesar_postulante(cur, p, id_vacante, id_reclutador)
            conn.commit()
            if resultado == "procesado":
                resumen["procesados"] += 1
            else:
                resumen["pospuestos"] += 1
        except Exception as e:
            resumen["errores"] += 1
            resumen["ids_error"].append(p["id_postulante"])
            print(f"[procesamiento] Error procesando al postulante {p['id_postulante']}: {e}")
            try:
                conn.rollback()
            except Exception:
                pass
            registrar("error", "error", id_postulante=p["id_postulante"],
                      id_vacante=id_vacante, id_reclutador=id_reclutador,
                      detalle=f"{type(e).__name__}: {e}")

    cur.close()
    return resumen


def mensaje_resumen(resumen):
    """Texto que resume un análisis (se guarda en la trazabilidad)."""
    if resumen["total"] == 0:
        return "No había postulantes pendientes por procesar."
    partes = [f"{resumen['procesados']} de {resumen['total']} postulantes analizados"]
    if resumen["pospuestos"]:
        partes.append(
            f"{resumen['pospuestos']} quedaron pendientes porque la verificación "
            f"regulatoria o el almacenamiento no respondieron (se reintentan solos)"
        )
    if resumen["errores"]:
        partes.append(f"{resumen['errores']} con error (revisa el historial del candidato)")
    return ". ".join(partes) + "."
