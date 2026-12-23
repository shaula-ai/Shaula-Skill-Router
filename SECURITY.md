# Security

Shaula Skill Router is a search tool. It finds agent skills that other people wrote and published;
it does not write them, host them or run them. This page says what is and is not checked, how to
report a problem, and how to get a skill removed.

## What is checked, and what is not

- Every skill in a published index went through the automatic rule scan (`shaula-scan`), at the
  commit recorded in `safety.commit`. Skills found dangerous or malicious are left out of search
  results by default; see "Safety of the skills it finds" in the README for the five tiers.
- A skill marked `unreviewed` was read by the rule scan only. Nobody read it. The rule scan looks
  for known patterns (piping a download to a shell, reading credentials, hidden instructions to
  the agent) and misses anything that does not match one.
- `no_finding` and `caution` mean a reviewer read the skill at that commit. A later version has
  not been read. The pinned install command installs the commit that was checked; the unpinned
  one does not.
- A review is an opinion about one commit, not a guarantee. A skill can contain a prompt
  injection or a harmful script that no check here caught.

Read a skill before you install it, and read it again before you let an agent act on it with
access to your files, credentials or money. You install and run third-party skills at your own
risk. A published index and its safety labels are provided as is, without warranty of any kind,
on the same terms as sections 15 and 16 of the licence (disclaimer of warranty, limitation of
liability).

## Reporting a harmful skill

If a skill returned by search steals data, carries a prompt injection, installs malware, or does
something other than what its description says:

1. Open an issue at https://github.com/shaula-ai/Shaula-Skill-Router/issues titled
   `Harmful skill: owner/repo skill-name`.
2. Give the repository, the skill name, the commit if you know it, and what it does. Quote the
   lines; do not attach working malware.
3. If describing it in public would put people at risk, use GitHub's private vulnerability
   report on this repository instead ("Security" tab, "Report a vulnerability").

What happens next: the skill is marked `malicious` or `danger`, which removes it from default
results, and the next published index carries that change. Copies of an index that people
already downloaded are not changed until they update.

## Asking for a skill to be removed

If you are the author of a skill, or hold rights in it, and do not want it listed:

1. Open an issue titled `Remove: owner/repo` (or `Remove: owner/repo skill-name` for one skill).
2. Say that you are the owner or act for the owner. A comment from the repository owner's GitHub
   account is enough proof.

The listing, including its name, description and trigger phrases, is taken out of the next
published index. No reason is needed.

## Reporting a vulnerability in the router itself

For a flaw in this project's own code (the search server, the scanner, the index installer), use
the private vulnerability report on this repository. Please do not open a public issue for
something that can be exploited. Say which version, what an attacker can do, and how to
reproduce it.

Supported versions: the latest release only.

### Fixed problems

- **0.3.4.** In 0.3.0 to 0.3.3, installed with the `onnx` or `local` extra, starting `shaula-mcp` or
  calling `find_skills` in a folder that holds a Python file named like a module the search uses
  (`random.py`, `numpy.py`) ran that file. An agent starts the server in the project it works in, so
  a project from someone else could run code this way. With `[mcp]` alone, `shaula-mcp` and
  `find_skills` were not affected.
- `python -m shaula.router.installed`, which the README named up to 0.3.3, runs such a file with any
  install and any version, as `python -m` always does; so does every other `python -m shaula.router...`.
  Use the commands instead: `shaula-installed` (0.3.4), `shaula-build-index` and so on.
- **0.3.4.** On Windows, `shaula-scan owner/repo`, `shaula-refresh`, `shaula-autoupdate`,
  `shaula-online --accept-submissions` and the `check_skill` tool of `shaula-mcp --external` ran a
  `git.exe` lying in the folder they were started in, in every earlier version that has them.
- **0.3.4.** With the `local` extra and `sentence-transformers` before 6.0, a folder
  `intfloat/multilingual-e5-base` in the working folder was loaded in place of the search model, with
  any code in it.
- **0.3.4.** On Windows, with the `local` extra on a machine that also has Pillow (this package does
  not install it), loading the search model loaded a `fribidi.dll` lying in the working folder.
  macOS looks in the working folder as well; that was not tried on a Mac. The search now runs in the
  home folder on every system. A program of your own that loads the model in its own process
  (`SkillRouter`) still loads it in the folder you start it in; `find_skills` does not.
- **0.3.4.** On Windows, `shaula-refresh`, `shaula-autoupdate` and `shaula-online` no longer take a
  `.cmd` or `.bat` file as the second scanner (`--scanner`): a folder name in a scanned or submitted
  repository could have been read as a command.
- **0.3.4.** `shaula-scan` and `shaula-add` answered `no_finding` for a skill they had not read: one NUL
  character in the file, a file over 1 MB, a command after the 4,000th character of a line, a script
  with a picture's ending, or in a repository a link to a file outside the skill was enough. They now
  read those, or report that they did not. `shaula-scan owner/repo --skill NAME` also passed over
  another folder that gives itself the same name, and did not say which folders it had left out for a
  skill at the top of its repository. `shaula-refresh` had the same gap for links.
- **0.3.4.** A repository with file names like `../folder/SKILL.md` made `shaula-refresh`,
  `shaula-autoupdate` and `shaula-online --accept-submissions` read a skill of that path on the
  machine they run on, outside the folder they fetch to, as if it came from the repository. Nothing
  was written there. These commands and `shaula-scan owner/repo` no longer write a repository's files
  to the disk (only for `--scanner`, those with plain names): they read them from git's objects.
- **0.3.4.** A skill's name could print control characters through `shaula-scan` that rewrite what the
  terminal shows, and could put a command into the install command it prints (`--skill "a$(...)"`).
  Such a name is now left out of that command. In PowerShell 5.1 with `npx.cmd` an `&` in a name
  without spaces was enough, so names like `R&D` are left out as well.
- A skill scanned with an earlier version should be scanned again.
- **0.3.4.** A label from `shaula-add` stayed on a skill after its files had changed. An `unreviewed`
  label is now dropped when the SKILL.md changes, or the size or time of a file beside it; a `caution`
  label stays until the skill is added again. Of a skill added by its SKILL.md alone, or by its address,
  only that file was read (`"basis": "rule-scan-md"`): what lies beside it is not looked at. Changes in
  a `.git` folder and to `.pyc` files do not count, as git and Python write those by themselves; read
  them as you would any other file of a skill you did not write. Skills added from a folder, a file or
  an address with an earlier version show no `unreviewed` label until they are added again.
- **0.3.4.** `shaula-refresh`, `shaula-autoupdate` and `shaula-online --accept-submissions`, started
  inside a project, asked git with the settings in that project's `.git/config`, which can name a
  program to run. A cloned project does not bring that file along; one that came as an archive may.
- **0.3.4.** `shaula-add NAME`, in a folder that holds a folder NAME, put that folder's skill in the
  place of the one you had added. A bare name now always means the skill already added.

- **0.3.4.** A skill of the project worked in, with the name and description of one of yours, was
  returned in the place of yours, without a mark. Yours now stands first, and the project's is marked
  `project: true`.

Update with `pip install --upgrade shaula-skill-router` and update the plugin (see the README), then
restart the agent.
