"""Selection forms for historical training; all qualification rules stay shared."""
from django import forms
from django.core.exceptions import ValidationError
from django.forms import formset_factory
from .forms import TrainingRecordForm
from .models import Employee, ProductionLine, Task, TrainingLevel


class HistoricalTrainingSelectionForm(forms.Form):
    line = forms.ModelChoiceField(ProductionLine.objects.none(), label="Ligne de formation")
    employees = forms.ModelMultipleChoiceField(
        queryset=Employee.objects.none(), label="Opérateurs",
        widget=forms.CheckboxSelectMultiple,
    )

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        source = TrainingRecordForm(user=user)
        self.fields["line"].queryset = source.fields["line"].queryset
        value = self.data.get(self.add_prefix("line")) if self.is_bound else self.initial.get("line")
        try:
            line = self.fields["line"].clean(value)
        except ValidationError:
            line = None
        # Include operators visible on the selected line, including secondary lines.
        self.fields["employees"].queryset = (
            source.fields["employee"].queryset.filter(visible_lines=line).distinct()
            if line else Employee.objects.none()
        )

    def clean(self):
        data = super().clean()
        line, employees = data.get("line"), data.get("employees")
        if line and employees is not None:
            if employees.exclude(visible_lines=line).exists():
                self.add_error("employees", "Tous les opérateurs doivent être visibles sur la ligne sélectionnée.")
        return data


class HistoricalTrainingEventForm(forms.Form):
    task = forms.ModelChoiceField(Task.objects.none(), label="Tâche")
    level = forms.TypedChoiceField(choices=TrainingLevel.choices, coerce=int, label="Niveau")
    date = forms.DateField(label="Date réelle de formation", widget=forms.DateInput(attrs={"type": "date"}))

    def __init__(self, *args, line=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["task"].queryset = Task.objects.filter(lines=line).distinct() if line else Task.objects.none()


HistoricalTrainingEventFormSet = formset_factory(
    HistoricalTrainingEventForm, extra=1, min_num=1, validate_min=True,
    max_num=20, validate_max=True, absolute_max=20, can_delete=True,
)
