"""Catálogo de colores y tipos de filamento PLA (página /colores/).

Es la versión web del PDF «Catálogo de colores MISAEL TOYS». Para agregar, quitar
o cambiar un color basta editar las listas de abajo (no hace falta tocar HTML ni
base de datos):

    (código, nombre, aclaración opcional, efecto, color)

* efecto: liso, mate, silk, metal, galaxy, glow, transparente, marmol o madera.
  Solo cambia el «acabado» visual de la muestra (brillo, partículas, resplandor).
* color: un hex (#RRGGBB) o, en los degradados, una tupla con 3 hex que va de
  arriba-izquierda hacia abajo-derecha. Los hex se tomaron del PDF y son
  aproximados: el filamento real puede verse un poco distinto.
* El código (ej. SLK-04) es el que dice el cliente al hacer su pedido.
"""

CODIGO_EJEMPLO = "SLK-04"

_PLA = [
    ("PLA-01", "Amarillo", "", "liso", "#F4D21F"),
    ("PLA-02", "Azul", "", "liso", "#1F4FC4"),
    ("PLA-03", "Beige", "", "liso", "#E3CFA8"),
    ("PLA-04", "Blanco", "", "liso", "#F5F5F2"),
    ("PLA-05", "Café", "", "liso", "#6B4226"),
    ("PLA-06", "Café claro", "", "liso", "#B98A5E"),
    ("PLA-07", "Celeste", "", "liso", "#5CC3E8"),
    ("PLA-08", "Gris", "", "liso", "#9A9DA1"),
    ("PLA-09", "Gris oscuro", "", "liso", "#55585C"),
    ("PLA-10", "Morado", "", "liso", "#7A4BB5"),
    ("PLA-11", "Naranja", "", "liso", "#F28A1C"),
    ("PLA-12", "Negro", "", "liso", "#1B1B1D"),
    ("PLA-13", "Rojo", "", "liso", "#D8232A"),
    ("PLA-14", "Rosa", "", "liso", "#F29BBE"),
    ("PLA-15", "Transparente", "", "transparente", None),
    ("PLA-16", "Verde claro", "", "liso", "#8FD14F"),
    ("PLA-17", "Verde oscuro", "", "liso", "#1E6B3A"),
]

_MAT = [
    ("MAT-01", "Amarillo", "", "mate", "#F2CF5B"),
    ("MAT-02", "Azul hielo", "", "mate", "#A9D6E8"),
    ("MAT-03", "Azul marino", "", "mate", "#25345E"),
    ("MAT-04", "Beige", "", "mate", "#D9C5A5"),
    ("MAT-05", "Blanco", "", "mate", "#F2F1EC"),
    ("MAT-06", "Gris", "", "mate", "#A5A7AA"),
    ("MAT-07", "Gris oscuro", "", "mate", "#5B5E62"),
    ("MAT-08", "Lavanda", "o lavanda púrpura", "mate", "#B9A4DC"),
    ("MAT-09", "Marrón", "", "mate", "#8A5C3C"),
    ("MAT-10", "Naranja", "", "mate", "#F08A3C"),
    ("MAT-11", "Negro", "", "mate", "#232325"),
    ("MAT-12", "Rojo", "", "mate", "#C8363B"),
    ("MAT-13", "Rosa", "", "mate", "#F0B3C8"),
    ("MAT-14", "Verde azulado", "", "mate", "#7FCDBB"),
    ("MAT-15", "Verde menta", "", "mate", "#B6E3C6"),
]

_SLK = [
    ("SLK-01", "Azul magenta", "", "silk", ("#6445BA", "#843FAE", "#9F39A3")),
    ("SLK-02", "Azul morado", "", "silk", ("#4752D0", "#564CCB", "#6348C7")),
    ("SLK-03", "Azul púrpura", "", "silk", ("#555FDB", "#6456D8", "#724ED5")),
    ("SLK-04", "Azul púrpura negro", "", "silk", ("#6F4FD5", "#843DC7", "#5F318D")),
    ("SLK-05", "Azul verde", "", "silk", ("#1E95B9", "#1F9CAB", "#1FA29F")),
    ("SLK-06", "Azul verde naranja", "", "silk", ("#23A0A1", "#2CAE84", "#71A164")),
    ("SLK-07", "Blanco", "", "silk", ("#F2F3F7", "#EBEDF2", "#E5E7EE")),
    ("SLK-08", "Bronce café", "", "silk", ("#996735", "#8B5C30", "#80532D")),
    ("SLK-09", "Celeste", "", "silk", ("#8BD3F1", "#9CD9F3", "#AADFF5")),
    ("SLK-10", "Cobre", "", "silk", ("#C87D4F", "#D1895B", "#D99365")),
    ("SLK-11", "Cobre rojo", "", "silk", ("#BC5435", "#BE4832", "#C03E30")),
    ("SLK-12", "Cobre rosa", "", "silk", ("#D27F73", "#D78282", "#DC858E")),
    ("SLK-13", "Dorado", "", "silk", ("#E8C255", "#EDCB65", "#F1D272")),
    ("SLK-14", "Melocotón", "", "silk", ("#F6B299", "#F7BAA2", "#F7C1AA")),
    ("SLK-15", "Menta", "", "silk", ("#86DFC4", "#94E4CB", "#A0E8D1")),
    ("SLK-16", "Negro fucsia", "", "silk", ("#5A1E3E", "#7F2051", "#9E2161")),
    ("SLK-17", "Negro púrpura", "", "silk", ("#3B2753", "#4D2E73", "#5D348E")),
    ("SLK-18", "Púrpura intenso", "", "silk", ("#7039B2", "#7D43BE", "#874AC8")),
    ("SLK-19", "Púrpura azulado", "", "silk", ("#5A4AC8", "#5150CD", "#4955D1")),
    ("SLK-20", "Púrpura amarillo", "", "silk", ("#A26A8A", "#B9846B", "#CC9950")),
    ("SLK-21", "Rojo", "", "silk", ("#DC383F", "#E3474C", "#E95357")),
    ("SLK-22", "Rojo fuerte", "o rojo oscuro", "silk", ("#91131D", "#9D1721", "#A61A24")),
    ("SLK-23", "Rojo negro", "", "silk", ("#943858", "#742D49", "#5A243C")),
    ("SLK-24", "Rosa coral", "", "silk", ("#F38289", "#F58C92", "#F6959A")),
    ("SLK-25", "Rosa durazno", "", "silk", ("#F49EA0", "#F5A6A0", "#F6AEA0")),
    ("SLK-26", "Silver", "", "silk", ("#B7BBC1", "#C5C9CF", "#D2D5DA")),
    ("SLK-27", "Verde azul", "", "silk", ("#23918C", "#258CA0", "#2787B1")),
    ("SLK-28", "Verde jade", "", "silk", ("#39AC8A", "#49B795", "#57C09E")),
    ("SLK-29", "Verde menta", "", "silk", ("#75D4B1", "#87DABB", "#95E0C3")),
    ("SLK-30", "Verde negro", "", "silk", ("#1D5A3B", "#1C4732", "#1C382B")),
    ("SLK-31", "Verde rojo", "", "silk", ("#617341", "#7F5D3C", "#974A37")),
]

_ESP = [
    ("ESP-01", "Mármol", "", "marmol", "#F1F1F0"),
    ("ESP-02", "Madera", "", "madera", "#C79B6B"),
    ("ESP-03", "Bronce", "", "silk", ("#B6824B", "#C18C54", "#C9955C")),
]

_MET = [
    ("MET-01", "Oro", "", "metal", ("#CBA955", "#D6B765", "#DFC272")),
    ("MET-02", "Bronce", "", "metal", ("#915F39", "#9F6C43", "#AB774B")),
    ("MET-03", "Azul", "", "metal", ("#537CA8", "#658EB8", "#749CC5")),
    ("MET-04", "Verde", "", "metal", ("#468A6F", "#579A7E", "#65A78B")),
]

_GAL = [
    ("GAL-01", "Púrpura", "", "galaxy", ("#573099", "#764FB2", "#7342B7")),
    ("GAL-02", "Negro", "", "galaxy", ("#21212F", "#28283A", "#2E2E43")),
    ("GAL-03", "Azul", "", "galaxy", ("#264A9C", "#3159B0", "#3A67C1")),
]

_GLW = [
    ("GLW-01", "Rosa", "", "glow", "#F9B8C8"),
    ("GLW-02", "Naranja", "", "glow", "#F9B866"),
    ("GLW-03", "Verde", "", "glow", "#B4EC66"),
    ("GLW-04", "Amarillo", "", "glow", "#F8EC6A"),
    ("GLW-05", "Azul", "", "glow", "#7AD6E6"),
]


def _fondo(efecto, color):
    """CSS del fondo de la muestra."""
    if isinstance(color, (tuple, list)):
        a, b, c = color
        return f"linear-gradient(135deg, {a} 25%, {b} 50%, {c} 75%)"
    return color or "#FFFFFF"


def _colores(lista):
    return [
        {"codigo": cod, "nombre": nom, "aclaracion": alias, "efecto": efecto, "fondo": _fondo(efecto, color)}
        for cod, nom, alias, efecto, color in lista
    ]


def _tipo(slug, nombre, en_stock, acento, lema, descripcion, acabado, ideal, disponibilidad, lista):
    colores = _colores(lista)
    return {
        "slug": slug,
        "nombre": nombre,
        "en_stock": en_stock,
        "estado": "En stock" if en_stock else "A pedido",
        "acento": acento,
        "lema": lema,
        "descripcion": descripcion,
        "acabado": acabado,
        "ideal": ideal,
        "disponibilidad": disponibilidad,
        "colores": colores,
        "cantidad": len(colores),
        "rango": f"{colores[0]['codigo']} a {colores[-1]['codigo']}",
        "muestra": colores[0],
    }


TIPOS = [
    _tipo("pla", "PLA", True, "#1F6FD0",
          "El material de siempre",
          "El PLA es un bioplástico de origen vegetal y el material estándar con el que imprimimos todos nuestros juguetes. Reproduce muy bien los detalles y da colores firmes y uniformes. Es la opción más práctica: ya lo tenemos en stock.",
          "Liso y uniforme, con colores sólidos",
          "Juguetes de uso diario, figuras articuladas y piezas de colores lisos",
          "En stock: es el que usamos normalmente", _PLA),
    _tipo("matte", "PLA Matte", False, "#8E6FC0",
          "Sin brillo, de aspecto suave",
          "Un PLA con acabado mate: no refleja la luz, así que el juguete se ve suave y uniforme y las líneas de impresión casi no se notan. Sus colores pastel y profundos le dan un aspecto sobrio y elegante.",
          "Mate, sin reflejos ni brillo",
          "Juguetes de aspecto sobrio, tonos pastel y fotos sin reflejos",
          "A pedido: se imprime cuando lo pides", _MAT),
    _tipo("silk", "PLA Silk", False, "#D6247F",
          "Brillo de seda, colores que cambian",
          "Acabado satinado con brillo nacarado, parecido a la seda. Los tonos cambian según la luz y muchos combinan dos o tres colores en una sola pieza. Es el más llamativo del catálogo.",
          "Satinado y brillante, con degradados de color",
          "Piezas de colección, regalos y decoración",
          "A pedido: se imprime cuando lo pides", _SLK),
    _tipo("especial", "PLA Especial", False, "#B98B5A",
          "Parece mármol, madera o bronce",
          "Filamentos que imitan materiales reales: mármol blanco con vetas, madera y bronce. Cada pieza queda con un aspecto natural y ligeramente distinto de las demás.",
          "Aspecto de piedra, madera o metal",
          "Juguetes y piezas de estilo natural o artesanal",
          "A pedido: se imprime cuando lo pides", _ESP),
    _tipo("metalico", "PLA Metálico", False, "#B8923A",
          "Brillo metálico intenso",
          "Lleva partículas que reflejan la luz y le dan aspecto de metal pulido; el brillo cambia al mover la pieza. Colores intensos en oro, bronce, azul y verde.",
          "Metálico, con partículas brillantes",
          "Piezas llamativas y regalos",
          "A pedido: se imprime cuando lo pides", _MET),
    _tipo("galaxy", "PLA Galaxy", False, "#5B2A9E",
          "Un cielo estrellado en cada pieza",
          "Base de color profundo con partículas brillantes que parecen estrellas. Con luz directa los destellos resaltan, y cada pieza queda distinta.",
          "Oscuro, con destellos tipo glitter",
          "Juguetes y figuras que llaman la atención",
          "A pedido: se imprime cuando lo pides", _GAL),
    _tipo("glow", "PLA Glow", False, "#7ACB3A",
          "Brilla en la oscuridad",
          "Absorbe la luz y luego brilla en la oscuridad. De día se ve en tonos pastel; de noche emite un resplandor suave que se apaga poco a poco y se recarga al exponerlo otra vez a la luz.",
          "Pastel de día, resplandor de noche",
          "Juguetes para sorprender y piezas de la noche",
          "A pedido: se imprime cuando lo pides", _GLW),
]


def total_colores():
    return sum(t["cantidad"] for t in TIPOS)



# Muestras que aparecen como puntitos en el aviso de la portada.
_CODIGOS_PORTADA = ["PLA-01", "PLA-11", "PLA-13", "PLA-14", "PLA-10", "SLK-01", "PLA-02", "PLA-07", "PLA-16"]


def muestras_portada():
    por_codigo = {c["codigo"]: c for t in TIPOS for c in t["colores"]}
    return [por_codigo[cod] for cod in _CODIGOS_PORTADA if cod in por_codigo]
