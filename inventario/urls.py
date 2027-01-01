from django.contrib.auth.views import LogoutView
from django.urls import path

from . import views, views_catalogo, views_reportes, views_verificacion

app_name = "panel"

urlpatterns = [
    path("login/", views.LoginPanel.as_view(), name="login"),
    path("salir/", LogoutView.as_view(), name="logout"),

    path("", views.stock_lista, name="stock"),
    path("carga/", views.stock_carga, name="stock_carga"),
    path("trasladar/", views.stock_traslado_varios, name="stock_traslado_varios"),
    path("mas-vendidos/", views_reportes.mas_vendidos, name="mas_vendidos"),
    path("sin-reponer/", views_reportes.sin_reponer, name="sin_reponer"),
    path("lotes/", views.lotes_lista, name="lotes"),
    path("lotes/<int:pk>/", views.lote_detalle, name="lote_detalle"),
    path("lotes/<int:pk>/pdf/", views.lote_pdf, name="lote_pdf"),
    path("lotes/<int:pk>/verificar/", views.lote_verificar, name="lote_verificar"),
    path("lotes/<int:pk>/reabrir/", views.lote_reabrir, name="lote_reabrir"),
    path("lotes/<int:pk>/anular/", views.lote_anular, name="lote_anular"),
    path("movimientos/", views.movimientos_lista, name="movimientos"),
    path("verificar/", views_verificacion.verificar_stock, name="verificar_stock"),
    path("hoja-conteo/", views_verificacion.stock_hoja_conteo, name="stock_hoja_conteo"),
    path("verificaciones/", views_verificacion.verificaciones_lista, name="verificaciones"),
    path("verificaciones/<int:pk>/", views_verificacion.verificacion_detalle, name="verificacion_detalle"),
    path("verificaciones/<int:pk>/pdf/", views_verificacion.verificacion_pdf, name="verificacion_pdf"),
    path("verificaciones/<int:pk>/ajustar/", views_verificacion.verificacion_ajustar, name="verificacion_ajustar"),
    path("verificaciones/<int:pk>/sin-ajuste/", views_verificacion.verificacion_sin_ajuste, name="verificacion_sin_ajuste"),
    path("producto/<int:pk>/", views.stock_producto, name="stock_producto"),
    path("producto/<int:pk>/ingreso/", views.stock_ingreso, name="stock_ingreso"),
    path("producto/<int:pk>/traslado/", views.stock_traslado, name="stock_traslado"),
    path("producto/<int:pk>/color/", views.stock_color, name="stock_color"),
    path("producto/<int:pk>/ajuste/", views.stock_ajuste, name="stock_ajuste"),

    path("calcular/", views.calcular, name="calcular"),
    path("catalogo/pdf/", views.catalogo_pdf_vista, name="catalogo_pdf"),

    path("vender/", views.venta_nueva, name="venta_nueva"),
    path("ventas/", views.ventas_lista, name="ventas"),
    path("ventas/<int:pk>/", views.venta_detalle, name="venta_detalle"),
    path("ventas/<int:pk>/recibo/", views.venta_recibo, name="venta_recibo"),
    path("ventas/<int:pk>/anular/", views.venta_anular, name="venta_anular"),

    path("cotizar/", views.cotizacion_nueva, name="cotizacion_nueva"),
    path("a-medida/", views.cotizacion_medida, name="cotizacion_medida"),
    path("a-medida/calcular/", views.cotizacion_medida_calcular, name="cotizacion_medida_calcular"),
    path("cotizaciones/", views.cotizaciones_lista, name="cotizaciones"),
    path("cotizaciones/<int:pk>/", views.cotizacion_detalle, name="cotizacion_detalle"),
    path("cotizaciones/<int:pk>/pdf/", views.cotizacion_pdf, name="cotizacion_pdf"),

    path("catalogo/productos/", views_catalogo.productos_lista, name="productos"),
    path("catalogo/productos/nuevo/", views_catalogo.producto_form, name="producto_nuevo"),
    path("catalogo/productos/calculo/", views_catalogo.producto_calculo, name="producto_calculo"),
    path("catalogo/productos/<int:pk>/", views_catalogo.producto_form, name="producto_editar"),
    path("catalogo/filamentos/", views_catalogo.filamentos, name="filamentos"),
    path("catalogo/sucursales/", views_catalogo.sucursales, name="sucursales"),

    path("usuarios/", views.usuarios, name="usuarios"),
    path("usuarios/<int:pk>/clave/", views.usuario_clave, name="usuario_clave"),
    path("usuarios/<int:pk>/ubicaciones/", views.usuario_ubicaciones, name="usuario_ubicaciones"),
    path("usuarios/<int:pk>/activar/", views.usuario_activar, name="usuario_activar"),
]
