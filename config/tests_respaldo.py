import gzip
import json
import tempfile

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase

from catalogo.models import Producto


class RespaldoTests(TestCase):
    def test_solo_superusuario(self):
        self.assertEqual(self.client.get("/admin/respaldo/").status_code, 302)
        self.client.force_login(User.objects.create_user("ana", password="x", is_staff=True))
        self.assertEqual(self.client.get("/admin/respaldo/").status_code, 403)

    def test_se_puede_restaurar(self):
        Producto.objects.create(nombre="Dinosaurio", precio=35)
        self.client.force_login(User.objects.create_superuser("jefe", "j@x.com", "clave"))
        r = self.client.get("/admin/respaldo/")
        datos = gzip.decompress(r.content)
        self.assertTrue(json.loads(datos))
        Producto.objects.all().delete()
        with tempfile.NamedTemporaryFile(suffix=".json") as f:
            f.write(datos)
            f.flush()
            call_command("loaddata", f.name, verbosity=0)
        self.assertTrue(Producto.objects.filter(nombre="Dinosaurio").exists())
