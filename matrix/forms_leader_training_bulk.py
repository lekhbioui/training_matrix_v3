from django import forms
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.forms import formset_factory
from django.utils import timezone

from .forms import RHTeamLeaderTrainingForm
from .models import Employee, ProductionLine, Task, TrainingLevel


def resolve_leader_account(employee):
    """Keep legacy discovery, but never guess when several accounts match."""
    if employee.user_id:
        return employee.user
    matches = get_user_model().objects.filter(
        Q(username__iexact=employee.matricule)
        | Q(first_name__iexact=employee.first_name, last_name__iexact=employee.last_name),
        managed_lines__isnull=False,
    ).distinct()
    accounts = list(matches[:2])
    if len(accounts) != 1:
        raise ValidationError("Lien entre fiche et compte du chef absent ou ambigu : renseignez le compte utilisateur de la fiche.")
    return accounts[0]


def common_leader_lines(employees):
    """Intersection of current memberships, using the same identity validation."""
    lines = ProductionLine.objects.all()
    employees = list(employees)
    if not employees:
        return lines.none()
    for employee in employees:
        lines = lines.filter(team_leaders=resolve_leader_account(employee))
    return lines.distinct().order_by("code")


class LeaderTrainingSelectionForm(forms.Form):
    employees = forms.ModelMultipleChoiceField(
        queryset=Employee.objects.none(), label="Chefs d'équipe actifs",
        widget=forms.CheckboxSelectMultiple,
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["employees"].queryset = RHTeamLeaderTrainingForm().fields["employee"].queryset


class LeaderTrainingEventForm(forms.Form):
    line = forms.ModelChoiceField(ProductionLine.objects.all().order_by("code"), label="Ligne")
    task = forms.ModelChoiceField(Task.objects.all().order_by("order", "code"), label="Tâche")
    level = forms.TypedChoiceField(choices=TrainingLevel.choices, coerce=int, label="Niveau")
    date = forms.DateField(label="Date réelle", widget=forms.DateInput(attrs={"type": "date"}))
    note = forms.CharField(required=False, label="Notes", widget=forms.Textarea(attrs={"rows": 2}))
    force_save = forms.BooleanField(required=False, label="Forcer l'enregistrement (dérogation aux niveaux et délais)")

    def __init__(self, *args, allowed_lines=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["line"].queryset = allowed_lines if allowed_lines is not None else ProductionLine.objects.none()
        value = self.data.get(self.add_prefix("line")) if self.is_bound else self.initial.get("line")
        try:
            line = self.fields["line"].clean(value)
        except ValidationError:
            line = None
        self.fields["task"].queryset = (
            Task.objects.filter(lines=line).order_by("order", "code") if line else Task.objects.none()
        )

    def clean_date(self):
        date = self.cleaned_data["date"]
        if date > timezone.localdate():
            raise ValidationError("La date ne peut pas être dans le futur.")
        return date


LeaderTrainingEventFormSet = formset_factory(
    LeaderTrainingEventForm, extra=0, min_num=1, validate_min=True,
    max_num=20, validate_max=True, absolute_max=20, can_delete=True,
)


class LeaderHistoricalRecordForm(RHTeamLeaderTrainingForm):
    """Existing qualification rules, extended with unsaved earlier batch rows."""
    def __init__(self, *args, staged=(), **kwargs):
        self.staged = staged
        super().__init__(*args, **kwargs)
        self.fields["date"].required = True

    def get_last_record(self, employee, task, line):
        current = super().get_last_record(employee, task, line)
        if current and current.date is None:
            raise ValidationError("Une formation existante n'a pas de date. Corrigez cet historique avant la saisie groupée.")
        candidates = [record for record, line_id in self.staged
                      if record.employee_id == employee.pk and record.task_id == task.pk
                      and line_id == line.pk]
        if current:
            candidates.append(current)
        return max(candidates, key=lambda record: (record.date, record.level), default=None)

    def clean(self):
        data = super().clean()
        employee, line, date = data.get("employee"), data.get("line"), data.get("date")
        if date and date > timezone.localdate():
            self.add_error("date", "La date ne peut pas être dans le futur, même avec une dérogation.")
        if employee and date and employee.hire_date and date < employee.hire_date:
            self.add_error("date", "La formation ne peut pas précéder la date d'embauche.")
        if employee and line:
            account = resolve_leader_account(employee)
            if not line.team_leaders.filter(pk=account.pk).exists():
                self.add_error("line", "Ce chef ne gère pas la ligne sélectionnée.")
        return data
