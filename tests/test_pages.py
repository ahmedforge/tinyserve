import json
import unittest
from html.parser import HTMLParser

from scripts.build_pages import REPO, UI, build


class Resources(HTMLParser):
    def __init__(self):
        super().__init__()
        self.urls = []
        self.ids = set()

    def handle_starttag(self, tag, attrs):
        for name, value in attrs:
            if name in {"href", "src", "action"}:
                self.urls.append(value)
            if name == "id":
                self.ids.add(value)


class PagesTest(unittest.TestCase):
    def test_standalone_replay(self):
        html = build()
        page = Resources()
        page.feed(html)
        self.assertEqual(set(page.urls), {REPO, "#"})
        self.assertNotIn("key", page.ids)
        self.assertTrue({"chart", "history", "seek", "play", "run"} <= page.ids)
        self.assertIn("<style>", html)
        self.assertIn("function render()", html)
        self.assertIn('label("elapsed"', html)
        self.assertNotIn("local-alpha", html)
        self.assertNotIn("fetch(", html)

    def test_recording_matches_local_console(self):
        raw = build().split("\ntrace = ", 1)[1].split(";\n", 1)[0]
        self.assertEqual(json.loads(raw), json.loads((UI / "sample.json").read_text(encoding="utf-8")))
