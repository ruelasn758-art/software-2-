# Mejoras por observaciones de usuarios de prueba

La foto del DNI **se mantiene obligatoria**. Los cambios no alteran las tablas existentes ni las vistas `compat` de PostgreSQL: los datos nuevos van en tablas propias.

## Resumen por punto

| # | Observación | Qué se hizo |
|---|---|---|
| 1 | La foto del DNI acepta cualquier imagen | Solo JPG/PNG/WEBP reales, ≤ 5 MB, ≥ 800×500 px. Se rechazan fotos oscuras (brillo < 60), con reflejo (> 245) o borrosas (varianza del Laplaciano < 60). Se valida en el navegador (vista previa y mensaje) **y** en el servidor. OCR opcional con Tesseract: compara los 8 dígitos y, si no coinciden, la cuenta va a revisión. La foto se guarda en `private/dni/` con un nombre aleatorio de 32 caracteres y solo la ve el administrador. |
| 2 | Acepta correos con dominios falsos | Validación del formato con una expresión regular estricta, comprobación de los registros **MX** del dominio y correo con un enlace de confirmación que vence en **24 h**. Sin confirmar el correo no se puede reportar; desde «Mi cuenta» se puede pedir un enlace nuevo. |
| 3 | Recuperación de contraseña | «¿Olvidaste tu contraseña?» en Ingresar y en Registro. Se escribe el correo → llega un enlace de un solo uso que vence en **30 min** → se crea una contraseña nueva. Siempre se muestra el mismo mensaje, exista o no la cuenta. Las cuentas antiguas sin correo conservan la recuperación con DNI revisada por el administrador (`/recuperar/dni`). |
| 4 | Iniciar sesión con Google | «Continuar con Google» (OAuth 2.0) en Ingresar y Registro. La primera vez se pide completar el DNI, la foto del DNI, el celular y la dirección antes de crear la cuenta. Las credenciales van en variables de entorno. El botón solo aparece cuando están configuradas. |
| 5 | Autenticación mediante API | `POST /api/auth/login`, `/register`, `/refresh`, `/logout` y `GET /api/auth/me`, con un JWT de 15 min y un refresh token de 7 días que se rota en cada uso. Las pantallas de Ingresar, Registro y Salir usan estos endpoints. Documentación en [API.md](API.md). Límite de 5 intentos fallidos cada 15 minutos. |
| 6 | Todo depende del administrador | La cuenta se aprueba sola si el correo está confirmado y el DNI se verificó con RENIEC (ver [DNI_RENIEC.md](DNI_RENIEC.md)); si el OCR lee otro número, va a revisión. Los casos dudosos (no coincide o no se pudo validar) quedan en la cola del administrador con el motivo visible en la ficha. La recuperación de contraseña ya no requiere al administrador. Él conserva la gestión de usuarios, las cuentas de entidades y los casos dudosos. |
| 7 | Cuenta de demostración | Botón «Probar demo» en la portada. Los reportes de la cuenta demo no salen en el mapa ni en los listados públicos, no generan alertas a las entidades y se borran solos a las 24 h (revisión cada hora). La cuenta demo no puede iniciar sesión con contraseña, recuperarla ni cambiarla. |
| 8 | Diseño responsive | Debajo de 900 px, barra compacta de 56 px con un menú hamburguesa que se cierra al elegir una opción, al tocar fuera o con Esc. Los enlaces del menú se acomodan en filas (`flex-wrap` + `gap`) y «Crear cuenta» tiene ancho automático. Probado en 360, 768, 1024 y 1440 px, sin desplazamiento horizontal. |
| 9 | Rendimiento | Las fotos de reportes y evidencias se reducen a 1600 px y se guardan en JPEG optimizado, con una miniatura de 480 px para las galerías. Imágenes con `loading="lazy"`. Leaflet solo se carga en las páginas que tienen mapa, y el mapa se crea cuando entra en pantalla. El CSS se minifica al arrancar y las respuestas se comprimen con gzip. Paginación de 15 elementos en Mis reportes, Apartados, Asignaciones, Alertas, Cuentas y Soporte. |
| 10 | Soporte | Página **Ayuda** con preguntas frecuentes, un formulario de contacto que genera un ticket `TK-AAAA-NNNN` (con correo de confirmación) y una vista del administrador para gestionarlos (**Soporte** en el menú). Botón de WhatsApp configurable y un asistente de preguntas frecuentes disponible siempre (funciona en el navegador). |

**No se hizo «code splitting»** porque el proyecto no usa empaquetador (webpack o Vite): los scripts ya están separados por página, y el modelo de IA de las fotos se descarga solo al usarlo. **El JavaScript no se minifica** para no arriesgar errores; gzip reduce su tamaño de transferencia en unos dos tercios.

## Archivos

**Nuevos:** `imagenes.py`, `cuentas_extra.py`, `api_auth.py`, `soporte.py`, `database/04_mejoras.sql`, `.env.example`, `API.md`, `MEJORAS.md`, `static/js/dni-foto.js`, `static/js/interfaz.js`, `templates/_dni_foto.html`, `_paginacion.html`, `_soporte_flotante.html`, `ayuda.html`, `completar_perfil.html`, `cuenta_mensaje.html`, `olvide_clave.html`, `restablecer.html`, `tickets.html`, `tests/test_mejoras.py`.

**Modificados:** `app.py` (registro, ingreso y recuperación usan los módulos nuevos; demo y paginación en los listados; compresión de fotos, gzip y CSS minificado), `recuperacion_correo.py` (SMTP y `PUBLIC_URL` desde variables de entorno), `database_backend.py` (después de un `rollback` vuelve a fijar el `search_path`), `requirements.txt` (Pillow y dnspython), `.gitignore`, `static/css/style.css`, `static/js/app.js` (mapas diferidos), las plantillas `base`, `landing`, `ingresar`, `registro`, `perfil`, `recuperar`, `cuenta_detalle`, `cuentas`, `mis_reportes`, `apartado`, `municipalidad` y `alertas`, y las pruebas `conftest.py`, `test_integracion.py` y `test_http_real.py`.

## Migraciones

- **PostgreSQL:** `database/04_mejoras.sql` crea `cuenta_extra` (correo, verificación, Google, demo y resultado de la validación del DNI), `token_cuenta` (enlaces de verificación y recuperación, refresh tokens) y `ticket_soporte`. La aplicación lo ejecuta sola si faltan las tablas y tiene permisos (por ejemplo, en Neon). En el PostgreSQL local ya se aplicó con el usuario administrador.
- **SQLite:** las mismas tablas se crean solas al arrancar.

## Variables de entorno

Ver [.env.example](.env.example). En tu PC, copia ese archivo como `.env`. En Render, ve a **Environment** y agrega:

| Variable | Para qué |
|---|---|
| `PUBLIC_URL` | `https://reportapuno.com`: enlaces de los correos y retorno de Google. |
| `SMTP_USUARIO`, `SMTP_CLAVE` | Gmail con contraseña de aplicación: verificación, recuperación y tickets. |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | Botón «Continuar con Google». |
| `DNI_PROVIDER`, `DNI_API_TOKEN` (y `DNI_API_URL`) | Validación del DNI con RENIEC (ver [DNI_RENIEC.md](DNI_RENIEC.md)). |
| `WHATSAPP_SOPORTE` | Número para el botón de WhatsApp (ej. `51951234567`). |
| `DNI_MIN_NITIDEZ`, `DNI_MIN_BRILLO`, `DNI_MAX_BRILLO` | Ajustan la exigencia de la foto del DNI. |

Si el correo no está configurado, el mensaje (con el enlace de verificación) se escribe en el registro (log) del servidor. Los enlaces de recuperación de contraseña solo se escriben ahí cuando el sistema corre en tu PC.

## Cómo probar cada punto

Pruebas automáticas: `python -m pytest -q` (87 pruebas en SQLite; con `PUNO_TEST_PG_CONFIG` también en PostgreSQL).

1. **DNI:** en Crear cuenta, sube una foto pequeña, oscura o borrosa. Aparece el mensaje en la vista previa y, si se envía igual, el servidor la rechaza.
2. **Correo:** regístrate con `alguien@dominio-que-no-existe.xyz` y verás que se rechaza. Con un correo real, abre el enlace que llega. Antes de abrirlo, «Reportar» te devuelve a «Mi cuenta».
3. **Recuperación:** Ingresar → «¿Olvidaste tu contraseña?» → escribe el correo → abre el enlace y cambia la clave. Si abres el mismo enlace otra vez, aparece «Enlace no disponible».
4. **Google:** configura las credenciales, pulsa «Continuar con Google» y completa el DNI y la foto. La cuenta queda con el correo ya confirmado.
5. **API:** usa los ejemplos con `curl` de API.md. Con 6 contraseñas incorrectas seguidas recibes `429`.
6. **Aprobación automática:** con `DNI_PROVIDER=mock`, regístrate con el DNI `12345678` y confirma el correo: la cuenta pasa sola a «Verificado». Con un DNI que no se pudo verificar, el administrador ve el motivo en la ficha del usuario.
7. **Demo:** en la portada pulsa «Probar demo» y registra un reporte. No aparece en el mapa de otro ciudadano ni en las alertas de la entidad.
8. **Responsive:** abre el sitio a 360, 768, 1024 y 1440 px (F12 → modo dispositivo). Debajo de 900 px aparece el botón ☰.
9. **Rendimiento:** sube una foto grande y revisa que en `static/uploads/fotos/` quede un `.jpg` de máximo 1600 px y su `min_...jpg`. En F12 → Red, las páginas muestran `Content-Encoding: gzip`.
10. **Soporte:** Ayuda → envía una consulta y recibes un código `TK-…`. El administrador la ve en «Soporte». Pulsa «?» abajo a la derecha y escribe «olvidé mi contraseña».

---

# Ajustes para Render (plan gratuito)

Render gratis bloquea SMTP (puertos 25, 465 y 587), borra el disco en cada deploy o reinicio, duerme el servicio tras un rato sin visitas y no tiene Cron Jobs. Cambios hechos para funcionar así:

| # | Problema | Solución |
|---|---|---|
| 1 | SMTP bloqueado | `enviar_correo()` (recuperacion_correo.py) elige el proveedor con `CORREO_PROVEEDOR=smtp\|brevo\|resend\|log`. Brevo y Resend se usan por API HTTP con `requests` y un tiempo de espera de 10 s. El envío es en segundo plano; si falla, el error queda en el log sin la clave de API. SMTP queda para uso local. |
| 2 | El disco se borra | `almacenamiento.py`: interfaz `guardar/leer/eliminar/url` con dos versiones. **local** usa el disco más la copia en PostgreSQL de `almacen.py`. **s3** usa boto3 con `endpoint_url` (Cloudflare R2, Supabase Storage). Las fotos del DNI y de perfil van al bucket privado, y las fotos de reportes, miniaturas y evidencias al bucket "público". Después de revisar los permisos de siempre, la app redirige a una **URL firmada de 5 minutos**; `/admin/dni/<nombre>` funciona solo para el administrador. La limpieza de la demo y cualquier borrado eliminan también el objeto del bucket. Para subir lo que ya existe: `python migrar_archivos.py --simular` y luego `python migrar_archivos.py`. |
| 3 | No hay Cron Jobs | `tareas.py`: `POST /tareas/ejecutar` con la cabecera `X-Tareas-Token` (comparada con `hmac.compare_digest` contra `TAREAS_TOKEN`). Ejecuta la limpieza de la demo, el reintento de DNI y la purga de contadores viejos. Un candado en la tabla `tarea_estado` evita que dos ejecuciones corran a la vez (vence solo a los 10 min) y ahí queda la fecha, el origen y el resultado. Respaldo: si una visita normal ve que pasó más de 1 h, las lanza en segundo plano. `.github/workflows/tareas.yml` llama al endpoint cada hora. |
| 4 | Mock en producción | Una cuenta verificada con `fuente_verificacion = "mock"` **nunca** se aprueba sola (salvo la demo): queda en la cola con el motivo "verificado con el proveedor de prueba". Si `DNI_PROVIDER=mock`, el administrador ve un aviso fijo en su panel. |
| 5 | Varios workers | Los contadores de intentos (inicio de sesión, `/api/dni/validar` y formularios de recuperación y soporte) están en la tabla `limite_intento` (`limites.py`), compartida por todos los workers e instancias. |
| 6 | Sin Tesseract | Si no hay OCR, la foto del DNI debe tener forma de tarjeta (proporción de 1,4 a 1,75), revisado en el navegador y en el servidor. Al arrancar, el log indica si el OCR está activo, el almacenamiento, el proveedor de correo y el de DNI. |

**Archivos nuevos:** `almacenamiento.py`, `limites.py`, `tareas.py`, `migrar_archivos.py`, `database/06_plan_gratuito.sql` (tablas `limite_intento` y `tarea_estado`), `.github/workflows/tareas.yml`, `tests/test_plan_gratuito.py`.

**Archivos modificados:** `recuperacion_correo.py`, `app.py`, `cuentas_extra.py`, `dni_servicio.py`, `imagenes.py`, `templates/base.html`, `templates/_dni_foto.html`, `static/js/dni-foto.js`, `static/js/app.js`, `requirements.txt` (`requests`, `boto3`), `.env.example`, `tests/conftest.py`, `tests/test_dni.py` y `tests/test_mejoras.py`. Las pruebas que esperaban aprobación automática ahora usan un proveedor que no es "mock". En total: **170 pruebas** (SQLite y PostgreSQL), sin llamadas reales a APIs.

## Checklist de despliegue gratuito

**1. Correo (Brevo o Resend)**
- [ ] **Brevo** (300 correos al día gratis): crea una cuenta en brevo.com y entra a *Senders, Domains & Dedicated IPs → Domains → Add a domain* → `reportapuno.com`. Copia los registros DNS que te da (TXT de Brevo, DKIM y DMARC) en Vercel → Dominios → reportapuno.com → Registros DNS y pulsa *Verify*. Agrega el remitente `no-responder@reportapuno.com` y crea la clave en *SMTP & API → API Keys*.
- [ ] **o Resend** (3000 al mes gratis): en resend.com ve a *Domains → Add domain* → `reportapuno.com`, copia en Vercel los registros MX, TXT (SPF) y DKIM que indica, pulsa *Verify* y crea la clave en *API Keys*.

**2. Buckets (Cloudflare R2 o Supabase Storage)**
- [ ] **R2** (10 GB gratis): en el panel de Cloudflare, abre *R2 → Create bucket* y crea `puno-reportes` y `puno-privado`, **sin** acceso público. En *Manage R2 API Tokens → Create API token* elige el permiso *Object Read & Write* para esos dos buckets y copia el Access Key ID, el Secret y el endpoint `https://<ACCOUNT_ID>.r2.cloudflarestorage.com`.
- [ ] **o Supabase** (1 GB gratis): en *Storage → New bucket* crea los dos buckets como **privados**. En *Project Settings → Storage → S3 Connection* activa la conexión y crea una clave de acceso. El endpoint es `https://<proyecto>.supabase.co/storage/v1/s3` y la región, la de tu proyecto.
- [ ] En tu PC, con las variables `S3_*` en `.env`: `python migrar_archivos.py --simular` y después `python migrar_archivos.py`.

**3. Variables en Render → Environment**
- [ ] `PUNO_SECRET_KEY`, `DATABASE_URL` (Neon) y `PUBLIC_URL=https://reportapuno.com`
- [ ] `CORREO_PROVEEDOR=brevo` (o `resend`), `CORREO_API_KEY`, `CORREO_REMITENTE=no-responder@reportapuno.com` y `CORREO_REMITENTE_NOMBRE=Puno Reporta`
- [ ] `ALMACENAMIENTO=s3`, `S3_ENDPOINT`, `S3_ACCESS_KEY`, `S3_SECRET_KEY`, `S3_BUCKET_PUBLICO`, `S3_BUCKET_PRIVADO` y `S3_REGION` (`auto` en R2)
- [ ] `DNI_PROVIDER=apisnetpe` (o `decolecta`) y `DNI_API_TOKEN`. Con `mock` nada se aprueba solo y el administrador ve el aviso.
- [ ] `TAREAS_TOKEN`: un valor largo y aleatorio, por ejemplo `python -c "import secrets;print(secrets.token_urlsafe(32))"`
- [ ] `GOOGLE_CLIENT_ID` y `GOOGLE_CLIENT_SECRET` (opcional) y `WHATSAPP_SOPORTE` (opcional)
- [ ] Guarda y espera el deploy. En *Logs* debe aparecer la línea `[inicio] ... almacenamiento: s3 · correo: brevo · DNI: apisnetpe`.

**4. Google OAuth**
- [ ] En console.cloud.google.com crea un proyecto y abre *APIs y servicios → Pantalla de consentimiento de OAuth* (tipo externo, con nombre, correo de soporte y dominio `reportapuno.com`).
- [ ] En *Credenciales → Crear credenciales → ID de cliente de OAuth → Aplicación web*:
  - Orígenes autorizados: `https://reportapuno.com`
  - URI de redireccionamiento autorizado: `https://reportapuno.com/auth/google/callback`
- [ ] Copia el ID y el secreto en Render. Publica la app (*Publicar aplicación*) para que entren usuarios fuera de la lista de prueba.

**5. Cron externo (tareas cada hora)**
- [ ] **GitHub Actions** (ya incluido): en el repositorio ve a *Settings → Secrets and variables → Actions*, crea el secret `TAREAS_TOKEN` (el mismo valor de Render) y, si quieres, la variable `PUNO_URL`. Pruébalo en *Actions → Tareas programadas → Run workflow*. GitHub pausa los workflows programados tras 60 días sin actividad en el repositorio.
- [ ] **o cron-job.org** (alternativa o respaldo): crea una cuenta y luego *Create cronjob*:
  - URL: `https://reportapuno.com/tareas/ejecutar`
  - Cada hora
  - En *Advanced*: método **POST**, cabecera `X-Tareas-Token: <tu token>` y tiempo de espera de 60 s o más.
- [ ] Comprueba la respuesta `{"ok": true, "resultado": {...}}`. Un `409` significa que ya se estaban ejecutando.

**6. Comprobación final**
- [ ] Registra una cuenta de prueba: llega el correo de confirmación, la foto del DNI aparece en el bucket privado y la cuenta se aprueba sola al confirmar el correo (con un proveedor de DNI real).
- [ ] Reinicia el servicio en Render (*Manual Deploy → Restart*) y revisa que las fotos de reportes y del DNI se sigan viendo.
