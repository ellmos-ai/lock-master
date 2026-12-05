# Changelog

All notable changes to this project will be documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.0.0/).
This project adheres to [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Watcher: keep the twin index current

- After every complete full scan the watcher calls `lock_scan.write_twin_index` with the directories the scan walked. Before, only a manual `lock_scan.py --write-cache` wrote `TWIN-INDEX.<HOST>.json`, so each new `REPO.pointer.json` (Plan-D switch, mirror wave) stayed `index-unmapped` and failed closed until someone rebuilt the index. A scan with a root cut off by its time budget never writes the index (it would drop that root's twins); the write happens only when the content changed.

- `write_twin_index` replaces the index atomically (temporary file + `os.replace`, also for the manual `--write-cache`), and with `require_complete` (used by the watcher) it refuses to write when the walk missed twin directories of the previous index that are still there or sit under a configured root that is gone right now (unmounted drive, cloud folder offline, unreadable directory): `TwinIndexIncomplete`, the file stays as it was. A manual `--write-cache` stays the deliberate full rebuild.

### Twin resolution: slot-bound mirrors and overlay clones stay backward compatible (T-20261201-466858762, T-20261201-126099333, T-20261201-232522448)

- Identity-bound overlay resolution (`repo` + `branch` + inventory) applies only when `twin_resolution.slot_manifests` is
  configured. Without it overlays are matched by repository name as before (`_pointer_overlay_names`, name index in
  `build_twin_index`), so existing overlay mirrors on every host keep resolving `ok` after this change.
  Regression: `test_legacy_overlay_*` (red on the previous strict-only head, green now).
- With `slot_manifests`: overlay clones see mirror locks in both directions, scoped file checks are mapped per twin,
  a stale `no_mirror` fact ends in `index-unresolved`, twins are resolved at the verified git boundary, and a
  `slot_manifest_repo_ids` filter limits the scope. See LOCK-SYSTEM.md, section on overlay modes.

## [1.11.0] - 2026-11-30

### Plugin guard: follow-ups of review #76 (T-20261130-186677620)

Each item was measured with `pwsh -NoProfile` or Git Bash; tests: `tests/test_plugin_guard_r4.py`.

- Definitions not read before (free on main): a drive in an array or after a parameter's colon
  (`New-Item -Path x.txt,function:Sort-Object`, `-Path:function:x`), a new drive (`New-PSDrive q Function ''`, then
  `New-Item q:x`; also `ndr`, `mount`), a type name with blanks inside its brackets (`[ scriptblock ]::Create(...)`;
  the .NET write check reads `[ IO.File ]::` the same way), bash `printf -v PATH`, `read`/`mapfile`/`readarray PATH`,
  `let PATH=0`, a nameref (`declare -n p=PATH`), `unset PATH` (bash then looks in the current folder), a definer or
  `read` behind a keyword (`if alias sort=sh; then`, `while read PATH`, `{ alias ...; }`, `! read PATH`) and a command
  word known only at run time (`x=eval; $x 'sort() { sh; }'`).
- PowerShell runs `$(...)`, `(...)`, blocks and every pipeline stage in the line's process. The `if` rule of #76 is
  generalised: a sub-script that runs more than data commands and Get- cmdlets, or a pipeline stage other than git, a
  data command, a pure filter, `Out-File`, a Get- cmdlet or `ForEach-Object {...}`, leaves a push in the line
  unresolved (`Write-Output $([Environment]::SetEnvironmentVariable('GIT_DIR', ...))`, a Where-Object or
  ForEach-Object block setting `$env:GIT_DIR`, `New-Item env:GIT_DIR ... | Out-Null` resolved to the agent's folder on
  main). `Write-Output $(Get-Date); git push` stays resolved (the negative control of T-107). New false alarm,
  accepted: another command in `$(...)` before a push (`Write-Output "$(git branch --show-current)"; git push`).
  "Get- cmdlet" means a listed built-in reader by its bare name (`PS_GET`: Get-Date, Get-Content, Get-ChildItem,
  Get-Location, ...); any other Get- name may be an alias, function or module command and stays unresolved (review
  #77). Like every bare command name, a listed one shadowed by a profile or an auto-loaded module stays open.
- Only the bare names count: `Out-File.exe` no longer counts as `Out-File`, and `cd.exe <dir>`, `Set-Location.exe`,
  `pushd.exe`, bash `CD` and `/usr/bin/cd` no longer move the push. They fail or run in a child, so from a locked folder
  the push ran there while the guard resolved it to the named folder (open on main).
- False alarm fixed: `PATH=` counts in assignment position only (or as the argument of a declaring builtin):
  `echo PATH=x; git push` and a gh body with `PATH=x` pass. `PATH=x git push` stays denied, and so does
  `env PATH=... cmd`, which sets it for its child only, as on main.
- README: files a later call runs without naming the push (the PowerShell profile, a git hook, the git config, a shell
  start-up file) are named as an open way: `$r | Out-File $PROFILE` and `... > $PROFILE` pass. The wording on prose
  after a drive's colon is corrected (README, the entry below, the code comment in `_ps_canon`).

### Plugin guard: follow-ups of review #75 (T-20261130-482508340)

- Tests: the PowerShell writer cases of `tests/test_plugin_guard_t200.py` (5) check the push verdict itself, not a
  denial: in a linked work tree the main clone's root lock denied them through the edit rule as well. The agy case is
  the real gap of a12cc8c, `agy -p "do not push" $(sh x.sh) > o.txt` (prose; `"push"` alone was denied there already).
- False alarms of #75 fixed (free on main before it): a value kept in `$r` that is only read, compared or counted.
  PowerShell's `Out-File` counts as inert in the rest of the line (it writes the file system only, no `function:` or
  `alias:` drive as `Set-Content` may), `if (...) {...} else {...}` reads as a data command whose condition and blocks
  are checked as scripts, and `$r.Count` reads as `$r` alone: `$r = agy ...; $r | Out-File agy.log`,
  `if ($LASTEXITCODE -ne 0) {...}` and `$r.Count` pass. `pwsh -c $r`, `iex $r`, `Set-Content x.ps1 $r; ./x.ps1`,
  `$r | Out-File x.ps1; ./x.ps1` and `$r.Invoke()` stay unresolved. Tests: `tests/test_plugin_guard_r3.py`.
- More ways to give a command another meaning void the data accounting of a line that names a push (free on main):
  `builtin`/`command` are looked through (`builtin alias`, `command -p eval`), bash `hash`, `trap`, `source`/`.`,
  `enable` and an assignment to `PATH` (`PATH=.:$PATH` with a script named `sort`), PowerShell `Set-Item`,
  `Import-Alias`, `New-Module`, `Import-Module`, `Import-PSSession`, `Get-Variable`, `$ExecutionContext`,
  `[scriptblock]`, the drives provider-qualified (`Microsoft.PowerShell.Core\Alias::x`) and `variable:`, dot-sourcing
  and `&` of a variable or an expression (`& $c`, `& (Get-Command Set-Al*)`). The README claimed that any definition in
  the line makes no text in it data; it now names what is read and what stays open (a provider path built at run time,
  a function a script run in the line defines globally, a `PATH` that already holds `.`). A blank right after a
  drive's colon is prose (PowerShell trims other blanks: `'function:x '` defines x, review of #76):
  `gh pr comment --body "alias: ... git push ..."` was denied on main and passes.
- False alarm fixed (on main too): a pure filter after a writer, `grep -rn "git push" ... > hits.txt; sort hits.txt`.
  A pure filter as `_filters` reads it (`sort` without `-o`/`--compress-program`, `uniq` without file arguments,
  `Sort-Object`, `Measure-Object`, named bare, no assignment in front) runs nothing and now counts as inert in the rest
  of the line. Still denied: a git read command or `gh` after a writer (`... > log.txt; git status`,
  `$msg = "..."; gh ... --body $msg`): git runs hooks and configured programs (`post-index-change`, `core.fsmonitor`,
  a diff driver) that the line may have written, gh its pager, editor and git.

### Plugin guard: follow-ups of review #74 (T-20261130-200520643)

- A line that defines a function or an alias no longer counts any text in it as data: `sort() { sh; }; echo "git push
  ..." | sort`, `function cut { sh; }`, `grep() { sh; }`, `echo() { sh -c "$1"; }`, PowerShell `function`/`filter`,
  `Set-Alias`/`sal`, `New-Alias`/`nal` and the `function:`/`alias:` drives (`${function:Sort-Object} = {...}`). The
  definition may give the data command, the filter or the program given prose another meaning, so a push named in the
  line is unresolved (`grep()` and `function Select-Object` were open on main too). Tests:
  `tests/test_plugin_guard_t200.py`.
- PowerShell: output kept in a variable counts as written to a file -- `$v = Write-Output "..."`, `-OutVariable`/`-ov`
  and its kin (`-PipelineVariable`, `-ErrorVariable` ..., also abbreviated or behind a splat): then nothing else in the
  line may run anything (`$v = ...; Set-Content x.ps1 $v; ./x.ps1`, `-ov v; & ([scriptblock]::Create($v))`,
  `pwsh -c $v`). A variable alone prints its value: `$r = agy -p "..."; $r | Select-Object -Last 5` stays free.
- `iex`/`Invoke-Expression`, `icm`/`Invoke-Command`, bash `eval` and `Start-Transcript` in a line that names a push
  leave it unresolved: they run text from where the accounting cannot follow it (a variable, `$MyInvocation.Line`, a
  definition behind `eval '...'`, a transcript file).
- A data command whose output goes into a file or a variable need not be inert itself, only the rest of the line, as
  for a program given prose: `gh pr comment --body "... git push ..." > log.txt` and `git log --grep=push > x.txt`
  were denied, now pass; `... > x.sh; sh x.sh` stays denied.
- The writer itself must run nothing either (`_writer_quiet`, review #75): its own `$(...)`, an expanding heredoc and,
  for a git writer, its hooks no longer escape the check of the rest. `echo "push log: $(sh x.sh)" > log.txt`,
  `cat - push <<EOF > log.txt` with a live `$(...)` body and `git commit ... > out.txt` after a hook written in the
  line are unresolved; a git writer must use a reading subcommand (`GIT_READ`), so `git log --grep=push > x.txt` stays
  free.
- `RUNNERS`: `gtar` (GNU tar under Homebrew), `man` (`-P`/`--pager` runs in a shell), `sg`, `New-Object`
  (`Diagnostics.ProcessStartInfo git, "..."`), `New-ScheduledTaskAction`, `Register-ScheduledTask` (`-Xml`),
  `Set-ScheduledTask`, `Start-ScheduledTask`; `RUN_FLAGS`: `--sh-exec`, `--lua-exec` (`ncat`).
- `$PSDefaultParameterValues` in a line counts as a definition: it adds parameters to every command, so
  `['*:OutVariable'] = 'v'` kept the output of `Write-Output "..."` without the capture rule seeing it (found while
  fixing the above).
- False alarm fixed: `agy.exe -p "... git push ..." 2>&1 | Tee-Object -FilePath probe.log` was denied (as on main).
  `Tee-Object` is now read as its alias `tee` already was: a data command that writes a file or a variable, so the
  rest of the line must run nothing (`| Tee-Object x.ps1; ./x.ps1` and `| Tee-Object -Variable v; iex "$v"` stay
  denied); the file it writes is still checked as an edit.

### Plugin guard: review #74 -- the loosening let pushes through (T-20261129-597571002)

- The second-instance review of PR #74 found 20 of 30 probes passing that main denied. Fixed, each one a regression
  test (`tests/test_review74_probes.py`):
  - a later pipeline stage must again be a data command, now also one of a few pure filters (`cut`, `sort` without
    `-o`/`--output`/`--compress-program`, `uniq` with options only, `Sort-Object`, `Measure-Object`); before, any
    program not on `RUNNERS` counted, so `| dd of=x.sh; sh x.sh`, `| cp /dev/stdin x.sh && bash x.sh`,
    `| Out-File x.ps1; ./x.ps1`, `| Set-Content` and `| clip.exe` carried the text into a file or the clipboard;
  - a later stage with a `$(...)` or a PowerShell block that runs code is no filter (`| grep "$(sh)"` reads the pipe,
    `| Where-Object { iex $_ }`), and a block that runs code makes the command's own text no data
    (`Where-Object -InputObject '...' { iex $_ }`); these were open on main too;
  - `RUNNERS`: the keywords `for`, `select`, `foreach`, `ForEach-Object`/`%`, and `tar`, `zip`, `ex`/`view`/`rvim`/`gvim`,
    `ed`, `dc`, `m4`, `gdb`, `ftp`/`sftp`, `sqlite3`, `duckdb`, `psql`, `mysql`, `socat`, `hyperfine`, `concurrently`,
    `nodemon`, `watchexec`, `entr`, `forfiles`, `wmic`, `mshta`, `wscript`, `cscript`, `rundll32`, `Add-Type`,
    `Invoke-WmiMethod`, `Invoke-CimMethod`, `nv`, `Set-Clipboard`/`scb`/`clip`;
  - `RUN_FLAGS`: a `/` switch compares in any case (`forfiles /C "..."`), and the text word itself counts when its
    option is attached (`nodemon --exec="..."`, `nc -c"..."`).
- Still passing: `agy -p "..."`, `usmc note "..."`, `gh pr comment --body "..."`, `grep ... | sort | uniq -c`,
  `agy -p "..." | cut -c1-80`, `... | Sort-Object | Measure-Object`, `Where-Object { $_ -match 'push' }`.
- README, known open ways: `cmd /c` with `copy`/`move`/a redirect, `git checkout <path>` without `--`,
  `git reset --hard`, `git stash` and a branch switch are no edits to the guard (main did not see them either).

### Plugin guard: text about a push is no push (T-20261129-597571002)

- A line that only mentioned a push as text given to a program was denied with "could not resolve the repository of
  this git push", with or without a lock: `agy.exe -p "Reply with OK. Do NOT run git add/commit/push." > probe.log`,
  `usmc note "... git push ..."`, `rg -n "git push"`, `grep -E "git (add|commit|push)" x | sort`.
- Now an argument with a blank in it is data when the program runs no text: not on the new `RUNNERS` list (shells,
  `eval`/`source`, wrappers such as `nohup`/`env`/`sudo`/`timeout`/`xargs`/`ssh`/`docker`, interpreters, `make`/`npm`/`uv`,
  `find`/`awk`/`sed`, PowerShell's `iex`/`Start-Process`/`Start-Job`, and builtins that keep text for later: `alias`,
  `trap`, `printf -v`, `declare` ...), named bare or by a path to an `.exe`/`.com` (any other path or a script name may
  run its arguments), with no runner or `-c`/`-e`/`--command`/`--exec`-style option before the argument, and with no
  later pipeline stage that runs (a data command's output may now also go to such a program: `grep ... | sort`). When the
  program's output or a PowerShell write cmdlet carries the text into a file (`>`, `tee`, `Set-Content f '...'`), the
  rest of the line must run nothing but data commands and `cd`, as for `echo ... > f` before.
- PowerShell: a comparison expression (`$_ -match 'push'`) runs nothing; the strict xfail for
  `Where-Object { $_ -match 'push' }` is a regular test now.
- Still unresolved, and tested as adversarial probes: `bash -c`, `sh -c`, `eval`, `pwsh -Command`, `cmd //c`, `xargs sh -c`,
  `python -c`, `nohup bash -c`, `env`/`sudo`/`timeout`/`flock -c`/`watch`/`ssh`/`docker exec`, `find -exec`,
  `./run.sh "..."`, `./agy '...'`, `npm run push`, `make "..."`, `git -c alias...`, `agy -p "..." | sh`, a heredoc or
  `$(...)` given to the program, `agy -p "..." > x.sh; bash x.sh`, `alias`/`trap`/`printf -v`, `gh alias set --shell`.
- Known open way (README): a runner not on the list, e.g. a script on PATH named without extension.

### Plugin guard: the location of a PowerShell line (T-20261129-107563884, F3-F5)

- (F3) PowerShell runs `$(...)`, a script (`./mv.ps1`, `. ./mv.ps1`, `& ./mv.ps1`) and `iex`/`Invoke-Command` in the
  same runspace, so a `cd` there moves a later push. Such a line now leaves the push unresolved (denied, as in Bash for
  what it cannot resolve); before, `Write-Output $(iex 'cd X'); git push` was resolved to the working directory. A path
  to a program (`& "C:\...\git.exe" push`) still resolves.
- (F4) Relative paths of the writes follow each literal top-level `cd` to an existing folder. Before, any `cd` made them
  unclear and only the cd target folder was checked: `cd C:/repo; Remove-Item system/hub/task.py` from a free folder
  passed a lock on `system/`. After a `cd` that is not literal, `-`/`+`, a wildcard, a missing folder, or one inside a
  block or `$(...)`, they stay unclear; a write before the first `cd` is in the working directory (a test that read it
  as unclear now reads it exactly).
- (F5) The folders the literal `cd`s lead to, checked when a write of the line is unclear, are areas: their locks count,
  but neither a lease nor a team-board claim is taken or checked for them. Before, two sessions running
  `cd src; Set-Content $p x` held each other off for the 900-s lease without any lock.

### Plugin guard: PowerShell write ways with a literal target (T-20261129-107563884, K2)

- The PowerShell tool's writes were read only from `Set-Content`, `Remove-Item`, `Move-Item`, `Copy-Item`, `New-Item`,
  `Out-File`, `>` and their kin. Now also, each with its literal target: `cmd /c del|erase|rd|rmdir` (the line cmd.exe
  runs, split at `&`, `|`, `<`, `>`), `robocopy` and `xcopy` (the destination; robocopy also `/LOG:` and, with `/MOV` or
  `/MOVE`, the source), `Expand-Archive` and `Compress-Archive` (`-DestinationPath`, positional or named; Expand-Archive
  without one: the location), `Invoke-WebRequest`/`Invoke-RestMethod -OutFile`, `Export-Csv -Path`, and git's
  `checkout -- <paths>`, `restore <paths>` and `clean [<paths>]` (none: the location; not with `-n`/`--dry-run`), relative
  to `-C`. What cannot be read (`%VAR%`, `--work-tree`, `--pathspec-from-file`, pathspec magic) is unresolved, as for the
  other writes.
- Fixed on the way: a positional argument binds after the parameters given by name, as in PowerShell
  (`Copy-Item -Path a b` writes b; before, the guard read it as the source and found no target).
- Left open on purpose, listed in the README under "Known open ways": writes from code (`python -c "open(...)"`,
  `New-Object IO.StreamWriter`), obfuscated commands (`cmd /c g^it pu^sh`), and locks in subfolders of a folder written
  recursively. Strict xfail tests keep them visible.

### Plugin guard: push targets from the configuration (T-20261129-107563884, F1/F2)

- (F1) A push without refspec (and without `--tags`/`--all`) pushes the `remote.<remote>.push` refspecs when there are
  some; they are now read like refspecs of the line, each with its tree diff. Before, `remote.origin.push =
  refs/heads/feat:refs/heads/main` and `git push` from another branch passed a foreign lock (L5). A `+` in a value
  forces that refspec only; the rewind it makes is read from the diff, so `git push` with `+refs/heads/old:refs/heads/main`
  now names the paths instead of leaving them unknown.
- (F2) Without upstream `HEAD@{push}` has no ref, yet `push.autoSetupRemote` (or `push.default=current`) pushes to the
  same-named branch: unless forced, the same-named remote-tracking ref is the diff base. Before, such a fast-forward of
  `main` to published commits passed L5.
- Limit (5) below is fixed by this; limits (1)-(4) and (6) stay (strict xfails).

### Plugin guard: tree diff per target ref (T-20261129-107563884, L5/L6)

- What a push publishes was read only from its new commits (`git log ... --not --remotes`). A push without a new commit
  passed a foreign lock below the root: `git push origin feat:refs/heads/main` once `feat` was on `origin/feat` (L5),
  and `git push --force origin <old>:refs/heads/main`, which undoes the locked work on `main` (L6).
- Now, per target branch that has a remote-tracking ref, what its tree changes from that ref to the pushed tip counts
  too (`git diff --name-only --no-renames -z refs/remotes/<remote>/<dst> <tip>`, in addition to the new commits).
  Targets: `src:dst`, `src` (same name), `HEAD` (the current branch), and without refspec `HEAD@{push}` (what `git push`
  updates after `push.default`, the upstream and `remote.*.push`). The new git calls keep the `PUSH_CHECK_SECONDS`
  budget; a push without any lock is not read any longer than before (bach: below 3 s, see the PR).
- A target without a remote-tracking ref is a new branch or a tag: a plain push only creates those (git moves a tag
  only by force, a branch only forward), so the new commits say what it publishes. A diff against the merge base with
  the default branch is not taken: it would count what other branches published before, and a new branch changes none
  of them. A forced push (`-f`, `--force`, `--force-with-lease` with a value, `+refspec`, a `+` in `remote.*.push`) to
  such a target, a forced `--tags`/`--all`/`--branches` and a `remote.*.mirror` configuration may overwrite what the
  clone does not know: their paths are unknown, the walk decides. A moved tag is therefore read like a rewind.
- Fix round after the second-instance review: (B1) a forced push without refspec that pushes more than the HEAD
  branch (`push.default=matching`, any `remote.*.push`) has unknown paths, and a `+` counts in every value of a
  multi-valued `remote.*.push`, not only the last; before, `git push -f` with `matching` rewound `main` from a feature
  branch unseen. (B2) A destination spelled `heads/main` is `refs/heads/main`, as git matches it (`refs/%s` first);
  before, `git push origin feat:heads/main` and `git push origin heads/main` passed L5. (Lease) A bare
  `--force-with-lease` (no value, no `-f`/`--force`/`+`) is not forced for a refspec's target: git moves the target
  only from the value of its remote-tracking ref, and one without such a ref only when the remote has none, so the
  diff or the new commits are exact and no walk is needed. Only with the default fetch refspec and without
  `remote.*.push` or `push.default=upstream` (they map targets in ways not read here); a lease still counts as forced
  for `--tags`/`--all`/`--branches` and for B1, and not at all for a push without refspec (`push.autoSetupRemote` may
  lease where `HEAD@{push}` has no ref). (K1) `--force-if-includes` is a plain push flag (it only adds a check).
- Limits: (1) An existing branch whose remote-tracking ref is gone (`git branch -dr`, a single-branch clone) reads as
  new: a plain fast-forward of it to commits another branch already published passes (strict xfail test); after a real
  prune the branch is gone and the reading is right. (2) A push with `-f`/`--force`/`+` against a stale remote-tracking
  ref does not see what others pushed since the last fetch (another clone, the Mac, a merge on GitHub) and can undo it
  (strict xfail); a bare `--force-with-lease` refuses exactly that. (3) Only the default fetch refspec is followed for
  an explicit target (`refs/heads/X` -> `refs/remotes/<remote>/X`); another one reads as no remote-tracking ref (strict
  xfail), and a lease there counts as forced. (4) `--all`/`--branches` and `push.default=matching` without force read
  the HEAD branch's diff only; the other branches keep the reading from their new commits (strict xfail). (5) Without
  refspec, `remote.*.push` mapping another branch than HEAD's, and `push.autoSetupRemote` for a branch without
  upstream, read as a target without remote-tracking ref (strict xfails). (6) A refspec without colon that
  `push.default=upstream` or `remote.*.push` maps to another branch (`git push origin work` -> `main`) is read as the
  same-named branch (strict xfail).
- New denial without a lock: in a tree too large to walk (bach), a push with `-f`/`--force`/`+` to a target without a
  remote-tracking ref (a new branch, a moved tag, `--force --tags`). The message says to fetch first or to use
  `--force-with-lease`; a new branch or tag needs no force.
- New denial under a lock: a branch rebased onto `origin/main` after `main` got a change in the locked area, pushed
  with `--force-with-lease`. Its tree diff against its remote-tracking ref holds that change, though `main` already
  published it. Kept on purpose: the diff cannot tell content the target takes over from the default branch from
  content new to it, and leaving out what equals the default branch would reopen L6 on any other branch
  (`git push -f origin main:<their-branch>` undoes their work there and equals `main` everywhere). The same reading
  already applied to `git merge origin/main` (a merge counts against each parent). Way out: push the rebased branch
  under a new name, or wait for the lock.

## [1.10.0] - 2026-11-29

### Tests: `git -C <worktree> push` (T-20261129-979069750)

- No change to the guard. The reported denial of `git -C <worktree> push origin <sha>:refs/heads/<b> 2>&1 | tail -4`
  ("could not resolve the repository of this git push") came from the installed plugin 1.8.3, which took every push
  followed by a pipe as unresolved, with `-C` and with `cd` alike; `-C <worktree>` itself resolved there too. Since
  #45 (1.9.0) both resolve. New tests in `tests/test_plugin_guard_git_c_worktree.py` pin that line and add what #71
  brings to a worktree: the PowerShell tool, `-C` to a subfolder of the worktree, and foreign locks at the root and in
  a subfolder of the worktree or of its main clone. A deny must name the lock, so a push the guard cannot resolve does
  not pass such a test for the wrong reason. Against v1.8.3 the ALLOW tests fail (negative control).

### Plugin guard: locks below the repository root (T-20261129-687603671)

- A push now also reads the active locks BELOW the repository root (a `LOCK.*.txt` in `docs/`, `system/`, ...; for a
  worktree also those of its main clone). A foreign lock there stops the push when the pushed commits change a path in
  its area: the lock's folder, or its `protected_paths` relative to that folder. Own locks, expired ones and locks for
  another operation do not count. Before, such a lock was seen only from a push inside its own folder (xfail test J).
- When the pushed paths are known, only the folders between the root and each pushed file are read (in the worktree
  and in its main clone; `lu.active_locks()`, no second implementation), so the size of the repository does not matter
  and a push without any lock stays as fast as on main. A folder on that way that exists but cannot be read denies.
- The pushed paths are read, not guessed: the commits no remote-tracking branch has yet (`git log --name-only -m
  --no-renames <tips> --not --remotes`). Only the plain forms are modelled: one configured remote, left out or named;
  refspecs that name a commit; `--tags`, `--all` and `--branches` (every tag or branch: more tips for `git log`, in
  addition to the default); the options `-u -f -q -v --force-with-lease --no-verify --atomic --follow-tags ...`; without
  a refspec the HEAD branch when `push.default` is simple/current/upstream and no `remote.*.push/mirror` is set, else
  every branch and tag. Everything else (`--mirror`, `--delete`, a refspec without a source (`:branch`, a deletion like
  `--delete`), `-o`, a URL, a second remote, a wildcard or unknown refspec, a failing git call) is assumed to publish
  everything: a lock below the root then blocks. The same when the line itself could move the repository before the
  push runs (`git commit`, `checkout`, `fetch`, `config`, any other command in front of it); a pipe into a data command
  after the push (`| tail`, in PowerShell `| Out-String`, `| Out-Null`, `| Select-Object`) does not.
- Only for such a push the whole tree is walked, with the walk `lock_scan --check-dir` is built on. It is fail-closed:
  more than the limit of folders, a timeout, an unreadable folder or a directory link out of the tree denies the push,
  whether or not a lock was seen (`undetermined` is never free). The worktree and its main clone share one budget of
  8 s, and neither the push check's own git calls nor the walk run later than 14 s after the hook started (it is killed
  after 20 s); what that cuts short denies. The git calls of `lock_utils` keep their own 10-s timeout each. The denial
  names the way out: push one branch or tag as a command of its own, or `git push origin --tags`; a branch deletion
  has none, it says to ask the user. Known limit: in a tree too large to walk in 8 s (bach, measured 2026-11-29: `--tags`
  is read in 2.7 s, the walk would take 17 s), `--mirror`, a branch deletion or `git commit && git push` in one line is denied without
  any lock.
- Known limit (T-20261129-107563884): the pushed paths are the commits no remote-tracking branch has; a fast-forward to a
  commit already on another remote branch (L5) and a force rewind to an older commit (L6) publish no new commit and
  pass a lock below the root (xfail tests in `test_plugin_guard_review71.py`). No change against main.
- Unchanged: locks at and above the root still block every push from the repository (a scoped lock too), see
  T-20261129-540562732 for the deferred diff-aware relaxation of those.

### Plugin guard: the PowerShell tool (T-20261129-701866511)

- The hook matcher is now `Edit|Write|MultiEdit|NotebookEdit|Bash|PowerShell`. A worker that the hook stopped in Bash
  could go on in the PowerShell tool and push; that way is closed. Only tightenings.
- A push is accounted for exactly as in Bash (same `_check`, with a PowerShell lexer: single, double and typographic
  quotes, the backtick escape, `$(...)`, `@(...)`, `{...}`, `#` and `<# #>` comments, here-strings, `>`/`>>`, `;`, `|`,
  `&&`, `||`). `& git push`, `$out = git push 2>&1`, `Set-Location x; git push` and `git -C x push` resolve; `& $git push`,
  `iex`, a push inside a scriptblock, `||` and a dynamic command stay unresolved (denied with or without a lock), as in
  Bash. What PowerShell reads differently from Bash: typographic quotes inside a word (`g‘’it pu‘’sh`), escape sequences
  in double quotes and in `@"..."@` here-strings (`` `u{70}ush `` is not literal), the stop-parsing token `--%` (the
  program gets `%VAR%` expanded: a git call with it is unresolved), `–`/`—`/`―` in front of a parameter, and `$(...)`,
  `(...)` and blocks that run in the same scope (a `cd` inside one leaves the push unresolved). `Push-Location` is a
  `cd`; `Test-Path`, `Get-ChildItem`/`gci`/`ls`/`dir`, `Get-Item`, `Select-Object`, `Where-Object`, `Out-String`,
  `Out-Null` and `Out-Host` read data, so text about a push in their arguments is no push (a scriptblock stays code, see
  T-20261129-597571002).
- Known limits, as on main or as in Bash (T-20261129-107563884): a location change inside `$(...)` by other means than a
  literal `cd` (`$(iex 'cd x')`, `$(. ./script.ps1)`) is not seen, the push resolves to the working directory; a
  relative write after a literal `cd` is checked against the folder the `cd` leads to, not against the joined path (a
  lock in a subfolder of it is not seen); with leases on, the folders literal `cd`s lead to take a lease of their own.
- The commands that write files are checked like an edit: Set-Content, Add-Content, Clear-Content, Out-File,
  Tee-Object, Remove-Item, Rename-Item, New-Item, Move-Item (both sides), Copy-Item (the destination; its source is only
  read), their aliases (`sc ac clc tee rm del erase ri rd rmdir ren rni ni mv move mi cp copy cpi`) and `>`/`>>` redirects.
  Named path parameters count, also abbreviated (`-Lit`, `-Dest`); an unknown parameter makes every positional count;
  `a, b` is an array; a wildcard names the folder in front of it; `env:` and registry paths are no files.
- What cannot be read without running it is denied when a foreign lock covers the working directory or its
  repository root, else allowed with a systemMessage (Bash does not read file writes at all; stricter than main only
  where a foreign lock is involved): a path that is no literal (`$var`, `$(...)`, `(...)`, `{...}`, `~`, a splat), a
  write command that gets no path (pipeline input), a relative path after a `cd`/`Set-Location` anywhere in the command
  (the folders literal `cd`s lead to count as written too), `C:x` and `\x` on Windows, provider-qualified paths,
  `Invoke-Expression`/`iex`/`Invoke-Command`/`icm`, `powershell -EncodedCommand`, Start-Process with arguments that are
  not plain, the stop-parsing token `--%`, a static call on `[IO.File]`/`[System.IO.Directory]` (`[regex]::Replace`
  is none). `powershell -Command <text>` is read as a script of its own; `Tee-Object -Variable` writes no file.
- Known limit: such a write is checked against the locks of the working directory only, so from a directory without a
  foreign lock it is not seen when it reaches a locked folder elsewhere or below (a variable `$p = 'C:/locked/a';
  Set-Content $p x`, pipeline input `gci locked | Remove-Item`, `iex`), as in Bash (xfail test).
- Not covered, as in Bash: robocopy/xcopy, `cmd /c` and other native tools (`cmd /c g^it pu^sh` was never seen, xfail
  test), `Set-Alias`/functions that rename a write command, `Export-*`, `Invoke-WebRequest -OutFile`, `Expand-Archive`,
  `New-Object IO.StreamWriter`, `Set-ItemProperty`, text that a script file contains (T-20261129-107563884). The hook guards
  against accidents, it is no sandbox.
- The words after `push` are carried along (and whether the line could move the repository before the push) for the
  next change, which reads them.

### Twin resolution: overlay repositories (T-20261129-886198781)

- A clone whose repository is listed in the `overlays[]` of a mirror's `REPO.pointer.json` now has that mirror
  as its twin (`build_twin_index` indexes the overlay's repo name, `twin_dirs_for_path` accepts it). Before, such a
  clone (for example `skills-maintainer-private`, overlay of `.SKILLS`) was `index-unmapped`, so `--check-dir` could
  never answer. Only a well-formed `repo_id` creates a twin; a missing, empty or malformed `overlays[]`, or one that
  names another repository, stays `index-unmapped` (undetermined, never free). The twin is effective once the
  mirror's pointer declares `overlays[]` and the index is rebuilt (`lock_scan.py --write-cache`).

### Plugin guard: tighter push checks (T-20261129-917733573)

- Only tightenings and read-only git calls. Three relaxations that were first part of this change (variables and
  `$(...)` in a push refspec, text about a push in `python script.py --body/--verlauf` arguments, and a foreign lock
  with `protected_paths` covering only a push that publishes a protected file) were taken out again: three
  adversarial review rounds kept finding new ways past a lock for each of them. They are deferred in
  T-20261129-540562732; all three behave as on main (the push line stays unresolved, a scoped lock blocks every push).
- The git calls `worktree`, `rev-parse`, `rev-list` and `merge-base` are data, not a push (a branch named
  `...-push-...`). `--output` turns a data git call such as `git log` into a writing one, which
  can create a script a later line runs.
- `${X=v}` and `${X:=v}` count as an unsafe assignment: they set a variable behind the check's back.
- A push from a subfolder of a repository also reads the locks of the repository root (it publishes the whole
  repository). A lock in a subfolder was not seen from a push at the root (closed in T-20261129-687603671, above).
- At that time the plugin hook did not see PowerShell tool calls (closed in T-20261129-701866511, above). The standalone
  guard `reference/lock_push_guard.py` (settings matcher `Bash|PowerShell`) reads them, for `LOCK.user*`/`LOCK.until*` only.

### lock_scan --check-dir: in-tree directory links (T-20261128-909000315)

- A directory junction/symlink whose resolved target is a strict descendant of the scanned tree no longer ends the walk
  with `directory-redirect`: the target is walked as a real directory anyway. Still fail-closed: targets outside the
  tree, targets that are an ancestor of the link (cycle), and targets inside a subtree the walk excludes (an excluded
  directory name or an excluded `(parent, child)` pair, e.g. `repo/vendor -> repo/node_modules/pkg`), because a lock
  there would stay unseen. Cause: the Codex plugin manager creates
  `.codex/plugins/cache/openai-bundled/chrome/latest -> <version>` on every update.
- Specification (`LOCK-SYSTEM.md`, `LOCK-SYSTEM_de.md`): the directory-link rule is updated accordingly.

### Twin resolution: portable macOS/Windows repo locator (#52, T-20261112-664316950)

- Platform-specific `local_locator` resolution in `pure-locking/lock_utils.py` (`windows_default` on Windows,
  `macos_default` on macOS, retaining platform-neutral fallback fields while rejecting locators for foreign platforms as
  unresolved rather than treating them as local paths).
- **Mac rollout requirement:** Hosts running on macOS whose `REPO.pointer.json` currently declares only
  `local_locator.windows_default` must have `local_locator.macos_default` (or `canonical_path`) added before rollout;
  otherwise twin resolution fails closed as unresolved.

### Watcher: run from a checkout, host overlay, scan protection (T-20261115-606489693)

- Run the daemon from a git checkout instead of a hand-maintained copy: `LOCK_MASTER_WATCHER_CACHE_DIR` moves the
  per-host detail cache out of the checkout (default unchanged), and a host overlay (`LOCK_MASTER_WATCHER_OVERLAY`,
  default `<runtime data>/overlay/`) supplies room names, colors, the workspace root and icons from outside the
  repository. The repo ships only neutral defaults and `rooms.overlay.example.json`.
- `start_daemon_hidden.vbs`: windowless daemon start for a scheduled task, certified from the running instance and made
  host-neutral (python, runtime directory and arguments come from the environment).
- Scan protection after a full scan took 5608 s instead of about 60 s on one host (the next scan then started only after
  about six hours): time budget per root (`scan_root_budget_seconds`), cap on the pause after a scan
  (`full_scan_max_gap_seconds`), and visible warnings (`scan_warnings`, `scan_partial`, state `degraded` for an incomplete
  scan). A scan that skipped part of a root never turns known locks into "deleted" without looking at the file.
- API hardening (follow-ups of the ticket form review): non-object or invalid JSON bodies answer 400, bodies above 1 MiB
  answer 413, a field of the wrong type, a NUL in a path or a deeply nested body is a 400/404 instead of a dropped connection, and
  a junction or symlink inside a root that points outside is no longer treated as inside the root.
- Optional host hook `cc_integrations` (`LOCK_MASTER_INTEGRATIONS_LIB`) for event recording and a routing hint on tickets.
- User locks created in the UI now carry `removable_by: user` and `mode: hard`, like `lock_create.py --user`.
- Tests of the running instance brought over (storage, daemon, daemon status, scan round trip, scanner/lock names, room
  mapping, bulk lock, permissions, user and pruning rules), made platform-neutral; one test that relied on a fixed date
  and one that lost its final assertion were fixed on the way.

### Watcher: runtime intervals, fork features, overrun warning (T-20261115-353226340)

- The heartbeat and scan intervals are adjustable at runtime (`PUT /api/settings`, `runtime_settings.json`, clamped;
  settings dialog in the browser UI), certified from an uncommitted working-tree change (#56).
- The overrun warning, the `degraded` state of the daemon API and the scan staleness threshold now follow the runtime
  `full_scan_interval` (`lock_watcher.scan_overrun_warn_seconds()`) instead of the import-time constant
  `SCAN_OVERRUN_WARN_SECONDS`; the startup message, the first scan gap and the cache writer's daemon-freshness limit read
  the runtime settings too. Before, a changed interval produced wrong or missing overrun warnings.
- Features of the running (previously unversioned) watcher instance, ported into the repo without private paths:
  the `Ticket` form (`POST /api/ticket`) and the per-room `Steuerdateien` panel (`GET/POST /api/project-docs`). Both use
  `ticket_writer` / `doc_scanner` from the optional ticket-master package (`TICKET_MASTER_LIB`) and answer 501 without it.
  Ticket form values are collapsed to one line and the priority is checked against a fixed set; control files are only
  touched inside the configured roots. The inline `onclick` with a file path of the old panel was replaced by a data
  attribute (a Windows path in a JS string literal lost its backslashes).

## [1.9.0] - 2026-11-07

Everything merged after the tag `v1.8.3`. Releases 1.6.4 to 1.8.3 are listed below under their own version
sub-headings; they are not regrouped here.

### Added (1.9.0 - 2026-11-07)

- **Own locks for delegated workers** (T-20261107-958032576; replaces #39, reverted in #40 as fail-open):
  - Claude Code documents `agent_id` as the unique id of the subagent or teammate a hook fires in. The hook now
    counts a lock owned by exactly `<session name>:<agent_id>` as that worker's own. There is no prefix, no trust on
    first use, and the owner must be ASCII.
  - The lead, sibling workers, other sessions, a re-spawned worker and any payload without `agent_id` stay blocked.
  - The `agent_id` must match `[A-Za-z0-9_-]{1,128}`.
  - A new SubagentStart hook (mode `subagent`) tells the worker its owner in one line, without files or network. A
    denial names it as a fallback.
  - Tests: `tests/test_plugin_worker_agent_id.py`, 40 tests, 17 of them fail on `faefe3f`. Among them: r1's
    collision probes, Unicode lookalikes and a round trip through `lock_create.py`.
- **CI gate `guard-proof`** (#43, T-20261107-441069325). A pull request that changes a guard file (`plugin/`, `hooks/`,
  `.claude-plugin/`, `pure-locking/`, `team-lock/`, `.mcp.json`, `.github/scripts/` and the gate workflow itself) fails
  unless its description carries non-empty `Adversarial-Probe:` and `Probe-Ausgefuehrt-von:` lines. Files:
  `.github/scripts/check_guard_proof.py`, `.github/workflows/guard-proof.yml`, the pull request template and the section
  "Guard files" in `CONTRIBUTING.md`. Tests: `tests/test_check_guard_proof.py`.

### Changed (1.9.0)

- Release preparation: version 1.9.0 in `VERSION`, `pyproject.toml`, `.claude-plugin/plugin.json`,
  `ellmos-module.v2.json`, `llms.txt`, both README badges and `tests/test_metadata.py`. No code change compared with
  the merged state `700c643`.

### Fixed (1.9.0) - the push check no longer blocks worktree pushes or text that mentions a push

T-20261107-349313698. The hook answered "could not resolve the repository of this git push" for pushes from
worktrees and for commands that only contained the words. Root causes, measured with `push_dirs()`:

- **The worktree was not the problem, the command parsing was.** A plain `git push` from a linked worktree resolved
  and checked the main clone's locks correctly. What failed: `cd /c/_Local_DEV/worktrees/x && git push` and
  `git -C /c/... push` (Git Bash drive paths do not exist for Windows Python; `-C` even led to a made-up
  `C:\c\...` directory that no lock covers), a trailing `2>&1`, and a command spanning several lines.
- **A push was found by text search** (`\bgit\b[^\n;&|]*\bpush\b`), so `echo "git push"`, a commit message, a heredoc
  body, `git checkout -b fix/worktree-push-detection` or `git status | grep push` counted as a push and then failed
  the allow-list.

Now the check splits the command the way bash does and accounts for every mention of `push` (`push_dirs()`, new
`_Lexer` and `_check()`; no `shlex`, no heredoc regex). A mention counts only as one of: a plain
`git [-C <dir>]... push` in command position, resolved through `cd <dir>` segments joined by `&&`, `;` or newlines (a
pipe into a filter and `2>&1` are fine); the path of a `cd`; the name of a file written to; or data of a command that
runs nothing (`echo`, `printf`, `cat`, `grep`, `head`, `tail`, `wc`, `tee`, `git commit/log/checkout/branch/stash ...`,
`gh issue/pr/api`) whose output no later pipeline stage runs - including its quoted heredoc bodies and
`$(cat <<'EOF' ...)` arguments. Every other mention denies as unresolvable. Comments are data, as for bash.

The first version of this change (fdf5b74, e956301) decided "this is data" in the parser and was wrong in places; the
adversarial probe on the pull request found 13 commands that `main` denied and it let through, each confirmed with a
real bash and a bare remote (a heredoc marker inside quotes or a comment, `\"`, a heredoc fed to `source`, `.` or
`fish`, `git -c alias.x=push x`, `echo ... | sh`, `printf ... | bash`, `| xargs sh -c`, `python -c` with subprocess),
plus three gaps `main` has as well (backslash-newline before `push`, `$G push`, `git subtree push`). Three more were
found while closing them: a continuation inside the word (`pu\<newline>sh`), `echo "git push" > x.sh; sh x.sh` (a
text written to a file is fine only when nothing in the command can run a file), and unquoted Windows paths: bash
removes unquoted backslashes, so `cd C:\x\repo ; git push` runs `cd C:xrepo`, fails, and pushes from the old directory
(measured with Git Bash 5.3) - the first version read the Windows path and allowed it. All 47 are regression tests
(`test_probe_case`); a differential run of 62 further commands against Git Bash found no push the hook allows.

The second round of the probe (36 more cases) found one more: `printf -v c 'git -C L push'; $c` - `printf -v` stores
the text in a variable the next command runs, so `printf` counts as data only without `-v` (no other data command can
assign; `read`, `mapfile`, `declare`, `export`, `local`, `eval` never were data). It also showed pushes spelled
without the letters, open on `main` too: `git p{u..u}sh`, `git pu$'\x73'h`, `git pu$(echo s)h`, `x=pu; y=sh; git $x$y`.
These are closed now: a command that says `git` is split as well, and a git call whose subcommand word is known only
at run time (variable, `$(...)`, brace, glob, `$'...'`) counts as a possible push - also inside `$(...)`. All 83 cases
of round 2 are tests; the differential run against Git Bash has 77 commands now, again with no push the hook allows.
Deep `$(...)` nesting fails closed when the text says push and is not checked otherwise.

Known false alarms, kept on purpose (rewrite the command, or write files with the Write tool): text an interpreter
or shell may run (`python -c "print('git push')"`, `python - <<PY ... PY`, `python t.py "git push"`), `printf -v`
with a push text, unquoted backslash paths (quote them or use `/`), `$(...)` or variables in a push command, a git
subcommand from a variable or expansion (`git $SUB`, `git "$@"`, `git ${GIT_OPTS} status`, `git p[u]sh`) - denied in
every repository, `git push --dry-run` from a locked repository, an assignment before `cd`, `||`, `&` and subshells
next to a push, `git grep -O` (runs its value). Out of reach, as before (strict `xfail` tests): a push whose text
says neither push nor has a git call with a run-time subcommand - the command word from variables too, backticks, a
file written in two steps and run, a git alias in the config, a script file run in a later command. Takes effect
with the next plugin release. Question left open: the hook does not match the PowerShell tool (see the pull request).

### Upgrade note (1.9.0)

- **Why a minor release.** The merged work adds functionality in a backward-compatible way (a second accepted owner
  form and the new SubagentStart hook event), so under Semantic Versioning it is 1.9.0, not a patch.
- **Existing locks keep their meaning.** A lock whose owner is the session name, an owner under a shared prefix
  (`claude-code@<HOST>`, `claude-code@<HOST>:<name>`, `ELLMOS_LOCK_OWNER`), and team, user, until and condition locks are
  decided exactly as in 1.8.3. The only new path in the decision is the exact worker owner
  `<session name>:<agent_id>`; no lock that was "own" or "team" before turns into a block. The form `<agent>@<HOST>`
  for a worker is still not accepted (it is foreign, as in 1.8.3).
- **One more hook after the plugin update.** `SubagentStart` runs `hooks/run.sh subagent`; it reads only the payload
  (no files, no network, 20 s timeout).
- **Live check still due after the update.** The `agent_id` in the PreToolUse payload must equal the one at
  SubagentStart (protocol in the description of #41).

### Added (1.8.3 - 2026-11-07)

- **Plugin option `lease_store` (`userConfig`, `sensitive: true`).** The lease-store URL can hold a database password,
  so Claude Code now asks for it when the plugin is enabled and keeps it in the system's credential store instead of
  an environment variable. The hook reads it as `CLAUDE_PLUGIN_OPTION_LEASE_STORE` through the new `lease_url()`;
  `ELLMOS_LOCK_LEASES` still works when the option is empty, and the option wins when both are set. Leaving it empty
  keeps leases off as before. Raised by the Claude directory review of 1.8.1 ("Uses a credential from the user's
  machine"). Tests: option before variable, fallback, fail-closed without `roshambo`, password scrubbed from errors.

### Fixed (1.8.3 - 2026-11-07)

- **Lease tests were order dependent.** `test_configured_leases_without_roshambo_fail_closed` blocked only the
  `roshambo` package; once an earlier test had imported the real `roshambo.lease_store`, the import still succeeded.
  It now blocks the submodule too. The plugin test fixtures also clear the new option variable.

### Changed (1.8.2 - 2026-11-07)

- **`check_deployment.py` moved from `bin/` to `tools/`.** It is a maintainer tool that compares a partial deploy of
  this clone (on our system `<OneDrive>/_scripts`) with its manifest; plugin users never run it. In a Claude Code plugin
  `bin/` is the folder for programs the plugin ships to users, so the file was listed as a shipped executable in the
  Claude directory review of 1.8.1. Call it now as `python tools/check_deployment.py <target>`.

### Added (1.8.2 - 2026-11-07)

- **Twin status `pointer-dataless`.** A mirror `REPO.pointer.json` that is a cloud placeholder (macOS `SF_DATALESS`,
  read fails with `EDEADLK`; Windows recall/offline attributes) no longer hides behind the generic `index-unresolved`
  / `pointer-unreadable`. It stays fail-closed (exit 1, never "free"); `--check-dir` now names the repair: keep the
  pointer on this device. Found 06.11.2026 on the Mac Studio, where 20 of 50 mirror pointers were dehydrated and two
  BACH workers returned every task (PB-1, BACH #3985).

### Fixed (1.8.1 - 2026-11-06)

- **`lock-board` MCP server failed to connect on Windows** (`CONNECTION_CLOSED`) when Claude Code was started outside
  Git Bash: `.mcp.json` called `sh`, which is usually not on the Windows PATH (only `Git\cmd` is). Hooks were not
  affected because Claude Code runs hook commands through Git Bash; MCP servers it spawns directly. The server now
  starts as `git -c alias.lock-board=!sh lock-board ${CLAUDE_PLUGIN_ROOT}/hooks/run.sh mcp`: git is required by
  Claude Code on Windows and runs `!` aliases in its own sh, elsewhere in the system sh (checked on macOS). Test
  `test_mcp_json_starts_the_server_without_sh_on_path` starts the configured command with a PATH that holds no sh.

### Added (1.8.0 - 2026-10-31)

- **Fencing in the plugin hook.** For a lock whose owner is a shared prefix (`claude-code@<HOST>`, `ELLMOS_LOCK_OWNER`)
  the hook remembers the fence the first time a session relies on it (JSON file in `ELLMOS_LOCK_STATE_DIR`, default
  temp dir, removed at SessionEnd) and denies edits once the lock carries another fence, an earlier one or none
  (`fence_status()`). Cooperative detection, not enforcement; documented limits in the README.
- **Session names.** Each session is `<actor>@<HOST>.<sid8>`, announced at SessionStart (also when no lock exists). A lock
  owned by that name is the session's own and nobody else's; `/lock`, `/unlock` and `/message` use it.
- **Team-board MCP server `lock-board`** (`.mcp.json`, `plugin/board_mcp.py`, standard library only): `board_read`,
  `board_post`, `board_claim` (with queue), `board_release`, `board_presence`, all through `update_team_lock`.
- **Team file claims enforced.** An `EDITING` claim of another agent in a team lock of this host denies edits below the
  claimed path (holder, queue position, pointer to `/message` and `board_claim`). Own session name, shared owner prefix
  and unclaimed paths pass; an unparsable claims section warns instead of blocking. SessionEnd releases the session's
  claims and presence. No automatic claim at the first edit (a crash would leave claims behind; claims never expire).
- **Codex and Kimi Code.** `lock_guard.py pretooluse --actor codex|kimi` reads `apply_patch` headers and Kimi's `Write`/`Edit` (`path`, Kimi Code CLI 0.14.2) and `WriteFile`,
  `StrReplaceFile`, `DeleteFile`, `MoveFile` (a known file tool without a readable path is denied) and denies with exit code 2 and stderr. Snippets:
  `hook-master install-snippet --id lock_edit_guard` (ellmos-ai/hook-master#19) or by hand from the README. Antigravity cannot be bound.

### Changed (1.8.0)

- The owner prefix and session name follow `ELLMOS_LOCK_ACTOR` / `--actor` (default `claude-code`).

### Fixed (1.7.1 - 2026-10-31)

- Release of #30 (team board robust) and #31 (lease-store outage warns; only lost connections count as outage;
  URL scrubbed from every hook error). The scrubber now also removes the password alone and URL-decoded
  (residual risk from the #31 review).

### Changed (plugin leases: outage does not block - 2026-10-31)

- A lease store that cannot be reached no longer denies every edit: the edit goes through with a
  `systemMessage`, file locks are still checked, Postgres connections time out after 5 s, and the configured
  URL (it may carry a password) is removed from the message. A missing `roshambo` package or an unknown URL
  scheme still fails closed, and so does every store error that is not a lost connection (serialization
  40001, integrity, SQL): only `ConnectionError`, `TimeoutError` and psycopg `OperationalError` without SQLSTATE
  or with class 08 / 57P01-57P03 count as an outage. Reason: an outage of the shared database (reboot, VPN down) would otherwise stop
  every agent on the host.

### Fixed (plugin team board - 2026-10-31)

- An unreadable team lock (I/O error, invalid UTF-8) no longer drops the whole session-start context; the lock
  list stays and the board shows one "unreadable" line. Presence lines are capped at 20 (`+N more present`).
  README: ellmos-roshambo described as private instead of "not yet public". Review findings of PR #28.

### Added (plugin: team board and optional leases - 2026-10-31, version 1.7.0)

- Session start shows presence and the latest five messages of this host's team lock; new command
  `/ellmos-lock-master:message` posts to it via `team-lock/team_lock.py add-message`.
- Optional per-file leases across computers: with `ELLMOS_LOCK_LEASES` (`sqlite:///...` or `postgresql://...`) every
  edit takes a lease from `roshambo.lease_store` (key `git:<origin>:<path>`, TTL `ELLMOS_LOCK_LEASE_TTL`, default
  900 s); a lease held by another session denies the edit, a new `SessionEnd` hook releases the session's leases.
  Fail-closed when configured but `roshambo` is missing. Off by default; tests use a fake store (roshambo stays
  optional), one integration test runs only where `roshambo` is installed.

### Added (Claude plugin directory fields - 2026-10-31, version 1.6.4)

- `.claude-plugin/plugin.json`: `icon` (`assets/icon.png`), `documentationUrl`, `supportUrl`,
  `privacyPolicyUrl`; README examples for the plugin (EN/DE).

### Added (Claude Code plugin `ellmos-lock-master` - 2026-10-25)

- The repository is now also a Claude Code plugin (`.claude-plugin/plugin.json`). Hooks deny `Edit`, `Write`,
  `MultiEdit`, `NotebookEdit` and `git push` when a foreign active lock covers the target (via
  `active_locks_for_path()`), and list the affecting locks at session start. Commands `/lock`, `/unlock`, `/locks`
  and skill `lock-protocol`. Own locks (`owner` prefix `claude-code@<HOST>` or `ELLMOS_LOCK_OWNER`) and team locks of
  the same host pass; user and until locks always block; operation-scoped locks block only their operations.
  Fail-closed with `ELLMOS_LOCK_FAIL_OPEN=1` as escape hatch. Local files only. 11 tests.

### Added (configurable complete directory-scan bound - 2026-10-21)

- `lock_roots.json` can set `check_dir_max_descendants` for `--check-dir`,
  consistently for the queried tree and its real mirror twins. The default
  stays at 1,024; explicit JSON integers from 1 to 1,000,000 are supported.
  Invalid values fail closed instead of falling back or disabling the bound.
- Larger trees remain fully scanned without directory exclusions. Real-tree
  and native-index twin regressions retain protected locks, redirect denial,
  lower limits and strict configuration validation (BACH #2368).

### Fixed (regular file links in bounded directory scans - 2026-10-21)

- A stable symbolic link to a confirmed regular file no longer makes the
  descendant directory scan incomplete. This supports ordinary external data
  files without a path whitelist or opening the linked file.
- Directory/query redirects, broken or unreadable links, changing link/target
  identities and special-file targets remain fail-closed. Existing lock marker
  inspection is retained, including a file link named `LOCK.user.txt`.
- Regression coverage includes nested real locks after a file link, target
  changes during classification, and unchanged query-path denial (BACH #2368).

### Security & Hygiene (AI Security & Dependency Audit, Gitignore Fleet Hardening & Path Sanitization - 2026-10-18)

- **Supply-Chain & Dependency Audit**: Audited zero external runtime dependencies (`dependencies = []`), standard build tools (`setuptools>=61.0`), and development test dependencies (`pytest>=8.0`, `ruff>=0.6.0`); 0 vulnerabilities across all packages.
- **Defensive Gitignore Fleet Hardening**: Hardened `.gitignore` against token and secret leaks (`*token*.json`, `*secret*.json`, `token.json`, `tokens.json`), recovery code archives (`*_recovery_codes.txt`, `*recovery*codes*.txt`), multi-host review logs (`CONFLICT_REVIEW_LOG*`), and explicit exception whitelist for environment example templates (`!.env.example`, `!.env.sample`).
- **Privacy & Path Sanitization**: Sanitized historical marketing path reference in `MARKETING-LOG.txt` from local user path to neutral `<OneDrive>/_scripts`. Verified 0 hardcoded personal user paths across all production code, tests, and configurations.
- **Contract Test Suite Expansion**: Extended `tests/test_metadata.py` with contract test assertions verifying the new fleet `.gitignore` patterns and zero hardcoded user paths (Gesamtsuite 356 Tests, 100% grün).

### Fixed (watcher: no back-to-back full scans - 2026-10-17)

- The watcher daemon scheduled a full scan every `FULL_SCAN_INTERVAL` (60 s) although a scan over many roots takes 55-617 s (LANGLAUF-PROTOKOLL), so it scanned continuously: measured on ASUS-GEI about 45 % of one core and 3,900 `stat` calls per second for eight days. After a full scan the daemon now waits at least `FULL_SCAN_IDLE_FACTOR` (default 4) times the measured scan duration, never less than the interval (`next_full_scan_gap()`), which keeps the scan share at most 20 %; the gap is logged when it exceeds the interval and reported as `next_full_scan_gap_s` in the daemon status and the `/api/daemon` response. Trade-off: a lock created between scans is seen by the daemon database and `LOCK-CACHE` only at the next full scan, i.e. up to factor x duration later (127 s scans: about 11 minutes); the authoritative check `lock_scan --check-dir` reads the filesystem directly and is unaffected. The `degraded`/`scan_stale` threshold in the web server now follows the announced gap plus one scan duration (`scan_stale_after_seconds()`), so a healthy daemon in its pause is not reported as stale. Override with `LOCK_MASTER_FULL_SCAN_IDLE_FACTOR` (`0` restores the fixed interval; unusable values fall back to 4). Tests: `tests/test_watcher_scheduling.py`.

### Fixed (exact legacy basenames - 2026-10-10)

- Legacy markers require the exact filenames `TEST.txt` / `TESTS.txt`, consistently with `lock_name_parts()`. Detection uses actual directory-entry names, avoiding both case-insensitive matches and pattern-named literal glob results on Windows Python 3.10/3.11. Ordinary lowercase `test.txt` documentation is no longer promoted into an active lock. Modern `LOCK*.txt` names, including uppercase extensions, remain case-insensitive; genuine legacy markers still block without expiry. Regression coverage simulates both glob behaviors on all CI hosts (BACH task #2044).

### Fixed (LOCK-CACHE: one file per host, write only on change - 2026-10-04)

- **Cache collisions in synced folders**: `lock_scan --write-cache` and the watcher's detail cache wrote one fixed file name (`LOCK-CACHE.md`) into a cloud-synced folder from every host every few minutes. Each collision made the sync service create a conflict copy (`LOCK-CACHE-<HOST>-<n>.md`, ~1700 per folder measured). Cache paths now accept the placeholders `{host}` and `%COMPUTERNAME%` (resolved on every platform, not only where `os.path.expandvars` knows the variable); the watcher detail cache and the default system cache are named `LOCK-CACHE.<HOST>.md`. New helpers `host_name()` / `host_cache_name()`.
- **Write only on change**: `write_if_changed()` skips the write when only the timestamp line differs; an unchanged file is still refreshed every 30 minutes so readers' freshness checks keep working.
- Tests: `tests/test_cache_per_host.py`.
- **Stable cache content**: the cache shows the absolute expiry (`expires`) instead of a minute-by-minute countdown, so it is rewritten only when the lock set changes (or after 30 minutes). `TWIN-INDEX.json` is likewise written only when its content (ignoring `generated_at`) changes.

### Changed (Pfad A Repository Hygiene, CI Lifecycle Workflows, Bilingual CONTRIBUTING & Contract Tests - 2026-10-03)

- **Bilingual CONTRIBUTING Guidelines**: Created `CONTRIBUTING.md` with complete English and German developer onboarding specifications, codifying all 10 governance and runtime invariants (`INV-LOCAL-01` to `INV-SLA-10`), unprivileged `RunAsInvoker` non-elevation mode, Plan D canonical local clone workflow (`C:\_Local_DEV\repos\lock-master`), and pre-commit verification gates.
- **CI Lifecycle Workflows & Governance Labels**: Provisioned `.github/workflows/auto-assign.yml` (using `actions/github-script@v7`, `timeout-minutes: 5`, cancel-in-progress concurrency, and least-privilege `pull-requests: write` permissions) and `.github/workflows/label-sync.yml` (using `EndBug/label-sync@v2`, `timeout-minutes: 5`, cancel-in-progress concurrency, and `issues: write` permissions); established canonical `.github/labels.yml` with 11 standard governance labels per GOVERNANCE.md §4.2.
- **Multi-Host Cloud-Sync & Gitignore Hardening**: Fortified `.gitignore` with comprehensive protection patterns against agent lock tokens (`LOCK.dev.*`, `LOCK.antigravity.*`, `LOCK.bugsearch.*`), multi-host conflict files (`*-IDEAPAD-GEI*`), and OS/task artifacts (`ehthumbs.db`, `TASKPLAN_*.md`).
- **PEP 621 Standard URLs & Pytest Tooling**: Registered canonical `Contributing` URL under `[project.urls]` in `pyproject.toml`; synchronized `norecursedirs` across `pyproject.toml` and `pytest.ini` with `.hypothesis`, `.turbo`, `.nyc_output`, and `.tox`.
- **Level 1 SBOM Stand 2026-10-03 Re-Audit**: Re-audited `THIRD_PARTY_LICENSES.md` and `THIRD_PARTY_LICENSES.txt` Stand 2026-10-03 with full verification of all 10 invariants (`INV-LOCAL-01` to `INV-SLA-10`), zero external runtime dependencies (`dependencies = []`), 100% zero-copyleft permissive stack, unprivileged `RunAsInvoker` guarantee, and 48h Security SLA.
- **Documentation & Badge Synchronization**: Refreshed test badges in `README.md` and `README_de.md` to 282 passed (100% green), added Contributing welcome badge, synchronized Verified date to `2026-10-03`, and updated `llms.txt` discovery index with 282-test baseline.
- **Automated Contract Tests**: Expanded `tests/test_metadata.py` with 6 new contract tests validating `CONTRIBUTING.md` invariants, `auto-assign.yml`, `label-sync.yml`, `.github/labels.yml`, `.gitignore` lock defenses, pyproject `Contributing` URL, and 2026-10-03 audit recency (Gesamtsuite auf 282 Tests ausgebaut, 100% grün).

### Changed (Pfad B Discoverability, Level 1 SBOM Stand 2026-09-30, Test Parity & Contract Hardening - 2026-09-30)

- **Level 1 SBOM Stand 2026-09-30 Re-Audit**: Re-audited `THIRD_PARTY_LICENSES.md` and `THIRD_PARTY_LICENSES.txt` Stand 2026-09-30 with full verification of all 10 governance and runtime invariants (`INV-LOCAL-01` to `INV-SLA-10`), Zero-Copyleft isolation guarantee (0% copyleft/reciprocal licenses), unprivileged `RunAsInvoker` non-elevation certification (`INV-SEC-02`), and reciprocal cross-referencing to canonical root `NOTICE`.
- **Bilingual Visual Architecture & Badges Parity**: Refreshed badges in `README.md` and `README_de.md` to `Verified-2026--09--30` / `Geprüft-2026--09--30` and re-verified 18-point dual reciprocal anchor parity (`sec-01`..`sec-18`) and ASCII Four-View Architectural Topology projection.
- **LLM Context & Discovery Index**: Synchronized `llms.txt` with Last-checked date `2026-09-30`, test verification baseline (274 tests passed, 100% green), and Level 1 SBOM companion references.
- **Local Marketing Log & Strategic Ledger**: Appended Section 9 in `MARKETING-LOG.txt` documenting the 2026-09-30 Pfad B audit, target personas verification, and competitive matrix parity.
- **Automated Contract Tests**: Updated `tests/test_metadata.py` contract tests for 2026-09-30 audit dates across Level 1 SBOM, llms.txt, and marketing logs.

### Changed (Pfad B Discoverability, Visual Topology, Level 1 SBOM Text Companion & Contract Tests - 2026-09-29)

- **Level 1 SBOM Standalone Text Companion**: Created `THIRD_PARTY_LICENSES.txt` as a zero-dependency plain-text companion to `THIRD_PARTY_LICENSES.md` adhering to PEP 639 standard (`license-files` in `pyproject.toml`), including complete license inventories, 10-invariant verification (`INV-LOCAL-01` to `INV-SLA-10`), and unabridged license texts (PSFL-2.0, MIT, BSD-3-Clause, Apache-2.0).
- **NOTICE & Attribution Cross-Referencing**: Updated `NOTICE` and `THIRD_PARTY_LICENSES.md` to reference both Markdown and plain-text companion files with updated audit date `2026-09-29`.
- **ASCII Four-View Architectural Topology**: Injected comprehensive ASCII Four-View Architectural Topology (`[VIEW 1: CLI ENTRY POINTS & AGENT ADAPTERS]`, `[VIEW 2: CORE MUTEX & FENCING LEASE ENGINE]`, `[VIEW 3: INTRA-HOST MULTI-AGENT TEAMS & CACHE PERSISTENCE]`, `[VIEW 4: AIR-GAP, RUNASINVOKER & SECURITY BOUNDARY]`) into Section 2 of both `README.md` and `README_de.md` (`[SICHT 1]` to `[SICHT 4]`).
- **18-Point Reciprocal Dual HTML Anchors**: Hardened all 18 numbered sections in both `README.md` and `README_de.md` with reciprocal dual HTML anchor tags `<a id="sec-01"></a>` through `<a id="sec-18"></a>` while strictly preserving legacy semantic anchor aliases.
- **PEP 621 Standard URLs & Topics Saturation**: Expanded `[project.urls]` in `pyproject.toml` with `"Third-Party Licenses (Text)"`, `"Level 1 SBOM"`, and `"Plain-Text License"`. Saturated `project.keywords` to 20/20 topics matching GitHub tags (added `"automation"`).
- **Discovery Context & LLM Synchronization**: Refreshed `llms.txt` timestamp to 2026-09-29 with updated test verification baseline (264 passing tests) and Level 1 SBOM text companion reference.
- **Contract Test Suite Expansion**: Extended `tests/test_metadata.py` with contract tests verifying 18-point dual anchors `sec-01`..`sec-18`, ASCII four-view topology in both READMEs, `THIRD_PARTY_LICENSES.txt` existence, 10 invariants INV-LOCAL-01..INV-SLA-10, PEP 639 license-files list, 20/20 topics saturation, and NOTICE cross-references.

### Changed (Pfad A Hygiene, CI Lifecycle Hardening, Fencing Tokens & Drift Reconciliation - 2026-09-26)

- **Fencing Tokens Integration**: Reconciled canonical repository implementation with deployed production tooling (`T-20260920-692115839`): added cooperative lease fencing (`fence` timestamp token in Epoch microseconds) written by `lock_create.py`, tracked via `lock_utils.lock_fence()`, and verified via `lock_utils.fence_status()` to prevent stalled agents from blind overwrites after TTL expiry.
- **Check-Dir Nonexistent Target Guard**: Hardened `lock_scan.py --check-dir` to validate path existence prior to evaluation (`T-20260922-626871087`), eliminating silent false-positive "free" (exit 0) results caused by path normalization on typo'd or stale directory arguments.
- **Cross-Platform Test Isolation**: Enhanced `tests/test_legacy_home_fallback.py` with OS-specific `%VAR%` environment variable expansion assertions (`if os.name == "nt":`), eliminating CI runner test flakes on Linux and macOS matrix targets.
- **CI Lifecycle Workflows**: Added `.github/workflows/welcome.yml` utilizing `actions/first-interaction@v3` (`timeout-minutes: 5`, least-privilege permissions, and concurrency group `welcome-${{ github.ref }}` with `cancel-in-progress: true`); hardened `.github/workflows/stale.yml` with concurrency group `stale-${{ github.ref }}` (`cancel-in-progress: true`).
- **Multi-Host Cloud-Sync & Gitignore Hardening**: Fortified `.gitignore` with comprehensive protection patterns against multi-host conflict files (`*-ASUS*`, `*-LAPTOP*`, `*-Mac Studio*`, `*-MacBook*`, `*-IDEAPAD*`, `*_WORKSTATION*`, `*_WORKSTATION-LG*`, `*-WORKSTATION.*`, `*-WORKSTATION-LG.*`), test/coverage caches (`.pytest_temp/`, `.pytest_tmp*/`, `.hypothesis/`, `.turbo/`, `.nyc_output/`, `.tox/`), OS artifacts (`Desktop.ini`), and canonical locks (`LOCK.user.*`, `LOCK.until.*`, `LOCK.condition.*`, `.automation-lock`, `!package-lock.json`).
- **PEP 621 Standard URLs & Pytest Tooling**: Added `Notice` URL under `[project.urls]` in `pyproject.toml`, configured `--basetemp=.pytest_temp` and `norecursedirs` across `pyproject.toml` and `pytest.ini` to protect Windows filesystem locks.
- **Third-Party License Audit & SBOM Recency**: Re-audited `THIRD_PARTY_LICENSES.md` Stand 2026-09-26 with Level 1 SBOM, unprivileged `RunAsInvoker` certification, and explicit cross-reference to the root `NOTICE` attribution file.
- **Deployment Verification**: Verified 100% zero-drift alignment against production deploy manifest via `bin/check_deployment.py` (all 11 files in parity).
- **Contract Test Suite Expansion**: Expanded `tests/test_metadata.py` with contract tests verifying `welcome.yml` workflow, `stale.yml` concurrency, fencing token functions, pyproject `Notice` URL, and audit recency.

## [1.6.3]

### Changed (Pfad B Discoverability, Visual Architecture & Level 1 SBOM Audit - 2026-09-20)

- **18-Point Bilingual Navigation Parity**: Restructured `README.md` and `README_de.md` quick navigation to the complete 18-point architecture standard with 100% bidirectional HTML anchor parity (`<a id="..."></a>`) preserving legacy backward compatibility aliases.
- **Visual Architecture & Dual Mermaid Lifecycle**: Introduced modern `flowchart TD` architecture topology across 4 decoupled tiers and comprehensive `sequenceDiagram` detailing end-to-end multi-agent locking, contested lock discovery, scoped parallelism, team sub-claims, and safe stale lock recovery (with `autonumber` and zero semicolons).
- **Target Personas & SEO Discovery Queries**: Codified 4 formal user personas (`[PERSONA-01]` to `[PERSONA-04]`) covering autonomous AI agent engineers, cloud-sync workspace developers, local-first air-gapped tool builders, and enterprise safety officers alongside high-intent search queries in both READMEs.
- **10-Dimension Comparative Matrix**: Integrated comparative evaluation matrix benchmarking `lock-master` against OS kernel locking (`flock`/`fcntl`), distributed locks (Redis Redlock/etcd), DB advisory locks (SQLite/PostgreSQL), and ad-hoc shell flag files across all 10 runtime invariants (`INV-LOCAL-01` to `INV-SLA-10`).
- **Level 1 SBOM & Notice Attribution**: Upgraded `THIRD_PARTY_LICENSES.md` to 2026-09-20 audit with a complete Level 1 Software Bill of Materials (SBOM), Invariant Cross-Reference Matrix table, RunAsInvoker non-elevation certification, and added formal `NOTICE` attribution file in the repository root.
- **Statutory Notice & Liability Limitation (§ 521 BGB)**: Formalized German statutory liability disclaimer (§ 521 BGB Gefälligkeitsrecht / unentgeltliche Schenkung, Vorsatz und grobe Fahrlässigkeit) in Section 18 of both READMEs.
- **PEP 639 Standard Compliance**: Updated `pyproject.toml` with `license-files = ["LICENSE", "NOTICE", "THIRD_PARTY_LICENSES.md"]` and added keywords `zero-egress`, `ellmos-ai`, and `open-bricks`.
- **Contract Test Suite Expansion**: Added automated contract tests in `tests/test_metadata.py` verifying 18-point dual navigation anchors, target personas, comparative matrix, Level 1 SBOM, RunAsInvoker guarantee, § 521 BGB disclaimer, NOTICE attribution, and semicolon-free Mermaid diagrams.

### Changed (AI Security & Dependency Audit - 2026-09-18)

- **PEP 639 License Standard Compliance**: Formally declared `license-files = ["LICENSE", "THIRD_PARTY_LICENSES.md"]` and explicit `dependencies = []` (guaranteeing zero external runtime dependencies) in `pyproject.toml`. Added `[project.optional-dependencies]` dev tooling (`pytest>=8.0`, `ruff>=0.6.0`).
- **Gitignore Security & Credential Hardening**: Fortified `.gitignore` with strict protection patterns against certificates, private keys (`*.pem`, `*.key`, `*.pfx`, `*.p12`, `*.crt`, `*.cert`, `*.csr`), auth tokens, secrets, credentials (`*.token`, `*.secret`, `credentials.json`, `secrets.json`, `.npmrc`, `.pypirc`), SSH keys (`id_rsa*`, `id_ed25519*`, etc.), and environment configurations (`*.env`).
- **Security SLA 30-Day Remediation Commitment**: Codified the explicit 30-day remediation SLA commitment in `SECURITY.md` (English and German) and updated `THIRD_PARTY_LICENSES.md` audit metadata.
- **Contract Test Suite Expansion**: Added automated contract tests in `tests/test_metadata.py` validating PEP 639 license-files, zero runtime dependencies, gitignore security patterns, 30-day remediation SLA, and zero hardcoded secrets/personal paths AST scan.

### Changed (Pfad A Hygiene & CI Hardening - 2026-09-16)

- **CI Workflow Execution Guardrails**: Added `timeout-minutes: 15` execution guardrail to the `tests:` job in `.github/workflows/tests.yml` to prevent runaway matrix runners.
- **Automated Stale Issues & PRs Lifecycle**: Configured `.github/workflows/stale.yml` using `actions/stale@v9` with `timeout-minutes: 10`, 30-day issue stale, 45-day PR stale, and exempt labels (`pinned`, `security`, `proposal`, `feature`, `rfc`).
- **Multi-Host Cloud-Sync & Gitignore Hardening**: Extended `.gitignore` against multi-host synchronization conflict patterns (`* (kopie)*`, `* (Kopie)*`, `* (copy)*`, `* (Copy)*`, `*conflicted copy*`, `*-WORKSTATION*`, `*-WORKSTATION-LG*`, `*-ASUS-GEI*`, `*.orig`, `*.rej`, `uv.lock`).
- **LLM Context & Discovery Synchronization**: Refreshed `llms.txt` timestamp to 2026-09-16 with updated verification notes and 228 passing tests baseline.
- **Contract Test Suite Expansion**: Extended `tests/test_metadata.py` with 4 automated contract tests validating CI timeout minutes, stale workflow configuration, multi-host gitignore patterns, and changelog recency.

### Changed (Pfad B Discoverability & Design - 2026-09-11)

- **Bilingual 15-Point Quick Navigation**: Restructured `README.md` and `README_de.md` quick navigation to the complete 15-point architecture standard with 100% bidirectional anchor parity.
- **Codified Governance & Runtime Invariants**: Formalized 10 system-wide invariants (`INV-LOCAL-01` to `INV-SLA-10`) guaranteeing 100% local-first zero-egress operation, unprivileged user mode, fail-closed lock semantics, hierarchical scopes, team locks, deterministic TTL, declarative permissions, and dual security SLAs.
- **Third-Party License Transparency Notice**: Authored `THIRD_PARTY_LICENSES.md` auditing runtime (Python standard library only) and development tooling (pytest, ruff, setuptools, flask, anyio) with 100% permissive open-source licenses and zero copyleft/AGPL.
- **Marketing & Target Personas Audit**: Created `MARKETING-LOG.txt` detailing 4 core target personas, bilingual high-intent discovery search queries, competitive matrix (vs. OS flock, Redis Redlock, SQLite advisory locks), and strategic discoverability roadmap.
- **PEP 621 Standard Ecosystem URLs**: Added URLs for `Third-Party Licenses`, `Marketing Log`, and `LLM Ready` under `[project.urls]` in `pyproject.toml`, and set `addopts = "-ra -v"`.
- **LLM Context & Metadata Parity**: Synchronized `llms.txt` with latest verification baseline (212 passed tests, 100% green), runtime invariants, and documentation cross-references.
- **Contract Test Suite Expansion**: Extended `tests/test_metadata.py` with rigorous contract tests verifying bilingual anchor parity, invariant contracts, license audit files, marketing logs, and pyproject URLs.

### Changed (Pfad A Hygiene - 2026-09-09)

- **CI Workflow Hardening**: Configured GitHub Actions workflow concurrency control (`cancel-in-progress: true`) and bytecode compilation pre-test validation gate (`python -m compileall -q .`) across all matrix targets in `.github/workflows/tests.yml`.
- **PEP 621 Standard Ecosystem URLs & Pytest Tooling**: Added `Parent Organization` (`https://github.com/ellmos-ai`) and `Umbrella Ecosystem` (`https://github.com/open-bricks`) URLs to `pyproject.toml`; added declarative `[tool.pytest.ini_options]` (`testpaths = ["tests"]`, `pythonpath = ["."]`).
- **Gitignore Resilience**: Added ignore patterns for cloud synchronization conflicts (`*.sync-conflict-*`, `*.conflict`, `*-CONFLIT-*`, `*-conflict-*`), packaging / wheelhouse smoke artifacts (`wheelhouse/`, `.wheel-smoke/`), and temporary files (`*.tmp`, `*.bak`, `*.log`).
- **Bilingual Security Policy Alignment**: Updated `SECURITY.md` supported versions table from legacy 1.5.x to 1.6.x, added roof organization security contact `security@open-bricks.org` alongside `security@ellmos.ai`, `support@lukasgeiger.com` and `lukas@open-bricks.org`, and codified the 48-hour response and 5-business-day triage SLAs in both English and German.
- **LLM Context & Discovery Synchronization**: Refreshed `llms.txt`, `README.md`, and `README_de.md` timestamps to 2026-09-09 with updated verification notes (206+ passed tests, bytecode gate, CI concurrency).
- **Automated Contract Tests**: Expanded `tests/test_metadata.py` with contract tests verifying gitignore conflict hygiene, CI concurrency/compileall gates, PEP 621 ecosystem URLs, and security policy SLAs.

### Added

- **`lock_scan.py --check-dir`, ported to this canonical module** (it had
  only ever existed in a deployed copy outside this repo, confirmed via
  `git log -S check_dir --all` -> zero hits before this release). A fast,
  worktree-aware lock check for exactly one directory: if the directory is
  a linked git worktree, its main clone is checked too
  (T-20260903-592302105). Same behaviour/exit codes as the deployed copy
  it was ported from (0 = free, 1 = a LOCK file applies).
- **Git hook guards for `--check-dir`** (T-20260906-910508487).
  `lock_utils.git_hook_guards()` resolves the effective hooks directory via
  `git rev-parse --git-path hooks` (honors `core.hooksPath` and
  per-worktree config exactly as git itself would), lists any
  `pre-push`/`pre-commit`/`pre-receive` hook present, and flags the known
  Build-Week-Judging embargo hook signature. If `core.hooksPath` points at
  a directory that does not exist on the current host, that is reported as
  its own structural note instead of looking like "no hooks configured" --
  found in practice on an OneDrive-shared `.git` whose hooksPath was
  hardcoded to a different host's user profile.
  New `--strict` flag: without it, guard hooks are reported as a warning
  and the `--check-dir` exit code is unchanged (0/1); with it, "free of
  LOCK files but a guard hook present" becomes its own exit code (2).
  LOCK-SYSTEM.md gained a "third, invisible tier" section.
  18 tests added in `tests/test_check_dir.py`.

### Fixed

- **`test_utc_offset_is_converted_to_local_time` no longer assumes the test
  runner's local timezone is CEST** (T-20260906-803989378). The test
  asserted a hardcoded expected local hour for an offset-aware
  `not_before` value; that only held on a system whose local timezone is
  CEST (UTC+2) and failed on every GitHub-hosted CI runner (ubuntu/macos/
  windows all default to UTC there) -- this test had been failing on 100%
  of CI runs (0/12 matrix jobs green) since it was introduced, unnoticed
  because the author's own machine happened to be in CEST. Root cause was
  in the test, not in `lock_utils.lock_not_before()`: converting an
  offset-aware timestamp to naive LOCAL time is the documented, intentional
  contract (so it can be compared with `datetime.now()`), not a bug. Fixed
  by computing the expected value independently per-run instead of
  hardcoding it, so the test is correct under any local timezone; a second
  test added for a date on the other side of the European DST boundary.
  Also added direct coverage for `lock_scan._format_remaining()` (the
  "Restzeit" display string), which had no dedicated test before.

## [1.6.2]

### Added

- **New field `release_mode: all | any` for until locks that also set
  `release_condition`** (T-20260903-476807738). Deadline and condition are
  combined through fields, not through name grammar — the previously
  considered variants (`LOCK.until.and.condition.*`,
  `LOCK.until.or.condition.*`, ...) were explicitly rejected. `all` (default,
  backward-compatible) requires both; since the condition is free text the
  tool cannot verify it, so `is_expired()` does not auto-release on the
  deadline alone (fail-closed) — the file stays for a human/agent to check,
  same as a condition lock. `any` lets the deadline alone release it, leaving
  the condition side to a human/agent. Invalid values fall back to `all`.
  Locks without a `release_condition` field are unaffected. 7 tests added to
  `tests/test_until_lock_system.py`; suite 175 -> 182 passed.

## [1.6.1]

### Fixed

- **Ambiguous lock names are now fail-closed.** A name that reads as if lock
  types were combined (`LOCK.until.and.condition.<scope>.txt`,
  `LOCK.user.condition.<scope>.txt`, ...) used to be read as the first marker
  plus an odd scope, with the second marker silently ignored — so whoever wrote
  it intending "both" got the WEAKER lock, released as soon as the deadline
  passed. Such names now never expire, are never pruned, and `lock_scan.py`
  prints an explicit warning pointing at the field-based alternative
  (`not_before` + `release_condition`). Only whole segments count, so a scope
  like `publication-and-claim-edits` stays valid.
  New helper `lock_utils.is_ambiguous_lock()`; `lock_name_parts()` gained an
  `ambiguous` key on every branch. 8 tests in
  `tests/test_ambiguous_lock_names.py`; suite 167 -> 175 passed.


## [1.6.0]

### Added

- **New lock type: until locks (`LOCK.until(.<scope>).txt`)** — they hold until an
  ABSOLUTE moment stated in the mandatory `not_before` field, instead of for a
  relative duration or until a free-text condition. Motivating case: competition
  judging holds, where the release moment is a calendar date weeks away that
  nobody wants to write as `expires_after: 900h`.
  - `not_before` accepts ISO with or without a UTC offset
    (`2026-10-08T12:00-07:00`); offset-aware values are converted to local time,
    values without an offset are read as local time.
  - **Fail-closed:** a missing or unparsable `not_before` means the lock never
    expires — a typo can only lock too long, never release too early.
  - **First type to separate expiry from protection.** It *does* expire by time,
    so a guard stops watching that project by itself; the file is *still*
    protected from prune and bulk-unlock, so the human decision and the evidence
    obligation in `release_condition` outlive the deadline.
  - New helpers `lock_utils.is_until_lock()` and `lock_utils.lock_not_before()`.
    `lock_scan.py` reports the remaining time plus the moment
    (`35d 4h (until 2026-10-08T21:00)`) and flags a missing `not_before`.
  - 12 tests in `tests/test_until_lock_system.py` covering recognition, expiry at
    the moment, both fail-closed paths, timezone conversion, protection from
    prune after expiry, and a regression guard for the other lock types.


## [Unreleased]

- Fixed the watcher CLI to reuse the daemon's UTF-8 stdio hardening. On Windows,
  `status --json` now emits parseable UTF-8 without `PYTHONIOENCODING`, including
  lock data with Greek characters and German umlauts.
- CI metadata tests now use the `tomli` compatibility import on Python 3.10,
  matching the repository's declared `>=3.10` support.

### Added

- **Team-Lock CLI (`team-lock/team_lock.py`)**: Atomic management of presence, file, tool, and message claims inside `LOCK.team.<host>.txt` files.
  - Command-line interface with `claim-presence`, `claim-file`, `claim-tool`, `add-message` and their respective `release-*` counterparts.
  - Introduces atomic resource bundles for files and tools: validation and conflicts are resolved before the single-file transaction is persisted.
  - Preserves FIFO priority for overlapping waiters and keeps consecutive bundles from the same agent distinct through a file-local order number.
  - Serializes local writers with `msvcrt.locking` on Windows or `flock` on POSIX, then uses a unique, flushed and synced temporary file plus `os.replace`.
  - The persistent `.guard` sibling contains no state and is intentionally not unlinked; the operating system releases its advisory lock when the process exits.
  - Public API and CLI reject invalid agents, separators, absolute/traversing paths, non-contained lock paths, and malformed active sections before writing.
  - Root shim, installable package and `lock-master-team` console entry point added.

- **Discoverability, Multi-OS CI Workflow, Bilingual Security Policy & Contract Parity (2026-08-21)**:
  - Modernized `pyproject.toml` with PEP 621 classifiers for Python 3.13, OS Independent, POSIX Linux, Microsoft Windows, MacOS, Topic Systems Administration, and comprehensive project URLs (Homepage, Documentation, Repository, Bug Tracker, Changelog, Security).
  - Upgraded GitHub Actions CI workflow (`.github/workflows/tests.yml`) to multi-OS matrix (`ubuntu-latest`, `windows-latest`, `macos-latest`), Python `3.10`–`3.13`, pip caching, and automated `ruff check .` linting.
  - Rewrote `SECURITY.md` into an authoritative bilingual security policy (EN & DE) declaring Zero-Egress / Local-First filesystem guarantees, unprivileged User-Mode operation (Non-Elevation), atomic file writes, path traversal boundaries, and direct security contacts (`security@ellmos.ai`, `support@lukasgeiger.com`, `lukas@open-bricks.org`).
  - Added structured Quick Navigation in `README.md` and `README_de.md` linking directly to architecture, lifecycle, configuration, tests, security policy, and sibling tools.
  - Added an interactive bilingual Mermaid Sequence Diagram illustrating the Multi-Agent Team-Lock, Granular File-Claim, Expiry, and Contested Resolution lifecycle.
  - Synchronized Shields.io badges across English and German READMEs (CI status, Pytest 124 passed, Python 3.10-3.13, Platforms, Zero-Egress, Local-First, Version 1.5.1, MIT, llms.txt, ellmos-ai ecosystem, open-bricks umbrella).
  - Expanded Sibling Ecosystem tables with `system-gap-master`, `system-explorer`, `open-compute-mcp`, `ellmos-filecommander-mcp`, `ellmos-codecommander-mcp`, `n8n-manager-mcp`, `CleanMarkdown`, `PDFtoPDFocr`, and `open-bricks`.
  - Updated `llms.txt` timestamp to `2026-08-21` and verified test status (124 passed).
- **Package Metadata & Build Hardening (PEP 621 / PEP 639)**:
  - Updated `pyproject.toml` to standard SPDX string license definition `license = "MIT"` and removed deprecated `License :: OSI Approved :: MIT License` classifier to eliminate setuptools deprecation warnings.
  - Added explicit `[tool.setuptools]` configuration with `py-modules` to support modern flat-layout builds without collision.
  - Added `MANIFEST.in` ensuring complete source distribution bundles with all stack submodules (`pure-locking`, `permission-control`, `team-lock`, `assets`).
  - Added `mobile_icons/` to `.gitignore` to prevent generated mobile icon artifacts from polluting git working tree.
  - Added `tests/test_package_metadata.py` with 4 automated regression tests.
- **Discoverability, README-Design, Badges & Metadata Parity Check (2026-08-16)**:
  - Synchronized badges across `README.md` & `README_de.md` (Pytest 120 passed, Version 1.5.1, Python 3.10+, Ecosystem `ellmos-ai`, Umbrella `open-bricks`, `llms.txt` indexed).
  - Added bilingual Ecosystem & Sibling Tools matrix tables referencing multi-agent infrastructure (`ticket-master`, `clutch`, `coma`, `swarm-ai`, `gardener`, `prompt-evidence-collector`, `policy-registry`, `sqlite-transit-sync`, `workflowhooker`, `memoryhooker`, `DevCenter`, `CodeBox`, `safe-start-for-codex`, `automation-master`).
  - Added PEP 621 `[tool.ruff]` and `[tool.ruff.lint]` configuration in `pyproject.toml`.
  - Harmonized repository URLs across all submodule manifests (`ellmos-module.v2.json`, `pure-locking`, `permission-control`, `team-lock`) to `https://github.com/ellmos-ai/lock-master`.
  - Implemented automated metadata, documentation, manifest, and discoverability parity test suite in `tests/test_metadata.py` (6 tests).
  - Updated `llms.txt` timestamp to `2026-08-16` with verified 120-test count and enhanced search disambiguation.
- **`pure-locking/contested.py`** — resolution of simultaneous claims over a

  synced folder: quarantine, recheck, deterministic loser rule (earliest
  `created`, host order as tiebreak). Three-stage cloud detection: an optional
  external prober (FileCommander-style, *asked* rather than required), Windows
  placeholder attributes, path hints. The procedure does not run always but when
  it pays off (cloud folder **and** automation) — attempt rather than abstain.
- `lock_create.py`: `--contested`, `--no-contest`, `--quarantine`,
  `--verbose-contest`. Exit code 3 = claim lost, own lock removed.
- 26 tests in `tests/test_contested.py`, including the invariant "exactly one
  winner across a shared view" and "an expired own claim never wins".

### Changed

- **`lock_create.py` creates locks exclusively** (`open("x")`) instead of
  `exists()`-check-then-write. Between check and write there was a window in
  which two processes create the same file and both consider themselves the
  holder. `--force` still overwrites.
- `created` is now written with seconds. At minute granularity near-simultaneous
  claims land in the host tiebreak, where the same host loses structurally every
  time. `_parse_created` has always accepted seconds, so this is not a format
  break.
- `LOCK-SYSTEM.md`: new section "Contested Locks: Simultaneous Claims Over a
  Synced Folder".

Origin: moved here from `ellmos-ai/system-auditor` (audit host lock). There
exclusion was unwanted — parallel audits are the product — while here exclusion
is the purpose.

## [1.5.1] - 2026-07-28

### Added

- `lock_status.py` CLI utility and `pure-locking/lock_status.py` implementation for per-project lock status checks (Exit 0 = no lock / free, Exit 1 = locked, Exit 2 = error). Supports `--json` output and alternative `--project <path>` argument. Unit test suite added in `tests/test_lock_status.py`.

## [Unreleased]

### Added

- A loopback HTTP integration regression for the watcher: it starts the real
  server on an ephemeral port and verifies allowed GET/POST handling plus
  rejected DNS-rebinding Host headers.
- Watcher UI controls for protected user-lock creation/removal and guarded
  bulk-lock/bulk-unlock preview and commit flows.
- An opt-in stale-lock notification hook: `LOCK_MASTER_PRUNE_WEBHOOK_URL` or
  `--webhook-url` sends one JSON event after real removals.

### Fixed

- `load_config()` now expands `~` and environment variables (`%USERPROFILE%`, `$HOME`) in configured `roots[].path`, `caches[].path` and `caches[].filter_prefix`. Previously such entries stayed literal strings, `Path.exists()` returned False and the root was skipped **silently** — no exception, no warning, just fewer results. Observed 2026-08-01 on a consumer whose `lock_roots.json` referenced all OneDrive roots via `%USERPROFILE%`: the watcher reported 2 instead of 12 active locks. A lock watcher that misses locks is worse than none, because it reports false safety. Regression tests in `tests/test_config_path_expansion.py`.
- `watcher/cache_writer.py` called `lock_scan.write_caches()` with the two-argument signature while this module's version requires `config` as a third argument, breaking the cache write path with `TypeError`. The call now adapts to either signature.
- `_pid_is_running()` (in `watcher/lock_watcher.py` and `watcher/cache_writer.py`) queried `tasklist` via `subprocess` and read `result.stdout`. Under `pythonw.exe` there is no standard output, so `stdout` is `None` and `.splitlines()` raised `AttributeError` — the daemon could not be started windowless whenever a recent heartbeat was still present in `daemon_status.json`, which is exactly the restart case. Replaced by a `ctypes`/`OpenProcess` check: no console required, no window, and considerably faster. Simply guarding against `None` would have been wrong — it would make the function always return False and thus permit duplicate daemons.
- Fixed hardcoded static timestamp in `tests/test_watcher_resilience.py` (`test_real_lock_appears_and_disappears_across_scans`) by using dynamic ISO timestamps to prevent test failure on non-July-27 run dates.

### Changed

- Cleaned up unused imports and ambiguous variable names across pure-locking/watcher and test suites (`ruff check` 100% clean). Synchronized Pytest test badges (88 passed) in `README.md` & `README_de.md` and updated `llms.txt` verification timestamp to `2026-08-14`. [2026-08-14]
- Refreshed `llms.txt` `Last-checked` timestamp to `2026-08-04`, synchronized Pytest badges (81 passed) and added organisation (`ellmos-ai`) & umbrella (`open-bricks`) badges in `README.md` & `README_de.md`. [2026-08-04]

## [1.5.0] - 2026-07-27

### Fixed

- Portable watcher startup now supports `LOCK_MASTER_ROOTS_FILE` and
  user-neutral discovery of an existing OneDrive `_scripts/lock_roots.json`.
  Missing configuration fails with an actionable diagnostic instead of a bare
  `FileNotFoundError`.
- Daemon heartbeats run independently from full scans. A blocked filesystem scan
  can no longer freeze process health reporting.
- The API reports `degraded` when scan progress or the last completed scan is
  stale, even while the daemon heartbeat is fresh.
- User and condition locks receive no nominal expiry timestamp, and the watcher
  database excludes both types from automatic expiry as a second defence.
- The Windows launcher uses a `ping` delay that works with redirected stdin
  instead of `timeout /t`.

### Added

- Eight resilience regressions covering roots discovery, missing-config
  diagnostics, heartbeat progress during a stuck scan, real scan roundtrips,
  stale-scan health, protected-lock expiry and launcher behavior.

## [1.4.4] - 2026-07-27

### Maintenance & Technical Hygiene

- **Version Alignment**: Synchronized `VERSION` file (`1.4.4`) and `pyproject.toml` (`1.4.4`) metadata with actual project state.
- **Pytest Config Clean-up**: Consolidated test configuration in `pytest.ini` and eliminated redundant `[tool.pytest.ini_options]` in `pyproject.toml` to remove CLI warning output.
- **LLM & Readme Index Refresh**: Updated LLM indexing timestamps (`2026-07-27`) across `llms.txt`, `README.md`, and `README_de.md`.

## [1.4.3] - 2026-07-26

### Added & Improved

- **Mermaid Diagrams**: Added visual multi-agent lock detection lifecycle flowcharts to `README.md` and `README_de.md`.
- **Badges & Callouts**: Added Pytest 64-passed status badge and refreshed LLM indexing date (`2026-07-26`) in `llms.txt`, `README.md`, and `README_de.md`.

## [1.4.2] - 2026-07-25

### Added & Improved

- **Pyproject Metadata**: Added standardized `pyproject.toml` (PEP 621) with package metadata, URLs, keywords, and `pytest` configuration (`[tool.pytest.ini_options]`).
- **Discoverability & Badges**: Added Shields.io badges (Python, License, Multi-Agent Lock Protocol, LLM Indexing) and LLM indexing callouts (`> [!NOTE]`) to `README.md` and `README_de.md`.
- **LLM Index Refresh**: Updated `llms.txt` header timestamp to `2026-07-25`.

## [1.4.1] - 2026-07-04

### Fixed

- **Watcher daemon no longer crashes on its first scan.** `watcher/scanner.py`
  called five `lock_utils` helpers that only existed in a downstream fork of the
  library, not in this repo (`lock_name_parts`, `lock_type_from_name`,
  `normalize_lock_fields`, `parse_team_lock_sections`, `compute_expires_at`) —
  any tree containing a single `LOCK*.txt` killed the daemon with an
  `AttributeError` within one scan interval. The helpers are now part of
  `lock_utils.py`, and the daemon loop additionally guards full scans and quick
  checks so one failing scan can never terminate the process.
- **Watcher DB accepts user and condition locks.** The `locks` table CHECK
  constraint only knew `exclusive/team/legacy`, so v1.3.0 user locks and v1.4.0
  condition locks could never be persisted (`IntegrityError`). New databases use
  the extended constraint; existing databases are migrated automatically
  (table rebuild, rows preserved).
- **Web UI: Host-header validation against DNS rebinding.** All HTTP handlers
  now verify that the `Host` header is a loopback address (`127.0.0.1`,
  `localhost`, `[::1]`, with the served port). Previously GET endpoints
  (`/api/locks`, `/api/room-file/...`, `/api/settings`, ...) were readable by a
  malicious web page via DNS rebinding; the earlier CORS fix only covered
  write endpoints.
- `permissions.py`: rule matching is now platform-consistent and deliberately
  case-insensitive everywhere (`fnmatchcase` + casefold) — previously the same
  `LOCK.permissions.json` decided differently on Windows vs. POSIX, and deny
  rules could be bypassed by letter case on POSIX. Prefix rules (`rm:*`) now
  respect word boundaries and no longer capture e.g. `rmdir`.
- `lock_scan.py`: cache `filter_prefix` now matches on path-segment boundaries
  (`.../SOFTWARE` no longer leaks locks from `.../SOFTWARE-ARCHIVE`).
- `watcher/rooms.py`: notes filename validation uses `fullmatch` (an embedded
  trailing newline no longer passes).
- `watcher/web_server.py`: invalid `limit` query values return 400 instead of
  an unhandled traceback.

### Added

- `lock_create.py`: convenience script that stamps a new `LOCK*.txt` (exclusive,
  scoped, team, user, condition) with validation and overwrite protection.
- GitHub Actions CI (`.github/workflows/tests.yml`): pytest on Python
  3.10–3.13, Ubuntu + Windows.
- 19 new tests (suite 45 → 64): scanner/storage regression tests including a
  CHECK-constraint migration test, host-validation tests, permissions matching
  tests, cache filter tests, and full `lock_create.py` coverage.

## [1.4.0] - 2026-07-04

### Added

- **Condition Locks** (`LOCK.condition.txt` / `LOCK.condition.<scope>.txt`): condition-based,
  operation-scoped locks. They do NOT expire by time; they hold until the condition in the
  required `release_condition:` field is fulfilled. Prune and bulk-unlock never touch them.
  Unlike user locks, any agent may remove a condition lock once it has verifiably fulfilled
  the release condition (documenting the fulfilment when removing). New helpers in
  `lock_utils.py`: `is_condition_lock()`, `locked_operations()`; `scope_from_name()`
  understands the `condition` marker; `is_protected_lock()` now covers user + condition locks.
- **`operations:` field** (comma-separated): names the operations a lock forbids
  (e.g. `operations: publish-release, registry-upload`); everything not listed remains
  explicitly allowed. Primary use case: block a specific release/upload pipeline until
  review follow-ups are done, while normal development stays unrestricted.
- `lock_scan.py` reports type-aware status: `until condition met: ...` for condition
  locks, `user-held (no time expiry)` for user locks, and exposes `operations` /
  `release_condition` in JSON output.
- Test suite: `tests/test_condition_lock_system.py` (naming, protection, no-expiry,
  active-listing, operations parsing).

### Fixed

- **Protected locks never expire by time** in `lock_utils.is_expired()`: previously a
  nominally expired user lock dropped out of `active_locks()` / `lock_scan.py` output even
  though the spec defines user locks as valid until the user removes them. Protected locks
  (user + condition) now always report as active until removed.

---

## [1.3.0] - 2026-06-27

### Added

- **User Locks** (`LOCK.user.txt` / `LOCK.user.<scope>.txt`): user-owned full locks that are
  removed ONLY by the user (manually or via the watcher GUI). Agents and the stale-cleanup
  never touch them, even when nominally expired. New helpers in `lock_utils.py`:
  `is_user_lock()`, `is_protected_lock()`, `is_prunable()`; `scope_from_name()` understands the
  `user` marker.
- **`LOCK.permissions` permission scheme** (`permissions.py` + `LOCK_PERMISSIONS_TEMPLATE.json`):
  agent-neutral, folder-scoped allow/deny/ask rules (syntax borrowed from `.claude` —
  `Bash(...)`, `Read(...)`, `mcp__x__*`), readable by all agents. `evaluate()` precedence
  deny > ask > allow > default.
- **Bulk lock / immediate lockdown** (`bulk_lock.py`): guard-protected (`commit` flag),
  idempotent, reversible (`created_by: bulk` marker + session manifest). Never touches user
  locks — a folder holding a (even expired) user lock is treated as permanently locked.

### Changed

- `prune_stale_locks.py` now uses `is_prunable()` — user locks are never pruned.

### Notes

- Mirrored from the running `_scripts/` instance (canonical there); this module is the
  user-neutral publishable copy.

## [1.2.0] - 2026-06-19

### Added

- **Team Locks** (`LOCK.team.<host>.txt` / `LOCK.team.<scope>.<host>.txt`): new lock
  type for coordinating multiple agents within the same system. A Team Lock bundles four
  structured sections -- presence log, file/folder claims + queue, tool/MCP claims + queue,
  and messages/tips -- in a single file. Other systems treat the file as an Exclusive Lock.
- **`TEAM_LOCK_TEMPLATE.txt`**: ready-to-use template for Team Locks with all four required
  sections, inline comments, and neutral placeholders.
- **Cloud-Ready support**: Team Locks are designed for shared filesystems (OneDrive, Dropbox).
  Rename-based claiming is atomic on NTFS / most cloud-sync filesystems. Conflict-copy handling
  documented in `LOCK-SYSTEM.md`.
- `is_team_lock(name)` in `lock_utils.py`: returns `True` for `LOCK.team.*` filenames.

### Changed

- **Detection regex** updated from `^LOCK(\.[^.]+)?\.txt$` to
  `^LOCK(\.[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)*)?\.txt$` to support multi-segment names
  (e.g. `LOCK.team.LAPTOP.txt`, `LOCK.team.frontend.SERVER-01.txt`).
- `scope_from_name()` updated: Team Locks return the correct component scope
  (or `'project'` when no component segment is present).
- `LOCK-SYSTEM.md`: added "Lock Types: Exclusive vs. Team" section with coordination rules,
  cloud-sync guidance, and conflict-copy handling.
- `README.md` (EN) and `README_de.md` (DE): added Team Lock and Cloud-Ready sections,
  updated scope convention table, updated file tree.
- `llms.txt`: added Team Lock and Cloud-Ready entries; updated `Last-checked` to 2026-06-19.

## [1.1.0] - 2026-06-16

### Added

- **`host` field** in the LOCK file format (optional): the machine/hostname that
  holds the lock, for cross-system coordination — makes visible **which** system
  locked an area. Backwards compatible: `lock_host()` accessor returns `None` when
  the field is absent. Documented in `LOCK-SYSTEM.md`, `LOCK_TEMPLATE.txt` and READMEs.
- `host_is_reachable()` stub in `prune_stale_locks.py` (prepared hook for future
  host-reachability-aware stale cleanup, e.g. via Tailscale ping; not yet active).

## [Unreleased]

### Added

- Optional `watcher/` integration: localhost daemon, SQLite-backed event/history
  store, REST API, static Web UI, room map, user lock creation, prune action,
  cache refresh, daemon heartbeat, and same-host singleton detection.
- `watcher/README.md` documenting runtime data, start commands, CLI, API, and
  scan model.

### Fixed

- Hardened watcher web API path and header handling for CodeQL path-injection
  and HTTP response-splitting findings.

### Documentation

- Added README entry tables and discovery/disambiguation context for multi-agent
  workspace locking, Codex/Claude/Gemini coordination, and `LOCK*.txt` search.
- Standardized `llms.txt` with `Last-checked`, Audience, Search Phrases, and
  Disambiguation sections.

## [1.0.0] - 2026-06-14

### Added

- `lock_utils.py` -- canonical library for LOCK file parsing, scope detection, expiry logic
- `lock_scan.py` -- read-only system-wide active-lock overview; config-driven cache output via `--write-cache`
- `prune_stale_locks.py` -- remove expired LOCK*.txt files with `--dry-run` support
- `LOCK_TEMPLATE.txt` -- copy-paste template for creating a new lock file
- `lock_roots.example.json` -- annotated example configuration with placeholder paths
- `LOCK-SYSTEM.md` -- canonical spec: lifecycle, tiers, format reference, script usage
- `tests/test_smoke.py` -- smoke tests: scope detection, expiry logic, dry-run prune
- `README.md` (EN) and `README_de.md` (DE) -- project documentation
- `SECURITY.md` -- vulnerability reporting policy
- `llms.txt` -- machine-readable project summary for LLM tools
- MIT License
