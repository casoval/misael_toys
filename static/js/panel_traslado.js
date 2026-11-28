// Traslado de varios productos: buscar/filtrar, botón «todo», vista previa de cómo quedará el stock y contador.
(function () {
  const sel = document.querySelector("[data-origen-sel]");
  if (sel) sel.addEventListener("change", () => { if (sel.value) sel.form.submit(); });   // al elegir el origen, carga sus productos

  const form = document.querySelector("[data-traslado]");
  if (!form) return;
  const filas = [...form.querySelectorAll("tr[data-fila]")];
  if (!filas.length) return;   // el origen no tiene productos con stock: no hay nada que armar
  const q = form.querySelector("[data-t-q]");
  const cat = form.querySelector("[data-t-cat]");
  const soloEscritos = form.querySelector("[data-t-escritos]");
  const destinoSel = form.querySelector("[data-destino-sel]");
  const contador = form.querySelector("[data-t-contador]");
  const visiblesEl = form.querySelector("[data-t-visibles]");
  const guardar = form.querySelector("[data-t-guardar]");
  const origen = form.dataset.origen;
  const norm = (t) => (t || "").normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase();
  const celda = (f) => f.querySelector("[data-celda]");
  const cantidad = (f) => { const t = celda(f).value.trim(); return /^\d+$/.test(t) ? parseInt(t, 10) : null; };
  const escrita = (f) => celda(f).value.trim() !== "";
  const invalida = (f) => escrita(f) && (cantidad(f) === null || cantidad(f) <= 0 || cantidad(f) > parseInt(celda(f).dataset.hay, 10));

  function filtrar() {
    if (!q) return;
    const texto = norm(q.value.trim());
    let n = 0;
    filas.forEach((f) => {
      const d = f.dataset;
      let ok = true;
      if (texto && !(norm(d.nombre).includes(texto) || norm(d.codigo).includes(texto))) ok = false;
      if (ok && cat.value && d.categoria !== cat.value) ok = false;
      if (ok && soloEscritos.checked && !escrita(f)) ok = false;
      f.hidden = !ok;
      if (ok) n++;
    });
    visiblesEl.textContent = "(" + n + " de " + filas.length + ")";
  }

  function refrescar() {
    const nombreDestino = destinoSel.value ? destinoSel.options[destinoSel.selectedIndex].text : "";
    let prods = 0, unidades = 0, malas = 0;
    filas.forEach((f) => {
      const hay = parseInt(celda(f).dataset.hay, 10), n = cantidad(f);
      const prev = f.querySelector("[data-prev]"), enDest = f.querySelector("[data-en-destino]");
      const dest = destinoSel.value ? (JSON.parse(f.dataset.destinos)[destinoSel.value] || 0) : null;
      f.classList.toggle("editada", escrita(f) && !invalida(f));
      f.classList.toggle("p-obs-sin-conteo", invalida(f));
      if (escrita(f) && !invalida(f)) {
        prods++; unidades += n;
        prev.textContent = "→ en " + origen + " quedará " + (hay - n);
        prev.hidden = false;
        enDest.textContent = dest === null ? "—" : "hay " + dest + " → quedará " + (dest + n);
      } else {
        prev.hidden = true;
        enDest.textContent = dest === null ? "—" : "hay " + dest;
        if (invalida(f)) malas++;
      }
    });
    const th = form.querySelector("[data-t-dest-th]");
    if (th) th.textContent = nombreDestino ? "En " + nombreDestino : "En destino";
    contador.textContent = malas
      ? malas + " cantidad(es) no válida(s): deben ser enteros entre 1 y lo que hay (resaltadas)."
      : prods ? prods + " producto" + (prods === 1 ? "" : "s") + " · " + unidades + " unidad" + (unidades === 1 ? "" : "es") + " por trasladar"
              : "Aún no escribiste nada.";
    guardar.disabled = prods === 0 || malas > 0;
  }

  [q, cat, soloEscritos].filter(Boolean).forEach((e) => e.addEventListener("input", filtrar));
  destinoSel.addEventListener("change", refrescar);
  form.addEventListener("input", (e) => { if (e.target.matches("[data-celda]")) { refrescar(); if (soloEscritos && soloEscritos.checked) filtrar(); } });
  form.addEventListener("click", (e) => {
    const b = e.target.closest("[data-todo]");
    if (!b) return;
    const c = celda(b.closest("tr")); c.value = c.dataset.hay; refrescar();
  });

  // Enter baja a la casilla de abajo (no envía el formulario)
  form.addEventListener("keydown", (e) => {
    if (e.key !== "Enter") return;
    if (e.target.matches("[data-celda]")) {
      e.preventDefault();
      let sig = e.target.closest("tr").nextElementSibling;
      while (sig && sig.hidden) sig = sig.nextElementSibling;
      const c = sig && celda(sig);
      if (c) { c.focus(); c.select(); }
    } else if (e.target.matches("[data-t-q], input[name=nota]")) {
      e.preventDefault();
    }
  });
  form.addEventListener("focusin", (e) => { if (e.target.matches("[data-celda]")) e.target.select(); });
  form.addEventListener("wheel", () => { if (document.activeElement && document.activeElement.type === "number") document.activeElement.blur(); }, { passive: true });

  window.addEventListener("beforeunload", (e) => {
    if (filas.some(escrita) && !form.dataset.enviando) { e.preventDefault(); e.returnValue = ""; }
  });
  form.addEventListener("submit", (e) => {
    if (form.dataset.enviando) { e.preventDefault(); return; }   // doble clic: no se envía dos veces
    if (!destinoSel.value) { e.preventDefault(); alert("Elige a qué lugar van los productos."); destinoSel.focus(); return; }
    const hechas = filas.filter((f) => escrita(f) && !invalida(f));
    const unidades = hechas.reduce((n, f) => n + cantidad(f), 0);
    const destino = destinoSel.options[destinoSel.selectedIndex].text;
    if (!confirm("Vas a trasladar " + hechas.length + " producto(s), " + unidades + " unidad(es) en total,\nde " + origen + " a " + destino + ".\n\n¿Guardar el traslado?")) { e.preventDefault(); return; }
    form.dataset.enviando = "1";
    guardar.disabled = true;
  });

  filtrar();
  refrescar();
})();
