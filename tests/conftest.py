import json
import os
from pathlib import Path
from uuid import uuid4

import psycopg
from psycopg import sql
import pytest
from werkzeug.security import generate_password_hash
import app as sistema

@pytest.fixture(scope="session")
def pg_desde_cero(tmp_path_factory):
    config_path=os.environ.get("PUNO_TEST_PG_CONFIG")
    if not config_path:
        pytest.skip("PostGIS opcional: indica PUNO_TEST_PG_CONFIG para crear una base desechable.")
    admin=json.loads(Path(config_path).read_text(encoding="utf-8-sig"))
    nombre="puno_pytest_"+uuid4().hex
    with psycopg.connect(**admin,autocommit=True) as control:
        control.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(nombre)))
        try:
            config={**admin,"dbname":nombre}
            with psycopg.connect(**config) as db:
                for p in sorted((sistema.BASE_DIR/"database").glob("[0-9]*.sql")):
                    db.execute(p.read_text(encoding="utf-8-sig"))
                for rol,codigo,usuario,area in [("administrador","A","admin",None),("operador","O","operador",1)]:
                    db.execute("INSERT INTO compat.usuarios(rol,codigo,usuario,nombre,dni,clave_hash,estado,area_id) VALUES(%s,%s,%s,%s,%s,%s,'Verificado',%s)",
                               (rol,codigo,usuario,"Persona de prueba","12345671" if area else "12345672",generate_password_hash("solo-pruebas"),area))
            ruta=tmp_path_factory.mktemp("pg")/"conexion.json"
            ruta.write_text(json.dumps(config),encoding="utf-8")
            yield ruta
        finally:
            control.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(nombre)))

@pytest.fixture(params=["sqlite",pytest.param("postgres",marks=pytest.mark.postgres)])
def cliente(request,tmp_path,monkeypatch):
    motor=request.param
    monkeypatch.setenv("PUNO_DB_BACKEND",motor)
    if motor=="postgres":
        ruta=request.getfixturevalue("pg_desde_cero")
        monkeypatch.setenv("PUNO_PG_CONFIG",str(ruta))
    monkeypatch.setattr(sistema,"DB_PATH",tmp_path/"prueba.db")
    # La carpeta estática y los archivos subidos deben pertenecer al mismo entorno
    # para comprobar también la descarga real de adjuntos autorizados.
    monkeypatch.setattr(sistema.app,"static_folder",str(tmp_path/"static"))
    monkeypatch.setattr(sistema,"UPLOAD_DNI",tmp_path/"private"/"dni")
    monkeypatch.setattr(sistema,"UPLOAD_EVIDENCIAS",tmp_path/"static"/"uploads"/"evidencias")
    monkeypatch.setattr(sistema,"UPLOAD_FOTOS",tmp_path/"static"/"uploads"/"fotos")
    monkeypatch.setattr(sistema,"_db_ready",False)
    monkeypatch.setitem(sistema.app.config,"TESTING",True)
    monkeypatch.setitem(sistema.app.config,"PUBLIC_TUNNEL",False)
    return sistema.app.test_client()


# ---- Ayudas para las mejoras (correo verificado, DNI con foto real, correos capturados)
import io as _io
import random as _random

def imagen_prueba(ancho=1000, alto=630, brillo=128, formato="PNG", ruido=True):
    """Imagen con textura (nítida) para pasar la validación de la foto del DNI."""
    from PIL import Image
    rnd = _random.Random(ancho * alto + brillo)
    img = Image.new("L", (ancho, alto), brillo)
    if ruido:
        datos = [max(0, min(255, brillo + rnd.randint(-60, 60))) for _ in range(ancho * alto)]
        img.putdata(datos)
    buffer = _io.BytesIO()
    img.convert("RGB").save(buffer, formato)
    buffer.seek(0)
    return buffer

@pytest.fixture(autouse=True)
def correos(monkeypatch):
    """Captura los correos en lugar de enviarlos y evita consultas DNS reales."""
    import cuentas_extra
    enviados = []
    monkeypatch.setattr(cuentas_extra, "enviar", lambda destino, asunto, cuerpo, **_: enviados.append((destino, asunto, cuerpo)))
    monkeypatch.setattr(cuentas_extra, "dominio_tiene_mx", lambda dominio: not dominio.endswith(".invalid"))
    # Contadores de intentos propios de cada prueba (la tabla es compartida en PostgreSQL).
    import limites
    monkeypatch.setattr(limites, "PREFIJO", uuid4().hex[:12] + ":")
    # Sin proveedor de DNI salvo que la prueba lo active (DNI_PROVIDER=mock).
    import dni_servicio
    monkeypatch.delenv("DNI_PROVIDER", raising=False)
    dni_servicio.limpiar_cache()
    # Almacenamiento local y sin tareas automáticas en segundo plano durante las pruebas.
    import almacenamiento
    almacenamiento.usar(None)
    monkeypatch.delenv("ALMACENAMIENTO", raising=False)
    monkeypatch.setitem(sistema.app.config, "TAREAS_AUTOMATICAS", False)
    yield enviados
    almacenamiento.usar(None)

def dni_mock(monkeypatch, nombres="MARIA ELENA", paterno="QUISPE", materno="MAMANI"):
    """Agrega un DNI ficticio nuevo al proveedor de prueba (la base de PostgreSQL se comparte entre pruebas)."""
    import dni_servicio
    numero = str(30000000 + _random.randrange(60000000))
    monkeypatch.setitem(dni_servicio.MockDniProvider.REGISTROS, numero, (nombres, paterno, materno))
    return numero

def proveedor_real(monkeypatch):
    """Proveedor que no es "mock" (el mock nunca aprueba cuentas solo). Usa los mismos DNI ficticios."""
    import dni_servicio

    class ProveedorPrueba(dni_servicio.MockDniProvider):
        nombre = "apisnetpe"

    monkeypatch.setattr(dni_servicio, "crear_proveedor", lambda nombre=None: ProveedorPrueba())
    return ProveedorPrueba

def enlace_de(cuerpo):
    import re as _re
    return _re.search(r"https?://\S+", cuerpo).group(0)
