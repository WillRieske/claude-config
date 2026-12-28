"""Made-up term sources with the same three functions (needles, normalize, hits) as the
real one, for the private-terms and export tests.
"""

import textwrap
from pathlib import Path

# Like the real source, it uses `from __future__ import annotations` and a dataclass, which
# import only when the loader registers the module in sys.modules first (Python 3.14).
FAKE_SOURCE = textwrap.dedent(
    """
    from __future__ import annotations

    import re
    from dataclasses import dataclass


    @dataclass(frozen=True)
    class Hit:
        needle: str


    def needles(config_text):
        return frozenset(line.strip().casefold() for line in config_text.splitlines() if line.strip())


    def normalize(text):
        return " ".join(re.split(r"\\W+", text.casefold())).strip()


    def hits(text, needles):
        readable = normalize(text)
        return sorted(Hit(n).needle for n in needles if normalize(n) in readable)
    """
)

# Finds nothing, not even its own search string: a source that would pass every file.
BLIND_SOURCE = textwrap.dedent(
    """
    def needles(config_text):
        return frozenset({"blue heron"})


    def normalize(text):
        return text


    def hits(text, needles):
        return []
    """
)

# Finds only text exactly equal to a search string: it passes a canary that tries the bare
# search string, then finds nothing in running text.
EXACT_SOURCE = textwrap.dedent(
    """
    def needles(config_text):
        return frozenset({"blue heron"})


    def normalize(text):
        return text


    def hits(text, needles):
        return [n for n in needles if text == n]
    """
)

# Finds its own search string in any text, then fails on text without it.
RAISING_SOURCE = textwrap.dedent(
    """
    def needles(config_text):
        return frozenset({"blue heron"})


    def normalize(text):
        return text


    def hits(text, needles):
        if "blue heron" in text.casefold():
            return ["blue heron"]
        raise RuntimeError("the search broke")
    """
)


def write_source(
    directory: Path, needles_text: str = "blue heron\n", module: str = FAKE_SOURCE
) -> dict:
    """Write names.toml and guard.py into `directory`; return its term_sources entry."""
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "names.toml").write_text(needles_text, encoding="utf-8")
    (directory / "guard.py").write_text(module, encoding="utf-8")
    return {"config": str(directory / "names.toml"), "module": str(directory / "guard.py")}
