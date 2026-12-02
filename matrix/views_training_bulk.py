import hashlib
import json
import logging

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError
from django.http import JsonResponse, QueryDict
from django.shortcuts import redirect, render
from django.views.decorators.http import require_http_methods
from django.utils.cache import patch_cache_control

from .forms import TrainingRecordForm
from .forms_training_bulk import (
    HistoricalTrainingSelectionForm, HistoricalTrainingEventForm, HistoricalTrainingEventFormSet,
)
from .models import ProductionLine
from .services_training_entry import (
    MAX_BATCH_RECORDS, TrainingBatchError, submit_training_batch, validate_training_payloads,
)

logger = logging.getLogger(__name__)
SALT = "matrix.historical-training-preview"


def require_bulk_access(user):
    if not user.is_active or not (user.is_superuser or ProductionLine.objects.filter(team_leaders=user).exists()):
        raise PermissionDenied


@login_required
@require_http_methods(["GET"])
def historical_training_bulk_options(request):
    require_bulk_access(request.user)
    try:
        line_id = int(request.GET.get("line", ""))
        if line_id <= 0:
            raise ValueError
    except (TypeError, ValueError):
        return JsonResponse({"error": "Ligne invalide."}, status=400)
    selection = HistoricalTrainingSelectionForm(user=request.user, initial={"line": line_id})
    line = selection.fields["line"].queryset.filter(pk=line_id).first()
    if line is None:
        raise PermissionDenied
    tasks = HistoricalTrainingEventForm(line=line).fields["task"].queryset
    response = JsonResponse({
        "employees": [{"id": employee.pk, "label": str(employee)}
                      for employee in selection.fields["employees"].queryset],
        "tasks": [{"id": task.pk, "label": str(task)} for task in tasks],
    })
    patch_cache_control(response, private=True, no_store=True)
    return response


def questionnaire_context(form, description, line_id):
    return {
        "employee": description["employee"].pk, "task": description["task"].pk,
        "level": description["level"], "date": description["date"].isoformat(), "line": line_id,
        "questions": [[q["question"].pk, q["question"].text, q["question"].answer_type,
                       q["question"].expected_boolean, q["question"].is_required,
                       q["question"].is_blocking, q["question"].requires_comment_if_no]
                      for q in form.training_questions],
    }



def preview_digest(data):
    values = sorted((key, data.getlist(key)) for key in data
                    if key not in {"csrfmiddlewaretoken", "action", "preview_token"})
    return hashlib.sha256(json.dumps(values, ensure_ascii=False).encode()).hexdigest()


@login_required
@require_http_methods(["GET", "POST"])
def historical_training_bulk(request):
    user = request.user
    require_bulk_access(user)
    posted = request.method == "POST"
    action = request.POST.get("action", "setup")
    selection = HistoricalTrainingSelectionForm(
        request.POST if posted else None, user=user,
        initial={"line": request.GET.get("line")},
    )
    selection_valid = posted and selection.is_valid()
    # The no-JavaScript setup button must work before operators are selected.
    raw_line = request.POST.get("line") if posted else request.GET.get("line")
    try:
        line = selection.fields["line"].clean(raw_line)
    except ValidationError:
        line = None
    events = HistoricalTrainingEventFormSet(
        request.POST if posted and action != "setup" else None,
        prefix="events", form_kwargs={"line": line},
    )
    entries, error, token = [], None, None
    if selection_valid and action in {"questionnaires", "preview", "confirm"} and events.is_valid():
        operators = list(selection.cleaned_data["employees"].order_by("pk"))
        rows = [form.cleaned_data for form in events if form.cleaned_data and not form.cleaned_data.get("DELETE")]
        if len(operators) * len(rows) > MAX_BATCH_RECORDS:
            error = "Limite : 200 formations individuelles par lot. Réduisez la sélection."
        else:
            payloads, descriptions = [], []
            for row in rows:
                for employee in operators:
                    index = len(payloads)
                    payload = QueryDict(mutable=True)
                    payload.update({"employee": str(employee.pk), "line": str(line.pk),
                                    "task": str(row["task"].pk), "level": str(row["level"]),
                                    "date": row["date"].isoformat()})
                    for key in request.POST:
                        prefix = f"answers-{index}-"
                        if key.startswith(prefix):
                            name = key[len(prefix):]
                            if name.startswith("training_question_") or name == "questionnaire_general_comment":
                                payload.setlist(name, request.POST.getlist(key))
                    payloads.append(payload)
                    descriptions.append({"employee": employee, "task": row["task"],
                                         "level": row["level"], "date": row["date"]})
            if action == "questionnaires":
                forms = [TrainingRecordForm(user=user, initial=payload.dict(), selected_line_id=line.pk,
                                            prefix=f"answers-{index}")
                         for index, payload in enumerate(payloads)]
            else:
                forms = validate_training_payloads(user=user, payloads=payloads, namespaced=True)
                for index, (form, description) in enumerate(zip(forms, descriptions)):
                    try:
                        context = signing.loads(request.POST.get(f"answers-{index}-context", ""),
                                                salt=SALT + ".questions", max_age=7200)
                        if context != questionnaire_context(form, description, line.pk):
                            raise signing.BadSignature
                    except signing.BadSignature:
                        form.add_error(None, "La sélection ou le questionnaire a changé. Rechargez les questionnaires individuels.")
                valid = not any(form.errors for form in forms)
                if valid and action == "confirm":
                    try:
                        proof = signing.loads(request.POST.get("preview_token", ""), salt=SALT, max_age=1800)
                        if proof != {"user": user.pk, "digest": preview_digest(request.POST)}:
                            raise signing.BadSignature
                    except signing.BadSignature:
                        error = "Aperçu absent, expiré ou modifié. Vérifiez de nouveau le lot avant confirmation."
                    else:
                        try:
                            created = submit_training_batch(user=user, payloads=payloads, require_current_line=True)
                        except TrainingBatchError as exc:
                            forms = validate_training_payloads(user=user, payloads=payloads, namespaced=True)
                            error = exc.messages[0]
                        except ValidationError as exc:
                            error = " ".join(exc.messages)
                        except DatabaseError:
                            logger.exception("Historical training batch could not be saved")
                            error = "Enregistrement impossible. Aucune formation enregistrée ; réessayez après vérification."
                        else:
                            messages.success(request, f"{len(created)} formations historiques enregistrées en attente de validation RH.")
                            return redirect("matrix_view")
                elif valid and action == "preview":
                    token = signing.dumps({"user": user.pk, "digest": preview_digest(request.POST)}, salt=SALT)
            for index, (form, description) in enumerate(zip(forms, descriptions)):
                description["questionnaire_token"] = (
                    signing.dumps(questionnaire_context(form, description, line.pk), salt=SALT + ".questions")
                    if action == "questionnaires" else request.POST.get(f"answers-{index}-context", "")
                )
                description["index"] = index
                description["form"] = form
                entries.append(description)
    return render(request, "matrix/training_historical_bulk.html", {
        "selection": selection, "events": events, "entries": entries,
        "batch_error": error, "preview_token": token,
    })
