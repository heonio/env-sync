from __future__ import annotations

import contextlib
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import env_sync
from env_sync import EnvSyncError
from env_sync import core as env_sync_core


REPO_ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
BIN_ENV_SYNC = os.path.join(REPO_ROOT, "bin", "env-sync")


class TestEnvSync(unittest.TestCase):
    def _run_main(self, argv: list[str]) -> tuple[int, str, str]:
        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = env_sync.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_creates_target_from_example_when_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ex = os.path.join(tmp, ".env.example")
            tg = os.path.join(tmp, ".env")
            content = (
                "# Header\n"
                "DEFAULT_CHANNEL=\n"
                "# DISCORD_BOT_TOKEN=\n"
                "TIMEZONE=Asia/Seoul\n"
            )
            with open(ex, "w", encoding="utf-8", newline="") as fh:
                fh.write(content)

            res = env_sync.sync_env_files(ex, tg)
            self.assertTrue(res.ok)
            self.assertEqual(res.status, "created")
            self.assertFalse(res.target_existed)
            self.assertTrue(res.changed)
            self.assertTrue(res.in_sync)
            self.assertIsNone(res.backup_path)
            self.assertFalse(os.path.exists(tg + ".bak"))
            self.assertEqual(res.added, ["DEFAULT_CHANNEL", "TIMEZONE"])
            self.assertEqual(res.commented_added, ["DISCORD_BOT_TOKEN"])

            with open(tg, "r", encoding="utf-8", newline="") as fh:
                self.assertEqual(fh.read(), content)
            if os.name == "posix":
                self.assertEqual(stat.S_IMODE(os.stat(tg).st_mode), 0o600)

    def test_template_mode_comprehensive_merge_and_idempotency(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ex = os.path.join(tmp, ".env.example")
            tg = os.path.join(tmp, ".env")

            example_text = (
                "# --- Routing ---\n"
                "# 주의: a=b 일 때 참고용 주석\n"
                "# e.g. foo=bar sample prose\n"
                "DEFAULT_CHANNEL=\n"
                "FALLBACK_CHANNELS=\n"
                "NEW_REQUIRED=hello\n"
                "\n"
                "# --- Channels ---\n"
                "GCHAT_WEBHOOK_URL=\n"
                "WEBHOOK_WITH_HASH=https://example.com/#default\n"
                'CUSTOM_WEBHOOK_HEADERS={"Authorization":"Bearer ..."}   # old comment\n'
                "# DISCORD_BOT_TOKEN=\n"
                "# DISCORD_ASK_MODE=auto   # new template description\n"
                "# EMPTY_OPT=   # updated optional help\n"
                '# MULTILINE_CERT="default"\n'
                "EMPTY_USER_KEY=should_keep_empty\n"
                "EXPORTED_KEY=default_val\n"
                "DB_HOST=localhost\n"
                "# custom_lower=template_default\n"
                "# NEW_OPTIONAL=yes\n"
            )

            target_text = (
                "DEFAULT_CHANNEL=discord   # my comment\n"
                "# FALLBACK_CHANNELS=telegram\n"
                "GCHAT_WEBHOOK_URL=https://chat.googleapis.com/v1/spaces/S/messages?key=k1&token=SECRET_GCHAT\n"
                "WEBHOOK_WITH_HASH=https://hooks.my.org/#SECRET_FRAG\n"
                'CUSTOM_WEBHOOK_HEADERS={"Authorization":"Bearer SECRET_HDR"}\n'
                "# DISCORD_BOT_TOKEN=SECRET_COMMENTED_TOKEN\n"
                "DISCORD_ASK_MODE=websocket\n"
                "# EMPTY_OPT=\n"
                'MULTILINE_CERT="line1-SECRET_CERT\n'
                'line2-END"\n'
                "EMPTY_USER_KEY=\n"
                "export EXPORTED_KEY=user_exported_SECRET\n"
                "# DB_HOST=old-db-host\n"
                "DB_HOST=first-dup-ignored\n"
                "DB_HOST=prod-db-SECRET\n"
                "custom_lower=user_lower_SECRET\n"
                "DISCORD_WEBHOOK_URL__OPS=https://discord.com/api/webhooks/1/SECRET_OPS\n"
                "CUSTOM_KEY=SECRET_CUSTOM_VAL\n"
                "# OLD_EXTRA_KEY=SECRET_OLD_EXTRA\n"
            )

            with open(ex, "w", encoding="utf-8") as fh:
                fh.write(example_text)
            with open(tg, "w", encoding="utf-8") as fh:
                fh.write(target_text)
            os.chmod(tg, 0o600)

            res = env_sync.sync_env_files(ex, tg, mode="template")
            self.assertTrue(res.ok)
            self.assertEqual(res.status, "synced")
            self.assertTrue(res.changed)
            self.assertEqual(res.backup_path, tg + ".bak")
            self.assertTrue(any("duplicate active key 'DB_HOST'" in w for w in res.warnings))
            self.assertFalse(
                any("first-dup-ignored" in w or "prod-db-SECRET" in w for w in res.warnings)
            )

            self.assertEqual(res.added, ["NEW_REQUIRED"])
            self.assertEqual(res.commented_added, ["NEW_OPTIONAL"])
            self.assertEqual(
                res.uncommented_kept,
                ["DISCORD_ASK_MODE", "MULTILINE_CERT", "custom_lower"],
            )
            self.assertIn("FALLBACK_CHANNELS", res.kept_commented)
            self.assertIn("DISCORD_BOT_TOKEN", res.kept_commented)
            self.assertIn("EMPTY_OPT", res.commented_kept)
            self.assertEqual(res.preserved_extra, ["DISCORD_WEBHOOK_URL__OPS", "CUSTOM_KEY"])
            self.assertEqual(res.preserved_extra_commented, ["OLD_EXTRA_KEY"])

            with open(tg, "r", encoding="utf-8") as fh:
                synced = fh.read()

            self.assertIn("# 주의: a=b 일 때 참고용 주석", synced)
            self.assertIn("# e.g. foo=bar sample prose", synced)
            self.assertIn("DEFAULT_CHANNEL=discord   # my comment\n", synced)
            self.assertIn("NEW_REQUIRED=hello\n", synced)
            self.assertIn("token=SECRET_GCHAT\n", synced)
            self.assertIn("WEBHOOK_WITH_HASH=https://hooks.my.org/#SECRET_FRAG\n", synced)
            self.assertIn('CUSTOM_WEBHOOK_HEADERS={"Authorization":"Bearer SECRET_HDR"}\n', synced)
            self.assertIn('MULTILINE_CERT="line1-SECRET_CERT\nline2-END"\n', synced)
            self.assertIn("EMPTY_USER_KEY=\n", synced)
            self.assertIn("export EXPORTED_KEY=user_exported_SECRET\n", synced)
            self.assertIn("# FALLBACK_CHANNELS=telegram\n", synced)
            self.assertIn("# DISCORD_BOT_TOKEN=SECRET_COMMENTED_TOKEN\n", synced)
            self.assertIn("# DB_HOST=old-db-host\nDB_HOST=prod-db-SECRET\n", synced)
            self.assertNotIn("first-dup-ignored", synced)
            self.assertIn("# EMPTY_OPT=   # updated optional help\n", synced)
            self.assertIn("DISCORD_ASK_MODE=websocket\n", synced)
            self.assertIn("custom_lower=user_lower_SECRET\n", synced)
            self.assertIn("# NEW_OPTIONAL=yes\n", synced)
            self.assertIn(env_sync.PRESERVED_SECTION_HEADER, synced)
            self.assertIn(
                "DISCORD_WEBHOOK_URL__OPS=https://discord.com/api/webhooks/1/SECRET_OPS\n",
                synced,
            )
            self.assertIn("CUSTOM_KEY=SECRET_CUSTOM_VAL\n", synced)
            self.assertIn("# OLD_EXTRA_KEY=SECRET_OLD_EXTRA\n", synced)

            with open(tg + ".bak", "r", encoding="utf-8") as fh:
                self.assertEqual(fh.read(), target_text)
            if os.name == "posix":
                self.assertEqual(stat.S_IMODE(os.stat(tg + ".bak").st_mode), 0o600)

            os.unlink(tg + ".bak")
            res2 = env_sync.sync_env_files(ex, tg, mode="template")
            self.assertTrue(res2.ok)
            self.assertEqual(res2.status, "up_to_date")
            self.assertFalse(res2.changed)
            self.assertTrue(res2.in_sync)
            self.assertIsNone(res2.backup_path)
            self.assertFalse(os.path.exists(tg + ".bak"))
            self.assertEqual(synced.count(env_sync.PRESERVED_SECTION_HEADER), 1)
            with open(tg, "r", encoding="utf-8") as fh:
                self.assertEqual(fh.read(), synced)

    def test_append_mode_and_active_only_and_idempotency(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ex = os.path.join(tmp, ".env.example")
            tg = os.path.join(tmp, ".env")

            with open(ex, "w", encoding="utf-8") as fh:
                fh.write("KEEP=default\nADD_ACTIVE=123\n# ADD_OPTIONAL=opt\n")
            orig = "# my personal header\nKEEP=mine-SECRET\nEXTRA=extra-SECRET\n"
            with open(tg, "w", encoding="utf-8") as fh:
                fh.write(orig)

            res_ao = env_sync.sync_env_files(
                ex, tg, mode="append", active_only=True, backup=False
            )
            self.assertEqual(res_ao.status, "synced")
            self.assertEqual(res_ao.added, ["ADD_ACTIVE"])
            self.assertEqual(res_ao.commented_added, [])
            with open(tg, "r", encoding="utf-8") as fh:
                body1 = fh.read()
            self.assertTrue(body1.startswith(orig))
            self.assertIn(env_sync.APPEND_SECTION_HEADER, body1)
            self.assertIn("ADD_ACTIVE=123\n", body1)
            self.assertNotIn("ADD_OPTIONAL", body1)

            res_ao2 = env_sync.sync_env_files(
                ex, tg, mode="append", active_only=True, backup=False
            )
            self.assertEqual(res_ao2.status, "up_to_date")
            self.assertFalse(res_ao2.changed)

            res_full = env_sync.sync_env_files(
                ex, tg, mode="append", active_only=False, backup=False
            )
            self.assertEqual(res_full.status, "synced")
            self.assertEqual(res_full.commented_added, ["ADD_OPTIONAL"])
            with open(tg, "r", encoding="utf-8") as fh:
                body2 = fh.read()
            self.assertIn("# ADD_OPTIONAL=opt\n", body2)

            res_full2 = env_sync.sync_env_files(
                ex, tg, mode="append", active_only=False, backup=False
            )
            self.assertEqual(res_full2.status, "up_to_date")
            self.assertFalse(res_full2.changed)

    def test_backup_options_and_permissions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ex = os.path.join(tmp, ".env.example")
            tg = os.path.join(tmp, ".env")
            custom_bak = os.path.join(tmp, "backups", "env.backup")

            with open(ex, "w", encoding="utf-8", newline="") as fh:
                fh.write("A=1\nB=2\n")
            with open(tg, "w", encoding="utf-8", newline="") as fh:
                fh.write("A=user\n")
            if os.name == "posix":
                os.chmod(tg, 0o644)

            res_nobak = env_sync.sync_env_files(ex, tg, backup=False)
            self.assertEqual(res_nobak.status, "synced")
            self.assertIsNone(res_nobak.backup_path)
            self.assertFalse(os.path.exists(tg + ".bak"))
            if os.name == "posix":
                self.assertTrue(any("chmod 600" in w for w in res_nobak.warnings))
                self.assertEqual(stat.S_IMODE(os.stat(tg).st_mode), 0o644)

            with open(ex, "w", encoding="utf-8", newline="") as fh:
                fh.write("A=1\nB=2\nC=3\n")
            res_bak = env_sync.sync_env_files(
                ex, tg, backup=True, backup_path_override=custom_bak
            )
            self.assertEqual(res_bak.backup_path, custom_bak)
            self.assertTrue(os.path.isfile(custom_bak))
            with open(custom_bak, "r", encoding="utf-8", newline="") as fh:
                self.assertEqual(fh.read(), "A=user\nB=2\n")

    def test_symlink_target_preserved(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ex = os.path.join(tmp, ".env.example")
            real_tg = os.path.join(tmp, "real.env")
            link_tg = os.path.join(tmp, ".env")

            with open(ex, "w", encoding="utf-8", newline="") as fh:
                fh.write("A=1\nB=2\n")
            with open(real_tg, "w", encoding="utf-8", newline="") as fh:
                fh.write("A=user\n")
            try:
                os.symlink(real_tg, link_tg)
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"symlink creation not permitted on this platform: {exc}")

            res = env_sync.sync_env_files(ex, link_tg, backup=False)
            self.assertEqual(res.status, "synced")
            self.assertTrue(os.path.islink(link_tg))
            with open(real_tg, "r", encoding="utf-8", newline="") as fh:
                self.assertEqual(fh.read(), "A=user\nB=2\n")

    def test_dry_run_check_and_error_handling(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ex = os.path.join(tmp, ".env.example")
            tg = os.path.join(tmp, ".env")
            sample = os.path.join(tmp, ".env.sample")

            with open(sample, "w", encoding="utf-8") as fh:
                fh.write("A=1\n")
            with self.assertRaises(EnvSyncError) as ctx:
                env_sync.sync_env_files(ex, tg)
            self.assertIn(".env.sample", str(ctx.exception))

            os.rename(sample, ex)
            with open(ex, "w", encoding="utf-8") as fh:
                fh.write("A=1\nB=2\n")
            with open(tg, "w", encoding="utf-8") as fh:
                fh.write("A=keep\n")

            dry = env_sync.sync_env_files(ex, tg, dry_run=True)
            self.assertTrue(dry.ok)
            self.assertEqual(dry.status, "dry_run")
            self.assertTrue(dry.changed)
            self.assertFalse(dry.in_sync)
            with open(tg, "r", encoding="utf-8") as fh:
                self.assertEqual(fh.read(), "A=keep\n")
            self.assertFalse(os.path.exists(tg + ".bak"))

            chk1 = env_sync.sync_env_files(ex, tg, check=True)
            self.assertFalse(chk1.ok)
            self.assertEqual(chk1.status, "needs_sync")
            self.assertFalse(chk1.in_sync)

            env_sync.sync_env_files(ex, tg)
            chk2 = env_sync.sync_env_files(ex, tg, check=True)
            self.assertTrue(chk2.ok)
            self.assertEqual(chk2.status, "up_to_date")
            self.assertTrue(chk2.in_sync)

            with self.assertRaises(EnvSyncError):
                env_sync.sync_env_files(ex, ex)
            with self.assertRaises(EnvSyncError):
                env_sync.sync_env_files(ex, tmp)
            with self.assertRaises(EnvSyncError):
                env_sync.resolve_sync_paths(directory=ex)

    def test_zero_secret_leakage_and_cli_invocations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ex = os.path.join(tmp, ".env.example")
            tg = os.path.join(tmp, ".env")
            secret1 = "SUPER_SECRET_TOKEN_XYZ_987654"
            secret2 = "ANOTHER_PRIVATE_WEBHOOK_URL_654321"
            secret3 = "CUSTOM_EXTRA_SECRET_VALUE_111222"

            with open(ex, "w", encoding="utf-8") as fh:
                fh.write("EXISTING_KEY=\n# OPT_KEY=\nADDED_KEY=default\n")
            with open(tg, "w", encoding="utf-8") as fh:
                fh.write(
                    f"EXISTING_KEY={secret1}\n"
                    f"OPT_KEY={secret2}\n"
                    f"EXTRA_KEY={secret3}\n"
                )
            os.chmod(tg, 0o600)

            # 1) main() --dry-run --verbose --json
            code, out, err = self._run_main([tmp, "--dry-run", "--verbose", "--json"])
            self.assertEqual(code, 0, msg=err)
            payload = json.loads(out)
            self.assertEqual(payload["status"], "dry_run")
            self.assertEqual(payload["keys"]["added"], ["ADDED_KEY"])
            self.assertEqual(payload["keys"]["preserved_extra"], ["EXTRA_KEY"])
            for s in (secret1, secret2, secret3):
                self.assertNotIn(s, out)
                self.assertNotIn(s, err)

            # 2) main() --check --verbose -> exit 1, zero secrets
            code_chk, out_chk, err_chk = self._run_main([tmp, "--check", "--verbose"])
            self.assertEqual(code_chk, 1)
            self.assertIn("needs_sync", out_chk)
            for s in (secret1, secret2, secret3):
                self.assertNotIn(s, out_chk)
                self.assertNotIn(s, err_chk)

            # 3) bin/env-sync via subprocess in project cwd
            proc = subprocess.run(
                [sys.executable, BIN_ENV_SYNC, "--verbose"],
                cwd=tmp,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            self.assertIn("synced", proc.stdout)
            for s in (secret1, secret2, secret3):
                self.assertNotIn(s, proc.stdout)
                self.assertNotIn(s, proc.stderr)

            # 4) python3 -m env_sync --check --json
            env_with_repo = dict(os.environ)
            env_with_repo["PYTHONPATH"] = (
                REPO_ROOT
                if not env_with_repo.get("PYTHONPATH")
                else f"{REPO_ROOT}{os.pathsep}{env_with_repo['PYTHONPATH']}"
            )
            proc_mod = subprocess.run(
                [sys.executable, "-m", "env_sync", "--check", "--json"],
                cwd=tmp,
                env=env_with_repo,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc_mod.returncode, 0, msg=proc_mod.stderr)
            self.assertEqual(json.loads(proc_mod.stdout)["status"], "up_to_date")

    def test_crlf_line_endings_same_path_and_windows_replace_retry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ex = os.path.join(tmp, ".env.example")
            tg = os.path.join(tmp, ".env")

            with open(ex, "w", encoding="utf-8", newline="") as fh:
                fh.write("KEEP=1\r\nADD_KEY=hello\r\n")
            with open(tg, "w", encoding="utf-8", newline="") as fh:
                fh.write("KEEP=custom\r\nEXTRA=extra\r\n")

            res_t = env_sync.sync_env_files(ex, tg, mode="template", backup=False)
            self.assertEqual(res_t.status, "synced")
            with open(tg, "r", encoding="utf-8", newline="") as fh:
                content_t = fh.read()
            self.assertEqual(
                content_t,
                "KEEP=custom\r\n"
                "ADD_KEY=hello\r\n"
                "\r\n"
                f"{env_sync.PRESERVED_SECTION_HEADER}\r\n"
                "EXTRA=extra\r\n",
            )
            res_t2 = env_sync.sync_env_files(ex, tg, mode="template", backup=False)
            self.assertEqual(res_t2.status, "up_to_date")
            self.assertFalse(res_t2.changed)

            # Append mode also preserves CRLF and is idempotent
            with open(ex, "w", encoding="utf-8", newline="") as fh:
                fh.write("KEEP=1\r\nADD_KEY=hello\r\nAPPEND_NEW=win\r\n")
            res_a = env_sync.sync_env_files(ex, tg, mode="append", backup=False)
            self.assertEqual(res_a.status, "synced")
            with open(tg, "r", encoding="utf-8", newline="") as fh:
                content_a = fh.read()
            self.assertIn(f"{env_sync.APPEND_SECTION_HEADER}\r\nAPPEND_NEW=win\r\n", content_a)
            res_a2 = env_sync.sync_env_files(ex, tg, mode="append", backup=False)
            self.assertEqual(res_a2.status, "up_to_date")

            # _is_same_path detects identical file & simulated case-insensitive matches
            self.assertTrue(env_sync_core._is_same_path(ex, ex))
            with patch("os.path.exists", return_value=False), patch(
                "os.path.realpath", side_effect=lambda p: p
            ), patch("os.path.normcase", side_effect=lambda p: p.lower()):
                self.assertTrue(
                    env_sync_core._is_same_path("C:\\Repo\\.ENV", "c:\\repo\\.env")
                )

            # Simulated Windows os.replace PermissionError retry succeeds cleanly
            real_replace = os.replace
            calls = {"n": 0}

            def flaky_replace(src: str, dst: str) -> None:
                calls["n"] += 1
                if calls["n"] <= 2:
                    raise PermissionError("sharing violation")
                real_replace(src, dst)

            out_file = os.path.join(tmp, "retry.env")
            with patch("env_sync.core.os.name", "nt"), patch(
                "env_sync.core.os.replace", side_effect=flaky_replace
            ), patch("env_sync.core.time.sleep") as mock_sleep:
                env_sync_core._atomic_write(out_file, "OK=1\r\n")

            self.assertEqual(calls["n"], 3)
            self.assertEqual(mock_sleep.call_count, 2)
            with open(out_file, "r", encoding="utf-8", newline="") as fh:
                self.assertEqual(fh.read(), "OK=1\r\n")
            leftovers = [f for f in os.listdir(tmp) if f.startswith(".env-sync-")]
            self.assertEqual(leftovers, [])


if __name__ == "__main__":
    unittest.main()
