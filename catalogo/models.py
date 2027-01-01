import re

from decimal import Decimal
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import IntegrityError, models, transaction
from django.utils.text import slugify
from django.urls import reverse


def _url_cloudinary_transformada(url, transformacion):
    """Si la URL es de Cloudinary, le inserta una transformación (redimensionar
    + calidad/formato automáticos) para no bajar la foto a resolución completa
    donde no hace falta (ej. una miniatura de 220px no necesita una foto de
    4000px de ancho). Si no es Cloudinary (ej. desarrollo local sin
    credenciales configuradas), devuelve la URL tal cual: sin ese servicio no
    hay forma de redimensionar sobre la marcha."""
    if not url or "res.cloudinary.com" not in url or "/upload/" not in url:
        return url
    return url.replace("/upload/", f"/upload/{transformacion}/", 1)


class Categoria(models.Model):
    """Categorías de productos (ej. Sensorial táctil, Motricidad fina...).
    El administrador crea las que necesite desde el admin."""

    # Paleta de colores vibrantes que se reparte automáticamente entre las
    # categorías (por su id), para que cada una tenga un color propio en todo
    # el sitio (tarjetas, filtros) sin que el administrador tenga que elegir
    # un color a mano cada vez que crea una categoría nueva. El teal y el
    # marigold quedan fuera a propósito: esos dos colores ya tienen un
    # significado fijo en el sitio (teal = respaldo terapéutico, marigold =
    # destacado), así que no se reutilizan aquí para no generar confusión.
    _PALETA_COLORES = [
        "#FF6F59",  # coral
        "#2F9BE0",  # celeste
        "#8B5CF6",  # violeta
        "#F0609B",  # rosa
        "#5FBF57",  # verde lima
        "#1FB6C9",  # cian
    ]

    nombre = models.CharField(max_length=100, unique=True)
    slug = models.SlugField(max_length=120, unique=True, blank=True)
    descripcion = models.TextField(blank=True)
    orden = models.PositiveIntegerField(default=0, help_text="Menor número = aparece primero")
    activa = models.BooleanField(default=True)

    class Meta:
        verbose_name = "Categoría"
        verbose_name_plural = "Categorías"
        ordering = ["orden", "nombre"]

    def __str__(self):
        return self.nombre

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.nombre)
        super().save(*args, **kwargs)

    @property
    def color_fondo(self):
        """Color de acento de esta categoría (para el badge en las tarjetas
        y el puntito en los filtros). Se calcula solo, sin guardar nada en
        la base de datos: dos categorías con id consecutivo casi siempre
        caen en colores distintos de la paleta."""
        if not self.pk:
            return self._PALETA_COLORES[0]
        return self._PALETA_COLORES[self.pk % len(self._PALETA_COLORES)]


class Atributo(models.Model):
    """Un tipo de filtro que el admin puede crear libremente:
    'Material', 'Edad recomendada', 'Color', 'Uso terapéutico', etc."""

    nombre = models.CharField(max_length=100, unique=True)
    orden = models.PositiveIntegerField(default=0, help_text="Orden en que aparece el filtro en la página")
    mostrar_como_filtro = models.BooleanField(
        default=True,
        help_text="Si está marcado, este atributo aparece como filtro en el catálogo público",
    )

    class Meta:
        verbose_name = "Atributo (filtro)"
        verbose_name_plural = "Atributos (filtros)"
        ordering = ["orden", "nombre"]

    def __str__(self):
        return self.nombre


class ValorAtributo(models.Model):
    """Un valor posible de un atributo, ej. Atributo='Material', valor='PLA'."""

    atributo = models.ForeignKey(Atributo, on_delete=models.CASCADE, related_name="valores")
    valor = models.CharField(max_length=100)
    color_hex = models.CharField(
        max_length=20, blank=True,
        help_text="Solo para valores de color. Código hex (ej: #3B82F6) para mostrar un redondito "
                   "de ese color en los filtros, en vez del nombre en texto. Para un color variado, "
                   "escribe la palabra 'multicolor' (se dibuja un redondito estilo arcoíris). "
                   "Si no sabes el código exacto, déjalo vacío: se mostrará el nombre en texto, "
                   "que es más honesto que un color inventado."
    )

    class Meta:
        verbose_name = "Valor de atributo"
        verbose_name_plural = "Valores de atributo"
        unique_together = ("atributo", "valor")
        ordering = ["atributo__orden", "valor"]

    def __str__(self):
        return f"{self.atributo.nombre}: {self.valor}"

    @property
    def es_multicolor(self):
        return self.color_hex.strip().lower() == "multicolor"


class Filamento(models.Model):
    """Tipo de filamento usado para imprimir, con su costo por kilo.
    Al actualizar el precio aquí, se actualiza el cálculo de todos los
    productos que usan este filamento — no hay que tocarlos uno por uno."""

    nombre = models.CharField(max_length=80, unique=True, help_text="Ej: PLA blanco, PETG azul")
    costo_por_kg = models.DecimalField(max_digits=10, decimal_places=2, help_text="Costo del rollo/kg en Bs.")
    activo = models.BooleanField(default=True)

    class Meta:
        verbose_name = "Filamento"
        verbose_name_plural = "Filamentos"
        ordering = ["nombre"]

    def __str__(self):
        return f"{self.nombre} (Bs. {self.costo_por_kg}/kg)"


class Producto(models.Model):
    nombre = models.CharField(max_length=150)
    codigo = models.CharField(
        "Código interno", max_length=20, unique=True, null=True, blank=True,
        help_text="Número de ítem para control interno (NO se muestra al público). Si lo dejas vacío "
                   "se genera solo: J001, J002, J003… También puedes escribir el que quieras "
                   "(ej. J025 o KIT-01); no se puede repetir.",
    )
    slug = models.SlugField(max_length=170, unique=True, blank=True)
    categoria = models.ForeignKey(
        Categoria, on_delete=models.SET_NULL, null=True, blank=True, related_name="productos"
    )
    descripcion_corta = models.CharField(
        max_length=200, blank=True, help_text="Aparece en la tarjeta del catálogo"
    )
    descripcion = models.TextField(blank=True, help_text="Descripción completa, en la ficha del producto")
    precio = models.DecimalField(
        max_digits=10, decimal_places=2,
        help_text="Precio real de venta en Bs. (el que ve el cliente). Tú decides el número final; "
                   "usa el 'precio sugerido' de abajo solo como referencia."
    )

    atributos = models.ManyToManyField(
        ValorAtributo, blank=True, related_name="productos",
        help_text="Ej: Material=PLA, Color=Azul, Edad recomendada=3-5 años"
    )

    disponible = models.BooleanField(default=True, help_text="Se muestra en el catálogo público")
    destacado = models.BooleanField(default=False, help_text="Se resalta primero en el catálogo")
    recomendado_por_terapeutas = models.BooleanField(
        default=False,
        verbose_name="Recomendado por terapeutas",
        help_text="Muestra el sello 'Recomendado por terapeutas' en la tarjeta y en la ficha del "
                   "producto. Actívalo solo en productos que tu equipo de terapeutas realmente evaluó: "
                   "el sello pierde valor si aparece en todo.",
    )
    orden = models.PositiveIntegerField(default=0)

    # --- Medidas (se muestran al público en la ficha del producto) ---
    largo_cm = models.DecimalField(
        max_digits=6, decimal_places=1, null=True, blank=True,
        verbose_name="Largo (cm)", help_text="Lado más largo de la pieza ya armada, en centímetros",
    )
    ancho_cm = models.DecimalField(
        max_digits=6, decimal_places=1, null=True, blank=True,
        verbose_name="Ancho (cm)",
    )
    alto_cm = models.DecimalField(
        max_digits=6, decimal_places=1, null=True, blank=True,
        verbose_name="Alto (cm)",
    )
    medidas_nota = models.CharField(
        max_length=200, blank=True,
        help_text="Para sets o piezas variadas. Ej: 'Anillos de 4 a 8 cm de diámetro' o 'Set de 6 piezas'",
    )
    referencia_tamano = models.CharField(
        max_length=120, blank=True,
        help_text="Comparación cotidiana para que el cliente se imagine el tamaño. "
                   "Ej: 'Cabe en la palma de una mano adulta' o 'Similar a una pelota de tenis'",
    )

    # --- Datos para calcular un precio sugerido (uso interno, no se muestran al público) ---
    filamento = models.ForeignKey(
        Filamento, on_delete=models.SET_NULL, null=True, blank=True, related_name="productos",
        help_text="Filamento usado, para calcular el costo de material"
    )
    peso_gramos = models.DecimalField(
        max_digits=8, decimal_places=1, null=True, blank=True,
        help_text="Peso de la pieza impresa, en gramos"
    )
    horas_impresion = models.DecimalField(
        max_digits=6, decimal_places=2, null=True, blank=True,
        help_text="Horas que tarda en imprimirse esta pieza"
    )

    creado = models.DateTimeField(auto_now_add=True)
    actualizado = models.DateTimeField(auto_now=True)

    # Contador de "me gusta" (se actualiza solo al dar/quitar like, ver LikeProducto)
    total_likes = models.PositiveIntegerField(default=0)

    class Meta:
        verbose_name = "Producto"
        verbose_name_plural = "Productos"
        ordering = ["-destacado", "orden", "-creado"]

    def __str__(self):
        # Con el código por delante, en todos los selectores y listas del admin: "J012 · Nombre"
        return f"{self.codigo} · {self.nombre}" if self.codigo else self.nombre

    # --- Código interno (J001, J002…) ---
    PREFIJO_CODIGO = "J"

    @classmethod
    def siguiente_codigo(cls, excluir_pk=None):
        """El siguiente código libre: J001, J002… (3 dígitos; pasa a J1000 sin problema).
        Solo cuenta los códigos con la forma J + número: uno manual como KIT-01 no interfiere.
        `excluir_pk`: el producto que se está editando no cuenta su propio código anterior
        (así, si borras el código del último producto, vuelve a recibir el mismo y no se pierde un número)."""
        usados = cls.objects.filter(codigo__regex=rf"^{cls.PREFIJO_CODIGO}[0-9]+$").values_list("codigo", flat=True)
        if excluir_pk:
            usados = usados.exclude(pk=excluir_pk)
        n = max((int(c[len(cls.PREFIJO_CODIGO):]) for c in usados), default=0) + 1
        return f"{cls.PREFIJO_CODIGO}{n:03d}"

    @staticmethod
    def _normalizar_codigo(codigo):
        """Sin espacios y en mayúsculas ('j001 ' -> 'J001'); vacío = None."""
        return (codigo or "").strip().upper() or None

    def clean(self):
        super().clean()
        # Se normaliza antes de validar que no esté repetido (así 'j001' tampoco duplica 'J001')
        self.codigo = self._normalizar_codigo(self.codigo)

    def save(self, *args, **kwargs):
        if not self.slug:
            base_slug = slugify(self.nombre)
            slug = base_slug
            i = 1
            while Producto.objects.filter(slug=slug).exclude(pk=self.pk).exists():
                i += 1
                slug = f"{base_slug}-{i}"
            self.slug = slug

        campos = kwargs.get("update_fields")
        toca_codigo = campos is None or "codigo" in campos
        generado = False
        if toca_codigo:
            self.codigo = self._normalizar_codigo(self.codigo)
            if not self.codigo:
                self.codigo = self.siguiente_codigo(excluir_pk=self.pk)
                generado = True

        # Si dos productos se crean a la vez y chocan en el código generado, se reintenta con el siguiente.
        for intento in range(5):
            try:
                with transaction.atomic():
                    super().save(*args, **kwargs)
                return
            except IntegrityError:
                if not generado or intento == 4:
                    raise
                self.codigo = self.siguiente_codigo(excluir_pk=self.pk)

    def get_absolute_url(self):
        return reverse("catalogo:producto_detalle", kwargs={"slug": self.slug})

    @property
    def imagen_principal(self):
        primera = self.imagenes.first()
        return primera.imagen.url if primera else None

    @property
    def imagen_principal_miniatura(self):
        """Versión chica y optimizada de la primera foto, para las tarjetas
        del catálogo (ver ImagenProducto.miniatura). Ahí es donde más pesa
        la velocidad, porque se cargan varias tarjetas a la vez."""
        primera = self.imagenes.first()
        return primera.miniatura if primera else None

    @staticmethod
    def _fmt_cm(valor):
        # 8.0 -> "8", 8.5 -> "8.5"
        return f"{valor:.1f}".rstrip("0").rstrip(".")

    @property
    def tiene_medidas(self):
        return any([self.largo_cm, self.ancho_cm, self.alto_cm, self.medidas_nota, self.referencia_tamano])

    @property
    def medidas_resumen(self):
        """Texto corto para la tarjeta del catálogo, ej. '8 × 8 × 8 cm'.
        Solo usa las medidas numéricas; si no hay ninguna, devuelve ''."""
        partes = [self._fmt_cm(v) for v in (self.largo_cm, self.ancho_cm, self.alto_cm) if v]
        return f"{' × '.join(partes)} cm" if partes else ""

    def calcular_costo_y_precio_sugerido(self):
        """Calcula el costo estimado y un precio de venta sugerido, a partir de:
        - costo del material (peso x precio del filamento)
        - costo de máquina (horas de impresión x costo por hora de la impresora)
        - un % extra por fallas de impresión
        - el margen de ganancia configurado

        Devuelve (costo_estimado, precio_sugerido) o (None, None) si faltan datos
        (peso, horas o filamento) para poder calcularlo.

        La fórmula vive en ConfiguracionSitio.desglose_costo (la comparte con las
        cotizaciones a medida, para que ambas den siempre el mismo resultado).
        """
        if not self.peso_gramos or not self.horas_impresion or not self.filamento:
            return None, None

        d = ConfiguracionSitio.get().desglose_costo(
            self.peso_gramos, self.horas_impresion, self.filamento.costo_por_kg
        )
        return d["costo"], d["precio_sugerido"]


class ProductoFilamento(models.Model):
    """Otro filamento en el que también se ofrece un mismo juguete."""

    producto = models.ForeignKey(Producto, on_delete=models.CASCADE, related_name="otros_filamentos")
    filamento = models.ForeignKey(Filamento, on_delete=models.CASCADE, related_name="+")
    precio_manual = models.DecimalField(
        "Precio manual (Bs.)", max_digits=10, decimal_places=2, null=True, blank=True,
        validators=[MinValueValidator(Decimal("0.01"))],
        help_text="Vacío = se calcula solo",
    )
    ofrecer = models.BooleanField("Mostrar al público", default=True)

    class Meta:
        verbose_name = "Otro filamento"
        verbose_name_plural = "Otros filamentos de este juguete"
        ordering = ["filamento__nombre"]
        constraints = [models.UniqueConstraint(fields=["producto", "filamento"], name="filamento_unico_por_producto")]

    def __str__(self):
        return self.filamento.nombre

    def clean(self):
        super().clean()
        if self.filamento_id and self.producto_id and self.filamento_id == self.producto.filamento_id:
            raise ValidationError({"filamento": "Ese ya es el filamento principal del juguete."})

    def precio_final(self, config=None):
        """El precio manual; si no hay, precio principal + diferencia de sugeridos. None si faltan datos."""
        if self.precio_manual is not None:
            return self.precio_manual
        p = self.producto
        if not (p.precio and p.peso_gramos and p.filamento):
            return None
        config = config or ConfiguracionSitio.get()
        if config.tasa_fallas_pct >= 100 or config.margen_ganancia_pct >= 100:
            return None
        horas = p.horas_impresion or 0  # la máquina cuesta igual: se cancela en la diferencia
        nuevo = config.desglose_costo(p.peso_gramos, horas, self.filamento.costo_por_kg)["precio_sugerido"]
        base = config.desglose_costo(p.peso_gramos, horas, p.filamento.costo_por_kg)["precio_sugerido"]
        final = p.precio + nuevo - base
        return final if final > 0 else None


class LikeProducto(models.Model):
    """Registro de un 'me gusta' anónimo, identificado por una cookie del navegador
    (no requiere cuentas de cliente). Sirve para no contar el mismo voto dos veces
    y para poder des-marcar el 'me gusta' si lo tocan de nuevo."""

    producto = models.ForeignKey(Producto, on_delete=models.CASCADE, related_name="likes")
    visitante_id = models.CharField(max_length=64, db_index=True)
    creado = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Me gusta"
        verbose_name_plural = "Me gusta"
        unique_together = ("producto", "visitante_id")

    def __str__(self):
        return f"Like de {self.visitante_id[:8]}... a {self.producto.nombre}"


class ImagenProducto(models.Model):
    producto = models.ForeignKey(Producto, on_delete=models.CASCADE, related_name="imagenes")
    imagen = models.ImageField(upload_to="productos/%Y/%m/")
    orden = models.PositiveIntegerField(default=0)
    alt_text = models.CharField(max_length=150, blank=True)

    class Meta:
        verbose_name = "Imagen de producto"
        verbose_name_plural = "Imágenes de producto"
        ordering = ["orden", "id"]

    def __str__(self):
        return f"Imagen de {self.producto.nombre} ({self.orden})"

    @property
    def miniatura(self):
        """Para las tarjetas del catálogo (se ven a ~220-280px; se pide al
        doble para que se vea nítida en pantallas retina)."""
        return _url_cloudinary_transformada(self.imagen.url, "w_500,h_500,c_fill,q_auto,f_auto")

    @property
    def miniatura_chica(self):
        """Para las miniaturas de la galería en la ficha de producto (se ven
        a 60px)."""
        return _url_cloudinary_transformada(self.imagen.url, "w_150,h_150,c_fill,q_auto,f_auto")

    @property
    def grande(self):
        """Para la foto principal de la ficha de producto: limita el ancho
        máximo (evita bajar fotos de varios MB cuando en pantalla se ven a
        unos 500-600px) sin recortar el encuadre."""
        return _url_cloudinary_transformada(self.imagen.url, "w_900,q_auto,f_auto")


class ConfiguracionSitio(models.Model):
    """Configuración general del sitio (singleton: solo debe existir 1 registro)."""

    nombre_tienda = models.CharField(max_length=100, default="Misael Toys")
    whatsapp_numero = models.CharField(
        max_length=20, blank=True, verbose_name="WhatsApp 1 (solo para los botones)",
        help_text="Solo se usa en los botones que abren WhatsApp. Con código de país. Ej: 59171234567"
    )
    whatsapp_etiqueta = models.CharField(
        max_length=40, blank=True, verbose_name="Nombre del WhatsApp 1 (opcional)",
        help_text="Aparece en la burbuja de WhatsApp. Ej: Ventas, Consultas, Rosa"
    )
    whatsapp_numero_2 = models.CharField(
        max_length=20, blank=True, verbose_name="WhatsApp 2 (opcional, solo para los botones)",
        help_text="Segundo número para los botones de WhatsApp. Mismo formato: 59171234567"
    )
    whatsapp_etiqueta_2 = models.CharField(
        max_length=40, blank=True, verbose_name="Nombre del WhatsApp 2 (opcional)",
        help_text="Ej: Ventas, Consultas, Rosa"
    )
    mensaje_whatsapp_base = models.CharField(
        max_length=250,
        default="Hola, quiero consultar sobre el producto: {producto}",
        help_text="Usa {producto} donde quieras que aparezca el nombre del producto",
    )
    telefono = models.CharField(max_length=30, blank=True, verbose_name="Teléfono de contacto 1",
        help_text="Es el número que se muestra en el sitio, las cotizaciones y los recibos")
    telefono_2 = models.CharField(max_length=30, blank=True, verbose_name="Teléfono de contacto 2 (opcional)",
        help_text="Segundo número que se muestra junto al primero")
    email_contacto = models.EmailField(blank=True)
    texto_bienvenida = models.CharField(
        max_length=250, blank=True,
        default="Jugar · Explorar · Aprender — juguetes sensoriales impresos en 3D",
    )
    horario_atencion = models.CharField(max_length=150, blank=True)

    # --- Contacto: hasta 2 teléfonos y 2 WhatsApp ---
    @property
    def whatsapps(self):
        """Lista de WhatsApp configurados: [{numero, visible, etiqueta, titulo}].
        `numero` queda solo con dígitos (lo que necesita wa.me), aunque se haya
        escrito con '+' o espacios."""
        lista = []
        for numero, etiqueta in ((self.whatsapp_numero, self.whatsapp_etiqueta),
                                 (self.whatsapp_numero_2, self.whatsapp_etiqueta_2)):
            digitos = re.sub(r"\D", "", numero or "")
            if digitos:
                etiqueta = (etiqueta or "").strip()
                lista.append({"numero": digitos, "visible": f"+{digitos}",
                              "etiqueta": etiqueta, "titulo": etiqueta or f"+{digitos}"})
        return lista

    @property
    def contactos(self):
        """Números para MOSTRAR (encabezado del sitio, cotizaciones, recibos): los
        teléfonos de contacto. Solo si no hay ninguno se usan los de WhatsApp, para
        que nunca falte un número visible. Los WhatsApp, en cambio, se usan solo en
        los botones que abren WhatsApp."""
        return self.telefonos or [w["visible"] for w in self.whatsapps]

    @property
    def telefonos(self):
        """Teléfonos de contacto no vacíos (hasta 2), tal como se escribieron."""
        return [t.strip() for t in (self.telefono, self.telefono_2) if t and t.strip()]

    # --- Envíos ---
    envios_nacionales = models.BooleanField(
        default=True, verbose_name="Mostrar 'Envíos a nivel nacional'",
        help_text="Si está marcado, se muestra el aviso de envíos en la portada, en cada producto y en el pie de página.",
    )
    texto_envios = models.CharField(
        max_length=120, default="Envíos a todo el país", verbose_name="Mensaje corto de envíos",
        help_text="Es el texto principal del aviso. Ej: 'Envíos a todo el país'",
    )
    detalle_envios = models.CharField(
        max_length=250, blank=True, verbose_name="Detalle de envíos (opcional)",
        help_text="Una línea extra con condiciones reales, ej: 'Coordinamos costo y empresa de transporte por WhatsApp'. "
                   "Escribe solo lo que realmente ofreces.",
    )

    # --- Costos para calcular el "costo por hora de impresora" ---
    precio_impresora = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        help_text="Cuánto costó la impresora, en Bs. (para calcular la depreciación por hora)"
    )
    vida_util_horas = models.PositiveIntegerField(
        null=True, blank=True,
        help_text="Horas de vida útil estimadas de la impresora antes de necesitar reparación mayor. "
                   "Si no sabes, un estimado razonable es 4,000-5,000 horas."
    )
    potencia_impresora_kw = models.DecimalField(
        max_digits=5, decimal_places=3, null=True, blank=True,
        help_text="Consumo real de la impresora en kW mientras imprime (no la potencia máxima de la fuente). "
                   "Ej: 0.120"
    )
    precio_kwh = models.DecimalField(
        max_digits=6, decimal_places=4, null=True, blank=True,
        help_text="Precio del kWh según tu factura de luz, en Bs."
    )
    mantenimiento_anual = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        help_text="Gasto anual estimado en repuestos (boquillas, correas, cama, etc.), en Bs."
    )
    horas_uso_anual = models.PositiveIntegerField(
        null=True, blank=True,
        help_text="Horas que usas la impresora al año aproximadamente (para repartir el mantenimiento)"
    )

    # --- Fallas y margen, para el precio sugerido ---
    tasa_fallas_pct = models.DecimalField(
        max_digits=5, decimal_places=2, default=0,
        help_text="% estimado de piezas que fallan al imprimir (ej. 10 = 10%). "
                   "Se usa para que las piezas buenas cubran el costo de las que fallan."
    )
    margen_ganancia_pct = models.DecimalField(
        max_digits=5, decimal_places=2, default=0,
        help_text="% de ganancia deseado sobre el costo (ej. 50 = 50%), usado para el precio sugerido."
    )

    class Meta:
        verbose_name = "Configuración del sitio"
        verbose_name_plural = "Configuración del sitio"

    def __str__(self):
        return self.nombre_tienda

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        pass

    @classmethod
    def get(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj

    def desglose_costo(self, peso_gramos, horas, costo_por_kg):
        """Fórmula única del costo y del precio sugerido de una pieza impresa.

        - material  = peso (kg) x costo del filamento por kg
        - maquina   = horas x costo por hora de la impresora
        - costo     = (material + maquina) / (1 - % de fallas)
        - sugerido  = costo / (1 - % de margen)

        Devuelve un dict (todo en Decimal, redondeado a centavos) con: material, maquina,
        fallas (lo que suman las piezas que fallan), costo y precio_sugerido.
        """
        from decimal import Decimal

        material = (Decimal(peso_gramos) / 1000) * Decimal(costo_por_kg)
        maquina = Decimal(horas) * self.costo_hora_impresora
        base = material + maquina

        costo = base
        tasa_fallas = self.tasa_fallas_pct / 100
        if tasa_fallas > 0:
            costo = base / (1 - tasa_fallas)

        margen = self.margen_ganancia_pct / 100
        precio_sugerido = costo / (1 - margen) if margen > 0 else costo

        centavos = Decimal("0.01")
        return {
            "material": material.quantize(centavos),
            "maquina": maquina.quantize(centavos),
            "fallas": (costo - base).quantize(centavos),
            "costo": costo.quantize(centavos),
            "precio_sugerido": precio_sugerido.quantize(centavos),
        }

    @property
    def costo_hora_impresora(self):
        """Costo por hora de impresora = depreciación + electricidad + mantenimiento.
        Devuelve 0 si falta algún dato necesario (para no romper cálculos)."""
        from decimal import Decimal

        total = Decimal("0")

        if self.precio_impresora and self.vida_util_horas:
            total += self.precio_impresora / self.vida_util_horas

        if self.potencia_impresora_kw and self.precio_kwh:
            total += self.potencia_impresora_kw * self.precio_kwh

        if self.mantenimiento_anual and self.horas_uso_anual:
            total += self.mantenimiento_anual / self.horas_uso_anual

        return total.quantize(Decimal("0.0001"))