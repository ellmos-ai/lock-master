# LOCK-SYSTEM -- Project Locks for Multi-Agent Coordination

> **German version:** `LOCK-SYSTEM_de.md` in this repository (language tier Core per P-006:
> DE + EN). It additionally carries the host-near operating sections of the system this was
> extracted from and is the source deployed to `<OneDrive>/_scripts/LOCK-SYSTEM.md`. Keep
> both in step: a rule that reaches only one of them reaches only half its readers
> (T-20260913-633163908). [2026-09-13]

**Scope:** All project roots listed in your `lock_roots.json`.
**Canonical spec:** This file. Script-level docs are in the individual `.py` files.
**Updated:** 2026-06-25

---

## Purpose

Central coordination principle for parallel work by multiple agents, automated
loops, or humans: a `LOCK*.txt` file in a project directory signals that the
project or a component is in use -- no agent or automated loop modifies that
area while a valid, non-expired lock exists.

---

## Quick Overview: Who Holds What?

Fastest ways to see active locks (in order of speed):

1. **Search tool (fastest, live):** search for `LOCK*.txt` files in the
   relevant root using your file-search tooling.
2. **Cache file (no scan needed):** read the auto-generated per-host cache `LOCK-CACHE.<HOST>.md`
   (written by `lock_scan.py --write-cache`).
3. **Script:** `python lock_scan.py` (read-only list) or
   `python lock_scan.py --write-cache` (refresh cache).

The `LOCK*.txt` files themselves are always authoritative; the cache is a
derived quick-index only.

---

## Optional Watcher / Web UI

`pure-locking/watcher/` provides an optional local daemon, REST API, and browser
UI. It uses the same scripts and config from `pure-locking/`:

- `lock_roots.json`
- `lock_scan.py`
- `lock_utils.py`
- `prune_stale_locks.py`

The watcher does not change the protocol. `LOCK*.txt` files remain the
authoritative source of truth; SQLite, generated caches, REST responses, and
the UI are derived views.

Runtime data is stored outside the repository by default:

```text
~/.lock_master_watcher/watcher.db
~/.lock_master_watcher/daemon_status.json
```

Override with `LOCK_MASTER_WATCHER_DATA=/path/to/runtime`.

Start from the repository root:

```bash
python pure-locking/watcher/lock_watcher.py --update-cache
python pure-locking/watcher/web_server.py --port 8095
```

Windows shortcut:

```bat
pure-locking\watcher\START.bat
```

Open `http://127.0.0.1:8095`. The web server is intended for local use only.

Watcher scan model:

- full scan at the earliest every 60 seconds; after each scan the daemon pauses at least 4x the measured scan duration (`FULL_SCAN_IDLE_FACTOR`)
- quick check of known active locks every 20 seconds
- daemon heartbeat every 5 seconds
- directory statistics every 15 minutes
- same-host singleton detection through PID and heartbeat

---

## Scope via Filename and Explicit Protected Paths

- `LOCK.txt` -- entire project locked (scope = `project`).
- `LOCK.<scope>.txt` -- names a component; the free-form name does **not**
  prove a filesystem path. New scoped locks declare actual protected paths
  using `--path` and the versioned fields below. Existing locks without those
  fields conservatively block the whole containing directory.
- `LOCK.team.<host>.txt` -- Team Lock for the whole project (see below).
- `LOCK.team.<scope>.<host>.txt` -- Team Lock for a specific component (see below).
- `LOCK.user.txt` / `LOCK.user.<scope>.txt` -- User Lock (see below): user-owned
  full lock, removed ONLY by the user.
- Multiple agents can work in parallel on disjoint explicitly declared paths.
- Detection regex: `^LOCK(\.[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)*)?\.txt$`
- Legacy `TEST.txt` / `TESTS.txt` -- deprecated, do not create new ones
  These legacy basenames require the exact spelling, including case, on every host. Ordinary `test.txt` / `tests.txt` documents are not locks. Modern `LOCK*.txt` names remain case-insensitive.
  (still recognised as a lock, but not subject to automatic expiry).

---

## File Format (one setting per line, `key: value`)

Template: `pure-locking/LOCK_TEMPLATE.txt`. Lines starting with `#` = comment; blank lines
are ignored.

| Field              | Required | Meaning |
|--------------------|----------|---------|
| `owner`            | yes      | Who holds the lock (agent / user / automation). |
| `created`          | yes      | ISO-8601 instant with offset; new writers use seconds and UTC `Z`. |
| `host`             | optional | Machine/hostname holding the lock — which system locked it (cross-system). |
| `expires_after`    | optional | e.g. `24h` / `48h` / `90m`. Default = `24h`. |
| `release_condition`| optional | Free text: what must happen for the lock to be released. |
| `release_mode`     | optional | Only meaningful on an until lock that ALSO sets `release_condition`: `all` (default, backward-compatible) \| `any`. See below. |
| `mode`             | optional | `hard` (no changes, default) \| `soft` (reads/hints ok). |
| `purpose`          | optional | Free text: why locked / what is running. |
| `scope`            | optional | Informational only; the filename is authoritative. |
| `paths_version`    | optional | `1` enables explicit path-aware checks for ordinary locks. Unknown or missing versions keep the conservative whole-directory effect. |
| `protected_paths`  | optional | `|`-separated paths without surrounding whitespace, relative to the lock file's directory. Requires `paths_version: 1`; absent, empty, invalid, or escaping paths keep the conservative whole-directory effect. |
| `fence`            | optional | **Grant number** (epoch microseconds), written by `lock_create.py` for cooperative detection. The holder records it at acquisition and re-checks it before every write — see "Fencing Tokens". Absent = a lock from before fencing, handled exactly as before. |

For relative-expiry locks that use `created` as their base, an absent field
uses the file's mtime as fallback. A lock in this category with a present but
malformed, ambiguous, or nonexistent local timestamp remains active and is
reported with `created_source: invalid`; mtime is diagnostic only and is not its
expiry or claim-order time. Until and condition locks keep their own expiry rules.
Naive legacy values are interpreted as historical local wall time on the reading
host. The original writer's time zone cannot be recovered, so cross-host readings
can differ. Explicit offsets are normalized to UTC, and relative expiry durations
use elapsed UTC time.

Create a scoped lock for the **actual write areas**:

```sh
python lock_create.py <project> --scope starter --path bin --path prompts --owner agent-A
python lock_scan.py --check-dir <project>/bin       # locked
python lock_scan.py --check-dir <project>/installer # free if no other lock applies
```

`--scope` requires at least one `--path` for ordinary newly created locks.
Absolute paths, `..`, symlink escapes, drive paths and malformed separators are
rejected. Path-segment boundary whitespace is rejected because the format
parser otherwise changes the name. Paths use `/` in the file; Windows input
`\\` is normalized. A query
of the project root overlaps every protected subpath and remains locked.
Subdirectory queries inspect ancestor locks and map the same relative path to
the main clone of a worktree and the registered mirror twin. Existing locks
without valid explicit metadata remain broad; user, condition and until locks
also keep their protected conservative effect regardless of path metadata.
Root queries also inspect nested locks. That scan defaults to a bound of 1,024
descendant directories per queried tree, including each mapped mirror twin.
For larger trees set `"check_dir_max_descendants": 16384` in the selected
`lock_roots.json`. This changes only the finite work bound; no directory or
lock is excluded. Values must be JSON integers from 1 to 1,000,000. Booleans,
strings, null and out-of-range values fail closed with exit 1 and JSON
`error: invalid-descendant-limit`, `descendants_complete: false`; they never
silently fall back. Without this field the default remains unchanged. When
an encountered symbolic link is confirmed by stable metadata to point to a
regular file, it is not traversed and does not itself make the directory scan
incomplete. Lock marker files, including file links, are still inspected by
the lock reader. A directory link whose resolved target is a strict descendant
of the scanned tree is skipped, because that target is walked as a real
directory anyway; this does not apply when the target lies inside a subtree the
walk excludes, is an ancestor of the link, or lies outside the tree. All other
directory links, broken or unreadable links, changing targets
and special-file targets remain undetermined. Query-path and ancestor redirect
checks are unchanged. When the bound is reached or a linked directory cannot
be checked, the result is
undetermined (exit 1), never a false "free".
Use the current scanner on every host before relying on a free subpath result.

---

## Fencing Tokens: Detecting Stalled Leases Cooperatively

A lease deadline alone does not solve the classic distributed locking hazard (Martin Kleppmann, "How to do distributed locking"):

1. Agent A acquires the lock and begins execution.
2. Agent A stalls longer than the TTL — GC pause, memory swap, system suspend, hanging cloud-sync call, or broken SSH session.
3. The lease expires. `prune_stale_locks.py` cleans it up, or Agent B acquires the scope.
4. Agent A awakens. **Agent A does not know it lost the lock**, and writes into the same workspace as Agent B.

This failure mode is silent: both agents report success, and cloud synchronization can produce corrupted conflict copies.

**Cooperative detection via fence tokens:** Each grant receives a monotonic epoch microsecond integer in the `fence:` field. The holder notes this number and validates it **before every destructive write or push operation**. A differing fence number signals that the lease has moved on — the agent must abort instead of writing blindly.

```bash
python lock_create.py <project> --scope docs --path docs --owner agent-A
# output: created LOCK.docs.txt with fence: 1789902599751740
```

Verification in Python:
```python
status, reason = lock_utils.fence_status(lock_path, my_fence)  # "held" | "lost" | "unknown"
```

Verification via CLI (exit 0 = held, 1 = lost):
```bash
python lock_scan.py --verify-fence <LOCK-file> --fence <number>
```

---

---

## Lock Types: Exclusive vs. Team

### Exclusive Lock (default)

`LOCK.txt` or `LOCK.<scope>.txt` -- locks the area for all systems and all
agents. No other system or agent may modify the locked area while the lock
is active. Use this when only one system should work in an area at a time.

### Team Lock

`LOCK.team.<host>.txt` or `LOCK.team.<scope>.<host>.txt` -- coordinates
multiple agents **within one system** (e.g. several parallel agents on the
same machine). It signals "my system is active here; other systems should
stay out."

**Why per-system, not cross-system?** Cloud-sync latency (30 s -- 5 min
with OneDrive, Dropbox, or other shared filesystems) makes real-time
coordination across system boundaries unreliable. Each system manages its
own agents internally via the Team Lock; cross-system exclusion is achieved
by the presence of the Team Lock file itself (other systems see it and stay
out).

**When a second system wants to enter the same scope:**
- If the scopes do not overlap: it may create its own
  `LOCK.team.<scope>.<its-host>.txt` for its slice.
- If the scopes overlap: treat the existing Team Lock like an Exclusive Lock
  -- wait or choose a different task.

**Conflict copies (cloud-sync rename collision):** When two systems write
a Team Lock simultaneously, one rename wins and one becomes a conflict copy.
The system whose file survived continues; the other must back off and retry.
On NTFS and most cloud-sync filesystems, a rename within the same directory
is atomic and can be used as a lightweight claim mechanism.

### Required content of a Team Lock file

A Team Lock must contain all four sections (use `pure-locking/TEAM_LOCK_TEMPLATE.txt`):

1. **Presence log** -- loop ID, agent name, role, main task, start time.
   Every agent checks in here before working; removes its entry when done.
2. **File/folder claims + queue** -- who is editing what; who is waiting.
3. **Tool/software/MCP claims + queue** -- exclusive resources (e.g. a
   running server, a DB connection, a specific MCP tool). Only claim what
   is truly exclusive; keep claims tight.
4. **Messages, tips, lessons learned** -- short handovers, warnings, notes
   for other agents on the same team.

### Team Lock coordination rules

- **Check in before working:** add your presence entry before touching files.
- **Rotate roles when requested** by the team coordinator (first-in agent
  or designated lead).
- **Choose a complementary slice** if a resource is already claimed; do not
  double-claim.
- **Update claims on task change:** if you switch to a different area,
  update your claim immediately.
- **Respect queue order:** agents listed as waiting in the queue have
  priority when the resource becomes free.
- **Clean up on exit:** remove your presence entry and your claims. Delete
  the Team Lock file only when the presence log is fully empty.

### Atomic Team-Lock CLI and library

`python lock_create.py <project> --team <host>` creates the canonical four
sections. `team_lock.py` (installed command: `lock-master-team`) updates
presence, file/folder bundles, exclusive tool bundles and messages. One file or
tool command is one atomic bundle. A file-local `order` number keeps distinct
calls separate and establishes FIFO priority for overlapping waiters; it is not
a durable claim ID or a recovery journal. Legacy one-resource claim lines are
read, while ambiguous multiple legacy lines from the same agent fail closed.
The filename remains authoritative for host identity: `lock_create --team`
writes that value into `host:`, rejects a differing explicit `--host`, and later
updates fail closed if the header differs from the final filename segment
(`LOCK.team.<scope>.<host>.txt`).

Each update validates the lock path, agent and resources in the public Python
API as well as the CLI. Local processes serialize the full read/validate/write
transaction through a persistent `LOCK.team.*.txt.guard` file using
`msvcrt.locking` on Windows or `flock` on POSIX. The guard contains no state and
is intentionally not unlinked: the OS releases the advisory lock on process
exit, while retaining the inode avoids split-lock races among waiters. The Team
Lock is replaced only after a unique temporary file has been flushed and
synced. This protects local concurrent writers; it does not provide a
cross-host transaction or a recovery log.

### User Lock (user-owned full lock -- only the user removes it)

User Locks are a separate, protected category. They lock a project durably, and
**only the user** (manually or via the watcher GUI) may remove them -- agents and
the stale-cleanup (`prune_stale_locks.py`) never touch them, even when nominally
expired.

- `LOCK.user.txt` -- entire project, user-owned lock.
- `LOCK.user.<scope>.txt` -- component, user-owned lock.
- The `user` marker segment is reserved (like `team`). Detection:
  `lock_utils.is_user_lock()`; protection: `lock_utils.is_protected_lock()` /
  `is_prunable()`.
- Easiest via the watcher GUI ("Locks/Permissions" button) or the template with
  `removable_by: user`.
- Since v1.4.0, protected locks (user + condition) also never expire in
  `lock_utils.is_expired()` -- previously a nominally expired user lock could
  incorrectly drop out of `active_locks()`/`lock_scan.py` output.

### Condition Lock (condition-based, operation-scoped -- released when a condition is met)

Condition Locks (since v1.4.0) hold **until a condition is fulfilled** instead of
until a time expires, and typically lock **only specific operations** instead of
the whole project. Use case: "no release/upload of artifact X before the review
follow-ups are done" -- while normal development/research on the project stays
unrestricted.

- `LOCK.condition.txt` -- condition-based lock at project level.
- `LOCK.condition.<scope>.txt` -- condition-based lock for a component,
  e.g. `LOCK.condition.publish-release.txt`.
- The `condition` marker segment is reserved (like `user`/`team`). Detection:
  `lock_utils.is_condition_lock()`; protection: `is_protected_lock()`.
- **No time expiry:** `expires_after` has no effect; `prune_stale_locks.py` and
  bulk-unlock never touch condition locks. `lock_scan.py` shows
  "until condition met: ..." instead of a remaining time.
- **Required field `release_condition:`** -- state precisely and verifiably WHAT
  must be done and WHERE it is documented.
- **Field `operations:`** (comma-separated) names the LOCKED operations
  (e.g. `operations: publish-release, registry-upload`). Everything not listed
  remains explicitly allowed. Without an `operations` field the lock applies to
  the whole scope according to its `mode`. Helper:
  `lock_utils.locked_operations(path)`.
- **Release:** unlike user locks, **any agent** may remove the lock once it has
  verifiably fulfilled the `release_condition` -- document the fulfilment in the
  project register when removing. If unsure whether the condition is met:
  do NOT remove; ask the user.

### Lock types cannot be combined in the filename

A lock name carries **exactly one** type marker, in its first segment. Names
that read like a combination -- `LOCK.until.and.condition.<scope>.txt`,
`LOCK.until.or.condition.<scope>.txt`, `LOCK.user.condition.<scope>.txt` -- are
**ambiguous** and are treated fail-closed: `is_expired()` never releases them,
`prune` never removes them, and `lock_scan.py` prints an explicit warning.

**Why fail-closed and not simply rejected:** before v1.6.1 such a name was read
as the FIRST marker plus an odd scope (`until` + `and.condition.<scope>`), and
the second marker was silently ignored. Whoever wrote the name intending "both"
got the WEAKER of the two locks -- it released the moment the deadline passed,
condition unmet. Holding indefinitely is the safe failure: it can only lock too
long, never too little.

Only whole segments count. A scope like `publication-and-claim-edits` is a
single segment and stays valid.

**Combine a deadline with a condition through the FIELDS, not the name:**

```
LOCK.until.winners-announcement.txt
  not_before: 2026-10-08T12:00-07:00        # ends the watching (machine-checkable)
  release_condition: winners actually announced on <source>   # evidence for removal
```

The deadline stops a guard from watching; the condition states what must be
proven before the file is removed. Detection: `lock_utils.is_ambiguous_lock()`.

**Combining AND/OR through `release_mode` (T-20260903-476807738):** the
previously considered name variants (`LOCK.until.and.condition.*`,
`LOCK.until.or.condition.*`, ...) were explicitly rejected -- combine through
the fields instead. Once an until lock ALSO sets `release_condition`,
`release_mode` decides:

- `all` (default, backward-compatible) -- deadline AND condition must both be
  met. Since `release_condition` is free text the tool cannot verify it, so
  `is_expired()` does NOT auto-release once the deadline passes (fail-closed);
  the file stays for a human/agent to check, exactly like a condition lock.
- `any` -- whichever comes first releases it. The deadline alone is enough for
  the tool; the condition side is then left to a human/agent to judge (state
  this clearly, or the lock reads as stronger than it is).
- An invalid value falls back to `all` (never release too early on a typo).
- Without a `release_condition` field at all, `release_mode` has no effect --
  plain date check, as before.

---

### Until Lock (deadline-based -- released at an absolute moment)

Until Locks (since v1.6.0) hold **until a fixed point in time** that the file
states, instead of for a relative duration (`expires_after`, default 24h) or
until a free-text condition is met. Use case: a competition judging hold, where
the release moment is a calendar date weeks away that nobody wants to express
as `expires_after: 900h`.

- `LOCK.until.txt` -- deadline lock at project level.
- `LOCK.until.<scope>.txt` -- deadline lock for a component, e.g.
  `LOCK.until.winners-announcement.txt`.
- The `until` marker segment is reserved (like `user`/`team`/`condition`).
  Detection: `lock_utils.is_until_lock()`; the moment itself:
  `lock_utils.lock_not_before()`.
- **Required field `not_before:`** -- an absolute ISO timestamp, with or without
  a UTC offset: `2026-10-08T12:00-07:00` or `2026-10-08 12:00`. An
  offset-aware value is converted to local time; a value without an offset is
  read as local time. Always write the offset when the deadline is announced in
  a foreign timezone -- that is exactly where the mistakes happen.
- **Fail-closed:** a missing or unparsable `not_before` means the lock **never
  expires**. A typo can only lock too long, never release too early.
- **`expires_after` has no effect.** The absolute moment replaces it.

**This type is the first to separate two things every other type conflates:**

| | expires by time | protected from deletion |
|---|---|---|
| exclusive | yes, after `expires_after` | no |
| user | never | yes |
| condition | never | yes |
| **until** | **yes, at `not_before`** | **yes** |

A guard therefore stops watching that project **by itself** once the moment has
passed -- `is_expired()` turns true and `active_locks()` drops it. The **file
still survives**: `prune_stale_locks.py` and bulk-unlock never touch it, because
the human decision and the evidence obligation outlive the deadline.

- **Optional field `release_condition:`** -- what must additionally be proven
  before the lock is removed (e.g. "winners actually announced on <source>").
  The deadline ends the *watching*; it does not by itself prove the event
  happened. If the event is postponed, the lock stays fail-closed and the
  `not_before` value is corrected.
- **Field `operations:`** works as for condition locks: it names the LOCKED
  operations; everything else stays explicitly allowed.
- **Release:** removing the file follows what the lock itself says. A deadline
  lock guarding a user decision states so in `release_condition` and is removed
  by the user; `lock_scan.py` shows "deadline passed <moment> - guard may stop;
  file stays for the user".
- `lock_scan.py` shows the remaining time plus the moment, e.g.
  `35d 4h (until 2026-10-08T21:00)`.

---

---

## Permission System: LOCK.permissions + Immediate Lockdown

Agent-neutral, folder-scoped permission layer alongside the `LOCK*.txt` files --
readable by **all** agents (Claude, Codex, Gemini, Kimi).

### `LOCK.permissions.json` -- per-folder permissions

Syntax borrowed from `.claude/settings.json`, but agent-wide and folder-scoped:

```json
{ "format": "lock-permissions-v1", "default": "allow",
  "rules": { "allow": ["Read(**)"], "deny": ["Bash(rm:*)", "Write(**/CREDENTIALS/**)"], "ask": ["Write(**)"] },
  "applies_to_agents": ["claude","codex","gemini","kimi","*"] }
```

- Patterns: `Tool(glob)` (`Bash(...)`, `Read(...)`, `Write(...)`), `mcp__vendor__tool`, `*`.
- Precedence: `deny > ask > allow > default`. Evaluation: `permission-control/permissions.py::evaluate(perm, agent, action)`.
- Enforcement = voluntary convention + GUI/audit (like `LOCK*.txt`). Template:
  `permission-control/LOCK_PERMISSIONS_TEMPLATE.json`.

### Immediate lockdown (central kill switch)

`bulk_lock.py` sets/removes exclusive `LOCK.txt` across all connected top-level
roots (`lock_roots.json`) in one step:

- `bulk_lock(roots, commit=False)` -- dry-run by default; idempotent (existing locks
  stay); created locks carry `created_by: bulk` (exact rollback via session manifest).
- `bulk_unlock(...)` -- removes **only** `created_by: bulk` locks; **never** user locks.
- CLI: `python bulk_lock.py lock|unlock --commit`.

---

## Fencing Tokens: when the holder does not notice it lost the lock

A deadline alone does not prevent the best-known failure of lease schemes
(Martin Kleppmann, "How to do distributed locking"):

1. Agent A acquires the lock and starts working.
2. A stalls for longer than the TTL — garbage collection, swap, standby, a hung
   sync call, a dropped SSH session.
3. The lease expires. `prune_stale_locks.py` clears it, or agent B acquires it.
4. A carries on. **A does not know it lost the lock** and writes into the same
   area as B.

The failure is silent: both report success, and over a cloud folder it can also
turn into a conflict copy. The deadline cannot catch it, because A reads nothing
after waking up.

**Cooperative detection via grant number.** Every acquisition gets a number in the `fence:`
field (epoch microseconds, stepped upward on takeover). The holder records it and checks it
**before every write or push** against the file at the target. A different number
means the lease moved on: refuse the write instead of quietly continuing.

```
python lock_create.py <project> --scope docs --path docs --owner agent-A
  created: ...\LOCK.docs.txt
  fence: 1789902599751740
```

Check it in-process

```python
status, reason = lock_utils.fence_status(lock_path, my_fence)   # "held" | "lost" | "unknown"
```

or from a shell (exit 0 = still held, 1 = lost):

```
python lock_scan.py --verify-fence <LOCK file> --fence <n>
```

**What counts as "lost" (fail-closed).** Anything that is not provably still your
grant: the file is gone; it carries a higher (or lower) number; it carries no number
at all because a pre-fencing writer re-created it; or **your own** grant expired
while the file is still lying there — the window between expiry and `prune`.

**Why wall-clock time and not a counter.** A counter needs an atomic increment
shared by all writers. Over a cloud folder with 30 s to 5 min sync latency there is
none: two hosts both read 5 and both write 6. A rename-created sequence file has the
same hole — the rename is atomic on each host separately, which is exactly not what a
shared counter needs. Wall-clock microseconds avoid needing a shared atomic sequence file
across synced folders. Monotonicity between hosts, however, depends on clock agreement:
while `new_fence(previous=...)` steps past the displaced grant on takeover, clock skew
or backwards steps can still affect ordering if a host acquires without previous context.

For explicit offsets, expiry and contest ordering use the same UTC instant on
each host. Naive legacy timestamps use the reader's historical local time zone;
their original writer zone is unknown, so cross-host ordering can differ. Invalid
present timestamps fail closed and prevent a contested set from producing a winner.
Fencing numbers remain wall-clock based and still depend on clock agreement.

### What this promises, and what it explicitly does not

**This is cooperative DETECTION, not enforcement** -- deliberately the smaller of the
two claims, because the larger one is not deliverable on this medium and an earlier
version of this section made it anyway.

**Detected**, for a writer that asks: the lease was handed on (higher number), the
lease ran out underneath it, the lock file is gone.

**Not prevented:** a write by a holder that has already lost the lock. That is exactly
Kleppmann's point -- the pause **between the last check and the write**. A checks,
stalls, loses the lease, B acquires and writes, A's long-approved write lands on top.
Everyone checked; the data is corrupted anyway. Closing this requires the **storage**
to validate the token as part of the write -- an atomic compare-and-set on the target.
A directory synced through a cloud folder has no such operation, and no amount of care
on this side creates one. A check-write-recheck wrapper shrinks the window, it does not
close it: its own recheck and rollback carry the same gap.

**How a caller keeps the window small:** check immediately before the write rather than
at the top of the function; re-check after anything that can block (network, sync,
subprocess, sleep); size the TTL to the real work so a stall expires instead of
lingering; and where a true guarantee is required, use a store with a conditional write
-- a database row, not a file in a synced folder.

**Second limit:** the numbers are wall-clock based, so ordering between hosts is only as
good as clock agreement. Not a new assumption -- expiry already compares `created`
against each host's local clock -- but a real one: a clock stepped backwards can produce
a number that does not rise. `new_fence(previous=...)` covers the takeover case; it
cannot cover a host that was never told what it replaces.

**Established by adversarial review** (Codex, 2026-09-20, PR #8): the reproduction
`pause_between_check_and_write` demonstrates the sequence end to end. The earlier claim
that a checking writer "can no longer be wrong about holding the lock" was false and has
been removed rather than softened.

**The push guard checks the same condition.** `lock_push_guard.py` reads `LOCK_FENCE`
and `LOCK_FENCE_FILE` and blocks the push as soon as the grant no longer holds.
Without `LOCK_FENCE` nothing about the previous behaviour changes; with `LOCK_FENCE`
set but `LOCK_FENCE_FILE` missing it blocks as well — a declared but uncheckable
claim is not a free pass.

**Backwards compatible both ways.** A missing `fence` means the previous behaviour;
existing locks do not break and expire unchanged. Conversely `fence:` is just one
more `key: value` line to any older reader, ignored like every other field it does
not know. Absent is **not** `fence: 0` — equating the two locks out old files.

**On renewal** (bumping `created` so long work does not expire) the `fence` stays.
Renewal extends the same lease; it does not hand out a new one. Only `--force` counts
as a new grant and gets a new number — that is precisely where an old holder should
fall out.

---

## Two Tiers of Enforcement

**Tier 1 -- RESPECT (always required, everywhere):**
Before modifying any project or component, check whether a non-expired
`LOCK*.txt` exists for the affected area (the project-wide `LOCK.txt` blocks
everything). If one exists and has not expired: do not touch it -- pick another
project or wait. This applies system-wide to every agent in every pipeline.

**Tier 2 -- CREATE (optional unless mandated):**
Actively creating a lock at the start of work is not universally required.
- If a project marks itself with `LOCK-required: yes` in its documentation,
  creating a lock is mandatory there.
- Otherwise: recommended whenever parallel work is possible.

**Fallback / precedence:** This spec is the system-wide default.
Project-specific rules take local precedence (more specific beats more general):
a project may declare stricter requirements (e.g. mandatory creation) or use
a custom scope name.

### A third, invisible tier: git hook guards (T-20260906-910508487)

`LOCK*.txt` is not the only thing that can block an operation. A git working
tree can carry its own `pre-push`/`pre-commit`/`pre-receive` hook that
refuses an operation outright -- independent of, and invisible to, the LOCK
system above. This was found in practice: a stale `pre-push` hook from a
lifted Build-Week-Judging embargo kept blocking pushes in an OneDrive-shared
`.git` instance on two separate hosts and two separate dates, while
`lock_scan.py --check-dir` reported the same directory as "free" both times
-- "free" only ever meant "no LOCK file", never "pushable".

`lock_scan.py --check-dir` (see Scripts below) therefore also reports any
`pre-push`/`pre-commit`/`pre-receive` hook present for the checked
directory -- resolved via `git rev-parse --git-path hooks`, so a
`core.hooksPath` override or a per-worktree config extension is honored
exactly as git itself would honor it. A hook whose content matches a known
Build-Week-Judging embargo signature is flagged explicitly
(`[EMBARGO SIGNATURE]` / `"embargo": true` in JSON). If `core.hooksPath` is
configured but the target directory does not exist on the current host, git
silently runs no hooks at all there -- this structural case is reported too
(`GUARD-NOTE:` / `"hook": null`), instead of looking identical to "no hooks
configured".

**This does not change the Exit 0/1 contract.** A guard hook is reported as
a warning alongside the LOCK check, never as a reason to fail the check --
callers relying on `--check-dir`'s exit code to mean "no LOCK file" keep
working unchanged. Pass `--strict` to additionally treat "free of LOCK files
but a guard hook present" as its own outcome (exit 2).

---

## Lifecycle: RESPECT -> CLAIM -> RELEASE

1. **RESPECT:** check for an active lock on the area before working.
2. **CLAIM:** create your own `LOCK.txt` or `LOCK.<scope>.txt` **with
   `lock_create.py`**:

   ```
   python <deploy>/lock_create.py <project dir> --scope <area> --path <actual-area> --owner <agent> \
       --purpose "<why>"
   ```

   The tool creates the file **exclusively** (`open("x")`, see Stage 1 under
   "Contested Locks"), fills the required fields and hands out the fencing
   number. **Written by hand from `LOCK_TEMPLATE.txt` the lock has neither** --
   no protection against a second creator in the same moment, and no number by
   which a displaced holder can tell it lost the lock. The template stays the
   field reference; it is not a creation procedure.

   **Owner for a delegated Claude Code worker** (subagent or in-process teammate): workers share the lead's
   session id, so the session name `claude-code@<HOST>.<sid8>` belongs to the lead and all its workers. A
   worker's own lock uses `--owner <session name>:<agent_id>`. The plugin hook gives the worker this value
   at SubagentStart and also names it in every denial. The hook counts this owner as the worker's own only
   on an exact match: no prefix and no trust on first use. Without `agent_id` in the hook payload it is
   foreign like any other owner. [C 2026-11-07 T-20261107-958032576]
3. **RELEASE:** delete the lock file you created when done. Active release
   by the creator is required; the 24h expiry is only a safety net for
   forgotten locks. If work takes longer, renew `created` so the lock does
   not expire prematurely.

---

## Contested Locks: Simultaneous Claims Over a Synced Folder

"Two Tiers of Enforcement" already names the problem: two agents starting at the
same time both see an empty folder. Solved so far is only the case where one was
demonstrably first. With cloud sync at 30 s – 5 min latency **both** see an empty
folder, both create, and both consider themselves the holder. This is not an edge
case: scheduled automations start on several hosts at the same clock time.

**Stage 1 — exclusive creation (always on).** `lock_create.py` (deployed next to
`lock_scan.py`) creates the lock
file exclusively (`open("x")`) instead of checking and then writing. Between the
check and the write there used to be a window in which a second process creates
the same file. `--force` still overwrites deliberately.

**Stage 2 — contest procedure (attempted when it pays off).**

```
1. CREATE      write the lock exclusively
2. QUARANTINE  wait (default 300 s) for the sync to align both views
3. RECHECK     read the directory again
4. DECIDE      any active invalid created value -> no winner; otherwise earliest
              valid instant wins; exact tie -> lexicographically smaller host
5. LOSER       remove own lock (exit code 3), release the area
```

Both sides compute the same result from the same files — no server, no database,
no real-time channel. The wait *is* the mechanism, not decoration: without it the
recheck reads the same unsynchronised view as before.

**When it runs.** Not always. Minutes of lead time are expensive for a short edit
and cheap for an automation run that then works for hours. `should_contest()`
therefore asks two questions: is the area in a cloud folder at all, and is this an
automation? Only then.

> **This deliberately inverts a common reflex.** When cloud pressure is detected
> (e.g. via the placeholder attributes that FileCommander also inspects), tools
> often skip the work entirely to avoid conflicts. That is safe but expensive —
> work that could have happened does not. A protocol is the better answer than
> abstention: attempt it rather than give up.

**Cloud detection, three stages** (`contested.cloud_pressure`): an optional
external prober (e.g. a FileCommander call) is *asked*, never required; otherwise
the Windows placeholder attributes (`FILE_ATTRIBUTE_OFFLINE`, `RECALL_ON_OPEN`,
`RECALL_ON_DATA_ACCESS`, reparse point); otherwise known cloud folder names in the
path.

**What the decision rule applies to.** It needs two *visible* claims — that means
**team locks**: they carry the host in the name, so they coexist in the directory,
and they act like an exclusive lock towards foreign systems. For equal or
overlapping scopes it was previously undefined who wins. Exclusive locks carry no
host; there Stage 1 applies, and on true simultaneity the cloud service produces a
conflict copy that stays visible instead of silently overwriting. **User and
condition locks are never overruled** — protected categories do not take part.

**Scope overlap** (`contested.scopes_overlap`): a project lock overlaps
everything; otherwise containment with a segment boundary — `assets` overlaps
`assets.images` but **not** `assets-backup`. A mere character prefix is not an
ancestor relation.

**Time resolution:** New writers emit UTC instants with seconds and a `Z` suffix
(`%Y-%m-%dT%H:%M:%SZ`). Readers also accept explicit ISO offsets and normalize them
to UTC. Naive legacy values use the reading host's historical local wall time; the
original writer's zone is unknown. Ambiguous or nonexistent local times are invalid
and remain active. Seconds reduce same-host ties for near-simultaneous claims.

**An expired own lock never wins.** Other systems filtered it out long ago;
without that check it would see itself as the earliest claim while nobody else
still sees it — two winners against identical data, with no sync delay involved.

**Honest limit:** if a second system starts *after* the first one's quarantine has
elapsed but before its lock has synced, the rule does not apply. The residual risk
is in the range of seconds instead of, as without the procedure, a total failure of
coordination. Hard exclusion would require a shared transactional instance.

**Invocation:**

```
python lock_create.py <project> --team <HOST>              # procedure on demand
python lock_create.py <project> --team <HOST> --contested  # force it
python lock_create.py <project> --team <HOST> --no-contest # suppress it
python lock_create.py <project> --team <HOST> --quarantine 120
```

Exit code **3** = claim lost, own lock removed.

Origin: the procedure comes from `open201miles/system-auditor` (audit host lock,
2026-08-15). There exclusion was *unwanted* — parallel audits are the product —
which is why it moved here, where exclusion is the purpose.

---

## Scripts

Place all scripts in the same directory as `lock_roots.json`.
On Windows, always set `PYTHONIOENCODING=utf-8` (cp1252 default encoding).

**List active locks system-wide (read-only):**
```
python lock_scan.py
python lock_scan.py --json
```

**Check exactly one directory before starting work (fast, worktree-aware,
also reports git hook guards -- see "A third, invisible tier" above):**
```
python lock_scan.py --check-dir /path/to/project
python lock_scan.py --check-dir /path/to/project --json
python lock_scan.py --check-dir /path/to/project --strict
```
Exit 0 = free, 1 = a LOCK file applies or the check is undetermined, 2 = usage error -- PATH does not
exist (Path.resolve() normalizes a nonexistent path without raising, so
without this check a mistyped or stale PATH silently read as "free";
T-20260922-626871087), or -- only with `--strict` -- free of LOCK files but
a guard hook is present (without `--strict`, guard hooks are reported but
never change the exit code).

The scanner checks every lexical component of PATH before resolving it. A
symlink, Windows junction, or other directory name surrogate at or below a
validated scan, clone, Git, or pointer root can hide a lock or change the
relative path used for mirror twins. It returns exit 1 with JSON
`error: target-redirect`, the original `checked` path, and
`descendants_complete: false`. A prefix alias above a validated root is
accepted only above every relevant validated root and when its physical
parent remains an ancestor of the physical target. A narrower scan root cannot
override an enclosing Git, clone, or pointer root; unrelated roots do not
count. Without a validated root the result is undetermined. An unreadable
component also returns exit 1.
PATH containing `..` returns exit 1 because normalization could erase a
redirected component. A genuinely missing target still returns usage exit 2.
Ordinary OneDrive cloud placeholders without a name-surrogate tag remain
normal directory components.

**Remove expired locks:**
```
# Preview first (deletes nothing):
python prune_stale_locks.py --dry-run
# Actually remove:
python prune_stale_locks.py
```

**Refresh the per-host LOCK-CACHE.<HOST>.md (paths use `%COMPUTERNAME%` / `{host}` in `lock_roots.json`; written only on change):**
```
python lock_scan.py --write-cache
```
Writes cache file(s) as defined in `lock_roots.json` ("caches" key).

**Custom roots file:**
```
python lock_scan.py --roots-file /path/to/my_roots.json
python prune_stale_locks.py --roots-file /path/to/my_roots.json
```

**Scan performance:** `lock_roots.json` controls `default_max_depth` (default 4),
`shallow_depth` (default 2, for roots with `"shallow": true` for large trees),
optional per-root `"max_depth"` (non-negative integer overriding `shallow`/`default_max_depth`,
e.g. `"max_depth": 1` for repository-root-only clone trees),
and `skip_dirs` (directories skipped including their subtrees; exact names or
glob patterns such as `node_modules`, `.venv`, `.git`, `.pytest_temp`, `.pytest_tmp*`,
`build`, `releases`).

---

### A fresh clone cannot see `LOCK.user.*` — always check the mirror twin [2026-09-13]

The two-trees rule says a lock at the clone **or** at its cloud-synced mirror binds
equally. That carries a trap which is not obvious:

**`LOCK.user.*` is deliberately not versioned** (the lock file says so itself, and
`git ls-files` shows no hit). A **freshly cloned** repository therefore cannot contain the
user lock at all — the clone does not say "no lock", it says *nothing*. Whoever checks only
the clone reads a state out of an empty spot.

**Field case, 2026-09-10 (T-20260913-785936980):** a host had re-cloned both repositories
from the remote and recorded "the user-held lock is gone". The lock from 2026-08-27 sat
untouched at the mirror path and the competition it guarded was still running. The guarded
artefact was unharmed, but the deadline clause of a judging hold was overrun by mistake. It
was not a rule violation — it was a measurement gap, and it hits **every** host that clones
fresh.

**Since 2026-09-13 `lock_scan.py --check-dir` resolves the twin itself** and reports its
locks alongside (`(from the twin in the other tree)`). The relationship comes from the
already existing, declared `REPO.pointer.json` — never from guessing names:

| Direction | Path |
|---|---|
| mirror → clone | `REPO.pointer.json` sits in the checked directory |
| clone → mirror | `TWIN-INDEX.<HOST>.json`, written by `lock_scan.py --write-cache` from the very directories the full scan walks anyway |

In `local_locator`, `windows_default` is selected on Windows and
`macos_default` on macOS. Existing platform-neutral locator fields remain
fallbacks. A locator for another platform is not treated as a local path; a
missing or conflicting active-platform declaration remains unresolved.
**Mac rollout note:** Macs whose `REPO.pointer.json` only carries
`windows_default` require `macos_default` (or `canonical_path`) before rollout.

Configured through the `twin_resolution` block in `lock_roots.json` (`clone_roots` +
`index_path`); set `index_path` to `.../TWIN-INDEX.{host}.json` (or
`%COMPUTERNAME%` instead of `{host}`). Writer and reader resolve the same local
host name on Windows, macOS, and Linux. The old shared `TWIN-INDEX.json` is
not a fallback. **Fail-closed:** if the checked path lies under a `clone_root`
and the host index is missing, from another host, malformed, lacks a mapping,
or names an absent/mismatched mirror, or the twin pointer cannot be verified,
`--check-dir` reports **UNDETERMINED with exit 1** — never "free". Without a
`twin_resolution` block (another host, no mirror) twin resolution is "not applicable" and
changes nothing.

The lookup walks **up to the clone root**, so a check from a subdirectory finds the twin of
its repository — a lock at the repository root binds everything below it. The index also
carries the declared clone path, so a clone folder named differently from `repo_name`
resolves too. Both were fail-open paths found in review.

**After a move, a new clone or a new twin**, refresh the host index using the
normal lock and write gates: `lock_scan.py --write-cache`. This also writes the
configured status caches. Verify the generated file, host field, declared
clone/mirror paths, and a direct `--check-dir` readback before relying on it.
The old shared file can be retained for rollback but is never read by the new
configuration. A clone without a mapping under a configured `clone_root`
remains undetermined unless it carries an explicit **no-mirror declaration**
(`no_mirror` in `TWIN-INDEX.<HOST>.json`, populated from `twin_resolution.no_mirror`,
`twin_resolution.no_mirror_manifests` such as `.SYNC/<slot>/repos.json` entries
with `"no_mirror": true` / `"mirror_mode": "no-mirror"`, or a `REPO.pointer.json`
with `"no_mirror": true`); for a host with no mirrors at all, omit `twin_resolution`.
A clone of a repository that a mirror carries additively gets that mirror as its twin
without a hand entry: the mirror's `REPO.pointer.json` lists it in `overlays[]`
(`repo_id`), and `lock_scan.py --write-cache` indexes the repository name from there. An
absent or malformed `overlays[]` creates no twin; the clone stays undetermined.
**Overlay modes (two, switched by `twin_resolution.slot_manifests`).** *Without* `slot_manifests` (the default and the
behaviour of every existing mirror) overlays are matched by repository name exactly as before: `repo_id` and `rule` are
enough, no `repo`/`branch` declaration and no readable inventory is required, and the index registers the overlay name.
*With* `slot_manifests` (Windows, opt-in per host) an overlay is identity-bound: every `overlays[]` entry must declare
`repo`, `repo_id`, `branch` and `rule: source-minus-base`, the active slot inventory must list exactly one matching
checkout, and its physical git origin must agree. Anything doubtful then fails closed (`pointer-unresolved` /
`index-unresolved`) instead of guessing; the optional `slot_manifest_repo_ids` filter limits the strict path to the
listed repositories. The switch is the presence of the config key, not whether the platform can resolve it: a host that
lists `slot_manifests` but cannot read them (non-Windows) stays fail-closed and never silently falls back to names.
The index is a snapshot of declared pointers, not proof that no new mirror was
created after its scan. Refresh after topology changes; no time-to-live value
can by itself prove the absence of a new mirror.

**Rule of thumb:** an empty spot is not a state. In a freshly cloned repository "no LOCK
file" proves nothing — only the look at the twin does.

---

## Library

`lock_utils.py` is the canonical format/scope/expiry library (incl. `is_user_lock`,
`is_protected_lock`, `is_prunable`). Import it from your own scripts rather than
re-implementing the logic. Companion modules: `permissions.py` (LOCK.permissions
evaluation) and `bulk_lock.py` (immediate lockdown / reversal).


---

## PRIVATE.txt / PUBLIC.txt — Veröffentlichungs-Locks [U 2026-07-18, Rückspiegelung aus _scripts/LOCK-SYSTEM.md]

Zwei besondere Lock-Arten für die VERÖFFENTLICHUNG (nicht Bearbeitung) von
Repositories/Projekten; kanonische Vollfassung: `OneDrive/_scripts/LOCK-SYSTEM.md`.

**`PRIVATE.txt`** im lokalen Projekt-/Repo-Root = Projekt darf NICHT public
werden (GitHub-Visibility, Forks/Mirrors, Registries, Zenodo/Preprints,
öffentliche Doku). Aufhebung: LEERE Datei → nur der User entfernt sie, kein
Verfall, kein prune. MIT INHALT können Blocker/Aufhebebedingungen definiert
sein — sind alle nachweislich erfüllt, darf auch ein LLM/Agent die Datei
löschen (mit dokumentiertem Nachweis); ohne explizite Bedingungen gilt sie
wie leer. Pflichtprüfung vor `gh repo create --public`, `--visibility
public`, `npm publish`, Registry-Submits; GithubBot//repo-publish-check
behandeln solche Projekte als „nie public stellen/vorschlagen".

**`PUBLIC.txt`** = Veröffentlichung FREIGEGEBEN (auch wenn noch nicht
public); kann Aufträge enthalten, die MIT der Veröffentlichung zu erledigen
sind (Registries, Banner, llms.txt, Release-Tag …). Anlage nur durch den
User oder auf dokumentierte User-Freigabe.

**Gemeinsame Regeln:** Beide Dateien sind lokale Steuerdateien und werden
NICHT committet (in Projekt-`.gitignore` eintragen; Bots prüfen den lokalen
Projektspiegel). Konflikt beider Dateien → fail-closed PRIVATE.txt gilt,
User informieren. Bewusst außerhalb des `LOCK*.txt`-Scanmusters von
`lock_scan.py` (Publikations-, keine Bearbeitungssperre). Anlass: ein
internes Repository wurde ohne User-Freigabe public angelegt und am
2026-07-18 auf privat zurückgestellt.

## Explicit directory-creation inspection

`lock_scan.py --check-create-dir /physical/anchor/missing/task-41 --creation-anchor /physical/anchor --json --strict` inspects exactly one intended absent directory suffix. The anchor must be its last existing physical parent; existing targets, redirect components, parent segments, unreadable authority and changed parent/twin identities fail closed. Normal `--check-dir MISSING` remains exit 2.

The distinct `check-create-dir-v1` JSON binds `checked`, `creation_anchor`, its dev/inode/mode, and `missing_suffix`. It reports `target_exists=false`, `target_descendants_state=absent-confirmed` and `descendants_complete=null`; it does not claim to have scanned all descendants of the anchor. `checks_complete` and `twins_descendants_complete` must be true, alongside a known twin status and empty locks/hooks, before a caller may proceed. Applicable ancestor/main-clone/twin locks still apply to the logical target; existing mapped twin subtrees retain full descendant inspection. Disjoint sibling subtrees are not part of this query.

This is a read-only observation, not an atomic filesystem grant. Callers recheck before creation and Git operations, validate their own task/source/lease authority, and fully inspect the resulting existing directory. An old scanner without this explicit mode is not a compatible fallback.
