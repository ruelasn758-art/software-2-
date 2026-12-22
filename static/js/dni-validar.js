// Valida el DNI con RENIEC (a través de POST /api/dni/validar, en el servidor) y autocompleta los nombres.
// El token del proveedor nunca llega al navegador.
(() => {
  const caja = document.getElementById("dni-identidad");
  if (!caja) return;
  const dni = document.getElementById("dni");
  const estado = document.getElementById("dni-estado");
  const campos = ["nombres", "apellido_paterno", "apellido_materno"].map((n) => caja.querySelector(`[name=${n}]`));
  let ultimo = "";
  let resultado = "sin_consultar"; // encontrado | no_encontrado | pendiente | sin_consultar

  const aviso = (texto, tipo) => { estado.textContent = texto; estado.className = `dni-estado ${tipo || ""}`; };
  const editables = (si) => campos.forEach((c) => { c.readOnly = !si; c.required = si; });

  dni.addEventListener("input", () => {
    dni.value = dni.value.replace(/\D/g, "").slice(0, 8);
    if (dni.value !== ultimo) resultado = "sin_consultar";
  });

  let enCurso = null; // [número, promesa]: evita repetir la misma consulta (blur y change llegan juntos)
  const consultar = () => {
    const numero = dni.value;
    if (enCurso && enCurso[0] === numero) return enCurso[1];
    if (numero === ultimo && resultado !== "sin_consultar") return Promise.resolve();
    if (!/^\d{8}$/.test(numero)) {
      if (numero) aviso("El DNI debe tener 8 dígitos numéricos.", "error");
      return Promise.resolve();
    }
    const promesa = pedir(numero).finally(() => { if (enCurso && enCurso[1] === promesa) enCurso = null; });
    enCurso = [numero, promesa];
    return promesa;
  };

  const pedir = async (numero) => {
    ultimo = numero;
    aviso("Consultando RENIEC…", "cargando");
    try {
      const r = await fetch(caja.dataset.api, {
        method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json", "Accept": "application/json" },
        body: JSON.stringify({ dni: numero }),
      });
      const datos = await r.json();
      if (r.ok && datos.valido) {
        resultado = "encontrado";
        campos[0].value = datos.nombres; campos[1].value = datos.apellido_paterno; campos[2].value = datos.apellido_materno;
        editables(false);
        aviso("✓ DNI verificado con RENIEC.", "ok");
      } else if (r.status === 404) {
        resultado = "no_encontrado";
        campos.forEach((c) => { c.value = ""; });
        editables(false);
        aviso(datos.error, "error");
      } else if (r.status === 503) {
        resultado = "pendiente";
        editables(true);
        aviso(datos.error, "aviso");
      } else {
        resultado = "sin_consultar";
        ultimo = "";
        aviso(datos.error || "No se pudo consultar el DNI.", "error");
      }
    } catch (e) {
      resultado = "pendiente";
      ultimo = "";
      editables(true);
      aviso("No hay conexión para verificar el DNI. Escribe tus nombres y apellidos; lo verificaremos después.", "aviso");
    }
  };

  // Sin JavaScript los campos quedan editables; con JavaScript se llenan desde RENIEC.
  editables(false);
  dni.addEventListener("blur", consultar);
  // Enter en el DNI consulta RENIEC en vez de enviar el formulario incompleto.
  dni.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); consultar(); } });
  dni.addEventListener("change", consultar);
  if (dni.value) consultar();

  // El formulario no se envía si el DNI no existe en RENIEC.
  window.PunoDniReniec = {
    async listo() {
      if (resultado === "sin_consultar" && /^\d{8}$/.test(dni.value)) await consultar();
      if (resultado === "no_encontrado") { dni.focus(); return false; }
      return true;
    },
  };
  dni.form.addEventListener("submit", async (e) => {
    if (dni.form.dataset.api) return; // el formulario de registro ya consulta PunoDniReniec antes de enviar
    if (resultado !== "no_encontrado") return;
    e.preventDefault();
    aviso("No encontramos ese DNI en RENIEC. Revisa el número.", "error");
    dni.focus();
  });
})();
