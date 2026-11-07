"""Межпроцессная блокировка, аварийный выход и завершение без Telegram."""
import asyncio
from contextlib import redirect_stdout
import io
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from services.bot_runtime import BotAlreadyRunning, run_bot, single_bot_instance


class BotRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(__file__).resolve().parents[1]

    def test_another_process_with_same_bot_id_is_rejected_before_main(self):
        script = (
            "import sys\n"
            "from services.bot_runtime import run_bot\n"
            "async def main():\n"
            "    print('MAIN_MUST_NOT_RUN')\n"
            "raise SystemExit(run_bot(main, '123:rotated-secret', lock_directory=sys.argv[1]))\n"
        )
        with single_bot_instance("123:original-secret", self.folder.name):
            result = subprocess.run([sys.executable, "-c", script, self.folder.name], cwd=self.root,
                                    capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 1)
        self.assertNotIn(b"MAIN_MUST_NOT_RUN", result.stdout)
        self.assertNotIn(b"Traceback", result.stderr)
        self.assertTrue(result.stdout)
        self.assertFalse(any(b"secret" in path.read_bytes() for path in Path(self.folder.name).iterdir()))

    def test_lock_is_released_after_normal_exit_and_other_bots_can_run(self):
        with single_bot_instance("123:secret", self.folder.name):
            with single_bot_instance("456:another", self.folder.name):
                with self.assertRaises(BotAlreadyRunning):
                    with single_bot_instance("123:secret", self.folder.name):
                        self.fail("Second owner acquired the lock")
        with single_bot_instance("123:secret", self.folder.name):
            pass

    def test_operating_system_releases_lock_after_terminated_process(self):
        script = (
            "import sys,time\n"
            "from services.bot_runtime import single_bot_instance\n"
            "with single_bot_instance('123:secret',sys.argv[1]):\n"
            "    print('READY',flush=True)\n"
            "    time.sleep(60)\n"
        )
        process = subprocess.Popen([sys.executable, "-u", "-c", script, self.folder.name], cwd=self.root,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            self.assertEqual(process.stdout.readline().strip(), b"READY")
            with self.assertRaises(BotAlreadyRunning):
                with single_bot_instance("123:secret", self.folder.name):
                    self.fail("Live process lock was ignored")
        finally:
            process.terminate()
            process.communicate(timeout=10)
        with single_bot_instance("123:secret", self.folder.name):
            pass

    def test_keyboard_interrupt_closes_async_resources_and_releases_lock(self):
        closed = []

        async def main():
            try:
                await asyncio.sleep(0)
                raise KeyboardInterrupt
            finally:
                closed.append(True)

        output = io.StringIO()
        with redirect_stdout(output):
            result = run_bot(main, "123:secret", lock_directory=self.folder.name)
        self.assertEqual(result, 0)
        self.assertEqual(closed, [True])
        self.assertIn("Бот остановлен по Ctrl+C.", output.getvalue())
        self.assertNotIn("Traceback", output.getvalue())
        with single_bot_instance("123:secret", self.folder.name):
            pass

    def test_unexpected_errors_are_not_hidden_and_also_release_lock(self):
        async def main():
            raise ValueError("unexpected")

        with redirect_stdout(io.StringIO()), self.assertRaisesRegex(ValueError, "unexpected"):
            run_bot(main, "123:secret", lock_directory=self.folder.name)
        with single_bot_instance("123:secret", self.folder.name):
            pass
