"""Pestañas de Stock: «Más vendidos» (ranking con imagen) y «Sin reponer» (agotados que aún no se reponen)."""
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth.decorators import login_required
from django.db.models import Count, DecimalField, ExpressionWrapper, F, Max, Q, Sum
from django.shortcuts import render
from django.utils import timezone

from catalogo.models import Categoria, Producto

from .fotos import foto_panel
from .models import MovimientoStock, VentaItem
from .views import _fecha, _lugares_con_propias

PERIODOS = [("7", "Últimos 7 días"), ("30", "Últimos 30 días"), ("90", "Últimos 90 días"),
            ("365", "Último año"), ("todo", "Todo el tiempo")]
NETO = ExpressionWrapper(F("cantidad") * F("precio_unitario") - F("descuento"),
                         output_field=DecimalField(max_digits=14, decimal_places=2))
DIAS_DEMANDA = 90  # «se vendía»: unidades vendidas en los últimos 90 días


def _stock_por_producto(productos, ubicaciones, propias):
    """{producto_id: {lugares: [...], total (mis lugares), total_otras, total_general}} con los stocks precargados."""
    ids = {u.pk for u in ubicaciones}
    datos = {}
    for p in productos:
        por_ub = {s.ubicacion_id: s.cantidad for s in p.stocks.all() if s.ubicacion_id in ids}
        datos[p.pk] = {
            "lugares": [{"ubicacion": u, "cantidad": por_ub.get(u.pk, 0), "propia": u.pk in propias} for u in ubicaciones],
            "total": sum(c for pk, c in por_ub.items() if pk in propias),
            "total_otras": sum(c for pk, c in por_ub.items() if pk not in propias),
        }
        datos[p.pk]["total_general"] = datos[p.pk]["total"] + datos[p.pk]["total_otras"]
        con_stock = [l for l in datos[p.pk]["lugares"] if l["cantidad"]]
        # «en Suc. Japon» si solo hay en un lugar; «(Camacho 3 · Japon 2)» si hay en varios
        datos[p.pk]["texto_lugares"] = (
            f"en {con_stock[0]['ubicacion'].nombre}" if len(con_stock) == 1
            else "(" + " · ".join(f"{l['ubicacion'].nombre} {l['cantidad']}" for l in con_stock) + ")" if con_stock else "")
    return datos


def _periodo(request):
    """(clave, desde, hasta, etiqueta): el período elegido, o un rango de fechas propio."""
    desde, hasta = _fecha(request.GET.get("desde")), _fecha(request.GET.get("hasta"))
    if desde or hasta:
        etiqueta = "Del " + (f"{desde:%d/%m/%Y}" if desde else "inicio") + " al " + (f"{hasta:%d/%m/%Y}" if hasta else "hoy")
        return "rango", desde, hasta, etiqueta
    clave = request.GET.get("periodo", "todo")
    if clave not in dict(PERIODOS):
        clave = "todo"
    if clave != "todo":
        desde = timezone.localdate() - timedelta(days=int(clave) - 1)
    return clave, desde, None, dict(PERIODOS)[clave]


@login_required
def mas_vendidos(request):
    """Ranking de productos del más vendido al menos vendido, con su imagen. El administrador ve todas las
    ventas; un vendedor, solo las suyas (igual que en Ventas)."""
    ubicaciones, propias = _lugares_con_propias(request)
    clave, desde, hasta, etiqueta_periodo = _periodo(request)
    texto = request.GET.get("q", "").strip()
    categoria = request.GET.get("categoria", "")
    lugar = request.GET.get("lugar", "")
    con_sin_ventas = request.GET.get("sin_ventas", "1") != "0"

    items = VentaItem.objects.filter(venta__anulada=False)
    if not request.user.is_staff:
        items = items.filter(venta__vendedor=request.user)
    if desde:
        items = items.filter(venta__creado__date__gte=desde)
    if hasta:
        items = items.filter(venta__creado__date__lte=hasta)
    if lugar.isdigit() and int(lugar) in {u.pk for u in ubicaciones}:
        items = items.filter(ubicacion_id=int(lugar))
    else:
        lugar = ""
    if categoria.isdigit():
        items = items.filter(producto__categoria_id=int(categoria))
    else:
        categoria = ""
    if texto:
        items = items.filter(Q(producto__nombre__icontains=texto) | Q(producto__codigo__icontains=texto))

    vendidos = {
        r["producto_id"]: r for r in items.values("producto_id").annotate(
            u=Sum("cantidad"), m=Sum(NETO), n=Count("venta_id", distinct=True), ultima=Max("venta__creado"))
    }
    productos = Producto.objects.select_related("categoria").prefetch_related("stocks", "imagenes").order_by("nombre")
    if categoria:
        productos = productos.filter(categoria_id=int(categoria))
    if texto:
        productos = productos.filter(Q(nombre__icontains=texto) | Q(codigo__icontains=texto))
    productos = list(productos)
    stock = _stock_por_producto(productos, ubicaciones, propias)

    filas = []
    for p in productos:
        v = vendidos.get(p.pk)
        filas.append({
            "producto": p, "foto": foto_panel(p), "stock": stock[p.pk],
            "unidades": v["u"] if v else 0, "monto": v["m"] if v else Decimal("0"),
            "ventas": v["n"] if v else 0, "ultima": v["ultima"] if v else None,
        })
    filas.sort(key=lambda f: (-f["unidades"], -f["monto"], f["producto"].nombre.lower()))
    maximo = max((f["unidades"] for f in filas), default=0)
    for puesto, f in enumerate((f for f in filas if f["unidades"]), start=1):
        f["puesto"] = puesto
    for f in filas:
        f["barra"] = round(100 * f["unidades"] / maximo) if maximo else 0
        f["agotado"] = f["stock"]["total"] <= 0
    con_ventas = [f for f in filas if f["unidades"]]
    sin_ventas = [f for f in filas if not f["unidades"]]
    total_ventas = items.aggregate(n=Count("venta_id", distinct=True), u=Sum("cantidad"), m=Sum(NETO))
    return render(request, "panel/mas_vendidos.html", {
        "con_ventas": con_ventas, "sin_ventas": sin_ventas if con_sin_ventas else [], "n_sin_ventas": len(sin_ventas),
        "kpi": {"unidades": total_ventas["u"] or 0, "monto": total_ventas["m"] or Decimal("0"),
                "ventas": total_ventas["n"] or 0, "productos": len(con_ventas), "total_productos": len(filas)},
        "hay_otras": any(u.pk not in propias for u in ubicaciones),
        "periodos": PERIODOS, "periodo": clave, "etiqueta_periodo": etiqueta_periodo,
        "ubicaciones": ubicaciones, "categorias": Categoria.objects.filter(productos__isnull=False).distinct().order_by("orden", "nombre"),
        "solo_mis_ventas": not request.user.is_staff,
        "f": {"q": texto, "categoria": categoria, "lugar": lugar, "sin_ventas": "1" if con_sin_ventas else "0",
              "desde": desde.isoformat() if (desde and clave == "rango") else "",
              "hasta": hasta.isoformat() if hasta else ""},
    })


@login_required
def sin_reponer(request):
    """Productos SIN stock que todavía no se reponen: desde cuándo no se repone cada uno, cuándo salió lo último,
    cuánto se vendía y dónde sí hay. Por defecto, los que llevan más tiempo sin reposición van primero."""
    ubicaciones, propias = _lugares_con_propias(request)
    ids_todos = {u.pk for u in ubicaciones}
    lugar = request.GET.get("lugar", "")
    ambito = {int(lugar)} if lugar.isdigit() and int(lugar) in ids_todos else set(propias)
    if not (lugar.isdigit() and int(lugar) in ids_todos):
        lugar = ""
    orden = request.GET.get("orden", "agotado")
    if orden not in ("agotado", "reposicion", "demanda", "nombre"):
        orden = "agotado"
    solo_demanda = request.GET.get("solo_demanda") == "1"
    con_nunca = request.GET.get("nunca", "1") != "0"
    categoria = request.GET.get("categoria", "")
    texto = request.GET.get("q", "").strip()
    ahora = timezone.now()

    ultima_reposicion = dict(
        MovimientoStock.objects.filter(tipo__in=(MovimientoStock.INICIAL, MovimientoStock.INGRESO), ubicacion_id__in=ambito)
        .values_list("producto_id").annotate(m=Max("creado")))
    ultima_salida = dict(
        MovimientoStock.objects.filter(cantidad__lt=0, ubicacion_id__in=ambito)
        .values_list("producto_id").annotate(m=Max("creado")))
    desde_demanda = ahora - timedelta(days=DIAS_DEMANDA)
    demanda = dict(
        VentaItem.objects.filter(venta__anulada=False, venta__creado__gte=desde_demanda, ubicacion_id__in=ambito)
        .values_list("producto_id").annotate(u=Sum("cantidad")))

    productos = Producto.objects.select_related("categoria").prefetch_related("stocks", "imagenes").order_by("nombre")
    if categoria.isdigit():
        productos = productos.filter(categoria_id=int(categoria))
    else:
        categoria = ""
    if texto:
        productos = productos.filter(Q(nombre__icontains=texto) | Q(codigo__icontains=texto))
    productos = list(productos)
    stock = _stock_por_producto(productos, ubicaciones, propias)

    nombres = {u.pk: u.nombre for u in ubicaciones}
    filas = []
    for p in productos:
        lugares = stock[p.pk]["lugares"]
        aqui = sum(l["cantidad"] for l in lugares if l["ubicacion"].pk in ambito)
        if aqui > 0:
            continue                       # tiene stock: no es de esta lista
        repuesto, salio = ultima_reposicion.get(p.pk), ultima_salida.get(p.pk)
        f = {
            "producto": p, "foto": foto_panel(p), "stock": stock[p.pk], "aqui": aqui,
            "debe": -aqui if aqui < 0 else 0,
            "repuesto": repuesto, "dias_repuesto": (ahora - repuesto).days if repuesto else None,
            "salio": salio, "dias_salio": (ahora - salio).days if salio else None,
            "demanda": demanda.get(p.pk, 0), "nunca": repuesto is None,
            "en_otros": [(l["ubicacion"].nombre, l["cantidad"]) for l in lugares
                         if l["ubicacion"].pk not in ambito and l["cantidad"] > 0],
        }
        filas.append(f)
    n_agotados = len(filas)
    kpi = {
        "agotados": n_agotados,
        "con_demanda": sum(1 for f in filas if f["demanda"] > 0),
        "mas_de_30": sum(1 for f in filas if f["dias_salio"] is not None and f["dias_salio"] >= 30),
        "nunca": sum(1 for f in filas if f["nunca"]),
        "hay_en_otros": sum(1 for f in filas if f["en_otros"]),
    }
    if solo_demanda:
        filas = [f for f in filas if f["demanda"] > 0]
    if not con_nunca:
        filas = [f for f in filas if not f["nunca"]]
    if orden == "demanda":
        filas.sort(key=lambda f: (-f["demanda"], f["nunca"], -(f["dias_salio"] or 0), f["producto"].nombre.lower()))
    elif orden == "nombre":
        filas.sort(key=lambda f: f["producto"].nombre.lower())
    elif orden == "reposicion":  # los que hace más tiempo no se reponen (última reposición más antigua)
        filas.sort(key=lambda f: (f["nunca"], -(f["dias_repuesto"] or 0), -f["demanda"], f["producto"].nombre.lower()))
    else:  # «agotado»: los que más tiempo llevan SIN STOCK primero; los que nunca tuvieron stock, al final
        filas.sort(key=lambda f: (f["nunca"], -(f["dias_salio"] or 0), -f["demanda"], f["producto"].nombre.lower()))
    return render(request, "panel/sin_reponer.html", {
        "filas": filas, "kpi": kpi, "ubicaciones": ubicaciones, "lugar": lugar, "orden": orden,
        "nombre_ambito": nombres[int(lugar)] if lugar else None, "dias_demanda": DIAS_DEMANDA,
        "hay_otras": any(u.pk not in propias for u in ubicaciones),
        "categorias": Categoria.objects.filter(productos__isnull=False).distinct().order_by("orden", "nombre"),
        "f": {"q": texto, "categoria": categoria, "solo_demanda": solo_demanda, "nunca": "1" if con_nunca else "0"},
    })
