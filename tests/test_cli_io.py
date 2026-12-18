import json
import unittest

from yunxiao_core.cli_io import safe_json


class TestSafeJson(unittest.TestCase):
    def test_redacts_nested_strings_and_preserves_original(self) -> None:
        data = {"secret": 'a "tok"\nb', "items": ["tok", ("x-tok", 1)], "ok": True, "n": None}
        out = safe_json(data, lambda s: s.replace("tok", "***"))
        self.assertEqual(json.loads(out), {"secret": 'a "***"\nb', "items": ["***", ["x-***", 1]], "ok": True, "n": None})
        self.assertEqual(data["secret"], 'a "tok"\nb')

    def test_preserves_keys_and_json_literals(self) -> None:
        data = {"true": True, "false": False, "null": None, "msg": "true false null"}
        out = safe_json(data, lambda s: s.replace("true", "X").replace("false", "Y").replace("null", "Z"))
        self.assertEqual(json.loads(out), {"true": True, "false": False, "null": None, "msg": "X Y Z"})


if __name__ == "__main__":
    unittest.main()
