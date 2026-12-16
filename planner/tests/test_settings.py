from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import stat
import tempfile
import threading
from unittest.mock import patch

from django.test import SimpleTestCase

from config import settings as project_settings


class SecretKeyTests(SimpleTestCase):
    def setUp(self):
        self._old_umask = os.umask(0o022)
        self.addCleanup(os.umask, self._old_umask)
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base_dir = Path(self._tmp.name)

    def _call_secret_key(self, env=None):
        env_patch = {} if env is None else env
        with (
            patch.object(project_settings, "BASE_DIR", self.base_dir),
            patch.dict(os.environ, env_patch, clear=True),
        ):
            return project_settings.secret_key()

    def test_creates_cache_dir_and_key_with_restrictive_permissions(self):
        key = self._call_secret_key()

        cache_dir = self.base_dir / "data" / ".cache"
        key_path = cache_dir / "secret_key"

        self.assertTrue(key)
        self.assertEqual(stat.S_IMODE(cache_dir.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(key_path.stat().st_mode), 0o600)
        self.assertEqual(key_path.read_text(encoding="utf-8"), key)
        self.assertEqual(self._call_secret_key(), key)

    def test_tightens_existing_loose_permissions_and_reuses_key(self):
        cache_dir = self.base_dir / "data" / ".cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(cache_dir, 0o755)
        key_path = cache_dir / "secret_key"
        key_path.write_text("existing-signing-key", encoding="utf-8")
        os.chmod(key_path, 0o644)

        key = self._call_secret_key()

        self.assertEqual(key, "existing-signing-key")
        self.assertEqual(stat.S_IMODE(cache_dir.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(key_path.stat().st_mode), 0o600)

    def test_regenerates_empty_existing_key_file(self):
        cache_dir = self.base_dir / "data" / ".cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(cache_dir, 0o755)
        key_path = cache_dir / "secret_key"
        key_path.write_text("", encoding="utf-8")
        os.chmod(key_path, 0o644)

        key = self._call_secret_key()

        self.assertTrue(key)
        self.assertEqual(key_path.read_text(encoding="utf-8"), key)
        self.assertEqual(stat.S_IMODE(cache_dir.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(key_path.stat().st_mode), 0o600)

    def test_concurrent_calls_share_single_key(self):
        workers = 12
        barrier = threading.Barrier(workers)

        def worker():
            barrier.wait()
            return project_settings.secret_key()

        with (
            patch.object(project_settings, "BASE_DIR", self.base_dir),
            patch.dict(os.environ, {}, clear=True),
            ThreadPoolExecutor(max_workers=workers) as executor,
        ):
            futures = [executor.submit(worker) for _ in range(workers)]
            keys = [future.result() for future in futures]

        cache_dir = self.base_dir / "data" / ".cache"
        key_path = cache_dir / "secret_key"

        self.assertEqual(len(set(keys)), 1)
        self.assertTrue(keys[0])
        self.assertEqual(key_path.read_text(encoding="utf-8"), keys[0])
        self.assertEqual(stat.S_IMODE(cache_dir.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(key_path.stat().st_mode), 0o600)
        self.assertEqual(list(cache_dir.iterdir()), [key_path])

    def test_env_var_takes_precedence(self):
        key = self._call_secret_key({"DJANGO_SECRET_KEY": "env-provided-key"})

        self.assertEqual(key, "env-provided-key")
        self.assertFalse((self.base_dir / "data" / ".cache" / "secret_key").exists())

    def test_unwritable_directory_falls_back_to_ephemeral_key(self):
        with (
            patch.object(project_settings, "BASE_DIR", self.base_dir),
            patch.dict(os.environ, {}, clear=True),
            patch.object(Path, "mkdir", side_effect=PermissionError("read-only")),
        ):
            key = project_settings.secret_key()

        self.assertTrue(key)
