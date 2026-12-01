from django.conf import settings
from django.template.loader import get_template
from django.test import SimpleTestCase


class FrontendTemplateTests(SimpleTestCase):
    def test_index_template_is_available(self):
        template = get_template("index.html")

        expected_path = settings.TEMPLATES[0]["DIRS"][0] / "index.html"
        self.assertEqual(template.origin.name, str(expected_path))
