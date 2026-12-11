// Vista previa y revisión de la foto del DNI en el navegador.
// Son las mismas reglas que valida el servidor (imagenes.py); el servidor siempre vuelve a comprobarlas.
(() => {
  const input = document.getElementById("dni_foto");
  if (!input) return;
  const figura = document.getElementById("dni-preview");
  const img = figura.querySelector("img");
  const estado = document.getElementById("dni-estado");
  const TIPOS = ["image/jpeg", "image/png", "image/webp"];
  const MAX = 5 * 1024 * 1024;
  let revision = Promise.resolve(true);

  const mostrar = (texto, ok) => {
    estado.textContent = texto;
    estado.className = ok ? "ok" : "error";
    figura.hidden = false;
  };

  // Brillo promedio y varianza del Laplaciano sobre una copia reducida (máx. 1000 px).
  const medir = (imagen) => {
    const escala = Math.min(1, 1000 / Math.max(imagen.naturalWidth, imagen.naturalHeight));
    const w = Math.max(3, Math.round(imagen.naturalWidth * escala));
    const h = Math.max(3, Math.round(imagen.naturalHeight * escala));
    const lienzo = Object.assign(document.createElement("canvas"), { width: w, height: h });
    const ctx = lienzo.getContext("2d", { willReadFrequently: true });
    ctx.drawImage(imagen, 0, 0, w, h);
    const px = ctx.getImageData(0, 0, w, h).data;
    const gris = new Float32Array(w * h);
    let suma = 0;
    for (let i = 0; i < w * h; i++) {
      gris[i] = 0.299 * px[i * 4] + 0.587 * px[i * 4 + 1] + 0.114 * px[i * 4 + 2];
      suma += gris[i];
    }
    let n = 0, media = 0, m2 = 0;
    for (let y = 1; y < h - 1; y++) {
      for (let x = 1; x < w - 1; x++) {
        const i = y * w + x;
        const lap = Math.max(-128, Math.min(127, gris[i - w] + gris[i + w] + gris[i - 1] + gris[i + 1] - 4 * gris[i]));
        n++;
        const d = lap - media;
        media += d / n;
        m2 += d * (lap - media);
      }
    }
    return { brillo: suma / (w * h), nitidez: n ? m2 / n : 0 };
  };

  const revisar = (archivo) => new Promise((resolver) => {
    if (!TIPOS.includes(archivo.type)) { mostrar("Formato no válido. Usa una foto JPG, PNG o WEBP.", false); return resolver(false); }
    if (archivo.size > MAX) { mostrar(`La foto pesa ${(archivo.size / 1048576).toFixed(1)} MB. El máximo es 5 MB.`, false); return resolver(false); }
    const url = URL.createObjectURL(archivo);
    img.onload = () => {
      const ancho = img.naturalWidth, alto = img.naturalHeight;
      if (Math.max(ancho, alto) < 800 || Math.min(ancho, alto) < 500) {
        mostrar(`La foto es muy pequeña (${ancho}×${alto} px). Debe medir al menos 800×500 px.`, false);
        return resolver(false);
      }
      const proporcion = Math.max(ancho, alto) / Math.min(ancho, alto);
      if (input.dataset.exigirProporcion === "1" && (proporcion < 1.4 || proporcion > 1.75)) {
        mostrar(`Recorta la foto al borde del DNI: debe tener forma de tarjeta (la tuya es ${proporcion.toFixed(2)}; se acepta de 1,4 a 1,75).`, false);
        return resolver(false);
      }
      const { brillo, nitidez } = medir(img);
      if (brillo < 60) { mostrar("La foto está muy oscura. Tómala con más luz.", false); return resolver(false); }
      if (brillo > 245) { mostrar("La foto tiene demasiado brillo o reflejo. Evita el flash directo.", false); return resolver(false); }
      if (nitidez < 60) { mostrar("La foto está borrosa. Apoya el celular, enfoca y vuelve a tomarla.", false); return resolver(false); }
      mostrar(`Foto lista (${ancho}×${alto} px). Revisa que se lean tu nombre y tu número de DNI.`, true);
      resolver(true);
    };
    img.onerror = () => { mostrar("No se pudo abrir la imagen. Elige otra foto.", false); resolver(false); };
    img.src = url;
  });

  input.addEventListener("change", () => {
    const archivo = input.files && input.files[0];
    if (!archivo) { figura.hidden = true; revision = Promise.resolve(true); return; }
    revision = revisar(archivo);
  });

  // Sin archivo se deja enviar: el servidor devuelve la lista completa de datos faltantes.
  window.PunoDni = { listo: () => (input.files && input.files[0] ? revision : Promise.resolve(true)) };
})();
