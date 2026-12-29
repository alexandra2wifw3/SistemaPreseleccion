-- ════════════════════════════════════════════════════════════════
--  Esquema de la base del sistema de preselección (PostgreSQL / Neon)
--
--  Reconstruido a partir del diagrama de base de datos de la tesis
--  (Ilustración 5) y de lo que el código necesita. Sirve como referencia
--  para el manual técnico y para crear una base nueva desde cero.
--  Antes de usarlo, compárenlo con la base real en Neon.
--
--  La trazabilidad (logs) no va en la base: se guarda en el archivo
--  logs/trazabilidad.log (ver services/trazabilidad.py).
-- ════════════════════════════════════════════════════════════════

CREATE TABLE IF NOT EXISTS administrador (
    id_admin       SERIAL PRIMARY KEY,
    nombre         VARCHAR(100) NOT NULL,
    email          VARCHAR(100) NOT NULL UNIQUE,
    password_hash  TEXT NOT NULL,
    created_at     TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS reclutador (
    id_reclutador  SERIAL PRIMARY KEY,
    nombre         VARCHAR(100) NOT NULL,
    email          VARCHAR(100) NOT NULL UNIQUE,   -- el login y "correo ya registrado" dependen de esto
    password_hash  TEXT NOT NULL,
    created_at     TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS vacante (
    id_vacante     SERIAL PRIMARY KEY,
    titulo         VARCHAR(100) NOT NULL,
    descripcion    TEXT,
    requisitos     TEXT,
    fecha_inicio   DATE DEFAULT CURRENT_DATE,
    fecha_cierre   DATE NOT NULL,
    estado         VARCHAR(20) NOT NULL DEFAULT 'abierta',   -- abierta | cerrada
    id_reclutador  INTEGER NOT NULL REFERENCES reclutador (id_reclutador),
    created_at     TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS postulante (
    id_postulante  SERIAL PRIMARY KEY,
    cedula         VARCHAR(10) NOT NULL,
    nombres        VARCHAR(100) NOT NULL,
    apellidos      VARCHAR(100) NOT NULL,
    telefono       VARCHAR(15),
    email          VARCHAR(100),
    archivo_pdf    TEXT,         -- ruta del PDF dentro del bucket "postulantes" de Supabase
    id_vacante     INTEGER NOT NULL REFERENCES vacante (id_vacante),
    estado         VARCHAR(20) NOT NULL DEFAULT 'pendiente',  -- pendiente | aprobado | rechazado
    created_at     TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    score_total    INTEGER,
    -- Una postulación por cédula y vacante (así está en la base real de Neon)
    CONSTRAINT unica_postulacion UNIQUE (cedula, id_vacante)
);

CREATE TABLE IF NOT EXISTS resultado_analisis (
    id_resultado          SERIAL PRIMARY KEY,
    -- UNIQUE obligatorio: el código usa ON CONFLICT (id_postulante)
    id_postulante         INTEGER NOT NULL UNIQUE REFERENCES postulante (id_postulante) ON DELETE CASCADE,
    score_regulatorio     INTEGER,
    score_cv              INTEGER,
    score_total           INTEGER,
    licencia_tipo         VARCHAR(5),
    licencia_estado       VARCHAR(20),
    licencia_puntos       INTEGER,
    citaciones_pendientes INTEGER,
    deuda_pendiente       NUMERIC(10, 2),
    detalle_json          TEXT,    -- resultado completo: desglose, alertas, análisis del CV
    procesado_at          TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
