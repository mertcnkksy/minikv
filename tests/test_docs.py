"""Keep the documentation in step with the code: commands and links."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from minikv.commands import default_registry

ROOT = Path(__file__).resolve().parents[1]
DOCS = sorted([ROOT / "README.md", *(ROOT / "docs").glob("*.md")])


def test_command_reference_lists_exactly_the_registered_commands() -> None:
    text = (ROOT / "docs" / "COMMANDS.md").read_text(encoding="utf-8")
    # The first word of the first cell of every table row: | `HSET key field ...` | ...
    documented = set(re.findall(r"^\| `([A-Z]+)[ `]", text, flags=re.MULTILINE))
    registered = {spec.name for spec in default_registry()}
    assert documented == registered
    assert f"**{len(registered)} commands**" in text


def test_command_reference_shows_the_registry_arity_and_flags() -> None:
    text = (ROOT / "docs" / "COMMANDS.md").read_text(encoding="utf-8")
    for spec in default_registry():
        row = re.search(rf"^\| `{spec.name}[ `].*$", text, flags=re.MULTILINE)
        assert row is not None, spec.name
        cells = [cell.strip() for cell in row.group(0).split(" | ")]
        assert cells[1] == str(spec.arity), spec.name
        flags = {flag for flag, on in (("denyoom", spec.denyoom), ("no auth", spec.no_auth)) if on}
        assert {flag for flag in ("denyoom", "no auth") if flag in cells[2]} == flags, spec.name


@pytest.mark.parametrize("document", DOCS, ids=lambda path: path.name)
def test_relative_links_point_to_existing_files_and_headings(document: Path) -> None:
    text = document.read_text(encoding="utf-8")
    text = re.sub(r"```.*?```", "", text, flags=re.DOTALL)  # links in code blocks are examples
    for target in re.findall(r"\]\(([^)\s]+)\)", text):
        if re.match(r"[a-z]+:", target):
            continue  # https:, mailto:
        path_part, _, anchor = target.partition("#")
        linked = (document.parent / path_part).resolve() if path_part else document
        assert linked.exists(), f"{document.name}: {target}"
        if anchor and linked.suffix == ".md":
            assert anchor in _anchors(linked), f"{document.name}: {target}"


def _anchors(document: Path) -> set[str]:
    """GitHub-style heading anchors of a Markdown file."""
    anchors = set()
    text = re.sub(r"```.*?```", "", document.read_text(encoding="utf-8"), flags=re.DOTALL)
    for heading in re.findall(r"^#{1,6} (.+)$", text, flags=re.MULTILINE):
        slug = re.sub(r"[^\w\- ]", "", heading.strip().lower().replace("`", ""))
        anchors.add(slug.replace(" ", "-"))
    return anchors
