"""Avisos del panel que se ven en el menú y en la pantalla de Stock (solo dentro de /panel/)."""
from . import verificaciones as ver


def avisos_panel(request):
    usuario = getattr(request, "user", None)
    if usuario is None or not usuario.is_authenticated or not request.path.startswith("/panel/"):
        return {}
    ubicaciones = ver.ubicaciones_del_usuario(usuario)
    vencidas = [e for e in ver.estado_por_ubicacion(ubicaciones) if e["vencida"]]
    return {
        "avisos": {
            "entradas_por_verificar": len(ver.entradas_por_verificar_de(usuario)),
            "verificaciones_vencidas": vencidas,
            # solo el admin revisa las diferencias que dejaron los trabajadores
            "verificaciones_por_revisar": ver.por_revisar().count() if usuario.is_staff else 0,
        }
    }
