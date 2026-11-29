"""Offline checks for source conversion, provenance and archive integrity."""

import base64
import io
import json
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import archive_apps as archive


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.app = archive.package_files(
            {
                "main.py": b"import pyxel\nraise RuntimeError('do not execute')\n",
                "assets/game.pyxres": b"resource",
            },
            "main.py",
            "game",
        )

    def test_packages_source_and_assets_without_executing_it(self):
        self.assertEqual(
            archive.inspect_app(self.app), {"startup": "main.py", "members": 3}
        )
        self.assertEqual(
            self.app,
            archive.package_files(
                {
                    "main.py": b"import pyxel\nraise RuntimeError('do not execute')\n",
                    "assets/game.pyxres": b"resource",
                },
                "main.py",
                "game",
            ),
        )

    def test_excludes_hidden_files_and_generated_environments(self):
        app = archive.package_files(
            {
                "main.py": b"pass",
                ".env": b"private",
                "node_modules/thing.js": b"generated",
                "old.pyxapp": self.app,
            },
            "main.py",
            "game",
        )
        with zipfile.ZipFile(io.BytesIO(app)) as package:
            self.assertEqual(
                package.namelist(), ["game/" + archive.MARKER, "game/main.py"]
            )

    def test_rejects_path_traversal_and_invalid_startups(self):
        for filename, target in [
            ("../escape.py", "main.py"),
            ("game/main.py", "../main.py"),
            ("game/main.py", "missing.py"),
        ]:
            with self.subTest(filename=filename, target=target):
                output = io.BytesIO()
                with zipfile.ZipFile(output, "w") as package:
                    package.writestr("game/" + archive.MARKER, target)
                    package.writestr(filename, b"pass")
                with self.assertRaises(ValueError):
                    archive.inspect_app(output.getvalue())

    def test_reads_original_app_from_exported_html(self):
        page = (
            '<script>launchPyxel({command: "play", name: "game.pyxapp", base64: "'
            + base64.b64encode(self.app).decode()
            + '"});</script>'
        )
        with patch.object(
            archive,
            "fetch",
            return_value=(page.encode(), "https://example.org/game.html"),
        ):
            data, provenance = archive.from_page("https://example.org/game.html")
        self.assertEqual(data, self.app)
        self.assertEqual(provenance["method"], "embedded-pyxapp")
        self.assertIn("source_sha256", provenance)

    def test_reads_app_from_a_pages_own_javascript_loader(self):
        responses = {
            "https://example.org/index.html": (
                b'<script src="player.js"></script>',
                "https://example.org/index.html",
            ),
            "https://example.org/player.js": (
                (
                    "const game = '" + base64.b64encode(self.app).decode() + "';"
                ).encode(),
                "https://example.org/player.js",
            ),
        }
        with patch.object(archive, "fetch", side_effect=lambda url: responses[url]):
            data, provenance = archive.from_page("https://example.org/index.html")
        self.assertEqual(data, self.app)
        self.assertEqual(provenance["source_url"], "https://example.org/player.js")

    def test_direct_python_source_is_archived_without_running_it(self):
        source = b"import pyxel\nraise RuntimeError('must not execute')\n"
        with patch.object(
            archive, "fetch", return_value=(source, "https://example.org/main.py")
        ):
            data, provenance = archive.from_python_url("https://example.org/main.py")
        self.assertEqual(provenance["method"], "standalone-source")
        self.assertEqual(archive.inspect_app(data)["startup"], "__archive_start__.py")

    def test_source_wrapper_preserves_relative_assets_and_imports(self):
        files = {
            "src/main.py": b"import json, os\nimport helper\nfrom common import VALUE\nprint(json.dumps([os.path.basename(os.getcwd()), open('data.txt').read(), helper.VALUE, VALUE]))\n",
            "src/helper.py": b"VALUE = 'sibling'\n",
            "src/data.txt": b"resource",
            "common.py": b"VALUE = 'root'\n",
        }
        app = archive.package_files(files, "src/main.py", "game", bootstrap=True)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with zipfile.ZipFile(io.BytesIO(app)) as package:
                package.extractall(root)
            result = subprocess.run(
                [sys.executable, str(root / "game/__archive_start__.py")],
                cwd=root,
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertEqual(
                json.loads(result.stdout), ["src", "resource", "sibling", "root"]
            )

    def test_follows_iframe_and_relative_pyxel_play_paths(self):
        responses = {
            "https://example.org/index.html": (
                b'<iframe src="player/game.html"></iframe>',
                "https://example.org/index.html",
            ),
            "https://example.org/player/game.html": (
                b'<pyxel-play root="../apps" name="game.pyxapp"></pyxel-play>',
                "https://example.org/player/game.html",
            ),
            "https://example.org/apps/game.pyxapp": (
                self.app,
                "https://example.org/apps/game.pyxapp",
            ),
        }
        with patch.object(archive, "fetch", side_effect=lambda url: responses[url]):
            data, provenance = archive.from_page("https://example.org/index.html")
        self.assertEqual(data, self.app)
        self.assertEqual(
            provenance["source_url"], "https://example.org/apps/game.pyxapp"
        )

    def test_converts_inline_script_and_downloads_resource(self):
        script = 'import pyxel\npyxel.load("assets/game.pyxres")\n'
        with patch.object(
            archive,
            "fetch",
            return_value=(b"resource", "https://example.org/assets/game.pyxres"),
        ) as fetch:
            data, provenance = archive.from_inline(
                script, "https://example.org/index.html"
            )
        fetch.assert_called_once_with("https://example.org/assets/game.pyxres")
        self.assertEqual(provenance["method"], "inline-source")
        with zipfile.ZipFile(io.BytesIO(data)) as package:
            self.assertEqual(package.read("app/assets/game.pyxres"), b"resource")

    def test_decodes_itch_player_html_fragment(self):
        page = archive.Page(
            '<div data-iframe="&lt;iframe src=&quot;https://html.itch.zone/game/index.html?v=1&quot;&gt;&lt;/iframe&gt;"></div>'
        )
        self.assertEqual(page.frames, ["https://html.itch.zone/game/index.html?v=1"])

    def test_requires_manual_selection_for_ambiguous_source(self):
        files = {"first.py": b"import pyxel", "second.py": b"import pyxel"}
        with self.assertRaisesRegex(ValueError, "manual selection"):
            archive.choose_startup(files, "")
        self.assertEqual(archive.choose_startup(files, "second.py"), "second.py")

    def test_readme_can_select_an_entrypoint_that_imports_the_game(self):
        files = {
            "app/main.py": b"from game import App\nApp()",
            "app/game.py": b"import pyxel",
            "README.md": b"python app/main.py",
        }
        self.assertEqual(archive.choose_startup(files, ""), "app/main.py")

    def test_does_not_mistake_a_website_builder_for_the_game(self):
        files = {
            "_build_site.py": b"from pathlib import Path",
            "README.md": b"python3 _build_site.py",
        }
        with self.assertRaisesRegex(ValueError, "no Pyxel"):
            archive.choose_startup(files, "")

    def test_public_player_keeps_transient_urls_out_of_provenance(self):
        import json

        session = {
            "sessionId": "temporary",
            "sessionUrl": "https://example.org/temporary/game.pyxapp?signature=transient",
            "pyodidePackages": ["numpy"],
        }
        with patch.object(
            archive,
            "ephemeral_request",
            side_effect=[json.dumps(session).encode(), self.app, b"{}"],
        ):
            data, provenance = archive.from_public_player(
                "https://codeandmagic.samurai-apps.com/works/example"
            )
        self.assertEqual(data, self.app)
        self.assertEqual(provenance["source_packages"], ["numpy"])
        self.assertNotIn("temporary", repr(provenance))
        self.assertNotIn("transient", repr(provenance))

    def test_launcher_preserves_paths_and_package_requirements(self):
        command, url, packages = archive.launcher(
            "https://kitao.dev/pyxel/launcher/?play=author/repo/main/loop%20shot&packages=numpy"
        )
        self.assertEqual(command, "play")
        self.assertEqual(
            url, "https://raw.githubusercontent.com/author/repo/main/loop%20shot.pyxapp"
        )
        self.assertEqual(packages, ["numpy"])

    def test_rejects_authenticated_urls_without_echoing_values(self):
        for url in (
            "https://user:private@example.org/app",
            "https://example.org/app?token=private",
            "https://example.org/app?X-Amz-Signature=private",
        ):
            with self.assertRaises(ValueError) as result:
                archive.public_url(url)
            self.assertNotIn("private", str(result.exception))

    def test_manifest_detects_modified_or_orphaned_apps(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "apps").mkdir()
            (root / "examples.yml").write_text(
                "- id: 1\n  title: Game\n  author: Author\n  desc: Test\n"
            )
            app_path = root / "apps/1.pyxapp"
            app_path.write_bytes(self.app)
            record = {
                "id": 1,
                "status": "stored",
                "controls": "desktop",
                "sha256": archive.digest(self.app),
                "bytes": len(self.app),
                "source_url": "https://example.org/game.pyxapp",
                **archive.inspect_app(self.app),
            }
            archive.save_manifest(root, {1: record})
            self.assertEqual(archive.check_archive(root), (1, 0))
            (root / "apps/2.pyxapp").write_bytes(self.app)
            with self.assertRaisesRegex(ValueError, "untracked"):
                archive.check_archive(root)
            (root / "apps/2.pyxapp").unlink()
            app_path.write_bytes(self.app + b"changed")
            with self.assertRaisesRegex(ValueError, "checksum"):
                archive.check_archive(root)

    def test_numeric_filename_is_stable_when_control_attributes_change(self):
        import yaml

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "apps").mkdir()
            entry = {
                "id": 1,
                "title": "Game",
                "author": "Author",
                "desc": "Test",
                "play": "https://example.org/game",
                "mobile": True,
            }
            catalog = root / "examples.yml"
            catalog.write_text(yaml.safe_dump([entry]))
            record = archive.store_app(
                root,
                entry,
                self.app,
                {
                    "source_url": "https://example.org/game.pyxapp",
                    "controls": "touch",
                    "controls_reviewed": True,
                },
            )
            archive.save_manifest(root, {1: record})
            app_path = root / "apps/1.pyxapp"
            self.assertEqual(app_path.read_bytes(), self.app)
            self.assertEqual(archive.check_archive(root), (1, 0))
            del entry["mobile"]
            catalog.write_text(yaml.safe_dump([entry]))
            self.assertEqual(archive.check_archive(root), (1, 0))
            record["controls"] = "gamepad"
            archive.save_manifest(root, {1: record})
            self.assertEqual(archive.check_archive(root), (1, 0))
            self.assertEqual(app_path.read_bytes(), self.app)
            self.assertEqual(
                [p.name for p in (root / "apps").glob("*.pyxapp")], ["1.pyxapp"]
            )

    def test_collection_does_not_infer_standalone_touch_from_author_page(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "apps").mkdir()
            entry = {"id": 1, "mobile": True, "play": "https://author.example/game"}
            record = archive.store_app(
                root,
                entry,
                self.app,
                {"source_url": "https://author.example/game.pyxapp"},
            )
            self.assertEqual(record["controls"], "desktop")
            self.assertFalse(record["controls_reviewed"])
            self.assertEqual((root / "apps/1.pyxapp").read_bytes(), self.app)

    def test_retry_preserves_external_page_support_without_stale_archive_evidence(self):
        previous = {
            "id": 1,
            "status": "unresolved",
            "external_mobile": True,
            "controls": "touch",
            "controls_reviewed": True,
            "controls_review": {"note": "old review"},
            "browser": {"status": "started", "sha256": "old hash"},
        }
        for data in (None, self.app):
            with (
                self.subTest(stored=data is not None),
                tempfile.TemporaryDirectory() as directory,
            ):
                root = Path(directory)
                (root / "apps").mkdir()
                record = archive.store_app(
                    root,
                    {"id": 1},
                    data,
                    {
                        "status": "unresolved",
                        "source_url": "https://example.org/game.pyxapp",
                    },
                    previous,
                )
                self.assertTrue(record["external_mobile"])
                self.assertNotIn("controls_review", record)
                if data is not None:
                    self.assertEqual(record["controls"], "desktop")
                    self.assertFalse(record["controls_reviewed"])
                    self.assertEqual(record["browser"], {"status": "not-tested"})
                else:
                    self.assertNotIn("controls", record)
                    self.assertNotIn("browser", record)


if __name__ == "__main__":
    unittest.main()
