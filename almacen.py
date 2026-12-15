"""Almacenamiento permanente para hostings con disco temporal (Render + Neon).

Cuando la aplicacion usa PostgreSQL, cada foto subida (incidencias, evidencias,
DNI y perfiles) se copia tambien en la tabla public.archivo_binario. Al arrancar,
restaurar_archivos() vuelve a escribir en disco las que falten, asi un reinicio
del servidor no borra las imagenes.

preparar_base() crea el esquema en una base PostgreSQL vacia (por ejemplo, una
base nueva de Neon) y carga la semilla del repositorio (semilla/).
"""
from __future__ import annotations

import json
import os
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

import database_backend

BASE = Path(__file__).resolve().parent

TABLA = """
CREATE TABLE IF NOT EXISTS public.archivo_binario (
    ruta TEXT PRIMARY KEY,
    datos BYTEA NOT NULL,
    actualizado TIMESTAMP NOT NULL DEFAULT now()
)"""


def activo() -> bool:
    """Solo en hostings configurados con DATABASE_URL (Render + Neon)."""
    return bool(os.environ.get("DATABASE_URL", "").strip()) and bool(database_backend.configuracion())


def clave_persistente() -> str | None:
    """Clave de sesión guardada en PostgreSQL, para cuando falta PUNO_SECRET_KEY en Render.

    Se genera una sola vez y se reutiliza en cada reinicio, así no se cierran las sesiones
    ni se invalidan los enlaces enviados. Devuelve None si no hay base PostgreSQL.
    """
    if not activo():
        return None
    import secrets
    with _conectar() as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS public.app_secreto (nombre TEXT PRIMARY KEY, valor TEXT NOT NULL)")
        conn.execute("INSERT INTO public.app_secreto (nombre, valor) VALUES ('sesion', %s) ON CONFLICT (nombre) DO NOTHING",
                     (secrets.token_urlsafe(48),))
        return conn.execute("SELECT valor FROM public.app_secreto WHERE nombre = 'sesion'").fetchone()[0]


def _conectar():
    import psycopg
    config = database_backend.configuracion()
    return psycopg.connect(**config) if config else None


def _relativa(ruta: Path) -> str | None:
    try:
        return Path(ruta).resolve().relative_to(BASE).as_posix()
    except ValueError:
        return None


def guardar(ruta: Path) -> None:
    """Copia un archivo recien guardado en la base, si se usa PostgreSQL."""
    rel = _relativa(ruta)
    if not rel or not activo():
        return
    with _conectar() as conn:
        conn.execute(
            "INSERT INTO public.archivo_binario(ruta, datos) VALUES (%s, %s) "
            "ON CONFLICT (ruta) DO UPDATE SET datos = EXCLUDED.datos, actualizado = now()",
            (rel, Path(ruta).read_bytes()),
        )


def borrar(ruta: Path) -> None:
    rel = _relativa(ruta)
    if not rel or not activo():
        return
    with _conectar() as conn:
        conn.execute("DELETE FROM public.archivo_binario WHERE ruta = %s", (rel,))


def restaurar_archivos() -> int:
    """Escribe en disco los archivos guardados en la base que falten."""
    if not activo():
        return 0
    restaurados = 0
    with _conectar() as conn:
        conn.execute(TABLA)
        rutas = [r[0] for r in conn.execute("SELECT ruta FROM public.archivo_binario").fetchall()]
        for rel in rutas:
            destino = (BASE / rel).resolve()
            if not destino.is_relative_to(BASE) or destino.exists():
                continue
            datos = conn.execute("SELECT datos FROM public.archivo_binario WHERE ruta = %s", (rel,)).fetchone()[0]
            destino.parent.mkdir(parents=True, exist_ok=True)
            destino.write_bytes(bytes(datos))
            restaurados += 1
    return restaurados


def _semilla_en_sqlite(sistema, render_app_cargar) -> Path:
    """Arma una base SQLite temporal con la semilla, para reutilizar el migrador."""
    ruta = Path(tempfile.mkdtemp()) / "semilla.db"
    anterior_backend, anterior_path = os.environ.get("PUNO_DB_BACKEND"), sistema.DB_PATH
    os.environ["PUNO_DB_BACKEND"] = "sqlite"
    sistema.DB_PATH = ruta
    try:
        sistema.init_db()
        with closing(sqlite3.connect(ruta)) as db:
            render_app_cargar(db)
    finally:
        sistema.DB_PATH = anterior_path
        if anterior_backend is None:
            os.environ.pop("PUNO_DB_BACKEND", None)
        else:
            os.environ["PUNO_DB_BACKEND"] = anterior_backend
    return ruta


def preparar_base(sistema, render_app_cargar) -> bool:
    """Crea el esquema y carga la semilla si la base PostgreSQL esta vacia.

    Devuelve True si la base se preparo ahora, False si ya tenia el esquema.
    """
    if not activo():
        return False
    import sys
    sys.path.insert(0, str(BASE / "database"))
    from migrar_postgres import migrar  # noqa: E402

    # El bloqueo de sesion se libera solo al cerrar la conexion.
    with _conectar() as conn:
        conn.execute("SELECT pg_advisory_lock(hashtext('puno-preparar-base'))")
        conn.commit()
        if conn.execute("SELECT to_regclass('public.usuario') IS NOT NULL").fetchone()[0]:
            conn.execute(TABLA)
            conn.commit()
            return False
        for archivo in sorted((BASE / "database").glob("[0-9]*.sql")):
            texto = archivo.read_text(encoding="utf-8-sig").strip()
            texto = texto.removeprefix("BEGIN;").removesuffix("COMMIT;")
            conn.execute(texto)
        conn.execute(TABLA)
        origen_ruta = _semilla_en_sqlite(sistema, render_app_cargar)
        with closing(sqlite3.connect(origen_ruta)) as origen:
            migrar(conn, origen)
        conn.commit()
    # Las fotos de la semilla quedan guardadas en la base.
    for carpeta in (sistema.UPLOAD_FOTOS, sistema.UPLOAD_EVIDENCIAS, sistema.UPLOAD_DNI):
        for foto in carpeta.glob("*"):
            if foto.is_file():
                guardar(foto)
    return True


if __name__ == "__main__":
    print(json.dumps({"configurado": bool(database_backend.configuracion())}))
