"""Python version floor for the hook scripts.

Every hook script calls this before its other imports. Those need Python 3.11
(`datetime.UTC`, `X | None` annotations evaluated at import), and a hook that crashes
on import counts as "allow" to Claude Code, so an old Python would turn the commit and
push gates off without a word. This file keeps to Python 3.8 syntax so it runs on the
interpreters it exists to refuse (macOS's built-in 3.9, Ubuntu 22.04's 3.10).

A gate on an old Python blocks only the commands it guards (a payload naming `commit`
or `push`), so the shell stays usable for installing a newer Python.
"""

import sys

MINIMUM = (3, 11)


def too_old():
    """True when this interpreter is older than MINIMUM."""
    return tuple(sys.version_info[:2]) < MINIMUM


def requirement(hook):
    """One line naming the requirement and the Python that ran."""
    return (
        "{}: needs Python {}.{} or newer, but ran on Python {}.{} ({}). "
        "Make `python3` run a newer Python; see SETUP.md."
    ).format(hook, MINIMUM[0], MINIMUM[1], sys.version_info[0], sys.version_info[1], sys.executable)


def enforce(hook, block, word=""):
    """Exit at once on an old Python. A gate (`block`) reads its payload from stdin and
    exits 2 with the requirement on stderr when the raw text contains `word` (exit 2
    blocks the command; the default "" matches every payload), else 0. A hook that never
    blocks exits 0 with no output.
    """
    if not too_old():
        return
    if block and word in sys.stdin.read():
        sys.stderr.write(requirement(hook) + "\n")
        sys.exit(2)
    sys.exit(0)


def import_failed(hook, word, error):
    """A gate whose imports failed (a Python built without a module it needs, or a
    missing or broken hook file): exit 2 naming the error when the payload contains
    `word`, else 0, as `enforce` does on an old Python. Left alone it would exit 1,
    which counts as "allow".
    """
    if word in sys.stdin.read():
        sys.stderr.write(
            "{}: cannot start ({}: {}). Install a full Python 3.11 or newer, or restore "
            "the hook file that the error names; see SETUP.md.\n".format(
                hook, type(error).__name__, error
            )
        )
        sys.exit(2)
    sys.exit(0)
