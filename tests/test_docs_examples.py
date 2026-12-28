"""Every Python example on the user pages runs as shown and prints what the page says.

A YAML block on a page is a file: its first line is a comment naming it (``# fabric.yaml``),
and it is written into a fresh directory with the page's other files. A Python block runs
on its own in that directory. The ``text`` block right after it is its exact output; a
Python block with no ``text`` block after it prints nothing. Each file name must appear in a
Python block on the same page.

The parallel-link example also compares the NetGraph CLI's JSON output with the displayed fields.
Examples that use NetGraph or NetLab-Sim run where it is installed.
"""

from __future__ import annotations

import contextlib
import io
import json
import re
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PARALLEL_LINKS = "docs/parallel-links.md"
PAGES = ("README.md", "docs/language.md", "docs/results.md", PARALLEL_LINKS)
_FENCE = re.compile(r"^```([a-z]*)\n(.*?)^```$", re.MULTILINE | re.DOTALL)
_FILE = re.compile(r"# ([\w.-]+\.yaml)\n")


@dataclass(frozen=True)
class Block:
    language: str
    text: str
    line: int


@dataclass(frozen=True)
class Example:
    code: Block
    output: str


def _blocks(page: str) -> list[Block]:
    source = (ROOT / page).read_text(encoding="utf-8")
    blocks = [
        Block(match[1], match[2], source.count("\n", 0, match.start()) + 1)
        for match in _FENCE.finditer(source)
    ]
    fences = sum(1 for line in source.splitlines() if line.lstrip().startswith("```"))
    assert fences == 2 * len(blocks), f"{page}: every fence opens or closes a block at the start of a line"
    return blocks


def _files(page: str) -> dict[str, str]:
    files: dict[str, str] = {}
    for block in _blocks(page):
        if block.language == "yaml":
            name = _FILE.match(block.text)
            assert name is not None, f"{page}:{block.line}: a YAML example starts with '# <file>.yaml'"
            assert name[1] not in files, f"{page}:{block.line}: {name[1]} is written twice"
            files[name[1]] = block.text
    return files


def _examples(page: str) -> list[Example]:
    blocks = _blocks(page)
    examples: list[Example] = []
    for i, block in enumerate(blocks):
        assert block.language in ("yaml", "python", "text", "sh", "json"), (
            f"{page}:{block.line}: block of {block.language!r}"
        )
        if block.language == "text":
            assert i and blocks[i - 1].language == "python", f"{page}:{block.line}: output of no Python block"
        if block.language == "json":
            json.loads(block.text)
        if block.language == "python":
            after = blocks[i + 1] if i + 1 < len(blocks) else None
            examples.append(Example(block, after.text if after and after.language == "text" else ""))
    return examples


def _run(code: Block, page: str) -> str:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        exec(compile(code.text, f"{page}:{code.line}", "exec"), {"__name__": "__main__"})
    return out.getvalue()


@pytest.mark.parametrize("page", PAGES)
def test_every_file_is_read_by_an_example(page: str) -> None:
    code = "\n".join(example.code.text for example in _examples(page))
    unread = [name for name in _files(page) if f'"{name}"' not in code]
    assert not unread, f"{page}: no Python block reads {unread}"


@pytest.mark.parametrize(
    ("page", "index"),
    [(page, i) for page in PAGES for i in range(len(_examples(page)))],
    ids=[f"{page}:{example.code.line}" for page in PAGES for example in _examples(page)],
)
def test_example_prints_what_the_page_says(
    page: str, index: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name, text in _files(page).items():
        (tmp_path / name).write_text(text, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    example = _examples(page)[index]
    if "ngraph" in example.code.text:
        pytest.importorskip("ngraph.frontend")
    if "netlab_sim" in example.code.text:
        sim = pytest.importorskip("netlab_sim.frontend")
        if "states" not in sim.GateRequest.__dataclass_fields__:
            pytest.skip("this NetLab-Sim does not read plans in phases")
    assert _run(example.code, page) == example.output


def test_parallel_links_cli_matches_json_excerpt(tmp_path: Path) -> None:
    blocks = _blocks(PARALLEL_LINKS)
    (command,) = (block.text for block in blocks if block.language == "sh")
    (excerpt,) = (block.text for block in blocks if block.language == "json")
    name, *args = shlex.split(command)
    cli = shutil.which(name, path=str(Path(sys.executable).parent))
    if cli is None:
        pytest.skip(f"{name} is unavailable in this Python environment")
    for filename, text in _files(PARALLEL_LINKS).items():
        (tmp_path / filename).write_text(text, encoding="utf-8")
    completed = subprocess.run(
        [cli, *args], cwd=tmp_path, check=True, stdout=subprocess.PIPE, text=True, timeout=8
    )
    answer = json.loads(completed.stdout)["answers"][0]
    from netlab_model import unfold_case

    demands = unfold_case(answer, 0, 0)["demands"]
    assert {"q": answer["q"], "demands": demands} == json.loads(excerpt)
