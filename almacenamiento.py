"""Almacenamiento de archivos subidos: local (disco + respaldo en PostgreSQL) o S3 compatible.

Interfaz común (Almacenamiento): guardar(ruta), leer(ruta), eliminar(ruta), url(ruta, expira).
La aplicación siempre escribe primero el archivo en disco (para validarlo, comprimirlo y crear miniaturas)
y luego llama a guardar(). El backend decide dónde queda el original permanente:

- local: el disco del servidor. Si hay DATABASE_URL, almacen.py también guarda una copia en PostgreSQL
  para restaurarla tras un reinicio de Render.
- s3: un bucket S3 compatible (Cloudflare R2, Supabase Storage, AWS S3...) a través de boto3 con endpoint_url.
  · DNI y fotos de perfil → S3_BUCKET_PRIVADO.
  · Fotos de reportes, miniaturas y evidencias → S3_BUCKET_PUBLICO.
  Ninguno se sirve directamente: la aplicación revisa los permisos y redirige a una URL firmada de corta duración.

Variables: ALMACENAMIENTO=local|s3, S3_ENDPOINT, S3_ACCESS_KEY, S3_SECRET_KEY, S3_BUCKET_PUBLICO,
S3_BUCKET_PRIVADO y S3_REGION (opcional, por defecto "auto").
"""
from __future__ import annotations

import mimetypes
import os
from pathlib import Path

import almacen

CARPETAS_PRIVADAS = {"dni", "perfiles"}
CARPETAS_PUBLICAS = {"fotos", "evidencias"}


class Almacenamiento:
    nombre = "base"
    remoto = False

    def guardar(self, ruta: Path) -> None:  # pragma: no cover - interfaz
        raise NotImplementedError

    def leer(self, ruta: Path) -> bytes | None:  # pragma: no cover - interfaz
        raise NotImplementedError

    def eliminar(self, ruta: Path) -> None:  # pragma: no cover - interfaz
        raise NotImplementedError

    def url(self, ruta: Path, expira: int = 300) -> str | None:
        """URL firmada para descargar el archivo; None si se sirve desde el disco local."""
        return None


class AlmacenamientoLocal(Almacenamiento):
    nombre = "local"

    def guardar(self, ruta: Path) -> None:
        almacen.guardar(ruta)

    def leer(self, ruta: Path) -> bytes | None:
        ruta = Path(ruta)
        return ruta.read_bytes() if ruta.exists() else None

    def eliminar(self, ruta: Path) -> None:
        Path(ruta).unlink(missing_ok=True)
        almacen.borrar(ruta)


class AlmacenamientoS3(Almacenamiento):
    nombre = "s3"
    remoto = True

    def __init__(self, cliente, bucket_publico: str, bucket_privado: str):
        self.cliente = cliente
        self.bucket_publico = bucket_publico
        self.bucket_privado = bucket_privado

    def ubicar(self, ruta: Path) -> tuple[str, str]:
        """(bucket, clave) según la carpeta: dni/x.jpg, perfiles/x.jpg, fotos/x.jpg, evidencias/x.jpg."""
        ruta = Path(ruta)
        carpeta = ruta.parent.name.lower()
        if carpeta in CARPETAS_PRIVADAS:
            return self.bucket_privado, f"{carpeta}/{ruta.name}"
        if carpeta in CARPETAS_PUBLICAS:
            return self.bucket_publico, f"{carpeta}/{ruta.name}"
        raise ValueError(f"Carpeta no permitida para el almacenamiento: {carpeta}")

    def guardar(self, ruta: Path) -> None:
        bucket, clave = self.ubicar(ruta)
        tipo = mimetypes.guess_type(str(ruta))[0] or "application/octet-stream"
        self.cliente.put_object(Bucket=bucket, Key=clave, Body=Path(ruta).read_bytes(), ContentType=tipo)

    def leer(self, ruta: Path) -> bytes | None:
        bucket, clave = self.ubicar(ruta)
        try:
            return self.cliente.get_object(Bucket=bucket, Key=clave)["Body"].read()
        except Exception as error:
            if _no_existe(error):
                return None
            raise

    def eliminar(self, ruta: Path) -> None:
        Path(ruta).unlink(missing_ok=True)
        bucket, clave = self.ubicar(ruta)
        self.cliente.delete_object(Bucket=bucket, Key=clave)

    def url(self, ruta: Path, expira: int = 300) -> str:
        bucket, clave = self.ubicar(ruta)
        return self.cliente.generate_presigned_url(
            "get_object", Params={"Bucket": bucket, "Key": clave}, ExpiresIn=expira)


def _no_existe(error) -> bool:
    codigo = str(getattr(error, "response", {}).get("Error", {}).get("Code", ""))
    return codigo in ("NoSuchKey", "404", "NotFound")


def crear_cliente_s3():
    import boto3
    from botocore.config import Config
    return boto3.client(
        "s3",
        endpoint_url=os.environ["S3_ENDPOINT"].strip(),
        aws_access_key_id=os.environ["S3_ACCESS_KEY"].strip(),
        aws_secret_access_key=os.environ["S3_SECRET_KEY"].strip(),
        region_name=os.environ.get("S3_REGION", "auto").strip() or "auto",
        config=Config(signature_version="s3v4", connect_timeout=10, read_timeout=30, retries={"max_attempts": 3}),
    )


_backend: Almacenamiento | None = None


def backend() -> Almacenamiento:
    """Backend configurado (se crea una sola vez)."""
    global _backend
    if _backend is None:
        if os.environ.get("ALMACENAMIENTO", "local").strip().lower() == "s3":
            faltan = [v for v in ("S3_ENDPOINT", "S3_ACCESS_KEY", "S3_SECRET_KEY", "S3_BUCKET_PRIVADO")
                      if not os.environ.get(v, "").strip()]
            if faltan:
                # No se detiene el sitio: se usa el disco (con copia en PostgreSQL) y queda el aviso en el log.
                print("[almacenamiento] AVISO: ALMACENAMIENTO=s3 requiere las variables: " + ", ".join(faltan)
                      + ". Se usa el almacenamiento local hasta configurarlas.", flush=True)
                _backend = AlmacenamientoLocal()
                return _backend
            privado = os.environ["S3_BUCKET_PRIVADO"].strip()
            _backend = AlmacenamientoS3(crear_cliente_s3(), os.environ.get("S3_BUCKET_PUBLICO", "").strip() or privado, privado)
        else:
            _backend = AlmacenamientoLocal()
    return _backend


def usar(nuevo: Almacenamiento | None) -> None:
    """Cambia el backend (pruebas o scripts)."""
    global _backend
    _backend = nuevo


def guardar(ruta: Path) -> None:
    backend().guardar(ruta)


def leer(ruta: Path) -> bytes | None:
    return backend().leer(ruta)


def eliminar(ruta: Path) -> None:
    backend().eliminar(ruta)


def url(ruta: Path, expira: int = 300) -> str | None:
    return backend().url(ruta, expira)
