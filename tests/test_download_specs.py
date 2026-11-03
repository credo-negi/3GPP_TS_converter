import io
import json
import tempfile
import unittest
import urllib.error
import zipfile
from pathlib import Path
from unittest import mock

from tools import download_specs as ds

HTML = ('<a href="https://www.3gpp.org/ftp/Specs/latest/Rel-19/38_series/'
        '38211-j50.zip">x</a>'
        '<a href="https://www.3gpp.org/ftp/Specs/latest/Rel-19/38_series/'
        '38101-1-j70.zip">x</a>')


def make_zip(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


class DownloadSpecsTest(unittest.TestCase):
    def test_spec_prefix(self):
        self.assertEqual(ds.spec_prefix("38.211"), "38211")
        self.assertEqual(ds.spec_prefix("38.101-1"), "38101-1")

    def test_version_of(self):
        self.assertEqual(ds.version_of("38211-j50"), "19.5.0")
        self.assertEqual(ds.version_of("38101-1-fv0"), "15.31.0")
        self.assertEqual(ds.version_of("36211-i02"), "18.0.2")

    def test_parse_listing(self):
        self.assertEqual(ds.parse_listing(HTML), {
            "38211": "38211-j50", "38101-1": "38101-1-j70"})

    def test_missing(self):
        with tempfile.TemporaryDirectory() as td:
            dest = Path(td)
            (dest / "38211-j50.docx").write_bytes(b"")
            (dest / "38101-1-j70").mkdir()
            wanted = {"38211": "38211-j50", "38101-1": "38101-1-j70",
                      "38212": "38212-j40"}
            self.assertEqual(ds.missing(wanted, dest),
                             {"38212": "38212-j40"})

    def test_extract_single_file_is_flat(self):
        with tempfile.TemporaryDirectory() as td:
            data = make_zip({"38211-j50.docx": b"a", "x.zip": b"nested"})
            names = ds.extract(data, "38211-j50", Path(td))
            self.assertEqual(names, ["38211-j50.docx"])
            self.assertEqual(sorted(p.name for p in Path(td).iterdir()),
                             ["38211-j50.docx"])

    def test_extract_split_goes_to_subdir(self):
        with tempfile.TemporaryDirectory() as td:
            data = make_zip({"36211-j30_cover.docx": b"a",
                             "36211-j30_s00.docx": b"b"})
            ds.extract(data, "36211-j30", Path(td))
            self.assertEqual(
                sorted(p.name for p in (Path(td) / "36211-j30").iterdir()),
                ["36211-j30_cover.docx", "36211-j30_s00.docx"])

    def test_extract_ignores_zip_paths(self):
        with tempfile.TemporaryDirectory() as td:
            dest = Path(td) / "out"
            dest.mkdir()
            data = make_zip({"../evil.docx": b"a", "ok.docx": b"b"})
            ds.extract(data, "99999-a00", dest)
            self.assertFalse((Path(td) / "evil.docx").exists())
            self.assertTrue((dest / "99999-a00" / "evil.docx").exists())

    def test_default_sources_file(self):
        cfg = ds.load_config()
        self.assertGreaterEqual(cfg.first_release, 15)
        src = cfg.sources[0]
        self.assertTrue(src.listing_url.format(release=19, series="38")
                        .endswith("/Rel-19/38_series/"))
        self.assertTrue(src.file_url.format(release=19, series="38",
                                            stem="38211-j50")
                        .endswith("/38211-j50.zip"))

    def test_load_config_values_and_errors(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "s.json"
            path.write_text(json.dumps({
                "first_release": 16, "request": {"retries": 1, "delay": 0},
                "sources": [{"name": "a", "listing_url": "http://a/{release}/{series}/",
                             "file_url": "http://a/{stem}.zip"}]}), "utf-8")
            cfg = ds.load_config(path)
            self.assertEqual((cfg.first_release, cfg.retries, cfg.delay),
                             (16, 1, 0))
            self.assertEqual(cfg.timeout, 120)  # default kept
            for bad in ({"sources": []},
                        {"sources": [{"name": "a"}]},
                        {"sources": [{"name": "a", "listing_url": "{x}",
                                      "file_url": "{stem}"}]}):
                path.write_text(json.dumps(bad), "utf-8")
                with self.assertRaises(SystemExit):
                    ds.load_config(path)

    def test_listing_falls_back_to_next_source(self):
        a = ds.Source("a", "http://a/{release}/{series}/", "")
        b = ds.Source("b", "http://b/{release}/{series}/", "")
        cfg = ds.Config([a, b])

        def fake(url, _cfg):
            if url.startswith("http://a"):
                raise urllib.error.HTTPError(url, 403, "no", {}, io.BytesIO())
            return HTML.encode()

        with mock.patch.object(ds, "fetch", fake):
            got = ds.listing(19, "38", cfg)
        self.assertEqual(got["38211"], ("38211-j50", b))

    def test_listing_raises_when_every_source_is_down(self):
        cfg = ds.Config([ds.Source("a", "http://a/{release}/{series}/", "")])

        def fake(url, _cfg):
            raise urllib.error.URLError("down")

        with mock.patch.object(ds, "fetch", fake):
            with self.assertRaises(urllib.error.URLError):
                ds.listing(19, "38", cfg)

    def test_recommended_list(self):
        specs = ds.load_specs()
        self.assertIn("38.211", specs)
        self.assertEqual(len(specs), len(set(specs)))
        self.assertEqual(ds.load_specs(["reports"]), ["21.905", "38.822"])


if __name__ == "__main__":
    unittest.main()
