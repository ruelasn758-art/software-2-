"""Cuentas: correo verificado, recuperación por correo, Google, demo y aprobación automática.

Los datos nuevos se guardan en tablas propias (cuenta_extra, token_cuenta) para no
alterar las tablas existentes ni las vistas de compatibilidad de PostgreSQL.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import secrets
import threading
import time
import unicodedata
from datetime import datetime, timedelta
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from flask import abort, flash, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

import almacenamiento
import dni_servicio
import imagenes
import limites
import recuperacion_correo
from dni_servicio import DniError, DniNoEncontrado

s = None  # módulo principal (app.py), asignado en instalar()

SQLITE_DDL = """
CREATE TABLE IF NOT EXISTS cuenta_extra (
    usuario_id INTEGER PRIMARY KEY REFERENCES usuarios(id),
    correo TEXT UNIQUE,
    correo_verificado_en TEXT,
    google_sub TEXT UNIQUE,
    es_demo INTEGER NOT NULL DEFAULT 0 CHECK (es_demo IN (0, 1)),
    dni_validacion TEXT,
    revision_motivo TEXT,
    creado_en TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS token_cuenta (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    usuario_id INTEGER NOT NULL REFERENCES usuarios(id),
    tipo TEXT NOT NULL CHECK (tipo IN ('verificar_correo', 'restablecer', 'refresh')),
    huella TEXT NOT NULL UNIQUE,
    expira_en TEXT NOT NULL,
    usado_en TEXT,
    creado_en TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS token_cuenta_usuario_idx ON token_cuenta(usuario_id, tipo);
CREATE TABLE IF NOT EXISTS ticket_soporte (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    codigo TEXT NOT NULL UNIQUE,
    usuario_id INTEGER REFERENCES usuarios(id),
    nombre TEXT NOT NULL,
    correo TEXT NOT NULL,
    asunto TEXT NOT NULL,
    mensaje TEXT NOT NULL,
    estado TEXT NOT NULL DEFAULT 'Abierto' CHECK (estado IN ('Abierto', 'Atendido')),
    creado_en TEXT NOT NULL,
    atendido_en TEXT
);
CREATE TABLE IF NOT EXISTS auditoria_dni (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dni TEXT NOT NULL,
    usuario_id INTEGER REFERENCES usuarios(id),
    ip TEXT,
    origen TEXT NOT NULL,
    resultado TEXT NOT NULL,
    fuente TEXT,
    creado_en TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS auditoria_dni_dni_idx ON auditoria_dni(dni);
CREATE TABLE IF NOT EXISTS limite_intento (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    clave TEXT NOT NULL,
    momento REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS limite_intento_clave_idx ON limite_intento(clave, momento);
CREATE TABLE IF NOT EXISTS tarea_estado (
    nombre TEXT PRIMARY KEY,
    bloqueado_hasta REAL,
    ultima_ejecucion TEXT,
    ultimo_origen TEXT,
    ultimo_resultado TEXT
);
"""

# Verificación con RENIEC (database/05_dni_reniec.sql): solo DNI, nombres y apellidos.
COLUMNAS_DNI = {
    "dni_verificado": "INTEGER NOT NULL DEFAULT 0",
    "fecha_verificacion": "TEXT",
    "fuente_verificacion": "TEXT",
    "nombres": "TEXT",
    "apellido_paterno": "TEXT",
    "apellido_materno": "TEXT",
    "consentimiento_en": "TEXT",
}

MIGRACIONES_PG = [
    ("04_mejoras.sql", "SELECT to_regclass('public.cuenta_extra') IS NULL OR to_regclass('public.token_cuenta') IS NULL "
                       "OR to_regclass('public.ticket_soporte') IS NULL"),
    ("05_dni_reniec.sql", "SELECT to_regclass('public.auditoria_dni') IS NULL OR NOT EXISTS (SELECT 1 FROM "
                          "information_schema.columns WHERE table_schema = 'public' AND table_name = 'cuenta_extra' "
                          "AND column_name = 'consentimiento_en')"),
    ("06_plan_gratuito.sql", "SELECT to_regclass('public.limite_intento') IS NULL OR to_regclass('public.tarea_estado') IS NULL"),
]

EMAIL_RE = re.compile(
    r"^(?=.{6,254}$)(?=.{1,64}@)[a-z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[a-z0-9!#$%&'*+/=?^_`{|}~-]+)*"
    r"@(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$"
)
VERIFICACION_HORAS = 24
RESTABLECER_MINUTOS = 30
_HASH_FALSO = generate_password_hash("puno-reporta-hash-de-relleno")


def instalar(sistema):
    global s
    s = sistema
    reglas = [
        ("/verificar-correo", "verificar_correo", verificar_correo, ["GET"]),
        ("/verificar-correo/reenviar", "reenviar_verificacion", reenviar_verificacion, ["POST"]),
        ("/restablecer", "restablecer", restablecer, ["GET", "POST"]),
        ("/auth/google", "google_inicio", google_inicio, ["GET"]),
        ("/auth/google/callback", "google_callback", google_callback, ["GET"]),
        ("/completar-perfil", "completar_perfil", completar_perfil, ["GET", "POST"]),
        ("/demo", "demo", entrar_demo, ["POST"]),
    ]
    for ruta, nombre, vista, metodos in reglas:
        s.app.add_url_rule(ruta, nombre, vista, methods=metodos)
    s.app.jinja_env.globals["google_activo"] = google_configurado


# ---------------------------------------------------------------- tablas

def asegurar_tablas_sqlite(db) -> None:
    db.executescript(SQLITE_DDL)
    existentes = {fila[1] for fila in db.execute("PRAGMA table_info(cuenta_extra)")}
    for columna, definicion in COLUMNAS_DNI.items():
        if columna not in existentes:
            db.execute(f"ALTER TABLE cuenta_extra ADD COLUMN {columna} {definicion}")


def asegurar_tablas_postgres(db) -> None:
    for archivo, falta in MIGRACIONES_PG:
        if not db.execute(falta).fetchone()[0]:
            continue
        sql = (s.BASE_DIR / "database" / archivo).read_text(encoding="utf-8-sig")
        try:
            db.raw.execute(sql)
            db.commit()
        except Exception as error:
            db.rollback()
            raise RuntimeError(
                f"Faltan los cambios de database/{archivo} y el usuario de la aplicación no puede aplicarlos. "
                "Ejecuta ese archivo con un usuario administrador de PostgreSQL."
            ) from error


# ---------------------------------------------------------------- utilidades

def ahora() -> str:
    return datetime.now().isoformat(timespec="seconds")


def huella(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def extra(uid):
    if not uid:
        return None
    return s.get_db().execute("SELECT * FROM cuenta_extra WHERE usuario_id = ?", (uid,)).fetchone()


def guardar_extra(uid: int, **campos) -> None:
    db = s.get_db()
    if extra(uid) is None:
        columnas = ["usuario_id", "creado_en", *campos]
        db.execute(
            f"INSERT INTO cuenta_extra ({', '.join(columnas)}) VALUES ({', '.join('?' * len(columnas))})",
            [uid, ahora(), *campos.values()],
        )
    elif campos:
        db.execute(
            f"UPDATE cuenta_extra SET {', '.join(c + ' = ?' for c in campos)} WHERE usuario_id = ?",
            [*campos.values(), uid],
        )


def es_demo(uid) -> bool:
    fila = extra(uid)
    return bool(fila and fila["es_demo"])


def correo_pendiente(uid) -> bool:
    """Cuentas nuevas con correo aún sin confirmar (las antiguas sin correo no se bloquean)."""
    fila = extra(uid)
    return bool(fila and fila["correo"] and not fila["correo_verificado_en"])


def origen() -> str:
    url = os.environ.get("PUBLIC_URL", "").strip().rstrip("/")
    if url:
        return url
    if s.app.config.get("PUBLIC_TUNNEL"):
        return "https://" + request.host
    return request.url_root.rstrip("/")


def normalizar(texto: str) -> str:
    texto = unicodedata.normalize("NFKD", texto or "")
    texto = "".join(c for c in texto if not unicodedata.combining(c))
    return re.sub(r"[^A-Z ]", " ", texto.upper()).strip()


# ---------------------------------------------------------------- correo

_mx_cache: dict[str, bool] = {}


def dominio_tiene_mx(dominio: str):
    """True/False según los registros MX; None si no se pudo consultar el DNS."""
    if dominio in _mx_cache:
        return _mx_cache[dominio]
    try:
        import dns.exception
        import dns.resolver
    except ImportError:
        return None
    try:
        respuesta = dns.resolver.resolve(dominio, "MX", lifetime=4)
        # Un MX nulo (".") significa que el dominio no acepta correo (RFC 7505).
        valido = any(str(r.exchange).strip(".") for r in respuesta)
    except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer, dns.resolver.NoNameservers):
        valido = False
    except (dns.exception.Timeout, dns.exception.DNSException, OSError):
        return None
    _mx_cache[dominio] = valido
    return valido


def validar_correo(correo: str) -> str | None:
    correo = (correo or "").strip().lower()
    if not EMAIL_RE.match(correo) or ".." in correo:
        return "Escribe un correo válido, por ejemplo nombre@gmail.com."
    dominio = correo.rsplit("@", 1)[1]
    if dominio_tiene_mx(dominio) is False:
        return f"El dominio «{dominio}» no recibe correos. Revisa que esté bien escrito."
    return None


def enviar(destino: str, asunto: str, cuerpo: str, *, registrar_local: bool = True) -> None:
    """Envía en segundo plano. Si el correo no está configurado, deja el mensaje en la consola del servidor."""
    local = not s.app.config.get("PUBLIC_TUNNEL")

    def tarea():
        try:
            recuperacion_correo.enviar_correo(destino, asunto, cuerpo)
        except Exception as error:  # SMTP no configurado o caído
            print(f"[correo] No se pudo enviar a {destino}: {error}", flush=True)
            if registrar_local or local:
                print(f"[correo] {asunto}\n{cuerpo}\n", flush=True)

    threading.Thread(target=tarea, daemon=True).start()


def crear_token(uid: int, tipo: str, duracion: timedelta) -> str:
    token = secrets.token_urlsafe(32)
    s.get_db().execute(
        "INSERT INTO token_cuenta (usuario_id, tipo, huella, expira_en, creado_en) VALUES (?, ?, ?, ?, ?)",
        (uid, tipo, huella(token), (datetime.now() + duracion).isoformat(timespec="seconds"), ahora()),
    )
    s.get_db().commit()
    return token


def token_vigente(token: str, tipo: str):
    if not token:
        return None
    return s.get_db().execute(
        "SELECT * FROM token_cuenta WHERE huella = ? AND tipo = ? AND usado_en IS NULL AND expira_en > ?",
        (huella(token), tipo, ahora()),
    ).fetchone()


def consumir_token(token: str, tipo: str):
    """Marca el token como usado de forma atómica y devuelve el id del usuario."""
    if not token:
        return None
    fila = s.get_db().execute(
        "UPDATE token_cuenta SET usado_en = ? WHERE huella = ? AND tipo = ? AND usado_en IS NULL AND expira_en > ? "
        "RETURNING usuario_id",
        (ahora(), huella(token), tipo, ahora()),
    ).fetchone()
    return fila[0] if fila else None


def enviar_verificacion(uid: int, correo: str) -> None:
    token = crear_token(uid, "verificar_correo", timedelta(hours=VERIFICACION_HORAS))
    enlace = origen() + url_for("verificar_correo", token=token)
    enviar(
        correo,
        "Confirma tu correo en Puno Reporta",
        "Gracias por registrarte en Puno Reporta.\n\n"
        f"Confirma tu correo con este enlace (vence en {VERIFICACION_HORAS} horas):\n{enlace}\n\n"
        "Hasta confirmarlo no podrás registrar reportes. Si no creaste esta cuenta, ignora este mensaje.",
    )


def verificar_correo():
    uid = consumir_token(request.args.get("token", ""), "verificar_correo")
    if not uid:
        s.get_db().rollback()
        return render_template(
            "cuenta_mensaje.html", titulo="Enlace no disponible",
            mensaje="El enlace venció o ya se usó. Ingresa a tu cuenta y pide uno nuevo desde «Mi cuenta».",
        ), 400
    guardar_extra(uid, correo_verificado_en=ahora())
    s.get_db().commit()
    aprobada = evaluar_aprobacion(uid)
    if aprobada:
        flash("Correo confirmado y DNI validado: tu cuenta ya puede registrar reportes.", "ok")
    else:
        flash("Correo confirmado. Tu DNI quedó en revisión; te avisaremos cuando se habilite tu cuenta.", "ok")
    return redirect(url_for("perfil") if session.get("usuario_id") == uid else url_for("ingresar"))


def reenviar_verificacion():
    recuperacion_correo.verificar_csrf()
    recuperacion_correo.limitar()
    uid = session.get("usuario_id")
    fila = extra(uid)
    if not uid or not fila or not correo_pendiente(uid):
        return redirect(url_for("perfil" if uid else "ingresar"))
    enviar_verificacion(uid, fila["correo"])
    flash(f"Te enviamos un nuevo enlace a {fila['correo']}. Revisa también Spam.", "ok")
    return redirect(url_for("perfil"))


# ---------------------------------------------------------------- recuperación por correo

def olvide_clave():
    if request.method == "POST":
        recuperacion_correo.verificar_csrf()
        recuperacion_correo.limitar()
        correo = (request.form.get("correo") or "").strip().lower()
        if EMAIL_RE.match(correo):
            fila = s.get_db().execute(
                "SELECT u.id, u.usuario, u.estado FROM usuarios u JOIN cuenta_extra ce ON ce.usuario_id = u.id "
                "WHERE ce.correo = ? AND ce.es_demo = 0",
                (correo,),
            ).fetchone()
            if fila and fila["estado"] != "Suspendido":
                token = crear_token(fila["id"], "restablecer", timedelta(minutes=RESTABLECER_MINUTOS))
                enlace = origen() + url_for("restablecer", token=token)
                enviar(
                    correo,
                    "Restablece tu contraseña de Puno Reporta",
                    f"Recibimos una solicitud para cambiar la contraseña de tu cuenta.\n\nTu usuario es: {fila['usuario']}\n\n"
                    f"Crea una nueva contraseña con este enlace. Vence en {RESTABLECER_MINUTOS} minutos y solo puede usarse una vez:\n"
                    f"{enlace}\n\nSi no fuiste tú, ignora este correo: tu contraseña no cambiará.",
                    registrar_local=False,
                )
        # El mensaje es el mismo exista o no la cuenta.
        flash("Si el correo pertenece a una cuenta, te enviamos un enlace para crear una nueva contraseña. "
              f"Revisa también Spam. El enlace vence en {RESTABLECER_MINUTOS} minutos.", "ok")
        return redirect(url_for("recuperar"))
    return render_template("olvide_clave.html")


def restablecer():
    token = request.values.get("token", "")

    def pagina(valido, codigo=200):
        respuesta = s.app.make_response((render_template("restablecer.html", valido=valido, token=token), codigo))
        respuesta.headers["Referrer-Policy"] = "no-referrer"
        respuesta.headers["Cache-Control"] = "no-store"
        return respuesta

    if not token_vigente(token, "restablecer"):
        return pagina(False, 400)
    if request.method == "POST":
        recuperacion_correo.verificar_csrf()
        recuperacion_correo.limitar()
        clave = request.form.get("clave", "")
        if not 8 <= len(clave) <= 256 or clave != request.form.get("clave2", ""):
            flash("Las contraseñas deben coincidir y tener entre 8 y 256 caracteres.", "error")
            return pagina(True, 400)
        db = s.get_db()
        uid = consumir_token(token, "restablecer")
        persona = db.execute("SELECT estado FROM usuarios WHERE id = ?", (uid,)).fetchone() if uid else None
        if not persona or persona["estado"] == "Suspendido" or es_demo(uid):
            db.rollback()
            return pagina(False, 400)
        db.execute("UPDATE usuarios SET clave_hash = ? WHERE id = ?", (generate_password_hash(clave), uid))
        # Se anulan otros enlaces y las sesiones de la API abiertas con la clave anterior.
        db.execute(
            "UPDATE token_cuenta SET usado_en = ? WHERE usuario_id = ? AND tipo IN ('restablecer', 'refresh') AND usado_en IS NULL",
            (ahora(), uid),
        )
        if correo_pendiente(uid):  # Usar el enlace demuestra que el correo es suyo.
            guardar_extra(uid, correo_verificado_en=ahora())
        db.commit()
        evaluar_aprobacion(uid)
        session.clear()
        flash("Contraseña actualizada. Ya puedes ingresar.", "ok")
        return redirect(url_for("ingresar"))
    return pagina(True)


# ---------------------------------------------------------------- límite de intentos de inicio de sesión

VENTANA_SEGUNDOS = 900
MAX_FALLOS_USUARIO = 5
MAX_FALLOS_IP = 20
# Los fallos se cuentan en la tabla limite_intento (limites.py): funciona con varios workers.


def ip_cliente() -> str:
    if s.app.config.get("PUBLIC_TUNNEL"):
        for cabecera in ("CF-Connecting-IP", "True-Client-IP"):
            if request.headers.get(cabecera):
                return request.headers[cabecera].strip()
        reenviado = request.headers.get("X-Forwarded-For", "")
        if reenviado:
            return reenviado.split(",")[0].strip()
    return request.remote_addr or "?"


def _claves(usuario: str):
    ip = ip_cliente()
    return [(("login", "u", ip, usuario), MAX_FALLOS_USUARIO), (("login", "ip", ip), MAX_FALLOS_IP)]


def segundos_bloqueo(usuario: str) -> int:
    for clave, maximo in _claves(usuario):
        restante = limites.espera(clave, maximo, VENTANA_SEGUNDOS)
        if restante:
            return restante
    return 0


def registrar_fallo(usuario: str) -> None:
    limites.registrar(*(clave for clave, _ in _claves(usuario)))


def autenticar(usuario: str, clave: str):
    """Comprueba credenciales con límite de intentos. Devuelve (fila, error, código HTTP)."""
    usuario = (usuario or "").strip().lower()
    espera = segundos_bloqueo(usuario)
    if espera:
        return None, f"Demasiados intentos fallidos. Espera {math.ceil(espera / 60)} minutos e inténtalo de nuevo.", 429
    fila = s.get_db().execute("SELECT * FROM usuarios WHERE usuario = ?", (usuario,)).fetchone()
    if not fila:
        check_password_hash(_HASH_FALSO, clave or "")  # mismo tiempo de respuesta
    if not fila or not check_password_hash(fila["clave_hash"], clave or "") or es_demo(fila["id"]):
        registrar_fallo(usuario)
        return None, "Usuario o contraseña incorrectos.", 401
    if fila["estado"] == "Suspendido":
        return None, "Tu cuenta está suspendida. Habla con la municipalidad.", 403
    limites.limpiar_clave(_claves(usuario)[0][0])
    return fila, None, 200


def iniciar_sesion(fila) -> None:
    session.clear()
    session["usuario_id"] = fila["id"]
    session["rol"] = fila["rol"]
    if correo_pendiente(fila["id"]):
        flash("Confirma tu correo con el enlace que te enviamos para poder reportar.", "ok")
    elif fila["estado"] == "Pendiente":
        flash("Tu cuenta está en revisión. Un administrador validará tu DNI.", "ok")
    elif fila["estado"] == "Rechazado":
        flash("Tu verificación fue rechazada. Revisa el motivo en tu perfil.", "error")
    else:
        flash(f"Bienvenido, {fila['nombre']}.", "ok")


def destino_seguro(destino: str | None) -> str:
    if destino and destino.startswith("/") and not destino.startswith("//") and "\\" not in destino:
        return destino
    return url_for("inicio_segun_rol")


# ---------------------------------------------------------------- validación automática del DNI (RENIEC)

def evaluar_aprobacion(uid: int) -> bool:
    """Con DNI verificado en RENIEC y correo confirmado, la cuenta se aprueba sola; si no, va a la cola del admin."""
    db = s.get_db()
    persona = db.execute("SELECT rol, estado FROM usuarios WHERE id = ?", (uid,)).fetchone()
    fila = extra(uid)
    if not persona or persona["rol"] != "ciudadano" or persona["estado"] != "Pendiente":
        return False
    if not fila or not fila["correo_verificado_en"]:
        return False
    validacion = json.loads(fila["dni_validacion"] or "{}")
    reniec = validacion.get("reniec")
    if validacion.get("ocr") == "no_coincide":
        motivo = "El número leído en la foto del DNI no coincide con el DNI escrito."
    elif validacion.get("ocr_nombre") == "no_coincide":
        motivo = "Los nombres leídos en la foto del DNI no coinciden con los registrados en RENIEC."
    elif validacion.get("ocr") == "ilegible" and validacion.get("ocr_nombre") != "coincide":
        motivo = "No se pudo leer la foto del DNI para compararla con RENIEC: revísala a mano."
    elif validacion.get("google") == "no_coincide":
        motivo = "El nombre de la cuenta de Google no coincide con el registrado en RENIEC."
    elif fila["dni_verificado"] and fila["fuente_verificacion"] == "mock" and not fila["es_demo"]:
        # El proveedor de prueba nunca debe aprobar cuentas reales.
        motivo = "DNI verificado con el proveedor de prueba (mock): revísalo a mano antes de aprobar."
    elif fila["dni_verificado"]:
        db.execute("UPDATE usuarios SET estado = 'Verificado', verificado_en = ?, motivo = NULL WHERE id = ?", (ahora(), uid))
        guardar_extra(uid, revision_motivo=None)
        db.commit()
        return True
    elif reniec == "no_coincide":
        motivo = "Los nombres escritos no coinciden con los registrados en RENIEC."
    elif reniec == "no_encontrado":
        motivo = "El DNI no figura en RENIEC."
    else:
        motivo = ("El DNI aún no se pudo verificar con RENIEC (servicio no disponible o no configurado). "
                  "Se reintentará automáticamente.")
    guardar_extra(uid, revision_motivo=motivo)
    db.commit()
    return False


def reintentar_verificaciones(limite: int = 25) -> int:
    """Tarea programada: vuelve a consultar los DNI que quedaron pendientes porque el proveedor falló."""
    db = s.get_db()
    srv = dni_servicio.servicio()
    if not srv.proveedor:
        return 0
    filas = db.execute(
        "SELECT u.id, u.dni, u.nombre, ce.dni_validacion FROM usuarios u JOIN cuenta_extra ce ON ce.usuario_id = u.id "
        "WHERE u.rol = 'ciudadano' AND u.estado = 'Pendiente' AND ce.dni_verificado = 0 AND ce.es_demo = 0 "
        "AND u.dni IS NOT NULL ORDER BY u.id LIMIT ?", (limite * 4,)
    ).fetchall()
    verificadas = revisadas = 0
    for persona in filas:
        validacion = json.loads(persona["dni_validacion"] or "{}")
        if validacion.get("reniec") not in ("pendiente", "no_disponible") or revisadas >= limite:
            continue
        revisadas += 1
        try:
            oficial = srv.consultar(persona["dni"])
            resultado = "encontrado"
        except DniNoEncontrado:
            oficial, resultado = None, "no_encontrado"
        except (DniError, ValueError) as error:
            dni_servicio.auditar(db, persona["dni"], ip="sistema", origen="reintento",
                                 resultado="error_" + getattr(error, "tipo", "formato"), fuente=srv.fuente)
            db.commit()
            break  # proveedor caído: se intentará en la próxima vuelta
        dni_servicio.auditar(db, persona["dni"], ip="sistema", origen="reintento", resultado=resultado, fuente=srv.fuente)
        if oficial and dni_servicio.nombres_coinciden(persona["nombre"], oficial):
            validacion["reniec"] = "coincide"
            guardar_extra(persona["id"], dni_verificado=1, fecha_verificacion=ahora(), fuente_verificacion=srv.fuente,
                          nombres=oficial.nombres, apellido_paterno=oficial.apellido_paterno,
                          apellido_materno=oficial.apellido_materno, dni_validacion=json.dumps(validacion))
        else:
            validacion["reniec"] = "no_coincide" if oficial else "no_encontrado"
            guardar_extra(persona["id"], dni_validacion=json.dumps(validacion))
        db.commit()
        verificadas += evaluar_aprobacion(persona["id"])
    return verificadas


# ---------------------------------------------------------------- registro de ciudadanos

def guardar_dni(file_storage, extension: str) -> str:
    """Guarda la foto fuera de static/ con un nombre aleatorio."""
    nombre = f"{secrets.token_hex(16)}.{extension}"
    s.UPLOAD_DNI.mkdir(parents=True, exist_ok=True)
    file_storage.save(s.UPLOAD_DNI / nombre)
    almacenamiento.guardar(s.UPLOAD_DNI / nombre)
    return nombre


def registrar_ciudadano(form, dni_foto, *, google: dict | None = None):
    """Valida y crea la cuenta. Devuelve (errores, id del usuario).

    El DNI se consulta en RENIEC (dni_servicio). Si existe, el nombre oficial reemplaza al escrito; si no existe,
    no se permite el registro; si el proveedor falla, la cuenta se crea "pendiente de verificación".
    """
    usuario = (form.get("usuario") or "").strip().lower()
    dni = (form.get("dni") or "").strip()
    telefono = (form.get("telefono") or "").strip()
    direccion = (form.get("direccion") or "").strip()
    referencia = (form.get("referencia") or "").strip()
    partes = {c: re.sub(r"\s+", " ", (form.get(c) or "")).strip()[:100] for c in ("nombres", "apellido_paterno", "apellido_materno")}
    nombre = (re.sub(r"\s+", " ", (form.get("nombre") or "").strip()) or " ".join(v for v in partes.values() if v)
              or (google or {}).get("nombre", "").strip())
    errores: list[str] = []
    if str(form.get("consentimiento", "")).lower() not in ("1", "on", "si", "true"):
        errores.append("Debes aceptar el tratamiento de tus datos personales (Ley N.° 29733) para crear la cuenta.")
    if len(usuario) < 4 or " " in usuario:
        errores.append("El usuario debe tener al menos 4 caracteres, sin espacios.")
    if not s.DNI_RE.match(dni):
        errores.append("El DNI debe tener 8 dígitos.")
    if not s.CEL_RE.match(telefono):
        errores.append("El celular debe tener 9 dígitos y empezar con 9.")
    if len(direccion) < 8:
        errores.append("Indica tu dirección de vivienda en Puno.")
    if google:
        correo = google["correo"]
        clave = secrets.token_urlsafe(32)
    else:
        correo = (form.get("correo") or "").strip().lower()
        clave = form.get("clave") or ""
        error_correo = validar_correo(correo)
        if error_correo:
            errores.append(error_correo)
        if len(clave) < 6:
            errores.append("La contraseña debe tener al menos 6 caracteres.")
        if clave != (form.get("clave2") or ""):
            errores.append("Las contraseñas no coinciden.")

    # Consulta a RENIEC mediante el proveedor configurado (con caché de 24 h).
    srv = dni_servicio.servicio()
    oficial, estado_reniec = None, "no_disponible"
    if s.DNI_RE.match(dni):
        try:
            oficial, estado_reniec = srv.consultar(dni), "coincide"
        except DniNoEncontrado:
            estado_reniec = "no_encontrado"
            errores.append(dni_servicio.MENSAJES["no_encontrado"])
        except DniError as error:
            estado_reniec = "no_disponible" if error.tipo == "no_configurado" else "pendiente"
    if oficial:
        nombre = oficial.nombre_completo
        partes = {"nombres": oficial.nombres, "apellido_paterno": oficial.apellido_paterno,
                  "apellido_materno": oficial.apellido_materno}
    elif len(nombre) < 5 or len(nombre.split()) < 2:
        errores.append("Escribe tus nombres y apellidos completos.")

    validacion: dict = {}
    if not dni_foto or not dni_foto.filename:
        dni_foto = None  # la foto es opcional: basta el número de DNI validado con RENIEC
        validacion["foto"] = "sin_foto"
    elif not s.allowed_file(dni_foto.filename):
        errores.append("La foto del DNI debe ser JPG, PNG o WEBP.")
    else:
        # Con OCR, el número y los nombres de la foto se comparan con el DNI escrito y con RENIEC.
        errores_foto, validacion = imagenes.validar_dni(dni_foto, dni, oficial)
        errores.extend(errores_foto)
    db = s.get_db()
    if db.execute("SELECT id FROM usuarios WHERE usuario = ?", (usuario,)).fetchone():
        errores.append("Ese nombre de usuario ya existe.")
    if db.execute("SELECT id FROM usuarios WHERE dni = ?", (dni,)).fetchone():
        errores.append("Ese DNI ya está registrado.")
    if correo and db.execute("SELECT usuario_id FROM cuenta_extra WHERE correo = ?", (correo,)).fetchone():
        errores.append("Ese correo ya está registrado. Si es tuyo, usa «¿Olvidaste tu contraseña?».")
    if errores:
        if estado_reniec in ("coincide", "no_encontrado"):
            dni_servicio.auditar(db, dni, ip=ip_cliente(), origen="registro",
                                 resultado="encontrado" if oficial else "no_encontrado", fuente=srv.fuente)
            db.commit()
        return errores, None

    validacion["reniec"] = estado_reniec
    if google and oficial and google.get("nombre"):
        # Comparación flexible: sin tildes, mayúsculas ni orden de las palabras.
        validacion["google"] = "coincide" if dni_servicio.nombres_coinciden(google["nombre"], oficial) else "no_coincide"
    archivo = guardar_dni(dni_foto, validacion.pop("extension", "jpg")) if dni_foto else None
    db.execute(
        """
        INSERT INTO usuarios (
            codigo, rol, usuario, clave_hash, nombre, dni, dni_foto, telefono,
            direccion, referencia, estado, creado_en
        ) VALUES (?, 'ciudadano', ?, ?, ?, ?, ?, ?, ?, ?, 'Pendiente', ?)
        """,
        (s.siguiente_codigo("US", "usuarios"), usuario, generate_password_hash(clave), nombre[:120], dni, archivo,
         telefono, direccion, referencia, ahora()),
    )
    uid = db.execute("SELECT id FROM usuarios WHERE usuario = ?", (usuario,)).fetchone()["id"]
    guardar_extra(
        uid,
        correo=correo,
        correo_verificado_en=ahora() if google else None,
        google_sub=google["sub"] if google else None,
        dni_validacion=json.dumps(validacion),
        dni_verificado=1 if oficial else 0,
        fecha_verificacion=ahora() if oficial else None,
        fuente_verificacion=srv.fuente if oficial else None,
        consentimiento_en=ahora(),
        **{c: (v or None) for c, v in partes.items()},
    )
    if estado_reniec != "no_disponible":
        dni_servicio.auditar(db, dni, usuario_id=uid, ip=ip_cliente(), origen="registro",
                             resultado="encontrado" if oficial else "error_proveedor", fuente=srv.fuente)
    db.commit()
    if google:
        evaluar_aprobacion(uid)
    else:
        enviar_verificacion(uid, correo)
    return [], uid


def mensaje_registro(uid: int) -> str:
    persona = s.get_db().execute("SELECT estado FROM usuarios WHERE id = ?", (uid,)).fetchone()
    if correo_pendiente(uid):
        return "Cuenta creada. Te enviamos un enlace para confirmar tu correo: ábrelo para poder reportar."
    if persona and persona["estado"] == "Verificado":
        return "Cuenta creada y verificada automáticamente. Ya puedes reportar."
    return "Cuenta creada. Tu DNI quedó en revisión del administrador antes de habilitar los reportes."


# ---------------------------------------------------------------- Google (OAuth 2.0)

def google_configurado() -> bool:
    return bool(os.environ.get("GOOGLE_CLIENT_ID", "").strip() and os.environ.get("GOOGLE_CLIENT_SECRET", "").strip())


def _json(url: str, datos: dict | None = None, token: str | None = None) -> dict:
    cuerpo = urlencode(datos).encode() if datos else None
    cabeceras = {"Accept": "application/json"}
    if token:
        cabeceras["Authorization"] = f"Bearer {token}"
    with urlopen(Request(url, data=cuerpo, headers=cabeceras), timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8"))


def google_inicio():
    if not google_configurado():
        flash("El acceso con Google aún no está configurado en este servidor.", "error")
        return redirect(url_for("ingresar"))
    estado = secrets.token_urlsafe(24)
    session["google_estado"] = estado
    parametros = {
        "client_id": os.environ["GOOGLE_CLIENT_ID"].strip(),
        "redirect_uri": origen() + url_for("google_callback"),
        "response_type": "code",
        "scope": "openid email profile",
        "state": estado,
        "prompt": "select_account",
    }
    return redirect("https://accounts.google.com/o/oauth2/v2/auth?" + urlencode(parametros))


def google_callback():
    estado = session.pop("google_estado", None)
    codigo = request.args.get("code")
    if not google_configurado() or not estado or not codigo or not secrets.compare_digest(estado, request.args.get("state", "")):
        flash("No se pudo completar el acceso con Google. Inténtalo otra vez.", "error")
        return redirect(url_for("ingresar"))
    try:
        tokens = _json("https://oauth2.googleapis.com/token", {
            "code": codigo,
            "client_id": os.environ["GOOGLE_CLIENT_ID"].strip(),
            "client_secret": os.environ["GOOGLE_CLIENT_SECRET"].strip(),
            "redirect_uri": origen() + url_for("google_callback"),
            "grant_type": "authorization_code",
        })
        info = _json("https://openidconnect.googleapis.com/v1/userinfo", token=tokens["access_token"])
    except Exception:
        flash("Google no respondió. Inténtalo otra vez en unos minutos.", "error")
        return redirect(url_for("ingresar"))
    if not info.get("sub") or not info.get("email") or not info.get("email_verified"):
        flash("Tu cuenta de Google no tiene un correo verificado.", "error")
        return redirect(url_for("ingresar"))
    correo = info["email"].strip().lower()
    db = s.get_db()
    fila = db.execute(
        "SELECT u.* FROM usuarios u JOIN cuenta_extra ce ON ce.usuario_id = u.id WHERE ce.google_sub = ?", (info["sub"],)
    ).fetchone()
    if not fila:
        fila = db.execute(
            "SELECT u.* FROM usuarios u JOIN cuenta_extra ce ON ce.usuario_id = u.id "
            "WHERE ce.correo = ? AND ce.correo_verificado_en IS NOT NULL AND ce.es_demo = 0", (correo,)
        ).fetchone()
        if fila:
            guardar_extra(fila["id"], google_sub=info["sub"])
            db.commit()
    if fila:
        if fila["estado"] == "Suspendido":
            flash("Tu cuenta está suspendida. Habla con la municipalidad.", "error")
            return redirect(url_for("ingresar"))
        iniciar_sesion(fila)
        return redirect(url_for("inicio_segun_rol"))
    session["google_pendiente"] = {"sub": info["sub"], "correo": correo, "nombre": info.get("name", "")}
    return redirect(url_for("completar_perfil"))


def completar_perfil():
    pendiente = session.get("google_pendiente")
    if not pendiente:
        return redirect(url_for("ingresar"))
    if request.method == "POST":
        recuperacion_correo.verificar_csrf()
        errores, uid = registrar_ciudadano(request.form, request.files.get("dni_foto"), google=pendiente)
        if errores:
            for error in errores:
                flash(error, "error")
            return render_template("completar_perfil.html", pendiente=pendiente), 400
        fila = s.get_db().execute("SELECT * FROM usuarios WHERE id = ?", (uid,)).fetchone()
        session.clear()
        session["usuario_id"], session["rol"] = fila["id"], fila["rol"]
        flash(mensaje_registro(uid), "ok")
        return redirect(url_for("perfil"))
    return render_template("completar_perfil.html", pendiente=pendiente)


# ---------------------------------------------------------------- cuenta de demostración

def entrar_demo():
    recuperacion_correo.verificar_csrf()
    db = s.get_db()
    fila = db.execute(
        "SELECT u.* FROM usuarios u JOIN cuenta_extra ce ON ce.usuario_id = u.id WHERE ce.es_demo = 1 ORDER BY u.id LIMIT 1"
    ).fetchone()
    if not fila:
        usuario = "demo"
        if db.execute("SELECT id FROM usuarios WHERE usuario = ?", (usuario,)).fetchone():
            usuario = f"demo-{secrets.token_hex(3)}"
        db.execute(
            """
            INSERT INTO usuarios (codigo, rol, usuario, clave_hash, nombre, telefono, direccion, estado, creado_en, verificado_en)
            VALUES (?, 'ciudadano', ?, ?, 'Visitante demo', '900000000', 'Modo demostración', 'Verificado', ?, ?)
            """,
            (s.siguiente_codigo("US", "usuarios"), usuario, generate_password_hash(secrets.token_urlsafe(32)), ahora(), ahora()),
        )
        fila = db.execute("SELECT * FROM usuarios WHERE usuario = ?", (usuario,)).fetchone()
        guardar_extra(fila["id"], es_demo=1)
        db.commit()
    session.clear()
    session["usuario_id"], session["rol"] = fila["id"], fila["rol"]
    flash("Estás en el modo demo: puedes probar todo. Tus reportes no aparecen en el mapa público "
          "ni llegan a las entidades, y se borran solos en 24 horas.", "ok")
    return redirect(url_for("index"))


def limpiar_demo(horas: int = 24) -> int:
    db = s.get_db()
    postgres = getattr(db, "postgres", False)
    if postgres:
        filas = db.execute(
            "SELECT r.id_reporte AS id FROM public.reporte r JOIN public.cuenta_extra ce ON ce.usuario_id = r.id_usuario "
            "WHERE ce.es_demo = 1 AND r.fecha_registro < now() - make_interval(hours => ?)", (horas,)
        ).fetchall()
    else:
        limite = (datetime.now() - timedelta(hours=horas)).isoformat(timespec="seconds")
        filas = db.execute(
            "SELECT r.id FROM reportes r JOIN cuenta_extra ce ON ce.usuario_id = r.usuario_id "
            "WHERE ce.es_demo = 1 AND r.creado_en < ?", (limite,)
        ).fetchall()
    ids = [f["id"] for f in filas]
    if not ids:
        return 0
    marcas = ", ".join("?" * len(ids))
    archivos = [(s.UPLOAD_FOTOS, r["foto"]) for r in db.execute(f"SELECT foto FROM reportes WHERE id IN ({marcas})", ids)]
    for reporte_id in ids:
        archivos += [(s.UPLOAD_FOTOS, ref["fotografia"]) for ref in s.listar_referencias(reporte_id)]
    archivos += [(s.UPLOAD_EVIDENCIAS, r["fotografia"]) for r in
                 db.execute(f"SELECT fotografia FROM evidencias WHERE reporte_id IN ({marcas})", ids)]
    if postgres:
        for tabla in ("archivo_reporte", "clasificacion_ia", "historial_estado", "comentario_reporte", "notificacion"):
            db.execute(f"DELETE FROM public.{tabla} WHERE id_reporte IN ({marcas})", ids)
        db.execute(f"DELETE FROM public.reporte WHERE id_reporte IN ({marcas})", ids)
    else:
        for tabla in ("fotos_referencia", "evidencias", "notificaciones", "alertas"):
            db.execute(f"DELETE FROM {tabla} WHERE reporte_id IN ({marcas})", ids)
        db.execute(f"DELETE FROM reportes WHERE id IN ({marcas})", ids)
    db.commit()
    for carpeta, nombre in archivos:
        # También se borran del bucket, aunque ya no estén en el disco.
        for ruta in (carpeta / nombre, carpeta / imagenes.nombre_miniatura(nombre)):
            try:
                almacenamiento.eliminar(ruta)
            except Exception as error:
                print(f"[demo] No se pudo borrar {ruta.name}: {error}", flush=True)
    return len(ids)
