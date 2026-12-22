"""Validación de la foto del DNI y compresión de las fotos subidas.

- validar_dni(): formato real (JPG/PNG/WEBP), máximo 5 MB, mínimo 800x500 px,
  detección de fotos muy oscuras o borrosas (varianza del Laplaciano) y,
  con OCR (OCR.space si hay OCR_SPACE_API_KEY, o Tesseract local), lectura
  del número y de los nombres para compararlos con el DNI escrito y con RENIEC.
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
OCR_SPACE_URL = "https://api.ocr.space/parse/image"
OCR_SPACE_MAX_BYTES = 1024 * 1024  # límite del plan gratuito de OCR.space
_ocr: bool | None = None


def _ocr_space_key() -> str:
    return os.environ.get("OCR_SPACE_API_KEY", "").strip()


def _tesseract_disponible() -> bool:
    try:
        import pytesseract
        pytesseract.get_tesseract_version()
        return True
    except Exception:
        return False


def ocr_disponible() -> bool:
    """True si hay OCR: OCR.space (OCR_SPACE_API_KEY, sirve en Render gratis) o Tesseract local."""
    global _ocr
    if _ocr is None:
        _ocr = bool(_ocr_space_key()) or _tesseract_disponible()
    return _ocr


def nombre_ocr() -> str:
    return "OCR.space" if _ocr_space_key() else "Tesseract"


def _jpeg_para_ocr(imagen) -> bytes:
    """JPEG de hasta 1600 px y menos de 1 MB (límite del plan gratuito de OCR.space)."""
    copia = imagen.convert("RGB")
    copia.thumbnail((1600, 1600))
    for calidad in (85, 75, 65, 55, 45):
        salida = io.BytesIO()
        copia.save(salida, "JPEG", quality=calidad, optimize=True)
        if salida.tell() <= OCR_SPACE_MAX_BYTES:
            break
    return salida.getvalue()


def _ocr_space(imagen) -> str | None:
    import base64
    import json
    from urllib.parse import urlencode
    from urllib.request import Request, urlopen
    datos = urlencode({
        "apikey": _ocr_space_key(),
        "base64Image": "data:image/jpeg;base64," + base64.b64encode(_jpeg_para_ocr(imagen)).decode(),
        "OCREngine": "2",  # el motor 2 lee mejor números y texto sobre fondos con trama, como el DNI
        "scale": "true",
        "detectOrientation": "true",
    }).encode()
    try:
        with urlopen(Request(OCR_SPACE_URL, data=datos), timeout=25) as resp:
            cuerpo = json.loads(resp.read().decode("utf-8"))
    except Exception as error:
        print(f"[ocr] OCR.space no respondió: {error}")
        return None
    if cuerpo.get("IsErroredOnProcessing") or not cuerpo.get("ParsedResults"):
        print(f"[ocr] OCR.space devolvió un error: {cuerpo.get('ErrorMessage')}")
        return None
    return "\n".join(r.get("ParsedText", "") for r in cuerpo["ParsedResults"])


def _tesseract(imagen) -> str | None:
    import pytesseract
    gris = imagen.convert("L")
    if gris.width < 1600:
        escala = 1600 / gris.width
        gris = gris.resize((1600, int(gris.height * escala)))
    try:
        return pytesseract.image_to_string(gris, config="--psm 11")
    except Exception:
        return None


def leer_ocr(imagen) -> str | None:
    """Texto de la foto del DNI; None si no hay OCR o si falló."""
    if not ocr_disponible():
        return None
    return _ocr_space(imagen) if _ocr_space_key() else _tesseract(imagen)


def numeros_dni(texto: str) -> list[str]:
    """Números de 8 dígitos del texto (une los separados por espacio, guion o punto)."""
    compacto = re.sub(r"(?<=\d)[ \-.](?=\d)", "", texto or "")
    return sorted(set(re.findall(r"(?<!\d)\d{8}(?!\d)", compacto)))


def leer_dni_ocr(imagen) -> list[str] | None:
    """Números de 8 dígitos leídos en la foto; None si OCR no está disponible."""
    texto = leer_ocr(imagen)
    return None if texto is None else numeros_dni(texto)


def comparar_nombres_ocr(texto: str, oficial) -> str:
    """coincide / no_coincide / ilegible: ¿aparecen en la foto los apellidos y el primer nombre de RENIEC?

    Tolera errores típicos del OCR (una letra mal leída) comparando palabra por palabra con difflib.
    """
    from difflib import SequenceMatcher
    from dni_servicio import normalizar
    palabras = [p for p in normalizar(texto).split() if len(p) >= 2]
    if len([p for p in palabras if len(p) >= 3]) < 3:
        return "ilegible"
    buscadas = normalizar(f"{oficial.apellido_paterno} {oficial.apellido_materno}").split()
    buscadas += normalizar(oficial.nombres).split()[:1]

    def aparece(palabra: str) -> bool:
        return any(p == palabra or (len(palabra) >= 4 and SequenceMatcher(None, p, palabra).ratio() >= 0.8)
                   for p in palabras)

    return "coincide" if buscadas and all(aparece(b) for b in buscadas) else "no_coincide"


def validar_dni(file_storage, dni: str = "", oficial=None) -> tuple[list[str], dict]:
    """Devuelve (errores, resultado).

    resultado['ocr']: el número de la foto frente al DNI escrito (coincide/no_coincide/ilegible/sin_ocr).
    resultado['ocr_nombre']: con `oficial` (datos de RENIEC), los nombres de la foto frente a RENIEC.
    """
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
    texto = leer_ocr(imagen)
    if texto is not None:
        numeros = numeros_dni(texto)
        resultado["ocr_numeros"] = numeros
        resultado["ocr"] = "coincide" if dni in numeros else ("no_coincide" if numeros else "ilegible")
        if oficial is not None:
            resultado["ocr_nombre"] = comparar_nombres_ocr(texto, oficial)
    elif ocr_disponible():
        resultado["ocr"] = "ilegible"  # el servicio de OCR falló: la cuenta irá a revisión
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
