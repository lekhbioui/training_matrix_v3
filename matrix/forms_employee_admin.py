from django import forms
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError

from .models import Employee, LineTransfer
from .services_employee_admin import validate_assignment


class EmployeeAdminForm(forms.ModelForm):
    # A command field, excluded from model assignment. Only the status service
    # may persist its value, after the employee and M2M writes have completed.
    is_active = forms.BooleanField(required=False, label="Actif")

    class Meta:
        model = Employee
        fields = "__all__"
        exclude = ("is_active", "is_registered")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.initial["is_active"] = self.instance.is_active
        self.previous_line_id = self.instance.line_id
        self.previous = Employee.objects.filter(pk=self.instance.pk).first() if self.instance.pk else None

    def clean_matricule(self):
        value = self.cleaned_data["matricule"].strip().upper()
        if Employee.objects.filter(matricule__iexact=value).exclude(pk=self.instance.pk).exists():
            raise ValidationError("Ce matricule est déjà utilisé, y compris parmi les inactifs.")
        return value

    def clean(self):
        data = super().clean()
        candidate = Employee(
            line=data.get("line", self.instance.line),
            manager=data.get("manager", self.instance.manager),
        )
        if "line" not in self.errors and "manager" not in self.errors:
            validate_assignment(candidate, self.previous)
        return data


class LineTransferAdminForm(forms.ModelForm):
    new_manager = forms.ModelChoiceField(
        queryset=get_user_model().objects.filter(managed_lines__isnull=False).distinct(),
        required=False, label="Chef destinataire",
        help_text="Laisser vide pour conserver une affectation sans chef. Aucun chef n'est choisi automatiquement.",
    )

    class Meta:
        model = LineTransfer
        fields = ("employee", "to_line", "reason")

    def clean(self):
        data = super().clean()
        employee, line = data.get("employee"), data.get("to_line")
        if employee and line:
            if not employee.is_active:
                raise ValidationError("Réactivez l'opérateur avant de le transférer.")
            if employee.line_id == line.pk:
                raise ValidationError("Choisissez une ligne différente de la ligne actuelle.")
            validate_assignment(Employee(line=line, manager=data.get("new_manager")), employee)
        return data
