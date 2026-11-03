import json

from django.test import TestCase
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
