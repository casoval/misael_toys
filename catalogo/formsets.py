from django.core.exceptions import ValidationError
from django.forms import BaseInlineFormSet


class OtrosFilamentosFormSet(BaseInlineFormSet):
    """Evita repetir un filamento y que el «otro» sea el mismo que el principal del juguete."""

    principal_id = None  # lo pone quien crea el formulario, si lo conoce

    def clean(self):
        super().clean()
        vistos = set()
        for form in self.forms:
            if not getattr(form, "cleaned_data", None) or form.cleaned_data.get("DELETE"):
                continue
            fil = form.cleaned_data.get("filamento")
            if not fil:
                continue
            if fil.pk in vistos:
                raise ValidationError(f"«{fil.nombre}» está repetido.")
            vistos.add(fil.pk)
            if self.principal_id and fil.pk == self.principal_id:
                raise ValidationError(f"«{fil.nombre}» ya es el filamento principal del juguete.")
