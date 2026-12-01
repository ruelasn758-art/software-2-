"""Exporta la base local (PostgreSQL o SQLite) a semilla/ para cargarla en Render.

Uso, desde la raiz del proyecto:  python database/exportar_semilla.py
Genera semilla/datos.json y copia las fotos de reportes, evidencias y DNI.
"""
import json
import shutil
import sys
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))
import app as sistema  # noqa: E402

DESTINO = RAIZ / "semilla"

# Solo las columnas que existen en el esquema SQLite de app.py.
TABLAS = {
    "areas": ["id", "codigo", "nombre", "dependencia"],
    "categorias": ["id", "codigo", "nombre", "tipo", "area_id"],
    "usuarios": ["id", "codigo", "rol", "usuario", "clave_hash", "nombre", "dni", "dni_foto", "telefono",
                 "direccion", "referencia", "estado", "area_id", "motivo", "creado_en", "verificado_en"],
    "reportes": ["id", "codigo", "foto", "lat", "lng", "descripcion", "estado", "ciudadano_nombre",
                 "ciudadano_contacto", "categoria_id", "area_id", "creado_en", "usuario_id",
                 "verificado_sitio", "operador_id", "referencia", "direccion_mapa"],
    "evidencias": ["id", "codigo", "fotografia", "fecha", "reporte_id"],
    "notificaciones": ["id", "codigo", "mensaje", "estado", "reporte_id", "creado_en"],
    "alertas": ["id", "usuario_id", "reporte_id", "mensaje", "leida", "creado_en"],
    "recuperaciones": ["id", "codigo", "usuario_id", "estado", "codigo_clave", "creado_en", "resuelto_en",
                       "correo_recuperacion", "nombre_solicitante"],
}


def valor(v):
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, bool):
        return int(v)
    return v


def main():
    datos = {}
    with sistema.app.app_context():
        db = sistema.get_db()
        for tabla, columnas in TABLAS.items():
            filas = db.execute(f"SELECT {', '.join(columnas)} FROM {tabla} ORDER BY id").fetchall()
            datos[tabla] = [{c: valor(f[c]) for c in columnas} for f in filas]
        datos["fotos_referencia"] = [
            {"reporte_id": f["reporte_id"], "fotografia": f["fotografia"]}
            for f in (
                db.execute("SELECT id_reporte AS reporte_id, ruta_archivo AS fotografia FROM public.archivo_reporte "
                           "WHERE descripcion='REFERENCIA' AND tipo_archivo='INCIDENCIA' ORDER BY id_archivo")
                if getattr(db, "postgres", False)
                else db.execute("SELECT reporte_id, fotografia FROM fotos_referencia ORDER BY id")
            ).fetchall()
        ]

    # El esquema SQLite exige codigo en usuarios.
    for u in datos["usuarios"]:
        if not u["codigo"]:
            u["codigo"] = f"US-HIST-{u['id']:04d}"

    if DESTINO.exists():
        shutil.rmtree(DESTINO)
    for sub in ("fotos", "evidencias", "dni"):
        (DESTINO / sub).mkdir(parents=True)
    copiar = {
        "fotos": {r["foto"] for r in datos["reportes"]} | {r["fotografia"] for r in datos["fotos_referencia"]},
        "evidencias": {e["fotografia"] for e in datos["evidencias"]},
        "dni": {u["dni_foto"] for u in datos["usuarios"] if u["dni_foto"]},
    }
    origen = {"fotos": sistema.UPLOAD_FOTOS, "evidencias": sistema.UPLOAD_EVIDENCIAS, "dni": sistema.UPLOAD_DNI}
    faltan = []
    for sub, nombres in copiar.items():
        for nombre in sorted(n for n in nombres if n):
            archivo = origen[sub] / nombre
            if archivo.exists():
                shutil.copy2(archivo, DESTINO / sub / nombre)
            else:
                faltan.append(f"{sub}/{nombre}")

    (DESTINO / "datos.json").write_text(json.dumps(datos, ensure_ascii=False, indent=1), encoding="utf-8")
    for tabla, filas in datos.items():
        print(f"{tabla}: {len(filas)}")
    if faltan:
        print("Archivos no encontrados:", ", ".join(faltan))


if __name__ == "__main__":
    main()
