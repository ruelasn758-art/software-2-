"""Validación del DNI con datos de RENIEC mediante un proveedor de API.

Arquitectura (para cambiar de proveedor sin tocar el resto del sistema):

    DniService ──usa──> DniProvider (interfaz)
                          ├─ HttpDniProvider  (apisnetpe, decolecta: misma forma, distinto mapeo de campos)
                          └─ MockDniProvider  (DNI ficticios para desarrollo, pruebas y la cuenta demo)

Configuración en variables de entorno (.env / Render):
    DNI_PROVIDER   apisnetpe | decolecta | mock   (vacío = sin validación automática)
    DNI_API_URL    URL base del proveedor (opcional; cada proveedor tiene una por defecto)
    DNI_API_TOKEN  token del proveedor. Solo se usa en el servidor: nunca llega al navegador
                   ni se escribe en registros.

La consulta siempre se hace desde el backend, con un tiempo de espera de 5 segundos, caché de 24 horas
y un límite de 5 consultas por minuto por IP y por usuario en POST /api/dni/validar.
Para no guardar datos de más, solo se conservan el DNI, los nombres y los apellidos.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import unicodedata
from dataclasses import dataclass
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

TIMEOUT_SEGUNDOS = 5
CACHE_SEGUNDOS = 24 * 3600
LIMITE_CONSULTAS, LIMITE_VENTANA = 5, 60
DNI_RE = re.compile(r"^\d{8}$")


# ---------------------------------------------------------------- datos y errores

@dataclass(frozen=True)
class DatosDni:
    dni: str
    nombres: str
    apellido_paterno: str
    apellido_materno: str

    @property
    def nombre_completo(self) -> str:
        return " ".join(p for p in (self.nombres, self.apellido_paterno, self.apellido_materno) if p)

    def publico(self) -> dict:
        return {"valido": True, "nombres": self.nombres, "apellido_paterno": self.apellido_paterno,
                "apellido_materno": self.apellido_materno}


class DniNoEncontrado(Exception):
    """El proveedor respondió que el DNI no existe."""


class DniError(Exception):
    """No se pudo saber si el DNI existe (sin configurar, token inválido, límite, proveedor caído...)."""

    def __init__(self, tipo: str, mensaje: str):
        super().__init__(mensaje)
        self.tipo = tipo  # no_configurado | token | limite | caido | respuesta


# ---------------------------------------------------------------- proveedores

class DniProvider:
    """Interfaz: cada proveedor devuelve DatosDni o lanza DniNoEncontrado / DniError."""
    nombre = "base"

    def consultar(self, dni: str) -> DatosDni:  # pragma: no cover - interfaz
        raise NotImplementedError


class HttpDniProvider(DniProvider):
    """Proveedor REST: GET <url>?numero=<dni> con Authorization: Bearer <token>."""

    def __init__(self, nombre: str, url: str, token: str, campos: dict):
        self.nombre, self.url, self._token, self.campos = nombre, url, token, campos

    def _url(self, dni: str) -> str:
        if "{dni}" in self.url:
            return self.url.replace("{dni}", dni)
        return f"{self.url}{'&' if '?' in self.url else '?'}{urlencode({'numero': dni})}"

    def consultar(self, dni: str) -> DatosDni:
        pedido = Request(self._url(dni), headers={
            "Authorization": f"Bearer {self._token}", "Accept": "application/json", "User-Agent": "PunoReporta/1.0"})
        try:
            with urlopen(pedido, timeout=TIMEOUT_SEGUNDOS) as respuesta:
                datos = json.loads(respuesta.read().decode("utf-8"))
        except HTTPError as error:
            if error.code in (404, 422):
                raise DniNoEncontrado(dni) from None
            if error.code in (401, 402, 403):
                raise DniError("token", "El token del proveedor de DNI no es válido o se agotó su plan.") from None
            if error.code == 429:
                raise DniError("limite", "El proveedor de DNI recibió demasiadas consultas.") from None
            raise DniError("caido", f"El proveedor de DNI respondió con un error ({error.code}).") from None
        except (URLError, TimeoutError, OSError):
            raise DniError("caido", "No se pudo conectar con el proveedor de DNI.") from None
        except ValueError:
            raise DniError("respuesta", "El proveedor de DNI devolvió una respuesta no válida.") from None
        return self.traducir(dni, datos)

    def traducir(self, dni: str, datos) -> DatosDni:
        if isinstance(datos, dict) and isinstance(datos.get("data"), dict):
            datos = datos["data"]
        if not isinstance(datos, dict):
            raise DniError("respuesta", "El proveedor de DNI devolvió una respuesta no válida.")

        def valor(clave: str) -> str:
            return re.sub(r"\s+", " ", str(datos.get(self.campos[clave]) or "")).strip().upper()

        nombres, paterno, materno = valor("nombres"), valor("paterno"), valor("materno")
        if not nombres or not paterno:  # algunos proveedores responden 200 con "success": false
            raise DniNoEncontrado(dni)
        return DatosDni(dni, nombres, paterno, materno)


class MockDniProvider(DniProvider):
    """DNI ficticios para desarrollo, pruebas y la cuenta demo (no consulta a nadie)."""
    nombre = "mock"
    REGISTROS = {
        "12345678": ("MARIA ELENA", "QUISPE", "MAMANI"),
        "87654321": ("JUAN CARLOS", "MAMANI", "CONDORI"),
        "45678912": ("ROSA", "CHOQUE", "APAZA"),
        "74185296": ("LUIS ALBERTO", "FLORES", "TICONA"),
    }
    DNI_CAIDO = "99999999"   # simula el proveedor caído
    DNI_LIMITE = "88888888"  # simula el límite del proveedor

    def consultar(self, dni: str) -> DatosDni:
        if dni == self.DNI_CAIDO:
            raise DniError("caido", "Proveedor de prueba caído (DNI 99999999).")
        if dni == self.DNI_LIMITE:
            raise DniError("limite", "Proveedor de prueba sin cupo (DNI 88888888).")
        if dni not in self.REGISTROS:
            raise DniNoEncontrado(dni)
        return DatosDni(dni, *self.REGISTROS[dni])


# Para agregar un proveedor nuevo basta con una entrada aquí (o una clase DniProvider propia).
PROVEEDORES = {
    "apisnetpe": ("https://api.apis.net.pe/v2/reniec/dni",
                  {"nombres": "nombres", "paterno": "apellidoPaterno", "materno": "apellidoMaterno"}),
    "decolecta": ("https://api.decolecta.com/v1/reniec/dni",
                  {"nombres": "first_name", "paterno": "first_last_name", "materno": "second_last_name"}),
}


def crear_proveedor(nombre: str | None = None) -> DniProvider | None:
    nombre = (nombre if nombre is not None else os.environ.get("DNI_PROVIDER", "")).strip().lower()
    if nombre == "mock":
        return MockDniProvider()
    if nombre in PROVEEDORES:
        token = os.environ.get("DNI_API_TOKEN", "").strip()
        if not token:
            return None
        url, campos = PROVEEDORES[nombre]
        return HttpDniProvider(nombre, os.environ.get("DNI_API_URL", "").strip() or url, token, campos)
    return None


# ---------------------------------------------------------------- servicio con caché

_cache: dict[tuple, tuple[float, DatosDni | None]] = {}
_cache_lock = threading.Lock()


class DniService:
    def __init__(self, proveedor: DniProvider | None):
        self.proveedor = proveedor

    @property
    def fuente(self) -> str | None:
        return self.proveedor.nombre if self.proveedor else None

    def consultar(self, dni: str) -> DatosDni:
        if not DNI_RE.match(dni or ""):
            raise ValueError("El DNI debe tener 8 dígitos numéricos.")
        if not self.proveedor:
            raise DniError("no_configurado", "La validación automática del DNI no está configurada.")
        clave = (self.proveedor.nombre, dni)
        ahora = time.monotonic()
        with _cache_lock:
            guardado = _cache.get(clave)
        if guardado and guardado[0] > ahora:
            if guardado[1] is None:
                raise DniNoEncontrado(dni)
            return guardado[1]
        try:
            datos = self.proveedor.consultar(dni)
        except DniNoEncontrado:
            with _cache_lock:
                _cache[clave] = (ahora + CACHE_SEGUNDOS, None)
            raise
        with _cache_lock:  # los errores del proveedor no se guardan: se reintenta en la próxima consulta
            _cache[clave] = (ahora + CACHE_SEGUNDOS, datos)
        return datos


def servicio(demo: bool = False) -> DniService:
    """La cuenta demo siempre usa el proveedor de prueba."""
    return DniService(MockDniProvider() if demo else crear_proveedor())


def limpiar_cache() -> None:
    with _cache_lock:
        _cache.clear()


# ---------------------------------------------------------------- comparación flexible de nombres

def normalizar(texto: str) -> str:
    texto = unicodedata.normalize("NFKD", texto or "")
    texto = "".join(c for c in texto if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", re.sub(r"[^A-Z ]", " ", texto.upper())).strip()


def nombres_coinciden(escrito: str, oficial) -> bool:
    """Sin tildes, mayúsculas ni orden: todas las palabras escritas (mínimo 2) deben estar en el nombre oficial."""
    oficial = oficial.nombre_completo if isinstance(oficial, DatosDni) else oficial
    palabras, oficiales = set(normalizar(escrito).split()), set(normalizar(oficial).split())
    return len(palabras) >= 2 and palabras <= oficiales


# ---------------------------------------------------------------- límite de consultas
# Se cuenta en la base de datos (limites.py) para que funcione con varios workers de gunicorn.


# ---------------------------------------------------------------- auditoría y endpoint

def auditar(db, dni: str, *, usuario_id=None, ip=None, origen: str, resultado: str, fuente=None) -> None:
    """Quién consultó qué DNI y cuándo (sin token ni datos devueltos)."""
    from datetime import datetime
    db.execute(
        "INSERT INTO auditoria_dni (dni, usuario_id, ip, origen, resultado, fuente, creado_en) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (dni[:8], usuario_id, (ip or "")[:64], origen, resultado, fuente, datetime.now().isoformat(timespec="seconds")),
    )


MENSAJES = {
    "formato": "El DNI debe tener 8 dígitos numéricos.",
    "no_encontrado": "No encontramos ese DNI en RENIEC. Revisa el número.",
    "no_configurado": "La verificación automática no está disponible. Escribe tus nombres y apellidos; "
                      "el administrador revisará tu DNI.",
    "pendiente": "No pudimos verificar tu DNI en este momento. Puedes continuar: escribe tus nombres y "
                 "apellidos y lo verificaremos más tarde.",
    "limite": "Hiciste demasiadas consultas de DNI. Espera un minuto e inténtalo otra vez.",
}

s = None


def instalar(sistema):
    global s
    s = sistema
    s.app.add_url_rule("/api/dni/validar", "api_dni_validar", validar, methods=["POST"])


def validar():
    from flask import jsonify, request, session
    import cuentas_extra

    datos = request.get_json(silent=True) or request.form
    dni = str(datos.get("dni", "")).strip()
    uid = session.get("usuario_id")
    ip = cuentas_extra.ip_cliente()

    def responder(cuerpo, codigo, resultado, fuente=None):
        if DNI_RE.match(dni):
            db = s.get_db()
            auditar(db, dni, usuario_id=uid, ip=ip, origen="api", resultado=resultado, fuente=fuente)
            db.commit()
        respuesta = jsonify(cuerpo)
        respuesta.status_code = codigo
        respuesta.headers["Cache-Control"] = "no-store"
        return respuesta

    import limites
    claves = [(("dni", "ip", ip), LIMITE_CONSULTAS)] + ([(("dni", "usuario", uid), LIMITE_CONSULTAS)] if uid else [])
    espera = limites.consumir(claves, LIMITE_VENTANA)
    if espera:
        respuesta = responder({"valido": None, "error": MENSAJES["limite"]}, 429, "limite_local")
        respuesta.headers["Retry-After"] = str(espera)
        return respuesta
    if not DNI_RE.match(dni):
        return responder({"valido": False, "error": MENSAJES["formato"]}, 400, "formato")
    srv = servicio(demo=bool(uid and cuentas_extra.es_demo(uid)))
    try:
        encontrado = srv.consultar(dni)
    except DniNoEncontrado:
        return responder({"valido": False, "error": MENSAJES["no_encontrado"]}, 404, "no_encontrado", srv.fuente)
    except DniError as error:
        clave = "no_configurado" if error.tipo == "no_configurado" else "pendiente"
        return responder({"valido": None, "pendiente": True, "error": MENSAJES[clave]}, 503, "error_" + error.tipo, srv.fuente)
    return responder(encontrado.publico(), 200, "encontrado", srv.fuente)


if __name__ == "__main__":
    # Reintento manual o desde un cron externo:  python dni_servicio.py
    import app as sistema
    import cuentas_extra
    with sistema.app.app_context():
        print(f"Cuentas verificadas en este reintento: {cuentas_extra.reintentar_verificaciones()}")
