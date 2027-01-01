"""Stock que ve el público: solo lugares marcados «Mostrar en catálogo» y nunca negativos."""
from django.db.models import Prefetch, prefetch_related_objects

from inventario.colores import etiqueta
from inventario.models import Stock, StockColor, Ubicacion


def anotar_disponibilidad(productos):
    """Pone en cada producto .disponibilidad (lista por lugar y total), o None si
    ningún lugar está publicado."""
    productos = list(productos)
    activa = Ubicacion.objects.filter(activa=True, mostrar_en_catalogo=True).exists()
    if activa:
        visibles = (
            Stock.objects.filter(ubicacion__activa=True, ubicacion__mostrar_en_catalogo=True, cantidad__gt=0)
            .select_related("ubicacion").order_by("ubicacion__orden", "ubicacion__nombre")
        )
        detalle = {}
        for f in StockColor.objects.filter(producto__in=productos).select_related("filamento"):
            detalle.setdefault((f.producto_id, f.ubicacion_id), []).append(f"{etiqueta(f)}: {f.cantidad}")
        prefetch_related_objects(productos, Prefetch("stocks", queryset=visibles, to_attr="stocks_visibles"))
    for p in productos:
        p.disponibilidad = None
        if activa:
            lugares = [{"nombre": s.ubicacion.nombre_publico or s.ubicacion.nombre, "cantidad": s.cantidad,
                        "direccion": s.ubicacion.direccion, "colores": detalle.get((p.pk, s.ubicacion_id), [])}
                       for s in p.stocks_visibles]
            p.disponibilidad = {"lugares": lugares, "total": sum(l["cantidad"] for l in lugares)}
