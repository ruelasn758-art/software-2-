"""Soporte: preguntas frecuentes, formulario de contacto con ticket, WhatsApp y asistente FAQ."""
from __future__ import annotations

import os
import re

from flask import flash, redirect, render_template, request, url_for

import cuentas_extra
import recuperacion_correo

s = None

PREGUNTAS = [
    {"p": "¿Cómo creo mi cuenta?",
     "r": "Pulsa «Crear cuenta», completa tus datos, tu correo y una foto nítida de tu DNI. Luego abre el enlace que llega a tu correo para confirmarlo.",
     "claves": "crear cuenta registro registrarme inscribir nueva"},
    {"p": "¿Por qué no puedo reportar todavía?",
     "r": "Necesitas confirmar tu correo y que tu DNI quede validado. Si el DNI se valida automáticamente la cuenta se habilita sola; si no, el administrador lo revisa. En «Mi cuenta» ves el estado.",
     "claves": "no puedo reportar bloqueado pendiente revision verificado habilitar"},
    {"p": "¿Qué foto del DNI debo subir?",
     "r": "El frente del DNI, completo, con buena luz y enfocado. Formato JPG, PNG o WEBP, máximo 5 MB y al menos 800 x 500 píxeles. Si está borrosa u oscura, el sistema te pedirá otra.",
     "claves": "dni foto documento borrosa oscura imagen identidad"},
    {"p": "No me llegó el correo de confirmación",
     "r": "Revisa Spam o Promociones. Desde «Mi cuenta» puedes pedir un nuevo enlace; vence en 24 horas.",
     "claves": "correo no llego confirmacion verificar email enlace spam"},
    {"p": "Olvidé mi contraseña",
     "r": "En «Ingresar» pulsa «¿Olvidaste tu contraseña?» y escribe tu correo. Te llegará un enlace que vence en 30 minutos y solo sirve una vez.",
     "claves": "olvide contraseña clave password recuperar restablecer"},
    {"p": "¿Cómo registro un reporte?",
     "r": "Entra a «Reportar», sube la foto del problema, elige la categoría, marca el punto en el mapa o usa tu GPS y describe lo que ves.",
     "claves": "reportar reporte incidencia bache basura luminaria fuga registrar"},
    {"p": "¿Cómo sé si atendieron mi reporte?",
     "r": "En «Mis reportes» ves el estado: Reportado, En proceso o Solucionado. Abre cada reporte para ver la evidencia de atención.",
     "claves": "estado seguimiento atendido solucionado proceso avance"},
    {"p": "¿Qué es el modo demo?",
     "r": "Es una cuenta para probar el sistema sin registrarte. Lo que reportes ahí no llega a las entidades, no aparece en el mapa público y se borra en 24 horas.",
     "claves": "demo prueba probar demostracion"},
    {"p": "¿Quién ve mis datos personales?",
     "r": "Tu DNI solo lo ve el administrador. Las entidades ven tus reportes asignados a su área; otros ciudadanos solo ven el tipo y el estado de los reportes en el mapa.",
     "claves": "privacidad datos personales seguridad quien ve"},
]


def instalar(sistema):
    global s
    s = sistema
    s.app.add_url_rule("/ayuda", "ayuda", ayuda, methods=["GET", "POST"])
    s.app.add_url_rule("/admin/tickets", "tickets", tickets, methods=["GET", "POST"])
    s.app.add_url_rule("/privacidad", "privacidad", lambda: render_template("privacidad.html"))
    s.app.jinja_env.globals["whatsapp_soporte"] = whatsapp
    s.app.jinja_env.globals["preguntas_frecuentes"] = PREGUNTAS


def whatsapp() -> str:
    numero = re.sub(r"\D", "", os.environ.get("WHATSAPP_SOPORTE", ""))
    return f"https://wa.me/{numero}?text=Hola%2C%20necesito%20ayuda%20con%20Puno%20Reporta" if len(numero) >= 9 else ""


def ayuda():
    user = s.usuario_actual()
    if request.method == "POST":
        recuperacion_correo.verificar_csrf()
        recuperacion_correo.limitar()
        nombre = (request.form.get("nombre") or "").strip()
        correo = (request.form.get("correo") or "").strip().lower()
        asunto = (request.form.get("asunto") or "").strip()
        mensaje = (request.form.get("mensaje") or "").strip()
        errores = []
        if not 3 <= len(nombre) <= 150:
            errores.append("Escribe tu nombre.")
        if not cuentas_extra.EMAIL_RE.match(correo):
            errores.append("Escribe un correo válido para responderte.")
        if not 4 <= len(asunto) <= 150:
            errores.append("Escribe el asunto (4 a 150 caracteres).")
        if not 10 <= len(mensaje) <= 2000:
            errores.append("Cuéntanos el problema con al menos 10 caracteres (máximo 2000).")
        if errores:
            for error in errores:
                flash(error, "error")
            return render_template("ayuda.html"), 400
        db = s.get_db()
        codigo = s.siguiente_codigo("TK", "ticket_soporte")
        db.execute(
            "INSERT INTO ticket_soporte (codigo, usuario_id, nombre, correo, asunto, mensaje, estado, creado_en) "
            "VALUES (?, ?, ?, ?, ?, ?, 'Abierto', ?)",
            (codigo, user["id"] if user else None, nombre, correo, asunto, mensaje, cuentas_extra.ahora()),
        )
        db.commit()
        cuentas_extra.enviar(
            correo, f"Recibimos tu consulta {codigo} · Puno Reporta",
            f"Hola {nombre}.\n\nRegistramos tu consulta con el código {codigo}.\nAsunto: {asunto}\n\n"
            "El equipo de soporte te responderá a este correo.\nPuno Reporta",
        )
        flash(f"Tu consulta quedó registrada con el código {codigo}. Te responderemos a {correo}.", "ok")
        return redirect(url_for("ayuda") + "#contacto")
    return render_template("ayuda.html")


def tickets():
    user = s.usuario_actual()
    if not user or user["rol"] != "administrador":
        flash("No tienes permiso para esa sección.", "error")
        return redirect(url_for("ingresar" if not user else "inicio_segun_rol"))
    db = s.get_db()
    if request.method == "POST":
        recuperacion_correo.verificar_csrf()
        db.execute(
            "UPDATE ticket_soporte SET estado = 'Atendido', atendido_en = ? WHERE id = ? AND estado = 'Abierto'",
            (cuentas_extra.ahora(), request.form.get("id", type=int)),
        )
        db.commit()
        flash("Ticket marcado como atendido.", "ok")
        return redirect(url_for("tickets"))
    estado = request.args.get("estado") if request.args.get("estado") in ("Abierto", "Atendido") else None
    pagina = max(1, request.args.get("pagina", 1, type=int))
    condicion, params = ("WHERE estado = ?", [estado]) if estado else ("", [])
    total = db.execute(f"SELECT COUNT(*) FROM ticket_soporte {condicion}", params).fetchone()[0]
    filas = db.execute(
        f"SELECT * FROM ticket_soporte {condicion} ORDER BY CASE WHEN estado = 'Abierto' THEN 0 ELSE 1 END, id DESC "
        "LIMIT ? OFFSET ?", [*params, s.POR_PAGINA, (pagina - 1) * s.POR_PAGINA]
    ).fetchall()
    return render_template("tickets.html", tickets=filas, estado=estado or "",
                           paginacion=s.paginacion(total, pagina))
