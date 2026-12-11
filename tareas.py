"""Tareas periódicas sin los Cron Jobs de Render (que no están en el plan gratuito).

Tareas: borrar los reportes demo con más de 24 h, reintentar la verificación de DNI pendientes
y purgar contadores de intentos viejos.

Formas de dispararlas:
1. POST /tareas/ejecutar con la cabecera X-Tareas-Token: <TAREAS_TOKEN>. Lo llama cada hora GitHub Actions
   (.github/workflows/tareas.yml) o cron-job.org. Esa llamada también despierta el servicio dormido.
2. Respaldo: si en una petición normal se ve que la última ejecución tiene más de 1 hora, se lanzan en
   segundo plano.

Un candado en la base de datos (tabla tarea_estado) impide que dos workers o instancias las ejecuten a la vez,
y ahí se guarda la fecha, el origen y el resultado de la última ejecución.
"""
from __future__ import annotations

import hmac
import json
import os
import threading
import time
from datetime import datetime, timedelta

from flask import abort, jsonify, request

import cuentas_extra
import limites

s = None
NOMBRE = "mantenimiento"
DURACION_CANDADO = 600  # si un proceso muere a mitad, el candado vence solo a los 10 minutos
INTERVALO = timedelta(hours=1)
REVISAR_CADA = 300  # cada worker mira la base como mucho cada 5 minutos
_ultima_revision = 0.0


def instalar(sistema):
    global s
    s = sistema
    s.app.config.setdefault("TAREAS_AUTOMATICAS", True)
    s.app.add_url_rule("/tareas/ejecutar", "tareas_ejecutar", ejecutar_endpoint, methods=["POST"])
    s.app.before_request(respaldo)


def tomar_candado(db) -> bool:
    db.execute("INSERT INTO tarea_estado (nombre) VALUES (?) ON CONFLICT (nombre) DO NOTHING", (NOMBRE,))
    ahora = time.time()
    fila = db.execute(
        "UPDATE tarea_estado SET bloqueado_hasta = ? WHERE nombre = ? AND (bloqueado_hasta IS NULL OR bloqueado_hasta < ?) "
        "RETURNING nombre", (ahora + DURACION_CANDADO, NOMBRE, ahora),
    ).fetchone()
    db.commit()
    return bool(fila)


def estado():
    return s.get_db().execute("SELECT * FROM tarea_estado WHERE nombre = ?", (NOMBRE,)).fetchone()


def toca_ejecutar() -> bool:
    fila = estado()
    if not fila or not fila["ultima_ejecucion"]:
        return True
    return datetime.fromisoformat(fila["ultima_ejecucion"]) < datetime.now() - INTERVALO


def ejecutar(origen: str) -> dict | None:
    """Ejecuta las tareas si nadie más lo está haciendo. Devuelve el resultado o None si estaban en curso."""
    db = s.get_db()
    if not tomar_candado(db):
        return None
    resultado: dict = {}
    try:
        for nombre, tarea in (("demo_borrados", cuentas_extra.limpiar_demo),
                              ("dni_verificados", cuentas_extra.reintentar_verificaciones),
                              ("intentos_purgados", limites.purgar)):
            try:
                resultado[nombre] = tarea()
            except Exception as error:
                db.rollback()
                resultado[nombre] = f"error: {type(error).__name__}"
                print(f"[tareas] {nombre} falló: {error}", flush=True)
    finally:
        db.execute(
            "UPDATE tarea_estado SET bloqueado_hasta = NULL, ultima_ejecucion = ?, ultimo_origen = ?, ultimo_resultado = ? "
            "WHERE nombre = ?",
            (datetime.now().isoformat(timespec="seconds"), origen, json.dumps(resultado), NOMBRE),
        )
        db.commit()
    print(f"[tareas] {origen}: {resultado}", flush=True)
    return resultado


def ejecutar_endpoint():
    token = os.environ.get("TAREAS_TOKEN", "").strip()
    if not token:
        abort(404)
    recibido = request.headers.get("X-Tareas-Token", "")
    if not hmac.compare_digest(recibido.encode(), token.encode()):
        return jsonify({"ok": False, "error": "Token inválido."}), 401
    resultado = ejecutar("endpoint")
    if resultado is None:
        return jsonify({"ok": False, "mensaje": "Las tareas ya se están ejecutando."}), 409
    return jsonify({"ok": True, "resultado": resultado})


def respaldo():
    """Si nadie llamó al endpoint en más de 1 hora, las tareas se lanzan en segundo plano."""
    global _ultima_revision
    if (not s.app.config.get("TAREAS_AUTOMATICAS") or request.endpoint in ("static", "tareas_ejecutar")
            or time.monotonic() - _ultima_revision < REVISAR_CADA):
        return
    _ultima_revision = time.monotonic()
    try:
        if not toca_ejecutar():
            return
    except Exception as error:
        print(f"[tareas] No se pudo revisar el estado: {error}", flush=True)
        return

    def en_segundo_plano():
        with s.app.app_context():
            try:
                ejecutar("peticion")
            except Exception as error:
                print(f"[tareas] Error en la ejecución de respaldo: {error}", flush=True)

    threading.Thread(target=en_segundo_plano, daemon=True).start()
