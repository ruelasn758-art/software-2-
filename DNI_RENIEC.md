# Validación del DNI con RENIEC

El registro sigue pidiendo **el número y la foto del DNI**. Además, el número se consulta en RENIEC a través de un proveedor de API para autocompletar los nombres, impedir el registro con un DNI que no existe y aprobar sola la cuenta cuando el DNI y el correo están verificados.

## Cómo está armado

```
Navegador ──POST /api/dni/validar { dni }──> Flask ──> DniService ──> DniProvider
                                               │        (caché 24 h)    ├─ HttpDniProvider "apisnetpe"
                                               │                        ├─ HttpDniProvider "decolecta"
                                               └─ auditoria_dni         └─ MockDniProvider "mock"
```

- Todo está en [dni_servicio.py](dni_servicio.py). El navegador **nunca** recibe el token: solo llama a nuestro endpoint.
- **Cambiar de proveedor:** cambia `DNI_PROVIDER`. Para agregar uno nuevo, añade una entrada en `PROVEEDORES` (URL y nombres de los campos) o crea una clase que herede de `DniProvider` y tenga el método `consultar(dni)`.
- **Robustez:**
  - Tiempo de espera de 5 s.
  - Errores del proveedor: `401/403` (token inválido o plan agotado), `404/422` (DNI no encontrado), `429` (demasiadas consultas), `5xx` o sin conexión (proveedor caído).
  - Caché de 24 h: guarda las respuestas encontradas y las de «no encontrado», pero no los errores.
- **Si el proveedor falla, el registro no se bloquea:** la cuenta queda «pendiente de verificación» en la cola del administrador. Una tarea revisa cada hora (y también al ejecutar `python dni_servicio.py`) los DNI pendientes y, si los nombres coinciden, la verificación y la aprobación se completan solas.
- **Límite:** 5 consultas por minuto por IP y por usuario en `/api/dni/validar`, para que no se use como buscador de datos de terceros (`429` con `Retry-After`).

## Endpoint

`POST /api/dni/validar` con `{"dni": "12345678"}`:

| Respuesta | Cuándo |
|---|---|
| `200 {"valido": true, "nombres", "apellido_paterno", "apellido_materno"}` | El DNI existe. |
| `404 {"valido": false, "error"}` | El DNI no existe: el formulario no deja continuar. |
| `400 {"valido": false, "error"}` | No tiene 8 dígitos numéricos. |
| `503 {"valido": null, "pendiente": true, "error"}` | Proveedor caído o no configurado: se permite escribir los nombres a mano. |
| `429 {"valido": null, "error"}` | Se superó el límite de consultas. |

## Registro

1. El DNI acepta solo 8 dígitos, tanto en el navegador como en el servidor.
2. Al salir del campo se consulta RENIEC y se llenan **Nombres**, **Apellido paterno** y **Apellido materno** como campos de solo lectura. En el servidor siempre se guarda el nombre oficial, aunque alguien modifique el formulario.
3. Con un DNI inexistente aparece un mensaje claro y la cuenta no se crea.
4. Con **Google**, el nombre de Google se compara con el de RENIEC sin tildes, sin mayúsculas y sin importar el orden. Si no coincide, la cuenta va a revisión.
5. Se guarda `dni_verificado`, `fecha_verificacion` y `fuente_verificacion` (`apisnetpe`, `decolecta`, `mock` o `administrador`). **DNI verificado + correo confirmado = cuenta aprobada sola**; si falta algo, va a la cola del administrador con el motivo.

## Foto del DNI frente a RENIEC (OCR)

Con `OCR_SPACE_API_KEY` configurada, el servidor lee la foto del DNI con [OCR.space](https://ocr.space/ocrapi) (funciona en Render gratis, donde no se puede instalar Tesseract) y compara:

- **El número** de la foto con el DNI escrito (`ocr`: `coincide` / `no_coincide` / `ilegible`).
- **Los apellidos y el primer nombre** de la foto con los de RENIEC (`ocr_nombre`). Se toleran errores típicos del OCR, como una letra mal leída.

La cuenta solo se aprueba sola si RENIEC encuentra el DNI, el correo está confirmado y la foto no contradice a RENIEC. Si el número o los nombres de la foto no coinciden, o si la foto no se pudo leer, la cuenta va a la cola del administrador con el motivo. Sin `OCR_SPACE_API_KEY` (y sin Tesseract) solo se exige que la foto tenga forma de tarjeta.

**Clave gratis:** entra a https://ocr.space/ocrapi/freekey, escribe tu correo y te llega la clave. Agrégala en Render → **Environment** como `OCR_SPACE_API_KEY`. El plan gratuito permite 25 000 lecturas al mes y fotos de hasta 1 MB; el servidor reduce la foto antes de enviarla.

## Protección de datos (Ley N.° 29733)

- Casilla obligatoria de consentimiento con un enlace a la [política de privacidad](templates/privacidad.html) (`/privacidad`). Se guarda la fecha del consentimiento.
- Solo se guardan el DNI, los nombres y los apellidos; la respuesta completa del proveedor no se guarda.
- La tabla `auditoria_dni` registra qué DNI se consultó, quién lo hizo (usuario o IP), cuándo, desde dónde (`api`, `registro` o `reintento`), el resultado y el proveedor. **No guarda el token** ni los datos devueltos.
- En el sitio público, toda visita por `http` se redirige a `https` y se envía la cabecera `Strict-Transport-Security`.

## Migración

`database/05_dni_reniec.sql` agrega las columnas a `cuenta_extra` y crea `auditoria_dni`. La aplicación lo aplica sola si tiene permisos (Neon); en el PostgreSQL local ya se aplicó con el administrador. En SQLite se crean solas.

## Cómo obtener el token

**apis.net.pe** (`DNI_PROVIDER=apisnetpe`):

1. Entra a https://apis.net.pe y crea una cuenta. Algunos planes redirigen al panel de Decolecta, la misma empresa.
2. En el panel, copia tu **token** (API key).
3. En Render → **Environment** agrega `DNI_PROVIDER=apisnetpe` y `DNI_API_TOKEN=<tu token>`. No hace falta `DNI_API_URL`, salvo que el proveedor indique otra dirección.
4. Guarda y espera el nuevo despliegue.

**Decolecta** (`DNI_PROVIDER=decolecta`): igual, desde https://decolecta.com, con el token de su panel.

Revisa en el panel del proveedor el límite de consultas de tu plan. La caché y el límite por IP ayudan a no agotarlo.

## Cómo probar

- **Sin token (desarrollo):** pon `DNI_PROVIDER=mock` en `.env` o en Render. DNI ficticios:

  | DNI | Resultado |
  |---|---|
  | `12345678` | MARIA ELENA QUISPE MAMANI |
  | `87654321` | JUAN CARLOS MAMANI CONDORI |
  | `45678912` | ROSA CHOQUE APAZA |
  | `74185296` | LUIS ALBERTO FLORES TICONA |
  | `99999999` | Proveedor caído (el registro continúa como pendiente) |
  | `88888888` | Límite del proveedor agotado |
  | cualquier otro | No existe en RENIEC |

  La **cuenta demo** siempre usa estos DNI ficticios.
  **Importante:** con el proveedor de prueba ninguna cuenta real se aprueba sola. Quedan en la cola del administrador con el motivo "verificado con el proveedor de prueba", y el administrador ve un aviso mientras `DNI_PROVIDER=mock`.
- **Pruebas automáticas:** `python -m pytest -q tests/test_dni.py`. Cubren un DNI válido, uno inexistente, el formato inválido, el proveedor caído (401, 429, 5xx, sin red), el límite excedido, la caché, la auditoría, el reintento, la comparación con Google y el consentimiento.
- **Endpoint con curl** (servidor local):

  ```bash
  curl -s -X POST http://127.0.0.1:5000/api/dni/validar -H "Content-Type: application/json" -d '{"dni":"12345678"}'
  ```
