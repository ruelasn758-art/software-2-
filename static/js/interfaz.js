// Menú hamburguesa, cierre de sesión por la API y asistente de preguntas frecuentes.
(() => {
  // ---------- Menú compacto (pantallas de menos de 900 px)
  document.querySelectorAll(".barra-menu").forEach((barra) => {
    const boton = barra.querySelector(".menu-toggle");
    const menu = barra.querySelector("nav");
    if (!boton || !menu) return;
    const cerrar = () => {
      barra.classList.remove("menu-abierto");
      boton.setAttribute("aria-expanded", "false");
      boton.setAttribute("aria-label", "Abrir menú");
    };
    boton.addEventListener("click", () => {
      const abierto = barra.classList.toggle("menu-abierto");
      boton.setAttribute("aria-expanded", String(abierto));
      boton.setAttribute("aria-label", abierto ? "Cerrar menú" : "Abrir menú");
    });
    // Se cierra al elegir una opción, al tocar fuera o con Escape.
    menu.addEventListener("click", (e) => { if (e.target.closest("a")) cerrar(); });
    document.addEventListener("click", (e) => { if (!barra.contains(e.target)) cerrar(); });
    document.addEventListener("keydown", (e) => { if (e.key === "Escape") cerrar(); });
    window.matchMedia("(min-width: 901px)").addEventListener("change", cerrar);
  });

  // ---------- Salir usando POST /api/auth/logout (si falla, el enlace funciona igual)
  document.querySelectorAll("a[data-salir]").forEach((enlace) => {
    enlace.addEventListener("click", async (e) => {
      if (!window.fetch) return;
      e.preventDefault();
      try {
        const r = await fetch("/api/auth/logout", { method: "POST", credentials: "same-origin", headers: { "Accept": "application/json" } });
        if (r.ok) { window.location.assign("/"); return; }
      } catch (error) { /* se usa el enlace normal */ }
      window.location.assign(enlace.href);
    });
  });

  // ---------- Asistente de preguntas frecuentes (funciona en el navegador, 24/7)
  const raiz = document.getElementById("soporte-flotante");
  if (!raiz) return;
  const boton = raiz.querySelector(".flotante-chat");
  const panel = raiz.querySelector(".asistente");
  const mensajes = panel.querySelector(".asistente-mensajes");
  const form = panel.querySelector(".asistente-form");
  const entrada = form.querySelector("input");
  let faq = [], enlaces = {};
  try {
    faq = JSON.parse(document.getElementById("faq-datos").textContent);
    enlaces = JSON.parse(document.getElementById("faq-enlaces").textContent);
  } catch (e) { /* sin datos */ }

  const normalizar = (t) => t.toLowerCase().normalize("NFD").replace(/[̀-ͯ]/g, "").replace(/[^a-z0-9ñ ]/g, " ");
  const VACIAS = new Set("de la el los las un una y o a en mi me mis por que como para con no es se lo al del su tu yo hay".split(" "));
  const palabras = (t) => normalizar(t).split(/\s+/).filter((p) => p.length > 2 && !VACIAS.has(p));

  const decir = (texto, quien = "bot", extras = []) => {
    const burbuja = document.createElement("p");
    burbuja.className = `msg msg-${quien}`;
    burbuja.textContent = texto;
    extras.forEach(([etiqueta, url]) => {
      const a = Object.assign(document.createElement("a"), { href: url, textContent: etiqueta });
      if (url.startsWith("http")) { a.target = "_blank"; a.rel = "noopener"; }
      burbuja.append(document.createElement("br"), a);
    });
    mensajes.append(burbuja);
    mensajes.scrollTop = mensajes.scrollHeight;
  };

  const responder = (pregunta) => {
    const clave = palabras(pregunta);
    let mejor = null, puntos = 0;
    faq.forEach((f) => {
      const vocab = new Set(palabras(`${f.p} ${f.claves}`));
      const p = clave.reduce((s, w) => s + (vocab.has(w) ? 2 : [...vocab].some((v) => v.startsWith(w.slice(0, 5))) ? 1 : 0), 0);
      if (p > puntos) { mejor = f; puntos = p; }
    });
    if (mejor && puntos >= 2) {
      decir(mejor.r, "bot", [["Ver todas las preguntas", enlaces.ayuda]]);
    } else {
      const extras = [["Escribir a soporte", enlaces.contacto]];
      if (enlaces.whatsapp) extras.push(["Abrir WhatsApp", enlaces.whatsapp]);
      decir("No encontré una respuesta para eso. Puedes escribirnos y te daremos un código de seguimiento.", "bot", extras);
    }
  };

  const abrir = (abrirlo) => {
    panel.hidden = !abrirlo;
    boton.setAttribute("aria-expanded", String(abrirlo));
    if (abrirlo) {
      if (!mensajes.childElementCount) {
        decir("Hola, soy el asistente de Puno Reporta. Pregúntame cómo registrarte, reportar, recuperar tu contraseña o qué foto del DNI subir.");
      }
      entrada.focus();
    }
  };
  boton.addEventListener("click", () => abrir(panel.hidden));
  panel.querySelector(".asistente-cerrar").addEventListener("click", () => abrir(false));
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    const texto = entrada.value.trim();
    if (!texto) return;
    decir(texto, "yo");
    entrada.value = "";
    setTimeout(() => responder(texto), 250);
  });
})();
