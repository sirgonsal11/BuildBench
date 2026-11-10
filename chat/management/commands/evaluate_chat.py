import json
import re
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.test import Client
from django.urls import reverse


DEFAULT_QUESTION_FILE = Path(__file__).resolve().parents[2] / 'evaluation_questions.json'
LABEL_PATTERN = re.compile(r'^[A-Za-z][A-Za-z0-9_-]*$')


def load_questions(path):
    """Load and validate the evaluator's JSON question set."""
    try:
        with path.open(encoding='utf-8') as question_file:
            data = json.load(question_file)
    except OSError as exc:
        raise CommandError(f'Could not read question file "{path}": {exc}') from exc
    except json.JSONDecodeError as exc:
        raise CommandError(f'Invalid JSON in "{path}": {exc}') from exc

    if not isinstance(data, dict) or set(data) != {'questions'}:
        raise CommandError('Question file must be an object with a "questions" array.')
    questions = data['questions']
    if not isinstance(questions, list) or not questions:
        raise CommandError('The "questions" array must contain at least one question.')

    seen_ids = set()
    for index, question in enumerate(questions, start=1):
        prefix = f'Question {index}'
        if not isinstance(question, dict):
            raise CommandError(f'{prefix} must be an object.')

        question_id = question.get('id')
        if not isinstance(question_id, str) or not question_id.strip():
            raise CommandError(f'{prefix} must have a non-empty string "id".')
        question_id = question_id.strip()
        if question_id in seen_ids:
            raise CommandError(f'{prefix} has duplicate id "{question_id}".')
        seen_ids.add(question_id)

        kind = question.get('type')
        expected_keys = {'id', 'type', 'question', 'answer'}
        if kind == 'multiple_choice':
            expected_keys.add('options')
        if set(question) != expected_keys:
            raise CommandError(
                f'{prefix} ({question_id}) must contain exactly: '
                f'{", ".join(sorted(expected_keys))}.'
            )
        if kind not in ('true_false', 'multiple_choice'):
            raise CommandError(
                f'{prefix} ({question_id}) has unsupported type "{kind}".'
            )

        prompt = question.get('question')
        if not isinstance(prompt, str) or not prompt.strip():
            raise CommandError(f'{prefix} ({question_id}) needs a non-empty "question".')

        if kind == 'true_false':
            if not isinstance(question['answer'], bool):
                raise CommandError(
                    f'{prefix} ({question_id}) must use a boolean true/false answer.'
                )
        else:
            options = question['options']
            if not isinstance(options, dict) or len(options) < 2:
                raise CommandError(
                    f'{prefix} ({question_id}) needs at least two labeled options.'
                )
            normalized_labels = set()
            for label, option_text in options.items():
                if not isinstance(label, str) or not LABEL_PATTERN.fullmatch(label):
                    raise CommandError(
                        f'{prefix} ({question_id}) has invalid option label {label!r}.'
                    )
                if label.upper() in normalized_labels:
                    raise CommandError(
                        f'{prefix} ({question_id}) has duplicate option labels ignoring case.'
                    )
                normalized_labels.add(label.upper())
                if not isinstance(option_text, str) or not option_text.strip():
                    raise CommandError(
                        f'{prefix} ({question_id}) option {label} needs non-empty text.'
                    )
            answer = question['answer']
            if not isinstance(answer, str) or answer.upper() not in normalized_labels:
                raise CommandError(
                    f'{prefix} ({question_id}) answer must match one of its option labels.'
                )

    return questions


def build_prompt(question):
    prompt = question['question'].strip()
    if question['type'] == 'true_false':
        return f'{prompt}\n\nRespond with only True or False.'

    options = '\n'.join(
        f'{label}. {text}' for label, text in question['options'].items()
    )
    return (
        f'{prompt}\n\nOptions:\n{options}\n\n'
        'Respond with only the option label.'
    )


def expected_answer(question):
    if question['type'] == 'true_false':
        return 'true' if question['answer'] else 'false'
    return question['answer'].strip().upper()


class Command(BaseCommand):
    help = 'Evaluate chat accuracy using a JSON file of true/false and multiple-choice questions.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--file',
            type=Path,
            default=DEFAULT_QUESTION_FILE,
            help=f'Question JSON file (default: {DEFAULT_QUESTION_FILE})',
        )

    def handle(self, *args, **options):
        questions = load_questions(Path(options['file']))
        client = Client(HTTP_HOST='localhost')
        correct_count = 0

        for question in questions:
            question_id = question['id'].strip()
            expected = expected_answer(question)
            try:
                response = client.post(
                    reverse('chat:send_message'),
                    data=json.dumps({'message': build_prompt(question), 'history': []}),
                    content_type='application/json',
                )
            except Exception as exc:  # Keep evaluating the remaining questions.
                self.stdout.write(f'FAIL {question_id}: request error ({exc})')
                continue

            if response.status_code != 200:
                self.stdout.write(
                    f'FAIL {question_id}: endpoint returned HTTP {response.status_code}'
                )
                continue

            try:
                result = response.json()
            except (ValueError, json.JSONDecodeError):
                self.stdout.write(f'FAIL {question_id}: endpoint returned invalid JSON')
                continue

            reply = result.get('reply') if isinstance(result, dict) else None
            if isinstance(reply, str) and reply.strip().casefold() == expected.casefold():
                correct_count += 1
                self.stdout.write(f'PASS {question_id}: expected {expected}, got {reply.strip()}')
            else:
                shown_reply = repr(reply) if reply is not None else '<missing reply>'
                self.stdout.write(f'FAIL {question_id}: expected {expected}, got {shown_reply}')

        total = len(questions)
        accuracy = correct_count / total * 100
        self.stdout.write(f'\nScore: {correct_count}/{total}')
        self.stdout.write(f'Accuracy: {accuracy:.1f}%')
