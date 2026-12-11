import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from textwrap import dedent


class StartupConfigTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.cwd = Path(scratch.name)
        self.project = self.cwd / "cabinet"
        source = Path(__file__).resolve().parents[1] / "app"
        shutil.copytree(source, self.project / "app")
        self.env_file = self.project / ".env"
        self.env_file.write_text(
            "APP_PORT=8765\nAPP_BIND=127.0.0.2\nAPP_PASSWORD='test-${APP_PORT}-secret'\nAPP_TIMEZONE=UTC\n",
            encoding="utf-8-sig",
        )
        (self.cwd / ".env").write_text("APP_TIMEZONE=wrong-directory\n", encoding="utf-8")

    def probe(self, script, **overrides):
        env = os.environ.copy()
        for name in ("APP_PORT", "APP_BIND", "APP_PASSWORD", "APP_TIMEZONE", "PYTHON_DOTENV_DISABLED"):
            env.pop(name, None)
        env.update(PYTHONPATH=str(self.project), DATA_DIR=str(self.cwd / "data"))
        env.update(overrides)
        subprocess.run([sys.executable, "-B", "-c", dedent(script), str(self.project / "app/main.py")],
                       cwd=self.cwd, env=env, check=True, timeout=30)

    def test_worker_loads_project_file_before_database_settings(self):
        self.probe("""
            import os
            from app import worker
            from app.db import ZONE
            assert ZONE == "UTC"
            assert os.environ["APP_PASSWORD"] == "test-${APP_PORT}-secret"
            assert os.environ["APP_PORT"] == "8765"
        """)

    def test_process_environment_wins_and_file_is_optional(self):
        check = """
            from app.db import ZONE
            assert ZONE == "Asia/Shanghai"
        """
        self.probe(check, APP_TIMEZONE="Asia/Shanghai")
        self.env_file.unlink()
        self.probe(check, APP_TIMEZONE="Asia/Shanghai")

    def test_direct_web_script_uses_configured_listener(self):
        self.probe("""
            import asyncio
            import runpy
            import sys
            from unittest.mock import patch
            with patch("uvicorn.run") as serve:
                page = runpy.run_path(sys.argv[1], run_name="__main__")
            from app import main, worker
            async def enter(app):
                async with app.router.lifespan_context(app):
                    pass
            with patch.object(worker, "Thread") as thread:
                asyncio.run(enter(page["app"]))
                thread.return_value.start.assert_called_once_with()
                thread.return_value.join.assert_called_once_with()
                thread.reset_mock()
                asyncio.run(enter(main.app))
                thread.assert_not_called()
            assert page["PASSWORD"] == "test-${APP_PORT}-secret"
            serve.assert_called_once_with(page["app"], host="127.0.0.2", port=8765)
        """, PYTHONPATH="")
