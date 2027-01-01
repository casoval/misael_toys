"""PDFs del panel: cotización (para el cliente), recibo de venta (respaldo) y entrada de productos (interno).

Importante: la cotización y el recibo no incluyen stock ni ubicaciones (solo lo que un cliente puede ver);
el PDF de entrada de productos es de uso INTERNO y sí muestra ubicaciones y cantidades.
Todo el dinero va en enteros (sin decimales)."""
import logging
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from concurrent.futures import TimeoutError as TiempoAgotado
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from urllib.parse import urlparse

from django.conf import settings
from django.utils import timezone
from reportlab.lib import colors
from reportlab.pdfgen import canvas as pdfcanvas
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    Image, KeepInFrame, KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle,
)

from PIL import Image as PILImage, ImageDraw, ImageOps

from catalogo.models import ConfiguracionSitio, _url_cloudinary_transformada

log = logging.getLogger(__name__)

TEAL = colors.HexColor("#0B5C53")
CLAY = colors.HexColor("#E4DFD3")
SOFT = colors.HexColor("#6B6459")
ROJO = colors.HexColor("#C0392B")

# Textos del pie de página (aparece en todas las hojas). Edítalos aquí a gusto.
PIE_TITULO = "Juguetes sensoriales  ·  Potosí, Bolivia  ·  Hechos por terapeutas"
PIE_GRUPO = "Misael Toys pertenece a Grupo Misael  ·  Página principal: neuromisael.com"
PIE_FRASE = "Pensados para estimular los sentidos, calmar y aprender jugando."
PIE_GRACIAS = "¡Gracias por confiar en nosotros!"
LINEA_GRUPO = "Parte de Grupo Misael"  # bajo el nombre de la tienda, arriba a la derecha

MARGEN_LATERAL = 18 * mm
MARGEN_INFERIOR = 33 * mm  # deja lugar al pie (el pie ocupa unos 30 mm desde el borde)


def _bs(valor):
    """Dinero siempre entero: 'Bs. 1234'."""
    return f"Bs. {Decimal(valor).quantize(Decimal('1'), rounding=ROUND_HALF_UP):.0f}"


# --------------------------------------------------------------------------
# Fotos pequeñas de referencia (cotización)
# --------------------------------------------------------------------------
FOTO_MM = 11          # lado de la miniatura en el PDF
FOTO_PX = 180         # resolución con la que se incrusta (nítida pero liviana)


def _url_miniatura(url):
    """Si la foto está en Cloudinary, se pide ya recortada y chica (JPG: el PDF no lee WebP)."""
    return _url_cloudinary_transformada(url, f"w_{FOTO_PX},h_{FOTO_PX},c_fill,q_auto,f_jpg")


@lru_cache(maxsize=256)
def _descargar(url):
    """Descarga una foto (con límite de tamaño y de tiempo). Se recuerda para no repetirla."""
    peticion = urllib.request.Request(url, headers={"User-Agent": "MisaelToys-PDF/1.0"})
    with urllib.request.urlopen(peticion, timeout=5) as respuesta:
        datos = respuesta.read(3_000_000 + 1)
    if len(datos) > 3_000_000:
        raise ValueError("foto demasiado grande")
    return datos


def _a_miniatura(datos):
    """Foto cuadrada, centrada y con esquinas redondeadas, en JPEG liviano."""
    img = PILImage.open(BytesIO(datos))
    img = ImageOps.exif_transpose(img).convert("RGB")
    img = ImageOps.fit(img, (FOTO_PX, FOTO_PX), method=PILImage.LANCZOS)
    mascara = PILImage.new("L", (FOTO_PX, FOTO_PX), 0)
    ImageDraw.Draw(mascara).rounded_rectangle((0, 0, FOTO_PX - 1, FOTO_PX - 1), radius=FOTO_PX // 7, fill=255)
    fondo = PILImage.new("RGB", (FOTO_PX, FOTO_PX), "white")
    fondo.paste(img, (0, 0), mascara)
    salida = BytesIO()
    fondo.save(salida, "JPEG", quality=82, optimize=True)
    return salida.getvalue()


def _marcador_sin_foto():
    """Cuadrito claro con las mismas esquinas, para que las filas sin foto no queden más bajas."""
    img = PILImage.new("RGB", (FOTO_PX, FOTO_PX), "white")
    ImageDraw.Draw(img).rounded_rectangle((0, 0, FOTO_PX - 1, FOTO_PX - 1), radius=FOTO_PX // 7, fill="#F1EEE6")
    salida = BytesIO()
    img.save(salida, "JPEG", quality=80)
    return salida.getvalue()


def _origen_foto(producto):
    """De dónde sale la foto principal: ('url', ...) si está en la nube, ('bytes', ...) si es un
    archivo local, o None si el producto no tiene foto. Se llama en el hilo principal (usa la BD)."""
    imagenes = list(producto.imagenes.all())
    if not imagenes:
        return None
    campo = imagenes[0].imagen
    try:
        url = campo.url
        if url.startswith("http"):
            return ("url", _url_miniatura(url))
        with campo.open("rb") as archivo:
            return ("bytes", archivo.read())
    except Exception:
        log.warning("No se pudo leer la foto del producto %s", producto.pk, exc_info=True)
        return None


def _miniatura_de(origen):
    try:
        datos = _descargar(origen[1]) if origen[0] == "url" else origen[1]
        return _a_miniatura(datos)
    except Exception:
        log.warning("No se pudo preparar una foto para el PDF", exc_info=True)
        return None  # sin foto no se rompe nada: la celda queda vacía


def miniaturas_de(productos, max_segundos=25):
    """{id de producto: bytes JPEG}. Las descargas van en paralelo; si una falla, ese producto
    simplemente sale sin foto. Hay un tiempo máximo TOTAL (`max_segundos`): si la nube está lenta, lo que
    no alcanzó a bajar sale sin foto, en vez de dejar colgada la generación del PDF."""
    origenes = {}
    for p in productos:
        if p.pk not in origenes:
            origenes[p.pk] = _origen_foto(p)
    pendientes = {pk: o for pk, o in origenes.items() if o}
    if not pendientes:
        return {}
    resultado = {}
    pool = ThreadPoolExecutor(max_workers=min(8, len(pendientes)))
    futuros = {pool.submit(_miniatura_de, o): pk for pk, o in pendientes.items()}
    try:
        for futuro in as_completed(futuros, timeout=max_segundos):
            foto = futuro.result()
            if foto:
                resultado[futuros[futuro]] = foto
    except TiempoAgotado:
        log.warning("Se agotó el tiempo bajando fotos para el PDF (%d de %d); el resto sale sin foto",
                    len(resultado), len(pendientes))
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return resultado


FOTO_HOJA_MM = 9      # en la hoja de conteo, un poco más grande: es para reconocer el producto en el estante
FOTO_FILA_MM = 8      # miniatura al lado del nombre en recibos, entradas y verificaciones (casi no ocupa espacio)


def _fotos_de_filas(productos):
    """(fotos, marcador): las miniaturas de esos productos. Si NINGUNO tiene foto, `fotos` queda vacío y el
    PDF ni muestra la columna; si algunos no tienen, llevan un cuadrito claro para que las filas queden parejas."""
    fotos = miniaturas_de(productos)
    return fotos, (_marcador_sin_foto() if fotos else None)


def _imagen_fila(fotos, marcador, producto_id, lado_mm=FOTO_FILA_MM):
    return Image(BytesIO(fotos.get(producto_id) or marcador), width=lado_mm * mm, height=lado_mm * mm)


# --------------------------------------------------------------------------
# Piezas a medida (no están en el catálogo): fotos más grandes que las del catálogo
# --------------------------------------------------------------------------
FOTO_PIEZA_MM = 32        # caja de la foto principal de cada pieza
FOTO_EXTRA_MM = 24        # caja de las demás fotos (van en una fila debajo)
FOTO_PIEZA_PX = 520       # lado más largo con el que se incrusta (nítida pero liviana)


def _url_foto_pieza(url):
    """En Cloudinary se pide ya reducida (sin recortar) y en JPG: el PDF no lee WebP."""
    return _url_cloudinary_transformada(url, f"w_{FOTO_PIEZA_PX},h_{FOTO_PIEZA_PX},c_limit,q_auto,f_jpg")


def _origen_foto_pieza(foto):
    """De dónde sale una foto de pieza: ('url', ...) en la nube, ('bytes', ...) si es local, o None."""
    campo = foto.imagen
    try:
        url = campo.url
        if url.startswith("http"):
            return ("url", _url_foto_pieza(url))
        with campo.open("rb") as archivo:
            return ("bytes", archivo.read())
    except Exception:
        log.warning("No se pudo leer la foto %s de una pieza a medida", foto.pk, exc_info=True)
        return None


def _a_foto_pieza(datos):
    """JPEG liviano que CONSERVA la proporción (no recorta: el cliente debe ver la pieza completa),
    con esquinas suavemente redondeadas."""
    img = ImageOps.exif_transpose(PILImage.open(BytesIO(datos))).convert("RGB")
    img.thumbnail((FOTO_PIEZA_PX, FOTO_PIEZA_PX), PILImage.LANCZOS)
    ancho, alto = img.size
    mascara = PILImage.new("L", (ancho, alto), 0)
    ImageDraw.Draw(mascara).rounded_rectangle((0, 0, ancho - 1, alto - 1), radius=max(4, min(ancho, alto) // 14), fill=255)
    fondo = PILImage.new("RGB", (ancho, alto), "white")
    fondo.paste(img, (0, 0), mascara)
    salida = BytesIO()
    fondo.save(salida, "JPEG", quality=82, optimize=True)
    return salida.getvalue()


def _foto_pieza_lista(origen):
    try:
        datos = _descargar(origen[1]) if origen[0] == "url" else origen[1]
        return _a_foto_pieza(datos)
    except Exception:
        log.warning("No se pudo preparar una foto de pieza para el PDF", exc_info=True)
        return None  # sin esa foto no se rompe nada


def fotos_de_piezas(piezas):
    """{id de foto: bytes JPEG} de todas las fotos de las piezas. Descargas en paralelo; si una
    falla, esa foto simplemente no sale."""
    origenes = {}
    for pieza in piezas:
        for foto in pieza.fotos.all():
            origenes[foto.pk] = _origen_foto_pieza(foto)
    pendientes = {pk: o for pk, o in origenes.items() if o}
    if not pendientes:
        return {}
    with ThreadPoolExecutor(max_workers=min(8, len(pendientes))) as pool:
        resultados = list(pool.map(_foto_pieza_lista, pendientes.values()))
    return {pk: foto for pk, foto in zip(pendientes, resultados) if foto}


def _imagen_en_caja(datos, caja_mm):
    """Imagen que cabe en un cuadrado de `caja_mm`, sin deformarse."""
    ancho, alto = PILImage.open(BytesIO(datos)).size
    escala = min(caja_mm * mm / ancho, caja_mm * mm / alto)
    return Image(BytesIO(datos), width=ancho * escala, height=alto * escala)


def _tabla_piezas(piezas, fotos, st, inicio=1):
    """Tabla de las piezas a medida: foto principal, nombre, descripción y medidas (si las hay),
    cantidad y precio. Las demás fotos van en una fila debajo de la pieza. NUNCA muestra costos."""
    def fotos_de(pieza):
        return [fotos[f.pk] for f in pieza.fotos.all() if f.pk in fotos]

    con_fotos = any(fotos_de(pz) for pz in piezas)
    estilo_nombre = ParagraphStyle("pn", parent=st["normal"], fontName="Helvetica-Bold", fontSize=10.5, leading=13)
    estilo_chico = ParagraphStyle("pc", parent=st["chico"], textColor=SOFT, spaceBefore=2)

    cabecera = ["N°"] + ([""] if con_fotos else []) + ["Descripción", "Cant.", "P. unitario", "Subtotal"]
    anchos = [9 * mm] + ([36 * mm] if con_fotos else []) + [(58 if con_fotos else 94) * mm, 14 * mm, 26 * mm, 26 * mm]
    ultima = len(cabecera) - 1
    filas, estilos, grupos = [cabecera], [], []
    for n, pz in enumerate(piezas, start=inicio):
        imgs = fotos_de(pz)
        texto = [Paragraph(_esc(pz.nombre), estilo_nombre),
                 Paragraph(_esc(pz.descripcion).replace("\n", "<br/>"), st["normal"])]
        if pz.medidas:
            texto.append(Paragraph(f"<b>Medidas:</b> {_esc(pz.medidas)}", estilo_chico))
        fila = [str(n)]
        if con_fotos:
            fila.append(_imagen_en_caja(imgs[0], FOTO_PIEZA_MM) if imgs else "")
        fila += [texto, str(pz.cantidad), _bs(pz.precio_unitario), _bs(pz.subtotal)]
        filas.append(fila)
        r = len(filas) - 1
        estilos.append(("TOPPADDING", (0, r), (-1, r), 6))
        fin = r
        if len(imgs) > 1:  # las demás fotos, en una fila debajo (ocupa todo el ancho menos la columna N°)
            miniaturas = [_imagen_en_caja(d, FOTO_EXTRA_MM) for d in imgs[1:]]
            tira = Table([miniaturas], colWidths=[(FOTO_EXTRA_MM + 3) * mm] * len(miniaturas))
            tira.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 3 * mm),
                                      ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
                                      ("VALIGN", (0, 0), (-1, -1), "TOP")]))
            filas.append([""] + [tira] + [""] * (ultima - 1))
            fin = r + 1
            estilos += [("SPAN", (1, fin), (ultima, fin)), ("TOPPADDING", (0, fin), (-1, fin), 2),
                        ("NOSPLIT", (0, r), (-1, fin))]
        estilos.append(("LINEBELOW", (0, fin), (-1, fin), 0.4, CLAY))
        estilos.append(("BOTTOMPADDING", (0, fin), (-1, fin), 6))
        grupos.append((r, fin))

    t = Table(filas, colWidths=anchos, repeatRows=1)
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), TEAL), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"), ("FONTSIZE", (0, 0), (-1, -1), 10),
        ("TOPPADDING", (0, 0), (-1, 0), 5), ("BOTTOMPADDING", (0, 0), (-1, 0), 5),
        ("VALIGN", (0, 0), (-1, 0), "MIDDLE"), ("VALIGN", (0, 1), (-1, -1), "TOP"),
        ("ALIGN", (ultima - 2, 0), (ultima, -1), "RIGHT"), ("ALIGN", (ultima - 2, 0), (ultima - 2, -1), "CENTER"),
        ("ALIGN", (0, 0), (0, -1), "CENTER"), ("ALIGN", (1, 0), (1, 0), "LEFT"),
        *estilos,
    ]))
    return t


def _esc(texto):
    return (texto or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _variante(item):
    return f" <font size=\"7\">({_esc(item.variante)})</font>" if getattr(item, "variante", "") else ""


def _nombre_con_codigo(producto):
    """Nombre del producto con su código al lado, pequeño y en gris (discreto pero a la vista)."""
    codigo = f' <font size="7.5" color="#8F8778">&nbsp;{_esc(producto.codigo)}</font>' if producto.codigo else ""
    return _esc(producto.nombre) + codigo


def _estilos():
    base = getSampleStyleSheet()["Normal"]
    normal = ParagraphStyle("n", parent=base, fontName="Helvetica", fontSize=10, leading=14)
    return {
        "normal": normal,
        "chico": ParagraphStyle("c", parent=normal, fontSize=8.5, textColor=SOFT, leading=12),
        "titulo": ParagraphStyle("t", parent=normal, fontName="Helvetica-Bold", fontSize=20, textColor=TEAL, leading=24),
        "negrita": ParagraphStyle("b", parent=normal, fontName="Helvetica-Bold"),
        "der": ParagraphStyle("d", parent=normal, alignment=2),
        "gracias": ParagraphStyle("g", parent=normal, fontName="Helvetica-Bold", textColor=TEAL),
    }


def lineas_contacto(config):
    """Líneas del bloque de contacto (arriba a la derecha). Solo teléfonos de
    contacto: los WhatsApp se usan en los botones del sitio, no en los documentos."""
    lineas = [f"<b>{_esc(config.nombre_tienda)}</b>", f"<font color='#0B5C53'>{LINEA_GRUPO}</font>"]
    if config.contactos:
        lineas.append("Tel: " + "  ·  ".join(_esc(n) for n in config.contactos))
    if config.email_contacto:
        lineas.append(_esc(config.email_contacto))
    return lineas


def _cabecera(config, st, logo_alto_mm=36, logo_ancho_mm=54):
    """Logo (grande) a la izquierda; nombre, grupo y contacto a la derecha."""
    contacto = lineas_contacto(config)

    logo_path = Path(settings.BASE_DIR) / "static" / "img" / "logo.png"
    if logo_path.exists():
        img = Image(str(logo_path))
        ratio = img.imageHeight / float(img.imageWidth)
        ancho, alto = logo_ancho_mm * mm, logo_ancho_mm * mm * ratio
        if alto > logo_alto_mm * mm:
            alto, ancho = logo_alto_mm * mm, logo_alto_mm * mm / ratio
        img.drawWidth, img.drawHeight = ancho, alto
        img.hAlign = "LEFT"
        izq = [img]
    else:
        izq = [Paragraph(_esc(config.nombre_tienda), st["titulo"])]

    cab = Table([[izq, Paragraph("<br/>".join(contacto), st["der"])]], colWidths=[96 * mm, 73 * mm])
    cab.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                             ("RIGHTPADDING", (0, 0), (-1, -1), 0)]))
    return cab


def _contacto_pie(config):
    """El pie NO repite teléfonos ni correo (ya están arriba): solo la tienda en línea."""
    sitio = urlparse(settings.SITE_URL).netloc
    return [f"Tienda en línea: {sitio}"] if sitio else []


def _dibujar_pie(config):
    """Devuelve la función que dibuja el pie en cada página."""
    partes = _contacto_pie(config)

    def pie(canvas, doc):
        ancho, alto = A4
        centro = ancho / 2
        base = 11 * mm
        canvas.saveState()
        canvas.setStrokeColor(TEAL)
        canvas.setLineWidth(0.8)
        canvas.line(MARGEN_LATERAL, base + 17 * mm, ancho - MARGEN_LATERAL, base + 17 * mm)
        canvas.setFillColor(TEAL)
        canvas.setFont("Helvetica-Bold", 9.5)
        canvas.drawCentredString(centro, base + 12 * mm, PIE_TITULO)
        canvas.setFont("Helvetica-Bold", 8.5)
        canvas.drawCentredString(centro, base + 8 * mm, PIE_GRUPO)
        canvas.setFillColor(SOFT)
        canvas.setFont("Helvetica", 8.5)
        canvas.drawCentredString(centro, base + 4 * mm, PIE_FRASE)
        # Una sola línea: si hay muchos datos y no caben, se quitan los últimos
        disponible = ancho - 2 * MARGEN_LATERAL
        grupo = list(partes)
        while len(grupo) > 1 and canvas.stringWidth("  ·  ".join(grupo), "Helvetica", 8.5) > disponible:
            grupo.pop()
        if grupo:
            canvas.drawCentredString(centro, base, "  ·  ".join(grupo))
        canvas.setFont("Helvetica", 7.5)
        canvas.drawRightString(ancho - MARGEN_LATERAL, base - 5 * mm, f"Página {doc.page}")
        canvas.restoreState()

    return pie


def _canvas_con_marca(texto):
    """Canvas que estampa una marca de agua translúcida ENCIMA del contenido de cada página."""
    class CanvasConMarca(pdfcanvas.Canvas):
        def showPage(self):
            ancho, alto = A4
            self.saveState()
            self.setFillColor(colors.Color(0.75, 0.22, 0.17, alpha=0.2))
            self.setFont("Helvetica-Bold", 84)
            self.translate(ancho / 2, alto / 2)
            self.rotate(35)
            self.drawCentredString(0, 0, texto)
            self.restoreState()
            super().showPage()
    return CanvasConMarca


def _documento(buf, titulo, config):
    return SimpleDocTemplate(
        buf, pagesize=A4, leftMargin=MARGEN_LATERAL, rightMargin=MARGEN_LATERAL, topMargin=14 * mm,
        bottomMargin=MARGEN_INFERIOR, title=f"{titulo} - {config.nombre_tienda}", author=config.nombre_tienda,
    )


def _tabla_totales(subtotal, detalle_reglas, descuento_extra, total, st):
    tot = [["Subtotal", _bs(subtotal)]]
    for linea in filter(None, detalle_reglas.split("\n")):
        nombre, _, monto = linea.rpartition(": ")
        tot.append([Paragraph(f"Promoción: {_esc(nombre)}", st["normal"]), monto.replace("-Bs.", "- Bs.")])
    if descuento_extra:
        tot.append(["Descuento adicional", f"- {_bs(descuento_extra)}"])
    tot.append([Paragraph("<b>TOTAL</b>", st["normal"]), Paragraph(f"<b>{_bs(total)}</b>", st["der"])])
    t = Table(tot, colWidths=[119 * mm, 50 * mm])
    t.setStyle(TableStyle([
        ("ALIGN", (1, 0), (1, -1), "RIGHT"), ("FONTSIZE", (0, 0), (-1, -1), 10),
        ("LINEABOVE", (0, -1), (-1, -1), 1, TEAL), ("FONTSIZE", (0, -1), (-1, -1), 12),
        ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))
    return t


def _tabla_items(filas, anchos):
    t = Table(filas, colWidths=anchos, repeatRows=1)
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), TEAL), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"), ("FONTSIZE", (0, 0), (-1, -1), 10),
        ("ALIGN", (1, 0), (-1, -1), "RIGHT"), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#FAF7F1")]),
        ("LINEBELOW", (0, 0), (-1, -1), 0.4, CLAY),
        ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]))
    return t


# --------------------------------------------------------------------------
# Cotización
# --------------------------------------------------------------------------
def generar_pdf_cotizacion(cot):
    config = ConfiguracionSitio.get()
    st = _estilos()
    buf = BytesIO()
    doc = _documento(buf, f"Cotización {cot.numero}", config)

    el = [_cabecera(config, st), Spacer(1, 4 * mm)]

    fecha = timezone.localtime(cot.creado).date()
    vence = fecha + timedelta(days=cot.validez_dias)
    el += [Paragraph(f"COTIZACIÓN N° {cot.numero}", st["titulo"]), Spacer(1, 1.5 * mm)]
    # Cliente a la izquierda, fechas a la derecha: una línea menos
    izquierda = f"Cliente: <b>{_esc(cot.cliente)}</b>" if cot.cliente else ""
    derecha = f"Fecha: {fecha:%d/%m/%Y}<br/>Válida hasta: {vence:%d/%m/%Y}"
    datos = Table([[Paragraph(izquierda, st["normal"]), Paragraph(derecha, st["der"])]], colWidths=[100 * mm, 69 * mm])
    datos.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                               ("RIGHTPADDING", (0, 0), (-1, -1), 0), ("TOPPADDING", (0, 0), (-1, -1), 0),
                               ("BOTTOMPADDING", (0, 0), (-1, -1), 0)]))
    el += [datos, Spacer(1, 4 * mm)]

    # Foto pequeña de cada producto como referencia para el cliente (11 mm: casi no ocupa espacio).
    # Si NINGÚN producto tiene foto, la columna ni se muestra; si algunos no tienen, llevan un cuadrito claro.
    items = list(cot.items.select_related("producto").prefetch_related("producto__imagenes"))
    if items:
        fotos = miniaturas_de([it.producto for it in items])
        con_fotos = bool(fotos)
        marcador = _marcador_sin_foto() if con_fotos else None
        # Primera columna: N° de ítem (1, 2, 3…), para ubicar rápido cada producto.
        filas = [["N°"] + [""] * con_fotos + ["Producto", "Cant.", "P. unitario", "Subtotal"]]
        for n, it in enumerate(items, start=1):
            fila = [str(n)]
            if con_fotos:
                fila.append(Image(BytesIO(fotos.get(it.producto_id) or marcador), width=FOTO_MM * mm, height=FOTO_MM * mm))
            fila += [Paragraph(_nombre_con_codigo(it.producto) + _variante(it), st["normal"]), str(it.cantidad),
                     _bs(it.precio_unitario), _bs(it.subtotal)]
            filas.append(fila)
        if con_fotos:
            tabla = _tabla_items(filas, [9 * mm, 15 * mm, 62 * mm, 16 * mm, 34 * mm, 33 * mm])
            tabla.setStyle(TableStyle([
                ("ALIGN", (0, 0), (1, -1), "CENTER"), ("ALIGN", (2, 0), (2, -1), "LEFT"),
                ("TOPPADDING", (0, 1), (-1, -1), 1.5), ("BOTTOMPADDING", (0, 1), (-1, -1), 1.5),
            ]))
        else:
            tabla = _tabla_items(filas, [9 * mm, 76 * mm, 18 * mm, 33 * mm, 33 * mm])
            tabla.setStyle(TableStyle([("ALIGN", (0, 0), (0, -1), "CENTER"), ("ALIGN", (1, 0), (1, -1), "LEFT")]))
        el += [tabla, Spacer(1, 4 * mm)]

    # Piezas a medida (no están en el catálogo): nombre, descripción, medidas opcionales y fotos.
    # Siguen la numeración de los productos y comparten los mismos totales.
    piezas = list(cot.items_personalizados.prefetch_related("fotos"))
    if piezas:
        el += [_tabla_piezas(piezas, fotos_de_piezas(piezas), st, inicio=len(items) + 1), Spacer(1, 4 * mm)]
    el.append(_tabla_totales(cot.subtotal, cot.detalle_reglas, cot.descuento_extra, cot.total, st))

    if cot.observaciones:
        el += [Spacer(1, 5 * mm), Paragraph("Observaciones", st["negrita"]),
               Paragraph(_esc(cot.observaciones).replace("\n", "<br/>"), st["normal"])]

    disponibilidad = ", sujeta a disponibilidad" if items else ""  # lo hecho a medida no tiene "stock"
    notas = [f"Precios en bolivianos (Bs.). Cotización válida por {cot.validez_dias} días{disponibilidad}."]
    if config.envios_nacionales and config.texto_envios:
        notas.append(_esc(config.texto_envios).rstrip(".") + (f". {_esc(config.detalle_envios).rstrip('.')}" if config.detalle_envios else "") + ".")
    # Las notas finales van juntas: nunca queda "¡Gracias!" solo en otra hoja
    el.append(KeepTogether([Spacer(1, 3.5 * mm), Paragraph(" ".join(notas), st["chico"]),
                            Spacer(1, 2 * mm), Paragraph(PIE_GRACIAS, st["gracias"])]))

    pie = _dibujar_pie(config)
    doc.build(el, onFirstPage=pie, onLaterPages=pie)
    return buf.getvalue()


# --------------------------------------------------------------------------
# Recibo de venta (respaldo): SIEMPRE una sola hoja
# --------------------------------------------------------------------------
def generar_pdf_recibo(venta):
    config = ConfiguracionSitio.get()
    st = _estilos()
    buf = BytesIO()
    numero = f"{venta.pk:05d}"
    doc = _documento(buf, f"Recibo de venta {numero}", config)

    el = [_cabecera(config, st, logo_alto_mm=26, logo_ancho_mm=40), Spacer(1, 4 * mm)]

    fecha = timezone.localtime(venta.creado)
    el += [Paragraph(f"RECIBO DE VENTA N° {numero}", st["titulo"]), Spacer(1, 2 * mm)]
    datos = [f"Fecha: {fecha:%d/%m/%Y}  ·  Hora: {fecha:%H:%M}",
             f"Atendió: <b>{_esc(venta.vendedor.username) if venta.vendedor else '—'}</b>"]
    if venta.cliente:
        datos.insert(1, f"Cliente: <b>{_esc(venta.cliente)}</b>")
    if venta.anulada:
        datos.append("<font color='#C0392B'><b>VENTA ANULADA</b></font>")
    el += [Paragraph("<br/>".join(datos), st["normal"]), Spacer(1, 4 * mm)]

    items = list(venta.items.select_related("producto").prefetch_related("producto__imagenes"))
    fotos, marcador = _fotos_de_filas([it.producto for it in items])
    con_fotos = bool(fotos)
    filas = [["N°", "Cant.", "Cód."] + [""] * con_fotos + ["Producto", "P. unitario", "Subtotal"]]
    for n, it in enumerate(items, start=1):
        fila = [str(n), str(it.cantidad), it.producto.codigo or "—"]
        if con_fotos:
            fila.append(_imagen_fila(fotos, marcador, it.producto_id))
        filas.append(fila + [Paragraph(_esc(it.producto.nombre) + _variante(it), st["normal"]), _bs(it.precio_unitario), _bs(it.subtotal)])
    if con_fotos:
        tabla = _tabla_items(filas, [9 * mm, 14 * mm, 17 * mm, 11 * mm, 56 * mm, 30 * mm, 32 * mm])
        tabla.setStyle(TableStyle([("ALIGN", (0, 0), (1, -1), "CENTER"), ("ALIGN", (2, 0), (2, -1), "LEFT"),
                                   ("ALIGN", (3, 0), (3, -1), "CENTER"), ("ALIGN", (4, 0), (4, -1), "LEFT"),
                                   ("TOPPADDING", (0, 1), (-1, -1), 1.5), ("BOTTOMPADDING", (0, 1), (-1, -1), 1.5)]))
    else:
        tabla = _tabla_items(filas, [9 * mm, 14 * mm, 19 * mm, 60 * mm, 33 * mm, 34 * mm])
        tabla.setStyle(TableStyle([("ALIGN", (0, 0), (1, -1), "CENTER"), ("ALIGN", (2, 0), (3, -1), "LEFT")]))
    el += [tabla, Spacer(1, 3 * mm),
           _tabla_totales(venta.subtotal, venta.detalle_reglas, venta.descuento_extra, venta.total, st)]

    if venta.observaciones:
        el += [Spacer(1, 4 * mm), Paragraph("Observaciones", st["negrita"]),
               Paragraph(_esc(venta.observaciones).replace("\n", "<br/>"), st["normal"])]

    firmas = Table(
        [["", "", ""], [Paragraph("Entregado por", st["chico"]), "", Paragraph("Recibí conforme", st["chico"])]],
        colWidths=[70 * mm, 29 * mm, 70 * mm], rowHeights=[14 * mm, 5 * mm],
    )
    firmas.setStyle(TableStyle([("LINEBELOW", (0, 0), (0, 0), 0.6, SOFT), ("LINEBELOW", (2, 0), (2, 0), 0.6, SOFT),
                                ("LEFTPADDING", (0, 0), (-1, -1), 0), ("TOPPADDING", (0, 0), (-1, -1), 1)]))
    el += [Spacer(1, 8 * mm), firmas, Spacer(1, 5 * mm),
           Paragraph("Recibo de respaldo. No reemplaza a una factura.", st["chico"]),
           Spacer(1, 2 * mm), Paragraph(PIE_GRACIAS, st["gracias"])]

    # Pase lo que pase (aunque la venta tenga muchísimos productos) cabe en UNA hoja:
    # si el contenido es más alto que la hoja, se reduce proporcionalmente.
    marco = KeepInFrame(doc.width - 12, doc.height - 12, el, mode="shrink")
    pie = _dibujar_pie(config)
    extra = {"canvasmaker": _canvas_con_marca("ANULADA")} if venta.anulada else {}
    doc.build([marco], onFirstPage=pie, onLaterPages=pie, **extra)
    return buf.getvalue()


# --------------------------------------------------------------------------
# Entrada de productos (lote de stock) — documento INTERNO
# --------------------------------------------------------------------------
def generar_pdf_lote(lote):
    """PDF de una entrada de productos: cabecera con N°, fecha, quién y modo; tabla con producto,
    ubicación, lo que había, el cambio y lo que quedó; totales por ubicación y líneas de firma.
    Puede tener muchas filas: se reparte en varias hojas (la cabecera de la tabla se repite)."""
    config = ConfiguracionSitio.get()
    st = _estilos()
    buf = BytesIO()
    numero = f"{lote.pk:05d}"
    doc = _documento(buf, f"{'Traslado' if lote.modo == lote.TRASLADO else 'Entrada'} de productos {numero}", config)

    el = [_cabecera(config, st, logo_alto_mm=26, logo_ancho_mm=40), Spacer(1, 4 * mm)]
    fecha = timezone.localtime(lote.creado)
    es_traslado = lote.modo == lote.TRASLADO
    el += [Paragraph(f"{'TRASLADO' if es_traslado else 'ENTRADA'} DE PRODUCTOS N° {numero}", st["titulo"]), Spacer(1, 2 * mm)]
    modo = {lote.FIJAR: "Conteo físico / corrección (la cantidad quedó fijada)",
            lote.TRASLADO: "Traslado entre ubicaciones"}.get(lote.modo, "Suma al stock actual")
    datos = [f"Fecha: {fecha:%d/%m/%Y}  ·  Hora: {fecha:%H:%M}",
             f"Registró: <b>{_esc(lote.usuario.username) if lote.usuario else '—'}</b>",
             f"Tipo: <b>{modo}</b>"]
    if lote.nota:
        datos.append(f"Nota: {_esc(lote.nota)}")
    if lote.anulado:
        quien = _esc(lote.anulado_por.username) if lote.anulado_por else "—"
        cuando = f" el {timezone.localtime(lote.anulado_en):%d/%m/%Y %H:%M}" if lote.anulado_en else ""
        datos.append(f"<font color='#C0392B'><b>ENTRADA ANULADA</b> por {quien}{cuando}"
                     + (f" — {_esc(lote.motivo_anulacion)}" if lote.motivo_anulacion else "") + "</font>")
    el += [Paragraph("<br/>".join(datos), st["normal"]), Spacer(1, 4 * mm)]

    movs = list(lote.movimientos.select_related("producto", "ubicacion").prefetch_related("producto__imagenes")
                .order_by("producto__nombre", "ubicacion__orden"))
    con_saldos = any(m.antes is not None for m in movs)  # las entradas antiguas recreadas no traen Había/Quedó
    fotos, marcador = _fotos_de_filas([m.producto for m in movs])
    con_fotos = bool(fotos)
    c = 3 if con_fotos else 2             # columna del nombre del producto (la foto va justo antes)
    encabezado = ["N°", "Cód."] + [""] * con_fotos + ["Producto", "Ubicación"] + (["Había", "Cambio", "Quedó"] if con_saldos else ["Cantidad"])
    filas = [encabezado]
    por_ubicacion = {}
    for n, m in enumerate(movs, start=1):
        fila = [str(n), m.producto.codigo or "—"]
        if con_fotos:
            fila.append(_imagen_fila(fotos, marcador, m.producto_id))
        fila += [Paragraph(_esc(m.producto.nombre), st["normal"]), Paragraph(_esc(m.ubicacion.nombre), st["normal"])]
        fila += ([str(m.antes) if m.antes is not None else "—", f"{m.cantidad:+d}",
                  str(m.despues) if m.despues is not None else "—"] if con_saldos else [f"{m.cantidad:+d}"])
        filas.append(fila)
        por_ubicacion[m.ubicacion.nombre] = por_ubicacion.get(m.ubicacion.nombre, 0) + m.cantidad
    if not movs:
        filas.append(["", ""] + [""] * con_fotos + [Paragraph("Sin movimientos (todo ya tenía esas cantidades).", st["chico"])]
                     + [""] * (len(encabezado) - c - 1))
    if con_saldos:
        anchos = [9, 17] + [11] * con_fotos + [47 if con_fotos else 58, 31, 18, 18, 18]
    else:
        anchos = [10, 20] + [11] * con_fotos + [74 if con_fotos else 85, 36, 18]
    tabla = _tabla_items(filas, [a * mm for a in anchos])
    estilo = [("ALIGN", (0, 0), (1, -1), "CENTER"), ("ALIGN", (c, 0), (c + 1, -1), "LEFT"),
              ("FONTNAME", (c + 2, 1), (-1, -1), "Helvetica-Bold") if not con_saldos else ("FONTNAME", (c + 3, 1), (c + 4, -1), "Helvetica-Bold")]
    if con_fotos:
        estilo += [("ALIGN", (2, 0), (2, -1), "CENTER"), ("TOPPADDING", (0, 1), (-1, -1), 1.5), ("BOTTOMPADDING", (0, 1), (-1, -1), 1.5)]
    tabla.setStyle(TableStyle(estilo))
    el += [tabla, Spacer(1, 4 * mm)]

    if es_traslado:
        etiqueta_total, total_txt = "Unidades trasladadas", str(sum(m.cantidad for m in movs if m.cantidad > 0))
    else:
        total = sum(m.cantidad for m in movs)
        etiqueta_total, total_txt = ("Diferencia neta" if lote.modo == lote.FIJAR else "Total de unidades"), f"{total:+d}"
    resumen = [[Paragraph(f"<b>Productos:</b> {len({m.producto_id for m in movs})}", st["normal"]),
                Paragraph(f"<b>Cantidades:</b> {len(movs)}", st["normal"]),
                Paragraph(f"<b>{etiqueta_total}:</b> {total_txt}", st["normal"])]]
    for nombre, u in por_ubicacion.items():
        resumen.append([Paragraph(f"{_esc(nombre)}", st["normal"]), "", Paragraph(f"{u:+d} unid.", st["normal"])])
    r = Table(resumen, colWidths=[60 * mm, 40 * mm, 69 * mm])
    r.setStyle(TableStyle([("LINEABOVE", (0, 0), (-1, 0), 1, TEAL), ("TOPPADDING", (0, 0), (-1, -1), 2),
                           ("BOTTOMPADDING", (0, 0), (-1, -1), 2), ("LEFTPADDING", (0, 0), (-1, -1), 0)]))
    el += [KeepTogether([r])]

    # Verificación del trabajador del lugar (si la entrada la necesita), por ubicación
    if lote.requiere_verificacion and movs and not lote.anulado:
        verifs = {v.ubicacion_id: v for v in lote.verificaciones.select_related("usuario")}
        lineas = []
        a_verificar = {m.ubicacion_id: m.ubicacion.nombre for m in movs}
        for ubicacion_id, nombre in sorted(a_verificar.items(), key=lambda x: x[1]):
            v = verifs.get(ubicacion_id)
            rol = f" ({'envía' if por_ubicacion.get(nombre, 0) < 0 else 'recibe'})" if es_traslado else ""
            if v is None:
                lineas.append(f"<b>{_esc(nombre)}{rol}:</b> pendiente de verificar")
                continue
            quien = _esc(v.usuario.username) if v.usuario else "—"
            linea = f"<b>{_esc(nombre)}{rol}:</b> verificada por {quien} el {timezone.localtime(v.creado):%d/%m/%Y %H:%M}"
            if v.observacion:
                linea += f"<br/>Observación: {_esc(v.observacion)}"
            lineas.append(linea)
        el += [Spacer(1, 4 * mm), KeepTogether([Paragraph("VERIFICACIÓN DE LA ENTRADA", st["negrita"]),
                                                Spacer(1, 1 * mm), Paragraph("<br/>".join(lineas), st["normal"])])]

    firmas = Table(
        [["", "", ""], [Paragraph("Entregado por (envía)" if es_traslado else "Entregado por", st["chico"]), "",
                        Paragraph("Recibido por (recibe)" if es_traslado else "Recibido / verificado por", st["chico"])]],
        colWidths=[70 * mm, 29 * mm, 70 * mm], rowHeights=[14 * mm, 5 * mm],
    )
    firmas.setStyle(TableStyle([("LINEBELOW", (0, 0), (0, 0), 0.6, SOFT), ("LINEBELOW", (2, 0), (2, 0), 0.6, SOFT),
                                ("LEFTPADDING", (0, 0), (-1, -1), 0), ("TOPPADDING", (0, 0), (-1, -1), 1)]))
    el += [Spacer(1, 8 * mm), KeepTogether([firmas, Spacer(1, 4 * mm),
           Paragraph("Documento interno de control de inventario.", st["chico"])])]

    pie = _dibujar_pie(config)
    extra = {"canvasmaker": _canvas_con_marca("ANULADA")} if lote.anulado else {}
    doc.build(el, onFirstPage=pie, onLaterPages=pie, **extra)
    return buf.getvalue()


# --------------------------------------------------------------------------
# Hoja de conteo (stock actual de una ubicación, para guiarse al contar) — AYUDA, no cambia nada
# --------------------------------------------------------------------------
def generar_pdf_hoja_conteo(ubicacion, filas, ciego=False, completa=False):
    """Hoja para llevar en mano al contar una ubicación: lo que dice el sistema (salvo en «conteo a ciegas»),
    una casilla vacía «Contado» y otra para observaciones, agrupado por categoría. Al final, renglones libres
    para productos que aparezcan y no estén en la lista.

    `filas`: [{"codigo", "nombre", "categoria", "hay"}] ya ordenadas por categoría y nombre."""
    config = ConfiguracionSitio.get()
    st = _estilos()
    buf = BytesIO()
    doc = _documento(buf, f"Hoja de conteo {ubicacion.nombre}", config)
    ahora = timezone.localtime()

    el = [_cabecera(config, st, logo_alto_mm=26, logo_ancho_mm=40), Spacer(1, 4 * mm)]
    el += [Paragraph(f"HOJA DE CONTEO · {_esc(ubicacion.nombre).upper()}", st["titulo"]), Spacer(1, 2 * mm)]
    datos = [f"Stock según el sistema al {ahora:%d/%m/%Y %H:%M}",
             "Es solo una <b>ayuda para contar</b>: no cambia el stock. Anota lo que cuentas y luego regístralo en "
             "<b>Verificar stock</b>."]
    if ciego:
        datos.append("<b>Conteo a ciegas:</b> esta hoja no muestra las cantidades del sistema.")
    datos.append(("Se listan todos los productos del catálogo." if completa else
                  "Se listan los productos que el sistema dice que hay (los negativos son ventas por cubrir).")
                 + f" Total: <b>{len(filas)}</b>.")
    el += [Paragraph("<br/>".join(datos), st["normal"]), Spacer(1, 4 * mm)]

    fotos, marcador = _fotos_de_filas([f["producto"] for f in filas if f.get("producto") is not None])
    con_fotos = bool(fotos)
    c = 3 if con_fotos else 2             # columna del nombre (la foto va justo antes)
    encabezado = ["N°", "Cód."] + [""] * con_fotos + ["Producto"] + ([] if ciego else ["Sistema"]) + ["Contado", "Observación"]
    if ciego:
        anchos = [9, 17] + [11] * con_fotos + [73 if con_fotos else 84, 25, 34]
    else:
        anchos = [9, 17] + [11] * con_fotos + [55 if con_fotos else 66, 18, 25, 34]
    anchos = [a * mm for a in anchos]
    columnas = len(encabezado)
    col_contado = columnas - 2
    rows, subtitulos = [encabezado], []
    categoria_actual, n = object(), 0
    for f in filas:
        if f["categoria"] != categoria_actual:
            categoria_actual = f["categoria"]
            subtitulos.append(len(rows))
            rows.append([Paragraph(f"<b>{_esc(categoria_actual or 'Sin categoría')}</b>", st["normal"])] + [""] * (columnas - 1))
        n += 1
        fila = [str(n), f["codigo"] or "—"]
        if con_fotos:
            fila.append(_imagen_fila(fotos, marcador, f["producto"].pk, FOTO_HOJA_MM) if f.get("producto") is not None else "")
        fila.append(Paragraph(_esc(f["nombre"]), st["normal"]))
        if not ciego:
            fila.append(str(f["hay"]))
        rows.append(fila + ["", ""])
    if not filas:
        rows.append(["", ""] + [""] * con_fotos + [Paragraph("No hay productos con stock en el sistema.", st["chico"])] + [""] * (columnas - c - 1))
    inicio_libres = len(rows)
    rows.append([Paragraph("<b>Otros productos encontrados (no están en la lista)</b>", st["normal"])] + [""] * (columnas - 1))
    for _ in range(5):
        rows.append([""] * columnas)

    tabla = _tabla_items(rows, anchos)
    relleno = 2.5 if con_fotos else 6     # con foto la fila ya es alta: menos aire arriba y abajo
    estilo = [("ALIGN", (0, 0), (0, -1), "CENTER"), ("ALIGN", (1, 0), (c, -1), "LEFT"),
              ("ALIGN", (c + 1, 0), (-1, -1), "CENTER"), ("ALIGN", (-1, 0), (-1, -1), "LEFT"),
              ("TOPPADDING", (0, 1), (-1, -1), relleno), ("BOTTOMPADDING", (0, 1), (-1, -1), relleno),
              ("BOX", (col_contado, 1), (col_contado, -1), 0.6, SOFT),
              ("BOX", (col_contado + 1, 1), (col_contado + 1, -1), 0.6, SOFT),
              ("INNERGRID", (col_contado, 1), (col_contado + 1, -1), 0.4, SOFT)]
    if con_fotos:
        estilo.append(("ALIGN", (2, 0), (2, -1), "CENTER"))
        for r in range(inicio_libres + 1, len(rows)):    # renglones libres: espacio cómodo para escribir a mano
            estilo += [("TOPPADDING", (0, r), (-1, r), 9), ("BOTTOMPADDING", (0, r), (-1, r), 9)]
    if not ciego:
        estilo.append(("FONTNAME", (c + 1, 1), (c + 1, -1), "Helvetica-Bold"))
    for i in subtitulos + [inicio_libres]:
        estilo += [("SPAN", (0, i), (-1, i)), ("BACKGROUND", (0, i), (-1, i), colors.HexColor("#E3F4F1")),
                   ("ALIGN", (0, i), (-1, i), "LEFT"), ("BOX", (col_contado, i), (col_contado + 1, i), 0, colors.white),
                   ("TOPPADDING", (0, i), (-1, i), 4), ("BOTTOMPADDING", (0, i), (-1, i), 4)]
    tabla.setStyle(TableStyle(estilo))
    el += [tabla, Spacer(1, 8 * mm)]

    firmas = Table([["", "", ""], [Paragraph("Contó", st["chico"]), "", Paragraph("Fecha", st["chico"])]],
                   colWidths=[90 * mm, 20 * mm, 59 * mm], rowHeights=[12 * mm, 5 * mm])
    firmas.setStyle(TableStyle([("LINEBELOW", (0, 0), (0, 0), 0.6, SOFT), ("LINEBELOW", (2, 0), (2, 0), 0.6, SOFT),
                                ("LEFTPADDING", (0, 0), (-1, -1), 0), ("TOPPADDING", (0, 0), (-1, -1), 1)]))
    el += [KeepTogether([firmas])]

    pie = _dibujar_pie(config)
    doc.build(el, onFirstPage=pie, onLaterPages=pie)
    return buf.getvalue()


# --------------------------------------------------------------------------
# Verificación de stock — documento INTERNO
# --------------------------------------------------------------------------
def generar_pdf_verificacion(verificacion, solo_diferencias=False):
    """PDF de una verificación de stock: quién contó, dónde y cuándo; cada producto con lo que decía el
    sistema, lo contado y la diferencia (las diferencias primero); y qué decidió el administrador."""
    from .verificaciones import estado_verificacion_stock

    config = ConfiguracionSitio.get()
    st = _estilos()
    buf = BytesIO()
    numero = f"{verificacion.pk:05d}"
    doc = _documento(buf, f"Verificación de stock {numero}", config)

    items = list(verificacion.items.select_related("producto").prefetch_related("producto__imagenes"))
    items.sort(key=lambda i: (-abs(i.diferencia), i.producto.nombre.lower()))
    con_dif = [i for i in items if i.diferencia]
    n_ok = len(items) - len(con_dif)
    sobran = sum(i.diferencia for i in con_dif if i.diferencia > 0)
    faltan = -sum(i.diferencia for i in con_dif if i.diferencia < 0)
    _, estado_txt = estado_verificacion_stock(verificacion.resolucion, len(con_dif))
    fecha = timezone.localtime(verificacion.creado)

    el = [_cabecera(config, st, logo_alto_mm=26, logo_ancho_mm=40), Spacer(1, 4 * mm)]
    el += [Paragraph(f"VERIFICACIÓN DE STOCK N° {numero}", st["titulo"]), Spacer(1, 2 * mm)]
    datos = [f"Ubicación: <b>{_esc(verificacion.ubicacion.nombre)}</b>",
             f"Fecha: {fecha:%d/%m/%Y}  ·  Hora: {fecha:%H:%M}",
             f"Contó: <b>{_esc(verificacion.usuario.username) if verificacion.usuario else '—'}</b>",
             "Alcance: <b>" + ("Toda la ubicación" if verificacion.completa else "Solo algunos productos (revisión parcial)") + "</b>",
             f"Resultado: <b>{_esc(estado_txt.replace('✓', '').strip())}</b>"]
    if verificacion.nota:
        datos.append(f"Nota: {_esc(verificacion.nota)}")
    el += [Paragraph("<br/>".join(datos), st["normal"]), Spacer(1, 3 * mm)]

    resumen = Table([[Paragraph(f"<b>Productos contados:</b> {len(items)}", st["normal"]),
                      Paragraph(f"<b>Coinciden:</b> {n_ok}", st["normal"]),
                      Paragraph(f"<b>Con diferencia:</b> {len(con_dif)}", st["normal"]),
                      Paragraph(f"<b>Sobran / Faltan:</b> +{sobran} / -{faltan}", st["normal"])]],
                    colWidths=[45 * mm, 30 * mm, 40 * mm, 54 * mm])
    resumen.setStyle(TableStyle([("LINEABOVE", (0, 0), (-1, 0), 1, TEAL), ("LINEBELOW", (0, 0), (-1, 0), 0.4, CLAY),
                                 ("LEFTPADDING", (0, 0), (-1, -1), 0), ("TOPPADDING", (0, 0), (-1, -1), 3),
                                 ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]))
    el += [resumen, Spacer(1, 3 * mm)]

    if verificacion.resolucion:
        decision = ("el stock se <b>ajustó a lo contado</b>" if verificacion.resolucion == "ajustada"
                    else "se <b>dejó el stock como estaba</b>")
        cuando = timezone.localtime(verificacion.resuelta_en) if verificacion.resuelta_en else None
        el += [Paragraph(f"Revisada por <b>{_esc(verificacion.resuelta_por.username) if verificacion.resuelta_por else '—'}</b>"
                         + (f" el {cuando:%d/%m/%Y %H:%M}" if cuando else "") + f": {decision}.", st["normal"]), Spacer(1, 3 * mm)]
    elif con_dif:
        el += [Paragraph("<b>Pendiente de revisión:</b> un administrador debe decidir si se ajusta el stock.", st["normal"]),
               Spacer(1, 3 * mm)]

    mostrados = con_dif if solo_diferencias else items
    fotos, marcador = _fotos_de_filas([i.producto for i in mostrados])
    con_fotos = bool(fotos)
    c = 3 if con_fotos else 2             # columna del nombre (la foto va justo antes)
    con_obs = any(i.observacion for i in mostrados)    # la columna solo aparece si hay alguna observación
    filas = [["N°", "Cód."] + [""] * con_fotos + ["Producto", "Sistema", "Contado", "Diferencia"] + ["Observación"] * con_obs]
    rojas, verdes, resaltadas = [], [], []
    for n, i in enumerate(mostrados, start=1):
        d = i.diferencia
        fila = [str(n), i.producto.codigo or "—"]
        if con_fotos:
            fila.append(_imagen_fila(fotos, marcador, i.producto_id))
        fila += [Paragraph(_esc(i.producto.nombre), st["normal"]), str(i.esperado), str(i.contado),
                 (f"{d:+d}" + (" (sobra)" if d > 0 else " (falta)")) if d else "OK"]
        if con_obs:
            fila.append(Paragraph(_esc(i.observacion), st["chico"]) if i.observacion else "")
        filas.append(fila)
        if d:
            resaltadas.append(n)
            (verdes if d > 0 else rojas).append(n)
    if not mostrados:
        filas.append(["", ""] + [""] * con_fotos + [Paragraph("Ningún producto tuvo diferencia." if solo_diferencias else "Sin productos contados.", st["chico"]), "", "", ""] + [""] * con_obs)
    if con_obs:
        anchos = [9, 16] + [11] * con_fotos + [40 if con_fotos else 51, 16, 16, 24, 37]
    else:
        anchos = [9, 17] + [11] * con_fotos + [59 if con_fotos else 70, 21, 21, 31]
    tabla = _tabla_items(filas, [a * mm for a in anchos])
    col_dif = c + 3                       # columna «Diferencia»
    estilo = [("ALIGN", (0, 0), (1, -1), "CENTER"), ("ALIGN", (c, 0), (c, -1), "LEFT"), ("ALIGN", (c + 1, 0), (col_dif, -1), "CENTER"),
              ("FONTNAME", (col_dif - 1, 1), (col_dif, -1), "Helvetica-Bold")]
    if con_obs:
        estilo.append(("ALIGN", (col_dif + 1, 0), (col_dif + 1, -1), "LEFT"))
    if con_fotos:
        estilo += [("ALIGN", (2, 0), (2, -1), "CENTER"), ("TOPPADDING", (0, 1), (-1, -1), 1.5), ("BOTTOMPADDING", (0, 1), (-1, -1), 1.5)]
    for n in resaltadas:
        estilo.append(("BACKGROUND", (0, n), (-1, n), colors.HexColor("#FFF4E0")))
    for n in rojas:
        estilo.append(("TEXTCOLOR", (col_dif, n), (col_dif, n), colors.HexColor("#C0392B")))
    for n in verdes:
        estilo.append(("TEXTCOLOR", (col_dif, n), (col_dif, n), colors.HexColor("#2E8B3D")))
    tabla.setStyle(TableStyle(estilo))
    el += [tabla]
    if solo_diferencias and n_ok:
        el += [Spacer(1, 2 * mm), Paragraph(f"Además, {n_ok} producto{'s' if n_ok != 1 else ''} coincide{'n' if n_ok != 1 else ''} con el sistema (no se listan).", st["chico"])]

    firmas = Table([["", "", ""], [Paragraph("Contó", st["chico"]), "", Paragraph("Revisó (administrador)", st["chico"])]],
                   colWidths=[70 * mm, 29 * mm, 70 * mm], rowHeights=[14 * mm, 5 * mm])
    firmas.setStyle(TableStyle([("LINEBELOW", (0, 0), (0, 0), 0.6, SOFT), ("LINEBELOW", (2, 0), (2, 0), 0.6, SOFT),
                                ("LEFTPADDING", (0, 0), (-1, -1), 0), ("TOPPADDING", (0, 0), (-1, -1), 1)]))
    el += [Spacer(1, 8 * mm), KeepTogether([firmas, Spacer(1, 4 * mm),
           Paragraph("Documento interno de control de inventario.", st["chico"])])]

    pie = _dibujar_pie(config)
    doc.build(el, onFirstPage=pie, onLaterPages=pie)
    return buf.getvalue()
