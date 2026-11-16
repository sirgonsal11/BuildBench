import json
import random
import re
import time
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from chat import knowledge_base
from chat.services import GeminiError, generate_reply
from chat.views import MAX_MESSAGE_LENGTH, RETRIEVAL_LIMIT


DEFAULT_QUESTION_FILE = Path(__file__).resolve().parents[2] / 'evaluation_questions.json'
LABEL_PATTERN = re.compile(r'^[A-Za-z][A-Za-z0-9_-]*$')
CITATION_PATTERN = re.compile(r'\[\d+(?:\s*,\s*\d+)*\]')
MARKDOWN_PATTERN = re.compile(r'[*_`>#]')
ANSWER_PATTERN = re.compile(
    r'^\s*(?:option\s+)?([A-Za-z0-9_-]+)\b(.*)$',
    re.IGNORECASE | re.DOTALL,
)
UNCOVERED_PATTERNS = (
    re.compile(
        r'\b(?:provided\s+)?dataset\b.{0,80}\b(?:does not|doesn\'t)\s+'
        r'(?:cover|contain|include)\b', re.IGNORECASE | re.DOTALL,
    ),
    re.compile(
        r'\b(?:provided\s+)?sources?\b.{0,80}\b(?:do not|don\'t)\s+'
        r'(?:cover|contain|include)\b', re.IGNORECASE | re.DOTALL,
    ),
    re.compile(
        r'\b(?:not covered|not found|not included)\b.{0,50}\b'
        r'(?:dataset|sources?|context)\b', re.IGNORECASE | re.DOTALL,
    ),
)


def normalize_answer(value):
    """Return a comparison key that ignores case, punctuation, and whitespace."""
    return ''.join(character.casefold() for character in value if character.isalnum())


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
        required_keys = {'id', 'type', 'question', 'answer'}
        if kind == 'multiple_choice':
            required_keys.add('options')
        allowed_keys = required_keys | {'source'}
        if not required_keys <= set(question) <= allowed_keys:
            raise CommandError(
                f'{prefix} ({question_id}) must contain: '
                f'{", ".join(sorted(required_keys))}, with only optional "source".'
            )
        if kind not in ('true_false', 'multiple_choice'):
            raise CommandError(
                f'{prefix} ({question_id}) has unsupported type "{kind}".'
            )

        prompt = question.get('question')
        if not isinstance(prompt, str) or not prompt.strip():
            raise CommandError(f'{prefix} ({question_id}) needs a non-empty "question".')
        if 'source' in question and (
            not isinstance(question['source'], str) or not question['source'].strip()
        ):
            raise CommandError(
                f'{prefix} ({question_id}) "source" must be a non-empty string.'
            )

        if kind == 'true_false':
            if not isinstance(question['answer'], bool):
                raise CommandError(
                    f'{prefix} ({question_id}) must use a boolean true/false answer.'
                )
            continue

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
            normalized_label = normalize_answer(label)
            if normalized_label in normalized_labels:
                raise CommandError(
                    f'{prefix} ({question_id}) has option labels that collide after normalization.'
                )
            normalized_labels.add(normalized_label)
            if not isinstance(option_text, str) or not option_text.strip():
                raise CommandError(
                    f'{prefix} ({question_id}) option {label} needs non-empty text.'
                )
        answer = question['answer']
        if not isinstance(answer, str) or normalize_answer(answer) not in normalized_labels:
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


def build_retrieval_query(question):
    query = question['question'].strip()
    if question['type'] == 'multiple_choice':
        query += ' ' + ' '.join(question['options'].values())
    return query


def expected_answer(question):
    if question['type'] == 'true_false':
        return 'true' if question['answer'] else 'false'
    return normalize_answer(question['answer'])


def _clean_answer_text(reply):
    without_citations = CITATION_PATTERN.sub('', reply)
    cleaned = MARKDOWN_PATTERN.sub('', without_citations).strip()
    return re.sub(r'^[^\w]+', '', cleaned)


def parse_answer(reply, question):
    """Parse a decorated answer while rejecting prose and mismatched option text."""
    if not isinstance(reply, str):
        return None
    match = ANSWER_PATTERN.match(_clean_answer_text(reply))
    if not match:
        return None

    token = normalize_answer(match.group(1))
    tail = match.group(2).strip()
    if question['type'] == 'true_false':
        token = {'yes': 'true', 'no': 'false'}.get(token, token)
        if token not in ('true', 'false') or normalize_answer(tail):
            return None
        return token

    options = {normalize_answer(label): text for label, text in question['options'].items()}
    if token not in options:
        return None
    if normalize_answer(tail) and normalize_answer(tail) != normalize_answer(options[token]):
        return None
    return token


def is_not_covered(reply):
    return any(pattern.search(reply) for pattern in UNCOVERED_PATTERNS)


def _validate_run_options(options):
    if options['limit'] is not None and options['limit'] < 1:
        raise CommandError('--limit must be at least 1.')
    if options['sample'] is not None and options['sample'] < 1:
        raise CommandError('--sample must be at least 1.')
    if options['sample'] is not None and options['sample'] > 0:
        if options['sample'] > options.get('question_count', options['sample']):
            raise CommandError('--sample cannot exceed the number of questions in the file.')
    if options['delay'] < 0:
        raise CommandError('--delay cannot be negative.')
    if options['retries'] < 0:
        raise CommandError('--retries cannot be negative.')


class Command(BaseCommand):
    help = 'Evaluate Gemini RAG response accuracy using a JSON question set.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--file', type=Path, default=DEFAULT_QUESTION_FILE,
            help=f'Question JSON file (default: {DEFAULT_QUESTION_FILE})',
        )
        selection = parser.add_mutually_exclusive_group()
        selection.add_argument('--limit', type=int, help='Evaluate the first N questions.')
        selection.add_argument('--sample', type=int, help='Evaluate a random sample of N questions.')
        parser.add_argument(
            '--seed', type=int, default=0,
            help='Random seed for --sample (default: 0).',
        )
        parser.add_argument(
            '--delay', type=float, default=4.0,
            help='Seconds between questions and as the initial 429 retry delay (default: 4).',
        )
        parser.add_argument(
            '--retries', type=int, default=3,
            help='Retries after Gemini HTTP 429 responses (default: 3).',
        )
        parser.add_argument(
            '--output', type=Path,
            help='Optional path for JSON results, including raw replies.',
        )

    def handle(self, *args, **options):
        questions = load_questions(Path(options['file']))
        options['question_count'] = len(questions)
        _validate_run_options(options)

        if options['sample'] is not None:
            questions = random.Random(options['seed']).sample(questions, options['sample'])
        elif options['limit'] is not None:
            questions = questions[:options['limit']]

        for question in questions:
            prompt_length = len(build_prompt(question))
            if prompt_length > MAX_MESSAGE_LENGTH:
                raise CommandError(
                    f'Question "{question["id"].strip()}" generates a {prompt_length}-character '
                    f'prompt, exceeding the {MAX_MESSAGE_LENGTH}-character message limit.'
                )

        output_path = options['output']
        if output_path is not None and output_path.resolve() == Path(options['file']).resolve():
            raise CommandError('--output cannot overwrite the question file.')

        counts = {'correct': 0, 'incorrect': 0, 'not_covered': 0, 'errors': 0}
        results = []
        retries = options['retries']
        delay = options['delay']

        for index, question in enumerate(questions):
            question_id = question['id'].strip()
            expected = expected_answer(question)
            result_row = {
                'id': question_id,
                'question': question,
                'expected': expected,
                'source': question.get('source'),
                'status': None,
                'reply': None,
                'error': None,
            }

            try:
                chunks = knowledge_base.retrieve(
                    build_retrieval_query(question), limit=RETRIEVAL_LIMIT
                )
                for attempt in range(retries + 1):
                    try:
                        response = generate_reply(build_prompt(question), [], chunks)
                        break
                    except GeminiError as exc:
                        if exc.status != 429 or attempt >= retries:
                            raise
                        time.sleep(delay * (2 ** attempt))
                reply = response['reply']
                if not isinstance(reply, str):
                    raise TypeError('generate_reply returned a non-string reply.')
            except (GeminiError, knowledge_base.KnowledgeBaseError) as exc:
                counts['errors'] += 1
                result_row.update(status='error', error=str(exc))
                results.append(result_row)
                self.stdout.write(f'ERROR {question_id}: {exc}')
            else:
                result_row['reply'] = reply
                if is_not_covered(reply):
                    counts['not_covered'] += 1
                    result_row['status'] = 'not_covered'
                    self.stdout.write(f'NOT COVERED {question_id}: {reply}')
                elif parse_answer(reply, question) == expected:
                    counts['correct'] += 1
                    result_row['status'] = 'correct'
                    self.stdout.write(f'PASS {question_id}: expected {expected}, got {reply}')
                else:
                    counts['incorrect'] += 1
                    result_row['status'] = 'incorrect'
                    self.stdout.write(f'FAIL {question_id}: expected {expected}, got {reply!r}')
                results.append(result_row)

            if delay and index < len(questions) - 1:
                time.sleep(delay)

        evaluated = counts['correct'] + counts['incorrect'] + counts['not_covered']
        accuracy = counts['correct'] / evaluated * 100 if evaluated else None
        if accuracy is None:
            self.stdout.write('\nScore: 0/0 evaluated (N/A)')
        else:
            self.stdout.write(f'\nScore: {counts["correct"]}/{evaluated} evaluated ({accuracy:.1f}%)')
        self.stdout.write(
            f'Not covered: {counts["not_covered"]} (included as incorrect)'
        )
        self.stdout.write(f'Errors: {counts["errors"]} (excluded from accuracy)')

        if output_path is not None:
            report = {
                'summary': {**counts, 'evaluated': evaluated, 'accuracy_percent': accuracy},
                'results': results,
            }
            try:
                output_path.write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
            except OSError as exc:
                raise CommandError(f'Could not write results to "{output_path}": {exc}') from exc
