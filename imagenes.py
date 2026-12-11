"""Validación de la foto del DNI y compresión de las fotos subidas.

- validar_dni(): formato real (JPG/PNG/WEBP), máximo 5 MB, mínimo 800x500 px,
  detección de fotos muy oscuras o borrosas (varianza del Laplaciano) y,
  si Tesseract está instalado, lectura OCR de los 8 dígitos del DNI.
- optimizar_foto(): reduce y comprime las fotos de reportes y evidencias y
  genera una miniatura "min_<nombre>.jpg" para los listados.
"""
from __future__ import annotations

import io
import os
import re
from pathlib import Path

DNI_MAX_BYTES = 5 * 1024 * 1024
DNI_MIN_ANCHO, DNI_MIN_ALTO = 800, 500
FORMATOS = {"JPEG": "jpg", "PNG": "png", "WEBP": "webp"}
FOTO_MAX_LADO = 1600
MINI_LADO = 480
PREFIJO_MINI = "min_"


def _umbral(variable: str, defecto: float) -> float:
    try:
        return float(os.environ.get(variable, defecto))
    except ValueError:
        return defecto


def _abrir(datos: bytes):
    from PIL import Image, ImageOps
    imagen = Image.open(io.BytesIO(datos))
    imagen.load()
    formato = imagen.format
    return ImageOps.exif_transpose(imagen), formato


def medir_calidad(imagen) -> dict:
    """Brillo promedio (0-255) y nitidez (varianza del Laplaciano)."""
    from PIL import ImageFilter, ImageStat
    gris = imagen.convert("L")
    gris.thumbnail((1000, 1000))
    brillo = ImageStat.Stat(gris).mean[0]
    laplaciano = gris.filter(ImageFilter.Kernel((3, 3), [0, 1, 0, 1, -4, 1, 0, 1, 0], scale=1, offset=128))
    nitidez = ImageStat.Stat(laplaciano).var[0]
    return {"brillo": round(brillo, 1), "nitidez": round(nitidez, 1)}


PROPORCION_TARJETA = (1.4, 1.75)  # el DNI mide 85,6 x 54 mm (1,585)
_ocr: bool | None = None


def ocr_disponible() -> bool:
    """True si pytesseract y el programa Tesseract están instalados (se revisa una vez)."""
    global _ocr
    if _ocr is None:
        try:
            import pytesseract
            pytesseract.get_tesseract_version()
            _ocr = True
        except Exception:
            _ocr = False
    return _ocr


def leer_dni_ocr(imagen) -> list[str] | None:
    """Números de 8 dígitos leídos con Tesseract; None si OCR no está disponible."""
    if not ocr_disponible():
        return None
    import pytesseract
    gris = imagen.convert("L")
    if gris.width < 1600:
        escala = 1600 / gris.width
        gris = gris.resize((1600, int(gris.height * escala)))
    try:
        texto = pytesseract.image_to_string(gris, config="--psm 11")
    except Exception:
        return None
    compacto = re.sub(r"(?<=\d)[ \-.](?=\d)", "", texto)
    return sorted(set(re.findall(r"(?<!\d)\d{8}(?!\d)", compacto)))


def validar_dni(file_storage, dni: str = "") -> tuple[list[str], dict]:
    """Devuelve (errores, resultado). resultado['ocr']: coincide/no_coincide/ilegible/sin_ocr."""
    datos = file_storage.read()
    file_storage.stream.seek(0)
    resultado: dict = {"ocr": "sin_ocr"}
    if not datos:
        return ["Sube una foto nítida de tu DNI."], resultado
    if len(datos) > DNI_MAX_BYTES:
        return ["La foto del DNI pesa más de 5 MB. Toma otra foto o redúcela."], resultado
    try:
        imagen, formato = _abrir(datos)
    except Exception:
        return ["El archivo del DNI no es una imagen válida. Usa JPG, PNG o WEBP."], resultado
    if formato not in FORMATOS:
        return ["La foto del DNI debe ser JPG, PNG o WEBP."], resultado
    resultado["extension"] = FORMATOS[formato]
    ancho, alto = imagen.size
    if max(ancho, alto) < DNI_MIN_ANCHO or min(ancho, alto) < DNI_MIN_ALTO:
        return [f"La foto del DNI es muy pequeña ({ancho}x{alto} px). Debe medir al menos 800x500 px."], resultado
    if not ocr_disponible():
        # Sin OCR no se puede leer el número: al menos se exige que la foto tenga forma de tarjeta.
        proporcion = max(ancho, alto) / min(ancho, alto)
        resultado["proporcion"] = round(proporcion, 2)
        if not PROPORCION_TARJETA[0] <= proporcion <= PROPORCION_TARJETA[1]:
            return [f"La foto debe mostrar solo el DNI, recortado como tarjeta (proporción entre 1,4 y 1,75; "
                    f"la tuya es {proporcion:.2f}). Acércate o recorta los bordes."], resultado
    calidad = medir_calidad(imagen)
    resultado.update(calidad)
    errores = []
    if calidad["brillo"] < _umbral("DNI_MIN_BRILLO", 60):
        errores.append("La foto del DNI está muy oscura. Tómala con más luz.")
    elif calidad["brillo"] > _umbral("DNI_MAX_BRILLO", 245):
        errores.append("La foto del DNI tiene demasiado brillo o reflejo. Evita el flash directo.")
    if calidad["nitidez"] < _umbral("DNI_MIN_NITIDEZ", 60):
        errores.append("La foto del DNI está borrosa. Apoya el celular, enfoca y vuelve a tomarla.")
    if errores:
        return errores, resultado
    numeros = leer_dni_ocr(imagen)
    if numeros is not None:
        resultado["ocr_numeros"] = numeros
        resultado["ocr"] = "coincide" if dni in numeros else ("no_coincide" if numeros else "ilegible")
    return [], resultado


def nombre_miniatura(nombre: str) -> str:
    return PREFIJO_MINI + Path(nombre).stem + ".jpg"


def optimizar_foto(ruta: Path) -> Path:
    """Reduce y comprime la foto guardada; crea su miniatura. Devuelve la ruta final.

    Si el archivo no se puede abrir como imagen se deja tal cual.
    """
    try:
        imagen, formato = _abrir(ruta.read_bytes())
    except Exception:
        return ruta
    if imagen.mode not in ("RGB", "L"):
        fondo_blanco = imagen.convert("RGBA")
        from PIL import Image
        base = Image.new("RGB", fondo_blanco.size, (255, 255, 255))
        base.paste(fondo_blanco, mask=fondo_blanco.split()[-1])
        imagen = base
    else:
        imagen = imagen.convert("RGB")
    grande = imagen.copy()
    grande.thumbnail((FOTO_MAX_LADO, FOTO_MAX_LADO))
    destino = ruta.with_suffix(".jpg")
    buffer = io.BytesIO()
    grande.save(buffer, "JPEG", quality=82, optimize=True, progressive=True)
    # Solo se reemplaza si realmente ahorra espacio o cambia de formato.
    if destino != ruta or buffer.tell() < ruta.stat().st_size:
        destino.write_bytes(buffer.getvalue())
        if destino != ruta:
            ruta.unlink(missing_ok=True)
    mini = imagen.copy()
    mini.thumbnail((MINI_LADO, MINI_LADO))
    mini.save(destino.with_name(nombre_miniatura(destino.name)), "JPEG", quality=75, optimize=True)
    return destino
