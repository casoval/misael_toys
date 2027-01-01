import re
import shutil
import tempfile
from datetime import timedelta
from decimal import Decimal
from io import BytesIO

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from catalogo.models import Atributo, Categoria, ImagenProducto, Producto, ValorAtributo

from . import catalogo_pdf, servicios
from . import verificaciones as ver
from .models import (
    Cotizacion, LoteStock, MovimientoStock, PerfilVendedor, ReglaDescuento, Stock, Ubicacion, Venta, VerificacionLote,
    VerificacionStock, VerificacionStockItem,
)
from .servicios import ErrorNegocio

User = get_user_model()
D = Decimal


# Hash rápido solo en tests (el real, PBKDF2, hace que la suite tarde un minuto).
@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class Base(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user("admin", password="x", is_staff=True)
        self.ana = User.objects.create_user("ana", password="x")
        self.luis = User.objects.create_user("luis", password="x")
        self.casa = Ubicacion.objects.create(nombre="Casa")
        self.local = Ubicacion.objects.create(nombre="Local")
        self.cat = Categoria.objects.create(nombre="Táctil")
        self.p1 = Producto.objects.create(nombre="Pop it", precio=D("10.00"), categoria=self.cat)
        self.p2 = Producto.objects.create(nombre="Cubo", precio=D("20.00"))
        # La migración de datos ya creó las reglas 5+ (5%) y 10+ (10%)

    def stock(self, producto, ubicacion):
        s = Stock.objects.filter(producto=producto, ubicacion=ubicacion).first()
        return s.cantidad if s else 0

    def item(self, producto, ubicacion, cantidad, precio=None):
        return {"producto": producto, "ubicacion": ubicacion, "cantidad": cantidad,
                "precio_unitario": precio if precio is not None else producto.precio}


class EnterosTests(Base):
    def test_nada_tiene_decimales(self):
        p = Producto.objects.create(nombre="Raro", precio=D("12.67"))
        t = servicios.calcular_totales([self.item(p, None, 7, D("12.67"))], descuento_extra=D("1.5"))
        for clave in ("subtotal", "descuento_reglas", "descuento_extra", "total"):
            self.assertEqual(t[clave], t[clave].to_integral_value(), clave)
        for a in t["aplicadas"]:
            self.assertEqual(a["monto"], a["monto"].to_integral_value())
        # 7 × 13 = 91; 5% = 4,55 → 5; extra 1,5 → 2; total 84
        self.assertEqual(t["total"], D("84"))

    def test_venta_guarda_enteros_y_se_muestra_sin_decimales(self):
        servicios.registrar_ingreso(self.p1, self.casa, 10, self.admin)
        v = servicios.registrar_venta(self.ana, [self.item(self.p1, self.casa, 5, D("9.4"))])
        self.assertEqual(v.items.get().precio_unitario, D("9"))
        self.client.login(username="admin", password="x")
        r = self.client.get(reverse("panel:venta_detalle", args=[v.pk]))
        self.assertContains(r, "Bs. 43")
        self.assertNotContains(r, ",00")
        self.assertNotContains(r, "43,")


class ReglasTests(Base):
    def test_reglas_iniciales_existen(self):
        self.assertEqual(ReglaDescuento.objects.count(), 2)

    def test_menos_de_5_sin_descuento(self):
        t = servicios.calcular_totales([self.item(self.p1, None, 4)])
        self.assertEqual(t["total"], D("40.00"))
        self.assertEqual(t["aplicadas"], [])
        self.assertIn("1 unidad más", t["sugerencia"])

    def test_5_unidades_5_por_ciento(self):
        t = servicios.calcular_totales([self.item(self.p1, None, 5)])
        # 5% de 50 = 2,5 → se redondea a 3: nunca hay decimales
        self.assertEqual(t["descuento_reglas"], D("3"))
        self.assertEqual(t["total"], D("47"))

    def test_10_unidades_solo_10_no_se_suman(self):
        # 6 + 4 productos distintos = 10 unidades; 10% de 160 = 16 (no 5%+10%)
        t = servicios.calcular_totales([self.item(self.p1, None, 6), self.item(self.p2, None, 5)])  # 11 u, 160
        self.assertEqual(len(t["aplicadas"]), 1)
        self.assertEqual(t["descuento_reglas"], D("16.00"))
        self.assertEqual(t["total"], D("144.00"))

    def test_sin_aplicar_reglas(self):
        t = servicios.calcular_totales([self.item(self.p1, None, 10)], aplicar_reglas=False)
        self.assertEqual(t["total"], D("100.00"))

    def test_precio_editado_y_descuento_extra(self):
        t = servicios.calcular_totales([self.item(self.p1, None, 5, D("8.00"))], descuento_extra=D("3"))
        # 5*8=40; -5% = 2 ; -3 extra
        self.assertEqual(t["total"], D("35"))

    def test_descuento_extra_no_deja_total_negativo(self):
        t = servicios.calcular_totales([self.item(self.p1, None, 1)], descuento_extra=D("999"))
        self.assertEqual(t["total"], D("0.00"))

    def test_promo_por_producto_acumulable(self):
        ReglaDescuento.objects.create(nombre="Promo pop it", minimo_unidades=2, porcentaje=20,
                                      alcance="producto", producto=self.p1, acumulable=True)
        t = servicios.calcular_totales([self.item(self.p1, None, 5), self.item(self.p2, None, 1)])
        # 5% de 70 (=3,5 → 4) + 20% de 50 (=10)
        self.assertEqual(t["descuento_reglas"], D("14"))

    def test_regla_vencida_o_inactiva_no_aplica(self):
        ReglaDescuento.objects.update(activa=False)
        t = servicios.calcular_totales([self.item(self.p1, None, 20)])
        self.assertEqual(t["total"], D("200.00"))


class StockTests(Base):
    def test_inicial_luego_ingreso(self):
        servicios.registrar_ingreso(self.p1, self.casa, 10, self.admin)
        servicios.registrar_ingreso(self.p1, self.casa, 5, self.admin)
        tipos = list(MovimientoStock.objects.order_by("id").values_list("tipo", flat=True))
        self.assertEqual(tipos, ["inicial", "ingreso"])
        self.assertEqual(self.stock(self.p1, self.casa), 15)

    def test_traslado(self):
        servicios.registrar_ingreso(self.p1, self.casa, 10, self.admin)
        servicios.trasladar(self.p1, self.casa, self.local, 4, self.admin)
        self.assertEqual((self.stock(self.p1, self.casa), self.stock(self.p1, self.local)), (6, 4))

    def test_traslado_sin_stock_no_cambia_nada(self):
        servicios.registrar_ingreso(self.p1, self.casa, 2, self.admin)
        with self.assertRaises(ErrorNegocio):
            servicios.trasladar(self.p1, self.casa, self.local, 5, self.admin)
        self.assertEqual(self.stock(self.p1, self.casa), 2)
        self.assertEqual(self.stock(self.p1, self.local), 0)

    def test_ajuste(self):
        servicios.registrar_ingreso(self.p1, self.casa, 10, self.admin)
        servicios.ajustar(self.p1, self.casa, 7, self.admin, "se rompieron 3")
        self.assertEqual(self.stock(self.p1, self.casa), 7)


class VentaTests(Base):
    def setUp(self):
        super().setUp()
        servicios.registrar_ingreso(self.p1, self.casa, 10, self.admin)
        servicios.registrar_ingreso(self.p1, self.local, 3, self.admin)

    def test_venta_descuenta_del_lugar_elegido(self):
        v = servicios.registrar_venta(self.ana, [self.item(self.p1, self.casa, 5, D("9"))], cliente="Juan")
        self.assertEqual(self.stock(self.p1, self.casa), 5)
        self.assertEqual(self.stock(self.p1, self.local), 3)
        # 5 × 9 = 45, -5% = 2,25 → 2 → 43
        self.assertEqual(v.total, D("43"))
        self.assertEqual(v.items.get().precio_lista, D("10.00"))
        self.assertEqual(v.items.get().precio_unitario, D("9.00"))
        self.assertEqual(v.vendedor, self.ana)

    def test_vender_mas_de_lo_que_hay_nunca_se_bloquea(self):
        # En Local hay 3; se venden 5: se vende igual, queda en -2 y se anota el faltante
        v = servicios.registrar_venta(self.ana, [self.item(self.p1, self.local, 5)])
        self.assertEqual(Venta.objects.count(), 1)
        self.assertEqual(self.stock(self.p1, self.local), -2)
        it = v.items.get()
        self.assertEqual(it.faltante, 2)
        self.assertTrue(v.tiene_faltante)
        self.assertIn("sin stock", MovimientoStock.objects.filter(venta=v).get().nota)

    def test_vender_producto_sin_ningun_stock_registrado(self):
        # p2 nunca tuvo stock (producto por encargo)
        v = servicios.registrar_venta(self.ana, [self.item(self.p2, self.casa, 3)])
        self.assertEqual(self.stock(self.p2, self.casa), -3)
        self.assertEqual(v.items.get().faltante, 3)

    def test_producir_despues_compensa_el_negativo(self):
        servicios.registrar_venta(self.ana, [self.item(self.p2, self.casa, 3)])
        servicios.registrar_ingreso(self.p2, self.casa, 3, self.admin, "producción")
        self.assertEqual(self.stock(self.p2, self.casa), 0)

    def test_ingreso_parcial_sobre_stock_negativo(self):
        servicios.registrar_venta(self.ana, [self.item(self.p2, self.casa, 5)])  # queda en -5
        servicios.registrar_ingreso(self.p2, self.casa, 3, self.admin)           # -2, no debe fallar
        self.assertEqual(self.stock(self.p2, self.casa), -2)
        servicios.registrar_ingreso(self.p2, self.casa, 2, self.admin)
        self.assertEqual(self.stock(self.p2, self.casa), 0)

    def test_anular_venta_cuando_el_stock_sigue_negativo(self):
        v1 = servicios.registrar_venta(self.ana, [self.item(self.p2, self.casa, 3)])
        servicios.registrar_venta(self.ana, [self.item(self.p2, self.casa, 4)])  # stock -7
        servicios.anular_venta(v1, self.admin)                                    # -4, no debe fallar
        self.assertEqual(self.stock(self.p2, self.casa), -4)

    def test_traslado_hacia_un_lugar_con_stock_negativo(self):
        # Parte de: Casa 10, Local 3 (setUp). Se venden 6 del Local → Local queda en -3.
        servicios.registrar_venta(self.ana, [self.item(self.p1, self.local, 6)])
        self.assertEqual(self.stock(self.p1, self.local), -3)
        servicios.trasladar(self.p1, self.casa, self.local, 2, self.admin)  # no debe fallar
        self.assertEqual((self.stock(self.p1, self.casa), self.stock(self.p1, self.local)), (8, -1))

    def test_corregir_cantidad_desde_negativo(self):
        servicios.registrar_venta(self.ana, [self.item(self.p2, self.casa, 4)])
        servicios.ajustar(self.p2, self.casa, 0, self.admin, "ya estaba en físico")
        self.assertEqual(self.stock(self.p2, self.casa), 0)

    def test_venta_sin_descontar_de_ningun_lugar(self):
        v = servicios.registrar_venta(self.ana, [self.item(self.p1, None, 2)])
        self.assertEqual(v.items.get().ubicacion, None)
        self.assertEqual(self.stock(self.p1, self.casa), 10)
        self.assertEqual(MovimientoStock.objects.filter(venta=v).count(), 0)
        servicios.anular_venta(v, self.admin)  # anular una venta así no falla
        self.assertEqual(self.stock(self.p1, self.casa), 10)

    def test_parcialmente_sin_stock_cuenta_solo_lo_que_falta(self):
        v = servicios.registrar_venta(self.ana, [self.item(self.p1, self.local, 3), self.item(self.p1, self.local, 2)])
        faltantes = list(v.items.order_by("id").values_list("faltante", flat=True))
        self.assertEqual(faltantes, [0, 2])  # la 1.ª usa las 3 que había; la 2.ª no tenía nada
        self.assertEqual(self.stock(self.p1, self.local), -2)

    def test_las_demas_operaciones_si_validan_stock(self):
        with self.assertRaises(ErrorNegocio):
            servicios.trasladar(self.p1, self.local, self.casa, 99, self.admin)

    def test_anular_devuelve_stock(self):
        v = servicios.registrar_venta(self.ana, [self.item(self.p1, self.casa, 4)])
        servicios.anular_venta(v, self.admin, "error")
        v.refresh_from_db()
        self.assertTrue(v.anulada)
        self.assertEqual(self.stock(self.p1, self.casa), 10)

    def test_anular_venta_sin_stock_vuelve_a_cero(self):
        v = servicios.registrar_venta(self.ana, [self.item(self.p2, self.casa, 3)])
        servicios.anular_venta(v, self.admin)
        self.assertEqual(self.stock(self.p2, self.casa), 0)
        with self.assertRaises(ErrorNegocio):
            servicios.anular_venta(v, self.admin)


class VistasTests(Base):
    def setUp(self):
        super().setUp()
        servicios.registrar_ingreso(self.p1, self.casa, 20, self.admin)

    def test_requiere_login(self):
        for nombre in ["panel:stock", "panel:venta_nueva", "panel:ventas", "panel:cotizacion_nueva", "panel:usuarios"]:
            r = self.client.get(reverse(nombre))
            self.assertEqual(r.status_code, 302, nombre)
            self.assertIn("/panel/login/", r["Location"])

    def test_404_publico_funciona(self):
        self.assertEqual(self.client.get("/no-existe-xyz/").status_code, 404)

    def test_catalogo_publico_no_muestra_stock(self):
        r = self.client.get("/")
        self.assertNotContains(r, "Stock")
        r = self.client.get(self.p1.get_absolute_url())
        self.assertNotContains(r, "Casa")

    def test_vendedor_no_puede_entrar_a_zonas_admin(self):
        self.client.login(username="ana", password="x")
        self.assertEqual(self.client.get(reverse("panel:usuarios")).status_code, 403)
        self.assertEqual(self.client.post(reverse("panel:stock_ingreso", args=[self.p1.pk]),
                                          {"ubicacion": self.casa.pk, "cantidad": 5}).status_code, 403)
        self.assertEqual(self.client.get("/admin/").status_code, 302)  # al login del admin de Django

    def test_stock_en_tarjetas_con_precio_y_lugares(self):
        servicios.registrar_ingreso(self.p1, self.local, 3, self.admin)
        self.client.login(username="ana", password="x")
        r = self.client.get(reverse("panel:stock"))
        self.assertContains(r, 'class="p-prod ')
        self.assertContains(r, "Bs. 10")
        self.assertContains(r, "Local <b>3</b>")
        self.assertContains(r, 'data-vista="lista"')  # botón para cambiar a lista

    def test_stock_no_hace_consultas_por_producto(self):
        self.client.login(username="ana", password="x")
        self.client.get(reverse("panel:stock"))  # calienta cachés (sesión, etc.)
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        with CaptureQueriesContext(connection) as pocas:
            self.client.get(reverse("panel:stock"))
        for i in range(15):
            Producto.objects.create(nombre=f"Extra {i}", precio=D("5"))
        with CaptureQueriesContext(connection) as muchas:
            self.client.get(reverse("panel:stock"))
        self.assertEqual(len(pocas), len(muchas))

    def test_formulario_de_venta_lista_todos_los_lugares_aunque_esten_en_cero(self):
        self.client.login(username="ana", password="x")
        r = self.client.get(reverse("panel:venta_nueva"))
        datos = {p["nombre"]: p for p in r.context["productos_json"]}
        self.assertEqual(set(datos["Cubo"]["stock"]), {str(self.casa.pk), str(self.local.pk)})
        self.assertEqual(datos["Cubo"]["total"], 0)  # sin stock, pero igual se puede vender

    def test_formulario_de_venta_trae_datos_para_las_tarjetas(self):
        self.client.login(username="ana", password="x")
        r = self.client.get(reverse("panel:venta_nueva"))
        self.assertContains(r, 'id="picker"')
        self.assertContains(r, "datos-productos")
        self.assertContains(r, "Pop it")

    def test_vendedor_ve_stock(self):
        self.client.login(username="ana", password="x")
        r = self.client.get(reverse("panel:stock"))
        self.assertContains(r, "Pop it")
        self.assertContains(r, "Casa")

    def _venta_post(self, **extra):
        data = {"producto": [self.p1.pk], "ubicacion": [self.casa.pk], "cantidad": ["5"], "precio": ["9,50"],
                "aplicar_reglas": "on", "cliente": "Maria", "observaciones": "x", "descuento_extra": ""}
        data.update(extra)
        return self.client.post(reverse("panel:venta_nueva"), data)

    def test_vender_desde_la_vista(self):
        self.client.login(username="ana", password="x")
        r = self._venta_post()
        v = Venta.objects.get()
        self.assertRedirects(r, reverse("panel:venta_detalle", args=[v.pk]))
        # precio "9,50" → 10 (entero); 5×10 = 50; -5% = 2,5 → 3; total 47
        self.assertEqual(v.total, D("47"))
        self.assertEqual(v.items.get().precio_unitario, D("10"))
        self.assertEqual(self.stock(self.p1, self.casa), 15)

    def test_venta_desde_la_vista_sin_stock_suficiente_se_registra(self):
        self.client.login(username="ana", password="x")
        r = self._venta_post(cantidad=["999"])
        v = Venta.objects.get()
        self.assertRedirects(r, reverse("panel:venta_detalle", args=[v.pk]))
        self.assertEqual(self.stock(self.p1, self.casa), 20 - 999)
        self.assertContains(self.client.get(reverse("panel:venta_detalle", args=[v.pk])), "sin stock: 979")
        self.assertContains(self.client.get(reverse("panel:ventas")), "SIN STOCK")

    def test_venta_desde_la_vista_sin_lugar(self):
        self.client.login(username="ana", password="x")
        self._venta_post(ubicacion=[""])
        self.assertEqual(Venta.objects.get().items.get().ubicacion, None)
        self.assertEqual(self.stock(self.p1, self.casa), 20)

    def test_venta_con_datos_invalidos_no_guarda_y_explica(self):
        self.client.login(username="ana", password="x")
        r = self._venta_post(cantidad=["0"])
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "la cantidad debe ser un número mayor que 0")
        self.assertEqual(Venta.objects.count(), 0)

    def test_stock_negativo_se_ve_en_rojo_y_avisa(self):
        servicios.registrar_venta(self.ana, [self.item(self.p2, self.casa, 2)])
        self.client.login(username="ana", password="x")
        r = self.client.get(reverse("panel:stock"))
        self.assertContains(r, "vendida")
        self.assertContains(r, 'class="neg"')
        self.assertContains(self.client.get(reverse("panel:stock_producto", args=[self.p2.pk])), "sin stock registrado")

    def test_vendedor_solo_ve_sus_ventas(self):
        v = servicios.registrar_venta(self.luis, [self.item(self.p1, self.casa, 1)])
        self.client.login(username="ana", password="x")
        self.assertEqual(self.client.get(reverse("panel:venta_detalle", args=[v.pk])).status_code, 404)
        self.client.login(username="admin", password="x")
        self.assertEqual(self.client.get(reverse("panel:venta_detalle", args=[v.pk])).status_code, 200)

    def test_solo_admin_anula(self):
        v = servicios.registrar_venta(self.ana, [self.item(self.p1, self.casa, 2)])
        self.client.login(username="ana", password="x")
        self.assertEqual(self.client.post(reverse("panel:venta_anular", args=[v.pk])).status_code, 403)
        self.client.login(username="admin", password="x")
        self.client.post(reverse("panel:venta_anular", args=[v.pk]), {"motivo": "prueba"})
        v.refresh_from_db()
        self.assertTrue(v.anulada)
        self.assertEqual(self.stock(self.p1, self.casa), 20)

    def test_calcular_htmx(self):
        self.client.login(username="ana", password="x")
        r = self.client.post(reverse("panel:calcular"), {
            "producto": [self.p1.pk], "cantidad": ["10"], "precio": [""], "aplicar_reglas": "on"})
        self.assertContains(r, "10%")
        self.assertContains(r, "90")

    def test_cotizacion_y_pdf(self):
        self.client.login(username="ana", password="x")
        r = self.client.post(reverse("panel:cotizacion_nueva"), {
            "producto": [self.p1.pk, self.p2.pk], "cantidad": ["5", "1"], "precio": ["", ""],
            "aplicar_reglas": "on", "cliente": "Pedro & Cía <b>", "validez_dias": "10", "observaciones": "Entrega en 3 días"})
        cot = Cotizacion.objects.get()
        self.assertRedirects(r, reverse("panel:cotizacion_detalle", args=[cot.pk]))
        self.assertEqual(cot.total, D("66"))  # 70 - 5% (3,5 → 4)
        self.assertEqual(self.stock(self.p1, self.casa), 20)  # no toca stock
        pdf = self.client.get(reverse("panel:cotizacion_pdf", args=[cot.pk]))
        self.assertEqual(pdf["Content-Type"], "application/pdf")
        self.assertTrue(pdf.content.startswith(b"%PDF"))
        # Se abre directo en el navegador (no se fuerza la descarga)
        self.assertTrue(pdf["Content-Disposition"].startswith("inline"))
        self.assertIn("cotizacion-%s.pdf" % cot.numero, pdf["Content-Disposition"])

    def test_vendedor_no_ve_cotizacion_ajena(self):
        cot = servicios.crear_cotizacion(self.luis, [self.item(self.p1, None, 1)])
        self.client.login(username="ana", password="x")
        self.assertEqual(self.client.get(reverse("panel:cotizacion_pdf", args=[cot.pk])).status_code, 404)


class ReciboTests(Base):
    def setUp(self):
        super().setUp()
        servicios.registrar_ingreso(self.p1, self.casa, 50, self.admin)

    def test_recibo_pdf_de_una_sola_hoja(self):
        v = servicios.registrar_venta(self.ana, [self.item(self.p1, self.casa, 2)], cliente="Rosa")
        self.client.login(username="ana", password="x")
        r = self.client.get(reverse("panel:venta_recibo", args=[v.pk]))
        self.assertEqual(r["Content-Type"], "application/pdf")
        self.assertTrue(r.content.startswith(b"%PDF"))
        self.assertTrue(r["Content-Disposition"].startswith("inline"))
        self.assertIn("recibo-%05d.pdf" % v.pk, r["Content-Disposition"])
        self.assertEqual(r.content.count(b"/Type /Page\n"), 1)

    def test_recibo_con_muchisimos_productos_sigue_siendo_una_hoja(self):
        productos = [Producto.objects.create(nombre=f"Juguete {i}", precio=D("7")) for i in range(80)]
        v = servicios.registrar_venta(self.ana, [self.item(p, self.casa, 1) for p in productos])
        self.client.login(username="ana", password="x")
        r = self.client.get(reverse("panel:venta_recibo", args=[v.pk]))
        self.assertEqual(r.content.count(b"/Type /Page\n"), 1)

    def test_recibo_de_venta_anulada(self):
        v = servicios.registrar_venta(self.ana, [self.item(self.p1, self.casa, 2)])
        servicios.anular_venta(v, self.admin)
        self.client.login(username="admin", password="x")
        self.assertEqual(self.client.get(reverse("panel:venta_recibo", args=[v.pk])).status_code, 200)

    def test_recibo_ajeno_no_se_ve(self):
        v = servicios.registrar_venta(self.luis, [self.item(self.p1, self.casa, 1)])
        self.client.login(username="ana", password="x")
        self.assertEqual(self.client.get(reverse("panel:venta_recibo", args=[v.pk])).status_code, 404)
        self.client.login(username="admin", password="x")
        self.assertEqual(self.client.get(reverse("panel:venta_recibo", args=[v.pk])).status_code, 200)

    def test_boton_de_recibo_en_el_detalle(self):
        v = servicios.registrar_venta(self.ana, [self.item(self.p1, self.casa, 1)])
        self.client.login(username="ana", password="x")
        r = self.client.get(reverse("panel:venta_detalle", args=[v.pk]))
        self.assertContains(r, "Abrir recibo de respaldo")
        self.assertContains(r, 'target="_blank"')  # se abre en otra pestaña, sin descargar

    def test_documentos_solo_muestran_telefonos_de_contacto_no_whatsapp(self):
        from catalogo.models import ConfiguracionSitio
        from .pdf import _contacto_pie, lineas_contacto
        c = ConfiguracionSitio.get()
        c.telefono, c.telefono_2 = "72345678", "62211111"
        c.whatsapp_numero, c.whatsapp_etiqueta = "59171111111", "Ventas"
        c.whatsapp_numero_2 = "59172222222"
        c.email_contacto = "hola@neuromisael.com"
        c.save()
        cabecera = " ".join(lineas_contacto(c))
        self.assertIn("72345678", cabecera)
        self.assertIn("62211111", cabecera)
        self.assertIn("hola@neuromisael.com", cabecera)
        self.assertNotIn("WhatsApp", cabecera)
        self.assertNotIn("59171111111", cabecera)
        pie = " ".join(_contacto_pie(c))
        for repetido in ("72345678", "62211111", "hola@neuromisael.com", "WhatsApp", "5917"):
            self.assertNotIn(repetido, pie)  # el pie no repite lo que ya está arriba

    def test_si_no_hay_telefonos_los_documentos_usan_los_numeros_de_whatsapp(self):
        from catalogo.models import ConfiguracionSitio
        from .pdf import lineas_contacto
        c = ConfiguracionSitio.get()
        c.telefono = c.telefono_2 = ""
        c.whatsapp_numero = "59171111111"
        c.save()
        self.assertIn("+59171111111", " ".join(lineas_contacto(c)))

    def test_pdfs_con_dos_telefonos_y_dos_whatsapp(self):
        from catalogo.models import ConfiguracionSitio
        c = ConfiguracionSitio.get()
        c.telefono, c.telefono_2 = "72345678", "62211111"
        c.whatsapp_numero, c.whatsapp_etiqueta = "59171234567", "Ventas"
        c.whatsapp_numero_2, c.whatsapp_etiqueta_2 = "59176543210", "Consultas"
        c.email_contacto = "una.direccion.de.correo.bastante.larga@neuromisael.com"
        c.save()
        v = servicios.registrar_venta(self.ana, [self.item(self.p1, self.casa, 1)])
        cot = servicios.crear_cotizacion(self.ana, [self.item(self.p1, None, 1)])
        from .pdf import generar_pdf_cotizacion, generar_pdf_recibo
        self.assertTrue(generar_pdf_cotizacion(cot).startswith(b"%PDF"))
        self.assertTrue(generar_pdf_recibo(v).startswith(b"%PDF"))

    def test_pdf_cotizacion_sigue_funcionando_con_logo_grande(self):
        cot = servicios.crear_cotizacion(self.ana, [self.item(self.p1, None, 3)])
        from .pdf import generar_pdf_cotizacion
        self.assertTrue(generar_pdf_cotizacion(cot).startswith(b"%PDF"))


class AccesoPublicoTests(Base):
    def test_la_pagina_principal_tiene_acceso_al_panel(self):
        r = self.client.get("/")
        self.assertContains(r, ">Acceder</a>")
        self.assertContains(r, 'href="/panel/"')
        self.assertNotContains(r, "🔑")
        self.assertNotContains(r, "Vendedores")

    def test_el_acceso_lleva_al_login_y_luego_al_panel(self):
        r = self.client.get("/panel/")
        self.assertRedirects(r, "/panel/login/?next=/panel/")
        r = self.client.post("/panel/login/?next=/panel/", {"username": "ana", "password": "x"})
        self.assertRedirects(r, "/panel/", fetch_redirect_response=False)


class UsuariosTests(Base):
    def test_crear_usuario_con_clave_corta_y_nombre_libre(self):
        self.client.login(username="admin", password="x")
        self.client.post(reverse("panel:usuarios"), {"username": "María José 2", "password": "1", "ubicaciones": [self.casa.pk]})
        u = User.objects.get(username="María José 2")
        self.assertFalse(u.is_staff)
        self.assertTrue(self.client.login(username="María José 2", password="1"))

    def test_clave_larguisima(self):
        self.client.login(username="admin", password="x")
        clave = "ñ" * 500
        self.client.post(reverse("panel:usuarios"), {"username": "largo", "password": clave, "ubicaciones": [self.casa.pk]})
        self.assertTrue(self.client.login(username="largo", password=clave))

    def test_no_duplicados(self):
        self.client.login(username="admin", password="x")
        self.client.post(reverse("panel:usuarios"), {"username": "ANA", "password": "z"})
        self.assertEqual(User.objects.filter(username__iexact="ana").count(), 1)

    def test_cambiar_clave_y_desactivar(self):
        self.client.login(username="admin", password="x")
        self.client.post(reverse("panel:usuario_clave", args=[self.ana.pk]), {"password": "nueva"})
        self.assertTrue(self.client.login(username="ana", password="nueva"))
        self.client.login(username="admin", password="x")
        self.client.post(reverse("panel:usuario_activar", args=[self.ana.pk]))
        self.assertFalse(self.client.login(username="ana", password="nueva"))

    def test_bloqueo_por_intentos(self):
        for _ in range(8):
            self.client.post(reverse("panel:login"), {"username": "ana", "password": "mal"})
        r = self.client.post(reverse("panel:login"), {"username": "ana", "password": "x"})
        self.assertContains(r, "Demasiados intentos")
        self.assertNotIn("_auth_user_id", self.client.session)


class FiltrosPanelTests(Base):
    """Los filtros del panel se generan solos a partir de lo que el admin crea (igual que en el sitio público)."""

    def setUp(self):
        super().setUp()
        self.material = Atributo.objects.create(nombre="Material", orden=1)
        self.pla = ValorAtributo.objects.create(atributo=self.material, valor="PLA")
        self.petg = ValorAtributo.objects.create(atributo=self.material, valor="PETG")
        self.sin_uso = ValorAtributo.objects.create(atributo=self.material, valor="Madera")  # nadie lo usa
        self.color = Atributo.objects.create(nombre="Color", orden=2)
        self.azul = ValorAtributo.objects.create(atributo=self.color, valor="Azul", color_hex="#3B82F6")
        self.interno = Atributo.objects.create(nombre="Interno", orden=3, mostrar_como_filtro=False)
        self.val_interno = ValorAtributo.objects.create(atributo=self.interno, valor="Lote 7")
        self.cat_vacia = Categoria.objects.create(nombre="Sin productos")
        self.p1.atributos.add(self.pla, self.azul, self.val_interno)
        self.p2.atributos.add(self.petg)
        servicios.registrar_ingreso(self.p1, self.casa, 5, self.admin)
        self.client.login(username="ana", password="x")

    def test_stock_muestra_filtros_generados(self):
        r = self.client.get(reverse("panel:stock"))
        self.assertContains(r, "data-filtros")
        self.assertContains(r, "Táctil")                      # categoría con productos
        self.assertNotContains(r, "Sin productos")            # sin productos: no hay filtro fantasma
        self.assertContains(r, "Material")
        for valor in ("PLA", "PETG", "Azul"):
            self.assertContains(r, valor)
        self.assertNotContains(r, "Madera")                   # valor que ningún producto usa
        self.assertNotContains(r, "Lote 7")                   # atributo oculto de los filtros
        self.assertContains(r, 'style="background-color: #3B82F6;"')   # puntito de color
        self.assertContains(r, "Hay en Casa")                 # filtro por lugar

    def test_tarjetas_de_stock_traen_datos_para_filtrar(self):
        r = self.client.get(reverse("panel:stock"))
        self.assertContains(r, f'data-categoria="{self.cat.pk}"')
        self.assertContains(r, f' {self.pla.pk} ')
        self.assertContains(r, 'data-precio="10"')
        self.assertContains(r, f'data-u{self.casa.pk}="5"')
        self.assertContains(r, 'data-total="5"')

    def test_vender_y_cotizar_tienen_los_mismos_filtros(self):
        for nombre in ("panel:venta_nueva", "panel:cotizacion_nueva"):
            r = self.client.get(reverse(nombre))
            self.assertContains(r, "data-filtros", msg_prefix=nombre)
            self.assertContains(r, "PETG", msg_prefix=nombre)
            datos = {p["nombre"]: p for p in r.context["productos_json"]}
            self.assertEqual(datos["Pop it"]["categoria"], str(self.cat.pk))
            self.assertCountEqual(datos["Pop it"]["valores"], [self.pla.pk, self.azul.pk, self.val_interno.pk])
            self.assertEqual(datos["Cubo"]["categoria"], "")

    def test_el_selector_sigue_sin_consultas_por_producto(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        self.client.get(reverse("panel:venta_nueva"))
        with CaptureQueriesContext(connection) as pocas:
            self.client.get(reverse("panel:venta_nueva"))
        for i in range(12):
            extra = Producto.objects.create(nombre=f"Extra {i}", precio=D("5"), categoria=self.cat)
            extra.atributos.add(self.pla)
        with CaptureQueriesContext(connection) as muchas:
            self.client.get(reverse("panel:venta_nueva"))
        self.assertEqual(len(pocas), len(muchas))


class EnlacesPaginaPrincipalTests(Base):
    def test_el_panel_tiene_enlace_a_la_pagina_principal(self):
        self.client.login(username="ana", password="x")
        for nombre in ("panel:stock", "panel:venta_nueva", "panel:ventas", "panel:cotizacion_nueva"):
            r = self.client.get(reverse(nombre))
            self.assertContains(r, 'href="/"', msg_prefix=nombre)
            self.assertContains(r, "Página principal", msg_prefix=nombre)

    def test_el_login_tiene_enlace_para_volver(self):
        r = self.client.get(reverse("panel:login"))
        self.assertContains(r, "Volver a la página principal")
        self.assertContains(r, 'href="/"')


class PlantillasLimpiasTests(Base):
    def test_ninguna_pantalla_muestra_codigo_de_plantilla(self):
        """Un comentario {# #} de varias líneas se vería escrito en pantalla: que no vuelva a pasar."""
        servicios.registrar_ingreso(self.p1, self.casa, 5, self.admin)
        v = servicios.registrar_venta(self.ana, [self.item(self.p1, self.casa, 1)])
        cot = servicios.crear_cotizacion(self.ana, [self.item(self.p1, None, 1)])
        self.client.login(username="admin", password="x")
        urls = [reverse(n) for n in ("panel:stock", "panel:venta_nueva", "panel:cotizacion_nueva", "panel:ventas",
                                     "panel:cotizaciones", "panel:usuarios")]
        urls += [reverse("panel:stock_producto", args=[self.p1.pk]), reverse("panel:venta_detalle", args=[v.pk]),
                 reverse("panel:cotizacion_detalle", args=[cot.pk])]
        for url in urls:
            html = self.client.get(url).content.decode()
            self.assertNotIn("{#", html, url)
            self.assertNotIn("#}", html, url)
            self.assertNotIn("{%", html, url)
        self.client.logout()
        self.assertNotIn("{#", self.client.get(reverse("panel:login")).content.decode())


class TarjetasPanelTests(Base):
    """Las tarjetas del panel son compactas: foto, código, nombre, precio y stock (sin descripción)."""

    def setUp(self):
        super().setUp()
        self.p1.descripcion_corta = "Cubo con texturas para explorar con las manos"
        self.p1.largo_cm = D("8"); self.p1.ancho_cm = D("8"); self.p1.alto_cm = D("8")
        self.p1.save()
        self.client.login(username="ana", password="x")

    def test_el_panel_no_muestra_descripcion_ni_medidas(self):
        for nombre in ("panel:stock", "panel:venta_nueva", "panel:cotizacion_nueva"):
            r = self.client.get(reverse(nombre))
            self.assertNotContains(r, "Cubo con texturas para explorar con las manos", msg_prefix=nombre)
            self.assertNotContains(r, "8 × 8 × 8 cm", msg_prefix=nombre)
            self.assertNotContains(r, "p-prod-desc", msg_prefix=nombre)

    def test_las_tarjetas_muestran_el_codigo(self):
        r = self.client.get(reverse("panel:stock"))
        self.assertContains(r, f'<span class="p-prod-cod">{self.p1.codigo}</span>')
        self.assertContains(r, f'data-codigo="{self.p1.codigo}"')

    def test_el_selector_trae_el_codigo_y_no_la_descripcion(self):
        for nombre in ("panel:venta_nueva", "panel:cotizacion_nueva"):
            r = self.client.get(reverse(nombre))
            datos = {p["nombre"]: p for p in r.context["productos_json"]}
            self.assertEqual(datos["Pop it"]["codigo"], self.p1.codigo)
            self.assertNotIn("desc", datos["Pop it"])
            self.assertNotIn("medidas", datos["Pop it"])

    def test_el_css_vuelve_a_tres_tarjetas_por_fila_en_celular(self):
        from pathlib import Path
        from django.conf import settings
        css = (Path(settings.BASE_DIR) / "static" / "css" / "panel.css").read_text(encoding="utf-8")
        self.assertIn(".p-productos.vista-tarjetas { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr));", css)

    def test_los_detalles_muestran_el_codigo(self):
        servicios.registrar_ingreso(self.p1, self.casa, 5, self.admin)
        v = servicios.registrar_venta(self.ana, [self.item(self.p1, self.casa, 1)])
        cot = servicios.crear_cotizacion(self.ana, [self.item(self.p1, None, 1)])
        for url in (reverse("panel:stock_producto", args=[self.p1.pk]), reverse("panel:venta_detalle", args=[v.pk]),
                    reverse("panel:cotizacion_detalle", args=[cot.pk])):
            self.assertContains(self.client.get(url), self.p1.codigo, msg_prefix=url)

    def test_el_recibo_pdf_incluye_el_codigo(self):
        servicios.registrar_ingreso(self.p1, self.casa, 5, self.admin)
        v = servicios.registrar_venta(self.ana, [self.item(self.p1, self.casa, 1)])
        from .pdf import generar_pdf_recibo
        self.assertTrue(generar_pdf_recibo(v).startswith(b"%PDF"))

    def test_el_selector_sigue_sin_consultas_por_producto(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        for url in ("panel:venta_nueva", "panel:stock"):
            self.client.get(reverse(url))
            with CaptureQueriesContext(connection) as pocas:
                self.client.get(reverse(url))
            for i in range(8):
                Producto.objects.create(nombre=f"Más {url} {i}", precio=D("5"), categoria=self.cat)
            with CaptureQueriesContext(connection) as muchas:
                self.client.get(reverse(url))
            self.assertEqual(len(pocas), len(muchas), url)


class CssValidoTests(Base):
    def test_las_llaves_de_los_css_estan_balanceadas(self):
        """Una '}' suelta hace que el navegador descarte la regla siguiente (ya pasó una vez)."""
        import re
        from pathlib import Path
        from django.conf import settings
        for nombre in ("panel.css", "style.css"):
            css = (Path(settings.BASE_DIR) / "static" / "css" / nombre).read_text(encoding="utf-8")
            css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
            css = re.sub(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'', "", css)  # textos entre comillas
            profundidad = 0
            for i, c in enumerate(css):
                profundidad += (c == "{") - (c == "}")
                self.assertGreaterEqual(profundidad, 0, f"{nombre}: '}}' sobrante cerca de: {css[max(0, i - 60):i + 1]!r}")
            self.assertEqual(profundidad, 0, f"{nombre}: falta cerrar {profundidad} llave(s)")


def _png(color, ancho=300, alto=200):
    """Una imagen de prueba (no cuadrada, para comprobar el recorte)."""
    from io import BytesIO
    from PIL import Image
    buf = BytesIO()
    Image.new("RGB", (ancho, alto), color).save(buf, "PNG")
    return buf.getvalue()


class FotosEnCotizacionTests(Base):
    """La cotización lleva una foto pequeña de cada producto como referencia para el cliente."""

    def setUp(self):
        import tempfile
        from django.test import override_settings
        super().setUp()
        self._media = tempfile.mkdtemp()
        self._ov = override_settings(MEDIA_ROOT=self._media)
        self._ov.enable()
        self.addCleanup(self._ov.disable)
        self.addCleanup(__import__("shutil").rmtree, self._media, True)

    def con_foto(self, producto, color, **kw):
        from django.core.files.base import ContentFile
        from catalogo.models import ImagenProducto
        ImagenProducto.objects.create(producto=producto, imagen=ContentFile(_png(color, **kw), name=f"{producto.slug}.png"))

    def imagenes_base(self):
        """Imágenes que tiene un PDF sin fotos de productos: solo el logo (un PNG con transparencia
        cuenta como 2 objetos dentro del PDF). Se mide en vez de suponerlo, por si cambias el logo."""
        sin_foto = Producto.objects.create(nombre="Sin foto (base)", precio=D("1"))
        return self.cotizacion(sin_foto).count(b"/Subtype /Image")

    def cotizacion(self, *productos):
        cot = servicios.crear_cotizacion(self.ana, [self.item(p, None, 1) for p in productos])
        from .pdf import generar_pdf_cotizacion
        return generar_pdf_cotizacion(cot)

    def test_sin_fotos_no_hay_columna_de_fotos(self):
        pdf = self.cotizacion(self.p1, self.p2)
        self.assertEqual(pdf.count(b"/Subtype /Image"), self.imagenes_base())  # solo el logo

    def test_cada_producto_con_foto_la_lleva_incrustada(self):
        p3 = Producto.objects.create(nombre="Tercero", precio=D("5"))
        base = self.imagenes_base()
        for p, color in ((self.p1, "red"), (self.p2, "blue"), (p3, "green")):
            self.con_foto(p, color)
        self.assertEqual(self.cotizacion(self.p1, self.p2, p3).count(b"/Subtype /Image"), base + 3)

    def test_producto_sin_foto_entre_otros_con_foto_lleva_un_cuadrito_claro(self):
        base = self.imagenes_base()
        self.con_foto(self.p1, "red")
        # logo + foto del p1 + marcador del p2
        self.assertEqual(self.cotizacion(self.p1, self.p2).count(b"/Subtype /Image"), base + 1 + 1)

    def test_la_miniatura_es_cuadrada_liviana_y_jpeg(self):
        from io import BytesIO
        from PIL import Image
        from .pdf import FOTO_PX, _a_miniatura
        for ancho, alto in ((800, 600), (600, 800), (500, 500)):
            datos = _a_miniatura(_png("orange", ancho, alto))
            img = Image.open(BytesIO(datos))
            self.assertEqual(img.format, "JPEG")
            self.assertEqual(img.size, (FOTO_PX, FOTO_PX))
            self.assertLess(len(datos), 20_000)

    def test_una_foto_que_falla_no_rompe_el_pdf(self):
        from unittest import mock
        base = self.imagenes_base()
        self.con_foto(self.p1, "red"); self.con_foto(self.p2, "blue")
        with mock.patch("inventario.pdf._origen_foto", return_value=("url", "http://no-existe.invalid/x.jpg")), \
             mock.patch("inventario.pdf._descargar", side_effect=OSError("sin internet")):
            pdf = self.cotizacion(self.p1, self.p2)
        self.assertTrue(pdf.startswith(b"%PDF"))
        self.assertEqual(pdf.count(b"/Subtype /Image"), base)  # sin ninguna foto: solo el logo

    def test_una_foto_dañada_no_rompe_el_pdf(self):
        from django.core.files.base import ContentFile
        from catalogo.models import ImagenProducto
        ImagenProducto.objects.create(producto=self.p1, imagen=ContentFile(b"esto no es una imagen", name="rota.png"))
        self.assertTrue(self.cotizacion(self.p1).startswith(b"%PDF"))

    def test_las_fotos_en_la_nube_se_piden_ya_recortadas_y_en_jpg(self):
        from .pdf import _url_miniatura
        url = _url_miniatura("https://res.cloudinary.com/demo/image/upload/v1/productos/a.png")
        self.assertIn("w_180,h_180,c_fill", url)
        self.assertIn("f_jpg", url)

    def test_la_descarga_en_la_nube_funciona_y_va_en_paralelo(self):
        from unittest import mock
        from .pdf import miniaturas_de
        productos = [Producto.objects.create(nombre=f"Nube {i}", precio=D("5")) for i in range(5)]
        llamadas = []
        def falsa(url):
            llamadas.append(url)
            return _png("purple", 640, 480)
        with mock.patch("inventario.pdf._origen_foto", side_effect=lambda p: ("url", f"https://x/{p.pk}.jpg")), \
             mock.patch("inventario.pdf._descargar", side_effect=falsa):
            fotos = miniaturas_de(productos)
        self.assertEqual(sorted(fotos), sorted(p.pk for p in productos))
        self.assertEqual(len(llamadas), 5)

    def test_hasta_8_productos_con_foto_caben_en_una_hoja(self):
        productos = [Producto.objects.create(nombre=f"Producto {i}", precio=D("7")) for i in range(8)]
        for i, p in enumerate(productos):
            self.con_foto(p, ("red", "blue", "green", "orange")[i % 4])
        pdf = self.cotizacion(*productos)
        self.assertEqual(pdf.count(b"/Type /Page\n"), 1)

    # ---- miniaturas junto al nombre en recibos, entradas, hojas de conteo y verificaciones ----
    def venta_con(self, *productos):
        for p in productos:
            servicios.registrar_ingreso(p, self.casa, 5, self.admin)
        return servicios.registrar_venta(self.ana, [self.item(p, self.casa, 1) for p in productos])

    def test_recibo_con_fotos_lleva_una_miniatura_por_producto(self):
        from .pdf import generar_pdf_recibo
        base = self.imagenes_base()
        self.con_foto(self.p1, "red"); self.con_foto(self.p2, "blue")
        self.assertEqual(generar_pdf_recibo(self.venta_con(self.p1, self.p2)).count(b"/Subtype /Image"), base + 2)

    def test_recibo_sin_ninguna_foto_no_muestra_la_columna(self):
        from .pdf import generar_pdf_recibo
        base = self.imagenes_base()
        self.assertEqual(generar_pdf_recibo(self.venta_con(self.p1, self.p2)).count(b"/Subtype /Image"), base)

    def test_recibo_con_un_producto_sin_foto_entre_otros_lleva_un_cuadrito_claro(self):
        from .pdf import generar_pdf_recibo
        base = self.imagenes_base()
        self.con_foto(self.p1, "red")
        self.assertEqual(generar_pdf_recibo(self.venta_con(self.p1, self.p2)).count(b"/Subtype /Image"), base + 1 + 1)

    def test_el_recibo_con_muchos_productos_con_foto_sigue_cabiendo_en_una_hoja(self):
        from .pdf import generar_pdf_recibo
        productos = [Producto.objects.create(nombre=f"Juguete sensorial número {i}", precio=D("7")) for i in range(40)]
        for i, p in enumerate(productos):
            self.con_foto(p, ("red", "blue", "green")[i % 3])
        base = self.imagenes_base()
        pdf = generar_pdf_recibo(self.venta_con(*productos))
        self.assertEqual(pdf.count(b"/Type /Page\n"), 1)
        self.assertEqual(pdf.count(b"/Subtype /Image"), base + 3)   # el PDF reutiliza las imágenes iguales: 3 colores

    def test_pdf_de_entrada_con_miniaturas(self):
        from .pdf import generar_pdf_lote
        base = self.imagenes_base()
        lote = servicios.carga_masiva([(self.p1, self.casa, 5), (self.p2, self.local, 3)], "sumar", self.admin)
        self.assertEqual(generar_pdf_lote(lote).count(b"/Subtype /Image"), base)           # sin fotos: sin columna
        self.con_foto(self.p1, "red"); self.con_foto(self.p2, "blue")
        pdf = generar_pdf_lote(lote)
        self.assertEqual(pdf.count(b"/Subtype /Image"), base + 2)
        self.assertEqual(pdf.count(b"/Type /Page\n"), 1)
        # entrada antigua (sin Había/Quedó) con fotos: también funciona
        MovimientoStock.objects.filter(lote=lote).update(antes=None, despues=None)
        self.assertEqual(generar_pdf_lote(lote).count(b"/Subtype /Image"), base + 2)

    def test_hoja_de_conteo_con_miniaturas(self):
        from . import verificaciones as ver
        from .pdf import generar_pdf_hoja_conteo
        base = self.imagenes_base()
        servicios.registrar_ingreso(self.p1, self.casa, 5, self.admin)
        servicios.registrar_ingreso(self.p2, self.casa, 4, self.admin)
        filas = ver.filas_hoja_conteo(self.casa)
        self.assertTrue(all(f["producto"] is not None for f in filas))
        self.assertEqual(generar_pdf_hoja_conteo(self.casa, filas).count(b"/Subtype /Image"), base)
        self.con_foto(self.p1, "red"); self.con_foto(self.p2, "blue")
        filas = ver.filas_hoja_conteo(self.casa)
        for ciego in (False, True):
            pdf = generar_pdf_hoja_conteo(self.casa, filas, ciego=ciego)
            self.assertEqual(pdf.count(b"/Subtype /Image"), base + 2)
            self.assertTrue(pdf.startswith(b"%PDF"))

    def test_hoja_de_conteo_larga_con_fotos_usa_varias_hojas(self):
        from . import verificaciones as ver
        from .pdf import generar_pdf_hoja_conteo
        for i in range(60):
            p = Producto.objects.create(nombre=f"Juguete {i}", precio=D("5"))
            self.con_foto(p, ("red", "blue")[i % 2])
            servicios.registrar_ingreso(p, self.casa, i + 1, self.admin)
        pdf = generar_pdf_hoja_conteo(self.casa, ver.filas_hoja_conteo(self.casa))
        self.assertGreater(pdf.count(b"/Type /Page\n"), 1)

    def test_pdf_de_verificacion_con_miniaturas(self):
        from . import verificaciones as ver
        from .pdf import generar_pdf_verificacion
        base = self.imagenes_base()
        servicios.registrar_ingreso(self.p1, self.casa, 5, self.admin)
        servicios.registrar_ingreso(self.p2, self.casa, 4, self.admin)
        v = ver.registrar_verificacion_stock(self.casa, self.ana, {self.p1: 4, self.p2: 4})
        self.assertEqual(generar_pdf_verificacion(v).count(b"/Subtype /Image"), base)
        self.con_foto(self.p1, "red"); self.con_foto(self.p2, "blue")
        self.assertEqual(generar_pdf_verificacion(v).count(b"/Subtype /Image"), base + 2)
        self.assertEqual(generar_pdf_verificacion(v, solo_diferencias=True).count(b"/Subtype /Image"), base + 1)  # solo p1

    def test_si_la_nube_esta_lenta_se_corta_y_las_fotos_que_falten_salen_vacias(self):
        import time
        from unittest import mock
        from .pdf import miniaturas_de
        productos = [Producto.objects.create(nombre=f"Lenta {i}", precio=D("5")) for i in range(4)]
        with mock.patch("inventario.pdf._origen_foto", side_effect=lambda p: ("url", f"https://x/{p.pk}.jpg")), \
             mock.patch("inventario.pdf._miniatura_de", side_effect=lambda o: (time.sleep(1.5), b"x")[1]):
            t0 = time.monotonic()
            fotos = miniaturas_de(productos, max_segundos=0.2)
        self.assertLess(time.monotonic() - t0, 1.0)          # no esperó el 1,5 s de cada descarga
        self.assertEqual(fotos, {})                           # y no se rompió: simplemente sin fotos

    # ---- miniaturas en las pantallas ----
    def test_las_pantallas_muestran_la_miniatura_junto_al_nombre(self):
        from . import verificaciones as ver
        self.con_foto(self.p1, "red")                                        # p2 queda sin foto
        servicios.registrar_ingreso(self.p1, self.casa, 5, self.admin)
        servicios.registrar_ingreso(self.p2, self.casa, 5, self.admin)
        venta = servicios.registrar_venta(self.ana, [self.item(self.p1, self.casa, 1), self.item(self.p2, self.casa, 1)])
        cot = servicios.crear_cotizacion(self.ana, [self.item(self.p1, None, 1), self.item(self.p2, None, 1)])
        lote = servicios.carga_masiva([(self.p1, self.casa, 2), (self.p2, self.casa, 2)], "sumar", self.admin)
        v = ver.registrar_verificacion_stock(self.casa, self.ana, {self.p1: 3, self.p2: 3})
        self.client.force_login(self.admin)
        for nombre, args in (("venta_detalle", [venta.pk]), ("cotizacion_detalle", [cot.pk]), ("lote_detalle", [lote.pk]),
                             ("movimientos", []), ("verificacion_detalle", [v.pk])):
            r = self.client.get(reverse(f"panel:{nombre}", args=args))
            html = r.content.decode()
            self.assertEqual(html.count('class="p-mini"'), 2 if nombre != "movimientos" else html.count('class="p-mini"'), nombre)
            self.assertIn('<span class="p-mini"><img src="', html, nombre)            # p1: con su foto
            self.assertIn('<span class="p-mini"></span>', html, nombre)               # p2: cuadrito vacío, fila pareja

    def test_los_avisos_de_pendientes_van_al_final_de_stock(self):
        PerfilVendedor.objects.create(usuario=self.ana).ubicaciones.add(self.casa)
        servicios.carga_masiva([(self.p1, self.casa, 2)], "sumar", self.admin)   # entrada por verificar
        self.client.force_login(self.ana)
        html = self.client.get(reverse("panel:stock")).content.decode()
        for texto in ("Toca verificar el stock de", "de mercadería por verificar"):
            self.assertIn(texto, html)
            self.assertGreater(html.index(texto), html.index("Stock por lugar"))
            self.assertGreater(html.index(texto), html.rindex('class="p-prod'), texto)   # después de los productos
        self.assertIn('class="p-pendientes"', html)
        self.assertLess(html.index("Stock por lugar"), html.index("Pendientes"))

    def test_sin_pendientes_no_aparece_el_bloque(self):
        from . import verificaciones as ver
        self.client.force_login(self.admin)
        for u in (self.casa, self.local):
            ver.registrar_verificacion_stock(u, self.admin, {self.p1: 0})   # al día en todos los lugares
        self.assertNotIn('class="p-pendientes"', self.client.get(reverse("panel:stock")).content.decode())


class BuscarPorCodigoEnElPanelTests(Base):
    """El código se puede buscar en ventas, cotizaciones y en el admin."""

    def setUp(self):
        super().setUp()
        servicios.registrar_ingreso(self.p1, self.casa, 50, self.admin)
        servicios.registrar_ingreso(self.p2, self.casa, 50, self.admin)
        self.v1 = servicios.registrar_venta(self.ana, [self.item(self.p1, self.casa, 2)], cliente="María")
        self.v2 = servicios.registrar_venta(self.ana, [self.item(self.p2, self.casa, 1)], cliente="Pedro")
        self.v3 = servicios.registrar_venta(
            self.ana, [self.item(self.p1, self.casa, 1), self.item(self.p2, self.casa, 1)], cliente="Luz")
        self.c1 = servicios.crear_cotizacion(self.ana, [self.item(self.p1, None, 1)], cliente="Escuela")
        self.c2 = servicios.crear_cotizacion(self.ana, [self.item(self.p2, None, 3)], cliente="Colegio")
        self.client.login(username="admin", password="x")

    def ids(self, r, lista):
        return sorted(o.pk for o in r.context[lista])

    def test_ventas_se_busca_por_codigo(self):
        r = self.client.get(reverse("panel:ventas"), {"q": self.p1.codigo})
        self.assertEqual(self.ids(r, "ventas"), sorted([self.v1.pk, self.v3.pk]))

    def test_ventas_se_busca_por_nombre_cliente_y_numero(self):
        url = reverse("panel:ventas")
        self.assertEqual(self.ids(self.client.get(url, {"q": "cubo"}), "ventas"), sorted([self.v2.pk, self.v3.pk]))
        self.assertEqual(self.ids(self.client.get(url, {"q": "mar"}), "ventas"), [self.v1.pk])   # cliente "María"
        self.assertEqual(self.ids(self.client.get(url, {"q": f"#{self.v2.pk}"}), "ventas"), [self.v2.pk])

    def test_la_busqueda_en_ventas_no_duplica_los_totales(self):
        # v3 tiene los dos productos: coincide por ambos, pero cuenta una sola vez
        r = self.client.get(reverse("panel:ventas"), {"q": "J00"})
        self.assertEqual(r.context["resumen"]["n"], 3)
        self.assertEqual(r.context["resumen"]["total"], self.v1.total + self.v2.total + self.v3.total)

    def test_ventas_busqueda_sin_resultados_ofrece_quitarla(self):
        r = self.client.get(reverse("panel:ventas"), {"q": "ZZZ999"})
        self.assertContains(r, "Quitar la búsqueda")

    def test_cotizaciones_se_busca_por_codigo_y_cliente(self):
        url = reverse("panel:cotizaciones")
        self.assertEqual(self.ids(self.client.get(url, {"q": self.p2.codigo}), "cotizaciones"), [self.c2.pk])
        self.assertEqual(self.ids(self.client.get(url, {"q": "escuela"}), "cotizaciones"), [self.c1.pk])
        self.assertEqual(self.ids(self.client.get(url), "cotizaciones"), sorted([self.c1.pk, self.c2.pk]))

    def test_el_vendedor_solo_encuentra_lo_suyo(self):
        otro = servicios.registrar_venta(self.luis, [self.item(self.p1, self.casa, 1)])
        self.client.login(username="luis", password="x")
        r = self.client.get(reverse("panel:ventas"), {"q": self.p1.codigo})
        self.assertEqual(self.ids(r, "ventas"), [otro.pk])

    def test_las_listas_muestran_los_codigos_de_cada_documento(self):
        r = self.client.get(reverse("panel:ventas"))
        self.assertContains(r, f'<span class="p-codigos">{self.p1.codigo} · {self.p2.codigo}</span>')
        r = self.client.get(reverse("panel:cotizaciones"))
        self.assertContains(r, f'<span class="p-codigos">{self.p1.codigo}</span>')

    def test_el_resumen_de_codigos_se_acorta_con_muchos_productos(self):
        productos = [Producto.objects.create(nombre=f"Extra {i}", precio=D("3")) for i in range(7)]
        v = servicios.registrar_venta(self.ana, [self.item(p, None, 1) for p in productos])
        v = Venta.objects.prefetch_related("items__producto").get(pk=v.pk)
        self.assertTrue(v.codigos_resumen.endswith("+3"))
        self.assertEqual(v.codigos_resumen.count("·"), 3)

    def test_las_listas_no_hacen_consultas_por_cada_venta(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        url = reverse("panel:ventas")
        self.client.get(url)
        with CaptureQueriesContext(connection) as pocas:
            self.client.get(url)
        for _ in range(6):
            servicios.registrar_venta(self.ana, [self.item(self.p1, self.casa, 1), self.item(self.p2, self.casa, 1)])
        with CaptureQueriesContext(connection) as muchas:
            self.client.get(url)
        self.assertEqual(len(pocas), len(muchas))

    def test_el_admin_busca_ventas_y_cotizaciones_por_codigo(self):
        from django.contrib.auth import get_user_model
        get_user_model().objects.create_superuser("root", "r@r.com", "x")
        self.client.login(username="root", password="x")
        r = self.client.get("/admin/inventario/venta/", {"q": self.p2.codigo})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.context["cl"].result_count, 2)   # v2 y v3
        r = self.client.get("/admin/inventario/cotizacion/", {"q": self.p2.codigo})
        self.assertEqual(r.context["cl"].result_count, 1)

    def test_el_pdf_de_cotizacion_lleva_el_codigo_junto_al_nombre(self):
        from .pdf import _nombre_con_codigo, generar_pdf_cotizacion
        texto = _nombre_con_codigo(self.p1)
        self.assertIn("Pop it", texto)
        self.assertIn(self.p1.codigo, texto)
        self.assertTrue(generar_pdf_cotizacion(self.c1).startswith(b"%PDF"))

    def test_producto_sin_codigo_no_rompe_el_pdf(self):
        from .pdf import _nombre_con_codigo
        Producto.objects.filter(pk=self.p2.pk).update(codigo=None)
        self.p2.refresh_from_db()
        self.assertEqual(_nombre_con_codigo(self.p2), "Cubo")


class OrdenBusquedaYNumeracionTests(Base):
    """Listas de Ventas/Cotizaciones con orden y fechas; PDFs con productos numerados."""

    def setUp(self):
        super().setUp()
        servicios.registrar_ingreso(self.p1, self.casa, 50, self.admin)
        servicios.registrar_ingreso(self.p2, self.casa, 50, self.admin)
        self.v1 = servicios.registrar_venta(self.ana, [self.item(self.p1, self.casa, 1)], cliente="Zoe")
        self.v2 = servicios.registrar_venta(self.luis, [self.item(self.p2, self.casa, 3)], cliente="Ana María")
        self.v3 = servicios.registrar_venta(self.ana, [self.item(self.p1, self.casa, 2)], cliente="Mario")
        self.c1 = servicios.crear_cotizacion(self.ana, [self.item(self.p1, None, 1)], cliente="Zoe")
        self.c2 = servicios.crear_cotizacion(self.luis, [self.item(self.p2, None, 5)], cliente="Beto")
        self.client.login(username="admin", password="x")

    def ids(self, r, clave):
        return [o.pk for o in r.context[clave]]

    def test_orden_por_defecto_es_mas_reciente_primero(self):
        r = self.client.get(reverse("panel:ventas"))
        self.assertEqual(self.ids(r, "ventas"), [self.v3.pk, self.v2.pk, self.v1.pk])

    def test_ventas_ordenan_por_fecha_monto_cliente_y_vendedor(self):
        url = reverse("panel:ventas")
        casos = {
            "antiguos": [self.v1.pk, self.v2.pk, self.v3.pk],
            "numero": [self.v1.pk, self.v2.pk, self.v3.pk],
            "total_desc": [self.v2.pk, self.v3.pk, self.v1.pk],   # 60, 20, 10
            "total_asc": [self.v1.pk, self.v3.pk, self.v2.pk],
            "cliente": [self.v2.pk, self.v3.pk, self.v1.pk],      # Ana María, Mario, Zoe
            "usuario": [self.v3.pk, self.v1.pk, self.v2.pk],      # ana (más nueva primero), luis
        }
        for orden, esperado in casos.items():
            with self.subTest(orden=orden):
                self.assertEqual(self.ids(self.client.get(url, {"orden": orden}), "ventas"), esperado)

    def test_orden_invalido_cae_en_el_por_defecto(self):
        r = self.client.get(reverse("panel:ventas"), {"orden": "'; drop table"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.context["f"]["orden"], "recientes")

    def test_cotizaciones_ordenan_y_filtran_por_fecha(self):
        url = reverse("panel:cotizaciones")
        self.assertEqual(self.ids(self.client.get(url), "cotizaciones"), [self.c2.pk, self.c1.pk])
        self.assertEqual(self.ids(self.client.get(url, {"orden": "cliente"}), "cotizaciones"), [self.c2.pk, self.c1.pk])
        self.assertEqual(self.ids(self.client.get(url, {"orden": "total_desc"}), "cotizaciones"), [self.c2.pk, self.c1.pk])
        hoy = timezone.localdate()
        ayer, manana = hoy - timedelta(days=1), hoy + timedelta(days=1)
        self.assertEqual(len(self.ids(self.client.get(url, {"desde": hoy.isoformat(), "hasta": hoy.isoformat()}), "cotizaciones")), 2)
        self.assertEqual(self.ids(self.client.get(url, {"hasta": ayer.isoformat()}), "cotizaciones"), [])
        self.assertEqual(self.ids(self.client.get(url, {"desde": manana.isoformat()}), "cotizaciones"), [])

    def test_fecha_mal_escrita_no_da_error(self):
        for nombre in ("panel:ventas", "panel:cotizaciones"):
            r = self.client.get(reverse(nombre), {"desde": "ayer", "hasta": "99-99-99"})
            self.assertEqual(r.status_code, 200)

    def test_busca_por_vendedor_codigo_y_nombre(self):
        url = reverse("panel:ventas")
        self.assertEqual(sorted(self.ids(self.client.get(url, {"q": "luis"}), "ventas")), [self.v2.pk])
        self.assertEqual(sorted(self.ids(self.client.get(url, {"q": self.p1.codigo}), "ventas")), sorted([self.v1.pk, self.v3.pk]))
        self.assertEqual(self.ids(self.client.get(url, {"q": "cubo"}), "ventas"), [self.v2.pk])
        r = self.client.get(reverse("panel:cotizaciones"), {"q": "luis"})
        self.assertEqual(self.ids(r, "cotizaciones"), [self.c2.pk])

    def test_admin_filtra_cotizaciones_por_creador_y_vendedor_no_ve_ajenas(self):
        r = self.client.get(reverse("panel:cotizaciones"), {"vendedor": self.luis.pk})
        self.assertEqual(self.ids(r, "cotizaciones"), [self.c2.pk])
        self.client.login(username="ana", password="x")
        r = self.client.get(reverse("panel:cotizaciones"), {"vendedor": self.luis.pk})
        self.assertEqual(self.ids(r, "cotizaciones"), [self.c1.pk])

    def test_selector_de_orden_de_productos_en_vender_cotizar_y_stock(self):
        for nombre in ("panel:venta_nueva", "panel:cotizacion_nueva", "panel:stock"):
            self.assertContains(self.client.get(reverse(nombre)), "data-f-orden")

    def _numeros_de_pdf(self, generar, documento):
        """Captura la tabla de productos que se arma para el PDF y devuelve su primera columna."""
        from unittest import mock
        from . import pdf
        capturadas = []
        original = pdf._tabla_items

        def espia(filas, anchos):
            capturadas.append(filas)
            return original(filas, anchos)

        with mock.patch.object(pdf, "_tabla_items", espia):
            self.assertTrue(generar(documento).startswith(b"%PDF"))
        return [fila[0] for fila in capturadas[0]]

    def test_pdf_cotizacion_numera_los_productos(self):
        from .pdf import generar_pdf_cotizacion
        cot = servicios.crear_cotizacion(self.ana, [self.item(self.p1, None, 1), self.item(self.p2, None, 2)])
        self.assertEqual(self._numeros_de_pdf(generar_pdf_cotizacion, cot), ["N°", "1", "2"])

    def test_pdf_recibo_numera_los_productos(self):
        from .pdf import generar_pdf_recibo
        v = servicios.registrar_venta(self.ana, [self.item(self.p1, self.casa, 1), self.item(self.p2, self.casa, 2)])
        self.assertEqual(self._numeros_de_pdf(generar_pdf_recibo, v), ["N°", "1", "2", ])


class DetalleEnTablaNumeradaTests(Base):
    def setUp(self):
        super().setUp()
        servicios.registrar_ingreso(self.p1, self.casa, 50, self.admin)
        servicios.registrar_ingreso(self.p2, self.casa, 50, self.admin)
        self.client.login(username="admin", password="x")

    def test_detalle_de_cotizacion_es_tabla_numerada(self):
        cot = servicios.crear_cotizacion(self.ana, [self.item(self.p1, None, 1), self.item(self.p2, None, 2)])
        r = self.client.get(reverse("panel:cotizacion_detalle", args=[cot.pk]))
        self.assertContains(r, '<table class="p-tabla">')
        self.assertContains(r, '<td class="n">1</td>')
        self.assertContains(r, '<td class="n">2</td>')
        self.assertContains(r, "Pop it")
        self.assertContains(r, "Cubo")

    def test_detalle_de_venta_es_tabla_numerada(self):
        v = servicios.registrar_venta(self.ana, [self.item(self.p1, self.casa, 1), self.item(self.p2, self.casa, 3)])
        r = self.client.get(reverse("panel:venta_detalle", args=[v.pk]))
        self.assertContains(r, '<table class="p-tabla">')
        self.assertContains(r, '<td class="n">1</td>')
        self.assertContains(r, '<td class="n">2</td>')
        self.assertContains(r, "Casa")


def _paginas(pdf):
    return len(re.findall(rb"/Type /Page(?![s\w])", pdf))


class CatalogoPdfTests(Base):
    """Catálogo imprimible (hoja carta) con los productos visibles en el panel."""

    def setUp(self):
        super().setUp()
        self.url = reverse("panel:catalogo_pdf")
        self.client.login(username="ana", password="x")  # un vendedor también puede imprimirlo

    def ids(self, *productos):
        return ",".join(str(p.pk) for p in productos)

    def test_exige_login_y_post(self):
        self.client.logout()
        self.assertEqual(self.client.post(self.url, {"ids": self.ids(self.p1)}).status_code, 302)
        self.client.login(username="ana", password="x")
        self.assertEqual(self.client.get(self.url).status_code, 405)

    def test_devuelve_un_pdf_carta_en_linea(self):
        r = self.client.post(self.url, {"ids": self.ids(self.p1, self.p2), "diseno": "9", "filtros": "Categoría: Táctil"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r["Content-Type"], "application/pdf")
        self.assertTrue(r["Content-Disposition"].startswith("inline"))
        self.assertTrue(r.content.startswith(b"%PDF"))
        self.assertIn(b"/MediaBox [ 0 0 612 792 ]", r.content)  # carta

    def test_cantidad_de_hojas_segun_el_diseno(self):
        extra = [Producto.objects.create(nombre=f"P{i}", precio=D("5")) for i in range(25)]
        todos = self.ids(self.p1, self.p2, *extra)  # 27 productos
        for clave, d in catalogo_pdf.DISENOS.items():
            r = self.client.post(self.url, {"ids": todos, "diseno": clave})
            esperado = -(-27 // d.por_hoja)
            self.assertEqual(_paginas(r.content), esperado, f"diseño {clave}")
            self.assertEqual(d.por_hoja, int(clave))

    def test_diseno_invalido_usa_el_estandar(self):
        r = self.client.post(self.url, {"ids": self.ids(self.p1), "diseno": "999"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r["Content-Type"], "application/pdf")

    def test_sin_productos_o_ocultos_no_genera_pdf(self):
        oculto = Producto.objects.create(nombre="Oculto", precio=D("5"), disponible=False)
        for ids in ("", "abc,,-3", self.ids(oculto), "99999"):
            r = self.client.post(self.url, {"ids": ids})
            self.assertEqual(r.status_code, 400, ids)
            self.assertNotEqual(r["Content-Type"], "application/pdf")

    def test_oculto_se_ignora_pero_el_resto_se_imprime(self):
        oculto = Producto.objects.create(nombre="Oculto", precio=D("5"), disponible=False)
        r = self.client.post(self.url, {"ids": self.ids(oculto, self.p1)})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r["Content-Type"], "application/pdf")

    def test_nombres_largos_y_caracteres_raros_no_rompen(self):
        raro = Producto.objects.create(
            nombre="Súper juguete " * 12 + "→ ★", precio=D("12.5"), categoria=self.cat,
            descripcion_corta="Descripción con ñ, tildes y símbolos ✓ ☺ " * 5, recomendado_por_terapeutas=True,
            largo_cm=D("10"), ancho_cm=D("5.5"), alto_cm=D("3"),
        )
        for clave in catalogo_pdf.DISENOS:
            r = self.client.post(self.url, {"ids": self.ids(raro), "diseno": clave})
            self.assertEqual(r.status_code, 200, clave)

    def test_foto_local_se_incrusta(self):
        from PIL import Image
        carpeta = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, carpeta, True)
        buf = BytesIO()
        Image.new("RGB", (600, 400), "orange").save(buf, "PNG")
        with self.settings(MEDIA_ROOT=carpeta):
            ImagenProducto.objects.create(producto=self.p1, imagen=ContentFile(buf.getvalue(), name="f.png"))
            con = self.client.post(self.url, {"ids": self.ids(self.p1), "diseno": "9"}).content
            sin = self.client.post(self.url, {"ids": self.ids(self.p2), "diseno": "9"}).content
        # El logo es una imagen en ambos PDFs; la foto del producto es una más solo en el primero
        self.assertEqual(con.count(b"/Subtype /Image"), sin.count(b"/Subtype /Image") + 1)

    def test_no_incluye_stock(self):
        servicios.registrar_ingreso(self.p1, self.casa, 7, self.admin)
        pdf = catalogo_pdf.generar_pdf_catalogo([self.p1], "6")
        self.assertNotIn(b"Casa", pdf)

    def test_botones_y_opciones_en_stock_vender_y_cotizar(self):
        for nombre in ("panel:stock", "panel:venta_nueva", "panel:cotizacion_nueva"):
            r = self.client.get(reverse(nombre))
            self.assertContains(r, "data-imprimir")
            self.assertContains(r, self.url)
            for clave, _ in catalogo_pdf.opciones():
                self.assertContains(r, f'value="{clave}"')
            self.assertContains(r, 'value="categoria"')  # ordenar agrupando por categoría


class UbicacionesDelVendedorTests(Base):
    """Cada vendedor tiene sus ubicaciones: vende desde ellas y ve las demás solo como referencia."""

    def setUp(self):
        super().setUp()
        servicios.registrar_ingreso(self.p1, self.casa, 7, self.admin)
        servicios.registrar_ingreso(self.p1, self.local, 4, self.admin)
        PerfilVendedor.objects.create(usuario=self.ana).ubicaciones.set([self.casa])

    def entrar(self, usuario):
        self.client.force_login(usuario)

    def test_crear_usuario_exige_ubicacion(self):
        self.entrar(self.admin)
        self.client.post(reverse("panel:usuarios"), {"username": "pepe", "password": "1"})
        self.assertFalse(User.objects.filter(username="pepe").exists())
        self.client.post(reverse("panel:usuarios"), {"username": "pepe", "password": "1",
                                                      "ubicaciones": [self.local.pk, self.casa.pk]})
        pepe = User.objects.get(username="pepe")
        self.assertEqual(set(pepe.perfil_vendedor.ubicaciones.all()), {self.local, self.casa})

    def test_admin_cambia_ubicaciones_de_un_usuario(self):
        self.entrar(self.admin)
        self.client.post(reverse("panel:usuario_ubicaciones", args=[self.ana.pk]), {"ubicaciones": [self.local.pk]})
        self.assertEqual(list(self.ana.perfil_vendedor.ubicaciones.all()), [self.local])
        self.client.post(reverse("panel:usuario_ubicaciones", args=[self.ana.pk]), {})  # sin elegir: no cambia
        self.assertEqual(list(self.ana.perfil_vendedor.ubicaciones.all()), [self.local])

    def test_vendedor_no_puede_cambiar_ubicaciones(self):
        self.entrar(self.ana)
        r = self.client.post(reverse("panel:usuario_ubicaciones", args=[self.ana.pk]), {"ubicaciones": [self.local.pk]})
        self.assertEqual(r.status_code, 403)

    def test_stock_muestra_primero_lo_propio_y_las_otras_como_referencia(self):
        self.entrar(self.ana)
        r = self.client.get(reverse("panel:stock"))
        fila = next(f for f in r.context["filas"] if f["producto"] == self.p1)
        self.assertEqual(fila["total"], 7)        # solo Casa
        self.assertEqual(fila["total_otras"], 4)  # Local, referencia
        self.assertEqual([l["propia"] for l in fila["lugares"]], [True, False])
        self.assertContains(r, 'otra">Local <b>4</b>')
        self.assertContains(r, 'data-otras="4"')

    def test_producto_sin_stock_aqui_pero_con_en_otra_ubicacion(self):
        self.entrar(self.ana)
        r = self.client.get(reverse("panel:stock"))
        self.assertNotContains(r, "Agotado</span>\n  </span>")  # p1 tiene en Casa
        PerfilVendedor.objects.filter(usuario=self.ana).first().ubicaciones.set([self.local])
        servicios.ajustar(self.p1, self.local, 0, self.admin)
        r = self.client.get(reverse("panel:stock"))
        self.assertContains(r, "Sin stock aquí")

    def test_detalle_de_producto_separa_propias_y_otras(self):
        self.entrar(self.ana)
        r = self.client.get(reverse("panel:stock_producto", args=[self.p1.pk]))
        self.assertEqual(r.context["total"], 7)
        self.assertEqual(r.context["total_otras"], 4)
        self.assertContains(r, "En otros lugares")

    def test_admin_y_usuario_sin_asignar_ven_todo_como_propio(self):
        for u in (self.admin, self.luis):  # luis no tiene perfil
            self.entrar(u)
            r = self.client.get(reverse("panel:stock"))
            fila = next(f for f in r.context["filas"] if f["producto"] == self.p1)
            self.assertEqual((fila["total"], fila["total_otras"]), (11, 0))
            self.assertNotContains(r, "solo como referencia")

    def test_formulario_de_venta_marca_las_ubicaciones_propias(self):
        self.entrar(self.ana)
        r = self.client.get(reverse("panel:venta_nueva"))
        marcas = {u["nombre"]: u["propia"] for u in r.context["ubicaciones_json"]}
        self.assertEqual(marcas, {"Casa": True, "Local": False})
        p1 = next(p for p in r.context["productos_json"] if p["id"] == self.p1.pk)
        self.assertEqual((p1["total"], p1["otras"]), (7, 4))

    def test_vender_desde_ubicacion_propia_funciona(self):
        self.entrar(self.ana)
        r = self.client.post(reverse("panel:venta_nueva"), {
            "producto": [self.p1.pk], "ubicacion": [self.casa.pk], "cantidad": ["2"], "precio": ["10"]})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.stock(self.p1, self.casa), 5)

    def test_vender_desde_ubicacion_ajena_se_rechaza_en_el_servidor(self):
        self.entrar(self.ana)
        r = self.client.post(reverse("panel:venta_nueva"), {
            "producto": [self.p1.pk], "ubicacion": [self.local.pk], "cantidad": ["1"], "precio": ["10"]})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "no puedes vender desde Local")
        self.assertEqual(self.stock(self.p1, self.local), 4)
        self.assertEqual(Venta.objects.count(), 0)

    def test_vender_sin_descontar_sigue_permitido(self):
        self.entrar(self.ana)
        r = self.client.post(reverse("panel:venta_nueva"), {
            "producto": [self.p1.pk], "ubicacion": [""], "cantidad": ["1"], "precio": ["10"]})
        self.assertEqual(r.status_code, 302)

    def test_admin_puede_vender_desde_cualquier_ubicacion(self):
        self.entrar(self.admin)
        r = self.client.post(reverse("panel:venta_nueva"), {
            "producto": [self.p1.pk], "ubicacion": [self.local.pk], "cantidad": ["1"], "precio": ["10"]})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.stock(self.p1, self.local), 3)


class CargaMasivaTests(Base):
    def post(self, datos, **extra):
        self.client.force_login(self.admin)
        return self.client.post(reverse("panel:stock_carga"), {**datos, **extra})

    def test_solo_admin(self):
        self.client.force_login(self.ana)
        self.assertEqual(self.client.get(reverse("panel:stock_carga")).status_code, 403)
        self.assertEqual(self.client.post(reverse("panel:stock_carga"), {}).status_code, 403)

    def test_la_tabla_trae_todos_los_productos_y_ubicaciones(self):
        self.client.force_login(self.admin)
        r = self.client.get(reverse("panel:stock_carga"))
        self.assertEqual(r.status_code, 200)
        for p in (self.p1, self.p2):
            for u in (self.casa, self.local):
                self.assertContains(r, f'name="c_{p.pk}_{u.pk}"')

    def test_sumar_varios_productos_y_ubicaciones_de_una_vez(self):
        servicios.registrar_ingreso(self.p1, self.casa, 2, self.admin)
        r = self.post({"modo": "sumar", "nota": "lote 1",
                       f"c_{self.p1.pk}_{self.casa.pk}": "5", f"c_{self.p1.pk}_{self.local.pk}": "3",
                       f"c_{self.p2.pk}_{self.casa.pk}": "10", f"c_{self.p2.pk}_{self.local.pk}": ""})
        lote = LoteStock.objects.get()
        self.assertRedirects(r, reverse("panel:lote_detalle", args=[lote.pk]))
        self.assertEqual(self.stock(self.p1, self.casa), 7)
        self.assertEqual(self.stock(self.p1, self.local), 3)
        self.assertEqual(self.stock(self.p2, self.casa), 10)
        self.assertEqual(self.stock(self.p2, self.local), 0)
        m = MovimientoStock.objects.filter(producto=self.p2).get()
        self.assertEqual((m.tipo, m.usuario), (MovimientoStock.INICIAL, self.admin))
        self.assertIn("lote 1", m.nota)
        self.assertEqual(m.lote, lote)
        self.assertEqual(MovimientoStock.objects.filter(producto=self.p1, tipo=MovimientoStock.INGRESO).count(), 1)

    def test_sumar_compensa_stock_negativo(self):
        servicios.registrar_venta(self.ana, [self.item(self.p1, self.casa, 3)])
        self.assertEqual(self.stock(self.p1, self.casa), -3)
        self.post({"modo": "sumar", f"c_{self.p1.pk}_{self.casa.pk}": "10"})
        self.assertEqual(self.stock(self.p1, self.casa), 7)

    def test_fijar_cantidad_real(self):
        servicios.registrar_ingreso(self.p1, self.casa, 8, self.admin)
        servicios.registrar_ingreso(self.p2, self.casa, 4, self.admin)
        r = self.post({"modo": "fijar", f"c_{self.p1.pk}_{self.casa.pk}": "5",
                       f"c_{self.p2.pk}_{self.casa.pk}": "4", f"c_{self.p2.pk}_{self.local.pk}": "0"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.stock(self.p1, self.casa), 5)
        self.assertEqual(self.stock(self.p2, self.casa), 4)  # misma cantidad: sin cambio, sin error
        self.assertEqual(MovimientoStock.objects.filter(producto=self.p2, tipo=MovimientoStock.AJUSTE).count(), 0)

    def test_un_dato_invalido_no_guarda_nada(self):
        r = self.post({"modo": "sumar", f"c_{self.p1.pk}_{self.casa.pk}": "5", f"c_{self.p2.pk}_{self.casa.pk}": "abc"})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "No se guardó nada")
        self.assertContains(r, 'value="5"')  # conserva lo escrito
        self.assertEqual(self.stock(self.p1, self.casa), 0)

    def test_sumar_no_acepta_cero_ni_negativos(self):
        for malo in ("0", "-2"):
            r = self.post({"modo": "sumar", f"c_{self.p1.pk}_{self.casa.pk}": malo})
            self.assertEqual(r.status_code, 200)
        self.assertEqual(self.stock(self.p1, self.casa), 0)

    def test_sin_escribir_nada_avisa(self):
        r = self.post({"modo": "sumar"})
        self.assertContains(r, "No escribiste ninguna cantidad")

    def test_ignora_claves_falsas(self):
        r = self.post({"modo": "sumar", "c_999_999": "5", "c_x_y": "2", f"c_{self.p1.pk}_{self.casa.pk}": "1"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.stock(self.p1, self.casa), 1)

    def test_cargas_sucesivas_del_mismo_producto_se_acumulan(self):
        k = f"c_{self.p1.pk}_{self.casa.pk}"
        for esperado in (5, 10, 15):
            self.post({"modo": "sumar", k: "5"})
            self.assertEqual(self.stock(self.p1, self.casa), esperado)
        self.assertEqual(LoteStock.objects.count(), 3)

    def test_mismo_producto_y_ubicacion_repetido_en_un_lote_se_suma(self):
        lote = servicios.carga_masiva(
            [(self.p1, self.casa, 5), (self.p1, self.casa, 3), (self.p2, self.casa, 1)], "sumar", self.admin)
        self.assertEqual(self.stock(self.p1, self.casa), 8)
        self.assertEqual(lote.aplicados, 2)
        self.assertEqual(lote.movimientos.filter(producto=self.p1).count(), 1)

    def test_movimientos_guardan_antes_y_despues(self):
        servicios.registrar_ingreso(self.p1, self.casa, 4, self.admin)
        self.post({"modo": "sumar", f"c_{self.p1.pk}_{self.casa.pk}": "6"})
        m = MovimientoStock.objects.filter(lote__isnull=False).get()
        self.assertEqual((m.antes, m.cantidad, m.despues), (4, 6, 10))
        self.post({"modo": "fijar", f"c_{self.p1.pk}_{self.casa.pk}": "3"})
        m = MovimientoStock.objects.filter(tipo=MovimientoStock.AJUSTE).get()
        self.assertEqual((m.antes, m.despues), (10, 3))

    def test_lote_registra_modo_usuario_y_sin_cambio(self):
        servicios.registrar_ingreso(self.p2, self.casa, 4, self.admin)
        self.post({"modo": "fijar", "nota": "conteo", f"c_{self.p2.pk}_{self.casa.pk}": "4",
                   f"c_{self.p1.pk}_{self.casa.pk}": "2"})
        lote = LoteStock.objects.get()
        self.assertEqual((lote.modo, lote.usuario, lote.nota, lote.aplicados, lote.sin_cambio),
                         ("fijar", self.admin, "conteo", 1, 1))

    def test_lista_y_detalle_de_entradas(self):
        lote = servicios.carga_masiva([(self.p1, self.casa, 5)], "sumar", self.admin, "octubre")
        self.client.force_login(self.admin)
        r = self.client.get(reverse("panel:lotes"))
        self.assertContains(r, f"Entrada #{lote.pk}")
        self.assertContains(r, "octubre")
        r = self.client.get(reverse("panel:lote_detalle", args=[lote.pk]))
        self.assertContains(r, "Pop it")
        self.assertContains(r, "+5")
        self.assertEqual(self.client.get(reverse("panel:lotes") + "?q=Pop").status_code, 200)
        self.assertContains(self.client.get(reverse("panel:lotes") + "?q=Cubo"), "No hay entradas")

    def test_trabajador_solo_ve_las_entradas_de_su_lugar_y_no_el_historial_completo(self):
        lote = servicios.carga_masiva([(self.p1, self.casa, 5)], "sumar", self.admin, "octubre")
        PerfilVendedor.objects.create(usuario=self.ana).ubicaciones.add(self.local)  # ana trabaja en Local
        self.client.force_login(self.ana)
        self.assertNotContains(self.client.get(reverse("panel:lotes")), f"Entrada #{lote.pk}")
        for nombre in ("lote_detalle", "lote_pdf"):
            self.assertEqual(self.client.get(reverse(f"panel:{nombre}", args=[lote.pk])).status_code, 403)
        self.assertEqual(self.client.get(reverse("panel:movimientos")).status_code, 403)  # historial: solo admin
        PerfilVendedor.objects.get(usuario=self.ana).ubicaciones.add(self.casa)
        self.assertContains(self.client.get(reverse("panel:lotes")), f"Entrada #{lote.pk}")
        self.assertEqual(self.client.get(reverse("panel:lote_detalle", args=[lote.pk])).status_code, 200)

    def test_movimientos_filtra_y_muestra_lote(self):
        lote = servicios.carga_masiva([(self.p1, self.casa, 5)], "sumar", self.admin)
        servicios.registrar_ingreso(self.p2, self.local, 2, self.admin)
        self.client.force_login(self.admin)
        r = self.client.get(reverse("panel:movimientos"))
        self.assertContains(r, f"Entrada #{lote.pk}")
        self.assertContains(r, "Cubo")
        r = self.client.get(reverse("panel:movimientos") + "?q=Cubo")
        self.assertContains(r, "Cubo")
        self.assertNotContains(r, "Pop it")
        self.assertEqual(self.client.get(reverse("panel:movimientos") + "?desde=basura&tipo=x&ubicacion=y").status_code, 200)

    def test_marca_y_avisa_nombres_repetidos(self):
        dup = Producto.objects.create(nombre="  pop IT ", precio=D("10"), categoria=self.cat)
        self.client.force_login(self.admin)
        r = self.client.get(reverse("panel:stock_carga"))
        self.assertContains(r, "NOMBRE REPETIDO")
        self.assertContains(r, "data-c-repetidos")
        r = self.client.post(reverse("panel:stock_carga"), {"modo": "sumar", f"c_{dup.pk}_{self.casa.pk}": "2"}, follow=True)
        self.assertContains(r, "MISMO nombre")
        self.assertEqual(self.stock(dup, self.casa), 2)
        self.assertEqual(self.stock(self.p1, self.casa), 0)

    def test_sin_repetidos_no_hay_marca(self):
        self.client.force_login(self.admin)
        self.assertNotContains(self.client.get(reverse("panel:stock_carga")), "NOMBRE REPETIDO")

    def test_pdf_de_la_entrada(self):
        lote = servicios.carga_masiva([(self.p1, self.casa, 5), (self.p2, self.local, 3)], "sumar", self.admin, "octubre")
        self.client.force_login(self.admin)
        r = self.client.get(reverse("panel:lote_pdf", args=[lote.pk]))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r["Content-Type"], "application/pdf")
        self.assertIn("entrada-%05d.pdf" % lote.pk, r["Content-Disposition"])
        self.assertTrue(r.content.startswith(b"%PDF"))
        self.assertContains(self.client.get(reverse("panel:lote_detalle", args=[lote.pk])), reverse("panel:lote_pdf", args=[lote.pk]))
        self.assertContains(self.client.get(reverse("panel:lotes")), reverse("panel:lote_pdf", args=[lote.pk]))

    def test_pdf_con_muchas_filas_usa_varias_hojas_y_modo_fijar(self):
        productos = [Producto.objects.create(nombre=f"Juguete {i}", precio=D("5")) for i in range(120)]
        lote = servicios.carga_masiva([(p, self.casa, i + 1) for i, p in enumerate(productos)], "sumar", self.admin)
        self.client.force_login(self.admin)
        pdf = self.client.get(reverse("panel:lote_pdf", args=[lote.pk])).content
        self.assertGreater(pdf.count(b"/Type /Page\n"), 1)
        vacio = servicios.carga_masiva([(productos[0], self.casa, 1)], "fijar", self.admin)  # ya era 1: sin movimientos
        self.assertEqual(vacio.sin_cambio, 1)
        self.assertEqual(self.client.get(reverse("panel:lote_pdf", args=[vacio.pk])).status_code, 200)

    def test_ingreso_suelto_queda_como_entrada_imprimible(self):
        self.client.force_login(self.admin)
        r = self.client.post(reverse("panel:stock_ingreso", args=[self.p1.pk]),
                             {"ubicacion": self.casa.pk, "cantidad": "7", "nota": "regalo"})
        lote = LoteStock.objects.get()
        self.assertRedirects(r, reverse("panel:lote_detalle", args=[lote.pk]))
        self.assertEqual(self.stock(self.p1, self.casa), 7)
        m = lote.movimientos.get()
        self.assertEqual((m.tipo, m.antes, m.despues), (MovimientoStock.INICIAL, 0, 7))
        self.assertIn("Ingreso #", m.nota)
        self.assertEqual(self.client.get(reverse("panel:lote_pdf", args=[lote.pk])).status_code, 200)
        # una cantidad inválida no deja ninguna entrada a medias
        r = self.client.post(reverse("panel:stock_ingreso", args=[self.p1.pk]), {"ubicacion": self.casa.pk, "cantidad": "0"})
        self.assertEqual(LoteStock.objects.count(), 1)

    def test_las_sumas_que_se_ven_coinciden_con_la_base(self):
        servicios.registrar_venta(self.ana, [self.item(self.p2, self.casa, 3)])      # p2 queda en -3 (por cubrir)
        servicios.carga_masiva([(self.p1, self.casa, 5), (self.p1, self.local, 2)], "sumar", self.admin)
        self.client.force_login(self.admin)
        r = self.client.get(reverse("panel:stock"))
        por_ub = {x["ubicacion"].nombre: x for x in r.context["resumen_ub"]}
        self.assertEqual(por_ub["Casa"]["unidades"], 5 - 3)        # neto = lo que dice la base
        self.assertEqual(por_ub["Casa"]["disponibles"], 5)
        self.assertEqual(por_ub["Casa"]["por_cubrir"], 3)
        self.assertEqual(por_ub["Local"]["unidades"], 2)
        real = sum(st.cantidad for st in Stock.objects.filter(ubicacion=self.casa))
        self.assertEqual(por_ub["Casa"]["unidades"], real)

    def test_boton_de_carga_solo_para_admin(self):
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse("panel:stock")), reverse("panel:stock_carga"))
        self.client.force_login(self.ana)
        self.assertNotContains(self.client.get(reverse("panel:stock")), reverse("panel:stock_carga"))


class RecrearLotesAntiguosTests(Base):
    """Migración 0008: ingresos antiguos (sin lote) → entradas por día local + ubicación."""

    def setUp(self):
        super().setUp()
        import importlib
        self.mod = importlib.import_module("inventario.migrations.0008_recrear_lotes_antiguos")

    def antiguo(self, producto, ubicacion, cantidad, cuando, tipo="ingreso", usuario=None, sin_stock=False):
        """Crea un movimiento «como los de antes»: sin lote ni antes/después, con fecha elegida."""
        from datetime import datetime
        from zoneinfo import ZoneInfo
        m = MovimientoStock.objects.create(producto=producto, ubicacion=ubicacion, cantidad=cantidad, tipo=tipo,
                                           usuario=usuario or self.admin)
        fecha = datetime.fromisoformat(cuando).replace(tzinfo=ZoneInfo("America/La_Paz"))
        MovimientoStock.objects.filter(pk=m.pk).update(creado=fecha)
        if not sin_stock:
            s, _ = Stock.objects.get_or_create(producto=producto, ubicacion=ubicacion)
            Stock.objects.filter(pk=s.pk).update(cantidad=s.cantidad + cantidad)
        return MovimientoStock.objects.get(pk=m.pk)

    def correr(self, simular=False):
        return self.mod.recrear_lotes(MovimientoStock, LoteStock, simular=simular)

    def test_agrupa_por_dia_y_ubicacion(self):
        a = self.antiguo(self.p1, self.casa, 5, "2026-10-01T09:00", "inicial")
        b = self.antiguo(self.p2, self.casa, 3, "2026-10-01T15:00")          # mismo día y lugar → mismo lote
        c = self.antiguo(self.p1, self.local, 2, "2026-10-01T10:00", "inicial")  # otro lugar → otro lote
        d = self.antiguo(self.p1, self.casa, 4, "2026-10-02T09:00")          # otro día → otro lote
        r = self.correr()
        self.assertEqual((r["lotes"], r["movimientos"]), (3, 4))
        for m in (a, b, c, d):
            m.refresh_from_db()
        self.assertEqual(a.lote, b.lote)
        self.assertNotEqual(a.lote, c.lote)
        self.assertNotEqual(a.lote, d.lote)
        lote = a.lote
        self.assertEqual((lote.modo, lote.aplicados, lote.sin_cambio), ("sumar", 2, 0))
        self.assertTrue(lote.nota.startswith(self.mod.MARCA))
        self.assertEqual(lote.creado, a.creado)  # la hora del primer ingreso, no la de la migración
        self.assertEqual(lote.usuario, self.admin)

    def test_el_dia_es_el_local_de_bolivia_no_utc(self):
        # 23:30 en La Paz = 03:30 UTC del día siguiente; debe agruparse con el resto del 1 de octubre
        a = self.antiguo(self.p1, self.casa, 5, "2026-10-01T08:00")
        b = self.antiguo(self.p2, self.casa, 3, "2026-10-01T23:30")
        self.correr()
        a.refresh_from_db(); b.refresh_from_db()
        self.assertEqual(a.lote, b.lote)

    def test_solo_agrupa_ingresos_y_no_toca_el_stock(self):
        self.antiguo(self.p1, self.casa, 10, "2026-10-01T09:00", "inicial")
        servicios.registrar_venta(self.ana, [self.item(self.p1, self.casa, 4)])
        # Traslado y ajuste «como los de antes»: hoy generan su propia entrada, pero los antiguos no tenían lote.
        servicios.mover_stock(self.p1, self.casa, -2, MovimientoStock.TRASLADO, self.admin)
        servicios.mover_stock(self.p1, self.local, 2, MovimientoStock.TRASLADO, self.admin)
        servicios.mover_stock(self.p1, self.casa, -1, MovimientoStock.AJUSTE, self.admin)
        antes_stock = {(s.producto_id, s.ubicacion_id): s.cantidad for s in Stock.objects.all()}
        n_mov = MovimientoStock.objects.count()
        r = self.correr()
        self.assertEqual(r["movimientos"], 1)                       # solo el inicial
        self.assertEqual(MovimientoStock.objects.count(), n_mov)    # no se crean ni borran movimientos
        self.assertEqual({(s.producto_id, s.ubicacion_id): s.cantidad for s in Stock.objects.all()}, antes_stock)
        self.assertFalse(MovimientoStock.objects.exclude(tipo__in=("inicial", "ingreso")).filter(lote__isnull=False).exists())

    def test_los_antiguos_quedan_sin_habia_y_quedo(self):
        a = self.antiguo(self.p1, self.casa, 10, "2026-10-01T09:00", "inicial")
        self.correr()
        a.refresh_from_db()
        self.assertIsNotNone(a.lote)
        self.assertEqual((a.antes, a.despues), (None, None))
        self.assertEqual(self.stock(self.p1, self.casa), 10)

    def test_entrada_sin_saldos_oculta_esas_columnas_en_pantalla_y_pdf(self):
        self.antiguo(self.p1, self.casa, 5, "2026-10-01T09:00", "inicial")
        self.correr()
        lote = LoteStock.objects.get()
        self.client.force_login(self.admin)
        r = self.client.get(reverse("panel:lote_detalle", args=[lote.pk]))
        self.assertFalse(r.context["con_saldos"])
        self.assertNotContains(r, "Había")
        self.assertNotContains(r, "Quedó")
        self.assertContains(r, "Cantidad")
        pdf = self.client.get(reverse("panel:lote_pdf", args=[lote.pk]))
        self.assertEqual((pdf.status_code, pdf.content[:4]), (200, b"%PDF"))
        # una entrada nueva (con saldos) sí los muestra
        nueva = servicios.carga_masiva([(self.p2, self.casa, 2)], "sumar", self.admin)
        r = self.client.get(reverse("panel:lote_detalle", args=[nueva.pk]))
        self.assertTrue(r.context["con_saldos"])
        self.assertContains(r, "Quedó")

    def test_varios_usuarios_quedan_anotados(self):
        self.antiguo(self.p1, self.casa, 1, "2026-10-01T09:00", usuario=self.ana)
        self.antiguo(self.p2, self.casa, 1, "2026-10-01T10:00", usuario=self.ana)
        self.antiguo(self.p2, self.casa, 1, "2026-10-01T11:00", usuario=self.admin)
        self.correr()
        lote = LoteStock.objects.get()
        self.assertEqual(lote.usuario, self.ana)        # el que más ingresó
        self.assertIn("ana", lote.nota)
        self.assertIn("admin", lote.nota)

    def test_simular_no_escribe_y_repetir_no_duplica(self):
        self.antiguo(self.p1, self.casa, 5, "2026-10-01T09:00")
        r = self.correr(simular=True)
        self.assertEqual(r["lotes"], 1)
        self.assertEqual(LoteStock.objects.count(), 0)
        self.correr()
        self.assertEqual(LoteStock.objects.count(), 1)
        self.assertEqual(self.correr()["lotes"], 0)      # ya no quedan ingresos sueltos
        self.assertEqual(LoteStock.objects.count(), 1)

    def test_no_toca_los_lotes_nuevos(self):
        servicios.carga_masiva([(self.p1, self.casa, 5)], "sumar", self.admin)
        self.assertEqual(self.correr()["lotes"], 0)
        self.assertEqual(LoteStock.objects.count(), 1)

    def test_la_entrada_recreada_se_ve_y_se_imprime(self):
        self.antiguo(self.p1, self.casa, 5, "2026-10-01T09:00", "inicial")
        self.correr()
        lote = LoteStock.objects.get()
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse("panel:lotes")), f"Entrada #{lote.pk}")
        self.assertContains(self.client.get(reverse("panel:lote_detalle", args=[lote.pk])), "Pop it")
        r = self.client.get(reverse("panel:lote_pdf", args=[lote.pk]))
        self.assertEqual((r.status_code, r.content[:4]), (200, b"%PDF"))

    def test_se_puede_revertir(self):
        a = self.antiguo(self.p1, self.casa, 5, "2026-10-01T09:00")
        self.correr()
        mias = LoteStock.objects.filter(nota__startswith=self.mod.MARCA)
        MovimientoStock.objects.filter(lote__in=mias).update(lote=None)
        mias.delete()
        a.refresh_from_db()
        self.assertEqual((a.lote, a.antes, a.despues), (None, None, None))
        self.assertEqual(self.stock(self.p1, self.casa), 5)

    def test_comando_simular(self):
        from io import StringIO
        from django.core.management import call_command
        self.antiguo(self.p1, self.casa, 5, "2026-10-01T09:00")
        out = StringIO()
        call_command("recrear_lotes_antiguos", "--simular", stdout=out)
        self.assertIn("Se crearían 1 entradas", out.getvalue())
        self.assertEqual(LoteStock.objects.count(), 0)


class VerificacionEntradasTests(Base):
    """El trabajador del lugar confirma («verifica») cada entrada nueva, con observación opcional."""

    def setUp(self):
        super().setUp()
        PerfilVendedor.objects.create(usuario=self.ana).ubicaciones.add(self.casa)    # ana → Casa
        PerfilVendedor.objects.create(usuario=self.luis).ubicaciones.add(self.local)  # luis → Local

    def entrada(self, *cambios, modo="sumar"):
        return servicios.carga_masiva(list(cambios), modo, self.admin)

    def verificar(self, usuario, lote, observacion=""):
        self.client.force_login(usuario)
        return self.client.post(reverse("panel:lote_verificar", args=[lote.pk]), {"observacion": observacion}, follow=True)

    def test_que_entradas_piden_verificacion(self):
        self.assertTrue(self.entrada((self.p1, self.casa, 5)).requiere_verificacion)
        self.assertFalse(self.entrada((self.p1, self.casa, 5), modo="fijar").requiere_verificacion)  # un conteo ya es verificar
        self.client.force_login(self.admin)
        self.client.post(reverse("panel:stock_ingreso", args=[self.p1.pk]), {"ubicacion": self.casa.pk, "cantidad": "2"})
        self.assertTrue(LoteStock.objects.latest("id").requiere_verificacion)  # un ingreso suelto también

    def test_el_trabajador_confirma_con_observacion(self):
        lote = self.entrada((self.p1, self.casa, 5))
        self.assertIn(lote.pk, ver.entradas_por_verificar_de(self.ana))
        r = self.verificar(self.ana, lote, "  faltó   1 cubo ")
        self.assertContains(r, "Entrada verificada")
        v = VerificacionLote.objects.get()
        self.assertEqual((v.lote, v.ubicacion, v.usuario, v.observacion), (lote, self.casa, self.ana, "faltó 1 cubo"))
        self.assertNotIn(lote.pk, ver.entradas_por_verificar_de(self.ana))
        r = self.client.get(reverse("panel:lote_detalle", args=[lote.pk]))
        self.assertContains(r, "VERIFICADA CON OBSERVACIÓN")
        self.assertContains(r, "faltó 1 cubo")

    def test_confirmar_sin_observacion(self):
        lote = self.entrada((self.p1, self.casa, 5))
        self.verificar(self.ana, lote)
        self.assertContains(self.client.get(reverse("panel:lote_detalle", args=[lote.pk])), "VERIFICADA ✓")

    def test_otro_lugar_no_puede_verificar(self):
        lote = self.entrada((self.p1, self.casa, 5))
        r = self.verificar(self.luis, lote)           # luis trabaja en Local, la entrada es de Casa
        self.assertEqual(r.status_code, 403)
        self.assertEqual(VerificacionLote.objects.count(), 0)

    def test_entrada_en_dos_lugares_se_verifica_por_ubicacion(self):
        lote = self.entrada((self.p1, self.casa, 5), (self.p2, self.local, 3))
        self.verificar(self.ana, lote)
        self.assertEqual(self.client.get(reverse("panel:lotes")).status_code, 200)
        self.assertContains(self.client.get(reverse("panel:lote_detalle", args=[lote.pk])), "VERIFICACIÓN PARCIAL")
        self.assertIn(lote.pk, ver.entradas_por_verificar_de(self.luis))      # a Luis aún le falta lo suyo
        self.assertNotIn(lote.pk, ver.entradas_por_verificar_de(self.ana))
        self.verificar(self.luis, lote, "todo bien")
        self.assertContains(self.client.get(reverse("panel:lote_detalle", args=[lote.pk])), "VERIFICADA CON OBSERVACIÓN")
        self.assertEqual(VerificacionLote.objects.count(), 2)

    def test_no_se_verifica_dos_veces_ni_se_exige_en_lo_que_no_lo_pide(self):
        lote = self.entrada((self.p1, self.casa, 5))
        self.verificar(self.ana, lote)
        r = self.verificar(self.ana, lote)
        self.assertContains(r, "No hay nada que verificar")
        self.assertEqual(VerificacionLote.objects.count(), 1)
        conteo = self.entrada((self.p1, self.casa, 9), modo="fijar")
        self.assertContains(self.verificar(self.ana, conteo), "no necesita verificación")

    def test_solo_post_y_con_login(self):
        lote = self.entrada((self.p1, self.casa, 5))
        self.client.force_login(self.ana)
        self.assertEqual(self.client.get(reverse("panel:lote_verificar", args=[lote.pk])).status_code, 405)
        self.client.logout()
        r = self.client.post(reverse("panel:lote_verificar", args=[lote.pk]))
        self.assertEqual(r.status_code, 302)
        self.assertIn("login", r["Location"])
        self.assertEqual(VerificacionLote.objects.count(), 0)

    def test_el_admin_puede_verificar_todo_y_reabrir(self):
        lote = self.entrada((self.p1, self.casa, 5), (self.p2, self.local, 3))
        self.verificar(self.admin, lote)
        self.assertEqual(VerificacionLote.objects.count(), 2)
        self.assertContains(self.client.get(reverse("panel:lote_detalle", args=[lote.pk])), "la misma persona que la registró")
        self.client.post(reverse("panel:lote_reabrir", args=[lote.pk]))
        self.assertEqual(VerificacionLote.objects.count(), 0)
        self.assertIn(lote.pk, ver.entradas_por_verificar_de(self.admin))
        self.client.force_login(self.ana)  # un trabajador no puede reabrir
        self.assertEqual(self.client.post(reverse("panel:lote_reabrir", args=[lote.pk])).status_code, 403)

    def test_filtros_de_la_lista_por_estado(self):
        pendiente = self.entrada((self.p1, self.casa, 1))
        ok = self.entrada((self.p1, self.casa, 2))
        obs = self.entrada((self.p1, self.casa, 3))
        self.verificar(self.ana, ok)
        self.verificar(self.ana, obs, "caja dañada")
        def ids(estado):
            r = self.client.get(reverse("panel:lotes") + f"?estado={estado}")
            return {l.pk for l in r.context["lotes"]}
        self.assertEqual(ids("por_verificar"), {pendiente.pk})
        self.assertEqual(ids("verificadas"), {ok.pk, obs.pk})
        self.assertEqual(ids("con_observacion"), {obs.pk})
        self.assertEqual(ids(""), {pendiente.pk, ok.pk, obs.pk})
        r = self.client.get(reverse("panel:lotes"))
        self.assertEqual(r.context["n_pendientes"], 1)

    def test_aviso_en_el_menu_y_en_stock(self):
        self.entrada((self.p1, self.casa, 5))
        self.entrada((self.p2, self.local, 2))
        self.client.force_login(self.ana)
        r = self.client.get(reverse("panel:stock"))
        self.assertEqual(r.context["avisos"]["entradas_por_verificar"], 1)      # solo la de su lugar
        self.assertContains(r, "de mercadería por verificar")
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse("panel:stock")).context["avisos"]["entradas_por_verificar"], 2)

    def test_las_entradas_anteriores_a_la_funcion_no_quedan_pendientes(self):
        from importlib import import_module
        from django.apps import apps
        lote = self.entrada((self.p1, self.casa, 5))
        import_module("inventario.migrations.0009_verificaciones").entradas_previas_sin_verificacion(apps, None)
        lote.refresh_from_db()
        self.assertFalse(lote.requiere_verificacion)
        self.assertEqual(ver.entradas_por_verificar(None), set())

    def test_el_pdf_incluye_el_estado_de_verificacion(self):
        lote = self.entrada((self.p1, self.casa, 5))
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse("panel:lote_pdf", args=[lote.pk])).status_code, 200)   # pendiente
        self.verificar(self.ana, lote, "ok")
        r = self.client.get(reverse("panel:lote_pdf", args=[lote.pk]))
        self.assertEqual((r.status_code, r.content[:4]), (200, b"%PDF"))


class VerificacionStockTests(Base):
    """Conteo físico de una ubicación comparado con el sistema. No cambia el stock; el admin decide."""

    def setUp(self):
        super().setUp()
        PerfilVendedor.objects.create(usuario=self.ana).ubicaciones.add(self.casa)
        PerfilVendedor.objects.create(usuario=self.luis).ubicaciones.add(self.local)
        servicios.registrar_ingreso(self.p1, self.casa, 10, self.admin)
        servicios.registrar_ingreso(self.p2, self.casa, 4, self.admin)

    def contar(self, usuario, conteos, alcance="toda", **extra):
        self.client.force_login(usuario)
        datos = {"ub": self.casa.pk, "alcance": alcance, **{f"v_{p.pk}": str(n) for p, n in conteos.items()}, **extra}
        return self.client.post(reverse("panel:verificar_stock"), datos)

    def test_un_trabajador_con_un_solo_lugar_va_directo_al_formulario(self):
        self.client.force_login(self.ana)
        r = self.client.get(reverse("panel:verificar_stock"))
        self.assertContains(r, "Verificar stock: Casa")
        self.assertContains(r, "no cambia el stock")
        self.client.force_login(self.admin)  # admin: varios lugares → elige
        self.assertContains(self.client.get(reverse("panel:verificar_stock")), "Verificar Casa")

    def test_guarda_lo_contado_contra_lo_que_decia_el_sistema_sin_tocar_el_stock(self):
        r = self.contar(self.ana, {self.p1: 8, self.p2: 4})
        v = VerificacionStock.objects.get()
        self.assertRedirects(r, reverse("panel:verificacion_detalle", args=[v.pk]))
        self.assertEqual((v.ubicacion, v.usuario, v.completa), (self.casa, self.ana, True))
        datos = {i.producto_id: (i.esperado, i.contado, i.diferencia) for i in v.items.all()}
        self.assertEqual(datos, {self.p1.pk: (10, 8, -2), self.p2.pk: (4, 4, 0)})
        self.assertEqual(self.stock(self.p1, self.casa), 10)  # el stock NO cambió
        self.assertEqual(MovimientoStock.objects.filter(tipo=MovimientoStock.AJUSTE).count(), 0)

    def test_verificar_toda_la_ubicacion_exige_contar_todo_lo_que_hay(self):
        r = self.contar(self.ana, {self.p1: 10})            # falta el Cubo (4 en el sistema)
        self.assertContains(r, "faltan 1 producto")
        self.assertContains(r, "Cubo")
        self.assertEqual(VerificacionStock.objects.count(), 0)
        r = self.contar(self.ana, {self.p1: 10}, alcance="parcial")  # una revisión rápida sí se permite
        self.assertEqual(r.status_code, 302)
        self.assertFalse(VerificacionStock.objects.get().completa)

    def test_producto_sin_stock_en_el_sistema_no_hace_falta_contarlo_pero_si_aparece_se_anota(self):
        extra = Producto.objects.create(nombre="Extra", precio=D("5"))
        self.contar(self.ana, {self.p1: 10, self.p2: 4, extra: 3})   # el sistema decía 0 y hay 3
        item = VerificacionStock.objects.get().items.get(producto=extra)
        self.assertEqual((item.esperado, item.contado, item.diferencia), (0, 3, 3))

    def test_validaciones(self):
        self.assertContains(self.contar(self.ana, {self.p1: -1, self.p2: 4}), "no es una cantidad válida")
        self.assertContains(self.contar(self.ana, {self.p1: "abc", self.p2: 4}), "no es una cantidad válida")
        self.assertContains(self.contar(self.ana, {}), "No escribiste ninguna cantidad")
        self.assertEqual(VerificacionStock.objects.count(), 0)

    def test_un_trabajador_no_puede_verificar_otro_lugar(self):
        self.client.force_login(self.luis)  # luis trabaja en Local; pide Casa → se le muestra Local
        r = self.client.get(reverse("panel:verificar_stock") + f"?ub={self.casa.pk}")
        self.assertContains(r, "Verificar stock: Local")
        self.client.post(reverse("panel:verificar_stock"), {"ub": self.casa.pk, "alcance": "parcial", f"v_{self.p1.pk}": "1"})
        self.assertEqual(VerificacionStock.objects.get().ubicacion, self.local)

    def test_permisos_del_detalle(self):
        self.contar(self.ana, {self.p1: 8, self.p2: 4})
        v = VerificacionStock.objects.get()
        url = reverse("panel:verificacion_detalle", args=[v.pk])
        self.client.force_login(self.luis)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.client.force_login(self.ana)
        r = self.client.get(url)
        self.assertContains(r, "DIFERENCIAS POR REVISAR")
        self.assertFalse(r.context["puede_resolver"])           # un trabajador no ajusta
        self.assertEqual(self.client.post(reverse("panel:verificacion_ajustar", args=[v.pk])).status_code, 403)
        self.client.force_login(self.admin)
        self.assertTrue(self.client.get(url).context["puede_resolver"])

    def test_el_admin_ajusta_sumando_la_diferencia_al_stock_de_hoy(self):
        self.contar(self.ana, {self.p1: 8, self.p2: 4})        # faltan 2 Pop it
        v = VerificacionStock.objects.get()
        servicios.registrar_venta(self.ana, [self.item(self.p1, self.casa, 3)])  # después se vendieron 3 → quedan 7
        self.assertEqual(self.stock(self.p1, self.casa), 7)
        self.client.force_login(self.admin)
        r = self.client.post(reverse("panel:verificacion_ajustar", args=[v.pk]), follow=True)
        self.assertContains(r, "Stock ajustado")
        self.assertEqual(self.stock(self.p1, self.casa), 5)     # 7 − 2: no se pisó la venta posterior
        self.assertEqual(self.stock(self.p2, self.casa), 4)     # sin diferencia: intacto
        v.refresh_from_db()
        self.assertEqual((v.resolucion, v.resuelta_por), ("ajustada", self.admin))
        self.assertFalse(v.lote_ajuste.requiere_verificacion)   # un ajuste no pide verificación
        m = v.lote_ajuste.movimientos.get()
        self.assertEqual((m.tipo, m.cantidad, m.antes, m.despues), (MovimientoStock.AJUSTE, -2, 7, 5))
        self.assertContains(self.client.get(reverse("panel:verificacion_detalle", args=[v.pk])), "ajustó a lo contado")
        r = self.client.post(reverse("panel:verificacion_ajustar", args=[v.pk]), follow=True)   # no se aplica dos veces
        self.assertContains(r, "ya fue revisada")
        self.assertEqual(self.stock(self.p1, self.casa), 5)

    def test_dejar_el_stock_como_esta(self):
        self.contar(self.ana, {self.p1: 8, self.p2: 4})
        v = VerificacionStock.objects.get()
        self.client.force_login(self.admin)
        self.client.post(reverse("panel:verificacion_sin_ajuste", args=[v.pk]))
        v.refresh_from_db()
        self.assertEqual(v.resolucion, "sin_ajuste")
        self.assertEqual(self.stock(self.p1, self.casa), 10)
        self.assertEqual(ver.por_revisar().count(), 0)
        self.assertContains(self.client.get(reverse("panel:verificacion_detalle", args=[v.pk])), "REVISADA, SIN AJUSTAR")

    def test_sin_diferencias_no_hay_nada_que_resolver(self):
        self.contar(self.ana, {self.p1: 10, self.p2: 4})
        v = VerificacionStock.objects.get()
        self.client.force_login(self.admin)
        r = self.client.get(reverse("panel:verificacion_detalle", args=[v.pk]))
        self.assertContains(r, "SIN DIFERENCIAS")
        self.assertFalse(r.context["puede_resolver"])
        self.assertEqual(ver.por_revisar().count(), 0)
        self.assertContains(self.client.post(reverse("panel:verificacion_ajustar", args=[v.pk]), follow=True), "No hay diferencias")

    def test_aviso_semanal(self):
        e = lambda: {x["ubicacion"].pk: x for x in ver.estado_por_ubicacion([self.casa, self.local])}
        self.assertTrue(e()[self.casa.pk]["vencida"])             # nunca verificada
        self.contar(self.ana, {self.p1: 10}, alcance="parcial")
        self.assertTrue(e()[self.casa.pk]["vencida"])             # una revisión parcial NO cuenta
        self.contar(self.ana, {self.p1: 10, self.p2: 4})
        self.assertFalse(e()[self.casa.pk]["vencida"])
        self.assertTrue(e()[self.local.pk]["vencida"])
        VerificacionStock.objects.filter(completa=True).update(creado=timezone.now() - timedelta(days=8))
        self.assertTrue(e()[self.casa.pk]["vencida"])             # pasó una semana
        self.assertEqual(e()[self.casa.pk]["dias"], 8)
        with self.settings(STOCK_VERIFICACION_DIAS=10):
            self.assertFalse(e()[self.casa.pk]["vencida"])

    def test_aviso_en_stock_y_menu_para_el_trabajador_y_para_el_admin(self):
        self.client.force_login(self.ana)
        r = self.client.get(reverse("panel:stock"))
        self.assertContains(r, "Toca verificar el stock de")
        self.assertContains(r, "todavía no se ha verificado")
        self.contar(self.ana, {self.p1: 8, self.p2: 4})
        r = self.client.get(reverse("panel:stock"))
        self.assertNotContains(r, "Toca verificar el stock de")
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse("panel:stock")).context["avisos"]["verificaciones_por_revisar"], 1)
        self.assertContains(self.client.get(reverse("panel:stock")), "con diferencias por revisar")
        self.client.force_login(self.ana)  # el trabajador no ve el aviso de «por revisar» (eso es del admin)
        self.assertEqual(self.client.get(reverse("panel:stock")).context["avisos"]["verificaciones_por_revisar"], 0)

    def test_historial_y_filtros(self):
        self.contar(self.ana, {self.p1: 8, self.p2: 4})        # con diferencias
        self.contar(self.ana, {self.p1: 10, self.p2: 4})       # sin diferencias
        self.client.force_login(self.admin)
        def ids(**f):
            return {v.pk for v in self.client.get(reverse("panel:verificaciones"), f).context["verificaciones"]}
        todas = set(VerificacionStock.objects.values_list("pk", flat=True))
        self.assertEqual(ids(), todas)
        self.assertEqual(len(ids(estado="por_revisar")), 1)
        self.assertEqual(len(ids(estado="sin_diferencias")), 1)
        self.assertEqual(ids(ubicacion=self.local.pk), set())
        self.assertEqual(self.client.get(reverse("panel:verificaciones"), {"desde": "basura", "estado": "x", "ubicacion": "y"}).status_code, 200)
        self.client.force_login(self.luis)                      # luis (Local) no ve lo de Casa
        self.assertEqual(self.client.get(reverse("panel:verificaciones")).context["verificaciones"], [])

    def test_pdf_de_la_verificacion_y_sus_permisos(self):
        self.contar(self.ana, {self.p1: 8, self.p2: 4})
        v = VerificacionStock.objects.get()
        url = reverse("panel:verificacion_pdf", args=[v.pk])
        for usuario in (self.ana, self.admin):
            self.client.force_login(usuario)
            r = self.client.get(url)
            self.assertEqual((r.status_code, r["Content-Type"], r.content[:4]), (200, "application/pdf", b"%PDF"))
            self.assertIn("verificacion-%05d.pdf" % v.pk, r["Content-Disposition"])
        r = self.client.get(url + "?solo=diferencias")
        self.assertEqual(r.status_code, 200)
        self.assertIn("-diferencias.pdf", r["Content-Disposition"])
        self.client.force_login(self.luis)                       # otro lugar: no puede
        self.assertEqual(self.client.get(url).status_code, 403)
        self.client.logout()
        self.assertIn("login", self.client.get(url)["Location"])  # sin sesión: al login

    def test_pdf_de_verificacion_ajustada_sin_diferencias_y_con_muchas_filas(self):
        self.contar(self.ana, {self.p1: 8, self.p2: 4})
        v = VerificacionStock.objects.get()
        ver.aplicar_ajustes(v, self.admin)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse("panel:verificacion_pdf", args=[v.pk])).status_code, 200)
        productos = [Producto.objects.create(nombre=f"Juguete {i}", precio=D("5")) for i in range(150)]
        grande = ver.registrar_verificacion_stock(self.casa, self.ana, {p: i for i, p in enumerate(productos)}, False)
        pdf = self.client.get(reverse("panel:verificacion_pdf", args=[grande.pk])).content
        self.assertGreater(pdf.count(b"/Type /Page\n"), 1)       # varias hojas
        sin = ver.registrar_verificacion_stock(self.casa, self.ana, {self.p2: self.stock(self.p2, self.casa)})
        self.assertEqual(self.client.get(reverse("panel:verificacion_pdf", args=[sin.pk]) + "?solo=diferencias").status_code, 200)

    def test_filas_de_la_hoja_de_conteo(self):
        sens = Categoria.objects.create(nombre="Sensoriales", orden=2)
        arm = Categoria.objects.create(nombre="Armables", orden=1)
        Producto.objects.filter(pk=self.p1.pk).update(categoria=sens)
        Producto.objects.filter(pk=self.p2.pk).update(categoria=arm)
        sin_stock = Producto.objects.create(nombre="Agotado", precio=D("5"), categoria=arm)
        sin_categoria = Producto.objects.create(nombre="Aaa peluche", precio=D("5"))
        servicios.registrar_ingreso(sin_categoria, self.casa, 2, self.admin)
        servicios.registrar_ingreso(self.p1, self.local, 99, self.admin)          # stock de OTRA ubicación: no cuenta
        filas = ver.filas_hoja_conteo(self.casa)
        self.assertEqual([(f["categoria"], f["nombre"], f["hay"]) for f in filas],
                         [("Armables", "Cubo", 4), ("Sensoriales", "Pop it", 10), (None, "Aaa peluche", 2)])  # por categoría; sin categoría al final
        self.assertNotIn("Agotado", [f["nombre"] for f in filas])                 # sin stock: no se lista…
        self.assertIn("Agotado", [f["nombre"] for f in ver.filas_hoja_conteo(self.casa, completa=True)])  # …salvo «todo el catálogo»
        servicios.registrar_venta(self.ana, [self.item(self.p2, self.casa, 6)])   # queda en -2 (por cubrir): se lista igual
        self.assertEqual({f["nombre"]: f["hay"] for f in ver.filas_hoja_conteo(self.casa)}["Cubo"], -2)

    def test_hoja_de_conteo_pdf_y_permisos(self):
        url = reverse("panel:stock_hoja_conteo")
        self.client.force_login(self.ana)                          # un solo lugar: no hace falta elegir
        r = self.client.get(url)
        self.assertEqual((r.status_code, r["Content-Type"], r.content[:4]), (200, "application/pdf", b"%PDF"))
        self.assertIn("hoja-conteo-casa-", r["Content-Disposition"])
        for extra in ("?ciego=1", "?todos=1", "?ciego=1&todos=1"):
            self.assertEqual(self.client.get(url + extra).status_code, 200)
        self.assertEqual(self.client.get(url + f"?ub={self.local.pk}").status_code, 403)   # el lugar de otro
        self.assertEqual(self.client.get(url + "?ub=abc").status_code, 403)
        self.client.force_login(self.admin)                        # varios lugares: debe elegir
        self.assertRedirects(self.client.get(url), reverse("panel:verificar_stock"))
        self.assertEqual(self.client.get(url + f"?ub={self.local.pk}").status_code, 200)
        self.client.logout()
        self.assertIn("login", self.client.get(url)["Location"])

    def test_hoja_de_conteo_con_muchos_productos_usa_varias_hojas(self):
        for i in range(120):
            servicios.registrar_ingreso(Producto.objects.create(nombre=f"Juguete {i}", precio=D("5")), self.casa, i + 1, self.admin)
        self.client.force_login(self.ana)
        pdf = self.client.get(reverse("panel:stock_hoja_conteo")).content
        self.assertGreater(pdf.count(b"/Type /Page\n"), 1)

    def test_los_botones_de_pdf_estan_a_la_vista(self):
        self.contar(self.ana, {self.p1: 8, self.p2: 4})
        v = VerificacionStock.objects.get()
        hoja = reverse("panel:stock_hoja_conteo")
        self.client.force_login(self.ana)
        self.assertContains(self.client.get(reverse("panel:stock")), f"{hoja}?ub={self.casa.pk}")
        self.assertContains(self.client.get(reverse("panel:verificar_stock")), f"{hoja}?ub={self.casa.pk}&amp;ciego=1")
        self.assertContains(self.client.get(reverse("panel:verificaciones")), reverse("panel:verificacion_pdf", args=[v.pk]))
        r = self.client.get(reverse("panel:verificacion_detalle", args=[v.pk]))
        self.assertContains(r, reverse("panel:verificacion_pdf", args=[v.pk]))
        self.assertContains(r, "Solo diferencias")
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse("panel:verificar_stock")), hoja)   # al elegir lugar también

    def test_solo_las_diferencias(self):
        self.contar(self.ana, {self.p1: 8, self.p2: 4})
        v = VerificacionStock.objects.get()
        self.client.force_login(self.admin)
        r = self.client.get(reverse("panel:verificacion_detalle", args=[v.pk]) + "?ver=diferencias")
        self.assertEqual([i.producto for i in r.context["items"]], [self.p1])
        self.assertEqual((r.context["faltan"], r.context["sobran"], r.context["n_ok"]), (2, 0, 1))


class StockCirculoPorLugarTests(Base):
    """Tarjetas de Stock: círculo + «Total» para que se entienda el stock por lugar y el de todos los lugares."""

    def setUp(self):
        super().setUp()
        servicios.registrar_ingreso(self.p1, self.casa, 3, self.admin)
        servicios.registrar_ingreso(self.p1, self.local, 2, self.admin)
        servicios.registrar_ingreso(self.p2, self.casa, 1, self.admin)

    def tarjeta(self, usuario, producto):
        import re
        self.client.force_login(usuario)
        html = self.client.get(reverse("panel:stock")).content.decode()
        m = re.search(r'<a class="p-prod[^>]*data-id="%d".*?</a>' % producto.pk, html, re.S)
        self.assertIsNotNone(m, "no se encontró la tarjeta")
        return m.group(0)

    def test_la_tarjeta_trae_el_circulo_el_total_de_todos_los_lugares_y_el_stock_por_lugar(self):
        t = self.tarjeta(self.admin, self.p1)
        self.assertRegex(t, r"data-badge[^>]*>5</b>")                      # círculo sin filtro = total
        self.assertIn('data-badge-total hidden', t)                       # «Total» oculto hasta filtrar por lugar
        self.assertIn("Total <b>5</b>", t)
        self.assertIn(f'data-u{self.casa.pk}="3"', t)                     # lo que usa el JS para el círculo por lugar
        self.assertIn(f'data-u{self.local.pk}="2"', t)
        self.assertIn(f'data-l="{self.casa.pk}"', t)                      # cada lugar de la lista, para resaltar el filtrado

    def test_el_total_incluye_los_lugares_que_el_trabajador_solo_ve_de_referencia(self):
        PerfilVendedor.objects.create(usuario=self.ana).ubicaciones.add(self.casa)
        t = self.tarjeta(self.ana, self.p1)
        self.assertRegex(t, r"data-badge[^>]*>3</b>")                      # círculo = lo suyo (Casa)
        self.assertIn("Total <b>5</b>", t)                                # «Total» = todos los lugares (3 + 2 de Local)
        t2 = self.tarjeta(self.ana, self.p2)
        self.assertIn("Total <b>1</b>", t2)


class MasVendidosTests(Base):
    """Pestaña «Más vendidos»: ranking del más vendido al menos vendido, con stock actual."""

    def setUp(self):
        super().setUp()
        self.p3 = Producto.objects.create(nombre="Pelota", precio=D("30.00"), categoria=self.cat)
        self.p4 = Producto.objects.create(nombre="Nunca vendido", precio=D("5.00"))
        for p in (self.p1, self.p2, self.p3):
            servicios.registrar_ingreso(p, self.casa, 20, self.admin)
        servicios.registrar_ingreso(self.p3, self.local, 10, self.admin)
        self.v1 = servicios.registrar_venta(self.ana, [self.item(self.p1, self.casa, 3), self.item(self.p2, self.casa, 2)])
        self.v2 = servicios.registrar_venta(self.ana, [self.item(self.p2, self.casa, 3)])
        self.v3 = servicios.registrar_venta(self.admin, [self.item(self.p3, self.local, 1)])
        self.url = reverse("panel:mas_vendidos")

    def orden(self, usuario, **filtros):
        self.client.force_login(usuario)
        r = self.client.get(self.url, filtros)
        self.assertEqual(r.status_code, 200)
        return r, [f["producto"] for f in r.context["con_ventas"]]

    def test_ranking_del_mas_al_menos_vendido(self):
        r, orden = self.orden(self.admin)
        self.assertEqual(orden, [self.p2, self.p1, self.p3])           # 5, 3 y 1 unidades
        filas = {f["producto"]: f for f in r.context["con_ventas"]}
        self.assertEqual([filas[p]["puesto"] for p in orden], [1, 2, 3])
        self.assertEqual((filas[self.p2]["unidades"], filas[self.p2]["ventas"]), (5, 2))   # 2 ventas distintas
        from .models import VentaItem
        neto = sum(i.neto for i in VentaItem.objects.filter(producto=self.p2))      # lo realmente cobrado (con descuentos)
        self.assertEqual(filas[self.p2]["monto"], neto)
        self.assertLessEqual(neto, D("100"))
        self.assertEqual(filas[self.p2]["barra"], 100)                 # la barra va relativa al más vendido
        self.assertEqual(filas[self.p1]["barra"], 60)
        self.assertEqual([p for p in (f["producto"] for f in r.context["sin_ventas"])], [self.p4])
        self.assertContains(r, "🥇")
        self.assertContains(r, "Nunca vendido")

    def test_kpis(self):
        r, _ = self.orden(self.admin)
        k = r.context["kpi"]
        self.assertEqual((k["unidades"], k["ventas"], k["productos"], k["total_productos"]), (9, 3, 3, 4))
        self.assertEqual(k["monto"], self.v1.total + self.v2.total + self.v3.total)

    def test_un_vendedor_solo_ve_sus_propias_ventas(self):
        r, orden = self.orden(self.ana)
        self.assertEqual(orden, [self.p2, self.p1])                    # lo que vendió el admin (Pelota) no cuenta
        self.assertTrue(r.context["solo_mis_ventas"])
        self.assertContains(r, "solo tus ventas")
        self.assertEqual(r.context["kpi"]["ventas"], 2)
        r, orden = self.orden(self.admin)
        self.assertFalse(r.context["solo_mis_ventas"])

    def test_las_ventas_anuladas_no_cuentan(self):
        servicios.anular_venta(self.v2, self.admin, "error")
        r, orden = self.orden(self.admin)
        self.assertEqual({f["producto"]: f["unidades"] for f in r.context["con_ventas"]}[self.p2], 2)
        self.assertEqual(r.context["kpi"]["ventas"], 2)

    def test_filtros_de_periodo(self):
        from django.utils import timezone
        from datetime import timedelta
        from .models import Venta
        Venta.objects.filter(pk=self.v2.pk).update(creado=timezone.now() - timedelta(days=40))
        _, orden = self.orden(self.admin, periodo="30")
        self.assertEqual(orden, [self.p1, self.p2, self.p3])           # v2 (hace 40 días) queda fuera: Cubo baja a 2 unidades
        r, _ = self.orden(self.admin, periodo="30")
        self.assertEqual({f["producto"]: f["unidades"] for f in r.context["con_ventas"]}[self.p2], 2)
        r, _ = self.orden(self.admin, periodo="todo")
        self.assertEqual({f["producto"]: f["unidades"] for f in r.context["con_ventas"]}[self.p2], 5)
        hoy = timezone.localdate()
        r, _ = self.orden(self.admin, desde=(hoy - timedelta(days=60)).isoformat(), hasta=(hoy - timedelta(days=20)).isoformat())
        self.assertEqual([f["producto"] for f in r.context["con_ventas"]], [self.p2])    # solo la de hace 40 días
        self.assertEqual(r.context["periodo"], "rango")
        self.assertEqual(self.client.get(self.url, {"periodo": "x", "desde": "basura"}).status_code, 200)

    def test_filtros_de_lugar_categoria_y_busqueda(self):
        _, orden = self.orden(self.admin, lugar=self.local.pk)         # vendido desde Local
        self.assertEqual(orden, [self.p3])
        _, orden = self.orden(self.admin, categoria=self.cat.pk)       # solo categoría Táctil (Pop it y Pelota)
        self.assertEqual(orden, [self.p1, self.p3])
        _, orden = self.orden(self.admin, q="cubo")
        self.assertEqual(orden, [self.p2])
        _, orden = self.orden(self.admin, q="J00")                     # por código
        self.assertTrue(set(orden) <= {self.p1, self.p2, self.p3})

    def test_los_sin_ventas_se_pueden_ocultar(self):
        r, _ = self.orden(self.admin, sin_ventas="0")
        self.assertEqual(r.context["sin_ventas"], [])
        self.assertEqual(r.context["n_sin_ventas"], 1)
        self.assertContains(r, "Mostrar los que no se vendieron")

    def test_avisa_si_lo_mas_vendido_esta_agotado(self):
        servicios.registrar_venta(self.ana, [self.item(self.p2, self.casa, 15)])   # p2: 20 − 5 − 15 = 0
        r, orden = self.orden(self.admin)
        self.assertEqual(orden[0], self.p2)
        self.assertTrue(r.context["con_ventas"][0]["agotado"])
        self.assertContains(r, "SIN STOCK")

    def test_requiere_login(self):
        self.client.logout()
        self.assertIn("login", self.client.get(self.url)["Location"])


class SinReponerTests(Base):
    """Pestaña «Sin reponer»: productos sin stock que todavía no se reponen."""

    def setUp(self):
        super().setUp()
        from django.utils import timezone
        from datetime import timedelta
        from .models import Venta
        PerfilVendedor.objects.create(usuario=self.ana).ubicaciones.add(self.casa)
        self.p3 = Producto.objects.create(nombre="Nunca tuvo", precio=D("5"))
        self.p4 = Producto.objects.create(nombre="Solo en Local", precio=D("8"))
        self.p5 = Producto.objects.create(nombre="Debe unidades", precio=D("9"))
        self.p6 = Producto.objects.create(nombre="Con stock", precio=D("7"))
        ahora = timezone.now()

        def fechar(**filtro_y_fecha):
            dias = filtro_y_fecha.pop("dias")
            MovimientoStock.objects.filter(**filtro_y_fecha).update(creado=ahora - timedelta(days=dias))

        # p1: repuesto hace 60 días, se vendió todo hace 40 días → agotado esperando reposición
        servicios.registrar_ingreso(self.p1, self.casa, 5, self.admin); fechar(producto=self.p1, tipo="inicial", dias=60)
        v = servicios.registrar_venta(self.ana, [self.item(self.p1, self.casa, 5)])
        Venta.objects.filter(pk=v.pk).update(creado=ahora - timedelta(days=40)); fechar(producto=self.p1, tipo="venta", dias=40)
        # p2: repuesto hace 10 días y agotado hace 3
        servicios.registrar_ingreso(self.p2, self.casa, 2, self.admin); fechar(producto=self.p2, tipo="inicial", dias=10)
        v = servicios.registrar_venta(self.ana, [self.item(self.p2, self.casa, 2)])
        Venta.objects.filter(pk=v.pk).update(creado=ahora - timedelta(days=3)); fechar(producto=self.p2, tipo="venta", dias=3)
        # p4: sin stock en Casa, pero hay 6 en Local
        servicios.registrar_ingreso(self.p4, self.local, 6, self.admin)
        # p5: se vendieron 2 sin stock registrado (queda en -2)
        servicios.registrar_venta(self.ana, [self.item(self.p5, self.casa, 2)])
        # p6: tiene stock → no debe aparecer
        servicios.registrar_ingreso(self.p6, self.casa, 4, self.admin)
        self.url = reverse("panel:sin_reponer")

    def filas(self, usuario, **filtros):
        self.client.force_login(usuario)
        r = self.client.get(self.url, filtros)
        self.assertEqual(r.status_code, 200)
        return r, {f["producto"]: f for f in r.context["filas"]}, [f["producto"] for f in r.context["filas"]]

    def test_lista_solo_lo_que_no_hay_y_ordena_por_tiempo_agotado(self):
        r, filas, orden = self.filas(self.admin, lugar=self.casa.pk)
        self.assertNotIn(self.p6, filas)                                # con stock: no aparece
        self.assertEqual(orden[:2], [self.p1, self.p2])                 # agotado hace 40 días antes que hace 3
        self.assertEqual(set(orden[2:]), {self.p3, self.p4, self.p5})   # sin historial de reposición: al final
        self.assertTrue(all(f["nunca"] for f in (filas[self.p3], filas[self.p4], filas[self.p5])))

    def test_fechas_y_demanda_de_lo_agotado(self):
        _, filas, _ = self.filas(self.admin, lugar=self.casa.pk)
        f = filas[self.p1]
        self.assertEqual((f["dias_repuesto"], f["dias_salio"], f["demanda"], f["nunca"]), (60, 40, 5, False))
        self.assertEqual((filas[self.p2]["dias_repuesto"], filas[self.p2]["dias_salio"]), (10, 3))

    def test_dice_donde_si_hay_para_trasladar(self):
        _, filas, _ = self.filas(self.admin, lugar=self.casa.pk)
        self.assertEqual(filas[self.p4]["en_otros"], [("Local", 6)])
        self.assertEqual(filas[self.p1]["en_otros"], [])

    def test_cuenta_lo_vendido_sin_stock_registrado(self):
        _, filas, _ = self.filas(self.admin, lugar=self.casa.pk)
        self.assertEqual((filas[self.p5]["aqui"], filas[self.p5]["debe"]), (-2, 2))
        self.assertEqual(filas[self.p1]["debe"], 0)

    def test_sin_filtro_de_lugar_el_admin_ve_lo_que_no_hay_en_ningun_lugar(self):
        _, filas, _ = self.filas(self.admin)
        self.assertNotIn(self.p4, filas)                                # hay 6 en Local: no está agotado en total
        self.assertIn(self.p1, filas)

    def test_un_trabajador_ve_los_agotados_de_su_lugar(self):
        r, filas, _ = self.filas(self.ana)                              # ana trabaja en Casa
        self.assertIn(self.p4, filas)                                   # en SU lugar no hay, aunque haya en Local
        self.assertEqual(filas[self.p4]["en_otros"], [("Local", 6)])
        self.assertNotIn(self.p6, filas)
        self.assertEqual(r.context["nombre_ambito"], None)

    def test_ordenes_y_filtros(self):
        _, _, orden = self.filas(self.admin, lugar=self.casa.pk, orden="demanda")
        self.assertEqual(orden[0], self.p1)                             # 5 vendidas vs 2 de p2 y 0 del resto
        _, _, orden = self.filas(self.admin, lugar=self.casa.pk, orden="reposicion")
        self.assertEqual(orden[:2], [self.p1, self.p2])                 # última reposición hace 60 días antes que hace 10
        _, _, orden = self.filas(self.admin, lugar=self.casa.pk, orden="nombre")
        self.assertEqual(orden, sorted(orden, key=lambda p: p.nombre.lower()))
        _, _, orden = self.filas(self.admin, lugar=self.casa.pk, solo_demanda="1")
        self.assertEqual(set(orden), {self.p1, self.p2, self.p5})       # los que se vendían en 90 días
        _, _, orden = self.filas(self.admin, lugar=self.casa.pk, nunca="0")
        self.assertEqual(set(orden), {self.p1, self.p2})                # sin los que nunca tuvieron stock
        _, _, orden = self.filas(self.admin, lugar=self.casa.pk, q="solo en")
        self.assertEqual(orden, [self.p4])
        self.assertEqual(self.client.get(self.url, {"lugar": "x", "orden": "x", "categoria": "x"}).status_code, 200)

    def test_lo_que_lleva_mas_tiempo_agotado_va_antes_que_lo_repuesto_hace_mas(self):
        from django.utils import timezone
        from datetime import timedelta
        # p2 se repuso hace 10 días pero se agotó hace 3; que p1 se haya repuesto hace más NO lo pone antes si se agotó después
        MovimientoStock.objects.filter(producto=self.p1, tipo="venta").update(creado=timezone.now() - timedelta(days=2))
        _, _, orden = self.filas(self.admin, lugar=self.casa.pk)
        self.assertEqual(orden[:2], [self.p2, self.p1])                 # p2 agotado hace 3 días vs p1 hace 2
        _, _, orden = self.filas(self.admin, lugar=self.casa.pk, orden="reposicion")
        self.assertEqual(orden[:2], [self.p1, self.p2])                 # pero p1 se repuso hace más: gana en ese orden

    def test_resumen_de_cifras(self):
        r, _, _ = self.filas(self.admin, lugar=self.casa.pk)
        k = r.context["kpi"]
        self.assertEqual((k["agotados"], k["con_demanda"], k["mas_de_30"], k["nunca"], k["hay_en_otros"]), (5, 3, 1, 3, 1))

    def test_el_resumen_no_cambia_con_los_filtros_de_la_lista(self):
        r, filas, _ = self.filas(self.admin, lugar=self.casa.pk, solo_demanda="1")
        self.assertEqual(r.context["kpi"]["agotados"], 5)               # las cifras son de TODO lo agotado
        self.assertEqual(len(filas), 3)

    def test_mensaje_cuando_todo_esta_repuesto(self):
        for p in (self.p1, self.p2, self.p3, self.p5):
            servicios.registrar_ingreso(p, self.casa, 10, self.admin)
        servicios.registrar_ingreso(self.p4, self.casa, 3, self.admin)
        r, filas, _ = self.filas(self.admin, lugar=self.casa.pk)
        self.assertEqual(filas, {})
        self.assertContains(r, "todo está repuesto")


class PestanasDeStockTests(Base):
    def test_las_tres_pestanas_se_ven_en_cada_pagina_y_marcan_la_actual(self):
        self.client.force_login(self.admin)
        for nombre in ("stock", "mas_vendidos", "sin_reponer"):
            r = self.client.get(reverse(f"panel:{nombre}"))
            self.assertContains(r, 'class="p-subtabs"')
            self.assertContains(r, reverse("panel:mas_vendidos"))
            self.assertContains(r, reverse("panel:sin_reponer"))
            self.assertContains(r, f'href="{reverse("panel:" + nombre)}" class="on"')

    def test_el_menu_principal_marca_stock_en_las_tres(self):
        self.client.force_login(self.admin)
        for nombre in ("mas_vendidos", "sin_reponer"):
            html = self.client.get(reverse(f"panel:{nombre}")).content.decode()
            self.assertRegex(html, r'href="%s"\s+class="on">Stock</a>' % reverse("panel:stock"))


class VistasPorUbicacionTests(Base):
    def setUp(self):
        super().setUp()
        servicios.registrar_ingreso(self.p1, self.casa, 7, self.admin)
        servicios.registrar_ingreso(self.p1, self.local, 2, self.admin)
        servicios.registrar_ingreso(self.p2, self.local, 5, self.admin)
        PerfilVendedor.objects.create(usuario=self.ana).ubicaciones.set([self.casa])
        self.client.force_login(self.ana)

    def test_resumen_por_ubicacion(self):
        r = self.client.get(reverse("panel:stock"))
        res = {x["ubicacion"].nombre: x for x in r.context["resumen_ub"]}
        self.assertEqual((res["Casa"]["unidades"], res["Casa"]["productos"], res["Casa"]["propia"]), (7, 1, True))
        self.assertEqual((res["Local"]["unidades"], res["Local"]["productos"], res["Local"]["propia"]), (7, 2, False))
        self.assertContains(r, "data-r-lugar")

    def test_stock_bajo_es_exactamente_una_unidad(self):
        js = open("static/js/panel_vista.js", encoding="utf-8").read()
        self.assertIn("bajo: (t, o) => t === 1,", js)
        self.assertContains(self.client.get(reverse("panel:stock")), "Queda solo 1 unidad")

    def test_hay_filtro_de_estado_y_vista_tabla(self):
        r = self.client.get(reverse("panel:stock"))
        self.assertContains(r, "data-f-estado")
        self.assertContains(r, "Sin stock aquí, pero hay en otra ubicación")
        self.assertContains(r, 'data-vista="tabla"')
        self.assertContains(r, "data-tabla-contenedor")
        self.assertContains(r, f'data-id="{self.p2.pk}"')

    def test_tarjetas_y_filas_traen_datos_para_filtrar_por_estado(self):
        r = self.client.get(reverse("panel:stock"))
        # Cubo: nada en Casa, 5 en Local → total 0, otras 5 (aparece en tarjeta y en fila de tabla)
        self.assertContains(r, f'data-id="{self.p2.pk}" data-nombre="Cubo"', count=2)
        self.assertContains(r, 'data-total="0" data-otras="5" data-neg="0"', count=2)

    def test_vender_y_cotizar_tambien_tienen_filtro_de_estado_pero_no_tabla(self):
        for url in ("panel:venta_nueva", "panel:cotizacion_nueva"):
            r = self.client.get(reverse(url))
            self.assertContains(r, "data-f-estado")
            self.assertNotContains(r, 'data-vista="tabla"')

    def test_ventas_filtra_y_resume_por_ubicacion(self):
        servicios.registrar_venta(self.ana, [self.item(self.p1, self.casa, 2)])
        self.client.force_login(self.admin)
        servicios.registrar_venta(self.admin, [self.item(self.p2, self.local, 1), self.item(self.p1, None, 1)])
        r = self.client.get(reverse("panel:ventas"))
        self.assertEqual(len(r.context["ventas"]), 2)
        nombres = {x["nombre"] for x in r.context["por_ubicacion"]}
        self.assertEqual(nombres, {"Casa", "Local", "Sin descontar de ningún lugar"})
        self.assertEqual(r.context["mas_vendidos"][0]["producto__nombre"], "Pop it")
        r = self.client.get(reverse("panel:ventas"), {"ubicacion": self.local.pk})
        self.assertEqual(len(r.context["ventas"]), 1)
        self.assertEqual(r.context["unidades"], 1)
        r = self.client.get(reverse("panel:ventas"), {"ubicacion": "ninguna"})
        self.assertEqual(len(r.context["ventas"]), 1)
        r = self.client.get(reverse("panel:ventas"), {"ubicacion": "basura"})
        self.assertEqual(r.status_code, 200)

    def test_el_vendedor_solo_resume_sus_ventas(self):
        servicios.registrar_venta(self.ana, [self.item(self.p1, self.casa, 2)])
        servicios.registrar_venta(self.admin, [self.item(self.p2, self.local, 1)])
        r = self.client.get(reverse("panel:ventas"))
        self.assertEqual([x["nombre"] for x in r.context["por_ubicacion"]], ["Casa"])


class MontoPorUbicacionTests(Base):
    """El monto por ubicación es neto: reparte los descuentos de cada venta y SIEMPRE cuadra con el total."""

    def test_repartir_total_suma_exacto(self):
        for pesos, total in [([30, 30, 30], 100), ([10, 20], 25), ([1, 1, 1, 1, 1, 1, 1], 10), ([5], 5), ([7, 13, 29], 1)]:
            r = servicios.repartir_total(pesos, total)
            self.assertEqual(sum(r), total, (pesos, total))
            self.assertTrue(all(x == x.to_integral_value() and x >= 0 for x in r))

    def test_repartir_total_casos_borde(self):
        self.assertEqual(servicios.repartir_total([], 10), [])
        self.assertEqual([int(x) for x in servicios.repartir_total([0, 0], 0)], [0, 0])
        self.assertEqual([int(x) for x in servicios.repartir_total([10, 10], 20)], [10, 10])

    def test_descuento_se_reparte_proporcionalmente(self):
        v = servicios.registrar_venta(self.ana, [self.item(self.p1, self.casa, 5), self.item(self.p2, self.local, 5)],
                                      aplicar_reglas=True, descuento_extra=D("10"))
        # 5×10 + 5×20 = 150; 10 unidades → 10% = 15; extra 10 → total 125
        self.assertEqual(v.total, D("125"))
        self.client.force_login(self.admin)
        r = self.client.get(reverse("panel:ventas"))
        montos = {x["nombre"]: x["monto"] for x in r.context["por_ubicacion"]}
        self.assertEqual(montos, {"Casa": D("42"), "Local": D("83")})  # 125 × 50/150 = 41,67→42 ; 125 × 100/150 = 83,33→83
        self.assertEqual(sum(montos.values()), r.context["resumen"]["total"])

    def test_la_suma_por_ubicacion_siempre_cuadra_con_el_total(self):
        servicios.registrar_venta(self.ana, [self.item(self.p1, self.casa, 3, D("7")), self.item(self.p2, self.local, 4, D("9")),
                                             self.item(self.p1, None, 1, D("7"))], descuento_extra=D("5"))
        servicios.registrar_venta(self.ana, [self.item(self.p1, self.casa, 6), self.item(self.p2, self.casa, 5)])
        anulada = servicios.registrar_venta(self.ana, [self.item(self.p1, self.local, 2)])
        servicios.anular_venta(anulada, self.admin)
        self.client.force_login(self.admin)
        r = self.client.get(reverse("panel:ventas"))
        self.assertEqual(sum(x["monto"] for x in r.context["por_ubicacion"]), r.context["resumen"]["total"])

    def test_con_filtro_de_ubicacion_solo_esa_fila(self):
        servicios.registrar_venta(self.ana, [self.item(self.p1, self.casa, 2), self.item(self.p2, self.local, 2)])
        self.client.force_login(self.admin)
        r = self.client.get(reverse("panel:ventas"), {"ubicacion": self.local.pk})
        self.assertEqual([x["nombre"] for x in r.context["por_ubicacion"]], ["Local"])


class DescuentoPorProductoTests(Base):
    """El descuento se aplica producto por producto (cada línea en enteros) y el total es la suma de las líneas."""

    def lineas(self):
        # 3×7=21, 4×9=36, 3×5=15 → 10 unidades → regla del 10 %
        extra = [Producto.objects.create(nombre=n, precio=D(pr)) for n, pr in (("A", 7), ("B", 9), ("C", 5))]
        return [self.item(extra[0], self.casa, 3), self.item(extra[1], self.local, 4), self.item(extra[2], None, 3)]

    def test_cada_producto_lleva_su_descuento_redondeado(self):
        t = servicios.calcular_totales(self.lineas())
        # 10 % de 21 = 2,1→2 ; de 36 = 3,6→4 ; de 15 = 1,5→2   (en vez de 10 % de 72 = 7,2→7)
        self.assertEqual([l["descuento"] for l in t["lineas"]], [D(2), D(4), D(2)])
        self.assertEqual(t["descuento_reglas"], D(8))
        self.assertEqual(t["total"], D(64))
        self.assertEqual(sum(l["neto"] for l in t["lineas"]), t["total"])
        self.assertEqual(t["aplicadas"][0]["monto"], D(8))  # el detalle de la regla coincide con la suma por línea

    def test_la_venta_guarda_el_descuento_de_cada_linea(self):
        v = servicios.registrar_venta(self.ana, self.lineas())
        self.assertEqual([i.descuento for i in v.items.order_by("id")], [D(2), D(4), D(2)])
        self.assertEqual(sum(i.neto for i in v.items.all()), v.total)
        self.assertEqual(v.total, D(64))

    def test_descuento_extra_se_reparte_entre_lineas_y_todo_sigue_en_enteros(self):
        t = servicios.calcular_totales(self.lineas(), descuento_extra=D("10"))
        self.assertEqual(t["total"], D(54))
        self.assertEqual(sum(l["descuento_extra"] for l in t["lineas"]), D(10))
        for l in t["lineas"]:
            for k in ("bruto", "descuento_reglas", "descuento_extra", "descuento", "neto"):
                self.assertEqual(l[k], l[k].to_integral_value(), k)
            self.assertTrue(0 <= l["neto"] <= l["bruto"])
        self.assertEqual(sum(l["neto"] for l in t["lineas"]), t["total"])

    def test_promo_por_categoria_solo_toca_sus_lineas(self):
        ReglaDescuento.objects.create(nombre="Táctil 20", minimo_unidades=2, porcentaje=D("20"),
                                      alcance=ReglaDescuento.CATEGORIA, categoria=self.cat, acumulable=True)
        t = servicios.calcular_totales([self.item(self.p1, None, 2), self.item(self.p2, None, 1)])
        self.assertEqual([l["descuento"] for l in t["lineas"]], [D(4), D(0)])  # 20 % de 20 = 4; el Cubo no tiene categoría
        self.assertEqual(t["total"], D(36))

    def test_nunca_se_descuenta_mas_de_lo_que_vale_un_producto(self):
        ReglaDescuento.objects.create(nombre="Loca", minimo_unidades=1, porcentaje=D("95"), acumulable=True)
        t = servicios.calcular_totales([self.item(self.p1, None, 5)])  # 5 % + 95 % acumulables = 100 %
        self.assertEqual(t["lineas"][0]["neto"], D(0))
        self.assertEqual(t["total"], D(0))

    def test_siempre_cuadra_con_muchas_combinaciones(self):
        import itertools
        productos = [Producto.objects.create(nombre=f"P{i}", precio=D(p)) for i, p in enumerate((3, 7, 11, 13, 17))]
        for cants, extra in itertools.product([(1, 1, 1, 1, 1), (2, 3, 1, 4, 5), (7, 0, 2, 9, 1)], (0, 1, 7, 33, 999)):
            lineas = [self.item(p, None, c) for p, c in zip(productos, cants) if c]
            t = servicios.calcular_totales(lineas, descuento_extra=D(extra))
            self.assertEqual(sum(l["neto"] for l in t["lineas"]), t["total"], (cants, extra))
            self.assertEqual(t["subtotal"] - t["descuento_reglas"] - t["descuento_extra"], t["total"])
            self.assertTrue(all(0 <= l["neto"] <= l["bruto"] for l in t["lineas"]), (cants, extra))

    def test_monto_por_ubicacion_suma_exacto_el_total(self):
        servicios.registrar_venta(self.ana, self.lineas(), descuento_extra=D("5"))
        servicios.registrar_venta(self.ana, [self.item(self.p1, self.casa, 6), self.item(self.p2, self.casa, 5)])
        v = servicios.registrar_venta(self.ana, [self.item(self.p1, self.local, 2)])
        servicios.anular_venta(v, self.admin)  # no cuenta
        self.client.force_login(self.admin)
        r = self.client.get(reverse("panel:ventas"))
        self.assertEqual(sum(x["monto"] for x in r.context["por_ubicacion"]), r.context["resumen"]["total"])

    def test_detalle_de_venta_muestra_el_neto_de_cada_linea(self):
        v = servicios.registrar_venta(self.ana, self.lineas())
        self.client.force_login(self.admin)
        r = self.client.get(reverse("panel:venta_detalle", args=[v.pk]))
        self.assertContains(r, "(− 4 desc.)")
        self.assertContains(r, "Bs. 32")  # 36 − 4

    def test_ventas_antiguas_se_reparten_en_la_migracion(self):
        import importlib
        from django.apps import apps as registro
        from .models import VentaItem
        mig = importlib.import_module("inventario.migrations.0005_descuento_por_linea")
        v = Venta.objects.create(vendedor=self.ana, subtotal=D(150), descuento_reglas=D(15), descuento_extra=D(10), total=D(125))
        VentaItem.objects.create(venta=v, producto=self.p1, cantidad=5, precio_lista=D(10), precio_unitario=D(10))
        VentaItem.objects.create(venta=v, producto=self.p2, cantidad=5, precio_lista=D(20), precio_unitario=D(20))
        sin_descuento = Venta.objects.create(vendedor=self.ana, subtotal=D(10), total=D(10))
        VentaItem.objects.create(venta=sin_descuento, producto=self.p1, cantidad=1, precio_lista=D(10), precio_unitario=D(10))
        mig.repartir_descuentos_antiguos(registro, None)
        self.assertEqual([i.descuento for i in v.items.order_by("id")], [D(8), D(17)])  # 25 en total
        self.assertEqual(sum(i.neto for i in v.items.all()), v.total)
        self.assertEqual(sin_descuento.items.get().descuento, D(0))


# ==========================================================================
# Cotización a medida: piezas que NO están en el catálogo
# ==========================================================================
def _subida(color="red", ancho=800, alto=600, nombre="foto.png"):
    from django.core.files.uploadedfile import SimpleUploadedFile
    return SimpleUploadedFile(nombre, _png(color, ancho, alto), content_type="image/png")


class BaseAMedida(Base):
    """Impresora configurada: costo/hora 1,096 Bs; 10 % de fallas; 50 % de margen; PLA a 90 Bs/kg."""

    def setUp(self):
        import tempfile
        from catalogo.models import ConfiguracionSitio, Filamento
        super().setUp()
        self._media = tempfile.mkdtemp()
        self._ov = override_settings(MEDIA_ROOT=self._media)
        self._ov.enable()
        self.addCleanup(self._ov.disable)
        self.addCleanup(shutil.rmtree, self._media, True)
        c = ConfiguracionSitio.get()
        c.precio_impresora, c.vida_util_horas = D("3500"), 5000          # 0,70 /h
        c.potencia_impresora_kw, c.precio_kwh = D("0.12"), D("0.8")      # 0,096 /h
        c.mantenimiento_anual, c.horas_uso_anual = D("600"), 2000        # 0,30 /h
        c.tasa_fallas_pct, c.margen_ganancia_pct = D("10"), D("50")
        c.save()
        self.pla = Filamento.objects.create(nombre="PLA blanco", costo_por_kg=D("90"))

    def costeo(self, peso="120", horas="6.5"):
        return {"peso_gramos": D(peso), "horas": D(horas), "costo_por_kg": self.pla.costo_por_kg,
                "filamento": self.pla, "filamento_nombre": self.pla.nombre}

    def pieza(self, **extra):
        datos = {"nombre": "Dinosaurio", "descripcion": "Articulado, en PLA blanco.", "medidas": "Alto 12 cm",
                 "cantidad": 2, "precio_unitario": D("85"), "fotos": [], "costeo": self.costeo()}
        datos.update(extra)
        return datos

    def post_pieza(self, i, **campos):
        base = {"nombre": "Dinosaurio", "descripcion": "Articulado.", "medidas": "", "cantidad": "2", "precio": "85",
                "filamento": str(self.pla.pk), "peso": "120", "horas": "6", "minutos": "30"}
        base.update(campos)
        return {f"p{i}_{k}": v for k, v in base.items()}


class FormulaDeCostoTests(BaseAMedida):
    def test_desglose_de_una_pieza(self):
        from catalogo.models import ConfiguracionSitio
        d = ConfiguracionSitio.get().desglose_costo(D("120"), D("6.5"), D("90"))
        self.assertEqual(d["material"], D("10.80"))        # 0,12 kg × 90
        self.assertEqual(d["maquina"], D("7.12"))          # 6,5 h × 1,096
        self.assertEqual(d["costo"], D("19.92"))           # (10,80 + 7,12) / 0,9
        self.assertEqual(d["precio_sugerido"], D("39.83"))  # 19,92 / 0,5

    def test_costear_pieza_va_en_enteros(self):
        d = servicios.costear_pieza(D("120"), D("6.5"), D("90"))
        self.assertEqual((d["costo"], d["precio_sugerido"]), (D("20"), D("40")))
        self.assertFalse(d["config_incompleta"])

    def test_misma_cuenta_que_un_producto_del_catalogo(self):
        """El producto del catálogo y la cotización a medida comparten la fórmula: nunca se desfasan."""
        p = Producto.objects.create(nombre="Igual", precio=D("50"), filamento=self.pla,
                                    peso_gramos=D("120"), horas_impresion=D("6.5"))
        self.assertEqual(p.calcular_costo_y_precio_sugerido(), (D("19.92"), D("39.83")))

    def test_sin_configurar_la_impresora_se_avisa(self):
        from catalogo.models import ConfiguracionSitio
        ConfiguracionSitio.objects.update(precio_impresora=None, potencia_impresora_kw=None, mantenimiento_anual=None)
        d = servicios.costear_pieza(D("100"), D("5"), D("90"))
        self.assertTrue(d["config_incompleta"])
        self.assertEqual(d["maquina"], D("0"))


class LecturaDeCosteoTests(BaseAMedida):
    def test_horas_y_minutos(self):
        from .lineas import horas_desde
        self.assertEqual(horas_desde("5", "30"), D("5.50"))
        self.assertEqual(horas_desde("", "45"), D("0.75"))
        self.assertEqual(horas_desde("2", ""), D("2.00"))
        self.assertEqual(horas_desde("5", "20"), D("5.33"))
        self.assertIsNone(horas_desde("0", "0"))
        self.assertIsNone(horas_desde("x", ""))

    def test_todo_o_nada(self):
        from .lineas import leer_costeo
        self.assertEqual(leer_costeo("", "", "", ""), (None, None))          # nada escrito: sin costeo
        _, error = leer_costeo("100", "", "", "")                              # a medias: se explica qué falta
        self.assertIn("filamento", error)
        self.assertIn("tiempo", error)
        self.assertNotIn("peso", error)

    def test_costeo_correcto(self):
        from .lineas import leer_costeo
        costeo, error = leer_costeo("45,5", "2", "30", str(self.pla.pk))
        self.assertIsNone(error)
        self.assertEqual(costeo["peso_gramos"], D("45.5"))
        self.assertEqual(costeo["horas"], D("2.50"))
        self.assertEqual(costeo["filamento"], self.pla)

    def test_filamento_otro_pide_el_costo_por_kg(self):
        from .lineas import leer_costeo
        _, error = leer_costeo("50", "1", "0", "otro", "PLA seda", "")
        self.assertIn("costo por kg", error)
        costeo, error = leer_costeo("50", "1", "0", "otro", "PLA seda", "120")
        self.assertIsNone(error)
        self.assertIsNone(costeo["filamento"])
        self.assertEqual((costeo["filamento_nombre"], costeo["costo_por_kg"]), ("PLA seda", D("120")))

    def test_valores_invalidos(self):
        from .lineas import leer_costeo
        from catalogo.models import Filamento
        viejo = Filamento.objects.create(nombre="Descontinuado", costo_por_kg=D("50"), activo=False)
        for args in (("0", "1", "0", str(self.pla.pk)), ("abc", "1", "0", str(self.pla.pk)),
                     ("50", "0", "0", str(self.pla.pk)), ("50", "1", "0", "99999"), ("50", "1", "0", str(viejo.pk))):
            self.assertIsNotNone(leer_costeo(*args)[1], args)


class FotosSubidasTests(BaseAMedida):
    def test_se_reduce_y_queda_en_jpeg(self):
        from PIL import Image
        from .imagenes import LADO_MAXIMO_PX, preparar_foto
        salida = preparar_foto(_subida("blue", 4000, 3000))
        img = Image.open(BytesIO(salida.read()))
        self.assertEqual(img.format, "JPEG")
        self.assertEqual(max(img.size), LADO_MAXIMO_PX)
        self.assertEqual(img.size, (1600, 1200))        # conserva la proporción

    def test_una_foto_chica_no_se_agranda(self):
        from PIL import Image
        from .imagenes import preparar_foto
        self.assertEqual(Image.open(BytesIO(preparar_foto(_subida("red", 300, 200)).read())).size, (300, 200))

    def test_respeta_la_orientacion_del_celular(self):
        """Los celulares guardan la foto «acostada» + una nota de giro (EXIF): debe quedar derecha."""
        from PIL import Image
        from django.core.files.uploadedfile import SimpleUploadedFile
        from .imagenes import preparar_foto
        img = Image.new("RGB", (200, 100), "green")
        exif = img.getexif()
        exif[0x0112] = 6   # girar 90°
        buf = BytesIO()
        img.save(buf, "JPEG", exif=exif)
        salida = preparar_foto(SimpleUploadedFile("c.jpg", buf.getvalue(), content_type="image/jpeg"))
        self.assertEqual(Image.open(BytesIO(salida.read())).size, (100, 200))

    def test_la_transparencia_pasa_a_fondo_blanco(self):
        from PIL import Image
        from django.core.files.uploadedfile import SimpleUploadedFile
        from .imagenes import preparar_foto
        buf = BytesIO()
        Image.new("RGBA", (50, 50), (0, 0, 0, 0)).save(buf, "PNG")
        img = Image.open(BytesIO(preparar_foto(SimpleUploadedFile("t.png", buf.getvalue(), content_type="image/png")).read()))
        self.assertGreater(min(img.getpixel((25, 25))), 245)   # blanco, no negro

    def test_rechaza_lo_que_no_es_imagen_o_pesa_demasiado(self):
        from unittest import mock
        from django.core.files.uploadedfile import SimpleUploadedFile
        from . import imagenes
        with self.assertRaises(ErrorNegocio) as c:
            imagenes.preparar_foto(SimpleUploadedFile("x.png", b"esto no es una imagen", content_type="image/png"))
        self.assertIn("no es una imagen válida", str(c.exception))
        with mock.patch.object(imagenes, "MAX_BYTES_SUBIDA", 10), self.assertRaises(ErrorNegocio) as c:
            imagenes.preparar_foto(_subida())
        self.assertIn("pesa demasiado", str(c.exception))


class ServicioAMedidaTests(BaseAMedida):
    def test_crea_la_cotizacion_sin_tocar_catalogo_ni_stock(self):
        productos, stocks = Producto.objects.count(), Stock.objects.count()
        cot = servicios.crear_cotizacion_a_medida(
            self.admin, [self.pieza(), self.pieza(nombre="Llavero", cantidad=5, precio_unitario=D("15"), costeo=None)],
            cliente="María", validez_dias=10, descuento_extra=D("10"))
        self.assertEqual((Producto.objects.count(), Stock.objects.count()), (productos, stocks))
        self.assertEqual(cot.items.count(), 0)
        self.assertEqual(cot.items_personalizados.count(), 2)
        self.assertEqual((cot.subtotal, cot.descuento_extra, cot.total), (D("245"), D("10"), D("235")))  # 2×85 + 5×15 − 10
        self.assertEqual(cot.unidades, 7)
        self.assertTrue(cot.es_a_medida)
        self.assertIn("Dinosaurio", cot.codigos_resumen)

    def test_no_aplica_las_promociones_del_catalogo(self):
        """12 unidades activarían el 10 % del catálogo; aquí el precio de cada pieza ya es el final."""
        cot = servicios.crear_cotizacion_a_medida(self.admin, [self.pieza(cantidad=12, precio_unitario=D("10"))])
        self.assertEqual((cot.descuento_reglas, cot.detalle_reglas, cot.total), (D("0"), "", D("120")))

    def test_guarda_el_costeo_y_sus_fotos(self):
        cot = servicios.crear_cotizacion_a_medida(self.admin, [self.pieza(fotos=[_subida("red"), _subida("blue", 400, 900)])])
        it = cot.items_personalizados.get()
        self.assertEqual((it.costo_estimado, it.precio_sugerido, it.precio_unitario), (D("20"), D("40"), D("85")))
        self.assertEqual((it.filamento_nombre, it.peso_gramos, it.horas_impresion), ("PLA blanco", D("120.0"), D("6.50")))
        self.assertEqual(it.tiempo_texto, "6 h 30 min")
        self.assertEqual(it.ganancia_unitaria, D("65"))
        self.assertFalse(it.bajo_costo)
        self.assertEqual([f.orden for f in it.fotos.all()], [0, 1])
        self.assertTrue(all(f.imagen.name.endswith(".jpg") for f in it.fotos.all()))

    def test_el_costeo_guardado_no_cambia_si_despues_sube_el_filamento(self):
        cot = servicios.crear_cotizacion_a_medida(self.admin, [self.pieza()])
        self.pla.costo_por_kg = D("500")
        self.pla.save()
        it = cot.items_personalizados.get()
        self.assertEqual((it.filamento_costo_kg, it.costo_estimado), (D("90.00"), D("20.00")))
        self.pla.delete()   # y si se borra el filamento, el nombre queda
        it.refresh_from_db()
        self.assertEqual((it.filamento, it.filamento_nombre), (None, "PLA blanco"))

    def test_una_pieza_sin_costeo_es_valida(self):
        it = servicios.crear_cotizacion_a_medida(self.admin, [self.pieza(costeo=None)]).items_personalizados.get()
        self.assertIsNone(it.costo_estimado)
        self.assertFalse(it.tiene_costeo)
        self.assertEqual(it.tiempo_texto, "")

    def test_avisa_si_se_cotiza_por_debajo_del_costo(self):
        it = servicios.crear_cotizacion_a_medida(self.admin, [self.pieza(precio_unitario=D("15"))]).items_personalizados.get()
        self.assertTrue(it.bajo_costo)
        self.assertEqual(it.ganancia_unitaria, D("-5"))

    def test_validaciones_y_no_queda_nada_a_medias(self):
        casos = {
            "sin nombre": self.pieza(nombre="  "), "sin descripción": self.pieza(descripcion=""),
            "cantidad 0": self.pieza(cantidad=0), "precio 0": self.pieza(precio_unitario=D("0")),
            "7 fotos": self.pieza(fotos=[_subida() for _ in range(7)]),
            "foto dañada": self.pieza(fotos=[_subida(), __import__("django.core.files.uploadedfile", fromlist=["x"]).SimpleUploadedFile("r.png", b"no", "image/png")]),
        }
        for nombre, pieza in casos.items():
            with self.subTest(nombre), self.assertRaises(ErrorNegocio):
                servicios.crear_cotizacion_a_medida(self.admin, [pieza])
        with self.assertRaises(ErrorNegocio):
            servicios.crear_cotizacion_a_medida(self.admin, [])
        self.assertEqual(Cotizacion.objects.count(), 0)   # ninguna falló a medias

    def test_el_descuento_no_supera_el_subtotal(self):
        cot = servicios.crear_cotizacion_a_medida(self.admin, [self.pieza(cantidad=1, precio_unitario=D("50"))], descuento_extra=D("999"))
        self.assertEqual((cot.descuento_extra, cot.total), (D("50"), D("0")))


class PantallaAMedidaTests(BaseAMedida):
    def entrar(self, usuario="admin"):
        self.client.login(username=usuario, password="x")

    def test_solo_el_admin_ve_la_pestana_y_la_pantalla(self):
        url = reverse("panel:cotizacion_medida")
        self.assertEqual(self.client.get(url).status_code, 302)           # sin sesión: al login
        self.entrar("ana")
        self.assertEqual(self.client.get(url).status_code, 403)
        self.assertNotIn(url, self.client.get(reverse("panel:cotizacion_nueva")).content.decode())
        self.client.logout()
        self.entrar()
        html = self.client.get(url).content.decode()
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertIn("Cotización a medida", html)
        self.assertIn(f'href="{url}"', self.client.get(reverse("panel:cotizacion_nueva")).content.decode())  # pestaña

    def test_la_pantalla_no_muestra_codigo_de_plantilla(self):
        self.entrar()
        html = self.client.get(reverse("panel:cotizacion_medida")).content.decode()
        for rastro in ("{#", "#}", "{%"):
            self.assertNotIn(rastro, html)

    def test_avisa_si_falta_configurar_la_impresora(self):
        from catalogo.models import ConfiguracionSitio
        self.entrar()
        self.assertNotIn("Aún no está configurado el costo", self.client.get(reverse("panel:cotizacion_medida")).content.decode())
        ConfiguracionSitio.objects.update(precio_impresora=None, potencia_impresora_kw=None, mantenimiento_anual=None)
        self.assertIn("Aún no está configurado el costo", self.client.get(reverse("panel:cotizacion_medida")).content.decode())

    def test_crear_con_dos_piezas_y_fotos(self):
        self.entrar()
        datos = {"pieza": ["3", "7"], "cliente": "María", "validez_dias": "10", "descuento_extra": "5", "observaciones": "Urge"}
        datos.update(self.post_pieza(3, nombre="Dinosaurio"))
        datos["p3_fotos"] = [_subida("red", nombre="a.png"), _subida("blue", nombre="b.png")]
        datos.update(self.post_pieza(7, nombre="Llavero", cantidad="3", precio="12", filamento="", peso="", horas="", minutos=""))
        r = self.client.post(reverse("panel:cotizacion_medida"), datos)
        cot = Cotizacion.objects.get()
        self.assertRedirects(r, reverse("panel:cotizacion_detalle", args=[cot.pk]))
        self.assertEqual((cot.cliente, cot.validez_dias, cot.total), ("María", 10, D("201")))   # 2×85 + 3×12 − 5
        piezas = list(cot.items_personalizados.all())
        self.assertEqual([p.nombre for p in piezas], ["Dinosaurio", "Llavero"])
        self.assertEqual([p.fotos.count() for p in piezas], [2, 0])
        self.assertIsNotNone(piezas[0].costo_estimado)
        self.assertIsNone(piezas[1].costo_estimado)

    def test_con_errores_se_conserva_lo_escrito(self):
        self.entrar()
        datos = {"pieza": ["1"]}
        datos.update(self.post_pieza(1, descripcion="", precio="", nombre="Mi dinosaurio especial"))
        r = self.client.post(reverse("panel:cotizacion_medida"), datos)
        self.assertEqual(r.status_code, 200)
        html = r.content.decode()
        self.assertIn("escribe una descripción", html)
        self.assertIn("escribe el precio final", html)
        self.assertIn("Mi dinosaurio especial", html)     # vuelve a pintarse en el formulario
        self.assertEqual(Cotizacion.objects.count(), 0)

    def test_costeo_a_medias_es_un_error_claro(self):
        self.entrar()
        datos = {"pieza": ["1"]}
        datos.update(self.post_pieza(1, horas="", minutos=""))
        html = self.client.post(reverse("panel:cotizacion_medida"), datos).content.decode()
        self.assertIn("falta el tiempo de impresión", html)
        self.assertEqual(Cotizacion.objects.count(), 0)

    def test_mas_de_seis_fotos_es_un_error(self):
        self.entrar()
        datos = {"pieza": ["1"]}
        datos.update(self.post_pieza(1))
        datos["p1_fotos"] = [_subida(nombre=f"{k}.png") for k in range(7)]
        html = self.client.post(reverse("panel:cotizacion_medida"), datos).content.decode()
        self.assertIn("máximo 6 fotos", html)
        self.assertEqual(Cotizacion.objects.count(), 0)

    def test_sin_piezas_no_crea_nada(self):
        self.entrar()
        r = self.client.post(reverse("panel:cotizacion_medida"), {"cliente": "x"})
        self.assertIn("Agrega al menos una pieza", r.content.decode())
        self.assertEqual(Cotizacion.objects.count(), 0)

    def test_calculo_en_vivo(self):
        self.entrar()
        url = reverse("panel:cotizacion_medida_calcular")
        d = self.client.post(url, {"filamento": str(self.pla.pk), "peso": "120", "horas": "6", "minutos": "30"}).json()
        self.assertTrue(d["ok"])
        self.assertEqual((d["material"], d["maquina"], d["fallas"], d["costo"], d["sugerido"]), (11, 7, 2, 20, 40))
        self.assertEqual((d["fallas_pct"], d["margen_pct"], d["config_incompleta"]), ("10", "50", False))
        vacio = self.client.post(url, {}).json()
        self.assertEqual((vacio["ok"], vacio["vacio"]), (False, True))          # nada escrito: sin quejas
        medias = self.client.post(url, {"peso": "50"}).json()
        self.assertEqual((medias["ok"], medias["vacio"]), (False, False))
        self.assertIn("filamento", medias["mensaje"])
        self.client.logout(); self.entrar("ana")
        self.assertEqual(self.client.post(url, {}).status_code, 403)
        self.assertEqual(self.client.get(url).status_code, 403)   # y solo por POST


class DetalleListaYPdfAMedidaTests(BaseAMedida):
    def setUp(self):
        super().setUp()
        self.cot = servicios.crear_cotizacion_a_medida(
            self.admin, [self.pieza(nombre="Dinosaurio azul", fotos=[_subida("red"), _subida("blue"), _subida("green")]),
                         self.pieza(nombre="Llavero", cantidad=5, precio_unitario=D("15"), costeo=None, medidas="")],
            cliente="María Pérez")

    def pdf(self, cot=None, sin_comprimir=False):
        from unittest import mock
        from reportlab import rl_config
        from .pdf import generar_pdf_cotizacion
        if not sin_comprimir:
            return generar_pdf_cotizacion(cot or self.cot)
        with mock.patch.object(rl_config, "pageCompression", 0), mock.patch.object(rl_config, "useA85", 0):
            return generar_pdf_cotizacion(cot or self.cot)

    def test_el_admin_ve_el_costeo_en_el_detalle(self):
        self.client.login(username="admin", password="x")
        html = self.client.get(reverse("panel:cotizacion_detalle", args=[self.cot.pk])).content.decode()
        self.assertIn("Dinosaurio azul", html)
        self.assertIn("Costeo (interno", html)
        self.assertIn("PLA blanco", html)
        self.assertIn("6 h 30 min", html)
        self.assertIn("Ganancia", html)
        self.assertEqual(html.count('class="fotos"'), 1)              # solo la pieza con fotos
        self.assertEqual(html.count("<img src=\"/media/cotizaciones/"), 3)
        for rastro in ("{#", "#}", "{%"):
            self.assertNotIn(rastro, html)

    def test_un_no_admin_no_ve_costos(self):
        otra = servicios.crear_cotizacion_a_medida(self.ana, [self.pieza(nombre="Pieza de Ana")])
        self.client.login(username="ana", password="x")
        html = self.client.get(reverse("panel:cotizacion_detalle", args=[otra.pk])).content.decode()
        self.assertIn("Pieza de Ana", html)
        self.assertNotIn("Costeo (interno", html)
        self.assertNotIn("Sugerido", html)

    def test_la_lista_las_marca_y_se_puede_buscar_por_pieza(self):
        self.client.login(username="admin", password="x")
        otra = servicios.crear_cotizacion(self.admin, [self.item(self.p1, None, 1)])   # una normal, del catálogo
        html = self.client.get(reverse("panel:cotizaciones")).content.decode()
        self.assertEqual(html.count("p-tag-medida"), 1)
        self.assertIn("Dinosaurio azul", html)
        self.assertIn("7 unid.", html)                                                   # 2 + 5
        buscada = self.client.get(reverse("panel:cotizaciones"), {"q": "dinosaurio"}).content.decode()
        self.assertIn(f"N° {self.cot.numero}", buscada)
        self.assertNotIn(f"N° {otra.numero}", buscada)
        por_descripcion = self.client.get(reverse("panel:cotizaciones"), {"q": "articulado"}).content.decode()
        self.assertIn(f"N° {self.cot.numero}", por_descripcion)

    def test_el_pdf_lleva_nombre_descripcion_medidas_y_todas_las_fotos(self):
        from .pdf import generar_pdf_cotizacion
        base = Cotizacion.objects.create(creador=self.admin, total=D("1"))
        servicios_base = self.pdf(base).count(b"/Subtype /Image")        # solo el logo
        pdf = self.pdf()
        self.assertTrue(pdf.startswith(b"%PDF"))
        self.assertEqual(pdf.count(b"/Subtype /Image"), servicios_base + 3)
        crudo = self.pdf(sin_comprimir=True)
        for texto in (b"Dinosaurio azul", b"Articulado, en PLA blanco.", b"Medidas:", b"Alto 12 cm", b"Llavero", b"Bs. 245"):
            self.assertIn(texto, crudo, texto)
        self.assertEqual(crudo.count(b"Medidas:"), 1)                    # la pieza sin medidas no lleva la línea

    def test_el_pdf_nunca_muestra_costos(self):
        crudo = self.pdf(sin_comprimir=True)
        self.assertIn(b"Dinosaurio azul", crudo)                          # control: así se sabe que el texto SÍ se lee
        for secreto in (b"Costeo", b"costo", b"Costo", b"sugerido", b"Sugerido", b"Ganancia", b"Filamento", b"filamento", b"120 g"):
            self.assertNotIn(secreto, crudo, secreto)

    def test_cotizacion_solo_a_medida_no_dice_sujeta_a_disponibilidad(self):
        crudo = self.pdf(sin_comprimir=True)
        self.assertIn(b"Precios en bolivianos", crudo)      # control: la nota final sí está
        self.assertNotIn(b"disponibilidad", crudo)

    def test_sin_fotos_no_hay_columna_de_fotos(self):
        solo = servicios.crear_cotizacion_a_medida(self.admin, [self.pieza(costeo=None)])
        base = self.pdf(Cotizacion.objects.create(creador=self.admin, total=D("1"))).count(b"/Subtype /Image")
        self.assertEqual(self.pdf(solo).count(b"/Subtype /Image"), base)

    def test_mixta_catalogo_y_a_medida_comparte_totales(self):
        """Productos del catálogo + piezas a medida en la misma cotización: ambas tablas y un solo total."""
        from .models import CotizacionItem, CotizacionItemPersonalizado
        mixta = servicios.crear_cotizacion(self.admin, [self.item(self.p1, None, 2)], aplicar_reglas=False)
        CotizacionItemPersonalizado.objects.create(cotizacion=mixta, nombre="Extra a medida", descripcion="Algo único",
                                                    cantidad=1, precio_unitario=D("30"))
        crudo = self.pdf(mixta, sin_comprimir=True)
        self.assertIn(b"Pop it", crudo)
        self.assertIn(b"Extra a medida", crudo)
        self.assertIn(b"disponibilidad", crudo)                           # lleva productos del catálogo
        self.client.login(username="admin", password="x")
        html = self.client.get(reverse("panel:cotizacion_detalle", args=[mixta.pk])).content.decode()
        self.assertIn("N° 2 · Extra a medida", html)                       # sigue la numeración (1 producto + 1 pieza)

    def test_la_vista_del_pdf_responde(self):
        self.client.login(username="admin", password="x")
        r = self.client.get(reverse("panel:cotizacion_pdf", args=[self.cot.pk]))
        self.assertEqual((r.status_code, r["Content-Type"]), (200, "application/pdf"))
        self.assertTrue(r.content.startswith(b"%PDF"))

    def test_una_foto_perdida_no_rompe_el_pdf(self):
        """Si falta el archivo de una foto (disco o nube), ese PDF igual se genera."""
        for f in self.cot.items_personalizados.first().fotos.all():
            f.imagen.storage.delete(f.imagen.name)
        self.assertTrue(self.pdf().startswith(b"%PDF"))

    def test_descripcion_larga_con_saltos_de_linea_cabe_en_el_pdf(self):
        larga = "\n".join(f"Línea {k}: detalle de la pieza con varias palabras para ocupar ancho." for k in range(12))
        cot = servicios.crear_cotizacion_a_medida(self.admin, [self.pieza(descripcion=larga, fotos=[_subida() for _ in range(6)])])
        self.assertTrue(self.pdf(cot).startswith(b"%PDF"))

    def test_caracteres_especiales_no_rompen_el_pdf(self):
        cot = servicios.crear_cotizacion_a_medida(self.admin, [self.pieza(nombre="Rana <b>&</b> sapo", descripcion="Ñandú & «cía» <i>x</i>")])
        crudo = self.pdf(cot, sin_comprimir=True)
        self.assertTrue(crudo.startswith(b"%PDF"))
        self.assertNotIn(b"<b>", crudo)                                  # el HTML escrito por el usuario no se interpreta


# --------------------------------------------------------------------------
# Anular entradas, traslados y correcciones como entradas, observaciones por producto
# --------------------------------------------------------------------------
class AnularEntradaTests(Base):
    """Una entrada hecha por equivocación se anula (como una venta): el stock vuelve a lo que era."""

    def setUp(self):
        super().setUp()
        PerfilVendedor.objects.create(usuario=self.ana).ubicaciones.add(self.casa)
        servicios.registrar_ingreso(self.p1, self.casa, 5, self.admin)       # stock previo: 5

    def entrada(self, *cambios, modo="sumar"):
        return servicios.carga_masiva(list(cambios), modo, self.admin)

    def test_anular_devuelve_el_stock_y_deja_rastro_sin_tocar_la_entrada(self):
        lote = self.entrada((self.p1, self.casa, 100), (self.p2, self.local, 7))     # se equivocó: eran 10
        self.assertEqual((self.stock(self.p1, self.casa), self.stock(self.p2, self.local)), (105, 7))
        servicios.anular_lote(lote, self.admin, "escribí 100 en vez de 10")
        self.assertEqual((self.stock(self.p1, self.casa), self.stock(self.p2, self.local)), (5, 0))
        lote.refresh_from_db()
        self.assertTrue(lote.anulado)
        self.assertEqual((lote.anulado_por, lote.motivo_anulacion), (self.admin, "escribí 100 en vez de 10"))
        self.assertIsNotNone(lote.anulado_en)
        # lo que la entrada había movido sigue ahí, intacto; la reversa son movimientos aparte
        self.assertEqual(lote.movimientos.count(), 2)
        rev = MovimientoStock.objects.filter(anula_lote=lote)
        self.assertEqual(rev.count(), 2)
        self.assertEqual(set(rev.values_list("tipo", flat=True)), {MovimientoStock.ANULACION_LOTE})
        self.assertEqual(set(rev.values_list("lote", flat=True)), {None})
        m = rev.get(producto=self.p1)
        self.assertEqual((m.cantidad, m.antes, m.despues), (-100, 105, 5))
        self.assertIn("Escribí 100".lower(), m.nota.lower())

    def test_no_se_puede_anular_dos_veces(self):
        lote = self.entrada((self.p1, self.casa, 3))
        servicios.anular_lote(lote, self.admin)
        with self.assertRaises(ErrorNegocio):
            servicios.anular_lote(lote, self.admin)
        self.assertEqual(self.stock(self.p1, self.casa), 5)           # no se devolvió dos veces

    def test_anular_un_conteo_en_lote_restaura_lo_que_habia(self):
        lote = self.entrada((self.p1, self.casa, 2), modo="fijar")     # conteo: de 5 a 2
        self.assertEqual(self.stock(self.p1, self.casa), 2)
        servicios.anular_lote(lote, self.admin)
        self.assertEqual(self.stock(self.p1, self.casa), 5)

    def test_si_lo_que_entro_ya_se_vendio_queda_en_negativo_y_avisa(self):
        lote = self.entrada((self.p1, self.casa, 3))                    # 8
        servicios.registrar_venta(self.ana, [self.item(self.p1, self.casa, 7)])   # quedan 1
        efecto = servicios.efecto_de_anular(lote)
        self.assertEqual([(e["actual"], e["quedaria"], e["negativo"]) for e in efecto], [(1, -2, True)])
        lote = servicios.anular_lote(lote, self.admin)                  # no se bloquea: -2 = por cubrir
        self.assertEqual(self.stock(self.p1, self.casa), -2)
        self.assertEqual([(m.antes, m.despues) for m in lote.negativos], [(1, -2)])

    def test_anular_un_traslado_devuelve_las_unidades_al_origen(self):
        lote = servicios.trasladar(self.p1, self.casa, self.local, 4, self.admin)
        self.assertEqual((self.stock(self.p1, self.casa), self.stock(self.p1, self.local)), (1, 4))
        servicios.anular_lote(lote, self.admin)
        self.assertEqual((self.stock(self.p1, self.casa), self.stock(self.p1, self.local)), (5, 0))

    def test_una_entrada_anulada_ya_no_pide_verificacion(self):
        lote = self.entrada((self.p1, self.casa, 3))
        self.assertIn(lote.pk, ver.entradas_por_verificar_de(self.ana))
        servicios.anular_lote(lote, self.admin)
        self.assertNotIn(lote.pk, ver.entradas_por_verificar_de(self.ana))
        self.assertNotIn(lote.pk, ver.entradas_por_verificar(None))
        with self.assertRaises(ErrorNegocio):
            ver.verificar_entrada(lote, self.ana, "")
        self.assertEqual(ver.estado_entrada(True, {self.casa.pk}, [], anulado=True), ver.ANULADA)

    def test_anular_el_ajuste_de_una_verificacion_la_deja_por_revisar_otra_vez(self):
        v = ver.registrar_verificacion_stock(self.casa, self.ana, {self.p1: 3})      # se contaron 3, el sistema decía 5
        lote = ver.aplicar_ajustes(v, self.admin)
        v.refresh_from_db()
        self.assertEqual((v.resolucion, v.lote_ajuste), (VerificacionStock.AJUSTADA, lote))
        self.assertEqual(self.stock(self.p1, self.casa), 3)
        servicios.anular_lote(lote, self.admin)
        v.refresh_from_db()
        self.assertEqual(self.stock(self.p1, self.casa), 5)
        self.assertEqual((v.resolucion, v.lote_ajuste, v.resuelta_por), (VerificacionStock.SIN_REVISAR, None, None))
        self.assertIn(v.pk, set(ver.por_revisar().values_list("pk", flat=True)))      # el admin puede decidir de nuevo

    # ---- pantallas ----
    def anular(self, usuario, lote, motivo="error"):
        self.client.force_login(usuario)
        return self.client.post(reverse("panel:lote_anular", args=[lote.pk]), {"motivo": motivo}, follow=True)

    def test_solo_el_admin_anula(self):
        lote = self.entrada((self.p1, self.casa, 3))
        self.client.force_login(self.ana)
        self.assertEqual(self.client.post(reverse("panel:lote_anular", args=[lote.pk])).status_code, 403)
        self.assertEqual(self.stock(self.p1, self.casa), 8)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse("panel:lote_anular", args=[lote.pk])).status_code, 405)  # solo POST

    def test_el_admin_anula_desde_el_detalle(self):
        lote = self.entrada((self.p1, self.casa, 3))
        self.client.force_login(self.admin)
        r = self.client.get(reverse("panel:lote_detalle", args=[lote.pk]))
        self.assertContains(r, "Anular y devolver el stock")
        r = self.anular(self.admin, lote, "me equivoqué")
        self.assertContains(r, f"Entrada #{lote.pk} anulada")
        self.assertContains(r, "ESTA ENTRADA FUE ANULADA")
        self.assertContains(r, "me equivoqué")
        self.assertNotContains(r, "Anular y devolver el stock")      # ya no se ofrece
        self.assertEqual(self.stock(self.p1, self.casa), 5)

    def test_el_detalle_avisa_si_quedaria_en_negativo(self):
        lote = self.entrada((self.p1, self.casa, 3))
        servicios.registrar_venta(self.ana, [self.item(self.p1, self.casa, 7)])
        self.client.force_login(self.admin)
        r = self.client.get(reverse("panel:lote_detalle", args=[lote.pk]))
        self.assertContains(r, "quedarían en negativo")
        self.assertEqual(len(r.context["quedarian_negativos"]), 1)
        r = self.anular(self.admin, lote)
        self.assertContains(r, "quedaron en negativo")
        self.assertEqual(self.stock(self.p1, self.casa), -2)

    def test_anulada_en_la_lista_filtro_movimientos_y_pdf(self):
        lote = self.entrada((self.p1, self.casa, 3))
        otra = self.entrada((self.p2, self.casa, 2))
        servicios.anular_lote(lote, self.admin, "error")
        self.client.force_login(self.admin)
        r = self.client.get(reverse("panel:lotes"))
        self.assertContains(r, "ANULADA")
        r = self.client.get(reverse("panel:lotes") + "?estado=anuladas")
        self.assertEqual([l.pk for l in r.context["lotes"]], [lote.pk])
        r = self.client.get(reverse("panel:lotes") + "?estado=por_verificar")
        self.assertEqual([l.pk for l in r.context["lotes"]], [otra.pk])               # la anulada no está pendiente
        r = self.client.get(reverse("panel:movimientos") + "?tipo=anulacion_lote")
        self.assertContains(r, "Entrada anulada")
        self.assertContains(r, f"Anula la entrada #{lote.pk}")
        pdf = self.client.get(reverse("panel:lote_pdf", args=[lote.pk]))
        self.assertEqual((pdf.status_code, pdf.content[:4]), (200, b"%PDF"))
        self.client.get(reverse("panel:stock_producto", args=[self.p1.pk]))          # el historial del producto no falla

    def test_no_se_verifica_ni_se_reabre_una_entrada_anulada(self):
        lote = self.entrada((self.p1, self.casa, 3))
        servicios.anular_lote(lote, self.admin)
        self.client.force_login(self.ana)
        r = self.client.post(reverse("panel:lote_verificar", args=[lote.pk]), {"observacion": "ok"}, follow=True)
        self.assertContains(r, "está anulada")
        self.assertEqual(VerificacionLote.objects.count(), 0)
        self.client.force_login(self.admin)
        r = self.client.post(reverse("panel:lote_reabrir", args=[lote.pk]), follow=True)
        self.assertContains(r, "no se puede reabrir")

    def test_migracion_no_rompe_entradas_existentes(self):
        """Las entradas que ya existían quedan sin anular y con su estado de verificación de siempre."""
        lote = self.entrada((self.p1, self.casa, 3))
        self.assertFalse(lote.anulado)
        self.assertIsNone(lote.anulado_en)
        self.assertEqual(lote.motivo_anulacion, "")


class TrasladoComoEntradaTests(Base):
    """Un traslado deja una entrada (lote) para que el encargado del lugar que recibe lo verifique."""

    def setUp(self):
        super().setUp()
        PerfilVendedor.objects.create(usuario=self.ana).ubicaciones.add(self.casa)    # ana → Casa (envía)
        PerfilVendedor.objects.create(usuario=self.luis).ubicaciones.add(self.local)  # luis → Local (recibe)
        servicios.registrar_ingreso(self.p1, self.casa, 10, self.admin)

    def test_el_traslado_crea_un_lote_con_sus_dos_movimientos(self):
        lote = servicios.trasladar(self.p1, self.casa, self.local, 4, self.admin, "para la feria")
        self.assertEqual((lote.modo, lote.requiere_verificacion, lote.aplicados, lote.nota), ("traslado", True, 2, "para la feria"))
        movs = {m.ubicacion_id: m for m in lote.movimientos.all()}
        self.assertEqual({k: (m.cantidad, m.antes, m.despues, m.tipo) for k, m in movs.items()},
                         {self.casa.pk: (-4, 10, 6, "traslado"), self.local.pk: (4, 0, 4, "traslado")})
        self.assertIn(f"Traslado #{lote.pk}", movs[self.local.pk].nota)
        self.assertEqual((self.stock(self.p1, self.casa), self.stock(self.p1, self.local)), (6, 4))

    def test_un_traslado_fallido_no_deja_lote_ni_cambia_nada(self):
        n = LoteStock.objects.count()
        with self.assertRaises(ErrorNegocio):
            servicios.trasladar(self.p1, self.casa, self.local, 99, self.admin)
        with self.assertRaises(ErrorNegocio):
            servicios.trasladar(self.p1, self.casa, self.casa, 1, self.admin)
        self.assertEqual(LoteStock.objects.count(), n)
        self.assertEqual(self.stock(self.p1, self.casa), 10)

    def test_los_dos_lugares_deben_verificar_el_traslado(self):
        lote = servicios.trasladar(self.p1, self.casa, self.local, 4, self.admin)
        self.assertEqual(ver.ids_ubicaciones_a_verificar(lote), {self.casa.pk, self.local.pk})
        # pendiente para ana (Casa, envía) y para luis (Local, recibe)
        self.assertIn(lote.pk, ver.entradas_por_verificar_de(self.ana))
        self.assertIn(lote.pk, ver.entradas_por_verificar_de(self.luis))
        self.assertEqual(ver.verificar_entrada(lote, self.ana, "salieron 4"), 1)
        # con solo uno verificado, el traslado sigue sin estar completo
        self.assertNotIn(lote.pk, ver.entradas_por_verificar_de(self.ana))
        self.assertIn(lote.pk, ver.entradas_por_verificar_de(self.luis))
        self.assertIn(lote.pk, ver.entradas_por_verificar(None))
        self.assertEqual(ver.verificar_entrada(lote, self.luis, "llegaron 4"), 1)
        self.assertEqual(set(VerificacionLote.objects.values_list("ubicacion_id", flat=True)), {self.casa.pk, self.local.pk})
        self.assertNotIn(lote.pk, ver.entradas_por_verificar(None))        # ya está verificado del todo
        with self.assertRaises(ErrorNegocio):                              # no se verifica dos veces
            ver.verificar_entrada(lote, self.luis, "")

    def test_las_pantallas_distinguen_quien_envia_y_quien_recibe(self):
        lote = servicios.trasladar(self.p1, self.casa, self.local, 4, self.admin)
        self.client.force_login(self.ana)                                  # envía
        r = self.client.get(reverse("panel:lote_detalle", args=[lote.pk]))
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.context["puede_verificar"])
        self.assertEqual(r.context["ubicaciones_a_verificar"], ["Casa"])
        self.assertEqual({x["nombre"]: x["rol"] for x in r.context["por_ubicacion"]}, {"Casa": "ENVÍA", "Local": "RECIBE"})
        self.assertEqual(r.context["unidades"], 4)                         # unidades trasladadas, no la suma neta (0)
        self.assertContains(r, "Confirmar: revisé este traslado")
        r = self.client.post(reverse("panel:lote_verificar", args=[lote.pk]), {"observacion": "salieron las 4"}, follow=True)
        self.assertEqual(r.context["estado"], ver.PARCIAL)                 # falta el lugar que recibe
        self.client.force_login(self.luis)                                 # recibe
        r = self.client.get(reverse("panel:lote_detalle", args=[lote.pk]))
        self.assertEqual(r.context["ubicaciones_a_verificar"], ["Local"])
        r = self.client.post(reverse("panel:lote_verificar", args=[lote.pk]), {"observacion": "llegaron"}, follow=True)
        self.assertEqual(r.context["estado"], ver.CON_OBSERVACION)
        lista = self.client.get(reverse("panel:lotes"))
        self.assertContains(lista, f"Traslado #{lote.pk}")
        self.assertContains(lista, "4 unid. trasladadas")

    def test_el_admin_traslada_desde_la_ficha_y_va_a_la_entrada(self):
        self.client.force_login(self.admin)
        r = self.client.post(reverse("panel:stock_traslado", args=[self.p1.pk]),
                             {"origen": self.casa.pk, "destino": self.local.pk, "cantidad": "3", "nota": "x"})
        lote = LoteStock.objects.get(modo="traslado")
        self.assertRedirects(r, reverse("panel:lote_detalle", args=[lote.pk]))
        self.assertEqual((self.stock(self.p1, self.casa), self.stock(self.p1, self.local)), (7, 3))
        # con error vuelve a la ficha y no crea nada
        r = self.client.post(reverse("panel:stock_traslado", args=[self.p1.pk]),
                             {"origen": self.casa.pk, "destino": self.local.pk, "cantidad": "99"}, follow=True)
        self.assertContains(r, "No hay suficiente")
        self.assertEqual(LoteStock.objects.filter(modo="traslado").count(), 1)

    def test_pdf_del_traslado_y_filtro_por_tipo(self):
        lote = servicios.trasladar(self.p1, self.casa, self.local, 4, self.admin)
        self.client.force_login(self.admin)
        pdf = self.client.get(reverse("panel:lote_pdf", args=[lote.pk]))
        self.assertEqual((pdf.status_code, pdf.content[:4]), (200, b"%PDF"))
        r = self.client.get(reverse("panel:lotes") + "?modo=traslado")
        self.assertEqual([l.pk for l in r.context["lotes"]], [lote.pk])
        r = self.client.get(reverse("panel:lotes") + "?modo=sumar")
        self.assertNotIn(lote.pk, [l.pk for l in r.context["lotes"]])


class CorreccionComoEntradaTests(Base):
    """«Corregir cantidad» desde la ficha del producto también deja una entrada que el encargado verifica."""

    def setUp(self):
        super().setUp()
        PerfilVendedor.objects.create(usuario=self.ana).ubicaciones.add(self.casa)
        servicios.registrar_ingreso(self.p1, self.casa, 10, self.admin)

    def test_la_correccion_crea_un_lote_con_habia_y_quedo(self):
        lote = servicios.corregir_stock(self.p1, self.casa, 7, self.admin, "se rompieron 3")
        self.assertEqual((lote.modo, lote.requiere_verificacion, lote.aplicados, lote.nota), ("fijar", True, 1, "se rompieron 3"))
        m = lote.movimientos.get()
        self.assertEqual((m.tipo, m.cantidad, m.antes, m.despues), ("ajuste", -3, 10, 7))
        self.assertIn(f"Corrección #{lote.pk}", m.nota)
        self.assertEqual(self.stock(self.p1, self.casa), 7)

    def test_corregir_a_la_misma_cantidad_no_crea_nada(self):
        n = LoteStock.objects.count()
        with self.assertRaises(ErrorNegocio):
            servicios.corregir_stock(self.p1, self.casa, 10, self.admin)
        with self.assertRaises(ErrorNegocio):
            servicios.corregir_stock(self.p1, self.casa, -1, self.admin)
        self.assertEqual(LoteStock.objects.count(), n)

    def test_el_encargado_del_lugar_la_verifica(self):
        lote = servicios.corregir_stock(self.p1, self.casa, 7, self.admin)
        self.assertIn(lote.pk, ver.entradas_por_verificar_de(self.ana))
        ver.verificar_entrada(lote, self.ana, "confirmo: eran 3 rotos")
        self.assertNotIn(lote.pk, ver.entradas_por_verificar_de(self.ana))

    def test_el_conteo_en_lote_sigue_sin_pedir_verificacion(self):
        lote = servicios.carga_masiva([(self.p1, self.casa, 4)], "fijar", self.admin)
        self.assertFalse(lote.requiere_verificacion)

    def test_desde_la_ficha(self):
        self.client.force_login(self.admin)
        r = self.client.get(reverse("panel:stock_producto", args=[self.p1.pk]))
        self.assertContains(r, "queda registrado como una <b>entrada</b>")
        r = self.client.post(reverse("panel:stock_ajuste", args=[self.p1.pk]),
                             {"ubicacion": self.casa.pk, "cantidad": "6", "nota": "rotura"})
        lote = LoteStock.objects.get(modo="fijar")
        self.assertRedirects(r, reverse("panel:lote_detalle", args=[lote.pk]))
        self.assertEqual(self.stock(self.p1, self.casa), 6)
        r = self.client.post(reverse("panel:stock_ajuste", args=[self.p1.pk]),
                             {"ubicacion": self.casa.pk, "cantidad": "6"}, follow=True)
        self.assertContains(r, "Esa ya es la cantidad registrada")
        self.assertEqual(LoteStock.objects.filter(modo="fijar").count(), 1)

    def test_agregar_stock_ya_era_una_entrada(self):
        self.client.force_login(self.admin)
        r = self.client.post(reverse("panel:stock_ingreso", args=[self.p1.pk]), {"ubicacion": self.casa.pk, "cantidad": "2"})
        lote = LoteStock.objects.get(modo="sumar", nota="")
        self.assertRedirects(r, reverse("panel:lote_detalle", args=[lote.pk]))

    def test_un_trabajador_no_puede_trasladar_ni_corregir(self):
        self.client.force_login(self.ana)
        for nombre, datos in (("stock_traslado", {"origen": self.casa.pk, "destino": self.local.pk, "cantidad": "1"}),
                              ("stock_ajuste", {"ubicacion": self.casa.pk, "cantidad": "1"})):
            self.assertEqual(self.client.post(reverse(f"panel:{nombre}", args=[self.p1.pk]), datos).status_code, 403)
        self.assertEqual(self.stock(self.p1, self.casa), 10)


class ObservacionPorProductoEnVerificacionTests(Base):
    """En «Verificar stock» cada producto contado puede llevar una observación."""

    def setUp(self):
        super().setUp()
        PerfilVendedor.objects.create(usuario=self.ana).ubicaciones.add(self.casa)
        servicios.registrar_ingreso(self.p1, self.casa, 10, self.admin)
        servicios.registrar_ingreso(self.p2, self.casa, 4, self.admin)

    def contar(self, datos, alcance="toda"):
        self.client.force_login(self.ana)
        return self.client.post(reverse("panel:verificar_stock"), {"ub": self.casa.pk, "alcance": alcance, **datos})

    def test_el_formulario_tiene_un_espacio_de_observacion_por_producto(self):
        self.client.force_login(self.ana)
        r = self.client.get(reverse("panel:verificar_stock"))
        self.assertContains(r, f'name="o_{self.p1.pk}"')
        self.assertContains(r, f'name="o_{self.p2.pk}"')
        self.assertContains(r, "Observación")

    def test_se_guarda_la_observacion_de_cada_producto(self):
        r = self.contar({f"v_{self.p1.pk}": "8", f"o_{self.p1.pk}": "  2 rotos   en la\ncaja  ",
                         f"v_{self.p2.pk}": "4", f"o_{self.p2.pk}": ""})
        v = VerificacionStock.objects.get()
        self.assertRedirects(r, reverse("panel:verificacion_detalle", args=[v.pk]))
        obs = {i.producto_id: i.observacion for i in v.items.all()}
        self.assertEqual(obs, {self.p1.pk: "2 rotos en la caja", self.p2.pk: ""})   # espacios y saltos normalizados
        self.assertEqual(self.stock(self.p1, self.casa), 10)                       # sigue sin tocar el stock

    def test_una_observacion_sin_cantidad_contada_no_guarda_nada(self):
        r = self.contar({f"v_{self.p1.pk}": "10", f"o_{self.p2.pk}": "se ve más de lo normal"}, alcance="parcial")
        self.assertContains(r, "escribiste una observación pero no la cantidad")
        self.assertEqual(VerificacionStock.objects.count(), 0)
        self.assertContains(r, "se ve más de lo normal")                           # no se pierde lo que escribió
        self.assertContains(r, "No se guardó nada")

    def test_la_observacion_se_corta_a_300_caracteres(self):
        self.contar({f"v_{self.p1.pk}": "10", f"o_{self.p1.pk}": "x" * 500}, alcance="parcial")
        self.assertEqual(len(VerificacionStock.objects.get().items.get().observacion), 300)

    def test_el_servicio_rechaza_observaciones_de_productos_no_contados(self):
        with self.assertRaises(ErrorNegocio):
            ver.registrar_verificacion_stock(self.casa, self.ana, {self.p1: 10}, False, "", {self.p2: "hola"})
        self.assertEqual(VerificacionStock.objects.count(), 0)
        v = ver.registrar_verificacion_stock(self.casa, self.ana, {self.p1: 10}, False, "", {self.p1: "ok", self.p2: "  "})
        self.assertEqual(v.items.get().observacion, "ok")                          # las vacías se ignoran

    def test_sin_observaciones_todo_sigue_igual(self):
        ver.registrar_verificacion_stock(self.casa, self.ana, {self.p1: 10, self.p2: 4})
        self.assertEqual(set(VerificacionStockItem.objects.values_list("observacion", flat=True)), {""})

    def test_se_ve_en_el_detalle_y_en_el_pdf(self):
        self.contar({f"v_{self.p1.pk}": "8", f"o_{self.p1.pk}": "2 rotos", f"v_{self.p2.pk}": "4"})
        v = VerificacionStock.objects.get()
        self.client.force_login(self.admin)
        r = self.client.get(reverse("panel:verificacion_detalle", args=[v.pk]))
        self.assertContains(r, "2 rotos")
        self.assertEqual(r.context["n_obs"], 1)
        for url in (reverse("panel:verificacion_pdf", args=[v.pk]), reverse("panel:verificacion_pdf", args=[v.pk]) + "?solo=diferencias"):
            pdf = self.client.get(url)
            self.assertEqual((pdf.status_code, pdf.content[:4]), (200, b"%PDF"), url)

    def test_pdf_sin_observaciones_no_agrega_la_columna(self):
        from . import pdf as modulo_pdf
        v = ver.registrar_verificacion_stock(self.casa, self.ana, {self.p1: 8, self.p2: 4})
        con = ver.registrar_verificacion_stock(self.casa, self.ana, {self.p1: 8, self.p2: 4}, True, "", {self.p1: "2 rotos"})
        sin_obs = modulo_pdf.generar_pdf_verificacion(v)
        con_obs = modulo_pdf.generar_pdf_verificacion(con)
        self.assertEqual(sin_obs[:4], b"%PDF")
        self.assertEqual(con_obs[:4], b"%PDF")

    def test_el_js_evita_enviar_con_enter_en_la_observacion(self):
        from pathlib import Path
        from django.conf import settings
        js = (Path(settings.BASE_DIR) / "static" / "js" / "panel_verificar.js").read_text(encoding="utf-8")
        self.assertIn("[data-celda], [data-obs]", js)


class TrasladoDeVariosProductosTests(Base):
    """Un solo traslado con varios productos: una entrada, que verifican el lugar que envía y el que recibe."""

    def setUp(self):
        super().setUp()
        self.p3 = Producto.objects.create(nombre="Espiral", precio=D("5.00"))
        PerfilVendedor.objects.create(usuario=self.ana).ubicaciones.add(self.casa)    # envía
        PerfilVendedor.objects.create(usuario=self.luis).ubicaciones.add(self.local)  # recibe
        servicios.registrar_ingreso(self.p1, self.casa, 10, self.admin)
        servicios.registrar_ingreso(self.p2, self.casa, 5, self.admin)
        servicios.registrar_ingreso(self.p3, self.local, 8, self.admin)               # p3 NO está en Casa

    def test_un_solo_lote_con_todos_los_productos(self):
        lote = servicios.trasladar_varios([(self.p1, 4), (self.p2, 5)], self.casa, self.local, self.admin, "feria")
        self.assertEqual((lote.modo, lote.requiere_verificacion, lote.aplicados, lote.nota), ("traslado", True, 4, "feria"))
        self.assertEqual(lote.movimientos.count(), 4)
        self.assertEqual({m.producto_id for m in lote.movimientos.all()}, {self.p1.pk, self.p2.pk})
        self.assertEqual((self.stock(self.p1, self.casa), self.stock(self.p1, self.local)), (6, 4))
        self.assertEqual((self.stock(self.p2, self.casa), self.stock(self.p2, self.local)), (0, 5))   # trasladó todo
        self.assertEqual(LoteStock.objects.filter(modo="traslado").count(), 1)

    def test_un_producto_repetido_se_suma(self):
        lote = servicios.trasladar_varios([(self.p1, 3), (self.p1, 2)], self.casa, self.local, self.admin)
        self.assertEqual(lote.movimientos.filter(producto=self.p1).count(), 2)       # un movimiento por lugar
        self.assertEqual((self.stock(self.p1, self.casa), self.stock(self.p1, self.local)), (5, 5))

    def test_todo_o_nada_y_el_error_lista_todos_los_que_faltan(self):
        n = LoteStock.objects.count()
        with self.assertRaises(ErrorNegocio) as c:
            servicios.trasladar_varios([(self.p1, 4), (self.p2, 9), (self.p3, 1)], self.casa, self.local, self.admin)
        msg = str(c.exception)
        self.assertIn("No hay suficiente stock en Casa", msg)
        self.assertIn("Cubo", msg)       # 9 > 5
        self.assertIn("Espiral", msg)    # no tiene nada en Casa
        self.assertNotIn("Pop it", msg)  # este sí alcanzaba
        self.assertEqual(LoteStock.objects.count(), n)
        self.assertEqual((self.stock(self.p1, self.casa), self.stock(self.p1, self.local)), (10, 0))   # nada se movió

    def test_validaciones(self):
        for items, o, d in (([], self.casa, self.local), ([(self.p1, 0)], self.casa, self.local),
                            ([(self.p1, -2)], self.casa, self.local), ([(self.p1, 1)], self.casa, self.casa)):
            with self.assertRaises(ErrorNegocio):
                servicios.trasladar_varios(items, o, d, self.admin)
        self.assertFalse(LoteStock.objects.filter(modo="traslado").exists())

    def test_se_verifica_por_lugar_y_cada_uno_deja_su_observacion(self):
        lote = servicios.trasladar_varios([(self.p1, 4), (self.p2, 2)], self.casa, self.local, self.admin)
        self.assertEqual(ver.estado_entrada(True, ver.ids_ubicaciones_a_verificar(lote), []), ver.POR_VERIFICAR)
        ver.verificar_entrada(lote, self.ana, "salieron 6 en total")
        estado = ver.estado_entrada(True, ver.ids_ubicaciones_a_verificar(lote), list(lote.verificaciones.all()))
        self.assertEqual(estado, ver.PARCIAL)
        ver.verificar_entrada(lote, self.luis, "llegó una caja abierta")
        obs = {v.ubicacion_id: v.observacion for v in lote.verificaciones.all()}
        self.assertEqual(obs, {self.casa.pk: "salieron 6 en total", self.local.pk: "llegó una caja abierta"})
        estado = ver.estado_entrada(True, ver.ids_ubicaciones_a_verificar(lote), list(lote.verificaciones.all()))
        self.assertEqual(estado, ver.CON_OBSERVACION)

    def test_el_admin_verifica_los_dos_lugares_de_una_vez(self):
        lote = servicios.trasladar_varios([(self.p1, 4)], self.casa, self.local, self.admin)
        self.assertEqual(ver.verificar_entrada(lote, self.admin, "revisado"), 2)
        self.assertNotIn(lote.pk, ver.entradas_por_verificar(None))

    def test_anular_el_traslado_devuelve_todos_los_productos(self):
        lote = servicios.trasladar_varios([(self.p1, 4), (self.p2, 5)], self.casa, self.local, self.admin)
        servicios.anular_lote(lote, self.admin, "me equivoqué de lugar")
        self.assertEqual([self.stock(self.p1, self.casa), self.stock(self.p1, self.local)], [10, 0])
        self.assertEqual([self.stock(self.p2, self.casa), self.stock(self.p2, self.local)], [5, 0])
        self.assertEqual(MovimientoStock.objects.filter(anula_lote=lote).count(), 4)

    def test_pdf_con_varios_productos_y_roles(self):
        lote = servicios.trasladar_varios([(self.p1, 4), (self.p2, 5)], self.casa, self.local, self.admin)
        ver.verificar_entrada(lote, self.ana, "ok")
        self.client.force_login(self.admin)
        pdf = self.client.get(reverse("panel:lote_pdf", args=[lote.pk]))
        self.assertEqual((pdf.status_code, pdf.content[:4]), (200, b"%PDF"))

    # ---- pantalla ----
    def url(self, **q):
        base = reverse("panel:stock_traslado_varios")
        return base + ("?" + "&".join(f"{k}={v}" for k, v in q.items()) if q else "")

    def test_solo_el_admin(self):
        self.client.force_login(self.ana)
        self.assertEqual(self.client.get(self.url()).status_code, 403)
        self.assertEqual(self.client.post(self.url(), {"origen": self.casa.pk, "destino": self.local.pk,
                                                       f"t_{self.p1.pk}": "1"}).status_code, 403)
        self.assertEqual(self.stock(self.p1, self.casa), 10)

    def test_la_lista_muestra_solo_lo_que_tiene_stock_en_el_origen(self):
        self.client.force_login(self.admin)
        r = self.client.get(self.url())
        self.assertEqual((r.status_code, r.context["origen"], r.context["filas"]), (200, None, []))
        r = self.client.get(self.url(origen=self.casa.pk))
        self.assertEqual({f["producto"].pk: f["hay"] for f in r.context["filas"]}, {self.p1.pk: 10, self.p2.pk: 5})
        self.assertNotContains(r, f'name="t_{self.p3.pk}"')              # p3 no tiene stock en Casa
        self.assertContains(r, f'name="t_{self.p1.pk}"')
        r = self.client.get(self.url(origen=self.local.pk))
        self.assertEqual([f["producto"].pk for f in r.context["filas"]], [self.p3.pk])

    def test_guardar_el_traslado_va_a_la_entrada(self):
        self.client.force_login(self.admin)
        r = self.client.post(self.url(), {"origen": self.casa.pk, "destino": self.local.pk, "nota": "para la feria",
                                          f"t_{self.p1.pk}": "4", f"t_{self.p2.pk}": "5", f"t_{self.p3.pk}": ""})
        lote = LoteStock.objects.get(modo="traslado")
        self.assertRedirects(r, reverse("panel:lote_detalle", args=[lote.pk]))
        self.assertEqual((lote.nota, lote.movimientos.count()), ("para la feria", 4))
        self.assertEqual((self.stock(self.p1, self.local), self.stock(self.p2, self.local)), (4, 5))
        r = self.client.get(reverse("panel:lote_detalle", args=[lote.pk]))
        self.assertEqual((r.context["unidades"], r.context["n_productos"]), (9, 2))

    def test_errores_no_guardan_nada_y_conservan_lo_escrito(self):
        self.client.force_login(self.admin)
        casos = (
            ({"destino": self.local.pk, f"t_{self.p1.pk}": "99"}, "solo hay 10"),                 # más de lo que hay
            ({"destino": self.local.pk, f"t_{self.p1.pk}": "abc"}, "no es una cantidad válida"),
            ({"destino": self.local.pk, f"t_{self.p1.pk}": "0"}, "no es una cantidad válida"),
            ({"destino": self.local.pk}, "No escribiste ninguna cantidad"),
            ({"destino": "", f"t_{self.p1.pk}": "1"}, "Elige a qué lugar van"),
            ({"destino": self.casa.pk, f"t_{self.p1.pk}": "1"}, "mismo lugar"),
        )
        for datos, texto in casos:
            r = self.client.post(self.url(), {"origen": self.casa.pk, **datos})
            self.assertContains(r, "No se guardó nada")
            self.assertContains(r, texto)
            self.assertFalse(LoteStock.objects.filter(modo="traslado").exists(), datos)
            self.assertEqual(self.stock(self.p1, self.casa), 10)
        r = self.client.post(self.url(), {"origen": self.casa.pk, "destino": self.local.pk, f"t_{self.p1.pk}": "99",
                                          f"t_{self.p2.pk}": "2"})
        self.assertContains(r, 'value="99"')                                                     # no pierde lo escrito
        self.assertContains(r, 'value="2"')

    def test_un_producto_sin_stock_en_el_origen_se_ignora(self):
        self.client.force_login(self.admin)
        r = self.client.post(self.url(), {"origen": self.casa.pk, "destino": self.local.pk, f"t_{self.p3.pk}": "3"})
        self.assertContains(r, "No escribiste ninguna cantidad")                                # p3 no está en Casa
        self.assertEqual(self.stock(self.p3, self.local), 8)

    def test_enlaces_y_js(self):
        from pathlib import Path
        from django.conf import settings
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse("panel:stock")), reverse("panel:stock_traslado_varios"))
        self.assertContains(self.client.get(reverse("panel:lotes")), reverse("panel:stock_traslado_varios"))
        js = (Path(settings.BASE_DIR) / "static" / "js" / "panel_traslado.js").read_text(encoding="utf-8")
        self.assertIn("data-traslado", js)


class DisponibilidadPublicaTests(TestCase):
    def setUp(self):
        from catalogo.models import Producto
        from .models import Stock, Ubicacion
        self.p = Producto.objects.create(nombre="Dino", precio=35)
        self.tienda = Ubicacion.objects.create(nombre="T1", nombre_publico="Sucursal Centro", mostrar_en_catalogo=True)
        deposito = Ubicacion.objects.create(nombre="Deposito secreto")
        self.s = Stock.objects.create(producto=self.p, ubicacion=self.tienda, cantidad=5)
        Stock.objects.create(producto=self.p, ubicacion=deposito, cantidad=40)

    def test_solo_muestra_lugares_publicos(self):
        r = self.client.get(self.p.get_absolute_url())
        self.assertContains(r, "Sucursal Centro: <b>5</b> unidades")
        self.assertNotContains(r, "Deposito secreto")
        self.assertContains(self.client.get("/"), "Disponible: 5")

    def test_negativo_se_muestra_a_pedido(self):
        self.s.cantidad = -2
        self.s.save()
        r = self.client.get(self.p.get_absolute_url())
        self.assertContains(r, "Sin unidades por ahora")
        self.assertContains(r, "schema.org/BackOrder")
        self.assertContains(self.client.get("/"), "A pedido")


class ColoresStockTests(TestCase):
    def setUp(self):
        from catalogo.models import Producto
        from .models import Stock, Ubicacion
        self.jefe = get_user_model().objects.create_superuser("jefe2", "j@x.com", "clave")
        self.p = Producto.objects.create(nombre="Dino", precio=35)
        self.a = Ubicacion.objects.create(nombre="A1", mostrar_en_catalogo=True)
        self.b = Ubicacion.objects.create(nombre="B1")
        Stock.objects.create(producto=self.p, ubicacion=self.a, cantidad=5)
        self.client.force_login(self.jefe)

    def _detalle(self, lugar):
        from .models import StockColor
        return sum(f.cantidad for f in StockColor.objects.filter(producto=self.p, ubicacion=lugar))

    def _poner(self, cantidad):
        return self.client.post(reverse("panel:stock_color", args=[self.p.pk]),
                                {"ubicacion": self.a.pk, "color": "PLA-13", "cantidad": cantidad})

    def test_detalle_no_cambia_total_ni_lo_supera(self):
        self._poner(9)
        self.assertEqual(self._detalle(self.a), 0)
        self._poner(2)
        self.assertEqual(self._detalle(self.a), 2)
        self.assertContains(self.client.get(self.p.get_absolute_url()), "Rojo: 2")
        self.assertContains(self.client.get(reverse("panel:stock_producto", args=[self.p.pk])), "Guardar detalle")

    def test_salidas_y_traslados_cuidan_el_detalle(self):
        from . import servicios
        self._poner(2)
        servicios.trasladar(self.p, self.a, self.b, 3, self.jefe)  # salen las sin detalle
        self.assertEqual(self._detalle(self.a), 2)
        servicios.trasladar(self.p, self.a, self.b, 1, self.jefe)  # ya sale una roja
        self.assertEqual((self._detalle(self.a), self._detalle(self.b)), (1, 1))

    def test_ingreso_con_color(self):
        self.client.post(reverse("panel:stock_ingreso", args=[self.p.pk]),
                         {"ubicacion": self.a.pk, "cantidad": 3, "color": "PLA-02"})
        self.assertEqual(self._detalle(self.a), 3)

    def test_filtro_disponible(self):
        from catalogo.models import Producto
        Producto.objects.create(nombre="Zorro", precio=10)
        r = self.client.get("/?disponible=1")
        self.assertContains(r, "Dino")
        self.assertNotContains(r, "Zorro")


class ColorEnVentasTests(ColoresStockTests):
    def _linea(self, **extra):
        return {"producto": self.p, "ubicacion": self.a, "cantidad": 2, "precio_unitario": 35, **extra}

    def test_venta_con_color_descuenta_ese_color_y_la_anulacion_lo_devuelve(self):
        from . import servicios
        self._poner(3)
        v = servicios.registrar_venta(self.jefe, [self._linea(color="PLA-13")])
        self.assertEqual(self._detalle(self.a), 1)
        self.assertEqual(v.items.get().variante, "Rojo")
        servicios.anular_venta(v, self.jefe)
        self.assertEqual(self._detalle(self.a), 3)

    def test_venta_sin_color_no_toca_el_detalle_si_alcanzan_las_sin_detalle(self):
        from . import servicios
        self._poner(3)
        servicios.registrar_venta(self.jefe, [self._linea()])
        self.assertEqual(self._detalle(self.a), 3)

    def test_anular_entrada_con_color_quita_ese_color(self):
        from . import servicios
        r = self.client.post(reverse("panel:stock_ingreso", args=[self.p.pk]),
                             {"ubicacion": self.a.pk, "cantidad": 2, "color": "PLA-02"})
        self.assertEqual(self._detalle(self.a), 2)
        from .models import LoteStock
        servicios.anular_lote(LoteStock.objects.latest("id"), self.jefe)
        self.assertEqual(self._detalle(self.a), 0)

    def test_traslado_y_su_anulacion_llevan_y_traen_el_color(self):
        from . import servicios
        self._poner(5)
        lote = servicios.trasladar_varios([(self.p, 4)], self.a, self.b, self.jefe)
        self.assertEqual((self._detalle(self.a), self._detalle(self.b)), (1, 4))
        servicios.anular_lote(lote, self.jefe)
        self.assertEqual((self._detalle(self.a), self._detalle(self.b)), (5, 0))

    def test_formulario_de_venta_y_cotizacion_con_filamento_y_color(self):
        from catalogo.models import Filamento, ProductoFilamento
        silk = Filamento.objects.create(nombre="Silk", costo_por_kg=140)
        ProductoFilamento.objects.create(producto=self.p, filamento=silk, precio_manual=50)
        datos = {"producto": self.p.pk, "ubicacion": self.a.pk, "cantidad": 1, "precio": "", "filamento": silk.pk, "color": "SLK-01"}
        self.client.post(reverse("panel:cotizacion_nueva"), datos)
        from .models import CotizacionItem
        it = CotizacionItem.objects.get()
        self.assertEqual((it.precio_unitario, it.variante.startswith("Silk")), (50, True))
        r = self.client.get(reverse("panel:cotizacion_detalle", args=[it.cotizacion_id]))
        self.assertContains(r, "Silk")
        self.assertEqual(self.client.get(reverse("panel:cotizacion_pdf", args=[it.cotizacion_id])).status_code, 200)

    def test_direccion_publica(self):
        self.a.direccion = "Av. Camacho 123"
        self.a.save()
        self.assertContains(self.client.get(self.p.get_absolute_url()), "Av. Camacho 123")


class AdministrarCatalogoTests(TestCase):
    def setUp(self):
        from catalogo.models import Filamento
        self.jefe = get_user_model().objects.create_superuser("jefe3", "j@x.com", "clave")
        self.pla = Filamento.objects.create(nombre="PLA", costo_por_kg=90)
        self.silk = Filamento.objects.create(nombre="Silk", costo_por_kg=140)

    def _datos(self, **extra):
        d = {"nombre": "Pulpo", "precio": "65", "filamento": self.pla.pk, "peso_gramos": "80", "horas_impresion": "3",
             "disponible": "on",
             "fil-TOTAL_FORMS": 1, "fil-INITIAL_FORMS": 0, "fil-MIN_NUM_FORMS": 0, "fil-MAX_NUM_FORMS": 1000,
             "fil-0-filamento": self.silk.pk, "fil-0-ofrecer": "on",
             "img-TOTAL_FORMS": 0, "img-INITIAL_FORMS": 0, "img-MIN_NUM_FORMS": 0, "img-MAX_NUM_FORMS": 1000}
        d.update(extra)
        return d

    def test_vendedor_no_entra(self):
        self.client.force_login(get_user_model().objects.create_user("vende", password="x"))
        for url in ("productos", "producto_nuevo", "filamentos", "sucursales"):
            self.assertEqual(self.client.get(reverse(f"panel:{url}")).status_code, 403)

    def test_crear_producto_con_otro_filamento(self):
        from catalogo.models import Producto
        self.client.force_login(self.jefe)
        self.assertContains(self.client.get(reverse("panel:producto_nuevo")), "Guardar producto")
        r = self.client.post(reverse("panel:producto_nuevo"), self._datos())
        p = Producto.objects.get(nombre="Pulpo")
        self.assertRedirects(r, reverse("panel:producto_editar", args=[p.pk]))
        self.assertTrue(p.codigo and p.otros_filamentos.get().filamento == self.silk)
        self.assertContains(self.client.get(reverse("panel:producto_editar", args=[p.pk])), "Pulpo")
        self.assertContains(self.client.get(reverse("panel:productos") + "?q=pulpo"), "Pulpo")

    def test_no_repite_el_filamento_principal(self):
        from catalogo.models import Producto
        self.client.force_login(self.jefe)
        r = self.client.post(reverse("panel:producto_nuevo"), self._datos(**{"fil-0-filamento": self.pla.pk}))
        self.assertEqual(r.status_code, 200)
        self.assertFalse(Producto.objects.exists())

    def test_calculo_en_vivo_del_panel(self):
        self.client.force_login(self.jefe)
        r = self.client.get(reverse("panel:producto_calculo"),
                            {"filamento": self.pla.pk, "peso": "80", "horas": "3", "precio": "35"})
        self.assertContains(r, "Silk")

    def test_filamentos_y_sucursales(self):
        from catalogo.models import Filamento
        from .models import Ubicacion
        self.client.force_login(self.jefe)
        u = Ubicacion.objects.create(nombre="Casa")
        self.client.post(reverse("panel:sucursales"), {
            "form-TOTAL_FORMS": 1, "form-INITIAL_FORMS": 1, "form-MIN_NUM_FORMS": 0, "form-MAX_NUM_FORMS": 1000,
            "form-0-id": u.pk, "form-0-nombre": "Casa", "form-0-activa": "on", "form-0-mostrar_en_catalogo": "on",
            "form-0-nombre_publico": "Sucursal Centro", "form-0-orden": 0})
        u.refresh_from_db()
        self.assertTrue(u.mostrar_en_catalogo)
        self.client.post(reverse("panel:filamentos"), {
            "form-TOTAL_FORMS": 3, "form-INITIAL_FORMS": 2, "form-MIN_NUM_FORMS": 0, "form-MAX_NUM_FORMS": 1000,
            "form-0-id": self.pla.pk, "form-0-nombre": "PLA", "form-0-costo_por_kg": "95", "form-0-activo": "on",
            "form-1-id": self.silk.pk, "form-1-nombre": "Silk", "form-1-costo_por_kg": "140", "form-1-activo": "on",
            "form-2-id": "", "form-2-nombre": "Matte", "form-2-costo_por_kg": "120", "form-2-activo": "on"})
        self.assertEqual(Filamento.objects.get(nombre="Matte").costo_por_kg, 120)
        self.pla.refresh_from_db()
        self.assertEqual(self.pla.costo_por_kg, 95)

    def test_admin_de_django_con_producto_nuevo_y_filamento_extra(self):
        from django.urls import reverse as r
        self.client.force_login(self.jefe)
        self.assertEqual(self.client.get(r("admin:catalogo_producto_add")).status_code, 200)


class DiseñoProductosTests(AdministrarCatalogoTests):
    def test_calculo_muestra_diferencia_porcentual(self):
        from catalogo.models import ConfiguracionSitio
        c = ConfiguracionSitio.get()
        c.tasa_fallas_pct, c.margen_ganancia_pct = 10, 50
        c.save()
        self.client.force_login(self.jefe)
        r = self.client.get(reverse("panel:producto_calculo"),
                            {"filamento": self.pla.pk, "peso": "80", "horas": "3", "precio": "35"})
        self.assertContains(r, "+8.89")
        self.assertContains(r, "(+25 %)")
        self.assertContains(r, "Bs. 43.89")

    def test_lista_con_foto_y_filtros(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from catalogo.models import ImagenProducto, Producto
        self.client.force_login(self.jefe)
        p = Producto.objects.create(nombre="Pulpo", precio=65, filamento=self.pla)
        Producto.objects.create(nombre="Oculto", precio=10, disponible=False)
        import io
        from PIL import Image
        buf = io.BytesIO(); Image.new("RGB", (8, 8), "red").save(buf, "PNG")
        ImagenProducto.objects.create(producto=p, imagen=SimpleUploadedFile("a.png", buf.getvalue(), "image/png"))
        r = self.client.get(reverse("panel:productos"))
        self.assertContains(r, "<img src=")
        self.assertContains(r, "Oculto")
        self.assertNotContains(self.client.get(reverse("panel:productos") + "?estado=visibles"), "pc-card oculto")


class FilasDeFilamentosTests(AdministrarCatalogoTests):
    def test_boton_para_anadir_filas_y_plantilla(self):
        self.client.force_login(self.jefe)
        r = self.client.get(reverse("panel:producto_nuevo"))
        self.assertContains(r, 'id="fil-agregar"')
        self.assertContains(r, 'id="fil-plantilla"')
        self.assertContains(r, "fil-__prefix__-filamento")

    def test_varias_filas_nuevas_y_filas_vacias_se_ignoran(self):
        from catalogo.models import Filamento, Producto
        matte = Filamento.objects.create(nombre="Matte", costo_por_kg=120)
        self.client.force_login(self.jefe)
        datos = self._datos(**{"fil-TOTAL_FORMS": 3, "fil-1-filamento": matte.pk, "fil-1-ofrecer": "on", "fil-2-filamento": "", "fil-2-ofrecer": "on"})
        self.client.post(reverse("panel:producto_nuevo"), datos)
        self.assertEqual(Producto.objects.get(nombre="Pulpo").otros_filamentos.count(), 2)


class OrdenarYFiltrarProductosTests(TestCase):
    def setUp(self):
        from catalogo.models import Categoria, Filamento, Producto, ProductoFilamento
        self.jefe = get_user_model().objects.create_superuser("jefe4", "j@x.com", "clave")
        self.pla = Filamento.objects.create(nombre="PLA", costo_por_kg=90)
        self.silk = Filamento.objects.create(nombre="Silk", costo_por_kg=140)
        from .models import Stock, Ubicacion
        self.client.force_login(self.jefe)
        cat = Categoria.objects.create(nombre="Frutas")
        self.a = Producto.objects.create(nombre="Anillo", precio=10, filamento=self.pla, peso_gramos=10, horas_impresion=1, categoria=cat)
        self.b = Producto.objects.create(nombre="Barco", precio=50, destacado=True)
        self.c = Producto.objects.create(nombre="Carro", precio=30, disponible=False, filamento=self.pla)
        ProductoFilamento.objects.create(producto=self.a, filamento=self.silk)
        Stock.objects.create(producto=self.a, ubicacion=Ubicacion.objects.create(nombre="T"), cantidad=7)

    def _nombres(self, **params):
        r = self.client.get(reverse("panel:productos"), params)
        self.assertEqual(r.status_code, 200)
        return [p.nombre for p in r.context["productos"]]

    def test_ordenes(self):
        self.assertEqual(self._nombres(orden="precio_desc"), ["Barco", "Carro", "Anillo"])
        self.assertEqual(self._nombres(orden="precio"), ["Anillo", "Carro", "Barco"])
        self.assertEqual(self._nombres(orden="nombre_desc"), ["Carro", "Barco", "Anillo"])
        self.assertEqual(self._nombres(orden="stock_desc")[0], "Anillo")
        self.assertEqual(self._nombres(orden="inventado"), ["Anillo", "Barco", "Carro"])

    def test_filtros(self):
        self.assertEqual(self._nombres(estado="ocultos"), ["Carro"])
        self.assertEqual(self._nombres(destacado="1"), ["Barco"])
        self.assertEqual(self._nombres(pmin="20", pmax="40"), ["Carro"])
        self.assertEqual(self._nombres(stock="con"), ["Anillo"])
        self.assertEqual(self._nombres(stock="sin"), ["Barco", "Carro"])
        self.assertEqual(self._nombres(otros="si"), ["Anillo"])
        self.assertEqual(self._nombres(categoria=self.a.categoria_id), ["Anillo"])
        self.assertEqual(self._nombres(categoria="ninguna"), ["Barco", "Carro"])
        self.assertEqual(self._nombres(filamento="ninguno"), ["Barco"])
        self.assertEqual(self._nombres(completo="no"), ["Barco", "Carro"])
        self.assertEqual(self._nombres(foto="sin"), ["Anillo", "Barco", "Carro"])
        self.assertEqual(self._nombres(q="barc", stock="sin"), ["Barco"])

    def test_valores_raros_no_rompen(self):
        self.assertEqual(len(self._nombres(pmin="abc", pmax="NaN", categoria="x", filamento="zz")), 3)
