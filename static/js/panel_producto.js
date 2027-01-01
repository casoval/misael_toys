// Formulario de producto: añadir filas de «otros filamentos» y no ofrecer el principal ni repetir.
document.addEventListener("DOMContentLoaded", function () {
  const cuerpo = document.getElementById("fil-filas");
  const plantilla = document.getElementById("fil-plantilla");
  const total = document.getElementById("id_fil-TOTAL_FORMS");
  const boton = document.getElementById("fil-agregar");
  const principal = document.getElementById("id_filamento");
  if (!cuerpo || !plantilla || !total || !boton || !principal) return;

  const selects = () => cuerpo.querySelectorAll('select[name$="-filamento"]');
  const esNueva = (s) => { const id = s.closest("tr").querySelector('input[name$="-id"]'); return !id || !id.value; };

  function sincronizar() {
    const usados = new Set();
    selects().forEach((s) => { if (s.value) usados.add(s.value); });
    selects().forEach((s) => {
      if (s.value && s.value === principal.value && esNueva(s)) s.value = "";
      s.querySelectorAll("option").forEach((o) => {
        if (!o.value) return;
        const oculto = o.value === principal.value || (usados.has(o.value) && o.value !== s.value);
        o.hidden = oculto;
        o.disabled = oculto;
      });
    });
  }

  boton.addEventListener("click", () => {
    const n = parseInt(total.value, 10);
    cuerpo.insertAdjacentHTML("beforeend", plantilla.innerHTML.replace(/__prefix__/g, n));
    total.value = n + 1;
    sincronizar();
  });
  cuerpo.addEventListener("click", (e) => {
    const q = e.target.closest(".fil-quitar");
    if (!q) return;
    // No se borra la fila: se vacía y se oculta, así el formulario la ignora como fila en blanco.
    const fila = q.closest("tr");
    fila.querySelector('select[name$="-filamento"]').value = "";
    fila.querySelector('input[name$="-precio_manual"]').value = "";
    fila.querySelector('input[name$="-ofrecer"]').checked = true;
    fila.style.display = "none";
    sincronizar();
  });
  principal.addEventListener("change", sincronizar);
  cuerpo.addEventListener("change", sincronizar);
  sincronizar();
});
