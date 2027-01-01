// Actualiza el cálculo de costo del producto mientras se escribe.
document.addEventListener("DOMContentLoaded", function () {
  const caja = document.getElementById("calculo-costo");
  if (!caja) return;

  const campos = { filamento: "id_filamento", peso: "id_peso_gramos", horas: "id_horas_impresion", precio: "id_precio" };
  let espera;
  let ultimo = 0;

  function calcular() {
    const datos = new URLSearchParams();
    for (const [nombre, id] of Object.entries(campos)) {
      const campo = document.getElementById(id);
      if (!campo) return; // vista de solo lectura
      datos.set(nombre, campo.value);
    }
    const turno = ++ultimo;
    fetch(caja.dataset.url + "?" + datos, { credentials: "same-origin" })
      .then((r) => {
        if (!r.ok || r.redirected) throw new Error();
        return r.text();
      })
      .then((html) => { if (turno === ultimo) caja.innerHTML = html; })
      .catch(() => { if (turno === ultimo) caja.textContent = "No se pudo calcular. Recarga la página."; });
  }

  function programar() {
    clearTimeout(espera);
    espera = setTimeout(calcular, 250);
  }

  Object.values(campos).forEach((id) => {
    const campo = document.getElementById(id);
    if (campo) ["input", "change"].forEach((e) => campo.addEventListener(e, programar));
  });
  calcular();
});
