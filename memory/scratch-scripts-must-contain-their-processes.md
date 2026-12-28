---
name: scratch-scripts-must-contain-their-processes
description: Throwaway debug/probe scripts that start processes need a kill-on-close job and a self-deleting temp dir; a crashed one leaked 58 GB.
metadata:
  type: feedback
---

A throwaway script (debug, probe or timing script, `python3 -c`) that starts child processes must put every one in a kill-on-close Windows job (`proc_tree.TreeKiller`, joined right after `Popen`) and make its folder with `tempfile.TemporaryDirectory()`, never a bare `mkdtemp()`.

**Why:** One planning session ran two debug scripts against draft test helpers. They started 25 writer processes (about 800 KB/s each) in `mkdtemp()` folders with no job. Under CPU load the scripts crashed or timed out, and the writers ran on until a manual kill about 10 minutes later. Eleven `%TEMP%\tmp*` folders were left behind, three of them holding 58 GB of output. The real test file already used a job and `tmp_path`, so the suite was never the cause. The leak was found and cleaned days later.

**How to apply:** Do this before you run any one-off script that starts processes, writes in a loop or runs under load. Also remove its temp folders before the session moves on. If a scratch run crashes, check for leftover processes and folders right away, not later.
