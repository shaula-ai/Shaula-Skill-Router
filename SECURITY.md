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
