import logging

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.exceptions import ValidationError
from django.db import DatabaseError
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.utils.cache import patch_cache_control
from django.views.decorators.http import require_http_methods

from .forms_leader_training_bulk import (
    LeaderTrainingSelectionForm, LeaderTrainingEventFormSet, common_leader_lines,
)
from .permissions_leader_training import require_leader_bulk_access
from .services_leader_training_bulk import (
    MAX_LEADER_RECORDS, LeaderBatchError, submit_leader_batch, validate_leader_batch,
)

logger = logging.getLogger(__name__)
PREVIEW_SALT = "matrix.leader-historical-bulk.preview"


def leader_options_payload(lines):
    return {
        "lines": [{"id": line.pk, "label": f"{line.code} — {line.name}"} for line in lines],
        "tasks_by_line": {str(line.pk): [{"id": task.pk, "label": str(task)}
                                        for task in sorted(line.tasks.all(), key=lambda task: (task.order, task.code))]
                          for line in lines},
    }


@login_required
@require_http_methods(["GET"])
def leader_historical_bulk_options(request):
    require_leader_bulk_access(request.user)
    selection = LeaderTrainingSelectionForm(request.GET)
    if not request.GET.getlist("employees"):
        lines = []
    elif not selection.is_valid():
        return JsonResponse({"error": "Sélection de chefs invalide ou inactive."}, status=400)
    else:
        try:
            lines = common_leader_lines(selection.cleaned_data["employees"]).prefetch_related("tasks")
        except ValidationError as exc:
            return JsonResponse({"error": " ".join(exc.messages)}, status=400)
    response = JsonResponse(leader_options_payload(lines))
    patch_cache_control(response, private=True, no_store=True)
    return response


@login_required
@require_http_methods(["GET", "POST"])
def leader_historical_bulk(request):
    require_leader_bulk_access(request.user)
    posted = request.method == "POST"
    selection = LeaderTrainingSelectionForm(request.POST if posted else None)
    selection_valid = posted and selection.is_valid()
    allowed_lines = None
    if selection_valid:
        try:
            allowed_lines = common_leader_lines(selection.cleaned_data["employees"])
        except ValidationError as exc:
            selection.add_error(None, exc)
            selection_valid = False
    events = LeaderTrainingEventFormSet(request.POST if posted else None, prefix="events",
                                       form_kwargs={"allowed_lines": allowed_lines})
    entries, error, token = [], None, None
    if posted:
        events_valid = events.is_valid()
        if selection_valid and events_valid:
            employees = list(selection.cleaned_data["employees"].order_by("pk"))
            rows = [form.cleaned_data for form in events
                    if form.cleaned_data and not form.cleaned_data.get("DELETE")]
            if len(employees) * len(rows) > MAX_LEADER_RECORDS:
                error = "Limite de 200 formations individuelles par lot dépassée."
            else:
                payloads, descriptions = [], []
                for row in rows:
                    for employee in employees:
                        payloads.append({
                            "employee": str(employee.pk), "task": str(row["task"].pk),
                            "line": str(row["line"].pk), "level": str(row["level"]),
                            "date": row["date"].isoformat(), "note": row["note"],
                            "force_save": row["force_save"],
                        })
                        descriptions.append({"employee": employee, **row})
                forms = validate_leader_batch(user=request.user, payloads=payloads)
                valid = not any(form.errors for form in forms)
                proof = {"user": request.user.pk, "payloads": payloads}
                if valid and request.POST.get("action") == "confirm":
                    try:
                        previous = signing.loads(request.POST.get("preview_token", ""),
                                                 salt=PREVIEW_SALT, max_age=1800)
                        if previous != proof:
                            raise signing.BadSignature
                    except signing.BadSignature:
                        error = "Aperçu absent, expiré ou modifié. Vérifiez à nouveau le lot."
                    else:
                        try:
                            records = submit_leader_batch(user=request.user, payloads=payloads)
                        except LeaderBatchError as exc:
                            forms, error = exc.forms, exc.messages[0]
                        except ValidationError as exc:
                            error = " ".join(exc.messages)
                        except DatabaseError:
                            logger.exception("Leader historical batch failed")
                            error = "Enregistrement impossible. Aucune formation n'a été enregistrée."
                        else:
                            messages.success(request, f"{len(records)} formations historiques de chefs enregistrées et approuvées.")
                            return redirect("leader_historical_bulk")
                elif valid and request.POST.get("action") == "preview":
                    token = signing.dumps(proof, salt=PREVIEW_SALT, compress=True)
                for description, form in zip(descriptions, forms):
                    entries.append({**description, "errors": form.errors, "warnings": form.get_warnings()})
    return render(request, "matrix/leader_historical_bulk.html", {
        "selection": selection, "events": events, "entries": entries,
        "batch_error": error, "preview_token": token,
        "leader_options": leader_options_payload(allowed_lines.prefetch_related("tasks")
                                                  if allowed_lines is not None else []),
    })
