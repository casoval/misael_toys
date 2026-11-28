"""Pantallas de verificación de stock: contar una ubicación, ver el resultado y (admin) ajustar o dejar como está."""
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.utils import timezone
from django.utils.text import slugify
from django.db.models import Count, F, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from catalogo.models import Categoria, Producto

from . import verificaciones as ver
from .fotos import foto_panel, poner_fotos
from .models import Stock, VerificacionStock
from .pdf import generar_pdf_hoja_conteo, generar_pdf_verificacion
from .servicios import ErrorNegocio
from .views import _entero, _fecha, solo_admin

User = get_user_model()


def _ubicacion_permitida(usuario, pk):
    """La ubicación `pk` si el usuario puede verificarla; si no, None."""
    if not str(pk).isdigit():
        return None
    return next((u for u in ver.ubicaciones_del_usuario(usuario) if u.pk == int(pk)), None)


@login_required
def verificar_stock(request):
    """Contar físicamente una ubicación y compararla con lo que dice el sistema.
    No cambia el stock: deja constancia de las diferencias para que el admin las revise."""
    mias = ver.ubicaciones_del_usuario(request.user)
    estados = ver.estado_por_ubicacion(mias)
    ubicacion = _ubicacion_permitida(request.user, request.POST.get("ub") or request.GET.get("ub"))
    if ubicacion is None and len(mias) == 1:
        ubicacion = mias[0]
    if ubicacion is None:  # elegir dónde
        return render(request, "panel/verificar_elegir.html", {"estados": estados, "sin_ubicaciones": not mias})

    productos = list(Producto.objects.select_related("categoria").prefetch_related("imagenes").order_by("nombre"))
    por_id = {p.pk: p for p in productos}
    hay = dict(Stock.objects.filter(ubicacion=ubicacion).values_list("producto_id", "cantidad"))
    escritos, errores, conteos = {}, [], {}
    obs_escritas, observaciones = {}, {}   # observación de cada producto (opcional)
    completa = request.POST.get("alcance", "toda") != "parcial"
    nota = request.POST.get("nota", "").strip()[:300]

    if request.method == "POST":
        for clave, valor in request.POST.items():
            if clave.startswith("o_") and clave[2:].isdigit() and valor.strip():
                producto = por_id.get(int(clave[2:]))
                if producto is not None:
                    obs_escritas[clave] = valor.strip()[:300]
                    observaciones[producto] = valor.strip()[:300]
                continue
            if not clave.startswith("v_") or not valor.strip():
                continue
            producto = por_id.get(int(clave[2:])) if clave[2:].isdigit() else None
            if producto is None:
                continue
            escritos[clave] = valor.strip()
            n = _entero(valor)
            if n is None or n < 0:
                errores.append(f"{producto.codigo or producto.nombre}: «{valor.strip()}» no es una cantidad válida (0 o más).")
                continue
            conteos[producto] = n
        if not conteos and not errores:
            errores.append("No escribiste ninguna cantidad contada.")
        for producto in observaciones:
            if producto not in conteos and f"v_{producto.pk}" not in escritos:   # sin conteo (y no por ser inválido)
                errores.append(f"{producto.codigo or producto.nombre}: escribiste una observación pero no la cantidad "
                               "contada. Escribe también cuánto contaste.")
        if completa and not errores:
            faltan = [por_id[pid] for pid in ver.productos_con_stock(ubicacion) - {p.pk for p in conteos} if pid in por_id]
            if faltan:
                muestra = ", ".join(p.nombre for p in faltan[:5]) + ("…" if len(faltan) > 5 else "")
                errores.append(
                    f"Elegiste verificar TODA la ubicación, pero faltan {len(faltan)} producto(s) que el sistema dice "
                    f"que hay en {ubicacion.nombre} por contar ({muestra}). Cuéntalos, o elige «Solo algunos productos».")
        if not errores:
            try:
                v = ver.registrar_verificacion_stock(ubicacion, request.user, conteos, completa, nota, observaciones)
                n_dif = sum(1 for i in v.items.all() if i.diferencia)
                messages.success(request, f"Verificación #{v.pk} guardada: " + (
                    "todo coincide con el sistema." if not n_dif else
                    f"{n_dif} producto{'s' if n_dif != 1 else ''} con diferencia. Un administrador la revisará."))
                return redirect("panel:verificacion_detalle", pk=v.pk)
            except ErrorNegocio as e:
                errores.append(str(e))

    filas = [{"producto": p, "foto": foto_panel(p), "hay": hay.get(p.pk, 0), "campo": f"v_{p.pk}",
              "valor": escritos.get(f"v_{p.pk}", ""), "campo_obs": f"o_{p.pk}",
              "obs": obs_escritas.get(f"o_{p.pk}", "")} for p in productos]
    return render(request, "panel/verificar_stock.html", {
        "ubicacion": ubicacion, "filas": filas, "errores": errores, "completa": completa, "nota": nota,
        "estado": next((e for e in estados if e["ubicacion"].pk == ubicacion.pk), None),
        "otras": len(mias) > 1,
        "categorias": Categoria.objects.filter(productos__isnull=False).distinct().order_by("orden", "nombre"),
        "n_a_contar": sum(1 for f in filas if f["hay"] != 0),
    })


def _anotar(qs):
    """Agrega n_items y n_dif a una lista de verificaciones."""
    return qs.annotate(n_items=Count("items", distinct=True),
                       n_dif=Count("items", filter=~Q(items__contado=F("items__esperado")), distinct=True))


def _decorar(v):
    v.estado, v.estado_txt = ver.estado_verificacion_stock(v.resolucion, v.n_dif)
    return v


@login_required
def verificaciones_lista(request):
    """Historial de verificaciones. El admin ve todas; el trabajador, las de su lugar."""
    mias = ver.ubicaciones_del_usuario(request.user)
    qs = VerificacionStock.objects.select_related("ubicacion", "usuario")
    if not request.user.is_staff:
        qs = qs.filter(ubicacion__in=mias)
    ubicacion, estado = request.GET.get("ubicacion", ""), request.GET.get("estado", "")
    desde, hasta = _fecha(request.GET.get("desde")), _fecha(request.GET.get("hasta"))
    if ubicacion.isdigit():
        qs = qs.filter(ubicacion_id=int(ubicacion))
    else:
        ubicacion = ""
    if desde:
        qs = qs.filter(creado__date__gte=desde)
    if hasta:
        qs = qs.filter(creado__date__lte=hasta)
    qs = _anotar(qs)
    if estado == "por_revisar":
        qs = qs.filter(resolucion=VerificacionStock.SIN_REVISAR, n_dif__gt=0)
    elif estado == "con_diferencias":
        qs = qs.filter(n_dif__gt=0)
    elif estado == "sin_diferencias":
        qs = qs.filter(n_dif=0)
    else:
        estado = ""
    verificaciones = [_decorar(v) for v in qs[:200]]
    return render(request, "panel/verificaciones_lista.html", {
        "verificaciones": verificaciones, "ubicaciones": mias,
        "estados": ver.estado_por_ubicacion(mias),
        "n_por_revisar": ver.por_revisar().count() if request.user.is_staff else 0,
        "f": {"ubicacion": ubicacion, "estado": estado,
              "desde": desde.isoformat() if desde else "", "hasta": hasta.isoformat() if hasta else ""},
    })


def _verificacion_visible(request, pk):
    v = get_object_or_404(_anotar(VerificacionStock.objects.select_related("ubicacion", "usuario", "resuelta_por", "lote_ajuste")), pk=pk)
    if not request.user.is_staff and v.ubicacion_id not in {u.pk for u in ver.ubicaciones_del_usuario(request.user)}:
        raise PermissionDenied
    return _decorar(v)


@login_required
def verificacion_detalle(request, pk):
    v = _verificacion_visible(request, pk)
    items = poner_fotos(list(v.items.select_related("producto").prefetch_related("producto__imagenes")))
    items.sort(key=lambda i: (-abs(i.diferencia), i.producto.nombre.lower()))
    solo_dif = request.GET.get("ver") == "diferencias"
    return render(request, "panel/verificacion_detalle.html", {
        "v": v, "items": [i for i in items if i.diferencia] if solo_dif else items, "solo_dif": solo_dif,
        "n_ok": sum(1 for i in items if not i.diferencia),
        "n_obs": sum(1 for i in items if i.observacion),
        "sobran": sum(i.diferencia for i in items if i.diferencia > 0),
        "faltan": -sum(i.diferencia for i in items if i.diferencia < 0),
        "puede_resolver": request.user.is_staff and not v.resolucion and v.n_dif > 0,
    })


@solo_admin
@require_POST
def verificacion_ajustar(request, pk):
    v = get_object_or_404(VerificacionStock, pk=pk)
    try:
        lote = ver.aplicar_ajustes(v, request.user)
        messages.success(request, f"Stock ajustado a lo contado ({lote.aplicados} producto{'s' if lote.aplicados != 1 else ''}). "
                                  f"Quedó en la entrada #{lote.pk}.")
    except ErrorNegocio as e:
        messages.error(request, str(e))
    return redirect("panel:verificacion_detalle", pk=v.pk)


@solo_admin
@require_POST
def verificacion_sin_ajuste(request, pk):
    v = get_object_or_404(VerificacionStock, pk=pk)
    try:
        ver.marcar_sin_ajuste(v, request.user)
        messages.success(request, "Marcada como revisada. El stock no se tocó.")
    except ErrorNegocio as e:
        messages.error(request, str(e))
    return redirect("panel:verificacion_detalle", pk=v.pk)


@login_required
def verificacion_pdf(request, pk):
    """PDF de una verificación de stock. `?solo=diferencias` lista únicamente los productos con diferencia."""
    v = _verificacion_visible(request, pk)
    solo = request.GET.get("solo") == "diferencias"
    respuesta = HttpResponse(generar_pdf_verificacion(v, solo_diferencias=solo), content_type="application/pdf")
    respuesta["Content-Disposition"] = f'inline; filename="verificacion-{v.pk:05d}{"-diferencias" if solo else ""}.pdf"'
    return respuesta


@login_required
def stock_hoja_conteo(request):
    """PDF de ayuda con el stock actual de una ubicación, para llevar en mano al contar.
    `?ub=<id>` (la ubicación), `?ciego=1` (sin las cantidades del sistema), `?todos=1` (todo el catálogo)."""
    mias = ver.ubicaciones_del_usuario(request.user)
    pedida = request.GET.get("ub")
    if pedida:
        ubicacion = _ubicacion_permitida(request.user, pedida)
        if ubicacion is None:
            raise PermissionDenied
    elif len(mias) == 1:
        ubicacion = mias[0]
    else:
        messages.warning(request, "Elige de qué ubicación quieres la hoja de conteo.")
        return redirect("panel:verificar_stock")
    ciego, completa = request.GET.get("ciego") == "1", request.GET.get("todos") == "1"
    pdf = generar_pdf_hoja_conteo(ubicacion, ver.filas_hoja_conteo(ubicacion, completa), ciego=ciego, completa=completa)
    respuesta = HttpResponse(pdf, content_type="application/pdf")
    respuesta["Content-Disposition"] = (
        f'inline; filename="hoja-conteo-{slugify(ubicacion.nombre) or ubicacion.pk}-{timezone.localdate():%Y%m%d}.pdf"')
    return respuesta
