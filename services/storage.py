from supabase import create_client
from urllib.parse import unquote
import os

BUCKET = "postulantes"
_supabase = None

# Registros antiguos guardaban la URL pública completa del PDF;
# los nuevos guardan solo la ruta dentro del bucket.
_MARCA_URL_PUBLICA = f"/storage/v1/object/public/{BUCKET}/"

# Duración de los enlaces temporales para ver un CV.
SEGUNDOS_URL_FIRMADA = 300


def get_supabase():
    global _supabase
    if _supabase is None:
        url = os.getenv("SUPABASE_URL")
        key = os.getenv("SUPABASE_KEY")
        if not url or not key:
            raise ValueError("SUPABASE_URL y SUPABASE_KEY deben estar en .env")
        _supabase = create_client(url, key)
    return _supabase


def ruta_pdf(id_vacante, cedula):
    """
    Una carpeta por vacante: si la misma persona postula a dos vacantes,
    el segundo PDF ya no reemplaza al primero.
    """
    return f"pdfs/{id_vacante}/{cedula}.pdf"


def ruta_desde_archivo(archivo_pdf):
    """Obtiene la ruta dentro del bucket a partir de lo guardado en postulante.archivo_pdf."""
    if not archivo_pdf:
        return None
    if _MARCA_URL_PUBLICA in archivo_pdf:
        ruta = archivo_pdf.split(_MARCA_URL_PUBLICA, 1)[1]
        return unquote(ruta.split("?", 1)[0])
    return archivo_pdf


def subir_pdf(id_vacante, cedula, pdf_bytes):
    """
    Sube el PDF a Supabase Storage.
    Retorna la ruta del archivo dentro del bucket (no una URL pública):
    los CV se leen con la llave del servidor y se muestran con enlaces
    temporales, por lo que el bucket puede (y debe) ser privado.
    """
    ruta = ruta_pdf(id_vacante, cedula)
    get_supabase().storage.from_(BUCKET).upload(
        ruta,
        pdf_bytes,
        {"content-type": "application/pdf", "upsert": "true"}
    )
    return ruta


def descargar_pdf(archivo_pdf):
    """Descarga el PDF desde Supabase usando la llave del servidor. Retorna bytes."""
    ruta = ruta_desde_archivo(archivo_pdf)
    if not ruta:
        raise ValueError("El postulante no tiene un PDF registrado")
    return get_supabase().storage.from_(BUCKET).download(ruta)


def url_firmada(archivo_pdf, segundos=SEGUNDOS_URL_FIRMADA):
    """Enlace temporal para que el reclutador vea el CV."""
    ruta = ruta_desde_archivo(archivo_pdf)
    respuesta = get_supabase().storage.from_(BUCKET).create_signed_url(ruta, segundos)
    url = respuesta.get("signedURL") or respuesta.get("signedUrl")
    if not url:
        raise ValueError("Supabase no devolvió un enlace para el archivo")
    return url


def eliminar_pdf(archivo_pdf):
    """Elimina el PDF de Supabase si ya no se necesita."""
    ruta = ruta_desde_archivo(archivo_pdf)
    if not ruta:
        return
    try:
        get_supabase().storage.from_(BUCKET).remove([ruta])
    except Exception:
        pass
