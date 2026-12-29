"""
Pruebas unitarias del motor de reglas (services/analisis.py) y del registro
de trazabilidad (services/trazabilidad.py).
No usan base de datos, Supabase, Gemini ni el simulador.

Ejecutar desde la carpeta del proyecto:
    python -m unittest discover tests -v
"""
import os
import sys
import unittest
from datetime import timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from services.analisis import calcular_score, clasificar_infraccion, nivel_riesgo   # noqa: E402
from services.utilidades import hoy_ecuador, parsear_fecha           # noqa: E402

FUTURO = (hoy_ecuador() + timedelta(days=365)).isoformat()
CV_E = {"score_cv": 20, "licencia_cv": "E", "metodo": "ia", "desglose_cv": {"pts_licencia": 20}}


def datos(tipo="E ", estado="ACTIVA", puntos=30, fecha_exp=FUTURO, citaciones=None, deuda=0):
    citaciones = citaciones or []
    return {
        "licencia": {"tipo": tipo, "estado": estado, "puntos": puntos, "fecha_expiracion": fecha_exp},
        "citaciones": citaciones,
        "pendientes": [c for c in citaciones if c["estado"] == "PENDIENTE"],
        "total_pendiente": deuda,
    }


def tipos_alerta(resultado):
    return [a["tipo"] for a in resultado["alertas"]]


class TestScore(unittest.TestCase):

    def test_perfil_limpio(self):
        r = calcular_score(datos(), CV_E, None, {"estado": "ok"})
        self.assertEqual(r["score_regulatorio"], 100)   # 40 + 25 + 20 + 15
        self.assertEqual(r["score_total"], 100)         # tope de 100
        self.assertEqual(r["estado"], "aprobado")
        self.assertEqual(r["alertas"], [])

    def test_penalizaciones_coip(self):
        self.assertEqual(clasificar_infraccion(30), "muy_grave")
        self.assertEqual(clasificar_infraccion(10), "grave_1")
        self.assertEqual(clasificar_infraccion(9), "grave_2")
        self.assertEqual(clasificar_infraccion(0, "Estacionar en zonas peligrosas"), "grave_sin_puntos")
        self.assertEqual(clasificar_infraccion(0, "Otra"), "leve")

    def test_umbral_de_aprobacion(self):
        # Licencia suspendida (0) + 28 pts (25) + sin citaciones (20) + sin deuda (15) = 60
        r = calcular_score(datos(estado="SUSPENDIDA", puntos=28), {"desglose_cv": {"x": 1}}, None, {"estado": "ok"})
        self.assertEqual(r["score_total"], 60)
        self.assertEqual(r["estado"], "aprobado")             # el score es compensatorio…
        self.assertIn("licencia_suspendida", tipos_alerta(r))  # …pero queda señalado

    def test_licencia_vencida_por_fecha(self):
        # Formato que envía jsonify de Flask por defecto.
        # El score usa el estado registrado (igual que en la validación de la
        # tesis); el vencimiento solo se señala con una alerta.
        r = calcular_score(datos(fecha_exp="Wed, 15 Jan 2020 00:00:00 GMT"), CV_E, None, {"estado": "ok"})
        self.assertEqual(r["licencia_estado"], "ACTIVA")
        self.assertEqual(r["desglose"]["licencia"], 40)
        self.assertEqual(r["score_total"], 100)
        self.assertIn("licencia_vencida", tipos_alerta(r))
        self.assertEqual(r["nivel_riesgo"], "alto")

    def test_licencias_profesionales_tabla_4(self):
        for tipo in ("A1", "C", "C1", "D", "E", "G"):
            r = calcular_score(datos(tipo=tipo), dict(CV_E, licencia_cv=tipo), None, {"estado": "ok"})
            self.assertNotIn("licencia_no_profesional", tipos_alerta(r), tipo)
        for tipo in ("A", "B", "F"):
            r = calcular_score(datos(tipo=tipo), dict(CV_E, licencia_cv=tipo), None, {"estado": "ok"})
            self.assertIn("licencia_no_profesional", tipos_alerta(r), tipo)

    def test_licencia_no_profesional_y_no_coincide(self):
        r = calcular_score(datos(tipo="B "), CV_E, None, {"estado": "ok"})
        self.assertEqual(r["licencia_tipo"], "B")
        self.assertIn("licencia_no_profesional", tipos_alerta(r))
        self.assertIn("licencia_no_coincide", tipos_alerta(r))

    def test_citaciones_pendientes(self):
        citas = [
            {"puntos_perdidos": 30, "nombre_contravencion": "Embriaguez", "estado": "PENDIENTE"},
            {"puntos_perdidos": 10, "nombre_contravencion": "Exceso de velocidad", "estado": "PENDIENTE"},
        ]
        r = calcular_score(datos(citaciones=citas, deuda=120), CV_E, None, {"estado": "ok"})
        # 40 + 25 + 5 (2 pendientes) + 5 (deuda ≤ 150) − 15 − 10 = 50
        self.assertEqual(r["score_regulatorio"], 50)
        self.assertIn("citacion_muy_grave_pendiente", tipos_alerta(r))
        self.assertIn("citacion_grave_pendiente", tipos_alerta(r))

    def test_cedula_sin_registro(self):
        r = calcular_score({}, CV_E, None, {"estado": "no_encontrado"})
        self.assertEqual(r["estado"], "rechazado")
        self.assertIn("cedula_sin_registro", tipos_alerta(r))

    def test_cedula_del_cv_no_coincide(self):
        cv = dict(CV_E, cedula_en_cv="1111111111")
        r = calcular_score(datos(), cv, "2222222222", {"estado": "ok"})
        self.assertIn("cedula_no_coincide", tipos_alerta(r))


class TestNivelRiesgo(unittest.TestCase):

    def test_sin_alertas_es_bajo(self):
        r = calcular_score(datos(), CV_E, None, {"estado": "ok"})
        self.assertEqual(r["nivel_riesgo"], "bajo")

    def test_inconsistencia_es_medio(self):
        cv = dict(CV_E, cedula_en_cv="1111111111")
        r = calcular_score(datos(), cv, "2222222222", {"estado": "ok"})
        self.assertEqual(r["nivel_riesgo"], "medio")

    def test_regla_de_referencia_incumplida_es_alto(self):
        cita_grave = [{"puntos_perdidos": 10, "nombre_contravencion": "Exceso de velocidad",
                       "estado": "PENDIENTE"}]
        casos = {
            "suspendida":     datos(estado="SUSPENDIDA"),
            "caducada":       datos(estado="CADUCADA"),
            "grave":          datos(citaciones=cita_grave),
        }
        for nombre, d in casos.items():
            r = calcular_score(d, CV_E, None, {"estado": "ok"})
            self.assertEqual(r["nivel_riesgo"], "alto", nombre)

    def test_resultados_antiguos_sin_severidad(self):
        # Resultados guardados por versiones anteriores: solo traen el tipo
        self.assertEqual(nivel_riesgo([{"tipo": "licencia_suspendida"}]), "alto")
        self.assertEqual(nivel_riesgo([{"tipo": "cv_no_legible"}]), "medio")
        self.assertEqual(nivel_riesgo([]), "bajo")


class TestTrazabilidad(unittest.TestCase):

    def test_registrar_y_leer_historial(self):
        import tempfile
        from services import trazabilidad
        with tempfile.TemporaryDirectory() as carpeta:
            original = (trazabilidad.CARPETA, trazabilidad.ARCHIVO, trazabilidad._logger)
            trazabilidad.CARPETA = carpeta
            trazabilidad.ARCHIVO = os.path.join(carpeta, "trazabilidad.log")
            trazabilidad._logger = None
            try:
                trazabilidad.registrar("consulta_simulador", "ok", id_postulante=7, duracion_ms=420)
                trazabilidad.registrar("score", "ok", id_postulante=7, detalle="Score 80")
                trazabilidad.registrar("score", "ok", id_postulante=8)
                historial = trazabilidad.historial_postulante(7)
                self.assertEqual([h["tipo"] for h in historial], ["score", "consulta_simulador"])
                self.assertEqual(historial[1]["duracion_ms"], 420)
                self.assertTrue(historial[0]["fecha"].endswith("-05:00"))
            finally:
                for h in list(trazabilidad._logger.handlers if trazabilidad._logger else []):
                    h.close()
                    trazabilidad._logger.removeHandler(h)
                trazabilidad.CARPETA, trazabilidad.ARCHIVO, trazabilidad._logger = original


class TestFechas(unittest.TestCase):

    def test_formatos_del_simulador(self):
        self.assertEqual(parsear_fecha("2025-01-15").day, 15)
        self.assertEqual(parsear_fecha("Wed, 15 Jan 2025 00:00:00 GMT").day, 15)
        self.assertIsNone(parsear_fecha("no es fecha"))


if __name__ == "__main__":
    unittest.main()
