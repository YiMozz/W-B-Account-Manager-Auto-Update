import json
import unittest
import urllib.parse

from sync import SyncError, build_manifest, parse_sheet, validate_manifest, version_key


def sheet(cells, padding=100_100):
    return "x" * padding + "".join(
        '"q",["' + text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + f'",{x},{y}]'
        for text, x, y in cells
    )


def valid_data():
    return {
        "version": "3.1",
        "items": ["修复切换问题"],
        "diskName": "测试网盘",
        "diskURL": "https://example.com/download",
        "biliName": "测试作者",
        "biliURL": "https://space.bilibili.com/123",
    }


class ParseTests(unittest.TestCase):
    def test_parse_all_fields_and_multiline_items(self):
        raw = sheet([
            ("账号主页", 20, 100), ("测试作者", 130, 100), ("https://space.bilibili.com/123", 400, 100),
            ("更新网盘链接", 20, 124), ("测试网盘", 130, 124), ("https://example.com/download", 400, 124),
            ("版本号", 20, 148), ("V3.1", 130, 148),
            ("更新内容", 20, 238.6), ("第一行\n第二行", 130, 219.5),
            ("第三行", 130, 237.5), ("第四行", 130, 255.5),
        ])
        expected = valid_data()
        expected["items"] = ["第一行", "第二行", "第三行", "第四行"]
        self.assertEqual(parse_sheet(raw), expected)

    def test_url_encoded_sheet(self):
        raw = sheet([
            ("版本号", 20, 148), ("V3.1", 130, 148),
        ])
        self.assertEqual(parse_sheet(urllib.parse.quote(raw))["version"], "3.1")

    def test_short_or_unrecognized_sheet_fails(self):
        with self.assertRaises(SyncError):
            parse_sheet("short")
        with self.assertRaises(SyncError):
            parse_sheet("x" * 100_100)


class ValidationTests(unittest.TestCase):
    def test_valid_manifest(self):
        manifest = build_manifest(valid_data())
        self.assertEqual(manifest["version"], "3.1")
        self.assertIn("updatedAt", manifest)

    def test_bad_version_and_url_fail(self):
        data = valid_data()
        data["version"] = "最新版"
        data["diskURL"] = "not-a-url"
        with self.assertRaises(SyncError):
            build_manifest(data)

    def test_version_comparison_is_numeric(self):
        self.assertGreater(version_key("3.10"), version_key("3.9"))
        self.assertGreater(version_key("3.1.1"), version_key("3.1"))


if __name__ == "__main__":
    unittest.main()
