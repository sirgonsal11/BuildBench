import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.http import HttpResponse
from django.test import TestCase, override_settings
from django.urls import reverse


class ChatPageTests(TestCase):
    def test_index_renders(self):
        response = self.client.get(reverse('chat:index'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="composer"')


class SendMessageTests(TestCase):
    url = reverse('chat:send_message')

    def post(self, body):
        return self.client.post(self.url, data=body, content_type='application/json')

    def test_returns_reply(self):
        response = self.post(json.dumps({'message': 'Which CPU should I pick?'}))
        self.assertEqual(response.status_code, 200)
        self.assertIn('reply', response.json())
        self.assertEqual(response.json()['sources'], [])

    def test_rejects_empty_message(self):
        response = self.post(json.dumps({'message': '   '}))
        self.assertEqual(response.status_code, 400)

    def test_rejects_bad_json(self):
        response = self.post('not json')
        self.assertEqual(response.status_code, 400)

    def test_rejects_get(self):
        self.assertEqual(self.client.get(self.url).status_code, 405)


class EvaluateChatCommandTests(TestCase):
    def write_questions(self, questions):
        temp_file = tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', suffix='.json', delete=False)
        self.addCleanup(Path(temp_file.name).unlink, missing_ok=True)
        with temp_file:
            json.dump({'questions': questions}, temp_file)
        return temp_file.name

    def test_loads_true_false_and_multiple_choice_questions(self):
        question_file = self.write_questions([
            {'id': 'tf-1', 'type': 'true_false', 'question': 'Statement?', 'answer': True},
            {
                'id': 'mc-1',
                'type': 'multiple_choice',
                'question': 'Choose one.',
                'options': {'A': 'First', 'B': 'Second'},
                'answer': 'B',
            },
        ])
        from chat.management.commands.evaluate_chat import load_questions

        self.assertEqual(len(load_questions(Path(question_file))), 2)

    def test_rejects_invalid_question_before_submitting_anything(self):
        question_file = self.write_questions([
            {'id': 'bad-1', 'type': 'multiple_choice', 'question': 'Choose one.',
             'options': {'A': 'First', 'B': 'Second'}, 'answer': 'C'},
        ])
        with patch('chat.views.generate_reply') as generate_reply:
            with self.assertRaises(CommandError):
                call_command('evaluate_chat', file=question_file)
            generate_reply.assert_not_called()

    def test_evaluates_endpoint_and_scores_exact_normalized_answers(self):
        question_file = self.write_questions([
            {'id': 'tf-1', 'type': 'true_false', 'question': 'Statement?', 'answer': True},
            {
                'id': 'mc-1', 'type': 'multiple_choice', 'question': 'Choose one.',
                'options': {'A': 'First', 'B': 'Second'}, 'answer': 'B',
            },
            {'id': 'tf-2', 'type': 'true_false', 'question': 'Another statement?', 'answer': False},
        ])
        output = tempfile.SpooledTemporaryFile(mode='w+', encoding='utf-8')
        self.addCleanup(output.close)
        with patch('chat.views.generate_reply', side_effect=[
            {'reply': ' TRUE ', 'sources': []},
            {'reply': 'B', 'sources': []},
            {'reply': 'False because it is not true.', 'sources': []},
        ]) as generate_reply:
            call_command('evaluate_chat', file=question_file, stdout=output)

        output.seek(0)
        result = output.read()
        self.assertIn('PASS tf-1', result)
        self.assertIn('PASS mc-1', result)
        self.assertIn('FAIL tf-2', result)
        self.assertIn('Score: 2/3', result)
        self.assertIn('Accuracy: 66.7%', result)
        self.assertEqual(generate_reply.call_count, 3)
        first_message = generate_reply.call_args_list[0].args[0]
        self.assertIn('Respond with only True or False.', first_message)
        second_message = generate_reply.call_args_list[1].args[0]
        self.assertIn('A. First', second_message)
        self.assertIn('Respond with only the option label.', second_message)

    def test_endpoint_errors_are_incorrect_and_evaluation_continues(self):
        question_file = self.write_questions([
            {'id': 'tf-1', 'type': 'true_false', 'question': 'Statement?', 'answer': True},
            {'id': 'tf-2', 'type': 'true_false', 'question': 'Another statement?', 'answer': False},
        ])
        output = tempfile.SpooledTemporaryFile(mode='w+', encoding='utf-8')
        self.addCleanup(output.close)
        with patch('chat.views.generate_reply', side_effect=[
            RuntimeError('model unavailable'),
            {'reply': 'false', 'sources': []},
        ]):
            call_command('evaluate_chat', file=question_file, stdout=output)

        output.seek(0)
        result = output.read()
        self.assertIn('FAIL tf-1: request error', result)
        self.assertIn('PASS tf-2', result)
        self.assertIn('Score: 1/2', result)

    def test_non_success_endpoint_status_is_incorrect(self):
        question_file = self.write_questions([
            {'id': 'tf-1', 'type': 'true_false', 'question': 'Statement?', 'answer': True},
        ])
        output = tempfile.SpooledTemporaryFile(mode='w+', encoding='utf-8')
        self.addCleanup(output.close)
        with patch(
            'chat.management.commands.evaluate_chat.Client.post',
            return_value=HttpResponse('Service unavailable', status=503),
        ):
            call_command('evaluate_chat', file=question_file, stdout=output)

        output.seek(0)
        result = output.read()
        self.assertIn('FAIL tf-1: endpoint returned HTTP 503', result)
        self.assertIn('Score: 0/1', result)

    @override_settings(ALLOWED_HOSTS=['localhost'])
    def test_uses_allowed_localhost_host_for_endpoint_requests(self):
        question_file = self.write_questions([
            {'id': 'tf-1', 'type': 'true_false', 'question': 'Statement?', 'answer': True},
        ])
        output = tempfile.SpooledTemporaryFile(mode='w+', encoding='utf-8')
        self.addCleanup(output.close)
        with patch('chat.views.generate_reply', return_value={'reply': 'true', 'sources': []}):
            call_command('evaluate_chat', file=question_file, stdout=output)

        output.seek(0)
        result = output.read()
        self.assertIn('PASS tf-1', result)
        self.assertIn('Score: 1/1', result)
