from decimal import Decimal, InvalidOperation

from .formsets import OtrosFilamentosFormSet

from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.urls import path, reverse
from django.utils.html import format_html, format_html_join
from django.utils.safestring import mark_safe
from .models import Categoria, Atributo, ValorAtributo, Producto, ImagenProducto, ConfiguracionSitio, Filamento, ProductoFilamento


@admin.register(Categoria)
class CategoriaAdmin(admin.ModelAdmin):
    list_display = ("color_preview", "nombre", "orden", "activa")
    list_editable = ("orden", "activa")
    prepopulated_fields = {"slug": ("nombre",)}
    search_fields = ("nombre",)

    @admin.display(description="Color")
    def color_preview(self, obj):
        return format_html(
            '<div style="width:22px;height:22px;border-radius:50%;background:{};"></div>',
            obj.color_fondo,
        )


class ValorAtributoInline(admin.TabularInline):
    model = ValorAtributo
    extra = 1
    fields = ("valor", "color_hex")


@admin.register(Atributo)
class AtributoAdmin(admin.ModelAdmin):
    list_display = ("nombre", "orden", "mostrar_como_filtro")
    list_editable = ("orden", "mostrar_como_filtro")
    inlines = [ValorAtributoInline]


@admin.register(Filamento)
class FilamentoAdmin(admin.ModelAdmin):
    list_display = ("nombre", "costo_por_kg", "activo")
    list_editable = ("costo_por_kg", "activo")


class ImagenProductoInline(admin.TabularInline):
    model = ImagenProducto
    extra = 1


def _numero(texto):
    """Número positivo escrito en el formulario (acepta coma), o None."""
    try:
        valor = Decimal(str(texto or "").strip().replace(",", "."))
    except InvalidOperation:
        return None
    return valor if valor.is_finite() and 0 < valor < 1_000_000 else None


def html_calculo(filamento_id, peso, horas, precio):
    """Costo, precio sugerido y precio con cada filamento. Solo lee, no guarda nada."""
    filamento_id = str(filamento_id or "")
    filamento = Filamento.objects.filter(pk=int(filamento_id)).first() if filamento_id.isdecimal() else None
    peso, horas, precio = _numero(peso), _numero(horas), _numero(precio)
    if not (filamento and peso and horas):
        return mark_safe("<span>Completa filamento, peso y horas de impresión para ver el cálculo.</span>")

    config = ConfiguracionSitio.get()
    if config.tasa_fallas_pct >= 100 or config.margen_ganancia_pct >= 100:
        return mark_safe("<span>Las fallas y el margen deben ser menores que 100 % (Configuración del sitio).</span>")

    base = config.desglose_costo(peso, horas, filamento.costo_por_kg)
    resumen = format_html(
        '<p class="calc-resumen">Con <b>{}</b>: costo estimado <b>Bs. {}</b> · precio sugerido <b>Bs. {}</b></p>',
        filamento.nombre, base["costo"], base["precio_sugerido"],
    )

    referencia = precio or base["precio_sugerido"]  # el % se mide sobre tu precio final; si no hay, sobre el sugerido
    filas = []
    for otro in Filamento.objects.filter(activo=True).exclude(pk=filamento.pk):
        d = config.desglose_costo(peso, horas, otro.costo_por_kg)
        dif = d["precio_sugerido"] - base["precio_sugerido"]
        pct = dif / referencia * 100 if referencia else Decimal(0)
        final = f"Bs. {precio + dif:.2f}" if precio else "—"
        filas.append((otro.nombre, d["costo"], d["precio_sugerido"], final,
                      "up" if dif > 0 else "down" if dif < 0 else "", f"{dif:+.2f}", f"{pct:+.0f}"))
    if not filas:
        return resumen

    return resumen + format_html(
        '<div class="calc-scroll"><table class="calc-tabla"><thead><tr><th>Otro filamento</th><th>Costo</th>'
        "<th>Sugerido</th><th>Tu precio con él</th><th>Diferencia</th></tr></thead><tbody>{}</tbody></table></div>"
        '<p class="p-soft">La diferencia es respecto a {} ({}).</p>',
        format_html_join(
            "", '<tr><td>{}</td><td>Bs. {}</td><td>Bs. {}</td><td><b>{}</b></td>'
                '<td class="calc-dif {}">{} Bs. <small>({} %)</small></td></tr>', filas),
        filamento.nombre, "sobre tu precio final" if precio else "sobre el precio sugerido; escribe el precio final para ver tu precio con cada filamento",
    )


class ProductoFilamentoInline(admin.TabularInline):
    model = ProductoFilamento
    formset = OtrosFilamentosFormSet
    extra = 0
    fields = ("filamento", "precio_manual", "precio_guardado", "ofrecer")
    readonly_fields = ("precio_guardado",)

    @admin.display(description="Precio que se aplica")
    def precio_guardado(self, obj):
        final = obj.precio_final() if obj.pk else None
        return f"Bs. {final:.2f}" if final is not None else "—"


@admin.register(Producto)
class ProductoAdmin(admin.ModelAdmin):
    list_display = (
        "miniatura", "nombre", "codigo", "categoria", "precio", "precio_sugerido_col",
        "peso_col", "horas_col", "total_likes", "disponible", "destacado",
        "recomendado_por_terapeutas", "orden",
    )
    ordering = ("-total_likes",)
    list_editable = ("precio", "disponible", "destacado", "recomendado_por_terapeutas", "orden")
    list_filter = ("categoria", "disponible", "destacado", "recomendado_por_terapeutas")
    search_fields = ("nombre", "codigo", "descripcion")
    prepopulated_fields = {"slug": ("nombre",)}
    filter_horizontal = ("atributos",)
    inlines = [ProductoFilamentoInline, ImagenProductoInline]
    readonly_fields = ("precio_sugerido_detalle",)
    fieldsets = (
        (None, {
            "fields": ("nombre", "codigo", "slug", "categoria")
        }),
        ("Descripción", {
            "fields": ("descripcion_corta", "descripcion")
        }),
        ("Medidas (se muestran al cliente)", {
            "fields": ("largo_cm", "ancho_cm", "alto_cm", "medidas_nota", "referencia_tamano"),
            "description": "Mide la pieza ya terminada. El cliente no puede adivinar el tamaño solo con la foto: "
                            "estos datos aparecen en la ficha del producto.",
        }),
        ("Filtros / atributos", {
            "fields": ("atributos",),
            "description": "Selecciona los valores que aplican a este producto (ej. Material: PLA, Color: Azul)."
        }),
        ("Costo y precio final", {
            "fields": ("filamento", "peso_gramos", "horas_impresion", "precio_sugerido_detalle", "precio"),
            "description": "El cálculo cambia mientras escribes y es solo interno. "
                            "El cliente ve únicamente el campo 'precio'.",
        }),
        ("Visibilidad", {
            "fields": ("disponible", "destacado", "recomendado_por_terapeutas", "orden")
        }),
    )

    def get_changeform_initial_data(self, request):
        # Al crear un producto nuevo, el código sugerido ya aparece escrito (se puede cambiar o borrar)
        datos = super().get_changeform_initial_data(request)
        datos.setdefault("codigo", Producto.siguiente_codigo())
        return datos

    def get_queryset(self, request):
        # Precarga las imágenes para que la miniatura no dispare una consulta
        # extra por cada producto en la lista.
        return super().get_queryset(request).prefetch_related("imagenes")

    @admin.display(description="Foto")
    def miniatura(self, obj):
        primera = obj.imagenes.first()
        if primera and primera.imagen:
            return format_html(
                '<img src="{}" style="width:40px;height:40px;border-radius:50%;'
                'object-fit:cover;" />',
                primera.imagen.url,
            )
        return mark_safe(
            '<div style="width:40px;height:40px;border-radius:50%;background:#eee;'
            'display:flex;align-items:center;justify-content:center;'
            'color:#999;font-size:9px;text-align:center;">Sin foto</div>'
        )

    @admin.display(description="Precio sugerido")
    def precio_sugerido_col(self, obj):
        _, sugerido = obj.calcular_costo_y_precio_sugerido()
        return f"Bs. {sugerido}" if sugerido is not None else "—"

    @admin.display(description="Peso")
    def peso_col(self, obj):
        return f"{obj.peso_gramos} g" if obj.peso_gramos is not None else "—"

    @admin.display(description="Horas impr.")
    def horas_col(self, obj):
        return f"{obj.horas_impresion} h" if obj.horas_impresion is not None else "—"

    @admin.display(description="Costo y precio sugerido (calculado)")
    def precio_sugerido_detalle(self, obj):
        return format_html(
            '<div id="calculo-costo" data-url="{}" aria-live="polite">{}</div>',
            reverse("admin:catalogo_producto_calculo_costo"),
            html_calculo(obj.filamento_id, obj.peso_gramos, obj.horas_impresion, obj.precio),
        )

    def get_urls(self):
        propias = [path("calculo-costo/", self.admin_site.admin_view(self.calculo_costo),
                        name="catalogo_producto_calculo_costo")]
        return propias + super().get_urls()

    def calculo_costo(self, request):
        if not (self.has_add_permission(request) or self.has_view_permission(request)):
            raise PermissionDenied
        g = request.GET
        return HttpResponse(html_calculo(g.get("filamento"), g.get("peso"), g.get("horas"), g.get("precio")))

    class Media:
        js = ("js/admin_costo.js",)


@admin.register(ConfiguracionSitio)
class ConfiguracionSitioAdmin(admin.ModelAdmin):
    readonly_fields = ("costo_hora_impresora_calculado",)
    fieldsets = (
        ("Datos de la tienda", {
            "fields": ("nombre_tienda", "texto_bienvenida", "horario_atencion")
        }),
        ("Envíos", {
            "fields": ("envios_nacionales", "texto_envios", "detalle_envios"),
        }),
        ("Contacto", {
            "fields": (
                ("whatsapp_numero", "whatsapp_etiqueta"),
                ("whatsapp_numero_2", "whatsapp_etiqueta_2"),
                "mensaje_whatsapp_base",
                ("telefono", "telefono_2"),
                "email_contacto",
            ),
            "description": "Los TELÉFONOS DE CONTACTO son los que se muestran en el sitio, las cotizaciones y los recibos. "
                           "Los WHATSAPP se usan solo en los botones que abren WhatsApp (si hay 2, la burbuja "
                           "muestra las dos opciones). Pueden ser los mismos números.",
        }),
        ("Costo de la impresora (para calcular precios sugeridos)", {
            "fields": (
                "precio_impresora", "vida_util_horas",
                "potencia_impresora_kw", "precio_kwh",
                "mantenimiento_anual", "horas_uso_anual",
                "costo_hora_impresora_calculado",
            ),
            "description": "Carga estos datos una sola vez. El sistema calcula solo el costo por hora "
                            "de impresora abajo, y lo usa para sugerir precios en cada producto.",
        }),
        ("Fallas y margen", {
            "fields": ("tasa_fallas_pct", "margen_ganancia_pct"),
        }),
    )

    @admin.display(description="Costo por hora de impresora (calculado)")
    def costo_hora_impresora_calculado(self, obj):
        return format_html("<b>Bs. {}</b> por hora", obj.costo_hora_impresora)

    def has_add_permission(self, request):
        # Solo debe existir un registro de configuración (singleton)
        return not ConfiguracionSitio.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False
