// Verificación de stock: buscar/filtrar, diferencia en vivo, rellenar con lo del sistema, conteo a ciegas y confirmación.
(function () {
  const form = document.querySelector("[data-verificar]");
  if (!form) return;
  const filas = [...form.querySelectorAll("tr[data-fila]")];
  const q = form.querySelector("[data-v-q]");
  const cat = form.querySelector("[data-v-cat]");
  const soloAContar = form.querySelector("[data-v-acontar]");
  const soloFaltan = form.querySelector("[data-v-faltan]");
  const ciego = form.querySelector("[data-v-ciego]");
  const btnRellenar = form.querySelector("[data-v-rellenar]");
  const contador = form.querySelector("[data-v-contador]");
  const visiblesEl = form.querySelector("[data-v-visibles]");
  const guardar = form.querySelector("[data-v-guardar]");
  const norm = (t) => (t || "").normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase();
  const input = (f) => f.querySelector("[data-celda]");
  const escrita = (f) => input(f).value.trim() !== "";
  const obs = (f) => f.querySelector("[data-obs]");
  const conObs = (f) => obs(f) && obs(f).value.trim() !== "";
  const hay = (f) => parseInt(f.dataset.hay, 10) || 0;

  function filtrar() {
    const texto = norm(q.value.trim());
    let n = 0;
    filas.forEach((f) => {
      const d = f.dataset;
      let ok = true;
      if (texto && !(norm(d.nombre).includes(texto) || norm(d.codigo).includes(texto))) ok = false;
      if (ok && cat.value && d.categoria !== cat.value) ok = false;
      if (ok && soloAContar.checked && hay(f) === 0) ok = false;
      if (ok && soloFaltan.checked && escrita(f)) ok = false;
      f.hidden = !ok;
      if (ok) n++;
    });
    visiblesEl.textContent = "(" + n + " de " + filas.length + ")";
  }

  function contar() {
    let contados = 0, difs = 0, aContarHechos = 0, aContar = 0;
    filas.forEach((f) => {
      const celda = f.querySelector("[data-dif]");
      const t = input(f).value.trim();
      if (hay(f) !== 0) aContar++;
      f.classList.toggle("p-obs-sin-conteo", conObs(f) && t === "");   // observación escrita pero sin cantidad contada
      if (t === "" || !/^-?\d+$/.test(t)) { celda.textContent = ""; f.classList.remove("editada", "p-fila-dif"); return; }
      const dif = parseInt(t, 10) - hay(f);
      contados++;
      if (hay(f) !== 0) aContarHechos++;
      f.classList.add("editada");
      f.classList.toggle("p-fila-dif", dif !== 0);
      if (dif !== 0) difs++;
      celda.innerHTML = dif === 0 ? "✓" : '<span class="p-dif ' + (dif > 0 ? "mas" : "menos") + '">' + (dif > 0 ? "+" : "") + dif + "</span>";
    });
    const faltan = aContar - aContarHechos;
    contador.textContent = contados
      ? contados + " contado" + (contados === 1 ? "" : "s") + " · " + difs + " con diferencia" + (faltan ? " · faltan " + faltan + " con stock" : "")
      : "Aún no contaste nada.";
    guardar.disabled = contados === 0;
  }

  [q, cat, soloAContar, soloFaltan].forEach((e) => e.addEventListener("input", () => { filtrar(); }));
  form.addEventListener("input", contar);

  ciego.addEventListener("change", () => {
    form.classList.toggle("p-ciego", ciego.checked);
    btnRellenar.disabled = ciego.checked;  // rellenar con lo del sistema contradice el conteo a ciegas
  });

  btnRellenar.addEventListener("click", () => {
    const vacias = filas.filter((f) => !f.hidden && !escrita(f) && hay(f) > 0);  // solo los que tienen stock en el sistema
    if (!vacias.length) { alert("No hay casillas vacías para rellenar en lo que ves ahora."); return; }
    if (!confirm("Se pondrá lo que dice el sistema en " + vacias.length + " casilla(s) vacía(s). Úsalo solo si de verdad contaste y coincide; corrige después las que no cuadren. ¿Continuar?")) return;
    vacias.forEach((f) => { input(f).value = hay(f); });
    contar(); filtrar();
  });

  // Enter baja a la casilla de abajo (no envía el formulario); en la observación solo evita enviar por accidente
  form.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" || !e.target.matches("[data-celda], [data-obs]")) return;
    e.preventDefault();
    const campo = e.target.matches("[data-obs]") ? obs : input;
    const sig = filas.slice(filas.indexOf(e.target.closest("tr")) + 1).find((f) => !f.hidden);
    if (sig) { campo(sig).focus(); campo(sig).select(); }
  });

  form.addEventListener("submit", (e) => {
    if (form.dataset.enviando) { e.preventDefault(); return; }
    const huerfanas = filas.filter((f) => conObs(f) && !escrita(f));
    if (huerfanas.length) {
      e.preventDefault();
      huerfanas[0].scrollIntoView({ block: "center" });
      input(huerfanas[0]).focus();
      alert("Escribiste observación en " + huerfanas.length + " producto(s) sin la cantidad contada (quedaron resaltados). Escribe cuánto contaste o borra la observación.");
      return;
    }
    const contados = filas.filter(escrita).length;
    const difs = filas.filter((f) => escrita(f) && parseInt(input(f).value, 10) !== hay(f)).length;
    if (!confirm("Vas a guardar la verificación: " + contados + " producto(s) contado(s), " + difs + " con diferencia.\n\nEsto NO cambia el stock; un administrador revisará las diferencias.\n\n¿Guardar?")) { e.preventDefault(); return; }
    form.dataset.enviando = "1";
    guardar.disabled = true;
  });

  filtrar(); contar();
})();
