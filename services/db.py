import psycopg2
import psycopg2.extras
import psycopg2.pool
import os
import threading
from contextlib import contextmanager

_pool = None
_pool_lock = threading.Lock()


def get_pool():
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                _pool = psycopg2.pool.ThreadedConnectionPool(
                    minconn=1,
                    maxconn=10,
                    dsn=os.getenv("DATABASE_URL"),
                    cursor_factory=psycopg2.extras.RealDictCursor
                )
    return _pool


def get_db():
    """
    Obtiene una conexión del pool y verifica que siga viva.
    Neon suspende la base tras unos minutos sin uso y cierra las conexiones
    abiertas; sin esta verificación la primera consulta después de la pausa
    fallaría con un error 500.
    """
    pool = get_pool()
    for _ in range(3):
        conn = pool.getconn()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
            conn.rollback()
            return conn
        except psycopg2.Error:
            pool.putconn(conn, close=True)   # conexión muerta: descartarla
    return pool.getconn()


def release_db(conn):
    """Devuelve la conexión al pool en vez de cerrarla."""
    if not conn:
        return
    cerrar = bool(conn.closed)
    if not cerrar:
        try:
            conn.rollback()   # no dejar transacciones abiertas en el pool
        except psycopg2.Error:
            cerrar = True
    get_pool().putconn(conn, close=cerrar)


@contextmanager
def conexion():
    """
    Uso:  with conexion() as conn: ...
    Siempre devuelve la conexión al pool, incluso si ocurre un error
    (antes, una excepción dejaba la conexión prestada y el pool se agotaba).
    """
    conn = get_db()
    try:
        yield conn
    finally:
        release_db(conn)
