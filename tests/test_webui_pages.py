"""webui/index.html and webui/app.js agree with each other: every element the
script looks up is in the page, and every link leads somewhere."""
import re
from pathlib import Path

WEBUI = Path(__file__).parent.parent / "webui"
HTML = (WEBUI / "index.html").read_text(encoding="utf-8")
JS = (WEBUI / "app.js").read_text(encoding="utf-8")
IDS = re.findall(r'\bid="([^"]+)"', HTML)
PAGES = set(re.findall(r'<section class="page" data-page="(\w+)"', HTML))


def test_ids_are_unique():
    assert sorted(IDS) == sorted(set(IDS))


def test_every_element_the_script_looks_up_is_in_the_page():
    looked_up = set(re.findall(r"\$\('([\w-]+)'\)", JS))
    assert looked_up and looked_up - set(IDS) == set()


def test_every_link_opens_a_page_with_a_title():
    links = set(re.findall(r'data-(?:p|go)="(\w+)"', HTML))
    titles = JS[JS.index("var TITLES = {"):JS.index("};", JS.index("var TITLES = {"))]
    titled = set(re.findall(r"(\w+): '", titles))
    assert links - {"bots"} <= PAGES        # "bots" opens the view last looked at
    assert PAGES == titled


def test_pages_that_notifications_link_to_still_exist():
    push = (WEBUI.parent / "webapi" / "push.py").read_text(encoding="utf-8")
    targets = set(re.findall(r"/#(\w+)", push))
    assert targets and targets <= PAGES
