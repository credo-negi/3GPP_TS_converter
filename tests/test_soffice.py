"""LibreOffice lookup and command line, per OS."""
import tempfile
import unittest
from pathlib import Path

from tests import support  # noqa: F401  (puts src/ on sys.path)
from ts_converter.ole_math import soffice_candidates


class SofficeCandidates(unittest.TestCase):
    def test_macos(self):
        c = soffice_candidates("darwin", {})
        self.assertEqual(
            c[0], "/Applications/LibreOffice.app/Contents/MacOS/soffice")
        self.assertIn("soffice", c)

    def test_windows_uses_program_files(self):
        env = {"ProgramFiles": r"C:\Program Files",
               "ProgramFiles(x86)": r"C:\Program Files (x86)",
               "ProgramW6432": r"C:\Program Files"}
        c = soffice_candidates("win32", env)
        self.assertEqual(c[0], str(Path(r"C:\Program Files")
                                   / "LibreOffice/program/soffice.exe"))
        self.assertEqual(len([x for x in c if "Program Files" in x]), 2)
        self.assertIn("soffice.exe", c)
        self.assertFalse(any("/Applications" in x for x in c))

    def test_linux(self):
        c = soffice_candidates("linux", {})
        self.assertIn("libreoffice", c)
        self.assertFalse(any("/Applications" in x for x in c))

    def test_env_override_comes_first(self):
        for plat in ("darwin", "win32", "linux"):
            self.assertEqual(
                soffice_candidates(plat, {"SOFFICE": "/x/soffice"})[0],
                "/x/soffice")


class ProfileUrl(unittest.TestCase):
    def test_file_url_is_valid(self):
        with tempfile.TemporaryDirectory() as d:
            url = Path(d).as_uri()
        self.assertTrue(url.startswith("file:///"))
        self.assertNotIn("\\", url)


if __name__ == "__main__":
    unittest.main()
