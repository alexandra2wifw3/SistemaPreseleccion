import requests as req
import os
import time
from services.utilidades import parsear_fecha, hoy_ecuador

VERIFICACION_URL = os.getenv(
    "VERIFICACION_URL"
)

# Score total mínimo para que el sistema sugiera "aprobado".
UMBRAL_APROBACION = 60

# Licencias profesionales según la ANT (tabla 4 de la tesis).
# A, B y F son no profesionales y no habilitan para conducir en una flota.
LICENCIAS_PROFESIONALES_ANT = {"A1", "C", "C1", "D", "E", "G"}

# ════════════════════════════════════════════════════════════════
#  NIVELES DE RIESGO
#  Se derivan de las alertas de revisión manual: no cambian el score ni el
#  estado (aprobado/rechazado), solo ordenan la revisión de RR.HH.
#
#  Alto  → el postulante incumple alguna condición de la regla de referencia
#          de la tesis: licencia activa y ninguna infracción grave o muy
#          grave pendiente (o no se pudo verificar su situación).
#  Medio → hay inconsistencias que revisar (CV ilegible, la licencia o la
#          cédula del CV no coinciden con el registro).
#  Bajo  → sin alertas.
# ════════════════════════════════════════════════════════════════
SEVERIDAD_ALERTA = {
    "cedula_sin_registro":          "alta",
    "sin_licencia_registrada":      "alta",
    "licencia_suspendida":          "alta",
    "licencia_no_activa":           "alta",
    "licencia_vencida":             "alta",
    "licencia_no_profesional":      "alta",
    "citacion_muy_grave_pendiente": "alta",
    "citacion_grave_pendiente":     "alta",
    "licencia_no_coincide":         "media",
    "cv_no_legible":                "media",
    "cedula_no_coincide":           "media",
}


def nivel_riesgo(alertas):
    """'alto', 'medio' o 'bajo' según la alerta más seria del postulante."""
    severidades = {
        SEVERIDAD_ALERTA.get(a.get("tipo"), a.get("severidad") or "media")
        for a in (alertas or [])
    }
    if "alta" in severidades:
        return "alto"
    if severidades:
        return "medio"
    return "bajo"

# ════════════════════════════════════════════════════════════════
#  CLASIFICACIÓN LEGAL — COIP 2021
#  Fuente: Código Orgánico Integral Penal, febrero 2021
#  https://www.defensa.gob.ec/wp-content/uploads/downloads/2021/03/COIP_act_feb-2021.pdf
# ════════════════════════════════════════════════════════════════

CLASIFICACION_COIP = {
    "muy_grave": {
        "articulos":    ["Art. 383", "Art. 384", "Art. 385"],
        "descripcion":  "Llantas mal estado, sustancias psicotrópicas, embriaguez",
        "puntos_restan": [5, 15, 30],
        "penalizacion_score": 15
    },
    "grave_1": {
        "articulos":    ["Art. 386"],
        "descripcion":  "Primera clase — pena privativa 3 días + multa 1 SBU + 10 puntos",
        "puntos_restan": [10],
        "penalizacion_score": 10
    },
    "grave_2": {
        "articulos":    ["Art. 387"],
        "descripcion":  "Segunda clase — multa 50% SBU + reducción 9 puntos",
        "puntos_restan": [9],
        "penalizacion_score": 9
    },
    "grave_sin_puntos": {
        "articulos":    ["Art. 388", "Art. 389", "Art. 390"],
        "descripcion":  "Tercera, cuarta y quinta clase — multa sin resta de puntos",
        "puntos_restan": [0],
        "penalizacion_score": 5
    },
    "leve": {
        "articulos":    ["Art. 391", "Art. 392"],
        "descripcion":  "Sexta y séptima clase — contravenciones leves",
        "puntos_restan": [0],
        "penalizacion_score": 2
    }
}


def consultar_simulador(cedula):
    """
    Llama al simulador regulatorio con la cédula.

    Retorna (datos, info):
      - datos: JSON completo de la respuesta, o {} si no se obtuvo.
      - info:  {"estado", "http_status", "detalle", "duracion_ms"}, donde estado es
          "ok"            → hay datos regulatorios
          "no_encontrado" → el simulador respondió que la cédula no tiene registro
          "error"         → la consulta no se completó (servicio caído, timeout,
                            URL sin configurar). En este caso el postulante NO
                            debe evaluarse con datos vacíos: se reintenta después.
    """
    inicio = time.perf_counter()
    info = {"estado": "error", "http_status": None, "detalle": None, "duracion_ms": None}

    if not VERIFICACION_URL:
        info["detalle"] = "VERIFICACION_URL no está configurada"
        return {}, info

    try:
        resp = req.post(
            f"{VERIFICACION_URL.rstrip('/')}/api/consulta",
            json={"tipo": "cedula", "valor": cedula},
            timeout=15
        )
        info["http_status"] = resp.status_code
        if resp.status_code == 200:
            info["estado"] = "ok"
            return resp.json(), info
        if resp.status_code == 404:
            info["estado"] = "no_encontrado"
            info["detalle"] = "La cédula no tiene registros en el simulador"
            return {}, info
        info["detalle"] = f"El simulador respondió HTTP {resp.status_code}"
    except Exception as e:
        info["detalle"] = f"{type(e).__name__}: {e}"
        print(f"[analisis] Error consultando simulador: {e}")
    finally:
        info["duracion_ms"] = int((time.perf_counter() - inicio) * 1000)
    return {}, info


def clasificar_infraccion(puntos_restados, nombre_infraccion=""):
    """
    Clasifica la infracción según el COIP 2021 (Arts. 383-392).

    Criterios:
    - 15 o 30 puntos restados  → muy_grave   (Arts. 383-385)
    - 10 puntos restados       → grave_1     (Art. 386)
    - 9  puntos restados       → grave_2     (Art. 387)
    - 0  puntos + arts 388-390 → grave_sin_puntos
    - resto                    → leve        (Arts. 391-392)
    """
    nombre = nombre_infraccion.lower()

    # Muy grave — Arts. 383, 384, 385
    if puntos_restados in [5, 15, 30] and puntos_restados >= 5:
        # Distinguir Art.383 (5pts pero grave) de leves sin puntos
        if puntos_restados >= 15:
            return "muy_grave"
        if puntos_restados == 5:
            # Art.383 llantas = grave, Arts.391-392 leves también usan 5
            if any(k in nombre for k in [
                "llanta", "embriaguez", "estupefaciente",
                "art383", "art384", "art385",
                "art 383", "art 384", "art 385"
            ]):
                return "muy_grave"

    # Grave primera clase — Art. 386 (10 puntos)
    if puntos_restados == 10:
        return "grave_1"

    # Grave segunda clase — Art. 387 (9 puntos)
    if puntos_restados == 9:
        return "grave_2"

    # Grave sin puntos — Arts. 388, 389, 390
    if puntos_restados == 0 and any(k in nombre for k in [
        "art388", "art389", "art390",
        "art 388", "art 389", "art 390",
        "estacionar en zonas peligrosas",
        "adelantar en zonas",
        "apagar el motor",
        "evadir pago",
        "sentido contrario",
        "obstaculizar",
        "desobedecer",
    ]):
        return "grave_sin_puntos"

    # Leve — Arts. 391, 392
    return "leve"


def calcular_score(datos_simulador, resultado_cv=None, cedula_postulante=None,
                   verificacion=None):
    """
    Calcula score 0-100 con respaldo en el COIP 2021.

    ┌──────────────────────────────────────────────────────────────┐
    │  CRITERIO               PUNTAJE   BASE LEGAL                │
    ├──────────────────────────────────────────────────────────────┤
    │  Estado de licencia       40 pts  Art. 186 LOTTTSV          │
    │  Puntos de licencia       25 pts  Art. 187 LOTTTSV          │
    │  Citaciones pendientes    20 pts  Arts. 383-392 COIP 2021   │
    │  Deuda pendiente          15 pts  Art. 193 LOTTTSV          │
    ├──────────────────────────────────────────────────────────────┤
    │  SUBTOTAL REGULATORIO    100 pts                            │
    ├──────────────────────────────────────────────────────────────┤
    │  Penalizaciones          variable Arts. 383-392 COIP 2021   │
    │  Bonus CV                 +20 pts análisis hoja de vida     │
    ├──────────────────────────────────────────────────────────────┤
    │  SCORE FINAL              100 pts (con cap)                 │
    └──────────────────────────────────────────────────────────────┘

    Penalizaciones por clase COIP:
    - Muy grave (Arts. 383-385): -15 pts
    - Grave 1ra (Art. 386):      -10 pts
    - Grave 2da (Art. 387):       -9 pts
    - Grave 3ra-5ta (388-390):    -5 pts
    - Leve (Arts. 391-392):       -2 pts
    """
    licencia   = datos_simulador.get("licencia")   or {}
    pendientes = datos_simulador.get("pendientes") or []
    impugnadas = datos_simulador.get("impugnadas") or []
    pagadas    = datos_simulador.get("pagadas")    or []
    anuladas   = datos_simulador.get("anuladas")   or []
    citaciones = datos_simulador.get("citaciones") or []
    deuda      = float(datos_simulador.get("total_pendiente") or 0)
    historial_puntos = datos_simulador.get("historial_puntos") or []

    resultado_cv     = resultado_cv or {}
    verificacion     = verificacion or {}
    score_cv         = resultado_cv.get("score_cv", 0)
    cedula_en_cv     = resultado_cv.get("cedula_en_cv") or None
    licencia_cv      = (resultado_cv.get("licencia_cv") or "").strip().upper() or None
    cv_no_legible    = not resultado_cv.get("desglose_cv")

    # -- 1. ESTADO DE LICENCIA (40 pts) ----------------------------
    # Base legal: Art. 186 LOTTTSV — requisito de licencia vigente
    estado_lic    = (licencia.get("estado") or "").strip().upper()
    tipo_registro = (licencia.get("tipo") or "").strip().upper()   # columna char(2): "B " → "B"

    # Licencia registrada como ACTIVA pero con la fecha de expiración vencida.
    # El score usa el estado tal como lo registra la verificación (igual que
    # en la validación de la tesis); el vencimiento solo genera una alerta.
    # El simulador puede enviar la fecha como '2025-01-15' o como
    # 'Wed, 15 Jan 2025 00:00:00 GMT' (formato por defecto de Flask).
    fecha_exp = parsear_fecha(licencia.get("fecha_expiracion"))
    vencida_por_fecha = (
        fecha_exp is not None
        and fecha_exp.date() < hoy_ecuador()
        and estado_lic == "ACTIVA"
    )

    if estado_lic == "ACTIVA":
        score_lic = 40
    elif estado_lic == "CADUCADA":
        score_lic = 10   # puede renovar, no descalifica totalmente
    else:
        score_lic = 0    # SUSPENDIDA — inhabilitado legalmente

    # -- 2. PUNTOS DE LICENCIA (25 pts) ----------------------------
    # Base legal: Art. 187 LOTTTSV — sistema de 30 puntos
    puntos_lic = int(licencia.get("puntos") or 0)
    if puntos_lic >= 28:
        score_puntos = 25    # historial casi impecable
    elif puntos_lic >= 23:
        score_puntos = 20    # buen historial
    elif puntos_lic >= 18:
        score_puntos = 14    # historial aceptable
    elif puntos_lic >= 12:
        score_puntos = 8     # historial con observaciones
    elif puntos_lic >= 6:
        score_puntos = 3     # historial preocupante
    else:
        score_puntos = 0     # alto riesgo de suspensión

    # -- 3. CITACIONES PENDIENTES (20 pts) ----------------------------
    # Base legal: Arts. 383-392 COIP 2021
    n_pendientes = len(pendientes)
    if n_pendientes == 0:
        score_cit = 20
    elif n_pendientes == 1:
        score_cit = 12
    elif n_pendientes == 2:
        score_cit = 5
    else:
        score_cit = 0

    # -- 4. DEUDA PENDIENTE (15 pts) ----------------------------
    # Base legal: Art. 193 LOTTTSV — obligación de pago de multas
    if deuda == 0:
        score_deuda = 15
    elif deuda <= 50:
        score_deuda = 10
    elif deuda <= 150:
        score_deuda = 5
    elif deuda <= 300:
        score_deuda = 2
    else:
        score_deuda = 0

    # -- 5. PENALIZACIONES POR CLASE DE INFRACCIÓN (COIP 2021) ----------------------------
    penalizacion     = 0
    infracciones_det = []

    for c in citaciones:
        pts_restados = int(c.get("puntos_perdidos") or 0)
        nombre_inf   = c.get("nombre_contravencion") or ""
        clase        = clasificar_infraccion(pts_restados, nombre_inf)
        pen          = CLASIFICACION_COIP[clase]["penalizacion_score"]

        penalizacion += pen
        infracciones_det.append({
            "nombre":       nombre_inf,
            "clase":        clase,
            "articulo":     CLASIFICACION_COIP[clase]["articulos"][0],
            "penalizacion": pen,
            "estado":       c.get("estado", "")
        })

    # -- Score regulatorio ----------------------------
    score_regulatorio = (
        score_lic + score_puntos + score_cit + score_deuda
    )
    score_regulatorio = max(0, score_regulatorio - penalizacion)
    score_regulatorio = min(100, score_regulatorio)

    # -- Score final con bonus CV ----------------------------
    score_cv_aplicado = min(int(score_cv), 20)
    score_total       = min(100, score_regulatorio + score_cv_aplicado)
    estado            = "aprobado" if score_total >= UMBRAL_APROBACION else "rechazado"

    # -- Alertas de revisión manual ----------------------------
    # No cambian el score_total ni el estado: son avisos para que RR.HH.
    # revise el caso antes de decidir, aunque el puntaje lo apruebe.
    alertas = []

    if verificacion.get("estado") == "no_encontrado":
        alertas.append({
            "tipo":     "cedula_sin_registro",
            "severidad": "alta",
            "mensaje":  "La cédula no tiene registros en la verificación regulatoria — no se pudo comprobar licencia, puntos ni citaciones.",
        })
    elif not licencia:
        alertas.append({
            "tipo":     "sin_licencia_registrada",
            "severidad": "alta",
            "mensaje":  "No se encontró ninguna licencia de conducir registrada para esta cédula.",
        })

    if estado_lic == "SUSPENDIDA":
        alertas.append({
            "tipo":     "licencia_suspendida",
            "severidad": "alta",
            "mensaje":  "Licencia de conducir SUSPENDIDA — sin autorización legal vigente para conducir (Art. 186 LOTTTSV).",
        })
    elif licencia and estado_lic != "ACTIVA":
        alertas.append({
            "tipo":     "licencia_no_activa",
            "severidad": "alta",
            "mensaje":  f"Licencia de conducir no vigente (estado {estado_lic or 'desconocido'}) — debe renovarse antes de conducir (Art. 186 LOTTTSV).",
        })
    elif vencida_por_fecha:
        alertas.append({
            "tipo":     "licencia_vencida",
            "severidad": "alta",
            "mensaje":  f"La licencia figura ACTIVA, pero su fecha de expiración ({fecha_exp.strftime('%d/%m/%Y')}) ya pasó — verificar que esté renovada (Art. 186 LOTTTSV).",
        })

    if tipo_registro and tipo_registro not in LICENCIAS_PROFESIONALES_ANT:
        alertas.append({
            "tipo":     "licencia_no_profesional",
            "severidad": "alta",
            "mensaje":  f"La licencia registrada es tipo {tipo_registro}, que no es profesional — no habilita para conducir vehículos de una flota.",
        })

    if licencia_cv and tipo_registro and licencia_cv != tipo_registro:
        alertas.append({
            "tipo":     "licencia_no_coincide",
            "severidad": "media",
            "mensaje":  f"La hoja de vida declara licencia tipo {licencia_cv}, pero el registro muestra tipo {tipo_registro}.",
        })

    for inf in infracciones_det:
        if inf["clase"] == "muy_grave" and (inf.get("estado") or "").lower() == "pendiente":
            alertas.append({
                "tipo":     "citacion_muy_grave_pendiente",
                "severidad": "alta",
                "mensaje":  f"Citación MUY GRAVE pendiente de pago: {inf['nombre']} ({inf['articulo']}).",
            })

    graves_pendientes = [
        inf for inf in infracciones_det
        if inf["clase"] in ("grave_1", "grave_2", "grave_sin_puntos")
        and (inf.get("estado") or "").lower() == "pendiente"
    ]
    if graves_pendientes:
        nombres = "; ".join(f"{inf['nombre']} ({inf['articulo']})" for inf in graves_pendientes[:3])
        extra   = f" y {len(graves_pendientes) - 3} más" if len(graves_pendientes) > 3 else ""
        alertas.append({
            "tipo":     "citacion_grave_pendiente",
            "severidad": "alta",
            "mensaje":  f"{len(graves_pendientes)} citación(es) GRAVE(S) pendiente(s) de pago: {nombres}{extra}.",
        })

    if cv_no_legible:
        alertas.append({
            "tipo":     "cv_no_legible",
            "severidad": "media",
            "mensaje":  "No se pudo extraer texto del PDF de la hoja de vida — el score de CV es 0 por defecto, revisar el archivo manualmente.",
        })

    if cedula_postulante and cedula_en_cv and cedula_en_cv != cedula_postulante:
        alertas.append({
            "tipo":     "cedula_no_coincide",
            "severidad": "media",
            "mensaje":  f"La cédula detectada dentro del CV ({cedula_en_cv}) no coincide con la cédula declarada en el formulario ({cedula_postulante}).",
        })

    return {
        # ── Resultado final ----------------------------
        "score_regulatorio":      score_regulatorio,
        "score_cv":               score_cv_aplicado,
        "score_total":            score_total,
        "estado":                 estado,

        # -- Datos de licencia ----------------------------
        "licencia_tipo":          tipo_registro or "—",
        "licencia_estado":        estado_lic or "—",
        "licencia_puntos":        puntos_lic,

        # -- Datos de citaciones ----------------------------
        "citaciones_pendientes":  n_pendientes,
        "citaciones_impugnadas":  len(impugnadas),
        "citaciones_pagadas":     len(pagadas),
        "citaciones_anuladas":    len(anuladas),
        "deuda_pendiente":        deuda,
        "penalizacion_total":     penalizacion,

        # -- Desglose para dashboard ----------------------------
        "desglose": {
            "licencia":     score_lic,
            "puntos":       score_puntos,
            "citaciones":   score_cit,
            "deuda":        score_deuda,
            "penalizacion": -penalizacion,
            "bonus_cv":     score_cv_aplicado,
        },

        # -- Detalle de cada infracción clasificada ----------------------------
        "infracciones": infracciones_det,

        # -- Cronología de puntos de licencia (Art. 187 LOTTTSV) ----------------------------
        "historial_puntos": historial_puntos,

        # -- Alertas de revisión manual para RR.HH. ----------------------------
        "alertas":      alertas,
        "tiene_alertas": len(alertas) > 0,
        "nivel_riesgo": nivel_riesgo(alertas),

        # -- Evidencia para trazabilidad: qué se extrajo del CV y cómo respondió
        #    la verificación (antes solo se guardaba el número del bono CV) ------
        "analisis_cv":  resultado_cv,
        "verificacion": verificacion,
        "umbral_aprobacion": UMBRAL_APROBACION,

        # -- Base legal  ----------------------------
        "base_legal": {
            "licencia":  "Art. 186 LOTTTSV — requisito licencia vigente",
            "puntos":    "Art. 187 LOTTTSV — sistema de puntos (máx. 30)",
            "muy_grave": "Arts. 383-385 COIP 2021 — llantas, sustancias, embriaguez",
            "grave_1":   "Art. 386 COIP 2021 — contravención primera clase",
            "grave_2":   "Art. 387 COIP 2021 — contravención segunda clase",
            "grave_3_5": "Arts. 388-390 COIP 2021 — tercera a quinta clase",
            "leve":      "Arts. 391-392 COIP 2021 — sexta y séptima clase",
            "fuente":    "https://www.defensa.gob.ec/wp-content/uploads/downloads/2021/03/COIP_act_feb-2021.pdf"
        }
    }