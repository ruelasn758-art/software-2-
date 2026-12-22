"""Pruebas de las mejoras: DNI, correo, recuperación, Google, API, aprobación, demo, rendimiento y soporte."""
import json
from datetime import datetime, timedelta
from io import BytesIO
from uuid import uuid4

import pytest

import app as m
import cuentas_extra
import imagenes
from conftest import dni_mock, enlace_de, imagen_prueba, proveedor_real


def datos_registro(**cambios):
    n = uuid4().int
    usuario = f"vecino{n % 10**10}"
    datos = dict(nombre="Vecino de Prueba Mamani", usuario=usuario, dni=str(20000000 + n % 70000000), telefono="999888777",
                 direccion="Calle de prueba 123", correo=f"{usuario}@ejemplo.pe", consentimiento="1", clave="Prueba123!", clave2="Prueba123!",
                 dni_foto=(imagen_prueba(), "documento.png"))
    datos.update(cambios)
    return datos


def fila(sql, params=()):
    with m.app.app_context():
        return m.get_db().execute(sql, params).fetchone()


def ejecutar(sql, params=()):
    with m.app.app_context():
        db = m.get_db()
        db.execute(sql, params)
        db.commit()


def errores(respuesta):
    return respuesta.get_data(as_text=True)


# ---------------------------------------------------------------- 1. Foto del DNI

@pytest.mark.parametrize("archivo,mensaje", [
    (lambda: (BytesIO(b"no soy una imagen"), "dni.png"), "no es una imagen válida"),
    (lambda: (imagen_prueba(600, 400), "dni.png"), "muy pequeña"),
    (lambda: (imagen_prueba(brillo=25), "dni.png"), "muy oscura"),
    (lambda: (imagen_prueba(ruido=False), "dni.png"), "borrosa"),
    (lambda: (imagen_prueba(), "dni.gif"), "JPG, PNG o WEBP"),
    (lambda: (BytesIO(b"x" * (5 * 1024 * 1024 + 1)), "dni.jpg"), "más de 5 MB"),
])
def test_dni_rechaza_fotos_no_validas(cliente, archivo, mensaje):
    r = cliente.post("/registro", data=datos_registro(dni_foto=archivo()))
    assert r.status_code == 400 and mensaje in errores(r)


def test_dni_se_guarda_fuera_de_static_con_nombre_aleatorio(cliente):
    datos = datos_registro()
    assert cliente.post("/registro", data=datos).status_code == 302
    nombre = fila("SELECT dni_foto FROM usuarios WHERE usuario = ?", (datos["usuario"],))["dni_foto"]
    assert len(nombre.split(".")[0]) == 32 and (m.UPLOAD_DNI / nombre).exists()
    assert "static" not in str(m.UPLOAD_DNI)
    assert cliente.get("/admin/dni/" + nombre).status_code == 302  # el ciudadano no puede verla


def test_ocr_compara_el_numero(monkeypatch):
    monkeypatch.setattr(imagenes, "leer_ocr", lambda imagen: "DNI 12345678")
    archivo = type("F", (), {"read": imagen_prueba().read, "stream": BytesIO()})()
    errores_ok, resultado = imagenes.validar_dni(archivo, "12345678")
    assert not errores_ok and resultado["ocr"] == "coincide"
    archivo = type("F", (), {"read": imagen_prueba().read, "stream": BytesIO()})()
    assert imagenes.validar_dni(archivo, "87654321")[1]["ocr"] == "no_coincide"


# ---------------------------------------------------------------- 2. Correo

@pytest.mark.parametrize("correo,mensaje", [
    ("sin-arroba.com", "correo válido"),
    ("dos..puntos@gmail.com", "correo válido"),
    ("usuario@dominio-falso.invalid", "no recibe correos"),
])
def test_correo_rechaza_formato_y_dominio(cliente, correo, mensaje):
    r = cliente.post("/registro", data=datos_registro(correo=correo))
    assert r.status_code == 400 and mensaje in errores(r)


def test_no_puede_reportar_hasta_confirmar_correo(cliente, correos):
    datos = datos_registro()
    cliente.post("/registro", data=datos)
    uid = fila("SELECT id FROM usuarios WHERE usuario = ?", (datos["usuario"],))["id"]
    ejecutar("UPDATE usuarios SET estado = 'Verificado' WHERE id = ?", (uid,))  # aun verificada por el admin
    r = cliente.get("/reportar")
    assert r.status_code == 302 and r.location.endswith("/perfil")
    destino, asunto, cuerpo = correos[-1]
    assert destino == datos["correo"] and "24 horas" in cuerpo
    assert cliente.get(enlace_de(cuerpo)).status_code == 302
    assert cliente.get("/reportar").status_code == 200
    assert cliente.get(enlace_de(cuerpo)).status_code == 400  # un solo uso


def test_enlace_de_verificacion_vence(cliente, correos):
    cliente.post("/registro", data=datos_registro())
    ejecutar("UPDATE token_cuenta SET expira_en = ?", ((datetime.now() - timedelta(minutes=1)).isoformat(timespec="seconds"),))
    assert cliente.get(enlace_de(correos[-1][2])).status_code == 400


# ---------------------------------------------------------------- 3. Recuperación de contraseña

def test_recuperacion_por_correo_un_solo_uso(cliente, correos):
    datos = datos_registro()
    cliente.post("/registro", data=datos)
    cliente.get("/salir")
    cliente.get("/recuperar")
    with cliente.session_transaction() as s:
        csrf = s["csrf_recuperacion"]
    existe = cliente.post("/recuperar", data={"correo": datos["correo"], "csrf_recuperacion": csrf}, follow_redirects=True)
    no_existe = cliente.post("/recuperar", data={"correo": "nadie@ejemplo.pe", "csrf_recuperacion": csrf}, follow_redirects=True)
    mensaje = "Si el correo pertenece a una cuenta"
    assert mensaje in errores(existe) and mensaje in errores(no_existe)
    cuerpo = correos[-1][2]
    assert "30 minutos" in cuerpo and datos["usuario"] in cuerpo
    enlace = enlace_de(cuerpo)
    token = enlace.split("token=")[1]
    assert cliente.get(enlace).status_code == 200
    with cliente.session_transaction() as s:
        csrf = s["csrf_recuperacion"]
    r = cliente.post("/restablecer", data={"token": token, "clave": "NuevaClave2026", "clave2": "NuevaClave2026", "csrf_recuperacion": csrf})
    assert r.status_code == 302
    assert cliente.post("/ingresar", data={"usuario": datos["usuario"], "clave": "NuevaClave2026"}).status_code == 302
    assert cliente.get(enlace).status_code == 400  # ya se usó


def test_ingresar_y_registro_enlazan_recuperacion(cliente):
    assert "¿Olvidaste tu contraseña?" in errores(cliente.get("/ingresar"))
    assert "¿Olvidaste tu contraseña?" in errores(cliente.get("/registro"))


# ---------------------------------------------------------------- 4. Google

def test_google_oculto_sin_configurar(cliente, monkeypatch):
    monkeypatch.delenv("GOOGLE_CLIENT_ID", raising=False)
    assert "Continuar con Google" not in errores(cliente.get("/ingresar"))


def test_google_primer_ingreso_pide_dni(cliente, monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "cliente")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "secreto")
    assert "Continuar con Google" in errores(cliente.get("/ingresar"))
    r = cliente.get("/auth/google")
    assert r.location.startswith("https://accounts.google.com/")
    with cliente.session_transaction() as s:
        estado = s["google_estado"]
    respuestas = iter([{"access_token": "t"}, {"sub": "g-123", "email": "vecina@gmail.com", "email_verified": True, "name": "Vecina Google Quispe"}])
    monkeypatch.setattr(cuentas_extra, "_json", lambda *a, **k: next(respuestas))
    r = cliente.get("/auth/google/callback", query_string={"state": estado, "code": "abc"})
    assert r.location.endswith("/completar-perfil")
    assert not fila("SELECT usuario_id FROM cuenta_extra WHERE correo = 'vecina@gmail.com'")  # aún sin cuenta
    with cliente.session_transaction() as s:
        csrf = s.setdefault("csrf_recuperacion", "x")
    datos = datos_registro(nombre="Vecina Google Quispe", csrf_recuperacion=csrf)
    for campo in ("correo", "clave", "clave2"):
        datos.pop(campo)
    assert cliente.post("/completar-perfil", data=datos).status_code == 302
    extra = fila("SELECT * FROM cuenta_extra WHERE google_sub = 'g-123'")
    assert extra["correo"] == "vecina@gmail.com" and extra["correo_verificado_en"]


# ---------------------------------------------------------------- 5. API

def test_api_login_refresh_me_logout(cliente, correos):
    datos = datos_registro()
    cliente.post("/registro", data=datos)
    cliente.get("/salir")
    r = cliente.post("/api/auth/login", json={"usuario": datos["usuario"], "clave": datos["clave"]})
    assert r.status_code == 200
    tokens = r.get_json()
    yo = cliente.get("/api/auth/me", headers={"Authorization": "Bearer " + tokens["access_token"]})
    assert yo.status_code == 200 and yo.get_json()["usuario"] == datos["usuario"]
    assert cliente.get("/api/auth/me", headers={"Authorization": "Bearer " + tokens["access_token"][:-2] + "xx"}).status_code == 401
    nuevo = cliente.post("/api/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert nuevo.status_code == 200
    assert cliente.post("/api/auth/refresh", json={"refresh_token": tokens["refresh_token"]}).status_code == 401  # rotado
    assert cliente.post("/api/auth/logout", json={"refresh_token": nuevo.get_json()["refresh_token"]}).status_code == 200
    assert cliente.post("/api/auth/refresh", json={"refresh_token": nuevo.get_json()["refresh_token"]}).status_code == 401


def test_api_registro_devuelve_errores(cliente):
    r = cliente.post("/api/auth/register", data=datos_registro(dni="123"))
    assert r.status_code == 400 and "El DNI debe tener 8 dígitos." in r.get_json()["errores"]
    r = cliente.post("/api/auth/register", data=datos_registro())
    assert r.status_code == 201 and r.get_json()["access_token"]


def test_api_login_con_sesion_para_la_web(cliente):
    datos = datos_registro()
    cliente.post("/registro", data=datos)
    cliente.get("/salir")
    r = cliente.post("/api/auth/login", json={"usuario": datos["usuario"], "clave": datos["clave"], "sesion": True})
    assert r.get_json()["redirect"] and cliente.get("/perfil").status_code == 200


def test_limite_de_intentos(cliente):
    for _ in range(5):
        assert cliente.post("/api/auth/login", json={"usuario": "admin", "clave": "mala"}).status_code == 401
    r = cliente.post("/api/auth/login", json={"usuario": "admin", "clave": "mala"})
    assert r.status_code == 429 and r.headers["Retry-After"]
    assert cliente.post("/ingresar", data={"usuario": "admin", "clave": "mala"}).status_code == 429


def test_api_sin_origin_permitida_en_tunel(cliente, monkeypatch):
    monkeypatch.setitem(m.app.config, "PUBLIC_TUNNEL", True)
    assert cliente.post("/api/auth/login", json={"usuario": "x", "clave": "y"}).status_code == 401
    assert cliente.post("/api/auth/login", json={}, headers={"Origin": "https://otro.test"}).status_code == 403


# ---------------------------------------------------------------- 6. Aprobación automática

def test_aprobacion_automatica_con_reniec(cliente, correos, monkeypatch):
    proveedor_real(monkeypatch)
    datos = datos_registro(dni=dni_mock(monkeypatch), nombre="")
    cliente.post("/registro", data=datos)
    persona = fila("SELECT u.estado, u.nombre, ce.dni_verificado, ce.fuente_verificacion FROM usuarios u "
                   "JOIN cuenta_extra ce ON ce.usuario_id = u.id WHERE u.usuario = ?", (datos["usuario"],))
    assert persona["estado"] == "Pendiente" and persona["dni_verificado"] == 1 and persona["fuente_verificacion"] == "apisnetpe"
    assert persona["nombre"] == "MARIA ELENA QUISPE MAMANI"  # nombre oficial de RENIEC
    cliente.get(enlace_de(correos[-1][2]))
    assert fila("SELECT estado FROM usuarios WHERE usuario = ?", (datos["usuario"],))["estado"] == "Verificado"


def test_solo_ocr_no_aprueba_y_ocr_distinto_va_a_revision(cliente, correos, monkeypatch):
    datos = datos_registro()
    monkeypatch.setattr(imagenes, "leer_ocr", lambda imagen: "DNI 11111111")
    cliente.post("/registro", data=datos)
    cliente.get(enlace_de(correos[-1][2]))
    persona = fila("SELECT u.estado, ce.revision_motivo FROM usuarios u JOIN cuenta_extra ce ON ce.usuario_id = u.id WHERE u.usuario = ?", (datos["usuario"],))
    assert persona["estado"] == "Pendiente" and "no coincide" in persona["revision_motivo"]



# ---------------------------------------------------------------- 7. Demo

def test_demo_aislada_y_limpieza(cliente):
    cliente.get("/")
    with cliente.session_transaction() as s:
        csrf = s.setdefault("csrf_recuperacion", "x")
    assert cliente.post("/demo", data={"csrf_recuperacion": csrf}).status_code == 302
    with m.app.app_context():
        cat = m.get_db().execute("SELECT id, area_id FROM categorias LIMIT 1").fetchone()
    r = cliente.post("/reportar", data=dict(descripcion="Reporte de prueba en modo demo", categoria_id=str(cat["id"]),
                                            lat="-15.84", lng="-70.02", foto=(imagen_prueba(), "bache.png")))
    assert r.status_code == 302
    codigo = r.location.rsplit("/", 1)[1]
    assert codigo in errores(cliente.get("/mis-reportes"))
    assert not fila("SELECT COUNT(*) FROM alertas al JOIN reportes r ON r.id = al.reporte_id WHERE r.codigo = ?", (codigo,))[0]
    cliente.get("/salir")
    cliente.post("/registro", data=datos_registro())
    assert codigo not in json.dumps(cliente.get("/api/reportes").get_json() or [])
    with m.app.app_context():
        assert m.contar_reportes() == m.contar_reportes(incluir_demo_de=-5)
        foto = m.get_db().execute("SELECT foto FROM reportes WHERE codigo = ?", (codigo,)).fetchone()["foto"]
        db = m.get_db()
        if getattr(db, "postgres", False):
            db.execute("UPDATE public.reporte SET fecha_registro = now() - interval '25 hours' WHERE codigo = ?", (codigo,))
        else:
            db.execute("UPDATE reportes SET creado_en = ? WHERE codigo = ?",
                       ((datetime.now() - timedelta(hours=25)).isoformat(timespec="seconds"), codigo))
        db.commit()
        assert cuentas_extra.limpiar_demo() == 1
    assert not fila("SELECT id FROM reportes WHERE codigo = ?", (codigo,))
    assert not (m.UPLOAD_FOTOS / foto).exists()


def test_demo_no_puede_cambiar_clave(cliente):
    cliente.get("/")
    with cliente.session_transaction() as s:
        csrf = s.setdefault("csrf_recuperacion", "x")
    cliente.post("/demo", data={"csrf_recuperacion": csrf})
    demo = fila("SELECT u.usuario FROM usuarios u JOIN cuenta_extra ce ON ce.usuario_id = u.id WHERE ce.es_demo = 1")
    assert cliente.post("/api/auth/login", json={"usuario": demo["usuario"], "clave": ""}).status_code == 401


# ---------------------------------------------------------------- 8-9. Diseño y rendimiento

def test_fotos_comprimidas_con_miniatura(cliente, correos):
    datos = datos_registro()
    cliente.post("/registro", data=datos)
    cliente.get(enlace_de(correos[-1][2]))
    ejecutar("UPDATE usuarios SET estado = 'Verificado' WHERE usuario = ?", (datos["usuario"],))
    with m.app.app_context():
        cat = m.get_db().execute("SELECT id FROM categorias LIMIT 1").fetchone()["id"]
    r = cliente.post("/reportar", data=dict(descripcion="Bache grande frente al parque", categoria_id=str(cat), lat="-15.84",
                                            lng="-70.02", foto=(imagen_prueba(3000, 2000, formato="JPEG"), "bache.jpg")))
    codigo = r.location.rsplit("/", 1)[1]
    foto = fila("SELECT foto FROM reportes WHERE codigo = ?", (codigo,))["foto"]
    assert foto.endswith(".jpg")
    from PIL import Image
    assert max(Image.open(m.UPLOAD_FOTOS / foto).size) == 1600
    mini = imagenes.nombre_miniatura(foto)
    assert (m.UPLOAD_FOTOS / mini).exists()
    assert cliente.get("/static/uploads/fotos/" + mini).status_code == 200
    cliente.get("/salir")
    assert cliente.get("/static/uploads/fotos/" + mini).status_code == 401


def test_paginacion_y_gzip(cliente, correos):
    datos = datos_registro()
    cliente.post("/registro", data=datos)
    uid = fila("SELECT id FROM usuarios WHERE usuario = ?", (datos["usuario"],))["id"]
    with m.app.app_context():
        db = m.get_db()
        cat = db.execute("SELECT id, area_id FROM categorias LIMIT 1").fetchone()
        for i in range(m.POR_PAGINA + 3):
            m.registrar_reporte({"foto": "x.jpg", "lat": -15.84, "lng": -70.02, "descripcion": f"Reporte número {i}",
                                 "ciudadano_nombre": "Vecino", "ciudadano_contacto": "999888777", "categoria_id": cat["id"],
                                 "area_id": cat["area_id"], "usuario_id": uid})
    pagina1 = errores(cliente.get("/mis-reportes"))
    assert "Página 1 de 2" in pagina1
    assert "Página 2 de 2" in errores(cliente.get("/mis-reportes?pagina=2"))
    r = cliente.get("/mis-reportes", headers={"Accept-Encoding": "gzip"})
    assert r.headers.get("Content-Encoding") == "gzip"


def test_menu_compacto_y_leaflet_solo_con_mapa(cliente):
    portada = errores(cliente.get("/"))
    assert 'class="menu-toggle"' in portada and "leaflet.js" not in portada
    assert "Probar demo" in portada


# ---------------------------------------------------------------- 10. Soporte

def test_ticket_de_soporte(cliente, correos):
    pagina = errores(cliente.get("/ayuda"))
    assert "Preguntas frecuentes" in pagina
    with cliente.session_transaction() as s:
        csrf = s["csrf_recuperacion"]
    r = cliente.post("/ayuda", data={"nombre": "Vecina", "correo": "vecina@ejemplo.pe", "asunto": "No puedo subir mi DNI",
                                     "mensaje": "La página me dice que la foto está borrosa.", "csrf_recuperacion": csrf},
                     follow_redirects=True)
    assert "TK-" in errores(r)
    ticket = fila("SELECT * FROM ticket_soporte ORDER BY id DESC LIMIT 1")
    assert ticket["estado"] == "Abierto" and correos[-1][0] == "vecina@ejemplo.pe"


def test_whatsapp_configurable(cliente, monkeypatch):
    assert "wa.me" not in errores(cliente.get("/ayuda"))
    monkeypatch.setenv("WHATSAPP_SOPORTE", "51 951 234 567")
    assert "https://wa.me/51951234567" in errores(cliente.get("/ayuda"))


# ---------------------------------------------------------------- Foto del DNI frente a RENIEC (OCR)

TEXTO_DNI = """REPUBLICA DEL PERU  DOCUMENTO NACIONAL DE IDENTIDAD
DNI {dni}  Primer Apellido QUISPE  Segundo Apellido MAMANl  Pre Nombres MARIA ELENA
Sexo F  Fecha de Nacimiento 12 03 1990"""


def test_ocr_compara_nombres_con_reniec():
    import dni_servicio
    oficial = dni_servicio.DatosDni("12345678", "MARIA ELENA", "QUISPE", "MAMANI")
    # "MAMANl" (l en vez de I) es un error típico del OCR y se tolera.
    assert imagenes.comparar_nombres_ocr(TEXTO_DNI.format(dni="12345678"), oficial) == "coincide"
    otro = dni_servicio.DatosDni("12345678", "JUAN CARLOS", "CONDORI", "APAZA")
    assert imagenes.comparar_nombres_ocr(TEXTO_DNI.format(dni="12345678"), otro) == "no_coincide"
    assert imagenes.comparar_nombres_ocr("@@ 12", oficial) == "ilegible"


def test_validar_dni_con_oficial(monkeypatch):
    import dni_servicio
    monkeypatch.setattr(imagenes, "leer_ocr", lambda imagen: TEXTO_DNI.format(dni="12345678"))
    oficial = dni_servicio.DatosDni("12345678", "MARIA ELENA", "QUISPE", "MAMANI")
    archivo = type("F", (), {"read": imagen_prueba().read, "stream": BytesIO()})()
    errores, resultado = imagenes.validar_dni(archivo, "12345678", oficial)
    assert not errores and resultado["ocr"] == "coincide" and resultado["ocr_nombre"] == "coincide"


def test_ocr_falla_va_a_revision(monkeypatch):
    monkeypatch.setattr(imagenes, "_ocr", True)
    monkeypatch.setattr(imagenes, "leer_ocr", lambda imagen: None)
    archivo = type("F", (), {"read": imagen_prueba().read, "stream": BytesIO()})()
    assert imagenes.validar_dni(archivo, "12345678")[1]["ocr"] == "ilegible"


def test_ocr_space_envia_jpeg_pequeno(monkeypatch):
    from PIL import Image
    enviado = {}

    class Respuesta:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return json.dumps({"IsErroredOnProcessing": False, "ParsedResults": [{"ParsedText": "DNI 12345678"}]}).encode()

    def falso_urlopen(peticion, timeout):
        enviado["datos"] = peticion.data
        return Respuesta()

    import urllib.request
    monkeypatch.setenv("OCR_SPACE_API_KEY", "clave-prueba")
    monkeypatch.setattr(urllib.request, "urlopen", falso_urlopen)
    imagen = Image.new("RGB", (4000, 2500), "white")
    assert imagenes._ocr_space(imagen) == "DNI 12345678"
    assert len(imagenes._jpeg_para_ocr(imagen)) <= imagenes.OCR_SPACE_MAX_BYTES
    assert b"apikey=clave-prueba" in enviado["datos"]


@pytest.mark.parametrize("nombres_foto,aprobada", [("QUISPE MAMANI MARIA ELENA", True), ("CONDORI APAZA JUAN", False)])
def test_aprobacion_exige_nombres_de_la_foto(cliente, correos, monkeypatch, nombres_foto, aprobada):
    proveedor_real(monkeypatch)
    dni = dni_mock(monkeypatch)
    monkeypatch.setattr(imagenes, "leer_ocr", lambda imagen: f"DNI {dni} Apellidos y nombres {nombres_foto} Sexo F")
    datos = datos_registro(dni=dni, nombre="")
    cliente.post("/registro", data=datos)
    cliente.get(enlace_de(correos[-1][2]))
    persona = fila("SELECT u.estado, ce.revision_motivo FROM usuarios u JOIN cuenta_extra ce ON ce.usuario_id = u.id "
                   "WHERE u.usuario = ?", (datos["usuario"],))
    if aprobada:
        assert persona["estado"] == "Verificado"
    else:
        assert persona["estado"] == "Pendiente" and "nombres leídos en la foto" in persona["revision_motivo"]


def test_registro_sin_foto_solo_con_dni(cliente, correos, monkeypatch):
    proveedor_real(monkeypatch)
    datos = datos_registro(dni=dni_mock(monkeypatch), nombre="")
    del datos["dni_foto"]
    cliente.post("/registro", data=datos)
    persona = fila("SELECT u.nombre, u.dni_foto FROM usuarios u WHERE u.usuario = ?", (datos["usuario"],))
    assert persona["nombre"] == "MARIA ELENA QUISPE MAMANI" and persona["dni_foto"] is None
    cliente.get(enlace_de(correos[-1][2]))
    assert fila("SELECT estado FROM usuarios WHERE usuario = ?", (datos["usuario"],))["estado"] == "Verificado"
