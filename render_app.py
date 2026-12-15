"""Arranque de Puno Reporta en Render.

Con la variable DATABASE_URL (PostgreSQL de Neon), los datos y las fotos se
guardan de forma permanente: la primera vez se crea el esquema y se carga la
semilla; en cada arranque se restauran en disco las fotos guardadas en la base.

Sin DATABASE_URL, Render borra los archivos locales cada vez que la aplicacion
se reinicia o se duerme. Por eso, al arrancar con una base vacia, se cargan los
usuarios y el historial guardados en semilla/ (generados con
database/exportar_semilla.py): las cuentas conservan sus contrasenas originales.

Si no existe semilla/datos.json, se crea una base nueva y las claves de
"admin" y "operador" se toman de las variables de entorno CLAVE_ADMIN y
CLAVE_OPERADOR configuradas en Render.

Lo que se registre en Render se pierde al reiniciarse; vuelve el contenido
de semilla/.

Comando de inicio en Render:  gunicorn render_app:app --workers 1 --threads 4
"""
import json
import os
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

from werkzeug.security import generate_password_hash

# En producción la clave de sesión y de firma de tokens debe ser fija: si fuera al azar, cada reinicio
# cerraría las sesiones e invalidaría los enlaces y tokens ya enviados. Si falta PUNO_SECRET_KEY, la app
# usa una clave guardada en PostgreSQL (app.clave_sesion_local) en lugar de dejar el sitio sin actualizar.
if not os.environ.get("PUNO_SECRET_KEY", "").strip():
    print("[inicio] AVISO: falta PUNO_SECRET_KEY en Render (Environment). Genera una con: "
          "python -c \"import secrets; print(secrets.token_urlsafe(48))\"", flush=True)

import app as sistema  # noqa: E402

SEMILLA = Path(__file__).resolve().parent / "semilla"

# Orden de borrado e insercion respetando las claves foraneas.
ORDEN = ["areas", "categorias", "usuarios", "reportes", "fotos_referencia",
         "evidencias", "notificaciones", "alertas", "recuperaciones"]


def cargar_semilla(db) -> bool:
    archivo = SEMILLA / "datos.json"
    if not archivo.exists():
        return False
    if db.execute("SELECT COUNT(*) FROM reportes").fetchone()[0]:
        return True  # La base ya tiene datos; no se sobrescribe.
    datos = json.loads(archivo.read_text(encoding="utf-8"))
    db.execute("PRAGMA foreign_keys = OFF")
    for tabla in reversed(ORDEN):
        db.execute(f"DELETE FROM {tabla}")
    for tabla in ORDEN:
        for fila in datos.get(tabla, []):
            columnas = list(fila)
            db.execute(
                f"INSERT INTO {tabla} ({', '.join(columnas)}) VALUES ({', '.join('?' * len(columnas))})",
                [fila[c] for c in columnas],
            )
    db.commit()
    db.execute("PRAGMA foreign_keys = ON")
    destinos = {"fotos": sistema.UPLOAD_FOTOS, "evidencias": sistema.UPLOAD_EVIDENCIAS, "dni": sistema.UPLOAD_DNI}
    for sub, carpeta in destinos.items():
        carpeta.mkdir(parents=True, exist_ok=True)
        for foto in (SEMILLA / sub).glob("*"):
            if foto.is_file() and not (carpeta / foto.name).exists():
                shutil.copy2(foto, carpeta / foto.name)
    return True


import almacen

if almacen.activo():
    # Base permanente (Neon): se prepara solo la primera vez y luego se
    # recuperan en disco las fotos guardadas en la base.
    if almacen.preparar_base(sistema, cargar_semilla):
        print("Base PostgreSQL preparada con la semilla.", flush=True)
    print(f"Fotos restauradas desde la base: {almacen.restaurar_archivos()}", flush=True)

sistema.init_db()
sistema._db_ready = True

if not sistema.database_backend.configuracion():
    with closing(sqlite3.connect(sistema.DB_PATH)) as db:
        if not cargar_semilla(db):
            for usuario, variable in (("admin", "CLAVE_ADMIN"), ("operador", "CLAVE_OPERADOR")):
                clave = os.environ.get(variable, "").strip()
                if clave:
                    db.execute(
                        "UPDATE usuarios SET clave_hash = ? WHERE usuario = ?",
                        (generate_password_hash(clave), usuario),
                    )
            db.commit()

# Modo publico: Render ya sirve la pagina con HTTPS.
sistema.app.config.update(PUBLIC_TUNNEL=True, SESSION_COOKIE_SECURE=True)
app = sistema.app
