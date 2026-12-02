# admin.py

from django.db import DatabaseError
from django.utils import timezone
from django.contrib.messages import constants as message_constants
from django.contrib import admin
from django.contrib.auth.models import User
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.utils.html import format_html
from django.urls import reverse
from django.db.models import Q
from import_export.admin import ImportExportModelAdmin
from django.core.exceptions import ValidationError, PermissionDenied
from django.http import HttpResponseRedirect

from .models import (
    Employee, LineTransfer, LineTransferApprovalRequest, PendingEmployee, ProductionLine, Task,
    MatrixEntry, TrainingApprovalRequest, TrainingRecord,
    RequalificationRecord, RequalificationApprovalRequest,
    QualityProfile, TrainingLevel
)
from .resources import TrainingRecordResource
from .forms_employee_admin import EmployeeAdminForm, LineTransferAdminForm
from . import services_employee_admin, services_employee_status


class EmployeeAdminWriteErrorsMixin:
    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        try:
            return super().changeform_view(request, object_id, form_url, extra_context)
        except ValidationError as exc:
            self.message_user(request, "; ".join(exc.messages), level=message_constants.ERROR)
            return HttpResponseRedirect(request.path)


class ActiveEmployeeOperationAdminMixin:
    """Historical records remain readable; inactive subjects cannot be edited."""
    def has_change_permission(self, request, obj=None):
        if obj is not None and not Employee.active_objects.filter(pk=obj.employee_id).exists():
            return False
        return super().has_change_permission(request, obj)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.remote_field.model is Employee:
            kwargs["queryset"] = Employee.active_objects.all()
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


# ═══════════════════════════════════════════════════════════════════════════════
# FILTRES PERSONNALISÉS
# ═══════════════════════════════════════════════════════════════════════════════

class YearFilter(admin.SimpleListFilter):
    title = 'Année'
    parameter_name = 'year'

    def lookups(self, request, model_admin):
        years = TrainingRecord.objects.dates('date', 'year', order='DESC')
        return [(str(d.year), str(d.year)) for d in years]

    def queryset(self, request, queryset):
        if self.value():
            return queryset.filter(date__year=self.value())
        return queryset


class MonthFilter(admin.SimpleListFilter):
    title = 'Mois'
    parameter_name = 'month'

    def lookups(self, request, model_admin):
        return [
            ('1','Janvier'),('2','Février'),('3','Mars'),
            ('4','Avril'),('5','Mai'),('6','Juin'),
            ('7','Juillet'),('8','Août'),('9','Septembre'),
            ('10','Octobre'),('11','Novembre'),('12','Décembre'),
        ]

    def queryset(self, request, queryset):
        if self.value():
            return queryset.filter(date__month=self.value())
        return queryset


class DayFilter(admin.SimpleListFilter):
    title = 'Jour'
    parameter_name = 'day'

    def lookups(self, request, model_admin):
        return [(str(i), str(i)) for i in range(1, 32)]

    def queryset(self, request, queryset):
        if self.value():
            return queryset.filter(date__day=self.value())
        return queryset


class WeekDayFilter(admin.SimpleListFilter):
    title = 'Jour de la semaine'
    parameter_name = 'weekday'

    def lookups(self, request, model_admin):
        return [
            ('2','Lundi'),('3','Mardi'),('4','Mercredi'),
            ('5','Jeudi'),('6','Vendredi'),('7','Samedi'),('1','Dimanche'),
        ]

    def queryset(self, request, queryset):
        if self.value():
            return queryset.filter(date__week_day=self.value())
        return queryset


class DateRangeFilter(admin.SimpleListFilter):
    title = 'Période'
    parameter_name = 'period'

    def lookups(self, request, model_admin):
        return [
            ('today',      "Aujourd'hui"),
            ('yesterday',  'Hier'),
            ('this_week',  'Cette semaine'),
            ('last_week',  'Semaine dernière'),
            ('this_month', 'Ce mois'),
            ('last_month', 'Mois dernier'),
            ('this_year',  'Cette année'),
            ('last_year',  'Année dernière'),
        ]

    def queryset(self, request, queryset):
        from datetime import timedelta
        today = timezone.now().date()

        mapping = {
            'today':      lambda: queryset.filter(date=today),
            'yesterday':  lambda: queryset.filter(date=today - timedelta(days=1)),
            'this_week':  lambda: queryset.filter(
                              date__gte=today - timedelta(days=today.weekday()),
                              date__lte=today),
            'last_week':  lambda: queryset.filter(
                              date__gte=today - timedelta(days=today.weekday() + 7),
                              date__lte=today - timedelta(days=today.weekday() + 1)),
            'this_month': lambda: queryset.filter(
                              date__year=today.year, date__month=today.month),
            'last_month': lambda: queryset.filter(
                              date__year=today.year if today.month > 1 else today.year - 1,
                              date__month=today.month - 1 if today.month > 1 else 12),
            'this_year':  lambda: queryset.filter(date__year=today.year),
            'last_year':  lambda: queryset.filter(date__year=today.year - 1),
        }
        fn = mapping.get(self.value())
        return fn() if fn else queryset


# ═══════════════════════════════════════════════════════════════════════════════
# FILTRES POUR EMPLOYEE
# ═══════════════════════════════════════════════════════════════════════════════

class HasUserAccountFilter(admin.SimpleListFilter):
    title = 'Compte utilisateur'
    parameter_name = 'has_user'

    def lookups(self, request, model_admin):
        return (
            ('yes', "✅ Avec compte (Chef d'équipe)"),
            ('no',  "❌ Sans compte (Opérateur)"),
        )

    def queryset(self, request, queryset):
        if self.value() == 'yes':
            return queryset.filter(user__isnull=False)
        if self.value() == 'no':
            return queryset.filter(user__isnull=True)
        return queryset


class IsTeamLeaderFilter(admin.SimpleListFilter):
    title = 'Rôle'
    parameter_name = 'role'

    def lookups(self, request, model_admin):
        return (
            ('team_leader', "👑 Chefs d'équipe"),
            ('operator',    "👷 Opérateurs"),
        )

    def queryset(self, request, queryset):
        if self.value() == 'team_leader':
            return queryset.filter(
                user__isnull=False,
                user__managed_lines__isnull=False
            ).distinct()
        if self.value() == 'operator':
            return queryset.filter(
                Q(user__isnull=True) |
                Q(user__managed_lines__isnull=True)
            ).distinct()
        return queryset


# ✅ NOUVEAU : Filtre par ligne de visibilité
class VisibleLineFilter(admin.SimpleListFilter):
    """
    Filtre les employés selon les lignes
    dans lesquelles ils sont visibles (M2M visible_lines).
    """
    title = 'Visible dans la matrice de'
    parameter_name = 'visible_line'

    def lookups(self, request, model_admin):
        lines = ProductionLine.objects.all().order_by('code')
        return [(str(l.pk), f"{l.code} — {l.name}") for l in lines]

    def queryset(self, request, queryset):
        if self.value():
            return queryset.filter(
                visible_lines__id=self.value()
            ).distinct()
        return queryset


# ✅ NOUVEAU : Filtre opérateurs multi-lignes
class MultiLineFilter(admin.SimpleListFilter):
    """Distingue les opérateurs mono-ligne des multi-lignes."""
    title = 'Présence multi-lignes'
    parameter_name = 'multi_line'

    def lookups(self, request, model_admin):
        return (
            ('yes', '🔀 Multi-lignes (≥ 2 matrices)'),
            ('no',  '➡️ Mono-ligne (1 matrice)'),
            ('none','⚠️ Aucune ligne de visibilité'),
        )

    def queryset(self, request, queryset):
        from django.db.models import Count
        if self.value() == 'yes':
            return queryset.annotate(
                vl_count=Count('visible_lines')
            ).filter(vl_count__gte=2)
        if self.value() == 'no':
            return queryset.annotate(
                vl_count=Count('visible_lines')
            ).filter(vl_count=1)
        if self.value() == 'none':
            return queryset.annotate(
                vl_count=Count('visible_lines')
            ).filter(vl_count=0)
        return queryset


# ═══════════════════════════════════════════════════════════════════════════════
# ✅ INLINE : Lignes de visibilité (lecture seule depuis Employee)
# ═══════════════════════════════════════════════════════════════════════════════

class VisibleLinesInline(admin.TabularInline):
    """
    Affiche en lecture seule les lignes de visibilité
    directement dans la fiche Employee.
    """
    model = Employee.visible_lines.through   # Table M2M intermédiaire
    verbose_name        = "Ligne de visibilité"
    verbose_name_plural = "Lignes de visibilité (matrices)"
    extra = 0

    # On laisse la gestion via filter_horizontal dans le form principal
    can_delete = True

    def has_add_permission(self, request, obj=None):
        return False   # Géré via le fieldset principal


# ═══════════════════════════════════════════════════════════════════════════════
# ADMIN EMPLOYEE
# ═══════════════════════════════════════════════════════════════════════════════

@admin.register(Employee)
class EmployeeAdmin(EmployeeAdminWriteErrorsMixin, admin.ModelAdmin):
    form = EmployeeAdminForm
    readonly_fields = ()

    def get_readonly_fields(self, request, obj=None):
        if not request.user.is_superuser:
            return ("first_name", "last_name", "matricule", "hire_date", "line", "manager", "visible_lines", "user", "is_active")
        if obj and not Employee.active_objects.filter(pk=obj.pk).exists():
            return ("line", "manager", "visible_lines", "user")
        return ()

    def has_add_permission(self, request):
        return request.user.is_active and request.user.is_superuser

    def has_change_permission(self, request, obj=None):
        return request.user.is_active and request.user.is_superuser

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.action(description="Désactiver les opérateurs", permissions=["change"])
    def deactivate_employees(self, request, queryset):
        services_employee_admin.require_employee_superuser(request.user)
        from .services_employee_status import set_employee_status
        for employee in queryset:
            set_employee_status(employee_id=employee.pk, user=request.user, is_active=False)

    @admin.action(description="Réactiver les opérateurs", permissions=["change"])
    def reactivate_employees(self, request, queryset):
        services_employee_admin.require_employee_superuser(request.user)
        from .services_employee_status import set_employee_status
        for employee in queryset:
            set_employee_status(employee_id=employee.pk, user=request.user, is_active=True)

    def get_actions(self, request):
        if not (request.user.is_active and request.user.is_superuser):
            return {}
        actions = super().get_actions(request)
        for name in ("deactivate_employees", "reactivate_employees"):
            method = getattr(type(self), name)
            actions[name] = (method, name, method.short_description)
        return actions


    # ── Colonnes de la liste ────────────────────────────────────────────
    list_display = (
        "is_active",
        "matricule",
        "full_name_display",
        "line",
        "visible_lines_display",   # ✅ NOUVEAU
        "manager",
        "user_status",
        "is_team_leader_display",
        "managed_lines_display",
    )

    # ── Filtres latéraux ────────────────────────────────────────────────
    list_filter = (
        "is_active",
        HasUserAccountFilter,
        IsTeamLeaderFilter,
        VisibleLineFilter,          # ✅ NOUVEAU
        MultiLineFilter,            # ✅ NOUVEAU
        "line",
        "manager",
    )

    # ── Recherche ───────────────────────────────────────────────────────
    search_fields = (
        "first_name",
        "last_name",
        "matricule",
        "user__username",
        "user__email",
        "visible_lines__name",      # ✅ NOUVEAU
        "visible_lines__code",      # ✅ NOUVEAU
    )

    list_per_page = 50

    # ── Édition en liste (colonnes simples uniquement) ──────────────────
    list_editable = ()

    # ── Fieldsets du formulaire de modification ─────────────────────────
    fieldsets = (
        ("👤 Informations personnelles", {
            "fields": ("first_name", "last_name", "matricule", "hire_date", "is_active"),
        }),
        ("🏭 Affectation principale", {
            "fields": ("line", "manager"),
            "description": (
                "<div style='background:#eff6ff;padding:10px;"
                "border-radius:5px;margin-bottom:10px;border-left:4px solid #3b82f6;'>"
                "ℹ️ La <strong>ligne principale</strong> détermine l'affectation "
                "habituelle de l'opérateur et son chef d'équipe responsable."
                "</div>"
            ),
        }),
        # ✅ NOUVEAU FIELDSET
        ("📊 Visibilité dans les matrices", {
            "fields": ("visible_lines",),
            "description": (
                "<div style='background:#f0fdf4;padding:10px;"
                "border-radius:5px;margin-bottom:10px;border-left:4px solid #22c55e;'>"
                "✅ Sélectionnez <strong>toutes les lignes</strong> dans lesquelles "
                "cet opérateur doit <strong>apparaître dans la matrice</strong>.<br>"
                "La ligne principale est automatiquement incluse.<br>"
                "Un opérateur peut être visible dans plusieurs matrices simultanément."
                "</div>"
            ),
        }),
        ("🔐 Compte utilisateur", {
            "fields": ("user",),
            "classes": ("collapse",),
            "description": (
                "<div style='background:#fff3cd;padding:10px;"
                "border-radius:5px;margin-bottom:10px;'>"
                "⚠️ Liez un compte utilisateur UNIQUEMENT si cet employé "
                "est un chef d'équipe qui doit se connecter à l'application."
                "</div>"
            ),
        }),
    )

    # ✅ Widget multi-sélection pour visible_lines
    filter_horizontal = ("visible_lines",)

    # ── Actions ─────────────────────────────────────────────────────────
    actions = [
        'unlink_user',
        'sync_visible_lines_from_main',    # ✅ NOUVEAU
        'add_to_all_managed_lines',        # ✅ NOUVEAU
        'clear_visible_lines',             # ✅ NOUVEAU
    ]

    # ── Queryset ─────────────────────────────────────────────────────────
    def get_queryset(self, request):
        qs = super().get_queryset(request).select_related(
            'line', 'manager', 'user'
        ).prefetch_related(
            'visible_lines'             # ✅ Pré-charger pour éviter N+1
        )
        if request.user.is_superuser or request.user.groups.filter(name="RH").exists():
            return qs
        return qs.filter(manager=request.user)

    def save_model(self, request, obj, form, change):
        services_employee_admin.require_employee_superuser(request.user)
        services_employee_admin.save_employee(
            employee=obj, user=request.user, expected_line_id=form.previous_line_id,
        )

    def save_related(self, request, form, formsets, change):
        services_employee_admin.require_employee_superuser(request.user)
        super().save_related(request, form, formsets, change)
        employee = form.instance
        desired = form.cleaned_data.get("is_active", employee.is_active)
        required = services_employee_admin.required_visible_lines(employee, form.previous_line_id)
        if employee.is_active and required:
            employee.visible_lines.add(*required)
        if desired != employee.is_active:
            updated = services_employee_status.set_employee_status(
                employee_id=employee.pk, user=request.user, is_active=desired,
            )
            employee.is_active = updated.is_active
        if employee.is_active and required:
            employee.visible_lines.add(*required)

    # ═══════════════════════════════════════════════════════════════════
    # COLONNES PERSONNALISÉES
    # ═══════════════════════════════════════════════════════════════════

    @admin.display(description='Nom complet', ordering='last_name')
    def full_name_display(self, obj):
        return f"{obj.first_name} {obj.last_name}"

    # ✅ NOUVELLE COLONNE : Lignes de visibilité
    @admin.display(description='Matrices (lignes visibles)')
    def visible_lines_display(self, obj):
        lines = obj.visible_lines.all()
        count = lines.count()

        if count == 0:
            return format_html(
                '<span style="background:#fee2e2;color:#991b1b;'
                'padding:3px 8px;border-radius:10px;font-size:11px;">'
                '⚠️ Aucune</span>'
            )

        # Afficher les badges de chaque ligne
        badges = []
        for line in lines[:4]:   # Max 4 badges
            # Ligne principale → badge vert, autres → badge bleu
            is_main = (obj.line and line.pk == obj.line.pk)
            bg    = '#dcfce7' if is_main else '#dbeafe'
            color = '#166534' if is_main else '#1e40af'
            icon  = '★' if is_main else '◆'

            badges.append(format_html(
                '<span style="background:{};color:{};padding:2px 7px;'
                'border-radius:8px;font-size:11px;margin:1px;'
                'display:inline-block;">{} {}</span>',
                bg, color, icon, line.code
            ))

        if count > 4:
            badges.append(format_html(
                '<span style="background:#f3f4f6;color:#6b7280;'
                'padding:2px 7px;border-radius:8px;font-size:11px;">'
                '+{} autres</span>',
                count - 4
            ))

        return format_html(" ".join([b for b in badges]))

    @admin.display(description='Compte')
    def user_status(self, obj):
        if obj.user:
            return format_html(
                '<span style="background:#D1FAE5;color:#065F46;'
                'padding:3px 8px;border-radius:10px;font-size:11px;">'
                '✅ {}</span>',
                obj.user.username
            )
        return format_html(
            '<span style="background:#FEE2E2;color:#991B1B;'
            'padding:3px 8px;border-radius:10px;font-size:11px;">'
            '❌ Non lié</span>'
        )

    @admin.display(description='Rôle')
    def is_team_leader_display(self, obj):
        if obj.user and ProductionLine.objects.filter(team_leaders=obj.user).exists():
            return format_html(
                '<span style="background:#EDE9FE;color:#5B21B6;'
                'padding:3px 8px;border-radius:10px;font-size:11px;">'
                '👑 Chef</span>'
            )
        return format_html(
            '<span style="background:#F3F4F6;color:#6B7280;'
            'padding:3px 8px;border-radius:10px;font-size:11px;">'
            '👷 Opérateur</span>'
        )

    @admin.display(description='Lignes gérées')
    def managed_lines_display(self, obj):
        if obj.user:
            lines = ProductionLine.objects.filter(team_leaders=obj.user)
            if lines.exists():
                return format_html(
                    '<span style="color:#059669;">{}</span>',
                    ", ".join([l.code for l in lines])
                )
        return format_html('<span style="color:#999;">—</span>')

    # ═══════════════════════════════════════════════════════════════════
    # ACTIONS PERSONNALISÉES
    # ═══════════════════════════════════════════════════════════════════

    @admin.action(description="🔗 Lier automatiquement à un User (par nom/matricule)")
    def link_to_user_auto(self, request, queryset):
        services_employee_admin.require_employee_superuser(request.user)
        linked, errors = 0, []

        for employee in queryset.filter(is_active=True):
            if employee.user:
                continue

            user = User.objects.filter(
                Q(first_name__iexact=employee.first_name,
                  last_name__iexact=employee.last_name) |
                Q(username__iexact=employee.matricule)
            ).first()

            if user:
                if not Employee.objects.filter(user=user).exists():
                    employee.user = user
                    employee.save()
                    linked += 1
                else:
                    errors.append(f"{employee}: User '{user.username}' déjà lié")
            else:
                errors.append(f"{employee}: Aucun User trouvé")

        if linked:
            self.message_user(request, f"✅ {linked} employé(s) lié(s).")
        if errors:
            self.message_user(
                request,
                f"⚠️ Erreurs: {'; '.join(errors[:5])}{'...' if len(errors) > 5 else ''}",
                level=message_constants.WARNING
            )

    @admin.action(description="🔓 Supprimer la liaison User")
    def unlink_user(self, request, queryset):
        services_employee_admin.require_employee_superuser(request.user)
        count = queryset.filter(is_active=True, user__isnull=False).update(user=None)
        self.message_user(request, f"✅ {count} liaison(s) supprimée(s).")

    @admin.action(description="👑 Créer un compte User et lier")
    def create_user_and_link(self, request, queryset):
        services_employee_admin.require_employee_superuser(request.user)
        created, errors = 0, []

        for employee in queryset.filter(is_active=True):
            if employee.user:
                errors.append(f"{employee}: déjà un compte")
                continue

            base = (
                f"{employee.first_name[0].lower()}{employee.last_name.lower()}"
            )
            base = ''.join(c for c in base if c.isalnum())[:20]

            username, counter = base, 1
            while User.objects.filter(username=username).exists():
                username = f"{base}{counter}"
                counter += 1

            user = User.objects.create_user(
                username=username,
                first_name=employee.first_name,
                last_name=employee.last_name,
                password='changeme123',
                is_staff=True,
            )
            employee.user = user
            employee.save()
            created += 1

        if created:
            self.message_user(
                request,
                f"✅ {created} compte(s) créé(s). Mot de passe : 'changeme123'"
            )
        if errors:
            self.message_user(
                request,
                f"⚠️ Ignorés: {'; '.join(errors[:3])}",
                level=message_constants.WARNING
            )

    # ✅ NOUVELLE ACTION : Synchroniser visible_lines depuis la ligne principale
    @admin.action(
        description="🔄 Synchroniser visible_lines depuis la ligne principale"
    )
    def sync_visible_lines_from_main(self, request, queryset):
        services_employee_admin.require_employee_superuser(request.user)
        """
        Pour chaque employé sélectionné :
        - Ajoute sa ligne principale (FK line) dans visible_lines
        - Ne supprime pas les lignes déjà cochées
        """
        synced, skipped = 0, 0

        for emp in queryset.filter(is_active=True):
            if emp.line:
                emp.visible_lines.add(emp.line)
                synced += 1
            else:
                skipped += 1

        if synced:
            self.message_user(
                request,
                f"✅ {synced} employé(s) synchronisé(s) : "
                f"ligne principale ajoutée dans visible_lines."
            )
        if skipped:
            self.message_user(
                request,
                f"⚠️ {skipped} employé(s) ignoré(s) : pas de ligne principale.",
                level=message_constants.WARNING
            )

    # ✅ NOUVELLE ACTION : Ajouter à toutes les lignes du manager
    @admin.action(
        description="➕ Ajouter aux matrices de toutes les lignes du manager"
    )
    def add_to_all_managed_lines(self, request, queryset):
        services_employee_admin.require_employee_superuser(request.user)
        """
        Pour chaque employé sélectionné :
        - Récupère toutes les lignes gérées par son manager
        - Les ajoute toutes dans visible_lines
        """
        updated, skipped = 0, 0

        for emp in queryset.filter(is_active=True):
            if emp.manager:
                managed = ProductionLine.objects.filter(
                    team_leaders=emp.manager
                )
                if managed.exists():
                    emp.visible_lines.add(*managed)
                    updated += 1
                else:
                    skipped += 1
            else:
                skipped += 1

        if updated:
            self.message_user(
                request,
                f"✅ {updated} employé(s) ajouté(s) à toutes "
                f"les lignes de leur manager."
            )
        if skipped:
            self.message_user(
                request,
                f"⚠️ {skipped} employé(s) ignoré(s) : manager ou lignes introuvables.",
                level=message_constants.WARNING
            )

    # ✅ NOUVELLE ACTION : Vider les lignes de visibilité
    @admin.action(description="🗑️ Vider les lignes de visibilité")
    def clear_visible_lines(self, request, queryset):
        services_employee_admin.require_employee_superuser(request.user)
        """Retire toutes les lignes de visibilité des employés sélectionnés."""
        count = 0
        for emp in queryset.filter(is_active=True):
            emp.visible_lines.set([emp.line] if emp.line_id else [])
            count += 1

        self.message_user(
            request,
            f"✅ Lignes de visibilité effacées pour {count} employé(s). "
            f"Pensez à re-synchroniser depuis la ligne principale.",
            level=message_constants.WARNING
        )


# ═══════════════════════════════════════════════════════════════════════════════
# ADMIN TASK
# ═══════════════════════════════════════════════════════════════════════════════

@admin.register(Task)
class TaskAdmin(admin.ModelAdmin):
    list_display = ("code", "task_number", "title", "lines_display", "order")
    list_filter  = ("lines",)
    search_fields = ("code", "title")
    filter_horizontal = ("lines",)
    ordering = ("order", "task_number")

    @admin.display(description='Lignes')
    def lines_display(self, obj):
        lines = obj.lines.all()
        return ", ".join([l.code for l in lines]) if lines else "-"


# ═══════════════════════════════════════════════════════════════════════════════
# ADMIN MATRIX ENTRY
# ═══════════════════════════════════════════════════════════════════════════════

@admin.register(MatrixEntry)
class MatrixEntryAdmin(ActiveEmployeeOperationAdminMixin, admin.ModelAdmin):
    list_display  = ("employee", "task", "level", "last_trained", "updated_at")
    list_filter   = ("level", "task", "employee__line")
    search_fields = ("employee__first_name", "employee__last_name", "task__title")

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "task":
            employee_id = request.GET.get("employee")
            if employee_id:
                emp = Employee.objects.filter(id=employee_id).first()
                if emp and emp.line:
                    kwargs["queryset"] = Task.objects.filter(lines=emp.line)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


# ═══════════════════════════════════════════════════════════════════════════════
# ADMIN TRAINING RECORD
# ═══════════════════════════════════════════════════════════════════════════════

@admin.register(TrainingRecord)
class TrainingRecordAdmin(ActiveEmployeeOperationAdminMixin, ImportExportModelAdmin):
    resource_class = TrainingRecordResource

    def get_readonly_fields(self, request, obj=None):
        fields = list(super().get_readonly_fields(request, obj))
        if obj and TrainingApprovalRequest.objects.filter(
            training_record=obj, requested_level__in=(TrainingLevel.SUPERVISED, TrainingLevel.TRAINER),
        ).exists():
            fields += ["approval_status", "approved_by", "approved_at", "rejection_reason"]
        return fields

    list_display = ("date", "employee", "task", "level",
                    "trainer", "get_year", "get_month")
    list_filter  = (
        "level", DateRangeFilter, YearFilter,
        MonthFilter, DayFilter, "trainer", "lines",
    )
    date_hierarchy    = 'date'
    search_fields     = (
        'employee__first_name', 'employee__last_name',
        'task__title', 'trainer__first_name',
    )
    ordering          = ('-date',)
    filter_horizontal = ('lines',)

    @admin.display(description='Année', ordering='date')
    def get_year(self, obj):
        return obj.date.year if obj.date else '-'

    @admin.display(description='Mois')
    def get_month(self, obj):
        if obj.date:
            months = ['','Jan','Fév','Mar','Avr','Mai','Juin',
                      'Juil','Août','Sep','Oct','Nov','Déc']
            return months[obj.date.month]
        return '-'

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "task":
            employee_id = request.GET.get("employee")
            if employee_id:
                emp = Employee.objects.filter(id=employee_id).first()
                if emp and emp.line:
                    kwargs["queryset"] = Task.objects.filter(lines=emp.line)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


# ═══════════════════════════════════════════════════════════════════════════════
# ADMIN PRODUCTION LINE
# ═══════════════════════════════════════════════════════════════════════════════

@admin.register(ProductionLine)
class ProductionLineAdmin(admin.ModelAdmin):
    list_display = (
        "code", "name",
        "team_leaders_display",
        "employee_count",
        "visible_employee_count",   # ✅ NOUVEAU
        "task_count",
    )
    search_fields     = ("code", "name")
    filter_horizontal = ("team_leaders",)

    fieldsets = (
        ('📋 Informations', {
            'fields': ('code', 'name'),
        }),
        ("👥 Chefs d'équipe", {
            'fields': ('team_leaders',),
            'description': (
                "<div style='background:#DBEAFE;padding:10px;"
                "border-radius:5px;margin-bottom:10px;'>"
                "ℹ️ Sélectionnez les utilisateurs chefs d'équipe de cette ligne."
                "</div>"
            ),
        }),
    )

    @admin.display(description="Chefs d'équipe")
    def team_leaders_display(self, obj):
        leaders = obj.team_leaders.all()
        if not leaders:
            return format_html('<span style="color:#999;">Aucun chef assigné</span>')

        parts = []
        for leader in leaders:
            has_profile = Employee.objects.filter(user=leader).exists()
            bg    = '#D1FAE5' if has_profile else '#FEF3C7'
            color = '#065F46' if has_profile else '#92400E'
            icon  = '✅' if has_profile else '⚠️'
            parts.append(format_html(
                '<span style="background:{};color:{};padding:2px 6px;'
                'border-radius:5px;margin:2px;display:inline-block;">{} {}</span>',
                bg, color, icon,
                leader.get_full_name() or leader.username
            ))
        return format_html(" ".join(parts))

    @admin.display(description='Employés (principale)')
    def employee_count(self, obj):
        """Opérateurs dont la ligne FK principale est cette ligne."""
        count = Employee.objects.filter(line=obj).count()
        return format_html(
            '<span style="background:#E0E7FF;color:#3730A3;'
            'padding:3px 8px;border-radius:10px;">{}</span>',
            count
        )

    # ✅ NOUVELLE COLONNE
    @admin.display(description='Visibles dans la matrice')
    def visible_employee_count(self, obj):
        """
        Opérateurs qui apparaissent dans la matrice de cette ligne
        (via visible_lines M2M).
        """
        count = Employee.objects.filter(visible_lines=obj).count()
        color_bg    = '#dcfce7' if count > 0 else '#f3f4f6'
        color_text  = '#166534' if count > 0 else '#6b7280'
        return format_html(
            '<span style="background:{};color:{};'
            'padding:3px 8px;border-radius:10px;font-weight:600;">'
            '👁 {}</span>',
            color_bg, color_text, count
        )

    @admin.display(description='Tâches')
    def task_count(self, obj):
        count = obj.tasks.count()
        return format_html(
            '<span style="background:#FCE7F3;color:#9D174D;'
            'padding:3px 8px;border-radius:10px;">{}</span>',
            count
        )


# ═══════════════════════════════════════════════════════════════════════════════
# ADMIN TRAINING APPROVAL REQUEST
# ═══════════════════════════════════════════════════════════════════════════════

from .services_training_approval import approve_training_request


@admin.register(TrainingApprovalRequest)
class TrainingApprovalRequestAdmin(admin.ModelAdmin):

    list_display = (
        "employee",
        "task",
        "requested_level",
        "requested_by",
        "status_display",
        "date_requested",
        "training_plan_link",
    )

    list_filter = (
        "approved",
        "requested_level",
        "date_requested",
    )

    search_fields = (
        "employee__first_name",
        "employee__last_name",
        "employee__matricule",
        "task__title",
    )

    date_hierarchy = "date_requested"

    ordering = ("-date_requested",)

    list_per_page = 50

    actions = (
        "approve_selected",
        "repair_approved",
    )

    # Les demandes sont créées par les workflows applicatifs.
    def has_add_permission(self, request):
        return False

    # Empêcher l'édition directe de la décision et des
    # informations sensibles.
    def get_readonly_fields(self, request, obj=None):
        return (
            "employee",
            "task",
            "requested_level",
            "line",
            "training_date",
            "training_record",
            "requested_by",
            "date_requested",
            "approved",
            "reviewed_by",
            "reviewed_at",
            "rejection_reason",
            "notification_seen",
            "training_plan_link",
        )

    def get_exclude(self, request, obj=None):
        return ("training_plan_image",)

    @admin.display(description="Plan de formation")
    def training_plan_link(self, obj):
        if obj and obj.has_training_plan:
            return format_html(
                '<a href="{}" target="_blank" rel="noopener">'
                'Voir le plan</a>',
                reverse("training_plan_view", args=[obj.pk]),
            )

        return "Aucun plan — dérogation admin possible"

    @admin.display(description="Statut")
    def status_display(self, obj):
        if obj.approved is None:
            return "⏳ En attente"

        if obj.approved is True:
            return "✅ Approuvé"

        return "❌ Refusé"

    def _execute_approvals(self, request, queryset):
        success = 0
        errors = []

        if not request.user.is_superuser:
            self.message_user(
                request,
                "Cette dérogation est réservée aux superadministrateurs.",
                level=message_constants.ERROR,
            )
            return

        for approval in queryset.order_by("pk"):
            try:
                training = approve_training_request(
                    request_id=approval.pk,
                    user=request.user,
                    allow_missing_plan=True,
                )

            except ValidationError as exc:
                errors.append(
                    f"Demande #{approval.pk} : "
                    + "; ".join(exc.messages)
                )

            except DatabaseError:
                errors.append(
                    f"Demande #{approval.pk} : erreur de base de données."
                )

            else:
                success += 1

        if success:
            self.message_user(
                request,
                f"{success} formation(s) synchronisée(s) "
                "avec la matrice.",
                level=message_constants.SUCCESS,
            )

        if errors:
            self.message_user(
                request,
                "\n".join(errors[:10]),
                level=message_constants.ERROR,
            )

    @admin.action(
        description="✅ Approuver et synchroniser (plan facultatif)"
    )
    def approve_selected(self, request, queryset):
        pending = queryset.filter(approved__isnull=True)
        self._execute_approvals(request, pending)

    @admin.action(
        description="🔄 Réparer les approbations déjà effectuées"
    )
    def repair_approved(self, request, queryset):
        approved = queryset.filter(approved=True)
        self._execute_approvals(request, approved)


# ═══════════════════════════════════════════════════════════════════════════════
# ADMIN LINE TRANSFER
# ═══════════════════════════════════════════════════════════════════════════════

@admin.register(LineTransfer)
class LineTransferAdmin(EmployeeAdminWriteErrorsMixin, ActiveEmployeeOperationAdminMixin, admin.ModelAdmin):
    form = LineTransferAdminForm
    list_display = ("transfer_date", "employee", "from_line", "to_line", "transferred_by", "reason")
    list_filter = ("transfer_date", "from_line", "to_line")
    search_fields = ("employee__first_name", "employee__last_name", "reason")
    date_hierarchy = "transfer_date"

    def has_add_permission(self, request):
        return request.user.is_active and request.user.is_superuser

    def has_change_permission(self, request, obj=None):
        return obj is None and request.user.is_active and request.user.is_superuser

    def has_delete_permission(self, request, obj=None):
        return False

    def get_fields(self, request, obj=None):
        if obj:
            return ("employee", "from_line", "to_line", "transfer_date", "transferred_by", "reason")
        return ("employee", "to_line", "new_manager", "reason")

    def get_readonly_fields(self, request, obj=None):
        return self.get_fields(request, obj) if obj else ()

    def save_model(self, request, obj, form, change):
        services_employee_admin.require_employee_superuser(request.user)
        if change:
            raise PermissionDenied
        transfer = services_employee_admin.transfer_employee(
            employee_id=obj.employee_id, to_line=obj.to_line,
            manager=form.cleaned_data.get("new_manager"), user=request.user, reason=obj.reason,
        )
        obj.__dict__.update(transfer.__dict__)

    def delete_model(self, request, obj):
        raise PermissionDenied

    def delete_queryset(self, request, queryset):
        raise PermissionDenied


# ═══════════════════════════════════════════════════════════════════════════════
# ADMIN REQUALIFICATION RECORD
# ═══════════════════════════════════════════════════════════════════════════════

@admin.register(RequalificationRecord)
class RequalificationRecordAdmin(ActiveEmployeeOperationAdminMixin, admin.ModelAdmin):
    readonly_fields = ('approval_request', 'training_record')

    def has_add_permission(self, request):
        # New records must be produced by the form/decision transaction.
        return False

    list_display = [
        'requalification_date', 'employee_display', 'line_display',
        'task_display', 'previous_level_badge', 'result_badge',
        'new_level_badge', 'days_since_training', 'evaluated_by_display',
    ]
    list_filter = [
        'result', 'requalification_date',
        'line', 'new_level', 'evaluated_by',
    ]
    search_fields = [
        'employee__first_name', 'employee__last_name',
        'employee__matricule', 'task__title', 'task__code',
        'line__code', 'notes',
    ]
    ordering       = ['-requalification_date']
    list_per_page  = 25
    date_hierarchy = 'requalification_date'
    raw_id_fields  = ['employee', 'task', 'line', 'evaluated_by']

    fieldsets = (
        ('Informations principales', {
            'fields': ('employee', 'task', 'line', 'requalification_date'),
        }),
        ('Résultat', {
            'fields': ('previous_level', 'result', 'new_level'),
        }),
        ('Détails', {
            'fields': (
                'original_training_date', 'days_since_training',
                'evaluated_by', 'requalifier_name', 'notes',
            ),
        }),
    )

    actions = ['export_csv']

    @admin.display(description='Employé', ordering='employee__last_name')
    def employee_display(self, obj):
        if obj.employee:
            return format_html(
                '<strong>{} {}</strong><br>'
                '<small style="color:#666;">{}</small>',
                obj.employee.first_name,
                obj.employee.last_name,
                obj.employee.matricule,
            )
        return '-'

    @admin.display(description='Ligne', ordering='line__code')
    def line_display(self, obj):
        if obj.line:
            return format_html(
                '<span style="background:#e2e8f0;padding:2px 8px;'
                'border-radius:4px;font-size:12px;">{}</span>',
                obj.line.code
            )
        return '-'

    @admin.display(description='Tâche', ordering='task__title')
    def task_display(self, obj):
        if obj.task:
            title = (
                obj.task.title[:25] + '...'
                if len(obj.task.title) > 25
                else obj.task.title
            )
            return format_html(
                '<span title="{}">{}</span>', obj.task.title, title
            )
        return format_html('<em style="color:#999;">Général</em>')

    @admin.display(description='Ancien', ordering='previous_level')
    def previous_level_badge(self, obj):
        return self._level_badge(obj.previous_level)

    @admin.display(description='Nouveau', ordering='new_level')
    def new_level_badge(self, obj):
        return self._level_badge(obj.new_level)

    def _level_badge(self, level):
        config = {
            0: ('I', '#fef3c7', '#92400e'),
            1: ('L', '#dbeafe', '#1e40af'),
            3: ('U', '#dcfce7', '#166534'),
        }
        if level is not None and level in config:
            label, bg, color = config[level]
            return format_html(
                '<span style="background:{};color:{};padding:4px 10px;'
                'border-radius:50%;font-weight:bold;font-size:12px;">{}</span>',
                bg, color, label
            )
        return '-'

    @admin.display(description='Résultat', ordering='result')
    def result_badge(self, obj):
        config = {
            'PASS':      ('✓ Maintien',  '#dcfce7', '#166534'),
            'UPGRADE':   ('↑ Montée',    '#dbeafe', '#1e40af'),
            'DOWNGRADE': ('↓ Descente',  '#fff7ed', '#c2410c'),
            'RETRAIN':   ('⟳ À reformer','#fef2f2', '#dc2626'),
        }
        if obj.result in config:
            label, bg, color = config[obj.result]
            return format_html(
                '<span style="background:{};color:{};padding:4px 12px;'
                'border-radius:12px;font-weight:500;font-size:11px;">{}</span>',
                bg, color, label
            )
        return '-'

    @admin.display(description='Évaluateur', ordering='evaluated_by__last_name')
    def evaluated_by_display(self, obj):
        if obj.evaluated_by:
            return (
                f"{obj.evaluated_by.first_name} {obj.evaluated_by.last_name}"
            )
        return '-'

    @admin.action(description='✓ Marquer comme Réussi')
    def mark_as_pass(self, request, queryset):
        count = queryset.filter(employee__is_active=True).update(result='PASS')
        self.message_user(request, f'{count} requalification(s) marquée(s) comme réussie(s).')

    @admin.action(description='⟳ Marquer comme À reformer')
    def mark_as_retrain(self, request, queryset):
        count = queryset.filter(employee__is_active=True).update(result='RETRAIN')
        self.message_user(request, f'{count} requalification(s) marquée(s) à reformer.')

    @admin.action(description='📥 Exporter en CSV')
    def export_csv(self, request, queryset):
        import csv
        from django.http import HttpResponse

        response = HttpResponse(content_type='text/csv')
        response['Content-Disposition'] = (
            'attachment; filename="requalifications.csv"'
        )
        response.write('\ufeff')

        writer = csv.writer(response, delimiter=';')
        writer.writerow([
            'Date', 'Employé', 'Matricule', 'Ligne', 'Tâche',
            'Ancien', 'Résultat', 'Nouveau', 'Jours', 'Évaluateur', 'Notes',
        ])
        levels = {0: 'I', 1: 'L', 3: 'U'}

        for obj in queryset:
            writer.writerow([
                obj.requalification_date.strftime('%d/%m/%Y') if obj.requalification_date else '',
                f"{obj.employee.first_name} {obj.employee.last_name}" if obj.employee else '',
                obj.employee.matricule if obj.employee else '',
                obj.line.code if obj.line else '',
                obj.task.title if obj.task else 'Général',
                levels.get(obj.previous_level, '-'),
                obj.get_result_display() if obj.result else '',
                levels.get(obj.new_level, '-'),
                obj.days_since_training or '',
                (f"{obj.evaluated_by.first_name} {obj.evaluated_by.last_name}"
                 if obj.evaluated_by else ''),
                obj.notes or '',
            ])
        return response

    def get_queryset(self, request):
        return super().get_queryset(request).select_related(
            'employee', 'task', 'line', 'evaluated_by'
        )

    def save_model(self, request, obj, form, change):
        if not obj.evaluated_by:
            obj.evaluated_by = request.user
        super().save_model(request, obj, form, change)


# ═══════════════════════════════════════════════════════════════════════════════
# ADMIN REQUALIFICATION APPROVAL REQUEST
# ═══════════════════════════════════════════════════════════════════════════════

@admin.register(RequalificationApprovalRequest)
class RequalificationApprovalRequestAdmin(admin.ModelAdmin):
    exclude = ('training_plan_image',)
    readonly_fields = ('approved', 'decision_date', 'decision_by', 'requested_by', 'training_plan_link')

    def has_add_permission(self, request):
        return False

    @admin.display(description='Plan de formation')
    def training_plan_link(self, obj):
        if obj and obj.has_training_plan:
            return format_html('<a href="{}" target="_blank" rel="noopener">Voir le plan</a>',
                               reverse('requalification_plan_view', args=[obj.pk]))
        return 'Plan indisponible'

    list_display = [
        'employee', 'task', 'requested_result',
        'requested_by', 'date_requested', 'status_display',
    ]
    list_filter   = ['approved', 'requested_result', 'date_requested', 'line']
    search_fields = [
        'employee__first_name', 'employee__last_name', 'employee__matricule',
    ]
    date_hierarchy = 'date_requested'

    @admin.display(description='Statut')
    def status_display(self, obj):
        if obj.approved is None:
            return format_html(
                '<span style="background:#FEF3C7;color:#92400E;'
                'padding:3px 8px;border-radius:10px;">⏳ En attente</span>'
            )
        if obj.approved:
            return format_html(
                '<span style="background:#D1FAE5;color:#065F46;'
                'padding:3px 8px;border-radius:10px;">✅ Approuvé</span>'
            )
        return format_html(
            '<span style="background:#FEE2E2;color:#991B1B;'
            'padding:3px 8px;border-radius:10px;">❌ Refusé</span>'
        )


# ═══════════════════════════════════════════════════════════════════════════════
# EXTENSION USER ADMIN
# ═══════════════════════════════════════════════════════════════════════════════

class EmployeeProfileInline(admin.StackedInline):
    model               = Employee
    show_change_link = True
    readonly_fields = ("first_name", "last_name", "matricule", "line", "manager", "hire_date", "visible_lines", "is_active")

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
    can_delete          = False
    verbose_name        = "Profil Employé"
    verbose_name_plural = "Profil Employé"
    fk_name             = 'user'
    extra               = 0

    fieldsets = (
        ('Profil Employé lié', {
            'fields': (
                'first_name', 'last_name', 'matricule',
                'line', 'manager', 'hire_date', 'visible_lines',
                'is_active',
            ),
        }),
    )
    # ✅ Afficher visible_lines dans l'inline aussi
    filter_horizontal = ('visible_lines',)

    def has_add_permission(self, request, obj=None):
        return False


class CustomUserAdmin(BaseUserAdmin):
    inlines = [EmployeeProfileInline]

    def has_delete_permission(self, request, obj=None):
        if obj and not request.user.is_superuser and Employee.objects.filter(Q(user=obj) | Q(manager=obj)).exists():
            return False
        return super().has_delete_permission(request, obj)

    def delete_model(self, request, obj):
        if not self.has_delete_permission(request, obj):
            raise PermissionDenied
        super().delete_model(request, obj)

    def delete_queryset(self, request, queryset):
        if not request.user.is_superuser and Employee.objects.filter(
            Q(user__in=queryset) | Q(manager__in=queryset),
        ).exists():
            raise PermissionDenied
        super().delete_queryset(request, queryset)

    list_display = [
        'username', 'email', 'first_name', 'last_name',
        'is_staff', 'employee_profile_status', 'managed_lines_display',
    ]

    @admin.display(description='Profil Employé')
    def employee_profile_status(self, obj):
        try:
            if obj.employee_profile:
                return format_html(
                    '<span style="background:#D1FAE5;color:#065F46;'
                    'padding:3px 8px;border-radius:10px;">✅ {}</span>',
                    obj.employee_profile.matricule
                )
        except Employee.DoesNotExist:
            pass
        return format_html(
            '<span style="background:#FEE2E2;color:#991B1B;'
            'padding:3px 8px;border-radius:10px;">❌ Non lié</span>'
        )

    @admin.display(description="Chef d'équipe de")
    def managed_lines_display(self, obj):
        lines = obj.managed_lines.all()
        if lines.exists():
            return format_html(
                '<span style="background:#EDE9FE;color:#5B21B6;'
                'padding:3px 8px;border-radius:10px;">👑 {}</span>',
                ", ".join([l.code for l in lines[:3]])
            )
        return format_html('<span style="color:#999;">—</span>')


admin.site.unregister(User)
admin.site.register(User, CustomUserAdmin)


# ═══════════════════════════════════════════════════════════════════════════════
# ADMIN QUALITY PROFILE
# ═══════════════════════════════════════════════════════════════════════════════

@admin.register(QualityProfile)
class QualityProfileAdmin(admin.ModelAdmin):
    list_display  = ('user', 'get_fullname', 'is_active', 'created_at')
    list_filter   = ('is_active',)
    list_editable = ('is_active',)
    search_fields = ('user__username', 'user__first_name', 'user__last_name')

    @admin.display(description='Nom complet')
    def get_fullname(self, obj):
        return obj.user.get_full_name() or '—'



@admin.register(LineTransferApprovalRequest)
class LineTransferApprovalRequestAdmin(ActiveEmployeeOperationAdminMixin, admin.ModelAdmin):
    list_display = [
        'employee',
        'from_line',
        'to_line',
        'new_manager',
        'requested_by',
        'date_requested',
        'approved',
        'decision_date',
    ]

    list_filter = [
        'approved',
        'date_requested',
        'from_line',
        'to_line',
    ]

    search_fields = [
        'employee__first_name',
        'employee__last_name',
        'employee__matricule',
    ]

    # ✅ Permet la suppression en masse
    actions = ['delete_selected']
# ═══════════════════════════════════════════════════════════════════════════════
# PERSONNALISATION DU SITE
# ═══════════════════════════════════════════════════════════════════════════════


# admin.py
@admin.register(PendingEmployee)
class PendingEmployeeAdmin(admin.ModelAdmin):
    list_display = [
        'matricule',
        'first_name',
        'last_name',
        'hire_date',
        'created_by',
        'created_at',
    ]
    search_fields = [
        'matricule',
        'first_name',
        'last_name',
    ]
    list_filter  = ['created_at', 'created_by']
    actions      = ['delete_selected']
admin.site.site_header  = "🏭 Gestion des Matrices de Formation"
admin.site.site_title   = "Admin Matrices"
admin.site.index_title  = "Tableau de bord administrateur"


# admin.py

from django.contrib import admin

from .models import (
    TrainingQuestion,
    TrainingQuestionnaire,
    TrainingQuestionAnswer,
)


@admin.register(TrainingQuestion)
class TrainingQuestionAdmin(admin.ModelAdmin):
    list_display = (
        "short_text",
        "level",
        "line",
        "task",
        "answer_type",
        "is_required",
        "is_blocking",
        "is_active",
        "order",
    )

    list_filter = (
        "level",
        "line",
        "answer_type",
        "is_required",
        "is_blocking",
        "is_active",
    )

    search_fields = (
        "text",
        "task__title",
        "task__code",
        "line__name",
        "line__code",
    )

    ordering = (
        "line",
        "task",
        "order",
    )

    def short_text(self, obj):
        return obj.text[:80]

    short_text.short_description = "Question"


class TrainingQuestionAnswerInline(admin.TabularInline):
    model = TrainingQuestionAnswer
    extra = 0
    can_delete = False
    readonly_fields = (
        "question",
        "question_text_snapshot",
        "boolean_answer",
        "text_answer",
        "comment",
        "is_compliant",
    )


@admin.register(TrainingQuestionnaire)
class TrainingQuestionnaireAdmin(admin.ModelAdmin):
    list_display = (
        "training_record",
        "line",
        "answered_by",
        "is_compliant",
        "completed_at",
    )

    list_filter = (
        "is_compliant",
        "line",
        "completed_at",
    )

    readonly_fields = (
        "training_record",
        "line",
        "answered_by",
        "is_compliant",
        "general_comment",
        "completed_at",
    )

    inlines = [
        TrainingQuestionAnswerInline,
    ]
