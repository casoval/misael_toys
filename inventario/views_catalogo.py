"""Páginas del panel para administrar productos, filamentos y sucursales sin entrar al admin de Django."""
from django import forms
from django.contrib import messages
from django.db import transaction
from decimal import Decimal, InvalidOperation

from django.db.models import Exists, OuterRef, Q, Sum
from django.db.models.functions import Coalesce
from django.forms import inlineformset_factory, modelformset_factory
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse

from catalogo.admin import html_calculo
from catalogo.formsets import OtrosFilamentosFormSet
from catalogo.models import Categoria, Filamento, ImagenProducto, Producto, ProductoFilamento

from .fotos import foto_panel
from .models import Ubicacion
from .views import solo_admin

NUM = {"step": "any", "inputmode": "decimal"}


class ProductoForm(forms.ModelForm):
    class Meta:
        model = Producto
        fields = [
            "nombre", "codigo", "categoria", "descripcion_corta", "descripcion", "precio",
            "filamento", "peso_gramos", "horas_impresion",
            "largo_cm", "ancho_cm", "alto_cm", "medidas_nota", "referencia_tamano",
            "disponible", "destacado", "recomendado_por_terapeutas",
        ]
        widgets = {
            "descripcion": forms.Textarea(attrs={"rows": 4}),
            **{k: forms.NumberInput(attrs=NUM) for k in
               ("precio", "peso_gramos", "horas_impresion", "largo_cm", "ancho_cm", "alto_cm")},
        }

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.fields["filamento"].queryset = Filamento.objects.filter(activo=True) | Filamento.objects.filter(
            pk=self.instance.filamento_id or 0)
        self.fields["filamento"].label = "Filamento principal (el del precio de arriba)"


FilamentosSet = inlineformset_factory(
    Producto, ProductoFilamento, formset=OtrosFilamentosFormSet,
    fields=("filamento", "precio_manual", "ofrecer"), extra=1, can_delete=True,
    widgets={"precio_manual": forms.NumberInput(attrs=NUM)},
)
ImagenesSet = inlineformset_factory(
    Producto, ImagenProducto, fields=("imagen", "alt_text", "orden"), extra=2, can_delete=True,
)


ORDENES = {
    "nombre": ("Nombre A → Z", ["nombre"]),
    "nombre_desc": ("Nombre Z → A", ["-nombre"]),
    "codigo": ("Código", ["codigo"]),
    "precio": ("Precio: menor a mayor", ["precio", "nombre"]),
    "precio_desc": ("Precio: mayor a menor", ["-precio", "nombre"]),
    "stock_desc": ("Más stock primero", ["-total_stock", "nombre"]),
    "stock": ("Menos stock primero", ["total_stock", "nombre"]),
    "recientes": ("Más nuevos primero", ["-creado"]),
    "antiguos": ("Más antiguos primero", ["creado"]),
    "editados": ("Editados hace poco", ["-actualizado"]),
}


def _decimal(texto):
    try:
        valor = Decimal(str(texto or "").strip().replace(",", "."))
    except InvalidOperation:
        return None
    return valor if valor.is_finite() and 0 <= valor < 1_000_000 else None


@solo_admin
def productos_lista(request):
    g = request.GET
    q = g.get("q", "").strip()
    orden = g.get("orden") if g.get("orden") in ORDENES else "nombre"
    filtros = {  # lo que se ve en las «chips» de filtros activos
        "categoria": g.get("categoria", ""), "estado": g.get("estado", ""), "destacado": g.get("destacado", ""),
        "filamento": g.get("filamento", ""), "pmin": g.get("pmin", "").strip(), "pmax": g.get("pmax", "").strip(),
        "stock": g.get("stock", ""), "foto": g.get("foto", ""), "otros": g.get("otros", ""), "completo": g.get("completo", ""),
    }
    productos = (Producto.objects.select_related("categoria", "filamento")
                 .prefetch_related("imagenes", "otros_filamentos")
                 .annotate(total_stock=Coalesce(Sum("stocks__cantidad"), 0)))
    if q:
        productos = productos.filter(Q(nombre__icontains=q) | Q(codigo__icontains=q))
    if filtros["categoria"].isdecimal():
        productos = productos.filter(categoria_id=int(filtros["categoria"]))
    elif filtros["categoria"] == "ninguna":
        productos = productos.filter(categoria__isnull=True)
    if filtros["estado"] == "ocultos":
        productos = productos.filter(disponible=False)
    elif filtros["estado"] == "visibles":
        productos = productos.filter(disponible=True)
    if filtros["destacado"] == "1":
        productos = productos.filter(destacado=True)
    if filtros["filamento"].isdecimal():
        productos = productos.filter(filamento_id=int(filtros["filamento"]))
    elif filtros["filamento"] == "ninguno":
        productos = productos.filter(filamento__isnull=True)
    pmin, pmax = _decimal(filtros["pmin"]), _decimal(filtros["pmax"])
    if pmin is not None:
        productos = productos.filter(precio__gte=pmin)
    if pmax is not None:
        productos = productos.filter(precio__lte=pmax)
    if filtros["stock"] == "con":
        productos = productos.filter(total_stock__gt=0)
    elif filtros["stock"] == "sin":
        productos = productos.filter(total_stock__lte=0)
    tiene_foto = Exists(ImagenProducto.objects.filter(producto=OuterRef("pk")))
    if filtros["foto"] == "sin":
        productos = productos.filter(~tiene_foto)
    tiene_otros = Exists(ProductoFilamento.objects.filter(producto=OuterRef("pk"), ofrecer=True))
    if filtros["otros"] == "si":
        productos = productos.filter(tiene_otros)
    elif filtros["otros"] == "no":
        productos = productos.filter(~tiene_otros)
    if filtros["completo"] == "no":  # faltan datos para calcular el costo
        productos = productos.filter(Q(filamento__isnull=True) | Q(peso_gramos__isnull=True) | Q(horas_impresion__isnull=True))

    productos = list(productos.order_by(*ORDENES[orden][1]))
    for p in productos:
        try:
            p.foto = foto_panel(p)
        except Exception:  # una foto rota no debe tumbar la lista
            p.foto = None
        p.n_otros = sum(1 for o in p.otros_filamentos.all() if o.ofrecer)
    n_filtros = sum(1 for k, val in filtros.items() if val) + bool(q)
    return render(request, "panel/productos_lista.html", {
        "productos": productos, "q": q, "orden": orden, "ordenes": [(k, t) for k, (t, _) in ORDENES.items()],
        "categorias": Categoria.objects.all(), "filamentos": Filamento.objects.all(),
        "f": filtros, "n_filtros": n_filtros,
        "total_catalogo": Producto.objects.count(),
    })


@solo_admin
def producto_form(request, pk=None):
    producto = get_object_or_404(Producto, pk=pk) if pk else Producto()
    post, files = (request.POST, request.FILES) if request.method == "POST" else (None, None)
    form = ProductoForm(post, files, instance=producto)
    fils = FilamentosSet(post, files, instance=producto, prefix="fil")
    imgs = ImagenesSet(post, files, instance=producto, prefix="img")
    if request.method == "POST":
        if form.is_valid():
            fils.principal_id = form.cleaned_data["filamento"].pk if form.cleaned_data.get("filamento") else None
        if form.is_valid() and fils.is_valid() and imgs.is_valid():
            with transaction.atomic():
                producto = form.save()
                fils.instance = imgs.instance = producto
                fils.save()
                imgs.save()
            messages.success(request, f"«{producto.nombre}» guardado.")
            return redirect("panel:producto_editar", pk=producto.pk)
        messages.error(request, "Revisa los campos marcados.")
    return render(request, "panel/producto_form.html", {
        "form": form, "fils": fils, "imgs": imgs, "producto": producto if producto.pk else None,
        "foto": foto_panel(producto) if producto.pk and producto.imagenes.exists() else None,
        "url_calculo": reverse("panel:producto_calculo"),
    })


@solo_admin
def producto_calculo(request):
    g = request.GET
    return HttpResponse(html_calculo(g.get("filamento"), g.get("peso"), g.get("horas"), g.get("precio")))


class FilamentoForm(forms.ModelForm):
    class Meta:
        model = Filamento
        fields = ("nombre", "costo_por_kg", "activo")
        widgets = {"costo_por_kg": forms.NumberInput(attrs=NUM)}


class UbicacionForm(forms.ModelForm):
    class Meta:
        model = Ubicacion
        fields = ("nombre", "activa", "mostrar_en_catalogo", "nombre_publico", "direccion", "orden")


def _tabla(request, modelo, formulario, plantilla, titulo, extra_ctx=None):
    Set = modelformset_factory(modelo, form=formulario, extra=1, can_delete=False)
    if request.method == "POST":
        conjunto = Set(request.POST, queryset=modelo.objects.all())
        if conjunto.is_valid():
            conjunto.save()
            messages.success(request, "Cambios guardados.")
            return redirect(request.resolver_match.view_name)
        messages.error(request, "Revisa los campos marcados.")
    else:
        conjunto = Set(queryset=modelo.objects.all())
    return render(request, plantilla, {"conjunto": conjunto, "titulo": titulo, **(extra_ctx or {})})


@solo_admin
def filamentos(request):
    return _tabla(request, Filamento, FilamentoForm, "panel/filamentos.html", "Filamentos")


@solo_admin
def sucursales(request):
    return _tabla(request, Ubicacion, UbicacionForm, "panel/sucursales.html", "Sucursales")
