from __future__ import annotations

import re
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from pytest_examples import CodeExample, EvalExample, find_examples
from syncwave import Syncwave

# Snippets in docs/ that intentionally raise, need interactive input(), or depend
# on state/imports from a previous snippet rather than being standalone scripts.
_SKIP_MARKERS = (
    "input(",
    'syncwave["numbers"] = [1, 2, 3]',
    "class Broken(BaseModel):",
    "class MyDataclass:",
    "class Theme(Enum):",
    'name="anything"',
    'del syncwave["settings"]',
    "bob = customers[1]",
    "# Edit syncstores/numbers.json",
)

# Ruff's docstring-code-format turns `#> ` into `# > `, while pytest-examples
# expects `#> `. Normalize before running print checks.
_PRINT_COMMENT_RE = re.compile(r"^(\s*)# > ", re.MULTILINE)


def _is_standalone_doc_example(example: CodeExample) -> bool:
    source = example.source
    lines = source.splitlines()
    has_import = any(line.startswith(("from ", "import ")) for line in lines)
    if not has_import:
        return False
    return not any(marker in source for marker in _SKIP_MARKERS)


def _collect_examples() -> list[CodeExample]:
    examples: list[CodeExample] = []
    # All docstring examples in src/syncwave/ and README.md are standalone.
    examples.extend(find_examples("src/syncwave", "README.md"))
    # Standalone runnable examples in docs/.
    for ex in find_examples("docs/index.md", "docs/usage"):
        if _is_standalone_doc_example(ex):
            examples.append(ex)
    return examples


@pytest.mark.parametrize("example", _collect_examples(), ids=str)
def test_examples(
    example: CodeExample,
    eval_example: EvalExample,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    normalized = replace(
        example, source=_PRINT_COMMENT_RE.sub(r"\1#> ", example.source)
    )

    # Track every Syncwave created inside the example so we always close it cleanly.
    created: list[Syncwave] = []
    orig_init = Syncwave.__init__

    def tracked_init(self: Syncwave, *args: Any, **kwargs: Any) -> None:
        orig_init(self, *args, **kwargs)
        created.append(self)

    monkeypatch.setattr(Syncwave, "__init__", tracked_init)
    try:
        eval_example.run_print_check(normalized)
    finally:
        for instance in created:
            instance.close()
