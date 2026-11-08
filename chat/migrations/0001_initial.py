import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    dependencies = [
    ]

    operations = [
        migrations.CreateModel(
            name='KnowledgeBaseState',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('status', models.CharField(choices=[('empty', 'Empty'), ('loading', 'Loading'), ('ready', 'Ready'), ('error', 'Error')], default='empty', max_length=10)),
                ('generation', models.PositiveIntegerField(default=0)),
                ('last_reload_started_at', models.DateTimeField(blank=True, null=True)),
                ('last_reloaded_at', models.DateTimeField(blank=True, null=True)),
                ('error', models.TextField(blank=True)),
            ],
        ),
        migrations.CreateModel(
            name='KnowledgeSource',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('title', models.CharField(max_length=200)),
                ('source_type', models.CharField(default='web', max_length=50)),
                ('location', models.CharField(max_length=1000)),
                ('configuration', models.JSONField(blank=True, default=dict)),
                ('enabled', models.BooleanField(default=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
            ],
            options={
                'ordering': ['title', 'source_type', 'location'],
                'constraints': [models.UniqueConstraint(fields=('source_type', 'location'), name='unique_knowledge_source_location')],
            },
        ),
        migrations.CreateModel(
            name='DocumentChunk',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('position', models.PositiveIntegerField()),
                ('content', models.TextField()),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('source', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='chunks', to='chat.knowledgesource')),
            ],
            options={
                'ordering': ['source_id', 'position'],
                'constraints': [models.UniqueConstraint(fields=('source', 'position'), name='unique_chunk_position_per_source')],
            },
        ),
    ]
