"""Validación del DNI con RENIEC: servicio, adaptadores, endpoint, registro, reintento y auditoría."""
import json
from io import BytesIO
from urllib.error import HTTPError, URLError
from uuid import uuid4

import pytest

import app as m
import cuentas_extra
import dni_servicio
from conftest import dni_mock, enlace_de, imagen_prueba, proveedor_real
from dni_servicio import DatosDni, DniError, DniNoEncontrado, DniService, HttpDniProvider, MockDniProvider


class Respuesta(BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass


def proveedor_http(monkeypatch, respuesta=None, error=None, nombre="apisnetpe"):
    """HttpDniProvider con la red simulada; guarda las peticiones hechas."""
    peticiones = []

    def falso_urlopen(pedido, timeout):
        peticiones.append((pedido, timeout))
        if error:
            raise error
        return Respuesta(json.dumps(respuesta).encode())

    monkeypatch.setattr(dni_servicio, "urlopen", falso_urlopen)
    url, campos = dni_servicio.PROVEEDORES[nombre]
    return HttpDniProvider(nombre, url, "token-secreto", campos), peticiones


def http_error(codigo):
    return HTTPError("https://api.test", codigo, "error", {}, None)


# ---------------------------------------------------------------- servicio y adaptadores

def test_apisnetpe_traduce_la_respuesta_y_usa_bearer(monkeypatch):
    proveedor, peticiones = proveedor_http(monkeypatch, {
        "nombres": "MARÍA ELENA", "apellidoPaterno": "QUISPE", "apellidoMaterno": "MAMANI", "numeroDocumento": "12345678",
        "digitoVerificador": "4"})
    datos = DniService(proveedor).consultar("12345678")
    assert datos == DatosDni("12345678", "MARÍA ELENA", "QUISPE", "MAMANI")
    pedido, timeout = peticiones[0]
    assert pedido.full_url.endswith("/v2/reniec/dni?numero=12345678") and timeout == 5
    assert pedido.get_header("Authorization") == "Bearer token-secreto"


def test_decolecta_usa_otro_mapeo(monkeypatch):
    proveedor, _ = proveedor_http(monkeypatch, {"first_name": "ROSA", "first_last_name": "CHOQUE", "second_last_name": "APAZA"},
                                  nombre="decolecta")
    assert DniService(proveedor).consultar("45678912").nombre_completo == "ROSA CHOQUE APAZA"


@pytest.mark.parametrize("error,tipo", [
    (http_error(401), "token"), (http_error(429), "limite"), (http_error(500), "caido"), (http_error(503), "caido"),
    (URLError("sin red"), "caido"), (TimeoutError(), "caido"),
])
def test_errores_del_proveedor(monkeypatch, error, tipo):
    proveedor, _ = proveedor_http(monkeypatch, error=error)
    with pytest.raises(DniError) as excinfo:
        DniService(proveedor).consultar("12345678")
    assert excinfo.value.tipo == tipo and "token-secreto" not in str(excinfo.value)


def test_404_es_no_encontrado_y_se_guarda_en_cache(monkeypatch):
    proveedor, peticiones = proveedor_http(monkeypatch, error=http_error(404))
    servicio = DniService(proveedor)
    for _ in range(2):
        with pytest.raises(DniNoEncontrado):
            servicio.consultar("10000000")
    assert len(peticiones) == 1


def test_cache_evita_consultas_repetidas_pero_no_guarda_errores(monkeypatch):
    proveedor, peticiones = proveedor_http(monkeypatch, {"nombres": "ROSA", "apellidoPaterno": "CHOQUE", "apellidoMaterno": ""})
    servicio = DniService(proveedor)
    servicio.consultar("45678912")
    servicio.consultar("45678912")
    assert len(peticiones) == 1
    caido, peticiones_caido = proveedor_http(monkeypatch, error=http_error(500))
    for _ in range(2):
        with pytest.raises(DniError):
            DniService(caido).consultar("74185296")
    assert len(peticiones_caido) == 2


def test_formato_invalido_y_sin_configurar(monkeypatch):
    with pytest.raises(ValueError):
        DniService(MockDniProvider()).consultar("1234567a")
    monkeypatch.setenv("DNI_PROVIDER", "apisnetpe")
    monkeypatch.delenv("DNI_API_TOKEN", raising=False)
    with pytest.raises(DniError) as excinfo:
        dni_servicio.servicio().consultar("12345678")
    assert excinfo.value.tipo == "no_configurado"


def test_mock_provider():
    srv = DniService(MockDniProvider())
    assert srv.consultar("12345678").nombres == "MARIA ELENA"
    with pytest.raises(DniNoEncontrado):
        srv.consultar("00000001")
    with pytest.raises(DniError):
        srv.consultar(MockDniProvider.DNI_CAIDO)


@pytest.mark.parametrize("escrito,esperado", [
    ("maria quispe", True), ("Quispe Mamani María Elena", True), ("MARIA ELENA QUISPE MAMANI", True),
    ("Maria", False), ("Maria Flores", False),
])
def test_comparacion_flexible_de_nombres(escrito, esperado):
    assert dni_servicio.nombres_coinciden(escrito, DatosDni("1", "MARÍA ELENA", "QUISPE", "MAMANI")) is esperado


# ---------------------------------------------------------------- endpoint POST /api/dni/validar

def test_endpoint_dni_valido(cliente, monkeypatch):
    monkeypatch.setenv("DNI_PROVIDER", "mock")
    r = cliente.post("/api/dni/validar", json={"dni": "12345678"})
    assert r.status_code == 200
    assert r.get_json() == {"valido": True, "nombres": "MARIA ELENA", "apellido_paterno": "QUISPE", "apellido_materno": "MAMANI"}
    assert r.headers["Cache-Control"] == "no-store"


def test_endpoint_dni_inexistente_y_formato(cliente, monkeypatch):
    monkeypatch.setenv("DNI_PROVIDER", "mock")
    r = cliente.post("/api/dni/validar", json={"dni": "00000001"})
    assert r.status_code == 404 and r.get_json()["valido"] is False
    r = cliente.post("/api/dni/validar", json={"dni": "12a45678"})
    assert r.status_code == 400 and "8 dígitos" in r.get_json()["error"]


def test_endpoint_proveedor_caido(cliente, monkeypatch):
    monkeypatch.setenv("DNI_PROVIDER", "mock")
    r = cliente.post("/api/dni/validar", json={"dni": MockDniProvider.DNI_CAIDO})
    assert r.status_code == 503 and r.get_json()["pendiente"] is True


def test_endpoint_limite_por_ip(cliente, monkeypatch):
    monkeypatch.setenv("DNI_PROVIDER", "mock")
    for _ in range(5):
        assert cliente.post("/api/dni/validar", json={"dni": "12345678"}).status_code == 200
    r = cliente.post("/api/dni/validar", json={"dni": "87654321"})
    assert r.status_code == 429 and int(r.headers["Retry-After"]) > 0


def test_endpoint_registra_auditoria_sin_token(cliente, monkeypatch):
    monkeypatch.setenv("DNI_PROVIDER", "apisnetpe")
    monkeypatch.setenv("DNI_API_TOKEN", "token-que-no-debe-guardarse")
    monkeypatch.setattr(dni_servicio, "urlopen", lambda pedido, timeout: Respuesta(json.dumps(
        {"nombres": "ROSA", "apellidoPaterno": "CHOQUE", "apellidoMaterno": "APAZA"}).encode()))
    numero = str(30000000 + uuid4().int % 60000000)
    r = cliente.post("/api/dni/validar", json={"dni": numero})
    assert r.status_code == 200 and "token" not in r.get_data(as_text=True)
    with m.app.app_context():
        filas = [dict(f) for f in m.get_db().execute("SELECT * FROM auditoria_dni WHERE dni = ?", (numero,)).fetchall()]
    assert len(filas) == 1 and filas[0]["resultado"] == "encontrado"
    assert filas[0]["fuente"] == "apisnetpe" and "token" not in json.dumps(filas)


def test_cuenta_demo_usa_el_proveedor_de_prueba(cliente):
    cliente.get("/")
    with cliente.session_transaction() as s:
        csrf = s.setdefault("csrf_recuperacion", "x")
    cliente.post("/demo", data={"csrf_recuperacion": csrf})
    assert cliente.post("/api/dni/validar", json={"dni": "87654321"}).get_json()["nombres"] == "JUAN CARLOS"


# ---------------------------------------------------------------- registro

def datos(dni, **cambios):
    usuario = "vecino" + uuid4().hex[:10]
    base = dict(usuario=usuario, dni=dni, telefono="999888777", direccion="Calle de prueba 123",
                correo=f"{usuario}@ejemplo.pe", consentimiento="1", clave="Prueba123!", clave2="Prueba123!",
                dni_foto=(imagen_prueba(), "dni.png"))
    base.update(cambios)
    return base


def cuenta(usuario):
    with m.app.app_context():
        return m.get_db().execute("SELECT u.*, ce.* FROM usuarios u JOIN cuenta_extra ce ON ce.usuario_id = u.id "
                                  "WHERE u.usuario = ?", (usuario,)).fetchone()


def test_registro_bloquea_dni_inexistente(cliente, monkeypatch):
    monkeypatch.setenv("DNI_PROVIDER", "mock")
    r = cliente.post("/registro", data=datos("00000001", nombres="Ana", apellido_paterno="Pari"))
    assert r.status_code == 400 and "No encontramos ese DNI en RENIEC" in r.get_data(as_text=True)


def test_registro_exige_consentimiento(cliente):
    r = cliente.post("/registro", data=datos("20000001", nombre="Ana Pari Luque", consentimiento=""))
    assert r.status_code == 400 and "Ley N.° 29733" in r.get_data(as_text=True)


def test_registro_guarda_solo_nombres_y_consentimiento(cliente, monkeypatch):
    monkeypatch.setenv("DNI_PROVIDER", "mock")
    d = datos(dni_mock(monkeypatch, "JUAN CARLOS", "MAMANI", "CONDORI"), nombres="Otro", apellido_paterno="Nombre")
    assert cliente.post("/registro", data=d).status_code == 302
    c = cuenta(d["usuario"])
    assert (c["nombres"], c["apellido_paterno"], c["apellido_materno"]) == ("JUAN CARLOS", "MAMANI", "CONDORI")
    assert c["dni_verificado"] == 1 and c["fecha_verificacion"] and c["consentimiento_en"]


def test_proveedor_caido_no_bloquea_y_se_reintenta(cliente, correos, monkeypatch):
    proveedor_real(monkeypatch)
    caido = {"activo": True}
    original = MockDniProvider.consultar

    def consultar(self, dni):
        if caido["activo"]:
            raise DniError("caido", "Proveedor caído")
        return original(self, dni)

    monkeypatch.setattr(MockDniProvider, "consultar", consultar)
    d = datos(dni_mock(monkeypatch, "LUIS ALBERTO", "FLORES", "TICONA"), nombres="Luis Alberto", apellido_paterno="Flores", apellido_materno="Ticona")
    assert cliente.post("/registro", data=d).status_code == 302
    cliente.get(enlace_de(correos[-1][2]))
    c = cuenta(d["usuario"])
    assert c["estado"] == "Pendiente" and c["dni_verificado"] == 0 and "reintentará" in c["revision_motivo"]
    caido["activo"] = False
    with m.app.app_context():
        assert cuentas_extra.reintentar_verificaciones() == 1
    c = cuenta(d["usuario"])
    assert c["estado"] == "Verificado" and c["dni_verificado"] == 1 and c["fuente_verificacion"] == "apisnetpe"


def test_reintento_detecta_nombres_distintos(cliente, correos, monkeypatch):
    monkeypatch.setenv("DNI_PROVIDER", "mock")
    d = datos(MockDniProvider.DNI_CAIDO, nombres="Pedro", apellido_paterno="Flores")
    assert cliente.post("/registro", data=d).status_code == 302
    cliente.get(enlace_de(correos[-1][2]))
    monkeypatch.setitem(MockDniProvider.REGISTROS, MockDniProvider.DNI_CAIDO, ("ANA", "PARI", "LUQUE"))
    monkeypatch.setattr(MockDniProvider, "DNI_CAIDO", "no-aplica")
    with m.app.app_context():
        assert cuentas_extra.reintentar_verificaciones() == 0
    c = cuenta(d["usuario"])
    assert c["estado"] == "Pendiente" and "no coinciden" in c["revision_motivo"]


@pytest.mark.parametrize("nombre_google,aprobada", [("María Quispe", True), ("Pedro Flores", False)])
def test_google_compara_su_nombre_con_reniec(cliente, monkeypatch, nombre_google, aprobada):
    proveedor_real(monkeypatch)
    cliente.get("/")  # crea la base de prueba
    pendiente = {"sub": "g-" + uuid4().hex, "correo": uuid4().hex[:8] + "@gmail.com", "nombre": nombre_google}
    with m.app.test_request_context("/"):
        errores, uid = cuentas_extra.registrar_ciudadano(
            {"usuario": "g" + uuid4().hex[:8], "dni": dni_mock(monkeypatch), "telefono": "999888777", "direccion": "Calle de prueba 123",
             "consentimiento": "1"},
            type("Archivo", (), {"filename": "dni.png", "read": imagen_prueba().read, "stream": BytesIO(),
                                 "save": lambda self, ruta: ruta.write_bytes(imagen_prueba().getvalue())})(),
            google=pendiente)
        assert not errores
        persona = m.get_db().execute("SELECT u.estado, ce.revision_motivo FROM usuarios u JOIN cuenta_extra ce "
                                     "ON ce.usuario_id = u.id WHERE u.id = ?", (uid,)).fetchone()
    assert (persona["estado"] == "Verificado") is aprobada
    if not aprobada:
        assert "Google" in persona["revision_motivo"]


def test_politica_de_privacidad_y_https(cliente, monkeypatch):
    assert "Ley N.° 29733" in cliente.get("/privacidad").get_data(as_text=True)
    monkeypatch.setitem(m.app.config, "PUBLIC_TUNNEL", True)
    r = cliente.get("/ayuda", headers={"X-Forwarded-Proto": "http"})
    assert r.status_code == 301 and r.location.startswith("https://")
    assert "max-age" in cliente.get("/ayuda", headers={"X-Forwarded-Proto": "https"}).headers["Strict-Transport-Security"]
