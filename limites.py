"""Contadores de intentos guardados en la base de datos (tabla limite_intento).

Así el límite de intentos funciona igual con varios workers de gunicorn o varias instancias,
y no se reinicia cuando Render reinicia el servicio.

Cada intento es una fila (clave, momento en segundos epoch). Una clave identifica qué se limita,
por ejemplo "login:u:<ip>:<usuario>" o "dni:ip:<ip>".
"""
from __future__ import annotations

import time

s = None
PREFIJO = ""  # las pruebas lo cambian para aislar sus contadores


def instalar(sistema):
    global s
    s = sistema


def _clave(clave) -> str:
    texto = ":".join(str(p) for p in clave) if isinstance(clave, (tuple, list)) else str(clave)
    return (PREFIJO + texto)[:200]


def espera(clave, maximo: int, ventana: int) -> int:
    """Segundos que faltan para volver a intentar (0 si aún hay cupo). No registra nada."""
    ahora = time.time()
    fila = s.get_db().execute(
        "SELECT COUNT(*), MIN(momento) FROM limite_intento WHERE clave = ? AND momento > ?",
        (_clave(clave), ahora - ventana),
    ).fetchone()
    if fila[0] >= maximo:
        return int(ventana - (ahora - fila[1])) + 1
    return 0


def registrar(*claves) -> None:
    db = s.get_db()
    ahora = time.time()
    for clave in claves:
        db.execute("INSERT INTO limite_intento (clave, momento) VALUES (?, ?)", (_clave(clave), ahora))
    db.commit()


def consumir(claves_y_limites, ventana: int) -> int:
    """Revisa todas las claves [(clave, máximo)]; si hay cupo registra un intento en cada una y devuelve 0."""
    for clave, maximo in claves_y_limites:
        restante = espera(clave, maximo, ventana)
        if restante:
            return restante
    registrar(*(clave for clave, _ in claves_y_limites))
    return 0


def limpiar_clave(clave) -> None:
    s.get_db().execute("DELETE FROM limite_intento WHERE clave = ?", (_clave(clave),))
    s.get_db().commit()


def purgar(antiguedad: int = 86400) -> int:
    """Borra intentos viejos (lo hace la tarea programada)."""
    db = s.get_db()
    cursor = db.execute("DELETE FROM limite_intento WHERE momento < ?", (time.time() - antiguedad,))
    db.commit()
    return cursor.rowcount or 0
