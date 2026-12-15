"""Render gratis: correo por API HTTP, almacenamiento S3, tareas sin cron, mock en producción,
contadores de intentos en la base y foto del DNI sin OCR. No se hace ninguna llamada real."""
import json
import time
from io import BytesIO
from types import SimpleNamespace
from uuid import uuid4

import pytest
import requests

import almacenamiento
import app as m
import cuentas_extra
import imagenes
import limites
import recuperacion_correo
import tareas
from conftest import dni_mock, enlace_de, imagen_prueba


def fila(sql, params=()):
    with m.app.app_context():
        return m.get_db().execute(sql, params).fetchone()


def ejecutar_sql(sql, params=()):
    with m.app.app_context():
        db = m.get_db()
        db.execute(sql, params)
        db.commit()


def datos_registro(dni=None, **cambios):
    usuario = "vecino" + uuid4().hex[:10]
    datos = dict(usuario=usuario, nombre="Vecino de Prueba Mamani", dni=dni or str(20000000 + uuid4().int % 70000000),
                 telefono="999888777", direccion="Calle de prueba 123", correo=f"{usuario}@ejemplo.pe",
                 consentimiento="1", clave="Prueba123!", clave2="Prueba123!", dni_foto=(imagen_prueba(), "dni.png"))
    datos.update(cambios)
    return datos


# ---------------------------------------------------------------- 1. Correo por API HTTP

class RespuestaHttp:
    def __init__(self, status_code=201, text="{}"):
        self.status_code, self.text = status_code, text


@pytest.fixture
def post_simulado(monkeypatch):
    llamadas = []

    def post(url, json=None, headers=None, timeout=None):
        llamadas.append(SimpleNamespace(url=url, json=json, headers=headers, timeout=timeout))
        return post.respuesta

    post.respuesta = RespuestaHttp()
    monkeypatch.setattr(requests, "post", post)
    monkeypatch.setenv("CORREO_API_KEY", "clave-secreta-123")
    monkeypatch.setenv("CORREO_REMITENTE", "no-responder@reportapuno.com")
    monkeypatch.setenv("CORREO_REMITENTE_NOMBRE", "Puno Reporta")
    return post, llamadas


def test_correo_por_brevo(monkeypatch, post_simulado):
    monkeypatch.setenv("CORREO_PROVEEDOR", "brevo")
    _, llamadas = post_simulado
    recuperacion_correo.enviar_correo("vecina@ejemplo.pe", "Asunto", "Cuerpo")
    llamada = llamadas[0]
    assert llamada.url == "https://api.brevo.com/v3/smtp/email" and llamada.timeout == 10
    assert llamada.headers["api-key"] == "clave-secreta-123"
    assert llamada.json["sender"] == {"email": "no-responder@reportapuno.com", "name": "Puno Reporta"}
    assert llamada.json["to"] == [{"email": "vecina@ejemplo.pe"}] and llamada.json["textContent"] == "Cuerpo"


def test_correo_por_resend(monkeypatch, post_simulado):
    monkeypatch.setenv("CORREO_PROVEEDOR", "resend")
    _, llamadas = post_simulado
    recuperacion_correo.enviar_correo("vecina@ejemplo.pe", "Asunto", "Cuerpo")
    llamada = llamadas[0]
    assert llamada.url == "https://api.resend.com/emails"
    assert llamada.headers["Authorization"] == "Bearer clave-secreta-123"
    assert llamada.json == {"from": "Puno Reporta <no-responder@reportapuno.com>", "to": ["vecina@ejemplo.pe"],
                            "subject": "Asunto", "text": "Cuerpo"}


def test_error_de_la_api_no_expone_la_clave(monkeypatch, post_simulado):
    monkeypatch.setenv("CORREO_PROVEEDOR", "brevo")
    post, _ = post_simulado
    post.respuesta = RespuestaHttp(401, '{"message":"Key not found: clave-secreta-123"}')
    with pytest.raises(recuperacion_correo.ErrorCorreo) as excinfo:
        recuperacion_correo.enviar_correo("vecina@ejemplo.pe", "Asunto", "Cuerpo")
    assert "401" in str(excinfo.value) and "clave-secreta-123" not in str(excinfo.value)


def test_error_de_red_del_correo(monkeypatch, post_simulado):
    monkeypatch.setenv("CORREO_PROVEEDOR", "resend")

    def falla(*args, **kwargs):
        raise requests.ConnectTimeout("https://api.resend.com tiempo agotado")

    monkeypatch.setattr(requests, "post", falla)
    with pytest.raises(recuperacion_correo.ErrorCorreo):
        recuperacion_correo.enviar_correo("vecina@ejemplo.pe", "Asunto", "Cuerpo")


def test_correo_sin_configurar_y_modo_log(monkeypatch, capsys):
    monkeypatch.setenv("CORREO_PROVEEDOR", "brevo")
    monkeypatch.delenv("CORREO_API_KEY", raising=False)
    with pytest.raises(ValueError):
        recuperacion_correo.enviar_correo("vecina@ejemplo.pe", "Asunto", "Cuerpo")
    monkeypatch.setenv("CORREO_PROVEEDOR", "log")
    recuperacion_correo.enviar_correo("vecina@ejemplo.pe", "Asunto log", "Cuerpo")
    assert "Asunto log" in capsys.readouterr().out


def test_envio_en_segundo_plano_registra_el_error(monkeypatch, capsys, post_simulado):
    monkeypatch.undo()  # se usa la función real de envío en segundo plano
    monkeypatch.setenv("CORREO_PROVEEDOR", "brevo")
    monkeypatch.setenv("CORREO_API_KEY", "clave-secreta-123")
    monkeypatch.setenv("CORREO_REMITENTE", "no-responder@reportapuno.com")
    monkeypatch.setattr(requests, "post", lambda *a, **k: RespuestaHttp(500, "caído"))
    hilos = []
    monkeypatch.setattr(cuentas_extra.threading, "Thread", lambda target, daemon: hilos.append(target) or SimpleNamespace(start=lambda: None))
    with m.app.test_request_context("/"):
        cuentas_extra.enviar("vecina@ejemplo.pe", "Asunto", "Cuerpo con enlace", registrar_local=False)
    hilos[0]()
    salida = capsys.readouterr().out
    assert "brevo respondió 500" in salida and "clave-secreta-123" not in salida


# ---------------------------------------------------------------- 2. Almacenamiento S3

class S3Falso:
    """Cliente boto3 simulado."""

    def __init__(self):
        self.objetos = {}

    def put_object(self, Bucket, Key, Body, ContentType):
        self.objetos[(Bucket, Key)] = Body

    def get_object(self, Bucket, Key):
        if (Bucket, Key) not in self.objetos:
            error = Exception("NoSuchKey")
            error.response = {"Error": {"Code": "NoSuchKey"}}
            raise error
        return {"Body": BytesIO(self.objetos[(Bucket, Key)])}

    def delete_object(self, Bucket, Key):
        self.objetos.pop((Bucket, Key), None)

    def generate_presigned_url(self, operacion, Params, ExpiresIn):
        return f"https://s3.test/{Params['Bucket']}/{Params['Key']}?firma=x&expira={ExpiresIn}"


@pytest.fixture
def s3():
    cliente = S3Falso()
    almacenamiento.usar(almacenamiento.AlmacenamientoS3(cliente, "publico", "privado"))
    yield cliente
    almacenamiento.usar(None)


def test_s3_ubica_buckets_y_claves(s3, tmp_path):
    destino = almacenamiento.backend()
    assert destino.ubicar(tmp_path / "dni" / "a.jpg") == ("privado", "dni/a.jpg")
    assert destino.ubicar(tmp_path / "perfiles" / "1-foto.png") == ("privado", "perfiles/1-foto.png")
    assert destino.ubicar(tmp_path / "fotos" / "min_b.jpg") == ("publico", "fotos/min_b.jpg")
    assert destino.ubicar(tmp_path / "evidencias" / "c.jpg") == ("publico", "evidencias/c.jpg")
    with pytest.raises(ValueError):
        destino.ubicar(tmp_path / "otra" / "x.jpg")


def test_s3_dni_va_al_bucket_privado_con_url_firmada(cliente, s3):
    datos = datos_registro()
    assert cliente.post("/registro", data=datos).status_code == 302
    nombre = fila("SELECT dni_foto FROM usuarios WHERE usuario = ?", (datos["usuario"],))["dni_foto"]
    assert ("privado", f"dni/{nombre}") in s3.objetos
    admin = fila("SELECT id FROM usuarios WHERE rol = 'administrador' LIMIT 1")["id"]
    with cliente.session_transaction() as sesion:
        sesion["usuario_id"] = admin
    r = cliente.get(f"/admin/dni/{nombre}")
    assert r.status_code == 302 and r.location.startswith("https://s3.test/privado/dni/") and "expira=300" in r.location
    assert cliente.get("/admin/dni/no-existe.jpg").status_code == 404


def test_s3_fotos_de_reporte_respetan_permisos(cliente, correos, s3):
    datos = datos_registro()
    cliente.post("/registro", data=datos)
    cliente.get(enlace_de(correos[-1][2]))
    ejecutar_sql("UPDATE usuarios SET estado = 'Verificado' WHERE usuario = ?", (datos["usuario"],))
    cat = fila("SELECT id FROM categorias LIMIT 1")["id"]
    r = cliente.post("/reportar", data=dict(descripcion="Bache grande frente al parque", categoria_id=str(cat), lat="-15.84",
                                            lng="-70.02", foto=(imagen_prueba(formato="JPEG"), "bache.jpg")))
    foto = fila("SELECT foto FROM reportes WHERE codigo = ?", (r.location.rsplit("/", 1)[1],))["foto"]
    mini = imagenes.nombre_miniatura(foto)
    assert ("publico", f"fotos/{foto}") in s3.objetos and ("publico", f"fotos/{mini}") in s3.objetos
    r = cliente.get("/static/uploads/fotos/" + mini)
    assert r.status_code == 302 and r.location.startswith(f"https://s3.test/publico/fotos/{mini}")
    cliente.get("/salir")
    assert cliente.get("/static/uploads/fotos/" + foto).status_code == 401


def test_s3_limpieza_demo_borra_objetos(cliente, s3):
    cliente.get("/")
    with cliente.session_transaction() as sesion:
        csrf = sesion.setdefault("csrf_recuperacion", "x")
    cliente.post("/demo", data={"csrf_recuperacion": csrf})
    cat = fila("SELECT id FROM categorias LIMIT 1")["id"]
    r = cliente.post("/reportar", data=dict(descripcion="Reporte de prueba en modo demo", categoria_id=str(cat), lat="-15.84",
                                            lng="-70.02", foto=(imagen_prueba(formato="JPEG"), "x.jpg")))
    codigo = r.location.rsplit("/", 1)[1]
    foto = fila("SELECT foto FROM reportes WHERE codigo = ?", (codigo,))["foto"]
    (m.UPLOAD_FOTOS / foto).unlink()  # el disco de Render ya se borró: debe borrarse igual del bucket
    with m.app.app_context():
        db = m.get_db()
        if getattr(db, "postgres", False):
            db.execute("UPDATE public.reporte SET fecha_registro = now() - interval '25 hours' WHERE codigo = ?", (codigo,))
        else:
            db.execute("UPDATE reportes SET creado_en = '2000-01-01T00:00:00' WHERE codigo = ?", (codigo,))
        db.commit()
        assert cuentas_extra.limpiar_demo() == 1
    assert ("publico", f"fotos/{foto}") not in s3.objetos
    assert ("publico", f"fotos/{imagenes.nombre_miniatura(foto)}") not in s3.objetos


def test_migrar_archivos(tmp_path, s3):
    import migrar_archivos
    carpetas = {n: tmp_path / n for n in ("dni", "perfiles", "fotos", "evidencias")}
    for carpeta in carpetas.values():
        carpeta.mkdir()
    (carpetas["dni"] / "a.jpg").write_bytes(b"dni")
    (carpetas["fotos"] / "b.jpg").write_bytes(b"foto")
    sistema = SimpleNamespace(UPLOAD_DNI=carpetas["dni"], UPLOAD_PERFILES=carpetas["perfiles"],
                              UPLOAD_FOTOS=carpetas["fotos"], UPLOAD_EVIDENCIAS=carpetas["evidencias"])
    assert migrar_archivos.migrar(sistema, almacenamiento.backend(), simular=True, salida=lambda *_: None) == 2
    assert not s3.objetos
    assert migrar_archivos.migrar(sistema, almacenamiento.backend(), salida=lambda *_: None) == 2
    assert s3.objetos == {("privado", "dni/a.jpg"): b"dni", ("publico", "fotos/b.jpg"): b"foto"}


def test_s3_incompleto_usa_local_con_aviso(monkeypatch, capsys):
    """Una variable S3 faltante no debe tumbar el sitio: se usa el disco y queda el aviso en el log."""
    almacenamiento.usar(None)
    monkeypatch.setenv("ALMACENAMIENTO", "s3")
    monkeypatch.delenv("S3_ENDPOINT", raising=False)
    assert almacenamiento.backend().nombre == "local"
    assert "S3_ENDPOINT" in capsys.readouterr().out
    almacenamiento.usar(None)


def test_clave_de_sesion_sin_variable_se_guarda_en_la_base(monkeypatch):
    """Sin PUNO_SECRET_KEY y con PostgreSQL, la clave se crea una vez y se reutiliza en cada arranque."""
    import almacen
    guardada = {}

    class Conexion:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def execute(self, sql, params=()):
            if sql.startswith("INSERT"):
                guardada.setdefault("sesion", params[0])
            return SimpleNamespace(fetchone=lambda: (guardada.get("sesion"),))

    monkeypatch.delenv("PUNO_SECRET_KEY", raising=False)
    monkeypatch.setattr(almacen, "activo", lambda: True)
    monkeypatch.setattr(almacen, "_conectar", Conexion)
    primera, segunda = m.clave_sesion_local(), m.clave_sesion_local()
    assert primera == segunda and len(primera) > 40


# ---------------------------------------------------------------- 3. Tareas sin cron

def test_endpoint_de_tareas_protegido(cliente, monkeypatch):
    monkeypatch.delenv("TAREAS_TOKEN", raising=False)
    assert cliente.post("/tareas/ejecutar").status_code == 404
    monkeypatch.setenv("TAREAS_TOKEN", "token-de-tareas")
    assert cliente.post("/tareas/ejecutar", headers={"X-Tareas-Token": "otro"}).status_code == 401
    r = cliente.post("/tareas/ejecutar", headers={"X-Tareas-Token": "token-de-tareas"})
    assert r.status_code == 200 and set(r.get_json()["resultado"]) == {"demo_borrados", "dni_verificados", "intentos_purgados"}
    estado = fila("SELECT * FROM tarea_estado WHERE nombre = 'mantenimiento'")
    assert estado["ultima_ejecucion"] and estado["ultimo_origen"] == "endpoint" and estado["bloqueado_hasta"] is None


def test_tareas_sin_origin_en_el_sitio_publico(cliente, monkeypatch):
    monkeypatch.setenv("TAREAS_TOKEN", "token-de-tareas")
    monkeypatch.setitem(m.app.config, "PUBLIC_TUNNEL", True)
    r = cliente.post("/tareas/ejecutar", headers={"X-Tareas-Token": "token-de-tareas", "X-Forwarded-Proto": "https"})
    assert r.status_code in (200, 409)


def test_candado_impide_ejecuciones_simultaneas(cliente, monkeypatch):
    monkeypatch.setenv("TAREAS_TOKEN", "token-de-tareas")
    cliente.get("/")
    with m.app.app_context():
        assert tareas.tomar_candado(m.get_db())
    r = cliente.post("/tareas/ejecutar", headers={"X-Tareas-Token": "token-de-tareas"})
    assert r.status_code == 409
    ejecutar_sql("UPDATE tarea_estado SET bloqueado_hasta = ? WHERE nombre = 'mantenimiento'", (time.time() - 1,))
    assert cliente.post("/tareas/ejecutar", headers={"X-Tareas-Token": "token-de-tareas"}).status_code == 200


def test_respaldo_desde_una_peticion_normal(cliente, monkeypatch):
    cliente.get("/")
    ejecutar_sql("INSERT INTO tarea_estado (nombre) VALUES ('mantenimiento') ON CONFLICT (nombre) DO NOTHING")
    ejecutar_sql("UPDATE tarea_estado SET ultima_ejecucion = '2000-01-01T00:00:00', bloqueado_hasta = NULL "
                 "WHERE nombre = 'mantenimiento'")
    monkeypatch.setitem(m.app.config, "TAREAS_AUTOMATICAS", True)
    monkeypatch.setattr(tareas, "_ultima_revision", 0.0)
    monkeypatch.setattr(tareas.threading, "Thread", lambda target, daemon: SimpleNamespace(start=target))
    cliente.get("/ayuda")
    estado = fila("SELECT * FROM tarea_estado WHERE nombre = 'mantenimiento'")
    assert estado["ultimo_origen"] == "peticion" and estado["ultima_ejecucion"] > "2000-01-01T00:00:00"
    monkeypatch.setattr(tareas, "_ultima_revision", 0.0)
    with m.app.app_context():
        assert not tareas.toca_ejecutar()  # ya corrió: no vuelve a correr antes de 1 hora


def test_workflow_de_github():
    texto = (m.BASE_DIR / ".github" / "workflows" / "tareas.yml").read_text(encoding="utf-8")
    assert "secrets.TAREAS_TOKEN" in texto and "X-Tareas-Token" in texto and "cron:" in texto


# ---------------------------------------------------------------- 4. Mock en producción

def test_mock_no_aprueba_y_avisa_al_admin(cliente, correos, monkeypatch):
    monkeypatch.setenv("DNI_PROVIDER", "mock")
    datos = datos_registro(dni=dni_mock(monkeypatch), nombre="")
    cliente.post("/registro", data=datos)
    cliente.get(enlace_de(correos[-1][2]))
    persona = fila("SELECT u.estado, ce.dni_verificado, ce.revision_motivo FROM usuarios u JOIN cuenta_extra ce "
                   "ON ce.usuario_id = u.id WHERE u.usuario = ?", (datos["usuario"],))
    assert persona["estado"] == "Pendiente" and persona["dni_verificado"] == 1
    assert "proveedor de prueba" in persona["revision_motivo"]
    admin = fila("SELECT id FROM usuarios WHERE rol = 'administrador' LIMIT 1")["id"]
    with cliente.session_transaction() as sesion:
        sesion["usuario_id"] = admin
    assert "DNI_PROVIDER=mock" in cliente.get("/admin/cuentas").get_data(as_text=True)
    monkeypatch.delenv("DNI_PROVIDER")
    assert "DNI_PROVIDER=mock" not in cliente.get("/admin/cuentas").get_data(as_text=True)


# ---------------------------------------------------------------- 5. Contadores en la base de datos

def test_intentos_de_login_se_guardan_en_la_base(cliente):
    for _ in range(3):
        cliente.post("/api/auth/login", json={"usuario": "admin", "clave": "mala"})
    filas = fila("SELECT COUNT(*) FROM limite_intento WHERE clave LIKE ?", (limites.PREFIJO + "login:%",))[0]
    assert filas == 6  # una por usuario+IP y otra por IP en cada intento


def test_limite_compartido_entre_workers(cliente):
    """Otro worker no comparte memoria, pero sí la tabla: los fallos registrados allí bloquean igual."""
    cliente.get("/")
    with m.app.test_request_context("/"):
        for _ in range(5):
            limites.registrar(("login", "u", "127.0.0.1", "admin"))
    r = cliente.post("/api/auth/login", json={"usuario": "admin", "clave": "mala"})
    assert r.status_code == 429


def test_purga_de_intentos_viejos(cliente):
    cliente.get("/")
    ejecutar_sql("INSERT INTO limite_intento (clave, momento) VALUES (?, ?)", (limites.PREFIJO + "viejo", time.time() - 90000))
    with m.app.app_context():
        assert limites.purgar() >= 1


# ---------------------------------------------------------------- 6. Foto del DNI sin OCR

@pytest.mark.parametrize("ancho,alto,valida", [(1000, 630, True), (630, 1000, True), (1600, 600, False), (1000, 900, False)])
def test_proporcion_de_tarjeta_sin_ocr(monkeypatch, ancho, alto, valida):
    monkeypatch.setattr(imagenes, "_ocr", False)
    archivo = SimpleNamespace(read=imagen_prueba(ancho, alto).read, stream=BytesIO())
    errores, _ = imagenes.validar_dni(archivo, "12345678")
    assert (not errores) is valida
    if not valida:
        assert "tarjeta" in errores[0]


def test_con_ocr_no_se_exige_la_proporcion(monkeypatch):
    monkeypatch.setattr(imagenes, "_ocr", True)
    monkeypatch.setattr(imagenes, "leer_dni_ocr", lambda imagen: ["12345678"])
    archivo = SimpleNamespace(read=imagen_prueba(1600, 600).read, stream=BytesIO())
    errores, resultado = imagenes.validar_dni(archivo, "12345678")
    assert not errores and resultado["ocr"] == "coincide"


def test_formulario_avisa_la_proporcion(cliente, monkeypatch):
    monkeypatch.setattr(imagenes, "_ocr", False)
    assert 'data-exigir-proporcion="1"' in cliente.get("/registro").get_data(as_text=True)
