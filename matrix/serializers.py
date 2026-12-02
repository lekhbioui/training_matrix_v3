from rest_framework import serializers
from .models import Employee, Task, MatrixEntry, TrainingLevel
from rest_framework import viewsets
from rest_framework.permissions import IsAuthenticated

class EmployeeSerializer(serializers.ModelSerializer):
    class Meta:
        model = Employee
        fields = "__all__"
        read_only_fields = ("is_active",)

    def validate_matricule(self, value):
        value = value.strip().upper()
        existing = Employee.objects.filter(matricule__iexact=value)
        if self.instance:
            existing = existing.exclude(pk=self.instance.pk)
        if existing.exists():
            raise serializers.ValidationError(
                "Ce matricule existe déjà. Utilisez la réactivation RH si nécessaire."
            )
        return value

    def validate(self, attrs):
        if "is_active" in self.initial_data:
            raise serializers.ValidationError({"is_active": "Utilisez la gestion RH du statut."})
        if self.instance and not self.instance.is_active:
            raise serializers.ValidationError("Opérateur inactif : réactivation RH requise.")
        return attrs


class EmployeeViewSet(viewsets.ModelViewSet):
    http_method_names = ["get", "post", "put", "patch", "head", "options"]
    serializer_class = EmployeeSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        user = self.request.user
        # Le chef ne voit que ses employés
        return Employee.active_objects.filter(manager=user)

    def perform_create(self, serializer):
        # L’employé créé est automatiquement rattaché au chef connecté
        serializer.save(manager=self.request.user)

class TaskSerializer(serializers.ModelSerializer):
    class Meta:
        model = Task
        fields = "__all__"

class MatrixEntrySerializer(serializers.ModelSerializer):
    trainer = serializers.PrimaryKeyRelatedField(
        queryset=Employee.active_objects.filter(matrixentry__level=TrainingLevel.TRAINER),
        required=False,
        allow_null=True
    )

    class Meta:
        model = MatrixEntry
        fields = "__all__"

    def validate(self, attrs):
        employee = attrs.get("employee", getattr(self.instance, "employee", None))
        if employee and not employee.is_active:
            raise serializers.ValidationError("Opérateur inactif.")
        return attrs

    def validate_trainer(self, value):
        if value and not MatrixEntry.objects.filter(employee=value, level=TrainingLevel.TRAINER).exists():
            raise serializers.ValidationError("Le trainer doit être un employé de niveau 'P - Formateur'.")
        return value
