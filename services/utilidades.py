from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

# Ecuador continental está en UTC-5 todo el año (no usa horario de verano).
# Los servidores (Render, Neon) trabajan en UTC: sin esto, una vacante que
# cierra "hoy" se cerraría a las 19:00 hora local.
ZONA_ECUADOR = timezone(timedelta(hours=-5))

# Misma fecha "de hoy" calculada dentro de PostgreSQL.
SQL_HOY_ECUADOR = "(NOW() AT TIME ZONE 'America/Guayaquil')::date"


def hoy_ecuador():
    """Fecha actual en Ecuador."""
    return datetime.now(ZONA_ECUADOR).date()


def parsear_fecha(valor):
    """
    Convierte a datetime una fecha que llega como objeto o como texto.

    Acepta los dos formatos que puede devolver el simulador:
      - ISO:      '2025-01-15' o '2025-01-15T10:30:00'
      - RFC 822:  'Wed, 15 Jan 2025 00:00:00 GMT' (formato por defecto de
                  jsonify en Flask, usado por las versiones anteriores)
    Retorna None si no se puede interpretar.
    """
    if not valor:
        return None
    if isinstance(valor, datetime):
        return valor
    if isinstance(valor, date):
        return datetime(valor.year, valor.month, valor.day)

    texto = str(valor).strip()
    try:
        return datetime.fromisoformat(texto)
    except ValueError:
        pass
    try:
        return parsedate_to_datetime(texto)
    except (TypeError, ValueError):
        return None


def formato_fecha(valor, con_hora=False):
    """Filtro de plantillas: muestra una fecha como dd/mm/aaaa (opcionalmente con hora)."""
    fecha = parsear_fecha(valor)
    if fecha is None:
        return valor or "—"
    return fecha.strftime("%d/%m/%Y %H:%M" if con_hora else "%d/%m/%Y")
