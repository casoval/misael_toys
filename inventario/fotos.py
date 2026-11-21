from catalogo.models import _url_cloudinary_transformada


def foto_panel(producto):
    """Foto cuadrada de 300px para las tarjetas del panel (rápida de cargar,
    nítida en celular). Usa las imágenes ya precargadas: cero consultas extra
    si el queryset hizo prefetch_related('imagenes')."""
    imgs = list(producto.imagenes.all())
    if not imgs:
        return None
    return _url_cloudinary_transformada(imgs[0].imagen.url, "w_300,h_300,c_fill,q_auto,f_auto")


def foto_mini(producto):
    """Miniatura de 96 px para listas y tablas (se muestra a ~32 px; nítida en pantallas de alta densidad).
    Usa las imágenes ya precargadas: pide prefetch_related('imagenes') o 'producto__imagenes'."""
    imgs = list(producto.imagenes.all())
    if not imgs:
        return None
    try:
        return _url_cloudinary_transformada(imgs[0].imagen.url, "w_96,h_96,c_fill,q_auto,f_auto")
    except Exception:  # un archivo de foto roto no debe tumbar la pantalla
        return None


def poner_fotos(objetos, atributo="producto"):
    """Le pone `.foto` (miniatura) a cada objeto de la lista (ítems de venta, movimientos…) según su producto."""
    for o in objetos:
        o.foto = foto_mini(getattr(o, atributo))
    return objetos
