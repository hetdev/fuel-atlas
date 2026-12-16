import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.test import SimpleTestCase

from config import settings as project_settings


class SecretKeyTests(SimpleTestCase):
    def test_random_key_survives_a_restart(self):
        with TemporaryDirectory() as temp, patch.dict(os.environ, {}, clear=True):
            root = Path(temp)
            with patch.object(project_settings, "BASE_DIR", root):
                first = project_settings.secret_key()
                again = project_settings.secret_key()
            self.assertEqual(first, again)
            self.assertEqual((root / "data/.cache/secret_key").read_text(), first)
            # A file where the folder belongs, as on an unwritable checkout.
            with patch.object(
                project_settings, "BASE_DIR", root / "data/.cache/secret_key"
            ):
                random = [project_settings.secret_key() for _ in range(2)]
            self.assertNotEqual(*random)

    def test_environment_sets_the_key(self):
        with patch.dict(os.environ, {"DJANGO_SECRET_KEY": "from-the-environment"}):
            self.assertEqual(project_settings.secret_key(), "from-the-environment")


class NumProxiesTests(SimpleTestCase):
    def test_defaults_to_zero_when_unset_or_empty(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(project_settings.num_proxies(), 0)
        with patch.dict(os.environ, {"DJANGO_NUM_PROXIES": ""}):
            self.assertEqual(project_settings.num_proxies(), 0)
        self.assertEqual(project_settings.REST_FRAMEWORK["NUM_PROXIES"], 0)

    def test_parses_non_negative_integers(self):
        for raw, expected in (("0", 0), ("1", 1), ("2", 2)):
            with self.subTest(raw=raw):
                with patch.dict(os.environ, {"DJANGO_NUM_PROXIES": raw}):
                    self.assertEqual(project_settings.num_proxies(), expected)

    def test_rejects_negative_and_non_integer_values(self):
        for raw in ("-1", "abc", "1.5", " "):
            with self.subTest(raw=raw):
                with patch.dict(os.environ, {"DJANGO_NUM_PROXIES": raw}):
                    with self.assertRaises(ValueError):
                        project_settings.num_proxies()
