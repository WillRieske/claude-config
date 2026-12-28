import fnmatch
import getpass
import os
import shutil
import subprocess
import sys
import time
import types
import warnings
from pathlib import Path

import pytest
import pytest_tmp_sweep as sweep_mod
from hook_state import read_json, state_dir
from process_times import ProcessState
from pytest_tmp_sweep import (
    AGE_FLOOR_SECONDS,
    LOCK_FILE,
    STATE_FILE,
    TRASH_PREFIX,
    Counts,
    Lock,
    decide,
    delete_folder,
    is_real_dir,
    kind_of,
    main,
    read_lock,
    remove_tree,
    run,
    state_record,
    sweep,
    temp_root,
)
from run_lock import FileLock

HOUR = 3600.0
windows_only = pytest.mark.skipif(os.name != "nt", reason="junctions are a Windows feature")
not_root = pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0, reason="root ignores a read-only folder, so a delete never gets stuck"
)
#: macOS has no /proc, so a live process's start time cannot be read there.
START_TIME_READABLE = os.name == "nt" or os.path.exists("/proc/self/stat")


def _dead_pid() -> int:
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait()
    return child.pid


def _folder(
    root: Path,
    name: str,
    now: float,
    lock: str | None = None,
    lock_age: float = 0.0,
    dir_age: float | None = None,
) -> Path:
    """A fake run folder with one file, an optional .lock aged `lock_age` seconds, and
    the folder itself aged `dir_age` seconds (default: as old as the lock, like a run
    that did nothing after writing it; set last: writing the lock touches it).
    """
    path = root / name
    path.mkdir(parents=True)
    (path / "data.txt").write_text("x", encoding="utf-8")
    if lock is not None:
        lock_path = path / ".lock"
        lock_path.write_text(lock, encoding="ascii")
        os.utime(lock_path, (now - lock_age, now - lock_age))
    age = lock_age if dir_age is None else dir_age
    os.utime(path, (now - age, now - age))
    return path


def _age(path: Path, now: float, seconds: float) -> None:
    """Set `path`'s mtime `seconds` before `now` (after adding entries, which touch it)."""
    os.utime(path, (now - seconds, now - seconds))


def _says(state: str, started: float | None = None):
    return lambda pid: ProcessState(state, started, None)


def _junction(link: Path, target: Path) -> None:
    subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True
    )


@pytest.mark.parametrize(
    ("name", "kind"),
    [
        ("pytest-12", "numbered"),
        ("PYTEST-7", "numbered"),
        ("pytest-current", None),
        ("pytest-12x", None),
        ("garbage-1f2e", "garbage"),
        ("GARBAGE-1f2e", "garbage"),
        ("sweep-trash-1f2e", "trash"),
        ("notes.txt", None),
    ],
)
def test_kind_of_matches_names_case_insensitively(name, kind):
    assert kind_of(name) == kind


def test_a_real_folder_is_real_and_a_plain_file_is_not(tmp_path: Path):
    (tmp_path / "pytest-5").write_text("not a folder", encoding="utf-8")
    (tmp_path / "pytest-6").mkdir()
    assert not is_real_dir(tmp_path / "pytest-5")
    assert is_real_dir(tmp_path / "pytest-6")
    assert not is_real_dir(tmp_path / "missing")


@windows_only
def test_a_junction_is_not_a_real_folder_even_though_is_symlink_says_no(tmp_path: Path):
    target = tmp_path / "outside"
    target.mkdir()
    _junction(tmp_path / "pytest-2", target)
    assert not (tmp_path / "pytest-2").is_symlink(), "the trap: is_symlink misses junctions"
    assert not is_real_dir(tmp_path / "pytest-2")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1234", Lock("pid", 1234)),
        ("", Lock("garbled")),
        ("-5", Lock("garbled")),
        ("abc", Lock("garbled")),
        ("12 ", Lock("pid", 12)),
        ("0", Lock("unreadable")),
        ("4294967296", Lock("unreadable")),
        ("123456789012", Lock("unreadable")),
        ("1" * 5000, Lock("unreadable")),  # int() itself refuses a digit string this long
    ],
)
def test_read_lock_is_strict(tmp_path: Path, text, expected):
    folder = _folder(tmp_path, "pytest-1", time.time(), lock=text)
    found = read_lock(folder)
    assert (found.kind, found.pid) == (expected.kind, expected.pid)
    assert found.mtime is not None


def test_read_lock_of_no_lock_and_of_a_lock_folder(tmp_path: Path):
    now = time.time()
    assert read_lock(_folder(tmp_path, "pytest-1", now)).kind == "none"
    odd = _folder(tmp_path, "pytest-2", now)
    (odd / ".lock").mkdir()
    assert read_lock(odd).kind == "unreadable"


def test_a_dead_lock_past_the_floor_is_removed_and_inside_it_kept(tmp_path: Path):
    now = time.time()
    old = _folder(tmp_path, "pytest-1", now, lock=str(_dead_pid()), lock_age=7 * HOUR)
    young = _folder(tmp_path, "pytest-2", now, lock=str(_dead_pid()), lock_age=1 * HOUR)
    assert decide(old, now) == "remove"
    assert decide(young, now) == "keep"
    assert AGE_FLOOR_SECONDS == 6 * HOUR


def test_a_lock_of_this_test_process_is_kept(tmp_path: Path):
    now = time.time()
    # Garbage has no age floor, so only the live-pid check can keep this folder, and
    # this is the one test that sends a real live pid through the default process_state.
    # Without a start time the pid could be a reused one, so the verdict is "unknown", which
    # also leaves the folder in place.
    mine = _folder(tmp_path, "garbage-1", now, lock=str(os.getpid()), lock_age=0.0)
    assert decide(mine, now) == ("keep" if START_TIME_READABLE else "unknown")


def test_a_young_dead_lock_with_worker_folders_left_is_kept_by_the_age_floor_alone(tmp_path: Path):
    """The mechanism is the 6 h age floor, not child detection: `decide` never looks at
    child processes or at what else is in the folder.
    """
    now = time.time()
    folder = _folder(tmp_path, "pytest-1", now, lock=str(_dead_pid()), lock_age=1 * HOUR)
    (folder / "popen-gw0").mkdir()
    assert decide(folder, now) == "keep"


def test_a_dead_garbage_lock_has_no_floor(tmp_path: Path):
    now = time.time()
    folder = _folder(tmp_path, "garbage-1", now, lock=str(_dead_pid()), lock_age=1 * HOUR)
    assert decide(folder, now) == "remove"


def test_unknown_liveness_and_an_unreadable_start_time_are_unknown(tmp_path: Path):
    now = time.time()
    folder = _folder(tmp_path, "pytest-1", now, lock="4242", lock_age=7 * HOUR)
    assert decide(folder, now, _says("unknown")) == "unknown"
    assert decide(folder, now, _says("alive", None)) == "unknown"


def test_a_reused_pid_is_dead_only_past_the_5_second_margin(tmp_path: Path):
    now = time.time()
    folder = _folder(tmp_path, "pytest-1", now, lock="4242", lock_age=7 * HOUR)
    lock_mtime = read_lock(folder).mtime
    assert decide(folder, now, _says("alive", lock_mtime + 6)) == "remove"
    assert decide(folder, now, _says("alive", lock_mtime + 2)) == "keep"
    assert decide(folder, now, _says("alive", lock_mtime - 60)) == "keep"


def test_unreadable_locks_keep_the_folder(tmp_path: Path):
    now = time.time()
    for n, text in enumerate(("0", "4294967296")):
        folder = _folder(tmp_path, f"pytest-{n}", now, lock=text, lock_age=30 * 24 * HOUR)
        assert decide(folder, now, _says("dead")) == "keep"
    odd = _folder(tmp_path, "pytest-9", now)
    (odd / ".lock").mkdir()
    assert decide(odd, now, _says("dead")) == "keep"


@pytest.mark.parametrize("text", ["", "-5", "not-a-pid"])
def test_an_empty_or_garbled_lock_is_dead_after_a_day(tmp_path: Path, text):
    now = time.time()
    # 23 h is past the 6 h age floor, so only the 1-day rule keeps it.
    mid = _folder(tmp_path, "pytest-1", now, lock=text, lock_age=23 * HOUR)
    old = _folder(tmp_path, "pytest-2", now, lock=text, lock_age=25 * HOUR)
    garbage_mid = _folder(tmp_path, "garbage-3", now, lock=text, lock_age=23 * HOUR)
    garbage_old = _folder(tmp_path, "garbage-4", now, lock=text, lock_age=25 * HOUR)
    assert decide(mid, now) == "keep"
    assert decide(old, now) == "remove"
    assert decide(garbage_mid, now) == "keep"
    assert decide(garbage_old, now) == "remove"


def test_trash_is_always_removed_and_unrelated_names_always_kept(tmp_path: Path):
    now = time.time()
    trash = _folder(tmp_path, "sweep-trash-1", now, lock=str(os.getpid()))
    other = _folder(tmp_path, "notes", now, lock=str(_dead_pid()), lock_age=30 * 24 * HOUR)
    assert decide(trash, now) == "remove"
    assert decide(other, now) == "keep"


def test_lockless_garbage_waits_an_hour_and_lockless_runs_are_never_touched(tmp_path: Path):
    now = time.time()
    fresh = _folder(tmp_path, "garbage-1", now, dir_age=59 * 60)
    stale = _folder(tmp_path, "garbage-2", now, dir_age=61 * 60)
    finished = _folder(tmp_path, "pytest-3", now, dir_age=30 * 24 * HOUR)
    assert decide(fresh, now) == "keep"
    assert decide(stale, now) == "remove"
    assert decide(finished, now) == "keep"


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


def test_remove_tree_removes_read_only_files_and_folders(tmp_path: Path):
    tree = tmp_path / "t"
    (tree / "objects" / "ab").mkdir(parents=True)
    loose = tree / "objects" / "ab" / "cdef"
    loose.write_text("x", encoding="utf-8")
    os.chmod(loose, 0o444)
    os.chmod(tree / "objects" / "ab", 0o555)
    assert remove_tree(tree)
    assert not tree.exists()


def test_a_dead_folder_holding_a_real_git_repo_is_fully_removed(tmp_path: Path):
    now = time.time()
    root = tmp_path / "root"
    folder = _folder(root, "pytest-1", now, lock=str(_dead_pid()), lock_age=7 * HOUR)
    repo = folder / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(
        repo,
        "-c",
        "user.email=t@example.invalid",
        "-c",
        "user.name=T",
        "commit",
        "-q",
        "--allow-empty",
        "-m",
        "init",
    )
    _age(folder, now, 7 * HOUR)
    counts = sweep(root, now)
    assert counts.removed == 1 and counts.unfinished == 0
    assert os.listdir(root) == []


@not_root
def test_an_unfinished_delete_is_counted_and_finished_by_the_next_scan(tmp_path: Path, monkeypatch):
    now = time.time()
    root = tmp_path / "root"
    folder = _folder(root, "pytest-1", now, lock=str(_dead_pid()), lock_age=7 * HOUR)
    stuck = folder / "stuck.txt"
    stuck.write_text("x", encoding="utf-8")
    os.chmod(stuck, 0o444)
    _age(folder, now, 7 * HOUR)
    if os.name != "nt":
        os.chmod(folder, 0o555)  # off Windows a file's own mode never blocks unlink
    real_make_writable = sweep_mod._make_writable
    monkeypatch.setattr(sweep_mod, "_make_writable", lambda path: None)
    first = sweep(root, now)
    assert first.unfinished == 1 and first.removed == 0
    [left] = os.listdir(root)
    assert left.startswith(TRASH_PREFIX)
    # Not monkeypatch.undo(): that would also undo the conftest fixtures' patches.
    monkeypatch.setattr(sweep_mod, "_make_writable", real_make_writable)
    second = sweep(root, now)
    assert second.removed == 1
    assert os.listdir(root) == []


def test_a_leftover_trash_folder_is_deleted_without_any_lock_check(tmp_path: Path):
    now = time.time()
    root = tmp_path / "root"
    _folder(root, TRASH_PREFIX + "old", now, lock=str(os.getpid()), lock_age=0.0)
    assert sweep(root, now).removed == 1
    assert os.listdir(root) == []


def test_the_trash_prefix_never_matches_pytests_garbage_glob():
    name = TRASH_PREFIX + "1f2e"
    assert not fnmatch.fnmatch(name, "garbage-*")
    assert not fnmatch.fnmatchcase(name.lower(), "garbage-*")


def test_pytests_own_cleanup_leaves_trash_folders_alone(tmp_path: Path):
    # A private pytest API; the check is worth the brittleness.
    from _pytest.pathlib import cleanup_numbered_dir

    root = tmp_path / "root"
    for name in (TRASH_PREFIX + "abc", "garbage-abc"):
        (root / name).mkdir(parents=True)
    cleanup_numbered_dir(root, "pytest-", 3, time.time() + 10)
    assert os.listdir(root) == [TRASH_PREFIX + "abc"]  # the garbage folder is the control


def test_remove_tree_also_works_through_the_python_3_11_onerror_path(tmp_path: Path, monkeypatch):
    tree = tmp_path / "t"
    tree.mkdir()
    (tree / "f").write_text("x", encoding="utf-8")
    os.chmod(tree / "f", 0o444)
    monkeypatch.setattr(sweep_mod, "sys", types.SimpleNamespace(version_info=(3, 11, 0)))
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)  # `onerror=` is deprecated from 3.12
        assert remove_tree(tree)


def test_the_error_handler_ignores_a_failed_directory_open_instead_of_raising(tmp_path: Path):
    """POSIX's fd-based rmtree can report a failed open as handler(os.open, path, ...);
    retrying that with `os.open(path)` would raise TypeError and abort the scan.
    """
    assert sweep_mod._retry_writable(os.open, str(tmp_path), PermissionError()) is None


def test_the_error_handler_still_retries_a_failed_unlink(tmp_path: Path):
    stuck = tmp_path / "stuck.txt"
    stuck.write_text("x", encoding="utf-8")
    os.chmod(stuck, 0o444)
    sweep_mod._retry_writable(os.unlink, str(stuck), PermissionError())
    assert not stuck.exists()


def test_make_writable_leaves_a_symlinks_target_alone(tmp_path: Path):
    target = tmp_path / "outside.txt"
    target.write_text("x", encoding="utf-8")
    os.chmod(target, 0o444)
    link = tmp_path / "link"
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation is not permitted here")
    before = os.stat(target).st_mode
    sweep_mod._make_writable(str(link))
    assert os.stat(target).st_mode == before


def test_a_failed_rename_leaves_the_folder_untouched_and_counts_skipped(
    tmp_path: Path, monkeypatch
):
    now = time.time()
    root = tmp_path / "root"
    folder = _folder(root, "pytest-1", now, lock=str(_dead_pid()), lock_age=7 * HOUR)

    def refuse(src, dst):
        raise PermissionError("in use")

    monkeypatch.setattr(os, "rename", refuse)
    counts = sweep(root, now)
    assert counts.skipped == 1 and counts.removed == 0
    assert (folder / "data.txt").exists() and (folder / ".lock").exists()


def test_a_plain_file_named_like_a_run_is_skipped(tmp_path: Path):
    now = time.time()
    root = tmp_path / "root"
    root.mkdir()
    (root / "pytest-5").write_text("not a folder", encoding="utf-8")
    counts = sweep(root, now)
    assert counts.skipped == 1
    assert (root / "pytest-5").read_text(encoding="utf-8") == "not a folder"


@windows_only
def test_a_junction_out_of_the_root_is_skipped_and_its_target_untouched(tmp_path: Path):
    now = time.time()
    root = tmp_path / "root"
    root.mkdir()
    target = _folder(tmp_path, "outside", now, lock=str(_dead_pid()), lock_age=7 * HOUR)
    _junction(root / "pytest-2", target)
    counts = sweep(root, now)
    assert counts.skipped == 1 and counts.removed == 0
    assert (target / ".lock").exists() and (target / "data.txt").exists()
    assert not any(name.startswith(TRASH_PREFIX) for name in os.listdir(root))


def test_names_match_case_insensitively(tmp_path: Path):
    now = time.time()
    root = tmp_path / "root"
    _folder(root, "PYTEST-7", now, lock=str(_dead_pid()), lock_age=7 * HOUR)
    assert sweep(root, now).removed == 1


def test_each_folder_is_decided_when_reached_not_from_the_listing(tmp_path: Path, monkeypatch):
    """Pytest numbers the next run max + 1, so a new run can reuse the name of a dead
    folder while the sweep works on an earlier one. The sweep must read the lock then.
    """
    now = time.time()
    root = tmp_path / "root"
    _folder(root, "pytest-1", now, lock=str(_dead_pid()), lock_age=7 * HOUR)
    last = _folder(root, "pytest-5", now, lock=str(_dead_pid()), lock_age=7 * HOUR)
    real_remove = sweep_mod.remove_tree

    def remove_then_new_run(path: Path, errors=None) -> bool:
        gone = real_remove(path, errors)
        if last.exists():  # a new run takes the name while the first delete runs
            real_remove(last)
            last.mkdir()
            (last / ".lock").write_text(str(os.getpid()), encoding="ascii")
        return gone

    monkeypatch.setattr(sweep_mod, "remove_tree", remove_then_new_run)
    counts = sweep(root, now)
    assert counts.removed == 1
    assert (last / ".lock").read_text(encoding="ascii") == str(os.getpid()), (
        "the new run's folder survives"
    )


def test_unknown_liveness_is_counted(tmp_path: Path):
    now = time.time()
    root = tmp_path / "root"
    folder = _folder(root, "pytest-1", now, lock="4242", lock_age=7 * HOUR)
    counts = sweep(root, now, _says("unknown"))
    assert counts.kept_unknown == 1 and counts.removed == 0
    assert folder.exists()


def test_delete_folder_removes_a_plain_folder_and_skips_a_missing_one(tmp_path: Path):
    plain = tmp_path / "pytest-1"
    plain.mkdir()
    assert delete_folder(plain) == "removed"
    assert os.listdir(tmp_path) == []
    missing = tmp_path / "pytest-2"
    assert delete_folder(missing) == "skipped"


@not_root
def test_a_leftover_trash_folder_that_cannot_be_deleted_is_counted_unfinished(
    tmp_path: Path, monkeypatch
):
    now = time.time()
    root = tmp_path / "root"
    folder = _folder(root, TRASH_PREFIX + "stuck", now)
    os.chmod(folder / "data.txt", 0o444)
    monkeypatch.setattr(sweep_mod, "_make_writable", lambda path: None)
    if os.name != "nt":
        os.chmod(folder, 0o555)
    counts = sweep(root, now)
    assert counts.unfinished == 1 and counts.removed == 0
    assert folder.exists()
    # Leave nothing read-only behind for pytest's own cleanup of tmp_path.
    os.chmod(folder / "data.txt", 0o644)
    if os.name != "nt":
        os.chmod(folder, 0o755)


def test_a_dead_garbage_folder_is_removed_through_the_scan(tmp_path: Path):
    now = time.time()
    root = tmp_path / "root"
    _folder(root, "garbage-1f2e", now, lock=str(_dead_pid()), lock_age=2 * HOUR)
    assert sweep(root, now).removed == 1
    assert os.listdir(root) == []


def test_sweep_raises_oserror_when_the_root_cannot_be_listed(tmp_path: Path):
    with pytest.raises(OSError):
        sweep(tmp_path / "missing", time.time())


def test_unrelated_names_are_left_alone_and_only_matching_names_are_scanned(tmp_path: Path):
    now = time.time()
    root = tmp_path / "root"
    _folder(root, "pytest-3", now, dir_age=30 * 24 * HOUR)  # a finished run: no lock
    _folder(root, "pytest-current", now)
    (root / "notes.txt").write_text("keep", encoding="utf-8")
    counts = sweep(root, now)
    assert counts.scanned == 1 and counts.removed == 0
    assert sorted(os.listdir(root)) == ["notes.txt", "pytest-3", "pytest-current"]


def test_run_scans_and_writes_the_state_file(tmp_path: Path):
    now = time.time()
    root, state = tmp_path / "root", tmp_path / "state"
    _folder(root, "pytest-1", now, lock=str(_dead_pid()), lock_age=7 * HOUR)
    assert run(state, root, now) == "ran"
    record = read_json(state / STATE_FILE)
    assert record["last_ok"] == now and record["removed"] == 1 and record["scanned"] == 1
    assert record["root_missing"] is False
    assert record["stuck_since"] is None and record["unknown_since"] is None
    assert not list(state.glob("*.tmp")), "written atomically: no temp file left"


def test_a_second_run_within_the_hour_does_not_scan(tmp_path: Path):
    now = time.time()
    root, state = tmp_path / "root", tmp_path / "state"
    root.mkdir()
    assert run(state, root, now) == "ran"
    later = _folder(root, "pytest-1", now, lock=str(_dead_pid()), lock_age=7 * HOUR)
    assert run(state, root, now + 59 * 60) == "recent"
    assert later.exists()
    assert run(state, root, now + 61 * 60) == "ran"
    assert not later.exists()


def test_a_last_ok_in_the_future_counts_as_stale(tmp_path: Path):
    now = time.time()
    root, state = tmp_path / "root", tmp_path / "state"
    root.mkdir()
    assert run(state, root, now + 86400) == "ran"
    assert run(state, root, now) == "ran", "a clock correction must not stop sweeps for a day"


def test_a_sweep_that_finds_the_lock_held_exits_at_once(tmp_path: Path):
    root, state = tmp_path / "root", tmp_path / "state"
    root.mkdir()
    other = FileLock(state / LOCK_FILE)
    assert other.try_acquire()
    try:
        assert run(state, root, time.time()) == "busy"
    finally:
        other.release()
    assert read_json(state / STATE_FILE) is None


def test_a_missing_root_is_recorded(tmp_path: Path):
    state = tmp_path / "state"
    assert run(state, tmp_path / "absent", time.time()) == "root-missing"
    assert read_json(state / STATE_FILE)["root_missing"] is True


def test_a_root_that_vanishes_keeps_the_earlier_record(tmp_path: Path):
    now = time.time()
    root, state = tmp_path / "root", tmp_path / "state"
    root.mkdir()
    assert run(state, root, now) == "ran"
    shutil.rmtree(root)
    assert run(state, root, now + 2 * HOUR) == "root-missing"
    record = read_json(state / STATE_FILE)
    assert record["root_missing"] is True and record["last_ok"] == now


def test_a_state_file_that_is_not_an_object_is_replaced_by_the_next_scan(tmp_path: Path):
    root, state = tmp_path / "root", tmp_path / "state"
    root.mkdir()
    state.mkdir()
    (state / STATE_FILE).write_text("[]", encoding="utf-8")
    assert run(state, root, time.time()) == "ran"
    assert isinstance(read_json(state / STATE_FILE), dict)


def test_a_scan_that_raises_writes_no_state_file(tmp_path: Path, monkeypatch):
    root, state = tmp_path / "root", tmp_path / "state"
    root.mkdir()

    def broken(root, now, state_of=None):
        raise OSError("listing failed")

    monkeypatch.setattr(sweep_mod, "sweep", broken)
    with pytest.raises(OSError):
        run(state, root, time.time())
    assert read_json(state / STATE_FILE) is None
    probe = FileLock(state / LOCK_FILE)
    assert probe.try_acquire(), "the lock is released"
    probe.release()


def test_stuck_since_and_unknown_since_keep_their_first_time_and_clear():
    first = state_record({}, Counts(unfinished=1, kept_unknown=1), 100.0)
    assert first["stuck_since"] == 100.0 and first["unknown_since"] == 100.0
    second = state_record(first, Counts(skipped=1, kept_unknown=2), 200.0)
    assert second["stuck_since"] == 100.0 and second["unknown_since"] == 100.0
    third = state_record(second, Counts(), 300.0)
    assert third["stuck_since"] is None and third["unknown_since"] is None
    assert third["last_ok"] == 300.0


def test_state_record_copies_each_count_into_its_own_field():
    counts = Counts(scanned=5, removed=1, unfinished=2, skipped=3, kept_unknown=4)
    assert state_record({}, counts, 100.0) == {
        "last_ok": 100.0,
        "scanned": 5,
        "removed": 1,
        "unfinished": 2,
        "skipped": 3,
        "kept_unknown": 4,
        "root_missing": False,
        "stuck_since": 100.0,
        "unknown_since": 100.0,
        "last_error": None,
    }


def test_temp_root_follows_pytest(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("PYTEST_DEBUG_TEMPROOT", str(tmp_path))
    monkeypatch.setattr(getpass, "getuser", lambda: "alice")
    assert temp_root() == tmp_path.resolve() / "pytest-of-alice"

    def no_user():
        raise OSError("no user")

    monkeypatch.setattr(getpass, "getuser", no_user)
    assert temp_root() == tmp_path.resolve() / "pytest-of-unknown"


def test_main_sweeps_the_root_pytest_would_use_and_says_what_happened(tmp_path: Path, monkeypatch, capsys):
    now = time.time()
    monkeypatch.setenv("PYTEST_DEBUG_TEMPROOT", str(tmp_path))
    monkeypatch.setattr(getpass, "getuser", lambda: "alice")
    monkeypatch.setattr(sweep_mod, "_lower_priority", lambda: None)  # never renice the test worker
    dead = _folder(tmp_path / "pytest-of-alice", "pytest-1", now, lock=str(_dead_pid()), lock_age=7 * HOUR)
    assert main() == 0
    assert not dead.exists()
    assert read_json(state_dir() / STATE_FILE)["removed"] == 1
    assert "pytest_tmp_sweep: ran" in capsys.readouterr().out
    assert main() == 0, "a second run inside the hour does nothing, and says so"
    assert "pytest_tmp_sweep: recent" in capsys.readouterr().out
@windows_only
def test_a_junction_nested_inside_a_dead_folder_is_removed_but_its_target_untouched(tmp_path: Path):
    now = time.time()
    root = tmp_path / "root"
    outside = tmp_path / "outside"
    outside.mkdir()
    kept = outside / "keep.txt"
    kept.write_text("x", encoding="utf-8")
    os.chmod(kept, 0o444)  # read-only, so a handler that followed the link would also chmod it
    folder = _folder(root, "pytest-1", now, lock=str(_dead_pid()), lock_age=7 * HOUR)
    (folder / "sub").mkdir()
    _junction(folder / "sub" / "j", outside)
    _age(folder, now, 7 * HOUR)
    try:
        counts = sweep(root, now)
        assert counts.removed == 1 and counts.unfinished == 0
        assert os.listdir(root) == []
        assert kept.read_text(encoding="utf-8") == "x"
        assert not os.access(kept, os.W_OK), "the junction's target was never made writable"
    finally:
        os.chmod(kept, 0o644)


def test_a_symlink_nested_inside_a_dead_folder_is_removed_but_its_target_untouched(tmp_path: Path):
    now = time.time()
    root = tmp_path / "root"
    outside = tmp_path / "outside"
    outside.mkdir()
    kept = outside / "keep.txt"
    kept.write_text("x", encoding="utf-8")
    folder = _folder(root, "pytest-1", now, lock=str(_dead_pid()), lock_age=7 * HOUR)
    try:
        (folder / "link").symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation is not permitted here")
    _age(folder, now, 7 * HOUR)
    assert sweep(root, now).removed == 1
    assert os.listdir(root) == []
    assert kept.read_text(encoding="utf-8") == "x"


@windows_only
def test_a_trash_named_junction_is_unlinked_and_its_target_untouched(tmp_path: Path):
    now = time.time()
    root = tmp_path / "root"
    root.mkdir()
    target = _folder(tmp_path, "outside", now)
    _junction(root / (TRASH_PREFIX + "x"), target)
    counts = sweep(root, now)
    assert counts.removed == 1 and counts.skipped == 0
    assert os.listdir(root) == []
    assert (target / "data.txt").exists()


def test_a_trash_named_file_is_removed(tmp_path: Path):
    root = tmp_path / "root"
    root.mkdir()
    (root / (TRASH_PREFIX + "x")).write_text("x", encoding="utf-8")
    assert sweep(root, time.time()).removed == 1
    assert os.listdir(root) == []


def test_the_error_handler_never_touches_the_folder_holding_the_tree(tmp_path: Path, monkeypatch):
    top = tmp_path / "trash"
    top.mkdir()
    touched = []
    monkeypatch.setattr(sweep_mod, "_make_writable", touched.append)

    def still_refused(path):
        raise PermissionError("still in use")

    errors = []
    sweep_mod._retry_writable(
        still_refused,
        str(top),
        PermissionError("in use"),
        top=os.path.normcase(os.path.abspath(top)),
        errors=errors,
    )
    assert touched == [], "a func other than unlink/rmdir is never retried"
    sweep_mod._retry_writable(
        os.rmdir,
        str(top / "missing"),
        PermissionError("in use"),
        top=os.path.normcase(os.path.abspath(top)),
        errors=errors,
    )
    assert touched == [str(top / "missing"), str(top)], (
        "an entry inside the tree: itself and its folder"
    )
    touched.clear()
    monkeypatch.setattr(os, "rmdir", still_refused)
    sweep_mod._retry_writable(
        os.rmdir,
        str(top),
        PermissionError("in use"),
        top=os.path.normcase(os.path.abspath(top)),
        errors=errors,
    )
    assert touched == [str(top)], "the tree's own folder, never the temp root above it"
    assert any("still in use" in e for e in errors)


def test_a_failed_rename_is_recorded_as_the_scans_first_error(tmp_path: Path, monkeypatch):
    now = time.time()
    root, state = tmp_path / "root", tmp_path / "state"
    _folder(root, "pytest-1", now, lock=str(_dead_pid()), lock_age=7 * HOUR)

    def refuse(src, dst):
        raise PermissionError("in use")

    monkeypatch.setattr(os, "rename", refuse)
    assert run(state, root, now) == "ran"
    record = read_json(state / STATE_FILE)
    assert record["skipped"] == 1
    assert record["last_error"].startswith("rename ") and "in use" in record["last_error"]


@not_root
def test_an_unfinished_delete_records_why(tmp_path: Path, monkeypatch):
    now = time.time()
    root = tmp_path / "root"
    folder = _folder(root, TRASH_PREFIX + "stuck", now)
    os.chmod(folder / "data.txt", 0o444)
    monkeypatch.setattr(sweep_mod, "_make_writable", lambda path: None)
    if os.name != "nt":
        os.chmod(folder, 0o555)
    try:
        counts = sweep(root, now)
        assert counts.unfinished == 1 and counts.first_error is not None
    finally:
        os.chmod(folder / "data.txt", 0o644)
        if os.name != "nt":
            os.chmod(folder, 0o755)


@pytest.mark.parametrize("name", ["pyteſt-1", "pytest-١", "garbagé-1", "ſweep-trash-1"])
def test_kind_of_ignores_names_with_non_ascii_characters(name):
    assert kind_of(name) is None


@pytest.mark.parametrize(
    ("raw", "kind", "pid"),
    [
        (b"+12", "garbled", None),
        (b" 12", "pid", 12),
        (b"12\n", "pid", 12),
        (b"\r\n12\r\n", "pid", 12),
        (b"\xef\xbb\xbf12", "pid", 12),
        ("١٢".encode(), "garbled", None),  # Arabic-Indic digits: str.isdigit says yes
        (b"1 2", "garbled", None),
        (b"\xff\xfe", "garbled", None),
    ],
)
def test_read_lock_strips_a_bom_and_whitespace_but_nothing_else(tmp_path: Path, raw, kind, pid):
    folder = tmp_path / "pytest-1"
    folder.mkdir()
    (folder / ".lock").write_bytes(raw)
    found = read_lock(folder)
    assert (found.kind, found.pid) == (kind, pid)


def test_a_lock_or_folder_dated_in_the_future_is_kept(tmp_path: Path):
    now = time.time()
    garbled = _folder(tmp_path, "pytest-1", now, lock="x", lock_age=-30 * 24 * HOUR)
    dead = _folder(tmp_path, "pytest-2", now, lock=str(_dead_pid()), lock_age=-HOUR)
    assert decide(garbled, now) == "keep"
    assert decide(dead, now) == "keep"


def test_the_age_floor_also_counts_from_the_folders_last_change(tmp_path: Path):
    """A run that lived longer than the floor and was killed a minute ago has an old
    lock, but its tests made their tmp_path folders inside the run folder until then.
    """
    now = time.time()
    recent = _folder(
        tmp_path, "pytest-1", now, lock=str(_dead_pid()), lock_age=7 * HOUR, dir_age=60
    )
    idle = _folder(
        tmp_path, "pytest-2", now, lock=str(_dead_pid()), lock_age=7 * HOUR, dir_age=7 * HOUR
    )
    garbage = _folder(
        tmp_path, "garbage-3", now, lock=str(_dead_pid()), lock_age=7 * HOUR, dir_age=60
    )
    assert decide(recent, now) == "keep"
    assert decide(idle, now) == "remove"
    assert decide(garbage, now) == "remove", "garbage has no age floor at all"


def test_a_symlink_is_not_a_real_folder(tmp_path: Path):
    target = tmp_path / "outside"
    target.mkdir()
    link = tmp_path / "pytest-1"
    try:
        link.symlink_to(target, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation is not permitted here")
    assert not is_real_dir(link)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (100, 100.0),
        (1.5, 1.5),
        (True, None),
        ("100", None),
        (None, None),
        ([], None),
        (float("nan"), None),
        (float("inf"), None),
        (1 << 1330, None),
    ],
)
def test_state_number_accepts_only_finite_numbers(value, expected):
    assert sweep_mod.state_number(value) == expected


@pytest.mark.parametrize(
    "text",
    [
        '{"last_ok": 1' + "0" * 400 + "}",
        '{"last_ok": NaN}',
        '{"last_ok": Infinity}',
        '{"last_ok": true}',
        '{"last_ok": "x"}',
    ],
)
def test_an_unusable_last_ok_counts_as_stale(tmp_path: Path, text):
    root, state = tmp_path / "root", tmp_path / "state"
    root.mkdir()
    state.mkdir()
    (state / STATE_FILE).write_text(text, encoding="utf-8")
    assert run(state, root, time.time()) == "ran"
    assert run(state, root, time.time()) == "recent", "the new record is usable"


def test_unusable_stuck_and_unknown_times_restart_at_this_scan():
    previous = {"stuck_since": 1 << 1330, "unknown_since": float("nan")}
    record = state_record(previous, Counts(skipped=1, kept_unknown=1), 100.0)
    assert record["stuck_since"] == 100.0 and record["unknown_since"] == 100.0


def test_the_hourly_limit_ends_exactly_at_an_hour(tmp_path: Path):
    now = time.time()
    root, state = tmp_path / "root", tmp_path / "state"
    root.mkdir()
    assert run(state, root, now) == "ran"
    assert run(state, root, now + HOUR - 1) == "recent"
    assert run(state, root, now + HOUR) == "ran"


def test_a_failed_state_write_raises_and_releases_the_lock(tmp_path: Path, monkeypatch):
    root, state = tmp_path / "root", tmp_path / "state"
    root.mkdir()

    def refuse(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(sweep_mod, "write_json_atomic", refuse)
    with pytest.raises(OSError):
        run(state, root, time.time())
    probe = FileLock(state / LOCK_FILE)
    assert probe.try_acquire(), "the lock is released"
    probe.release()


def test_main_says_busy_and_root_missing(tmp_path: Path, monkeypatch, capsys):
    monkeypatch.setenv("PYTEST_DEBUG_TEMPROOT", str(tmp_path))
    monkeypatch.setattr(getpass, "getuser", lambda: "alice")
    monkeypatch.setattr(sweep_mod, "_lower_priority", lambda: None)
    assert main() == 0
    assert "pytest_tmp_sweep: root-missing" in capsys.readouterr().out
    other = FileLock(state_dir() / LOCK_FILE)
    assert other.try_acquire()
    try:
        assert main() == 0
        assert "pytest_tmp_sweep: busy" in capsys.readouterr().out
    finally:
        other.release()


def test_a_sweep_that_raises_is_recorded_for_the_doctor_and_exits_1(monkeypatch, capsys):
    from heartbeat import heartbeat_path, read_heartbeat

    def broken(*args, **kwargs):
        raise OSError("listing failed")

    monkeypatch.setattr(sweep_mod, "run", broken)
    monkeypatch.setattr(sweep_mod, "_lower_priority", lambda: None)
    assert main() == 1
    assert "listing failed" in capsys.readouterr().err, "a hand run still sees the traceback"
    [event] = read_heartbeat(heartbeat_path("commit_gate"))["events"]
    assert event["kind"] == "tmp-sweep-failed" and "listing failed" in event["error"]


def test_temp_root_is_the_folder_this_pytest_run_uses(tmp_path_factory):
    base = tmp_path_factory.getbasetemp().resolve()
    owner = next((p for p in (base, *base.parents) if p.name.startswith("pytest-of-")), None)
    if owner is None:
        pytest.skip("this run uses --basetemp, not pytest-of-<user>")
    assert temp_root() == owner
def _read_only_link(link: Path) -> None:
    """Set a junction's own read-only attribute, not its target's."""
    subprocess.run(["attrib", "+R", "/L", str(link)], check=True, capture_output=True)


def _clear_read_only_link(link: Path) -> None:
    subprocess.run(["attrib", "-R", "/L", str(link)], capture_output=True)


chmod_no_follow = pytest.mark.skipif(
    not sweep_mod._CHMOD_NO_FOLLOW, reason="chmod cannot change a link itself on this Python"
)


@windows_only
@chmod_no_follow
def test_a_read_only_junction_inside_a_dead_folder_is_removed_and_its_target_untouched(
    tmp_path: Path,
):
    now = time.time()
    root = tmp_path / "root"
    outside = tmp_path / "outside"
    outside.mkdir()
    kept = outside / "keep.txt"
    kept.write_text("x", encoding="utf-8")
    os.chmod(kept, 0o444)
    folder = _folder(root, "pytest-1", now, lock=str(_dead_pid()), lock_age=7 * HOUR)
    link = folder / "sub" / "j"
    link.parent.mkdir()
    _junction(link, outside)
    _read_only_link(link)
    _age(folder, now, 7 * HOUR)
    try:
        counts = sweep(root, now)
        assert counts.removed == 1 and counts.unfinished == 0
        assert os.listdir(root) == []
        assert kept.read_text(encoding="utf-8") == "x" and not os.access(kept, os.W_OK)
    finally:
        os.chmod(kept, 0o644)


@windows_only
@chmod_no_follow
def test_a_read_only_trash_named_junction_is_removed_and_its_target_untouched(tmp_path: Path):
    now = time.time()
    root = tmp_path / "root"
    root.mkdir()
    target = _folder(tmp_path, "outside", now)
    link = root / (TRASH_PREFIX + "x")
    _junction(link, target)
    _read_only_link(link)
    counts = sweep(root, now)
    assert counts.removed == 1 and counts.skipped == 0
    assert os.listdir(root) == []
    assert (target / "data.txt").exists()


@windows_only
def test_make_writable_changes_a_junction_only_without_following_it(tmp_path: Path, monkeypatch):
    target = tmp_path / "outside"
    target.mkdir()
    link = tmp_path / "j"
    _junction(link, target)
    calls = []
    monkeypatch.setattr(os, "chmod", lambda path, mode, **kwargs: calls.append((str(path), kwargs)))
    sweep_mod._make_writable(str(link))
    assert all(kwargs.get("follow_symlinks") is False for _, kwargs in calls), calls
    assert all(path == str(link) for path, _ in calls), "the target is never chmodded"
    monkeypatch.setattr(sweep_mod, "_CHMOD_NO_FOLLOW", False)
    calls.clear()
    sweep_mod._make_writable(str(link))
    assert calls == [], "where chmod would follow the link, the link is skipped"


def test_a_trash_entry_that_cannot_be_removed_is_skipped_and_recorded(tmp_path: Path, monkeypatch):
    root = tmp_path / "root"
    root.mkdir()
    entry = root / (TRASH_PREFIX + "x")
    entry.write_text("x", encoding="utf-8")

    def refuse(path, *args, **kwargs):
        raise PermissionError("in use")

    monkeypatch.setattr(os, "unlink", refuse)
    monkeypatch.setattr(os, "rmdir", refuse)
    counts = sweep(root, time.time())
    assert counts.removed == 0 and counts.skipped == 1
    assert (
        counts.first_error.startswith("trash link not removable: ")
        and "in use" in counts.first_error
    )
    assert entry.exists()


@pytest.mark.parametrize(("version", "keyword"), [((3, 11, 0), "onerror"), ((3, 12, 0), "onexc")])
def test_remove_tree_passes_the_error_handler_keyword_its_python_has(
    tmp_path: Path, monkeypatch, version, keyword
):
    seen = []
    monkeypatch.setattr(sweep_mod, "sys", types.SimpleNamespace(version_info=version))
    monkeypatch.setattr(
        sweep_mod.shutil, "rmtree", lambda path, **kwargs: seen.append(sorted(kwargs))
    )
    remove_tree(tmp_path / "t")
    assert seen == [[keyword]]


def test_first_error_is_the_scans_first_failure_not_its_last(tmp_path: Path, monkeypatch):
    now = time.time()
    root = tmp_path / "root"
    for name in ("pytest-1", "pytest-2"):
        _folder(root, name, now, lock=str(_dead_pid()), lock_age=7 * HOUR)

    def refuse(src, dst):
        raise PermissionError(f"in use: {Path(src).name}")

    monkeypatch.setattr(os, "rename", refuse)
    counts = sweep(root, now)
    assert counts.skipped == 2
    assert "in use: pytest-1" in counts.first_error


@pytest.mark.parametrize("name", ["garbage-é1", "sweep-trash-é1", "pytest-1é"])
def test_kind_of_ignores_non_ascii_after_a_valid_prefix(name):
    assert kind_of(name) is None


def test_the_age_floor_also_counts_from_the_lock(tmp_path: Path):
    """The other half of the floor: a folder whose mtime was set back (a copy that keeps
    timestamps) is still kept while its lock is young.
    """
    now = time.time()
    folder = _folder(
        tmp_path, "pytest-1", now, lock=str(_dead_pid()), lock_age=1 * HOUR, dir_age=7 * HOUR
    )
    assert decide(folder, now) == "keep"


def test_each_time_limit_keeps_the_folder_at_exactly_the_limit(tmp_path: Path):
    """ "Older than" is strict: at exactly each limit the folder is still kept."""
    now = time.time()
    floor = _folder(tmp_path, "pytest-1", now, lock=str(_dead_pid()), lock_age=7 * HOUR)
    floor_mtime = read_lock(floor).mtime
    assert decide(floor, floor_mtime + AGE_FLOOR_SECONDS) == "keep"
    assert decide(floor, floor_mtime + AGE_FLOOR_SECONDS + 1) == "remove"

    reused = _folder(tmp_path, "pytest-2", now, lock="4242", lock_age=7 * HOUR)
    reused_mtime = read_lock(reused).mtime
    margin = sweep_mod.REUSE_MARGIN_SECONDS
    assert decide(reused, now, _says("alive", reused_mtime + margin)) == "keep"
    assert decide(reused, now, _says("alive", reused_mtime + margin + 0.5)) == "remove"

    garbled = _folder(tmp_path, "pytest-3", now, lock="x", lock_age=30 * 24 * HOUR)
    garbled_mtime = read_lock(garbled).mtime
    assert decide(garbled, garbled_mtime + sweep_mod.GARBLED_LOCK_SECONDS) == "keep"
    assert decide(garbled, garbled_mtime + sweep_mod.GARBLED_LOCK_SECONDS + 1) == "remove"

    lockless = _folder(tmp_path, "garbage-4", now)
    lockless_mtime = os.lstat(lockless).st_mtime
    assert decide(lockless, lockless_mtime + sweep_mod.GARBAGE_WAIT_SECONDS) == "keep"
    assert decide(lockless, lockless_mtime + sweep_mod.GARBAGE_WAIT_SECONDS + 1) == "remove"


def test_the_largest_pid_a_lock_can_hold_is_a_pid(tmp_path: Path):
    folder = _folder(tmp_path, "pytest-1", time.time(), lock="4294967295")
    assert read_lock(folder) == Lock("pid", 4294967295, read_lock(folder).mtime)


@windows_only
def test_a_lock_that_is_a_junction_is_unreadable_and_its_target_unread(tmp_path: Path):
    outside = tmp_path / "outside"
    outside.mkdir()
    folder = tmp_path / "pytest-1"
    folder.mkdir()
    _junction(folder / ".lock", outside)
    assert read_lock(folder).kind == "unreadable"


@windows_only
def test_a_lock_that_is_a_link_or_folder_is_never_opened(tmp_path: Path, monkeypatch):
    """Not just unreadable by accident (opening a folder fails anyway): the type check
    stops the read before any open, so a link is never followed.
    """
    outside = tmp_path / "outside"
    outside.mkdir()
    linked = tmp_path / "pytest-1"
    linked.mkdir()
    _junction(linked / ".lock", outside)
    folder_lock = tmp_path / "pytest-2"
    (folder_lock / ".lock").mkdir(parents=True)
    opened = []
    real_open = os.open
    monkeypatch.setattr(os, "open", lambda path, *args, **kwargs: opened.append(path) or real_open(path, *args, **kwargs))
    assert read_lock(linked).kind == "unreadable"
    assert read_lock(folder_lock).kind == "unreadable"
    assert opened == []


def test_a_lock_that_is_a_symlink_is_unreadable(tmp_path: Path):
    outside = tmp_path / "outside.lock"
    outside.write_text(str(_dead_pid()), encoding="ascii")
    folder = tmp_path / "pytest-1"
    folder.mkdir()
    try:
        (folder / ".lock").symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation is not permitted here")
    assert read_lock(folder).kind == "unreadable"


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="FIFOs are POSIX-only")
def test_a_lock_that_is_a_fifo_is_unreadable_without_blocking(tmp_path: Path):
    folder = tmp_path / "pytest-1"
    folder.mkdir()
    os.mkfifo(folder / ".lock")
    assert read_lock(folder).kind == "unreadable"


def test_a_lock_longer_than_the_read_limit_is_unreadable(tmp_path: Path):
    folder = tmp_path / "pytest-1"
    folder.mkdir()
    (folder / ".lock").write_bytes(b"12" + b" " * sweep_mod._LOCK_READ_LIMIT)
    assert read_lock(folder).kind == "unreadable"
    (folder / ".lock").write_bytes(b"12" + b" " * (sweep_mod._LOCK_READ_LIMIT - 2))
    assert read_lock(folder).kind == "pid", "exactly at the limit is still read"


def test_a_state_file_nested_too_deeply_counts_as_unreadable(tmp_path: Path):
    root, state = tmp_path / "root", tmp_path / "state"
    root.mkdir()
    state.mkdir()
    (state / STATE_FILE).write_text(
        '{"last_ok": ' + "[" * 100_000 + "]" * 100_000 + "}", encoding="utf-8"
    )
    assert run(state, root, time.time()) == "ran"
