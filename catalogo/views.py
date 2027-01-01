import secrets
from itertools import groupby
from operator import attrgetter
from urllib.parse import quote

from django.shortcuts import render, get_object_or_404
from django.views.decorators.http import require_POST

from django.http import Http404

from .disponibilidad import anotar_disponibilidad
from .models import Categoria, Atributo, Producto, ConfiguracionSitio, LikeProducto
from . import seo
from .colores import COLORES_FILAMENTO
from . import colores_catalogo

COOKIE_VISITANTE = "mt_visitante"
DOS_ANIOS_EN_SEGUNDOS = 60 * 60 * 24 * 365 * 2


def _obtener_visitante_id(request):
    """Devuelve el id anónimo del visitante (guardado en cookie) y si es nuevo
    (para setearlo en la respuesta si todavía no existía)."""
    visitante_id = request.COOKIES.get(COOKIE_VISITANTE)
    es_nuevo = not visitante_id
    if es_nuevo:
        visitante_id = secrets.token_hex(16)
    return visitante_id, es_nuevo


def _setear_cookie_visitante_si_falta(response, visitante_id, es_nuevo):
    if es_nuevo:
        response.set_cookie(
            COOKIE_VISITANTE, visitante_id,
            max_age=DOS_ANIOS_EN_SEGUNDOS, httponly=True, samesite="Lax",
        )
    return response


def _productos_filtrados(request):
    productos = Producto.objects.filter(disponible=True).select_related("categoria").prefetch_related(
        "imagenes", "atributos__atributo"
    )

    # Búsqueda por texto
    q = request.GET.get("q", "").strip()
    if q:
        from django.db.models import Q
        productos = productos.filter(
            Q(nombre__icontains=q) | Q(descripcion__icontains=q) | Q(codigo__icontains=q)
        )

    # Disponibilidad y sucursal (solo lugares publicados)
    sucursal = request.GET.get("sucursal", "")
    if sucursal.isdecimal() or request.GET.get("disponible") == "1":
        from inventario.models import Stock
        hay = Stock.objects.filter(cantidad__gt=0, ubicacion__activa=True, ubicacion__mostrar_en_catalogo=True)
        if sucursal.isdecimal():
            hay = hay.filter(ubicacion_id=int(sucursal))
        productos = productos.filter(pk__in=hay.values("producto_id"))

    # Categoría
    categoria_slug = request.GET.get("categoria", "").strip()
    if categoria_slug:
        productos = productos.filter(categoria__slug=categoria_slug)

    # Rango de precio
    precio_min = request.GET.get("precio_min", "").strip()
    precio_max = request.GET.get("precio_max", "").strip()
    if precio_min:
        try:
            productos = productos.filter(precio__gte=float(precio_min))
        except ValueError:
            pass
    if precio_max:
        try:
            productos = productos.filter(precio__lte=float(precio_max))
        except ValueError:
            pass

    # Valores de atributo seleccionados (checkboxes), ej: ?valor=3&valor=7
    valores_ids = [v for v in request.GET.getlist("valor") if v.isdigit()]
    if valores_ids:
        from .models import ValorAtributo
        seleccionados = ValorAtributo.objects.filter(id__in=valores_ids).select_related("atributo")
        # Agrupar por atributo: dentro del mismo atributo es OR, entre atributos distintos es AND
        seleccionados_ordenados = sorted(seleccionados, key=lambda v: v.atributo_id)
        for atributo_id, grupo in groupby(seleccionados_ordenados, key=attrgetter("atributo_id")):
            ids_del_grupo = [v.id for v in grupo]
            productos = productos.filter(atributos__id__in=ids_del_grupo)

    return productos.distinct()


def _contexto_filtros(request):
    # Solo mostramos categorías y valores de atributo que efectivamente tienen
    # al menos un producto disponible: evita "filtros fantasma" que llevan a
    # una lista vacía.
    categorias = (
        Categoria.objects.filter(activa=True, productos__disponible=True)
        .distinct()
        .order_by("orden", "nombre")
    )
    atributos = (
        Atributo.objects.filter(mostrar_como_filtro=True, valores__productos__disponible=True)
        .distinct()
        .prefetch_related("valores")
        .order_by("orden", "nombre")
    )
    valores_seleccionados = set(request.GET.getlist("valor"))
    categoria_actual = request.GET.get("categoria", "")
    precio_min_actual = request.GET.get("precio_min", "")
    precio_max_actual = request.GET.get("precio_max", "")
    filtros_activos_count = (
        (1 if categoria_actual else 0)
        + (1 if (precio_min_actual or precio_max_actual) else 0)
        + len(valores_seleccionados)
    )
    from inventario.models import Ubicacion
    sucursal_actual = request.GET.get("sucursal", "")
    disponible_actual = request.GET.get("disponible") == "1"
    filtros_activos_count += bool(sucursal_actual) + disponible_actual
    return {
        "sucursales": Ubicacion.objects.filter(activa=True, mostrar_en_catalogo=True),
        "sucursal_actual": sucursal_actual,
        "disponible_actual": disponible_actual,
        "categorias": categorias,
        "atributos": atributos,
        "valores_seleccionados": valores_seleccionados,
        "categoria_actual": categoria_actual,
        "q_actual": request.GET.get("q", ""),
        "precio_min_actual": precio_min_actual,
        "precio_max_actual": precio_max_actual,
        "filtros_activos_count": filtros_activos_count,
    }


# Ya no es un límite de productos a mostrar: es el tamaño de cada "tanda" que
# se trae por scroll infinito. El catálogo completo sigue siendo navegable,
# simplemente se va cargando de a PRODUCTOS_POR_PAGINA en PRODUCTOS_POR_PAGINA
# a medida que el usuario baja en la página (ver hx-trigger="revealed" en
# _grid_productos.html).
PRODUCTOS_POR_PAGINA = 12


def _vista_catalogo(request, categoria_pagina=None):
    """Catálogo con filtros. Lo usan el home y las páginas de categoría
    (que son el home con una categoría ya elegida y su propio SEO)."""
    from django.core.paginator import Paginator

    params_originales = request.GET.copy()
    if categoria_pagina and "categoria" not in request.GET:
        request.GET = request.GET.copy()
        request.GET["categoria"] = categoria_pagina.slug

    productos_qs = _productos_filtrados(request)
    paginator = Paginator(productos_qs, PRODUCTOS_POR_PAGINA)
    numero_pagina = request.GET.get("page", 1)
    pagina = paginator.get_page(numero_pagina)
    pagina.object_list = list(pagina.object_list)
    anotar_disponibilidad(pagina.object_list)

    # Querystring actual sin 'page', para armar los links de paginación
    params = request.GET.copy()
    params.pop("page", None)
    querystring_sin_pagina = params.urlencode()

    config = ConfiguracionSitio.get()
    contexto = {
        "productos": pagina,
        "total_resultados": paginator.count,
        "querystring_sin_pagina": querystring_sin_pagina,
        "config": config,
        "categoria_pagina": categoria_pagina,
        "seo": seo.seo_catalogo(params_originales, config, pagina, pagina.number, categoria_pagina),
        "muestras_colores": colores_catalogo.muestras_portada(),
        "total_colores": colores_catalogo.total_colores(),
        "total_tipos_colores": len(colores_catalogo.TIPOS),
        **_contexto_filtros(request),
    }

    # Si la petición viene de HTMX (el usuario tocó un filtro), devolvemos
    # solo el bloque del grid de productos, no la página completa.
    if request.headers.get("HX-Request"):
        return render(request, "catalogo/_grid_productos.html", contexto)

    return render(request, "catalogo/home.html", contexto)


def home(request):
    """Página principal: el catálogo completo se ve directamente aquí, con filtros."""
    return _vista_catalogo(request)


def colores(request):
    """Catálogo de colores y tipos de PLA (versión web del PDF): lo que hay en
    stock y lo que se imprime a pedido. Los datos viven en colores_catalogo.py."""
    config = ConfiguracionSitio.get()
    mensaje = (
        "Hola, quiero hacer un pedido 🙂\n"
        "Juguete: \nTipo de PLA: \nColor (código): "
    )
    whatsapp_opciones = [
        {"titulo": w["titulo"], "url": f"https://wa.me/{w['numero']}?text={quote(mensaje)}"}
        for w in config.whatsapps
    ]
    contexto = {
        "config": config,
        "tipos": colores_catalogo.TIPOS,
        "total_colores": colores_catalogo.total_colores(),
        "total_tipos": len(colores_catalogo.TIPOS),
        "codigo_ejemplo": colores_catalogo.CODIGO_EJEMPLO,
        "whatsapp_opciones": whatsapp_opciones,
        "seo": seo.seo_colores(config, colores_catalogo.total_colores(), len(colores_catalogo.TIPOS)),
    }
    return render(request, "catalogo/colores.html", contexto)


def categoria_detalle(request, slug):
    """Página propia (indexable) de una categoría: ej. /categoria/motricidad-fina/"""
    categoria = get_object_or_404(Categoria, slug=slug, activa=True)
    return _vista_catalogo(request, categoria_pagina=categoria)


def producto_detalle(request, slug):
    producto = get_object_or_404(
        Producto.objects.select_related("categoria").prefetch_related("imagenes", "atributos__atributo"),
        slug=slug, disponible=True,
    )
    config = ConfiguracionSitio.get()
    anotar_disponibilidad([producto])

    # Un botón por cada WhatsApp configurado (1 o 2)
    # El código viaja en el mensaje: quien atiende el WhatsApp sabe exactamente de qué producto se trata
    nombre_msg = f"{producto.nombre} (código {producto.codigo})" if producto.codigo else producto.nombre
    mensaje = config.mensaje_whatsapp_base.format(producto=nombre_msg)
    whatsapp_opciones = [
        {"titulo": w["titulo"], "url": f"https://wa.me/{w['numero']}?text={quote(mensaje)}"}
        for w in config.whatsapps
    ]
    whatsapp_url = whatsapp_opciones[0]["url"] if whatsapp_opciones else None

    # Otros filamentos ofrecidos para este mismo juguete (solo los que tienen precio)
    acabados = []
    for op in producto.otros_filamentos.filter(ofrecer=True, filamento__activo=True).select_related("filamento"):
        precio = op.precio_final()
        if precio is None or op.filamento_id == producto.filamento_id:
            continue
        texto = quote(config.mensaje_whatsapp_base.format(producto=f"{nombre_msg} en {op.filamento.nombre}"))
        url = f"https://wa.me/{config.whatsapps[0]['numero']}?text={texto}" if config.whatsapps else None
        acabados.append({"nombre": op.filamento.nombre, "precio": precio, "url": url})

    relacionados = []
    if producto.categoria:
        relacionados = (
            Producto.objects.filter(categoria=producto.categoria, disponible=True)
            .exclude(pk=producto.pk)
            .prefetch_related("imagenes")[:4]
        )

    visitante_id, es_nuevo = _obtener_visitante_id(request)
    ya_dio_like = LikeProducto.objects.filter(producto=producto, visitante_id=visitante_id).exists()

    contexto = {
        "producto": producto,
        "config": config,
        "whatsapp_url": whatsapp_url,
        "whatsapp_opciones": whatsapp_opciones,
        "relacionados": relacionados,
        "acabados": acabados,
        "ya_dio_like": ya_dio_like,
        "seo": seo.seo_producto(producto, config),
        "colores_filamento": COLORES_FILAMENTO,
    }
    response = render(request, "catalogo/producto_detalle.html", contexto)
    return _setear_cookie_visitante_si_falta(response, visitante_id, es_nuevo)


@require_POST
def toggle_like(request, slug):
    """Suma o quita un 'me gusta' del producto. Identifica al visitante por una
    cookie anónima (sin necesidad de cuentas de cliente) para no contar el
    mismo voto dos veces desde el mismo navegador."""
    producto = get_object_or_404(Producto, slug=slug, disponible=True)
    visitante_id, es_nuevo = _obtener_visitante_id(request)

    like_existente = LikeProducto.objects.filter(producto=producto, visitante_id=visitante_id).first()
    if like_existente:
        like_existente.delete()
        producto.total_likes = max(0, producto.total_likes - 1)
        ya_dio_like = False
    else:
        LikeProducto.objects.create(producto=producto, visitante_id=visitante_id)
        producto.total_likes = producto.total_likes + 1
        ya_dio_like = True
    producto.save(update_fields=["total_likes"])

    contexto = {"producto": producto, "ya_dio_like": ya_dio_like}
    response = render(request, "catalogo/_boton_like.html", contexto)
    return _setear_cookie_visitante_si_falta(response, visitante_id, es_nuevo)


def error_404(request, exception=None):
    """Página 404 propia. base.html espera `seo` y `config`; el handler por
    defecto de Django no los pasa y con DEBUG=False eso rompía con un 500."""
    contexto = {
        "seo": {"title": "Página no encontrada — Misael Toys", "og_title": "Misael Toys", "robots": "noindex"},
        "config": ConfiguracionSitio.get(),
    }
    return render(request, "404.html", contexto, status=404)
