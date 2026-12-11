# API de autenticación · Puno Reporta

Base: `https://reportapuno.com` (o `http://127.0.0.1:5000` en local). Todas las respuestas son JSON.

- **Access token**: JWT firmado (HS256), dura **15 minutos**. Se envía en la cabecera `Authorization: Bearer <access_token>`.
- **Refresh token**: dura **7 días**, es de un solo uso (cada `/refresh` entrega uno nuevo y anula el anterior). En la base solo se guarda su huella SHA-256.
- **Límite de intentos**: 5 contraseñas incorrectas por usuario y dirección IP (o 20 por IP) bloquean el inicio de sesión durante 15 minutos (`429 Too Many Requests` con la cabecera `Retry-After`).
- La propia web usa estos endpoints con `"sesion": true`, que además abre la sesión del navegador.

## POST /api/auth/login

```json
{ "usuario": "mariaq", "clave": "••••••", "sesion": false }
```

`200`:

```json
{
  "access_token": "eyJhbGciOi...", "token_type": "Bearer", "expires_in": 900,
  "refresh_token": "Qm9...", "refresh_expires_in": 604800,
  "usuario": { "id": 3, "usuario": "mariaq", "nombre": "Maria Quispe Mamani", "rol": "ciudadano",
               "estado": "Verificado", "correo_pendiente": false, "demo": false }
}
```

Errores: `401` usuario o contraseña incorrectos · `403` cuenta suspendida · `429` demasiados intentos.

## POST /api/auth/register

`multipart/form-data` (lleva la foto del DNI). Campos: `dni`, `nombres`, `apellido_paterno`, `apellido_materno` (solo se usan si RENIEC no responde; si responde, se guarda el nombre oficial), `telefono`, `direccion`, `referencia` (opcional), `correo`, `usuario`, `clave`, `clave2`, `dni_foto` (JPG/PNG/WEBP, ≤ 5 MB, ≥ 800×500 px, nítida y con buena luz), `consentimiento=1` (obligatorio, Ley N.° 29733) y `sesion` (opcional). Un DNI que no existe en RENIEC devuelve `400`.

`201`: los mismos tokens que el login, más `"mensaje"`. Se envía un correo para confirmar la dirección; hasta confirmarla la cuenta no puede reportar.

`400`:

```json
{ "error": "Revisa los datos del registro.", "errores": ["El DNI debe tener 8 dígitos.", "La foto del DNI está borrosa..."] }
```

## POST /api/auth/refresh

```json
{ "refresh_token": "Qm9..." }
```

`200`: un par nuevo de tokens · `401`: refresh token vencido, ya usado o revocado.

## POST /api/auth/logout

```json
{ "refresh_token": "Qm9..." }
```

`200 {"ok": true}`. Revoca el refresh token y cierra la sesión del navegador, si la hay.

## GET /api/auth/me

Cabecera `Authorization: Bearer <access_token>`. `200`: el objeto `usuario`. `401`: token inválido o vencido.

## POST /api/dni/validar

Valida un DNI con RENIEC y devuelve los nombres. Está documentado en [DNI_RENIEC.md](DNI_RENIEC.md).

## Ejemplo con curl

```bash
curl -s -X POST http://127.0.0.1:5000/api/auth/login \
     -H "Content-Type: application/json" -d '{"usuario":"mariaq","clave":"TU_CLAVE"}'
curl -s http://127.0.0.1:5000/api/auth/me -H "Authorization: Bearer ACCESS_TOKEN"
```

En Render (modo público), los `POST` desde un navegador deben venir del mismo sitio (cabecera `Origin`). Los clientes que no son navegadores (apps, Postman, curl) no envían `Origin` y se aceptan en `/api/auth/*`.
