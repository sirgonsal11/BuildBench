import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from chat import knowledge_base
from chat.models import KnowledgeSource

DEFAULT_FILE = Path(__file__).resolve().parents[2] / 'fixtures' / 'knowledge_sources.json'


class Command(BaseCommand):
    help = (
        'Create or update the shared knowledge-base sources from '
        'chat/fixtures/knowledge_sources.json. Downloads nothing: run a reload '
        '(/knowledge-base/ or --reload) afterwards to build the searchable chunks.'
    )

    def add_arguments(self, parser):
        parser.add_argument('--file', default=str(DEFAULT_FILE), help='JSON file to load.')
        parser.add_argument(
            '--reload', action='store_true',
            help='Also rebuild the indexed chunks (downloads every enabled source).',
        )
        parser.add_argument(
            '--budget', type=float, default=600,
            help=(
                'Seconds the reload may run (default 600). Unlike the web reload, '
                'the CLI is not bound by a request timeout.'
            ),
        )

    def handle(self, *args, **options):
        try:
            rows = json.loads(Path(options['file']).read_text(encoding='utf-8'))
        except (OSError, ValueError) as exc:
            raise CommandError(f'Could not read {options["file"]}: {exc}') from exc

        created = updated = 0
        for row in rows:
            _, was_created = KnowledgeSource.objects.update_or_create(
                source_type=row.get('source_type', 'web'),
                location=row['location'],
                defaults={
                    'title': row['title'],
                    'description': row.get('description', ''),
                    'enabled': row.get('enabled', True),
                },
            )
            created += was_created
            updated += not was_created
        self.stdout.write(self.style.SUCCESS(
            f'{created} sources created, {updated} updated ({len(rows)} in file).'
        ))

        if options['reload']:
            try:
                result = knowledge_base.reload_knowledge_base(budget=options['budget'])
            except knowledge_base.KnowledgeBaseError as exc:
                raise CommandError(f'Reload failed: {exc}') from exc
            skipped = result.get('skipped', [])
            self.stdout.write(self.style.SUCCESS(
                f'Reloaded: {result["source_count"] - len(skipped)} of '
                f'{result["source_count"]} sources, {result["chunk_count"]} chunks.'
            ))
            if skipped:
                self.stdout.write(self.style.WARNING(
                    f'Partial reload: {len(skipped)} source(s) were skipped.'
                ))
            for item in skipped:
                self.stdout.write(
                    self.style.WARNING(f'  skipped {item["title"]}: {item["reason"]}')
                )
        else:
            self.stdout.write('Now reload the knowledge base at /knowledge-base/ to build the chunks.')
