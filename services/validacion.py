"""
Validación de lo que envía un postulante, antes de guardar nada.

Datos del formulario
  - Cédula: exactamente 10 dígitos.
  - Nombres y apellidos: solo letras (con tildes y ñ), espacios, apóstrofo,
    punto o guion; máximo 100 caracteres, como la columna de la base.
  - Teléfono (opcional): solo números, con "+" inicial opcional; de 7 a 15
    caracteres. Se quitan espacios, guiones y paréntesis.
  - Correo (opcional): formato nombre@dominio.ext, máximo 100 caracteres.

Hoja de vida, en dos pasos
  1. validar_archivo (rápido, antes de consultar la base):
     extensión .pdf y contenido que empieza con "%PDF-". El tamaño máximo lo
     controla MAX_CONTENT_LENGTH en app.py, antes de recibir el archivo.
  2. inspeccionar_pdf (abre el documento con pdfminer, la librería sobre la
     que funciona pdfplumber):
     - que se pueda abrir (no está dañado),
     - que no tenga contraseña,
     - que tenga entre 1 y MAX_PAGINAS_CV páginas,
     - que no tenga contenido activo: código JavaScript, acciones que abren
       programas (Launch) ni archivos adjuntos ocultos.
     Un CV generado con Word, Google Docs, Canva o similares no tiene nada de
     eso; si un PDF lo trae, se rechaza y se pide guardarlo de nuevo.

El PDF nunca se ejecuta en el servidor: solo se lee su texto. Se guarda con
el nombre <cedula>.pdf (no con el nombre que envía el postulante) y el
reclutador lo abre desde Supabase con un enlace temporal.
"""
import io
import os
import re

from pdfminer.pdfdocument import PDFDocument, PDFEncryptionError
from pdfminer.pdfpage import PDFPage
from pdfminer.pdfparser import PDFParser
from pdfminer.pdftypes import PDFStream
from pdfminer.psparser import PSLiteral, literal_name

MAX_PAGINAS_CV = int(os.getenv("MAX_PAGINAS_CV", "10"))

# Un CV normal tiene unos cientos de objetos internos; este tope evita que un
# PDF armado a propósito deje al servidor revisando millones de entradas.
MAX_OBJETOS_PDF = 50_000

_LARGO_NOMBRE = 100   # columnas nombres/apellidos de la tabla postulante
_LARGO_EMAIL  = 100

_RE_CEDULA   = re.compile(r"[0-9]{10}")
_RE_TELEFONO = re.compile(r"\+?[0-9]{7,14}")
_RE_EMAIL    = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")


# ── Datos del formulario ─────────────────────────────────────────────────────
def _solo_letras(texto):
    return any(c.isalpha() for c in texto) and all(c.isalpha() or c in " '.-" for c in texto)


def validar_datos_postulante(form):
    """
    Revisa los campos del formulario de postulación.
    Devuelve (datos, None) con los datos ya limpios, o (None, mensaje) si algo
    no es válido.
    """
    cedula    = (form.get("cedula") or "").strip()
    nombres   = " ".join((form.get("nombres") or "").split())
    apellidos = " ".join((form.get("apellidos") or "").split())
    telefono  = re.sub(r"[\s\-()]", "", form.get("telefono") or "")
    email     = (form.get("email") or "").strip()

    if not form.get("acepta_terminos"):
        return None, "Debes aceptar los términos de uso de datos."
    if not _RE_CEDULA.fullmatch(cedula):
        return None, "Cédula inválida. Debe tener exactamente 10 dígitos."
    if not nombres or not apellidos:
        return None, "Nombres y apellidos son obligatorios."
    for etiqueta, valor in (("Los nombres", nombres), ("Los apellidos", apellidos)):
        if len(valor) > _LARGO_NOMBRE:
            return None, f"{etiqueta} no pueden tener más de {_LARGO_NOMBRE} caracteres."
        if not _solo_letras(valor):
            return None, f"{etiqueta} solo pueden tener letras."
    if telefono and not _RE_TELEFONO.fullmatch(telefono):
        return None, "Teléfono inválido. Escribe solo números, por ejemplo 0991234567."
    if email and (len(email) > _LARGO_EMAIL or not _RE_EMAIL.fullmatch(email)):
        return None, "Correo electrónico inválido."

    return {
        "cedula":    cedula,
        "nombres":   nombres,
        "apellidos": apellidos,
        "telefono":  telefono,
        "email":     email,
    }, None


# ── Hoja de vida: revisión rápida ────────────────────────────────────────────
def validar_archivo(nombre_archivo, contenido):
    """Extensión y firma del archivo. Devuelve el mensaje de error o None."""
    if not (nombre_archivo or "").lower().endswith(".pdf"):
        return "Debes subir tu hoja de vida en un archivo PDF."
    # Todo PDF empieza con "%PDF-"; un ejecutable o un documento de Word
    # renombrado a .pdf no.
    if not contenido or not contenido.startswith(b"%PDF-"):
        return "El archivo no es un PDF válido."
    return None


# ── Hoja de vida: revisión del documento ─────────────────────────────────────
class _DemasiadoComplejo(Exception):
    pass


def _nombre(valor):
    return literal_name(valor) if isinstance(valor, PSLiteral) else None


def _revisar_objeto(obj, profundidad=0):
    """
    Busca contenido activo dentro de un objeto del PDF y de los diccionarios
    y listas que tiene adentro. Devuelve "javascript", "programa", "adjunto"
    o None. Las referencias a otros objetos no se siguen: cada objeto del
    documento se revisa por separado.
    """
    if profundidad > 30:
        return None
    if isinstance(obj, PDFStream):
        obj = obj.attrs
    if isinstance(obj, dict):
        accion = _nombre(obj.get("S"))
        if "JS" in obj or "JavaScript" in obj or accion == "JavaScript":
            return "javascript"
        if accion == "Launch":
            return "programa"
        if "EmbeddedFiles" in obj or "EF" in obj or _nombre(obj.get("Type")) == "EmbeddedFile":
            return "adjunto"
        hijos = obj.values()
    elif isinstance(obj, list):
        hijos = obj
    else:
        return None
    for hijo in hijos:
        encontrado = _revisar_objeto(hijo, profundidad + 1)
        if encontrado:
            return encontrado
    return None


def _buscar_contenido_activo(doc):
    """
    Revisa todos los objetos del documento, también los que van comprimidos
    dentro de "object streams" (por eso no basta con buscar la palabra
    JavaScript en los bytes del archivo).
    """
    revisados = set()
    pasos = 0
    for xref in doc.xrefs:
        for objid in xref.get_objids():
            pasos += 1
            if pasos > MAX_OBJETOS_PDF:
                raise _DemasiadoComplejo()
            if objid in revisados:
                continue
            revisados.add(objid)
            try:
                obj = doc.getobj(objid)
            except Exception:
                continue   # objeto ilegible: no se puede ejecutar nada desde él
            encontrado = _revisar_objeto(obj)
            if encontrado:
                return encontrado
    return None


def _contar_paginas(doc, tope):
    n = 0
    for _ in PDFPage.create_pages(doc):
        n += 1
        if n >= tope:
            break
    return n


_MENSAJE_CONTENIDO = {
    "javascript": "código JavaScript",
    "programa":   "una acción que abre programas",
    "adjunto":    "archivos adjuntos",
}


def inspeccionar_pdf(contenido):
    """
    Abre el PDF y revisa que sea una hoja de vida segura y procesable.
    Devuelve (paginas, None) si es aceptable o (None, mensaje) si no.
    """
    try:
        doc = PDFDocument(PDFParser(io.BytesIO(contenido)))
    except PDFEncryptionError:
        return None, "El PDF está protegido con contraseña. Sube una versión sin contraseña."
    except Exception:
        return None, "El PDF está dañado o no se puede abrir. Revisa el archivo y vuelve a subirlo."

    try:
        paginas = _contar_paginas(doc, MAX_PAGINAS_CV + 1)
    except Exception:
        return None, "El PDF está dañado o no se puede abrir. Revisa el archivo y vuelve a subirlo."
    if paginas == 0:
        return None, "El PDF no tiene páginas."
    if paginas > MAX_PAGINAS_CV:
        return None, f"La hoja de vida no puede tener más de {MAX_PAGINAS_CV} páginas."

    try:
        encontrado = _buscar_contenido_activo(doc)
    except _DemasiadoComplejo:
        return None, "El PDF es demasiado complejo para una hoja de vida. Guárdalo de nuevo como PDF y vuelve a subirlo."
    if encontrado:
        return None, (f"Por seguridad no se aceptan PDF con {_MENSAJE_CONTENIDO[encontrado]}. "
                      "Guarda tu hoja de vida de nuevo como PDF desde Word, Google Docs "
                      "o tu editor y vuelve a subirla.")
    return paginas, None
