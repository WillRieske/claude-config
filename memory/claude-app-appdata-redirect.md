---
name: claude-app-appdata-redirect
description: "The Claude desktop app on Windows is a packaged (MSIX) app: its shells' writes under AppData and HKCU land in a private copy, invisible outside Claude. Run user-level installs from a normal terminal."
metadata:
  node_type: memory
  type: feedback
---

The Claude desktop app on Windows runs as a packaged (MSIX) app. Writes from its shells under
`%APPDATA%` are silently redirected to the app's package folder
(`%LOCALAPPDATA%\Packages\Claude_<id>\LocalCache\Roaming\...`), and `HKCU` registry writes land in
a private hive. Inside Claude the paths look normal; outside Claude the files and values are
not there, and the package folder is wiped if the app is reset or reinstalled. Changes to an
*existing* folder under `%LOCALAPPDATA%` (a rename, say) do reach the real disk.

Seen in practice: `uv tool install pre-commit` from inside Claude put pre-commit in the package
folder, and `pre-commit install` then wrote that path into a repo's `.git/hooks/`, so commits
broke for every other terminal. A startup-entry change made from inside Claude changed nothing
Windows could see.

**Why:** tools installed this way vanish for the user's own terminal and IDE, and git hooks
pointing into the package folder block commits after an app reset.

**How to apply:** don't install user-level tools that live under AppData (`uv tool install`,
`pip install --user`, npm global prefixes, `pre-commit install` whose tool lives there) or
write `HKCU` from inside Claude: hand the user the command to run in a normal terminal. Program
Files installs (winget, MSI) and repo-local installs (`.venv`, Gradle wrapper, `node_modules`)
are fine. When checking a hook or shim, grep its paths for `Packages\Claude_`. Don't delete a
stale copy in the package folder from inside Claude: the delete could hit the real copy.

Which folders are redirected: the per-user `%LOCALAPPDATA%` (a new folder created there from
Claude's shell lands only in the package's private copy) and `%APPDATA%`. Not redirected:
`%LOCALAPPDATA%\Temp` (so the session scratchpad is on the real disk), `%USERPROFILE%` itself,
other folders under the user profile, Program Files, and elevated installers. A per-user config file
that the shell sees may be the overlay copy, not the real one. Per-user installs run from the shell,
such as a Visual Studio extension (VSIX) or a program started from it, stay inside the overlay, so an
app the user opens normally will not see them: the user must run a per-user install in a normal
terminal, and a built installer should be kept outside AppData for them to run.

Two more effects: the overlay's NuGet.Config can lack package sources, so pass
`-p:RestoreSources=https://api.nuget.org/v3/index.json` to `dotnet restore` or `dotnet build` instead of
editing it. And do not start a program through `explorer.exe <path>` to get out of the container: the
auto-mode check refuses that as a containment escape.
