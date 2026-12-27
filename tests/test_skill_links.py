"""Every relative link in a skill's Markdown resolves to a file (and heading, for #anchors)."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCS = sorted(ROOT.glob("skills/*/SKILL.md")) + sorted(ROOT.glob("skills/*/references/*.md"))


def _slug(heading: str) -> str:
    h = re.sub(r"[`*_]", "", heading.strip().lower())
    return re.sub(r"[^\w\- ]", "", h).replace(" ", "-")


def test_skill_links_resolve():
    bad = []
    for md in DOCS:
        text = re.sub(r"```.*?```", "", md.read_text(), flags=re.S)
        for target in re.findall(r"\]\(([^)\s]+)\)", text):
            if re.match(r"[a-z]+:", target):
                continue
            path, _, anchor = target.partition("#")
            f = md.parent / path if path else md
            if not f.exists():
                bad.append(f"{md.relative_to(ROOT)} -> {target} (missing file)")
            elif anchor and f.suffix == ".md":
                heads = {_slug(h) for h in re.findall(r"^#+\s+(.*)$", f.read_text(), re.M)}
                if anchor not in heads:
                    bad.append(f"{md.relative_to(ROOT)} -> {target} (missing heading)")
    assert not bad, "\n".join(bad)
