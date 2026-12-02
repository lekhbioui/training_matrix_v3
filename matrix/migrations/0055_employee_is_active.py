from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("matrix", "0054_requalification_training_plan_links")]
    operations = [migrations.AddField(
        model_name="employee", name="is_active",
        field=models.BooleanField(default=True, verbose_name="Actif"),
    )]
