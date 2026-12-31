import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from BiliModule.config import load_config, save_config
from etc import indict


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.path = self.dir / "setting.conf"

    def tearDown(self):
        self.tmp.cleanup()

    def test_legacy_config_maps_to_runtime(self):
        raw = {
            "Proxy": {"http": "http://p", "https": "https://p"},
            "ProxyAuth": {"inuse": True, "usr": "u", "pwd": "pw"},
            "UseCookie": True,
            "chunk_size": 2048,
            "cookie": "SESSDATA=xyz",
            "dl_err": 5,
            "output": "C:/out",
            "synthesis": True,
            "sys": "linux",
            "useProxy": True,
        }
        self.path.write_text(json.dumps(raw), encoding="utf-8")
        settings = load_config(self.path)
        self.assertEqual(settings["Output"], "C:/out")
        self.assertTrue(settings["useCookie"])
        self.assertTrue(settings["sym"])
        self.assertEqual(settings["cookie"], "SESSDATA=xyz")
        self.assertTrue(settings["useProxy"])
        self.assertEqual(settings["Proxy"]["http"], "http://p")
        self.assertEqual(settings["Proxy"]["https"], "https://p")
        self.assertTrue(settings["ProxyAuth"]["inuse"])
        self.assertEqual(settings["ProxyAuth"]["usr"], "u")
        self.assertEqual(settings["ProxyAuth"]["pwd"], "pw")
        self.assertEqual(settings["dl_err"], 5)
        self.assertEqual(settings["chunk_size"], 2048)
        self.assertEqual(settings["sys"], sys.platform)

    def test_missing_file_uses_defaults(self):
        settings = load_config(self.path)
        self.assertEqual(settings["Output"], str(self.dir))
        self.assertEqual(settings["sys"], sys.platform)
        self.assertFalse(settings["useCookie"])
        self.assertTrue(settings["sym"])
        self.assertEqual(settings["cookie"], "")
        self.assertEqual(settings["dl_err"], 3)
        self.assertEqual(settings["chunk_size"], 1024)

    def test_invalid_utf8_falls_back_and_preserves_file(self):
        bad = b"\xff\xfe\x00\x80"
        self.path.write_bytes(bad)
        settings = load_config(self.path)
        self.assertEqual(settings["cookie"], "")
        self.assertEqual(self.path.read_bytes(), bad)

    def test_invalid_json_falls_back(self):
        self.path.write_text("{not json", encoding="utf-8")
        settings = load_config(self.path)
        self.assertEqual(settings["cookie"], "")

    def test_non_dict_json_falls_back(self):
        self.path.write_text("[1, 2, 3]", encoding="utf-8")
        settings = load_config(self.path)
        self.assertEqual(settings["cookie"], "")

    def test_invalid_types_fall_back_per_field(self):
        raw = {
            "cookie": 123,
            "output": 456,
            "UseCookie": 1,
            "synthesis": "yes",
            "useProxy": 0,
            "Proxy": {"http": 7, "https": True},
            "ProxyAuth": {"inuse": 1, "usr": 9, "pwd": []},
            "dl_err": "x",
            "chunk_size": True,
        }
        self.path.write_text(json.dumps(raw), encoding="utf-8")
        settings = load_config(self.path)
        self.assertEqual(settings["cookie"], "")
        self.assertEqual(settings["Output"], str(self.dir))
        self.assertFalse(settings["useCookie"])
        self.assertTrue(settings["sym"])
        self.assertFalse(settings["useProxy"])
        self.assertEqual(settings["Proxy"]["http"], "")
        self.assertEqual(settings["Proxy"]["https"], "")
        self.assertFalse(settings["ProxyAuth"]["inuse"])
        self.assertEqual(settings["ProxyAuth"]["usr"], "")
        self.assertEqual(settings["ProxyAuth"]["pwd"], "")
        self.assertEqual(settings["dl_err"], 3)
        self.assertEqual(settings["chunk_size"], 1024)

    def test_bool_is_not_accepted_as_int(self):
        self.path.write_text(
            json.dumps({"dl_err": True, "chunk_size": False}), encoding="utf-8"
        )
        settings = load_config(self.path)
        self.assertEqual(settings["dl_err"], 3)
        self.assertEqual(settings["chunk_size"], 1024)

    def test_out_of_range_values_fall_back(self):
        self.path.write_text(
            json.dumps({"dl_err": 100, "chunk_size": 4097}), encoding="utf-8"
        )
        settings = load_config(self.path)
        self.assertEqual(settings["dl_err"], 3)
        self.assertEqual(settings["chunk_size"], 1024)

    def test_boundary_values_are_accepted(self):
        self.path.write_text(
            json.dumps({"dl_err": 99, "chunk_size": 128}), encoding="utf-8"
        )
        settings = load_config(self.path)
        self.assertEqual(settings["dl_err"], 99)
        self.assertEqual(settings["chunk_size"], 128)

    def test_dl_err_zero_is_preserved(self):
        self.path.write_text(json.dumps({"dl_err": 0}), encoding="utf-8")
        self.assertEqual(load_config(self.path)["dl_err"], 0)

    def test_load_result_is_independent_from_global_defaults(self):
        before = copy.deepcopy(indict)
        settings = load_config(self.path)
        settings["Output"] = "mutated"
        settings["Proxy"]["http"] = "mutated"
        settings["ProxyAuth"]["usr"] = "mutated"
        self.assertEqual(indict["Output"], before["Output"])
        self.assertEqual(indict["Proxy"]["http"], before["Proxy"]["http"])
        self.assertEqual(indict["ProxyAuth"]["usr"], before["ProxyAuth"]["usr"])
        fresh = load_config(self.path)
        self.assertNotEqual(fresh["Output"], "mutated")

    def test_missing_file_keeps_pristine_defaults_after_global_mutation(self):
        saved_cookie = indict["cookie"]
        saved_sym = indict["sym"]
        saved_http = indict["Proxy"]["http"]
        try:
            indict["cookie"] = "polluted"
            indict["sym"] = False
            indict["Proxy"]["http"] = "polluted"
            settings = load_config(self.path)
            self.assertEqual(settings["cookie"], "")
            self.assertTrue(settings["sym"])
            self.assertEqual(settings["Proxy"]["http"], "")
        finally:
            indict["cookie"] = saved_cookie
            indict["sym"] = saved_sym
            indict["Proxy"]["http"] = saved_http

    def test_save_writes_utf8_without_bom_and_lf(self):
        settings = load_config(self.path)
        settings["cookie"] = "中文"
        save_config(self.path, settings)
        data = self.path.read_bytes()
        self.assertFalse(data.startswith(b"\xef\xbb\xbf"))
        self.assertNotIn(b"\r\n", data)
        payload = json.loads(data.decode("utf-8"))
        self.assertEqual(
            set(payload),
            {
                "cookie",
                "output",
                "UseCookie",
                "synthesis",
                "useProxy",
                "Proxy",
                "ProxyAuth",
                "dl_err",
                "chunk_size",
                "sys",
            },
        )
        self.assertEqual(payload["cookie"], "中文")
        self.assertEqual(payload["sys"], sys.platform)
        self.assertEqual(payload["output"], settings["Output"])
        self.assertEqual(payload["UseCookie"], settings["useCookie"])
        self.assertEqual(payload["synthesis"], settings["sym"])

    def test_save_then_load_roundtrip(self):
        settings = load_config(self.path)
        settings["useCookie"] = True
        settings["sym"] = False
        settings["dl_err"] = 0
        settings["chunk_size"] = 4096
        settings["Proxy"]["http"] = "http://127.0.0.1:7890"
        settings["ProxyAuth"]["inuse"] = True
        settings["ProxyAuth"]["usr"] = "u"
        settings["ProxyAuth"]["pwd"] = "p"
        save_config(self.path, settings)
        loaded = load_config(self.path)
        self.assertTrue(loaded["useCookie"])
        self.assertFalse(loaded["sym"])
        self.assertEqual(loaded["dl_err"], 0)
        self.assertEqual(loaded["chunk_size"], 4096)
        self.assertEqual(loaded["Proxy"]["http"], "http://127.0.0.1:7890")
        self.assertTrue(loaded["ProxyAuth"]["inuse"])
        self.assertEqual(loaded["ProxyAuth"]["usr"], "u")
        self.assertEqual(loaded["ProxyAuth"]["pwd"], "p")

    def test_atomic_replace_failure_preserves_old_file(self):
        original = '{"cookie": "old"}'
        self.path.write_text(original, encoding="utf-8")
        settings = load_config(self.path)
        settings["cookie"] = "new"
        with patch("BiliModule.config.os.replace", side_effect=OSError("fail")):
            with self.assertRaises(OSError):
                save_config(self.path, settings)
        self.assertEqual(self.path.read_text(encoding="utf-8"), original)
        self.assertFalse(self.path.with_name("setting.conf.tmp").exists())

    def test_preexisting_tmp_preserved_on_success(self):
        sentinel = self.path.with_name(self.path.name + ".tmp")
        sentinel.write_text("keep me", encoding="utf-8")
        settings = load_config(self.path)
        settings["cookie"] = "new"
        save_config(self.path, settings)
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "keep me")

    def test_preexisting_tmp_preserved_on_replace_failure(self):
        sentinel = self.path.with_name(self.path.name + ".tmp")
        sentinel.write_text("keep me", encoding="utf-8")
        settings = load_config(self.path)
        settings["cookie"] = "new"
        with patch("BiliModule.config.os.replace", side_effect=OSError("fail")):
            with self.assertRaises(OSError):
                save_config(self.path, settings)
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "keep me")


if __name__ == "__main__":
    unittest.main()
