import uuid
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('chat', '0004_knowledgesource_description'),
    ]

    operations = [
        migrations.CreateModel(
            name='ChatRequestMetric',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('request_id', models.UUIDField(default=uuid.uuid4, editable=False, unique=True)),
                ('started_at', models.DateTimeField(db_index=True)),
                ('total_ms', models.FloatField()),
                ('routing_ms', models.FloatField(blank=True, null=True)),
                ('retrieval_ms', models.FloatField(blank=True, null=True)),
                ('generation_ms', models.FloatField(blank=True, null=True)),
                ('status_code', models.PositiveSmallIntegerField()),
                ('error_type', models.CharField(blank=True, max_length=40)),
            ],
            options={
                'ordering': ['-started_at', '-pk'],
            },
        ),
    ]
