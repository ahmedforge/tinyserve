"""Build the self-contained Scheduler Lab replay with the Python standard library."""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UI = ROOT / "gateway" / "ui"
REPO = "https://github.com/ahmedforge/tinyserve"


def read(name):
    return (UI / name).read_text(encoding="utf-8")


def build():
    html = read("fairness.html")
    head, nav = html.split("<!-- local-nav -->")
    _, body = nav.split("<!-- /local-nav -->")
    html = head + f"""<nav><a aria-current="page" href="#">Scheduler lab</a>
    <a href="{REPO}">GitHub ↗</a></nav>""" + body
    html = html.replace('href="/ui"', f'href="{REPO}"').replace("Run live", "Replay")
    html = html.replace('<link rel="stylesheet" href="/ui/assets/fairness.css">',
                        "<style>\n" + read("fairness.css") + "</style>")
    for script in ("fairness.js", "fairness-live.js"):
        html = html.replace(f'<script defer src="/ui/assets/{script}"></script>', "")

    sample = json.loads(read("sample.json"))
    if not sample["done"] or len(sample["rows"]) != 120:
        raise ValueError("Expected a complete 120-request recording")
    data = json.dumps(sample, allow_nan=False, separators=(",", ":")).replace("<", "\\u003c")
    replay = read("fairness.js") + "\ntrace = " + data + ";\n" + """
cursor = trace.ms;
$("run").onclick = () => {
  stopPlayback();
  cursor = 0;
  selected = -1;
  $("play").click();
};
render();
"""
    html = html.replace("</body>", "<script>\n" + replay + "</script>\n</body>")
    for private in ("/ui/", "local-alpha", "X-API-Key", 'type="password"', "fetch(", "Run live"):
        if private in html:
            raise ValueError(f"Live-only reference in static replay: {private}")
    return html


if __name__ == "__main__":
    target = ROOT / "build" / "pages" / "index.html"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(build(), encoding="utf-8", newline="\n")
    print(f"Wrote {target}")
