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
