"""Inventario, ventas y cotizaciones (uso interno, NUNCA se muestra al cliente).

Todo vive bajo /panel/ y requiere login. El catálogo público (app `catalogo`)
no importa nada de aquí, así que el stock jamás se filtra al sitio público.
"""
from decimal import Decimal

from django.conf import settings
from django.db import models
from django.utils import timezone

from catalogo.models import Categoria, Filamento, Producto

DINERO = dict(max_digits=10, decimal_places=2)


class Ubicacion(models.Model):
    """Lugar físico donde se guardan productos (hasta 3 en la práctica,
    pero no hay límite en el código)."""

    nombre = models.CharField(max_length=80, unique=True)
    orden = models.PositiveIntegerField(default=0)
    activa = models.BooleanField(default=True)
    direccion = models.CharField("Dirección pública", max_length=200, blank=True)
    mostrar_en_catalogo = models.BooleanField(
        "Mostrar en catálogo", default=False,
        help_text="El público verá cuántas unidades hay en este lugar.",
    )
    nombre_publico = models.CharField(
        "Nombre público", max_length=80, blank=True, help_text="Vacío = se usa el nombre normal.",
    )

    class Meta:
        verbose_name = "Ubicación"
        verbose_name_plural = "Ubicaciones"
        ordering = ["orden", "nombre"]

    def __str__(self):
        return self.nombre


class PerfilVendedor(models.Model):
    """Dónde vende cada usuario. El usuario ve y vende desde estas ubicaciones y,
    además, puede CONSULTAR (solo como referencia) el stock de las demás.

    Un usuario sin perfil o sin ubicaciones asignadas se trata como «todas son mías»
    (así los usuarios creados antes de este cambio siguen funcionando igual)."""

    usuario = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="perfil_vendedor")
    ubicaciones = models.ManyToManyField(Ubicacion, blank=True, related_name="vendedores")

    class Meta:
        verbose_name = "Ubicaciones del vendedor"
        verbose_name_plural = "Ubicaciones de los vendedores"

    def __str__(self):
        return f"{self.usuario} → {', '.join(u.nombre for u in self.ubicaciones.all()) or 'todas'}"


def ids_ubicaciones_propias(usuario, activas):
    """Ids (de la lista `activas`) que son «propias» del usuario.
    Admin, o usuario sin ubicaciones asignadas → todas."""
    todas = [u.pk for u in activas]
    if usuario is None or usuario.is_staff:
        return todas
    perfil = getattr(usuario, "perfil_vendedor", None)
    if perfil is None:
        return todas
    asignadas = {u.pk for u in perfil.ubicaciones.all()}
    propias = [pk for pk in todas if pk in asignadas]
    return propias or todas


class Stock(models.Model):
    """Cuántas unidades de un producto hay en una ubicación."""

    producto = models.ForeignKey(Producto, on_delete=models.CASCADE, related_name="stocks")
    ubicacion = models.ForeignKey(Ubicacion, on_delete=models.PROTECT, related_name="stocks")
    # Puede ser negativo: significa "se vendió sin stock registrado" (producto que
    # existía pero no estaba contado, o que se fabrica para entregar después).
    # Al agregar stock nuevo, se compensa solo.
    cantidad = models.IntegerField(default=0)

    class Meta:
        verbose_name = "Stock"
        verbose_name_plural = "Stock"
        unique_together = ("producto", "ubicacion")

    def __str__(self):
        return f"{self.producto} @ {self.ubicacion}: {self.cantidad}"


class StockColor(models.Model):
    """Cuántas de las unidades de un lugar son de cierto filamento y/o color."""

    producto = models.ForeignKey(Producto, on_delete=models.CASCADE, related_name="detalle_colores")
    ubicacion = models.ForeignKey(Ubicacion, on_delete=models.CASCADE, related_name="+")
    filamento = models.ForeignKey("catalogo.Filamento", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    color = models.CharField("Código de color", max_length=10, blank=True)
    cantidad = models.PositiveIntegerField()
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    actualizado = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "Stock por color"
        verbose_name_plural = "Stock por color"
        ordering = ["ubicacion", "color", "id"]


class LoteStock(models.Model):
    """Una carga de stock en lote (una sola vez que se toca «Guardar todo»).

    Agrupa todos los movimientos que produjo, para poder revisarla después: quién la hizo,
    cuándo, en qué modo (sumar / fijar), la nota y qué cantidad quedó en cada producto."""

    SUMAR = "sumar"
    FIJAR = "fijar"
    TRASLADO = "traslado"
    MODOS = [(SUMAR, "Sumar"), (FIJAR, "Fijar (conteo / corrección)"), (TRASLADO, "Traslado")]

    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="lotes_stock")
    modo = models.CharField(max_length=10, choices=MODOS, default=SUMAR)
    nota = models.CharField(max_length=200, blank=True)
    aplicados = models.PositiveIntegerField(default=0, help_text="Cantidades que cambiaron el stock")
    sin_cambio = models.PositiveIntegerField(default=0, help_text="Cantidades que ya eran iguales (modo fijar)")
    # Las entradas nuevas (mercadería que llega) las confirma el trabajador del lugar. No lo piden los conteos
    # (modo fijar), los ajustes por verificación ni las entradas antiguas recreadas.
    requiere_verificacion = models.BooleanField(default=True)
    # Una entrada hecha por equivocación se ANULA (como una venta): el stock vuelve a lo que era y la entrada
    # queda en el historial marcada como anulada. Nunca se borra.
    anulado = models.BooleanField(default=False)
    anulado_por = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    anulado_en = models.DateTimeField(null=True, blank=True)
    motivo_anulacion = models.CharField(max_length=250, blank=True)
    creado = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Lote de stock"
        verbose_name_plural = "Lotes de stock"
        ordering = ["-creado", "-id"]

    def __str__(self):
        return f"Lote #{self.pk} ({self.get_modo_display()})"


class VerificacionLote(models.Model):
    """«Revisé esta entrada y llegó bien», con una observación opcional.
    Una por (entrada, ubicación): cada trabajador confirma la parte de SU lugar."""

    lote = models.ForeignKey(LoteStock, on_delete=models.CASCADE, related_name="verificaciones")
    ubicacion = models.ForeignKey(Ubicacion, on_delete=models.PROTECT, related_name="verificaciones_entradas")
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    observacion = models.CharField(max_length=500, blank=True)
    creado = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Verificación de entrada"
        verbose_name_plural = "Verificaciones de entradas"
        constraints = [models.UniqueConstraint(fields=["lote", "ubicacion"], name="una_verificacion_por_lote_y_ubicacion")]
        ordering = ["creado"]

    def __str__(self):
        return f"Entrada #{self.lote_id} verificada en {self.ubicacion}"


class VerificacionStock(models.Model):
    """Conteo físico de una ubicación comparado con lo que dice el sistema.

    Registrarla NO cambia el stock: deja constancia de las diferencias. Un administrador decide después si
    se ajusta el stock a lo contado o si se deja como está."""

    SIN_REVISAR, AJUSTADA, SIN_AJUSTE = "", "ajustada", "sin_ajuste"
    RESOLUCIONES = [(SIN_REVISAR, "Sin revisar"), (AJUSTADA, "Ajustada"), (SIN_AJUSTE, "Revisada sin ajustar")]

    ubicacion = models.ForeignKey(Ubicacion, on_delete=models.PROTECT, related_name="verificaciones_stock")
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="verificaciones_stock")
    # «Completa» = se contó TODO lo que había en la ubicación; solo esas cuentan para el aviso semanal.
    completa = models.BooleanField(default=True)
    nota = models.CharField(max_length=300, blank=True)
    creado = models.DateTimeField(auto_now_add=True)
    resolucion = models.CharField(max_length=10, choices=RESOLUCIONES, blank=True, default=SIN_REVISAR)
    resuelta_por = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    resuelta_en = models.DateTimeField(null=True, blank=True)
    lote_ajuste = models.ForeignKey(LoteStock, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        verbose_name = "Verificación de stock"
        verbose_name_plural = "Verificaciones de stock"
        ordering = ["-creado", "-id"]

    def __str__(self):
        return f"Verificación #{self.pk} · {self.ubicacion}"


class VerificacionStockItem(models.Model):
    verificacion = models.ForeignKey(VerificacionStock, on_delete=models.CASCADE, related_name="items")
    producto = models.ForeignKey(Producto, on_delete=models.CASCADE, related_name="+")
    esperado = models.IntegerField(help_text="Lo que decía el sistema al momento de verificar")
    contado = models.IntegerField(help_text="Lo que se contó físicamente")
    observacion = models.CharField(
        max_length=300, blank=True, default="",
        help_text="Información del conteo de este producto (ej: «2 rotos», «caja dañada»)")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["verificacion", "producto"], name="un_item_por_producto_y_verificacion")]

    @property
    def diferencia(self):
        return self.contado - self.esperado


class MovimientoStock(models.Model):
    """Historial de cada cambio de stock (quién, cuándo, por qué).
    `cantidad` es con signo: positivo entra, negativo sale."""

    INICIAL = "inicial"
    INGRESO = "ingreso"
    VENTA = "venta"
    ANULACION = "anulacion"
    TRASLADO = "traslado"
    AJUSTE = "ajuste"
    ANULACION_LOTE = "anulacion_lote"
    TIPOS = [
        (INICIAL, "Cantidad inicial"),
        (INGRESO, "Ingreso"),
        (VENTA, "Venta"),
        (ANULACION, "Venta anulada"),
        (TRASLADO, "Traslado"),
        (AJUSTE, "Ajuste"),
        (ANULACION_LOTE, "Entrada anulada"),
    ]

    producto = models.ForeignKey(Producto, on_delete=models.CASCADE, related_name="movimientos")
    ubicacion = models.ForeignKey(Ubicacion, on_delete=models.PROTECT, related_name="movimientos")
    cantidad = models.IntegerField()
    tipo = models.CharField(max_length=16, choices=TIPOS)
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    nota = models.CharField(max_length=250, blank=True)
    detalle = models.JSONField("Filamento y color", default=list, blank=True,
                               help_text="[[filamento, color, unidades]] que salieron o entraron con este movimiento")
    venta = models.ForeignKey("Venta", null=True, blank=True, on_delete=models.SET_NULL, related_name="movimientos")
    lote = models.ForeignKey(LoteStock, null=True, blank=True, on_delete=models.SET_NULL, related_name="movimientos")
    # Los movimientos que DESHACEN una entrada anulada apuntan aquí (no a `lote`), así la entrada original
    # conserva intacto lo que movió y las tablas de la entrada no se mezclan con su reversa.
    anula_lote = models.ForeignKey(LoteStock, null=True, blank=True, on_delete=models.SET_NULL, related_name="movimientos_de_anulacion")
    # Lo que había y lo que quedó en esa ubicación (nulos en movimientos anteriores a este cambio).
    antes = models.IntegerField(null=True, blank=True)
    despues = models.IntegerField(null=True, blank=True)
    creado = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Movimiento de stock"
        verbose_name_plural = "Movimientos de stock"
        ordering = ["-creado", "-id"]

    def __str__(self):
        return f"{self.get_tipo_display()} {self.cantidad:+d} {self.producto} @ {self.ubicacion}"


class ReglaDescuento(models.Model):
    """Regla de descuento por cantidad / promoción, editable desde el admin.

    Ejemplos que ya existen: '5 o más productos = 5% del total' y
    '10 o más productos = 10% del total'.

    - alcance TODO: cuenta todas las unidades del pedido; el % se aplica al total.
    - alcance CATEGORIA / PRODUCTO: solo cuenta (y descuenta) esas unidades.
    - No acumulable (por defecto): entre las reglas no acumulables que
      correspondan se aplica SOLO la que más descuenta (así 5+ y 10+ no se suman).
    - Acumulable: se suma siempre que se cumpla (útil para promos puntuales).
    """

    TODO = "todo"
    CATEGORIA = "categoria"
    PRODUCTO = "producto"
    ALCANCES = [
        (TODO, "Todo el pedido"),
        (CATEGORIA, "Solo una categoría"),
        (PRODUCTO, "Solo un producto"),
    ]

    nombre = models.CharField(max_length=100, help_text="Ej: Descuento por 5 o más productos")
    minimo_unidades = models.PositiveIntegerField(help_text="Cantidad mínima de unidades para que aplique")
    porcentaje = models.DecimalField(max_digits=5, decimal_places=2, help_text="Ej: 5 = 5%")
    alcance = models.CharField(max_length=10, choices=ALCANCES, default=TODO)
    categoria = models.ForeignKey(Categoria, null=True, blank=True, on_delete=models.CASCADE)
    producto = models.ForeignKey(Producto, null=True, blank=True, on_delete=models.CASCADE)
    acumulable = models.BooleanField(
        default=False,
        help_text="Si NO está marcado, solo se aplica la mejor de las reglas no acumulables.",
    )
    vigente_desde = models.DateField(null=True, blank=True)
    vigente_hasta = models.DateField(null=True, blank=True)
    activa = models.BooleanField(default=True)

    class Meta:
        verbose_name = "Regla de descuento / promoción"
        verbose_name_plural = "Reglas de descuento / promociones"
        ordering = ["minimo_unidades", "nombre"]

    def __str__(self):
        return f"{self.nombre} ({self.porcentaje}%)"

    def vigente(self, hoy=None):
        hoy = hoy or timezone.localdate()
        if not self.activa:
            return False
        if self.vigente_desde and hoy < self.vigente_desde:
            return False
        if self.vigente_hasta and hoy > self.vigente_hasta:
            return False
        return True


class Venta(models.Model):
    vendedor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="ventas")
    cliente = models.CharField(max_length=120, blank=True)
    observaciones = models.TextField(blank=True)

    subtotal = models.DecimalField(**DINERO, default=Decimal("0"))
    descuento_reglas = models.DecimalField(**DINERO, default=Decimal("0"))
    detalle_reglas = models.TextField(blank=True, help_text="Reglas aplicadas en el momento de la venta")
    descuento_extra = models.DecimalField(**DINERO, default=Decimal("0"), help_text="Descuento manual, en Bs.")
    total = models.DecimalField(**DINERO, default=Decimal("0"))

    anulada = models.BooleanField(default=False)
    anulada_por = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    anulada_en = models.DateTimeField(null=True, blank=True)
    motivo_anulacion = models.CharField(max_length=250, blank=True)

    creado = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Venta"
        verbose_name_plural = "Ventas"
        ordering = ["-creado", "-id"]

    def __str__(self):
        return f"Venta #{self.pk} — Bs. {self.total}"

    @property
    def unidades(self):
        return sum(i.cantidad for i in self.items.all())

    @property
    def codigos_resumen(self):
        """Códigos de los productos, para verlos de un vistazo en las listas: 'J001 · J004 +2'.
        (usa los ítems ya precargados: sin consultas extra)"""
        codigos = [i.producto.codigo or i.producto.nombre for i in self.items.all()]
        texto = " · ".join(codigos[:4])
        return texto + (f" +{len(codigos) - 4}" if len(codigos) > 4 else "")

    @property
    def tiene_faltante(self):
        return any(i.faltante for i in self.items.all())

    @property
    def descuento_total(self):
        return self.descuento_reglas + self.descuento_extra


class VentaItem(models.Model):
    venta = models.ForeignKey(Venta, on_delete=models.CASCADE, related_name="items")
    producto = models.ForeignKey(Producto, on_delete=models.PROTECT, related_name="ventas_items")
    # Nulo = no se descontó de ningún lugar (venta sin control de stock).
    ubicacion = models.ForeignKey(Ubicacion, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    cantidad = models.PositiveIntegerField()
    faltante = models.PositiveIntegerField(
        default=0, help_text="Unidades que se vendieron aunque no había stock registrado suficiente")
    precio_lista = models.DecimalField(**DINERO, help_text="Precio del catálogo al momento de vender")
    filamento = models.ForeignKey("catalogo.Filamento", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    color = models.CharField("Código de color", max_length=10, blank=True)

    @property
    def variante(self):
        from .colores import NOMBRES

        partes = [self.filamento.nombre if self.filamento_id else "", NOMBRES.get(self.color, self.color)]
        return " · ".join(p for p in partes if p)

    precio_unitario = models.DecimalField(**DINERO, help_text="Precio realmente cobrado")
    descuento = models.DecimalField(
        **DINERO, default=Decimal("0"),
        help_text="Descuento (promociones + adicional) que le tocó a esta línea, en Bs. enteros. "
                  "La suma de todas las líneas es el descuento de la venta.")

    class Meta:
        verbose_name = "Ítem de venta"
        verbose_name_plural = "Ítems de venta"

    def __str__(self):
        return f"{self.cantidad} × {self.producto}"

    @property
    def subtotal(self):
        return self.cantidad * self.precio_unitario

    @property
    def neto(self):
        """Lo que realmente se cobró por esta línea (ya con su parte de los descuentos)."""
        return self.subtotal - self.descuento


class Cotizacion(models.Model):
    """Cotización guardada (no toca el stock). Se descarga en PDF para el cliente."""

    creador = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="cotizaciones")
    cliente = models.CharField(max_length=120, blank=True)
    observaciones = models.TextField(blank=True)
    validez_dias = models.PositiveIntegerField(default=7)

    subtotal = models.DecimalField(**DINERO, default=Decimal("0"))
    descuento_reglas = models.DecimalField(**DINERO, default=Decimal("0"))
    detalle_reglas = models.TextField(blank=True)
    descuento_extra = models.DecimalField(**DINERO, default=Decimal("0"))
    total = models.DecimalField(**DINERO, default=Decimal("0"))

    creado = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Cotización"
        verbose_name_plural = "Cotizaciones"
        ordering = ["-creado", "-id"]

    def __str__(self):
        return f"Cotización {self.numero}"

    @property
    def numero(self):
        return f"{self.pk:05d}" if self.pk else "—"

    @property
    def unidades(self):
        return (sum(i.cantidad for i in self.items.all())
                + sum(i.cantidad for i in self.items_personalizados.all()))

    @property
    def codigos_resumen(self):
        """Códigos de los productos, para verlos de un vistazo en las listas: 'J001 · J004 +2'.
        Las piezas a medida no tienen código: se muestra su nombre.
        (usa los ítems ya precargados: sin consultas extra)"""
        codigos = [i.producto.codigo or i.producto.nombre for i in self.items.all()]
        codigos += [i.nombre for i in self.items_personalizados.all()]
        texto = " · ".join(codigos[:4])
        return texto + (f" +{len(codigos) - 4}" if len(codigos) > 4 else "")

    @property
    def es_a_medida(self):
        """True si lleva piezas que no son del catálogo (usa los ítems ya precargados)."""
        return bool(self.items_personalizados.all())

    @property
    def descuento_total(self):
        return self.descuento_reglas + self.descuento_extra


class CotizacionItem(models.Model):
    cotizacion = models.ForeignKey(Cotizacion, on_delete=models.CASCADE, related_name="items")
    producto = models.ForeignKey(Producto, on_delete=models.PROTECT, related_name="+")
    cantidad = models.PositiveIntegerField()
    precio_unitario = models.DecimalField(**DINERO)
    filamento = models.ForeignKey("catalogo.Filamento", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    color = models.CharField("Código de color", max_length=10, blank=True)

    @property
    def variante(self):
        from .colores import NOMBRES

        partes = [self.filamento.nombre if self.filamento_id else "", NOMBRES.get(self.color, self.color)]
        return " · ".join(p for p in partes if p)


    @property
    def subtotal(self):
        return self.cantidad * self.precio_unitario


class CotizacionItemPersonalizado(models.Model):
    """Pieza cotizada que NO está en el catálogo (un pedido a medida, una idea, una opción
    que quizá nunca se venda). No es un Producto: no aparece en el sitio, no tiene stock ni
    código, y no se puede vender desde «Vender».

    Lo que ve el cliente en el PDF: nombre, descripción, medidas (opcional), fotos, cantidad y
    precio. Los datos de costeo (filamento, peso, horas, costo, sugerido) son INTERNOS: solo se
    guardan para que el admin recuerde cómo se llegó al precio; el PDF nunca los muestra."""

    cotizacion = models.ForeignKey(Cotizacion, on_delete=models.CASCADE, related_name="items_personalizados")
    orden = models.PositiveIntegerField(default=0)

    # --- Lo que ve el cliente ---
    nombre = models.CharField(max_length=150)
    descripcion = models.TextField()
    medidas = models.CharField(
        max_length=300, blank=True,
        help_text="Opcional. Ej: 'Alto 12 cm, base de 8 x 8 cm' o 'Anillos de 4 a 8 cm'")
    cantidad = models.PositiveIntegerField(default=1)
    precio_unitario = models.DecimalField(**DINERO, help_text="Precio final por unidad que decidió el admin")

    # --- Costeo interno (nunca va al PDF) ---
    # El filamento se guarda como NOMBRE y COSTO por kg del momento: si después cambia el precio
    # del rollo (o se borra el filamento), esta cotización conserva el cálculo con el que se hizo.
    filamento = models.ForeignKey(Filamento, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    filamento_nombre = models.CharField(max_length=80, blank=True)
    filamento_costo_kg = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    peso_gramos = models.DecimalField(max_digits=8, decimal_places=1, null=True, blank=True)
    horas_impresion = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    costo_estimado = models.DecimalField(**DINERO, null=True, blank=True)
    precio_sugerido = models.DecimalField(**DINERO, null=True, blank=True)

    class Meta:
        verbose_name = "Ítem a medida de cotización"
        verbose_name_plural = "Ítems a medida de cotización"
        ordering = ["orden", "id"]

    def __str__(self):
        return f"{self.cantidad} × {self.nombre}"

    @property
    def subtotal(self):
        return self.cantidad * self.precio_unitario

    @property
    def tiene_costeo(self):
        return self.costo_estimado is not None

    @property
    def tiempo_texto(self):
        """Tiempo de impresión legible: 6.5 -> '6 h 30 min'."""
        if self.horas_impresion is None:
            return ""
        minutos = int((self.horas_impresion * 60).quantize(Decimal("1"), rounding="ROUND_HALF_UP"))
        h, m = divmod(minutos, 60)
        return " ".join(filter(None, [f"{h} h" if h else "", f"{m} min" if m else ""])) or "0 min"

    @property
    def ganancia_unitaria(self):
        """Precio final menos el costo estimado (puede ser negativa: se cotizó bajo el costo)."""
        if self.costo_estimado is None:
            return None
        return self.precio_unitario - self.costo_estimado

    @property
    def bajo_costo(self):
        return self.costo_estimado is not None and self.precio_unitario < self.costo_estimado


class FotoItemPersonalizado(models.Model):
    """Foto de referencia de una pieza a medida (hasta MAX_FOTOS por pieza)."""

    MAX_FOTOS = 6

    item = models.ForeignKey(CotizacionItemPersonalizado, on_delete=models.CASCADE, related_name="fotos")
    imagen = models.ImageField(upload_to="cotizaciones/%Y/%m/")
    orden = models.PositiveIntegerField(default=0)

    class Meta:
        verbose_name = "Foto de pieza a medida"
        verbose_name_plural = "Fotos de piezas a medida"
        ordering = ["orden", "id"]

    def __str__(self):
        return f"Foto {self.orden + 1} de {self.item.nombre}"

    @property
    def miniatura(self):
        """Foto chica para las pantallas del panel (en Cloudinary se pide ya recortada)."""
        from catalogo.models import _url_cloudinary_transformada
        return _url_cloudinary_transformada(self.imagen.url, "w_300,h_300,c_fill,q_auto,f_auto")

    @property
    def grande(self):
        from catalogo.models import _url_cloudinary_transformada
        return _url_cloudinary_transformada(self.imagen.url, "w_900,q_auto,f_auto")
