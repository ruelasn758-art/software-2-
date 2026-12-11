"""Sube al bucket S3 (R2, Supabase...) los archivos que hoy están en el disco o en la base.

Uso (con las variables S3_* configuradas en .env o en el entorno):
    python migrar_archivos.py --simular   # solo muestra qué subiría
    python migrar_archivos.py             # sube DNI, fotos, miniaturas, evidencias y perfiles

Si la aplicación usa PostgreSQL con respaldo de archivos (almacen.py), primero se recuperan en disco los
archivos que falten. Es seguro repetirlo: vuelve a subir los mismos objetos con la misma clave.
"""
from __future__ import annotations

import argparse
import os
import sys


def carpetas(sistema):
    return [sistema.UPLOAD_DNI, sistema.UPLOAD_PERFILES, sistema.UPLOAD_FOTOS, sistema.UPLOAD_EVIDENCIAS]


def migrar(sistema, destino, simular: bool = False, salida=print) -> int:
    subidos = 0
    for carpeta in carpetas(sistema):
        if not carpeta.exists():
            continue
        for ruta in sorted(carpeta.iterdir()):
            if not ruta.is_file():
                continue
            bucket, clave = destino.ubicar(ruta)
            salida(f"{'(simulado) ' if simular else ''}{ruta.name} → {bucket}/{clave}")
            if not simular:
                destino.guardar(ruta)
            subidos += 1
    return subidos


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--simular", action="store_true", help="no sube nada, solo lista")
    args = parser.parse_args(argv)
    os.environ["ALMACENAMIENTO"] = "s3"
    import almacen
    import almacenamiento
    import app as sistema
    if almacen.activo():
        print(f"Archivos recuperados desde PostgreSQL: {almacen.restaurar_archivos()}")
    destino = almacenamiento.backend()
    total = migrar(sistema, destino, args.simular)
    print(f"{'Se subirían' if args.simular else 'Archivos subidos'}: {total}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
