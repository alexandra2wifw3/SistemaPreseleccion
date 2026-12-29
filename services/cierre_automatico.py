"""
Cierre automático de vacantes y análisis en segundo plano.

Según el diseño de la tesis, el análisis de los postulantes se ejecuta solo
al cierre de la vacante: por la fecha límite o por el cierre forzado del
reclutador («Cerrar vacante»). Este módulo hace las dos cosas sin depender
de que alguien abra una página:

  - Al encender el sistema revisa si alguna vacante abierta ya pasó su fecha
    límite, la cierra y analiza a sus postulantes.
  - Después repite la revisión cada CIERRE_AUTO_MINUTOS minutos (15 por
    defecto), mientras el sistema esté encendido.
  - Cuando el reclutador cierra una vacante, se avisa a este proceso para
    que la analice de inmediato.

El análisis corre en un hilo aparte y no dentro de la petición del navegador,
así que un lote grande de postulantes no corta la página por tiempo.

Los postulantes que quedan pendientes porque el simulador o el almacenamiento
no respondieron se reintentan solos en la siguiente revisión. Los que fallan
con un error del propio análisis no se reintentan automáticamente (para no
gastar cuota de Gemini en cada vuelta): se reintentan con el botón
«Reintentar análisis» de la página de resultados.

Variables de entorno:
  CIERRE_AUTOMATICO=false   no revisar al encender ni periódicamente
                            (el cierre manual sigue analizando)
  CIERRE_AUTO_MINUTOS=15    minutos entre revisiones
"""
import os
import threading

from services.db import conexion
from services.procesamiento import procesar_pendientes_vacante, mensaje_resumen
from services.trazabilidad import registrar
from services.utilidades import SQL_HOY_ECUADOR

INTERVALO_MINUTOS = float(os.getenv("CIERRE_AUTO_MINUTOS", "15"))
ACTIVO = os.getenv("CIERRE_AUTOMATICO", "true").strip().lower() not in ("false", "0", "no")

_despertar  = threading.Event()
_lock       = threading.Lock()
_hilo       = None
_en_cola    = set()         # vacantes pedidas por un reclutador, aún sin empezar
_en_proceso = set()         # vacantes que se están analizando ahora
_con_error  = {}            # id_vacante -> ids de postulantes que fallaron con error


# ── Consultas ─────────────────────────────────────────────────────

def cerrar_vencidas(conn):
    """
    Cierra las vacantes abiertas cuya fecha límite ya pasó (fecha de Ecuador).
    La vacante sigue abierta durante todo el día de su fecha límite.
    Retorna la lista de vacantes cerradas.
    """
    cur = conn.cursor()
    cur.execute(f"""
        UPDATE vacante
        SET estado = 'cerrada'
        WHERE estado = 'abierta'
          AND fecha_cierre < {SQL_HOY_ECUADOR}
        RETURNING id_vacante, id_reclutador, titulo
    """)
    cerradas = cur.fetchall()
    conn.commit()
    cur.close()

    for v in cerradas:
        registrar("cierre_vacante", "ok",
                  id_vacante=v["id_vacante"], id_reclutador=v["id_reclutador"],
                  detalle=f"Vacante «{v['titulo']}» cerrada automáticamente por fecha límite")
    return cerradas


def _vacantes_por_analizar(conn):
    """Vacantes cerradas que todavía tienen postulantes pendientes."""
    cur = conn.cursor()
    cur.execute("""
        SELECT DISTINCT v.id_vacante, v.id_reclutador
        FROM vacante v
        JOIN postulante p ON p.id_vacante = v.id_vacante
        WHERE v.estado <> 'abierta'
          AND p.estado = 'pendiente'
        ORDER BY v.id_vacante
    """)
    vacantes = cur.fetchall()
    conn.commit()
    cur.close()
    return vacantes


# ── Ciclo de revisión ─────────────────────────────────────────────

def _analizar_vacante(id_vacante, id_reclutador):
    with _lock:
        _en_cola.discard(id_vacante)
        _en_proceso.add(id_vacante)
        omitir = set(_con_error.get(id_vacante, ()))
    try:
        with conexion() as conn:
            resumen = procesar_pendientes_vacante(conn, id_vacante, id_reclutador, omitir)
        with _lock:
            _con_error.setdefault(id_vacante, set()).update(resumen["ids_error"])
        if resumen["total"]:
            registrar("analisis_vacante",
                      "ok" if not (resumen["pospuestos"] or resumen["errores"]) else "incompleto",
                      id_vacante=id_vacante, id_reclutador=id_reclutador,
                      detalle=mensaje_resumen(resumen),
                      datos={k: v for k, v in resumen.items() if k != "ids_error"})
            print(f"[cierre automático] Vacante {id_vacante}: {mensaje_resumen(resumen)}")
    finally:
        with _lock:
            _en_proceso.discard(id_vacante)


def revisar_ahora():
    """Una vuelta completa: cerrar las vencidas y analizar lo pendiente."""
    with _lock:
        pedidas = set(_en_cola)
    try:
        with conexion() as conn:
            if ACTIVO:
                cerrar_vencidas(conn)
            vacantes = _vacantes_por_analizar(conn)

        for v in vacantes:
            try:
                _analizar_vacante(v["id_vacante"], v["id_reclutador"])
            except Exception as e:
                print(f"[cierre automático] Error analizando la vacante {v['id_vacante']}: {e}")
                registrar("analisis_vacante", "error", id_vacante=v["id_vacante"],
                          id_reclutador=v["id_reclutador"], detalle=f"{type(e).__name__}: {e}")
    finally:
        # Lo pedido antes de esta vuelta ya se atendió (o no tenía pendientes).
        # Lo pedido durante la vuelta queda en cola para la siguiente, que
        # empieza enseguida porque _despertar quedó activado.
        with _lock:
            _en_cola.difference_update(pedidas)


def _bucle():
    if ACTIVO:
        print(f"[cierre automático] Activo: revisa al encender y cada "
              f"{INTERVALO_MINUTOS:g} min las vacantes vencidas.")
    while True:
        try:
            revisar_ahora()
        except Exception as e:
            # Por ejemplo, la base no responde: se reintenta en la siguiente vuelta
            print(f"[cierre automático] Error en la revisión: {e}")
        # Espera el intervalo o hasta que un reclutador cierre una vacante
        _despertar.wait(INTERVALO_MINUTOS * 60 if ACTIVO else None)
        _despertar.clear()


# ── API para el resto del sistema ─────────────────────────────────

def iniciar():
    """Arranca el hilo de revisión (una sola vez por proceso)."""
    global _hilo
    with _lock:
        if _hilo is not None and _hilo.is_alive():
            return
        _hilo = threading.Thread(target=_bucle, name="cierre-automatico", daemon=True)
        _hilo.start()


def solicitar_analisis(id_vacante=None, reintentar_errores=False):
    """
    Pide analizar ya, sin esperar a la próxima revisión.
    Se usa al cerrar una vacante a mano y desde «Reintentar análisis».
    """
    with _lock:
        if id_vacante is not None:
            _en_cola.add(id_vacante)
            if reintentar_errores:
                _con_error.pop(id_vacante, None)
    iniciar()   # por si el hilo no estaba corriendo
    _despertar.set()


def en_analisis(id_vacante):
    """True si la vacante está en cola o analizándose en este momento."""
    with _lock:
        return id_vacante in _en_cola or id_vacante in _en_proceso
