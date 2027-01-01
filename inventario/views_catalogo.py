"""Páginas del panel para administrar productos, filamentos y sucursales sin entrar al admin de Django."""
from django import forms
from django.contrib import messages
from django.db import transaction
from django.db.models import Q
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


@solo_admin
def productos_lista(request):
    q = request.GET.get("q", "").strip()
    cat = request.GET.get("categoria", "")
    estado = request.GET.get("estado", "")
    productos = (Producto.objects.select_related("categoria", "filamento")
                 .prefetch_related("imagenes", "otros_filamentos").order_by("nombre"))
    if q:
        productos = productos.filter(Q(nombre__icontains=q) | Q(codigo__icontains=q))
    if cat.isdecimal():
        productos = productos.filter(categoria_id=int(cat))
    if estado == "ocultos":
        productos = productos.filter(disponible=False)
    elif estado == "visibles":
        productos = productos.filter(disponible=True)
    productos = list(productos)
    for p in productos:
        try:
            p.foto = foto_panel(p)
        except Exception:  # una foto rota no debe tumbar la lista
            p.foto = None
        p.n_otros = sum(1 for o in p.otros_filamentos.all() if o.ofrecer)
    return render(request, "panel/productos_lista.html", {
        "productos": productos, "q": q, "categorias": Categoria.objects.all(),
        "categoria_actual": cat, "estado": estado,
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
