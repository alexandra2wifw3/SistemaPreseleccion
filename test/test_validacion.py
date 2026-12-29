"""
Pruebas de la conversión a puntos de la hoja de vida (services/cv_parser.py),
sin llamar a Gemini: se prueban el respaldo por palabras clave y la
conversión de lo que devuelve el modelo a la tabla de puntos.

Ejecutar desde la carpeta del proyecto:
    python -m unittest discover tests -v
"""
import os
import sys
import unittest
from datetime import timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from services.cv_parser import (   # noqa: E402
    ESQUEMA_EXTRACCION_CV, _score_desde_extraccion_ia, detectar_licencia,
)
from services.analisis import calcular_score   # noqa: E402
from services.utilidades import hoy_ecuador     # noqa: E402


def extraccion_ia(licencia):
    return {"licencia_detectada": licencia, "anios_experiencia": 0,
            "conceptos_experiencia_flota": [], "conceptos_formacion": [], "cedula_en_cv": ""}


class TestPuntosLicencia(unittest.TestCase):

    def test_tabla_de_puntos_por_palabras_clave(self):
        casos = {
            "licencia tipo e": ("E", 20), "licencia tipo d": ("D", 18),
            "licencia tipo c": ("C", 14), "licencia tipo c1": ("C1", 14),
            "licencia tipo g": ("G", 10), "licencia tipo a1": ("A1", 8),
            "licencia tipo b": (None, 0),
        }
        for texto, esperado in casos.items():
            self.assertEqual(detectar_licencia(texto), esperado, texto)

    def test_frases_comunes_no_cuentan_como_licencia(self):
        # "licencia d" no debe encajar en "licencia de conducir", ni
        # "licencia e" en "licencia en regla", ni "licencia c" en "licencia caducada".
        for texto in ("licencia de conducir tipo b",
                      "licencia de conducir: b. tipo de sangre o+",
                      "licencia en regla, licencia emitida en quito",
                      "licencia caducada, licencia con 30 puntos"):
            self.assertEqual(detectar_licencia(texto), (None, 0), texto)

    def test_licencia_seguida_de_signos(self):
        casos = {
            "licencia de conducir tipo d.": ("D", 18),
            "licencia de conducir: licencia tipo c1": ("C1", 14),
            "(licencia e) chofer de volqueta": ("E", 20),
            "licencia c, 5 años": ("C", 14),
            "operador de tractores": ("G", 10),
        }
        for texto, esperado in casos.items():
            self.assertEqual(detectar_licencia(texto), esperado, texto)

    def test_tabla_de_puntos_con_gemini(self):
        for licencia, puntos in (("E", 20), ("D", 18), ("C", 14), ("C1", 14),
                                 ("G", 10), ("A1", 8), ("NINGUNA", 0)):
            self.assertEqual(_score_desde_extraccion_ia(extraccion_ia(licencia))[1], puntos, licencia)

    def test_gemini_puede_responder_c1(self):
        opciones = ESQUEMA_EXTRACCION_CV["properties"]["licencia_detectada"]["enum"]
        self.assertIn("C1", opciones)

    def test_c1_en_cv_y_registro_no_genera_alerta_de_no_coincide(self):
        tipo, puntos = detectar_licencia("conductor con licencia tipo c1 profesional")
        cv = {"score_cv": puntos, "licencia_cv": tipo, "metodo": "keywords",
              "desglose_cv": {"pts_licencia": puntos}}
        registro = {
            "licencia": {"tipo": "C1", "estado": "ACTIVA", "puntos": 30,
                         "fecha_expiracion": (hoy_ecuador() + timedelta(days=365)).isoformat()},
            "citaciones": [], "pendientes": [], "total_pendiente": 0,
        }
        resultado = calcular_score(registro, cv, None, {"estado": "ok"})
        tipos = [a["tipo"] for a in resultado["alertas"]]
        self.assertNotIn("licencia_no_coincide", tipos)
        self.assertNotIn("licencia_no_profesional", tipos)
        self.assertEqual(resultado["score_cv"], 14)


if __name__ == "__main__":
    unittest.main()
