import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from evdschat import cli, config, paths


class PathsTests(unittest.TestCase):
    def test_explicit_home_wins(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"EVDSCHAT_HOME": directory}):
            self.assertEqual(paths.home(), Path(directory).resolve())
            self.assertEqual(paths.data_dir(), Path(directory).resolve() / "data")

    def test_checkout_with_env_file_uses_cwd_otherwise_user_home(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"EVDSCHAT_HOME": ""}):
            with patch("evdschat.paths.Path.cwd", return_value=Path(directory)):
                self.assertEqual(paths.home(), Path.home() / ".evdschat")
                (Path(directory) / ".env").write_text("", encoding="utf-8")
                self.assertEqual(paths.home(), Path(directory))


class SetupTests(unittest.TestCase):
    def test_setup_stores_keys_owner_only_and_never_prints_them(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ, {"EVDSCHAT_HOME": directory, "EVDS_API_KEY": "", "OPENAI_API_KEY": ""},
        ), patch("builtins.print") as printed:
            answers = iter(["evds-secret", "openai-secret"])
            code = config.run_setup(prompt=lambda _: next(answers), ask=lambda _: "n")
            env = Path(directory) / ".env"
            text = env.read_text(encoding="utf-8")
            mode = env.stat().st_mode & 0o777
        self.assertEqual(code, 0)
        self.assertIn("EVDS_API_KEY=evds-secret", text)
        self.assertIn("OPENAI_API_KEY=openai-secret", text)
        if os.name == "posix":
            self.assertEqual(mode, 0o600)
        output = " ".join(str(arg) for call in printed.call_args_list for arg in call.args)
        self.assertNotIn("secret", output)

    def test_status_reports_presence_only(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ, {"EVDSCHAT_HOME": directory, "EVDS_API_KEY": "x", "OPENAI_API_KEY": ""},
        ):
            current = config.status()
        self.assertTrue(current.evds_key)
        self.assertFalse(current.openai_key)
        self.assertFalse(current.ai_key)
        self.assertFalse(current.tcmb_connected)
        self.assertFalse(current.ready)

    def test_save_settings_supports_multi_provider_and_rejects_newlines(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ,
            {"EVDSCHAT_HOME": directory, "AI_PROVIDER": "openai", "GEMINI_API_KEY": "", "GEMINI_MODEL": "", "EVDS_API_KEY": ""},
        ):
            env = config.save_settings(
                evds_api_key="evds-1",
                ai_provider="gemini",
                ai_keys={"gemini": "gem-secret"},
                ai_models={"gemini": "gemini-4-hydrogen"},
            )
            text = env.read_text(encoding="utf-8")
            current = config.status()
            self.assertEqual(current.ai_provider, "gemini")
            self.assertTrue(current.ai_key)
            self.assertEqual(current.ai_model, "gemini-4-hydrogen")
            self.assertTrue(current.has_provider_key("gemini"))
            self.assertFalse(current.ready)
            with self.assertRaises(ValueError):
                config.save_settings(evds_api_key="bad\nINJECTED=1")
        self.assertIn("AI_PROVIDER=gemini", text)
        self.assertIn("GEMINI_API_KEY=gem-secret", text)
        self.assertIn("GEMINI_MODEL=gemini-4-hydrogen", text)


class CliTests(unittest.TestCase):
    def test_bare_options_keep_running_the_csv_update(self):
        with patch("evdschat.cli.paths.load_env"), patch("evdschat.cli._update", return_value=0) as run:
            self.assertEqual(cli.main(["--start", "2020-01-01"]), 0)
        self.assertEqual(str(run.call_args.args[0].start), "2020-01-01")

    def test_app_launches_packaged_script_with_pinned_home(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"EVDSCHAT_HOME": directory}), \
                patch("evdschat.cli.paths.load_env"), patch("subprocess.call", return_value=0) as call:
            self.assertEqual(cli.main(["app", "--port", "8600"]), 0)
        command, env = call.call_args.args[0], call.call_args.kwargs["env"]
        self.assertTrue(Path(command[4]).is_file())
        self.assertTrue((Path(command[4]).parent / ".streamlit" / "config.toml").is_file())
        self.assertIn("--server.port=8600", command)
        self.assertIn("--server.address=127.0.0.1", command)
        self.assertEqual(env["EVDSCHAT_HOME"], str(Path(directory).resolve()))

    def test_prune_runs_cli_passes_flags_and_prints_summary(self):
        from evdschat.saved import PruneSummary
        with patch("evdschat.cli.paths.load_env"), patch(
            "evdschat.saved.prune_runs", return_value=PruneSummary(kept=4, removed=2, skipped=0, freed_bytes=4096),
        ) as prune, patch("builtins.print") as printed:
            self.assertEqual(cli.main(["prune-runs", "--keep", "2", "--dry-run"]), 0)
        prune.assert_called_once_with(keep=2, dry_run=True)
        self.assertIn("Would remove 2 old run(s)", printed.call_args.args[0])

    def test_version_flag_prints_package_version(self):
        import io
        from contextlib import redirect_stdout
        import evdschat

        buffer = io.StringIO()
        with redirect_stdout(buffer), self.assertRaises(SystemExit) as ctx:
            cli.main(["--version"])
        self.assertEqual(ctx.exception.code, 0)
        self.assertIn(evdschat.__version__, buffer.getvalue())


if __name__ == "__main__":
    unittest.main()
