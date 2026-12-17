"""Descarga de un respaldo de la base de datos (solo superusuarios). Solo lee."""
import gzip
from io import StringIO

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.management import call_command
from django.http import HttpResponse
from django.utils import timezone
from django.views.decorators.cache import never_cache


@never_cache
@login_required(login_url="admin:login")
def descargar_respaldo(request):
    if not request.user.is_superuser:
        raise PermissionDenied
    salida = StringIO()
    call_command(
        "dumpdata", natural_foreign=True, natural_primary=True,
        exclude=["contenttypes", "auth.permission", "sessions"], stdout=salida,
    )
    nombre = f"respaldo_misael_toys_{timezone.localtime():%Y-%m-%d_%H%M}.json.gz"
    respuesta = HttpResponse(gzip.compress(salida.getvalue().encode("utf-8")), content_type="application/gzip")
    respuesta["Content-Disposition"] = f'attachment; filename="{nombre}"'
    return respuesta
