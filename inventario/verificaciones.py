"""Verificación de entradas de mercadería y verificación periódica de stock (uso interno).

1) ENTRADAS: cada entrada nueva (lote en modo «sumar») queda «por verificar». El trabajador del lugar la
   revisa en la app y la confirma, con una observación opcional. Se verifica POR UBICACIÓN: si la entrada tocó
   Casa y Local, el de Casa confirma lo suyo y el de Local lo suyo.

2) STOCK: el encargado cuenta físicamente una ubicación y el sistema compara con lo registrado. Registrar la
   verificación NO cambia el stock; deja las diferencias a la vista. Solo un administrador decide después si se
   ajusta el stock a lo contado.

«Trabajador del lugar» = usuario que tiene esa ubicación asignada (PerfilVendedor). Un administrador, o un
usuario sin ubicaciones asignadas, puede verificar en todas (misma regla que ya usa el resto del panel).
"""
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Exists, F, OuterRef, Q
from django.utils import timezone

from catalogo.models import Producto

from .models import (
    LoteStock, MovimientoStock, Stock, Ubicacion, VerificacionLote, VerificacionStock, VerificacionStockItem,
    ids_ubicaciones_propias,
)
from .servicios import ErrorNegocio, mover_stock

# Estados de una entrada
NO_REQUIERE, POR_VERIFICAR, PARCIAL, VERIFICADA, CON_OBSERVACION, ANULADA = (
    "no_requiere", "por_verificar", "parcial", "verificada", "con_observacion", "anulada")
ETIQUETAS_ENTRADA = {
    ANULADA: "Anulada",
    NO_REQUIERE: "Sin verificación",
    POR_VERIFICAR: "Por verificar",
    PARCIAL: "Verificación parcial",
    VERIFICADA: "Verificada ✓",
    CON_OBSERVACION: "Verificada con observación",
}


def dias_para_verificar():
    """Cada cuántos días debe verificarse el stock de cada ubicación (por defecto, una semana)."""
    return int(getattr(settings, "STOCK_VERIFICACION_DIAS", 7))


# --------------------------------------------------------------------------
# Quién puede verificar dónde
# --------------------------------------------------------------------------
def ubicaciones_del_usuario(usuario):
    """Ubicaciones activas donde este usuario trabaja (admin / sin asignar → todas)."""
    activas = list(Ubicacion.objects.filter(activa=True))
    propias = set(ids_ubicaciones_propias(usuario, activas))
    return [u for u in activas if u.pk in propias]


def ids_ubicaciones_de_lote(lote):
    """Todas las ubicaciones que toca la entrada (sirve para saber quién PUEDE VERLA)."""
    return set(lote.movimientos.values_list("ubicacion_id", flat=True).distinct())


def ids_ubicaciones_a_verificar(lote):
    """Ubicaciones cuyo trabajador debe CONFIRMAR la entrada: todas las que toca. En un traslado son las dos:
    el lugar que ENVÍA confirma lo que salió y el que RECIBE confirma lo que llegó (así queda todo verificado)."""
    return ids_ubicaciones_de_lote(lote)


def ubicaciones_que_puede_verificar(usuario, ids_lote):
    """De las ubicaciones de la entrada, las que este usuario puede confirmar."""
    if usuario.is_staff:
        return set(ids_lote)
    return set(ids_lote) & {u.pk for u in ubicaciones_del_usuario(usuario)}


def puede_ver_lote(usuario, lote):
    """Los trabajadores ven las entradas que tocan sus ubicaciones; el admin, todas."""
    if usuario.is_staff:
        return True
    return bool(ids_ubicaciones_de_lote(lote) & {u.pk for u in ubicaciones_del_usuario(usuario)})


# --------------------------------------------------------------------------
# Verificación de entradas
# --------------------------------------------------------------------------
def estado_entrada(requiere, ids_ubicaciones, verificaciones, anulado=False):
    """Estado de una entrada a partir de las ubicaciones que deben verificarla y de las verificaciones hechas."""
    if anulado:
        return ANULADA
    if not requiere or not ids_ubicaciones:
        return NO_REQUIERE
    hechas = {v.ubicacion_id for v in verificaciones}
    if ids_ubicaciones - hechas:
        return PARCIAL if hechas & ids_ubicaciones else POR_VERIFICAR
    return CON_OBSERVACION if any(v.observacion for v in verificaciones) else VERIFICADA


def entradas_por_verificar(ids_ubicaciones=None):
    """Ids de entradas que aún esperan verificación. `ids_ubicaciones`: solo las que tocan esos lugares
    (y solo cuenta lo pendiente EN ellos). None → todas las ubicaciones."""
    # Las entradas anuladas ya no esperan nada.
    movs = MovimientoStock.objects.filter(lote__requiere_verificacion=True, lote__anulado=False)
    hechas = VerificacionLote.objects.filter(lote__requiere_verificacion=True, lote__anulado=False)
    if ids_ubicaciones is not None:
        movs = movs.filter(ubicacion_id__in=list(ids_ubicaciones))
        hechas = hechas.filter(ubicacion_id__in=list(ids_ubicaciones))
    pares = set(movs.values_list("lote_id", "ubicacion_id").distinct())
    pares -= set(hechas.values_list("lote_id", "ubicacion_id"))
    return {lote_id for lote_id, _ in pares}


def entradas_por_verificar_de(usuario):
    if usuario.is_staff:
        return entradas_por_verificar(None)
    return entradas_por_verificar([u.pk for u in ubicaciones_del_usuario(usuario)])


@transaction.atomic
def verificar_entrada(lote, usuario, observacion=""):
    """El usuario confirma la entrada en TODAS sus ubicaciones que aún no estaban verificadas."""
    # Se relee con bloqueo: si otro usuario la anuló hace un instante, no se debe poder confirmar.
    lote = LoteStock.objects.select_for_update().get(pk=lote.pk)
    if lote.anulado:
        raise ErrorNegocio("Esta entrada está anulada: ya no se puede verificar.")
    if not lote.requiere_verificacion:
        raise ErrorNegocio("Esta entrada no necesita verificación.")
    ids_lote = ids_ubicaciones_a_verificar(lote)
    hechas = set(lote.verificaciones.values_list("ubicacion_id", flat=True))
    a_verificar = ubicaciones_que_puede_verificar(usuario, ids_lote) - hechas
    if not a_verificar:
        raise ErrorNegocio("No hay nada que verificar aquí: ya está verificada, o la debe confirmar el "
                           "trabajador de otra ubicación.")
    observacion = " ".join((observacion or "").split())[:500]
    for ubicacion_id in sorted(a_verificar):
        VerificacionLote.objects.create(lote=lote, ubicacion_id=ubicacion_id, usuario=usuario, observacion=observacion)
    return len(a_verificar)


@transaction.atomic
def reabrir_entrada(lote):
    """Quita las verificaciones (por si se confirmó por error). La entrada vuelve a «por verificar»."""
    n, _ = lote.verificaciones.all().delete()
    return n


# --------------------------------------------------------------------------
# Verificación de stock
# --------------------------------------------------------------------------
def productos_con_stock(ubicacion):
    """Ids de productos que el sistema dice que están (≠ 0) en la ubicación: son los que hay que contar."""
    return set(Stock.objects.filter(ubicacion=ubicacion).exclude(cantidad=0).values_list("producto_id", flat=True))


@transaction.atomic
def registrar_verificacion_stock(ubicacion, usuario, conteos, completa=True, nota="", observaciones=None):
    """`conteos`: {producto: cantidad contada (>= 0)}. Guarda lo que decía el sistema y lo contado.
    `observaciones`: {producto: texto} con información de cada producto (opcional, ej. «2 rotos»); solo se
    admiten de productos que se contaron. NO cambia el stock."""
    if not conteos:
        raise ErrorNegocio("Escribe al menos una cantidad contada.")
    if any(c < 0 for c in conteos.values()):
        raise ErrorNegocio("Lo contado no puede ser negativo.")
    observaciones = {p: " ".join((t or "").split())[:300] for p, t in (observaciones or {}).items()}
    observaciones = {p: t for p, t in observaciones.items() if t}
    sin_contar = [p for p in observaciones if p not in conteos]
    if sin_contar:
        raise ErrorNegocio("Escribiste una observación de un producto que no contaste: "
                           + ", ".join(p.codigo or p.nombre for p in sin_contar) + ".")
    esperado = dict(Stock.objects.filter(ubicacion=ubicacion, producto__in=list(conteos)).values_list("producto_id", "cantidad"))
    ver = VerificacionStock.objects.create(ubicacion=ubicacion, usuario=usuario, completa=completa, nota=(nota or "")[:300])
    VerificacionStockItem.objects.bulk_create([
        VerificacionStockItem(verificacion=ver, producto=p, esperado=esperado.get(p.pk, 0), contado=c,
                              observacion=observaciones.get(p, ""))
        for p, c in conteos.items()
    ])
    return ver


def diferencias(verificacion):
    return [i for i in verificacion.items.select_related("producto") if i.contado != i.esperado]


def estado_verificacion_stock(resolucion, n_diferencias):
    """(clave, etiqueta) para mostrar."""
    if n_diferencias == 0:
        return "ok", "Sin diferencias ✓"
    if resolucion == VerificacionStock.AJUSTADA:
        return "ajustada", "Diferencias ajustadas"
    if resolucion == VerificacionStock.SIN_AJUSTE:
        return "sin_ajuste", "Revisada, sin ajustar"
    return "por_revisar", "Diferencias por revisar"


@transaction.atomic
def aplicar_ajustes(verificacion, usuario):
    """Lleva el stock a lo contado, sumando la DIFERENCIA (contado − lo que decía el sistema) al stock de hoy,
    así no se pisan las ventas hechas después de contar. Todo queda en una entrada de ajuste y en el historial."""
    if verificacion.resolucion:
        raise ErrorNegocio("Esta verificación ya fue revisada.")
    difs = diferencias(verificacion)
    if not difs:
        raise ErrorNegocio("No hay diferencias que ajustar.")
    lote = LoteStock.objects.create(
        usuario=usuario, modo=LoteStock.FIJAR, requiere_verificacion=False,
        nota=f"Ajuste por verificación #{verificacion.pk}",
    )
    for item in difs:
        mover_stock(item.producto, verificacion.ubicacion, item.diferencia, MovimientoStock.AJUSTE, usuario,
                    f"Ajuste por verificación #{verificacion.pk} (contado {item.contado}, sistema {item.esperado})",
                    permitir_negativo=True, lote=lote)
    lote.aplicados = len(difs)
    lote.save(update_fields=["aplicados"])
    verificacion.resolucion = VerificacionStock.AJUSTADA
    verificacion.resuelta_por, verificacion.resuelta_en, verificacion.lote_ajuste = usuario, timezone.now(), lote
    verificacion.save(update_fields=["resolucion", "resuelta_por", "resuelta_en", "lote_ajuste"])
    return lote


@transaction.atomic
def marcar_sin_ajuste(verificacion, usuario):
    if verificacion.resolucion:
        raise ErrorNegocio("Esta verificación ya fue revisada.")
    verificacion.resolucion = VerificacionStock.SIN_AJUSTE
    verificacion.resuelta_por, verificacion.resuelta_en = usuario, timezone.now()
    verificacion.save(update_fields=["resolucion", "resuelta_por", "resuelta_en"])


def por_revisar():
    """Verificaciones con diferencias que ningún administrador revisó todavía."""
    con_dif = VerificacionStockItem.objects.filter(verificacion=OuterRef("pk")).exclude(contado=F("esperado"))
    return VerificacionStock.objects.filter(resolucion=VerificacionStock.SIN_REVISAR).filter(Exists(con_dif))


def estado_por_ubicacion(ubicaciones):
    """Para cada ubicación: cuándo fue su última verificación COMPLETA y si ya toca otra.
    Devuelve [{ubicacion, ultima, dias, vencida}]."""
    ahora = timezone.now()
    ultimas = {}
    for ubicacion_id, creado in (
        VerificacionStock.objects.filter(completa=True, ubicacion__in=ubicaciones)
        .order_by("creado").values_list("ubicacion_id", "creado")
    ):
        ultimas[ubicacion_id] = creado  # la más reciente queda al final
    limite = dias_para_verificar()
    filas = []
    for u in ubicaciones:
        ultima = ultimas.get(u.pk)
        dias = (ahora - ultima).days if ultima else None
        filas.append({"ubicacion": u, "ultima": ultima, "dias": dias, "vencida": ultima is None or ahora - ultima >= timedelta(days=limite)})
    return filas


def filas_hoja_conteo(ubicacion, completa=False):
    """Productos de la hoja de conteo de una ubicación, agrupados por categoría y en orden alfabético.
    Por defecto solo los que el sistema dice que hay (≠ 0); con `completa`, todo el catálogo."""
    hay = dict(Stock.objects.filter(ubicacion=ubicacion).values_list("producto_id", "cantidad"))
    filas = []
    for p in Producto.objects.select_related("categoria").prefetch_related("imagenes").order_by("nombre"):
        cantidad = hay.get(p.pk, 0)
        if cantidad == 0 and not completa:
            continue
        filas.append({
            "producto": p, "codigo": p.codigo, "nombre": p.nombre, "hay": cantidad,
            "categoria": p.categoria.nombre if p.categoria else None,
            "_orden": (p.categoria is None, p.categoria.orden if p.categoria else 0,
                       (p.categoria.nombre if p.categoria else "").lower(), p.nombre.lower()),
        })
    filas.sort(key=lambda f: f["_orden"])
    return filas
