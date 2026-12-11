"""API REST de autenticación (ver API.md).

- Access token: JWT HS256 de 15 minutos (cabecera Authorization: Bearer ...).
- Refresh token: aleatorio, 7 días, guardado solo como huella SHA-256 y rotado en cada uso.
- Con "sesion": true (lo usa la propia web) también abre la sesión del navegador.
- El inicio de sesión tiene límite de intentos fallidos (cuentas_extra.autenticar).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from datetime import timedelta

from flask import flash, jsonify, request, session, url_for

import cuentas_extra

s = None
ACCESS_SEGUNDOS = 15 * 60
REFRESH_DIAS = 7


def instalar(sistema):
    global s
    s = sistema
    for ruta, nombre, vista in [
        ("/api/auth/login", "api_auth_login", login),
        ("/api/auth/register", "api_auth_register", registrar),
        ("/api/auth/refresh", "api_auth_refresh", refrescar),
        ("/api/auth/logout", "api_auth_logout", logout),
    ]:
        s.app.add_url_rule(ruta, nombre, vista, methods=["POST"])
    s.app.add_url_rule("/api/auth/me", "api_auth_me", yo, methods=["GET"])


# ---------------------------------------------------------------- JWT

def _b64(datos: bytes) -> str:
    return base64.urlsafe_b64encode(datos).rstrip(b"=").decode()


def _b64_decode(texto: str) -> bytes:
    return base64.urlsafe_b64decode(texto + "=" * (-len(texto) % 4))


def _clave() -> bytes:
    return hashlib.sha256((s.app.secret_key + ":puno-jwt-v1").encode()).digest()


def crear_jwt(fila) -> str:
    momento = int(time.time())
    cabecera = _b64(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
    datos = _b64(json.dumps({
        "sub": str(fila["id"]), "rol": fila["rol"], "usr": fila["usuario"], "typ": "access",
        "iat": momento, "exp": momento + ACCESS_SEGUNDOS, "jti": secrets.token_hex(8),
    }, separators=(",", ":")).encode())
    firma = _b64(hmac.new(_clave(), f"{cabecera}.{datos}".encode(), hashlib.sha256).digest())
    return f"{cabecera}.{datos}.{firma}"


def leer_jwt(token: str) -> dict | None:
    try:
        cabecera, datos, firma = token.split(".")
        esperado = _b64(hmac.new(_clave(), f"{cabecera}.{datos}".encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(esperado, firma):
            return None
        if json.loads(_b64_decode(cabecera)).get("alg") != "HS256":
            return None
        carga = json.loads(_b64_decode(datos))
    except (ValueError, TypeError, json.JSONDecodeError):
        return None
    if carga.get("typ") != "access" or int(carga.get("exp", 0)) < time.time():
        return None
    return carga


def usuario_del_token():
    cabecera = request.headers.get("Authorization", "")
    if not cabecera.startswith("Bearer "):
        return None
    carga = leer_jwt(cabecera[7:].strip())
    if not carga:
        return None
    fila = s.get_db().execute("SELECT * FROM usuarios WHERE id = ?", (int(carga["sub"]),)).fetchone()
    return fila if fila and fila["estado"] != "Suspendido" else None


# ---------------------------------------------------------------- respuestas

def _datos():
    return request.get_json(silent=True) or request.form


def _quiere_sesion(datos) -> bool:
    return str(datos.get("sesion", "")).lower() in ("1", "true", "si", "on")


def _perfil(fila) -> dict:
    return {
        "id": fila["id"], "usuario": fila["usuario"], "nombre": fila["nombre"], "rol": fila["rol"],
        "estado": fila["estado"], "correo_pendiente": cuentas_extra.correo_pendiente(fila["id"]),
        "demo": cuentas_extra.es_demo(fila["id"]),
    }


def emitir_tokens(fila) -> dict:
    refresh = cuentas_extra.crear_token(fila["id"], "refresh", timedelta(days=REFRESH_DIAS))
    return {
        "access_token": crear_jwt(fila), "token_type": "Bearer", "expires_in": ACCESS_SEGUNDOS,
        "refresh_token": refresh, "refresh_expires_in": REFRESH_DIAS * 86400, "usuario": _perfil(fila),
    }


def error(mensaje: str, codigo: int, **extra):
    respuesta = jsonify({"error": mensaje, **extra})
    respuesta.status_code = codigo
    if codigo == 429:
        respuesta.headers["Retry-After"] = str(cuentas_extra.VENTANA_SEGUNDOS)
    return respuesta


# ---------------------------------------------------------------- endpoints

def login():
    datos = _datos()
    fila, mensaje, codigo = cuentas_extra.autenticar(datos.get("usuario", ""), datos.get("clave", ""))
    if not fila:
        return error(mensaje, codigo)
    cuerpo = emitir_tokens(fila)
    if _quiere_sesion(datos):
        cuentas_extra.iniciar_sesion(fila)
        cuerpo["redirect"] = cuentas_extra.destino_seguro(datos.get("siguiente"))
    return jsonify(cuerpo)


def registrar():
    datos = request.form
    errores, uid = cuentas_extra.registrar_ciudadano(datos, request.files.get("dni_foto"))
    if errores:
        return error("Revisa los datos del registro.", 400, errores=errores)
    fila = s.get_db().execute("SELECT * FROM usuarios WHERE id = ?", (uid,)).fetchone()
    mensaje = cuentas_extra.mensaje_registro(uid)
    cuerpo = {**emitir_tokens(fila), "mensaje": mensaje}
    if _quiere_sesion(datos):
        session.clear()
        session["usuario_id"], session["rol"] = fila["id"], fila["rol"]
        flash(mensaje, "ok")
        cuerpo["redirect"] = url_for("perfil")
    respuesta = jsonify(cuerpo)
    respuesta.status_code = 201
    return respuesta


def refrescar():
    token = (_datos().get("refresh_token") or "").strip()
    uid = cuentas_extra.consumir_token(token, "refresh")
    fila = s.get_db().execute("SELECT * FROM usuarios WHERE id = ?", (uid,)).fetchone() if uid else None
    if not fila or fila["estado"] == "Suspendido":
        s.get_db().rollback()
        return error("Refresh token inválido o vencido. Inicia sesión otra vez.", 401)
    s.get_db().commit()
    return jsonify(emitir_tokens(fila))


def logout():
    token = (_datos().get("refresh_token") or "").strip()
    if token:
        cuentas_extra.consumir_token(token, "refresh")
        s.get_db().commit()
    session.clear()
    return jsonify({"ok": True, "redirect": url_for("index")})


def yo():
    fila = usuario_del_token()
    if not fila:
        return error("Token de acceso inválido o vencido.", 401)
    return jsonify(_perfil(fila))
