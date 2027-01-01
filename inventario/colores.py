"""Detalle opcional del stock por filamento y color. El total sigue estando en Stock:
lo que no está detallado es la diferencia, y el detalle nunca puede superar al total."""
from django.db import transaction
from django.utils import timezone

from catalogo import colores_catalogo

from .models import Stock, StockColor

NOMBRES = {
    c["codigo"]: c["nombre"] + ("" if t["slug"] == "pla" else f" {t['nombre']}")
    for t in colores_catalogo.TIPOS for c in t["colores"]
}
OPCIONES = [(t["nombre"], [(c["codigo"], f"{c['codigo']} {c['nombre']}") for c in t["colores"]])
            for t in colores_catalogo.TIPOS]


def etiqueta(fila):
    partes = [fila.filamento.nombre if fila.filamento else "", NOMBRES.get(fila.color, fila.color)]
    return " · ".join(p for p in partes if p)


def _filas(producto, ubicacion):
    return StockColor.objects.filter(producto=producto, ubicacion=ubicacion)


@transaction.atomic
def fijar_detalle(producto, ubicacion, filamento, color, cantidad, usuario=None):
    """Deja `cantidad` unidades con ese filamento/color (0 = quitar). No cambia el total."""
    from .servicios import ErrorNegocio

    if color and color not in NOMBRES:
        raise ErrorNegocio("Color desconocido.")
    if not (filamento or color):
        raise ErrorNegocio("Elige un filamento o un color.")
    if cantidad < 0:
        raise ErrorNegocio("La cantidad no puede ser negativa.")
    stock = Stock.objects.select_for_update().filter(producto=producto, ubicacion=ubicacion).first()
    total = max(stock.cantidad, 0) if stock else 0
    misma = _filas(producto, ubicacion).filter(filamento=filamento, color=color)
    otras = sum(f.cantidad for f in _filas(producto, ubicacion)) - sum(f.cantidad for f in misma)
    if otras + cantidad > total:
        raise ErrorNegocio(f"En {ubicacion.nombre} solo quedan {total - otras} unidades sin detallar.")
    misma.delete()
    if cantidad:
        StockColor.objects.create(producto=producto, ubicacion=ubicacion, filamento=filamento, color=color,
                                  cantidad=cantidad, usuario=usuario, actualizado=timezone.now())


def sumar_detalle(producto, ubicacion, filamento, color, cantidad, usuario=None):
    actual = sum(f.cantidad for f in _filas(producto, ubicacion).filter(filamento=filamento, color=color))
    fijar_detalle(producto, ubicacion, filamento, color, actual + cantidad, usuario)


def agregar(producto, ubicacion, items, usuario=None):
    """Suma al detalle [(filamento_id, color, n)] hasta donde alcance el total. Devuelve lo agregado."""
    from catalogo.models import Filamento

    from .servicios import ErrorNegocio

    puestos = []
    for fid, color, n in items:
        stock = Stock.objects.filter(producto=producto, ubicacion=ubicacion).first()
        libre = (max(stock.cantidad, 0) if stock else 0) - sum(f.cantidad for f in _filas(producto, ubicacion))
        n = min(n, libre)
        if n <= 0:
            continue
        try:
            sumar_detalle(producto, ubicacion, Filamento.objects.filter(pk=fid).first() if fid else None, color, n, usuario)
            puestos.append([fid, color, n])
        except ErrorNegocio:
            pass
    return puestos


def _coincide(fila, fid, color):
    return (not fid or fila.filamento_id == fid) and (not color or fila.color == color)


def recortar(stock, preferir=()):
    """Descuenta del detalle lo que salió. Primero lo `preferir` ([(filamento_id, color, n)], p. ej. el
    color vendido); después, si el total bajó más que lo sin detallar, lo más numeroso.
    Devuelve [[filamento_id, color, n]] de lo descontado."""
    filas = list(_filas(stock.producto, stock.ubicacion).order_by("-cantidad", "id"))
    quitado = []

    def restar(f, n):
        n = min(f.cantidad, n)
        f.cantidad -= n
        quitado.append([f.filamento_id, f.color, n])
        if f.cantidad:
            f.save(update_fields=["cantidad"])
        else:
            f.delete()
        return n

    for fid, color, n in preferir:
        for f in filas:
            if n <= 0:
                break
            if f.cantidad > 0 and _coincide(f, fid, color):
                n -= restar(f, n)
    filas = [f for f in filas if f.pk and f.cantidad > 0]
    sobra = sum(f.cantidad for f in filas) - max(stock.cantidad, 0)
    for f in filas:
        if sobra <= 0:
            break
        sobra -= restar(f, sobra)
    return quitado
