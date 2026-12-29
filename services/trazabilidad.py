"""
Registro de consultas (logs) para la trazabilidad de la preselección.

Cada postulación recibida o rechazada (con el motivo, sin datos personales),
cada paso del análisis de un postulante (consulta al simulador, descarga y
análisis del CV, cálculo del score), cada cierre de vacante y cada vez que
un reclutador abre un CV queda guardado en el archivo logs/trazabilidad.log.

Formato: una línea por registro, en JSON (JSON Lines). Se puede abrir con
cualquier editor de texto, filtrar con un script o importar a Excel/pandas:

  {"fecha": "2026-12-08T10:15:03-05:00", "tipo": "consulta_simulador",
   "estado": "ok", "origen": "sistema", "id_postulante": 12, "id_vacante": 10,
   "id_reclutador": 3, "duracion_ms": 420, "detalle": "...", "datos": {...}}

El archivo rota al llegar a 5 MB y se conservan los 10 anteriores
(trazabilidad.log.1 … trazabilidad.log.10). La carpeta se puede cambiar con
la variable de entorno LOG_DIR.

Nota: en un servidor sin disco persistente (por ejemplo, el plan gratuito de
Render) el archivo se borra cada vez que el servicio se reinicia. En la
ejecución local el historial se conserva.
"""
import json
import logging
import os
import threading
from datetime import datetime
from logging.handlers import RotatingFileHandler

from services.utilidades import ZONA_ECUADOR

_RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CARPETA = os.getenv("LOG_DIR") or os.path.join(_RAIZ, "logs")
ARCHIVO = os.path.join(CARPETA, "trazabilidad.log")
TAMANO_MAXIMO = 5 * 1024 * 1024
ARCHIVOS_ANTERIORES = 10

_logger = None
_lock = threading.Lock()


def _obtener_logger():
    global _logger
    if _logger is None:
        with _lock:
            if _logger is None:
                os.makedirs(CARPETA, exist_ok=True)
                logger = logging.getLogger("trazabilidad")
                logger.setLevel(logging.INFO)
                logger.propagate = False   # que no se mezcle con los logs de Flask
                for anterior in list(logger.handlers):   # evitar líneas duplicadas
                    logger.removeHandler(anterior)
                    anterior.close()
                manejador = RotatingFileHandler(
                    ARCHIVO, maxBytes=TAMANO_MAXIMO,
                    backupCount=ARCHIVOS_ANTERIORES, encoding="utf-8"
                )
                manejador.setFormatter(logging.Formatter("%(message)s"))
                logger.addHandler(manejador)
                _logger = logger
    return _logger


def registrar(tipo, estado, id_postulante=None, id_vacante=None,
              id_reclutador=None, duracion_ms=None, detalle=None, datos=None,
              origen="sistema"):
    """
    Agrega un registro al archivo de trazabilidad.

    origen: "sistema" (análisis automático) o "reclutador" (acción de un usuario).
    Un fallo al escribir el log nunca interrumpe el análisis: solo se avisa
    en la consola.
    """
    registro = {
        "fecha":         datetime.now(ZONA_ECUADOR).isoformat(timespec="seconds"),
        "tipo":          tipo,
        "estado":        estado,
        "origen":        origen,
        "id_postulante": id_postulante,
        "id_vacante":    id_vacante,
        "id_reclutador": id_reclutador,
        "duracion_ms":   duracion_ms,
        "detalle":       (detalle or "")[:1000] or None,
        "datos":         datos,
    }
    try:
        _obtener_logger().info(json.dumps(registro, ensure_ascii=False, default=str))
    except Exception as e:
        print(f"[trazabilidad] No se pudo escribir en {ARCHIVO}: {e}")


def leer_registros():
    """Todos los registros, del más antiguo al más reciente (incluye los archivos rotados)."""
    rutas = [f"{ARCHIVO}.{i}" for i in range(ARCHIVOS_ANTERIORES, 0, -1)] + [ARCHIVO]
    for ruta in rutas:
        if not os.path.exists(ruta):
            continue
        try:
            with open(ruta, encoding="utf-8") as f:
                for linea in f:
                    try:
                        yield json.loads(linea)
                    except ValueError:
                        continue   # línea incompleta o dañada
        except OSError:
            continue


def historial_postulante(id_postulante, limite=100):
    """Registros de un postulante, del más reciente al más antiguo."""
    registros = [r for r in leer_registros() if r.get("id_postulante") == id_postulante]
    registros.reverse()
    return registros[:limite]
