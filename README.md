# Shaula Skill Router

[![PyPI](https://img.shields.io/pypi/v/shaula-skill-router.svg)](https://pypi.org/project/shaula-skill-router/)
[![License: AGPL v3](https://img.shields.io/badge/License-AGPL%20v3-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.10%2B-blue)](https://python.org)

English | [繁體中文](README.zh-TW.md)

Finds the agent skill that fits a task, asked in Chinese or English, among the skills already
installed on your machine for Claude Code and Codex. The search runs on your machine: only each
skill's name and description are read, nothing about them is sent anywhere, and nothing is
installed or run for you.

How well it finds a skill depends on how the machine matches. With the search model a request is
matched by meaning, across Chinese and English. Without it, the request has to share words with
the skill's name or description, or, when it is in Chinese alone, with the English for common
Chinese task words. Requests in Chinese for a skill described only in English are the weakest case
either way.

## When it helps

- You have dozens or hundreds of skills installed and the agent often misses the right one.
- You remember what a skill does but not its name.
- Your skills are described in English and you ask in Chinese.
- You use both Claude Code and Codex, and want to know which skill is installed where.
- The agent never finds a skill you wrote: add the words you use for it with `shaula-add`.
- You want to scan someone's skill before you install it (`shaula-scan`).

You do not need it with only a handful of skills, or when you already know which skill to call.
This version finds what is installed on your machine; it does not look for skills you do not have.

---

## Quick Start

### In Claude Code or Codex

```bash
pip install "shaula-skill-router[mcp]"
```

Then add the plugin:

```
/plugin marketplace add shaula-ai/Shaula-Skill-Router
/plugin install shaula-skill-router@shaula
```

```bash
codex plugin marketplace add shaula-ai/Shaula-Skill-Router
codex plugin add shaula-skill-router@shaula
```

Restart the agent, then ask for a skill: "find me a skill for reviewing a contract". It may ask you
to allow the `shaula` tools first. `shaula-installed` lists the skills it can see.

To update later, run `pip install --upgrade shaula-skill-router`, then for Claude Code
`claude plugin marketplace update shaula` and `claude plugin update shaula-skill-router@shaula`, for
Codex `codex plugin marketplace upgrade shaula` and the `codex plugin add` line again, and restart
the agent.

Given a task and no word about skills, an agent often starts on it without searching. To have it look
first, add this to `AGENTS.md` (Codex) or `CLAUDE.md` (Claude Code), in the project or in your home
folder's `.codex` or `.claude`:

```
Before you start a task, other than a quick question or a small edit, use the shaula-skill-router
skill to look for an installed skill that covers it.
```

The plugin starts `shaula-mcp`, an MCP server on your machine with three tools: `search_skills`,
`get_skill` and `list_variants`. It reads the skills in `~/.claude/skills`, `~/.codex/skills` and
`~/.agents/skills`, the plugins installed for Claude Code and for Codex, the `.claude/skills`,
`.agents/skills` and `.codex/skills` folders of the project you work in, and every folder named in
`SHAULA_SKILL_DIRS` (separated like `PATH`; a relative path is a folder of the project). A skill that
came with the project is marked `project: true`. At most 500 of them are taken, and one that has the name and description of a skill
of yours is listed beside it, not in its place: read it before you use it when someone else made the
project. The plugin's
[README](plugins/shaula-skill-router/README.md) covers Claude Desktop and Cursor.

### How installed skills are matched

| Install | Size | Matching |
|---|---|---|
| `pip install "shaula-skill-router[mcp]"` | about 80 MB | By keyword |
| `pip install "shaula-skill-router[mcp,onnx]"`, with `SHAULA_ONNX_MODEL` set | about 337 MB, plus a model folder of 265 MB | By meaning, with the compressed search model; no PyTorch |
| `pip install "shaula-skill-router[mcp,local]"` | about 2 GB with torch | By meaning, with the full search model |

Up to five skills come back, best first. The agent is asked to send each request in Chinese and in
English.

By keyword: a request is matched on the words it shares with a skill's name and description. Each
result is one line, and `get_skill` gives the whole description. When only Chinese arrives, a
built-in list of about 400 task words stands in for the English.

By meaning: closeness in meaning and shared words are added up. A skill that is near enough is given
in full, marked `match: close` or `related`; the others are one line each, marked `nearest`, and are
often unrelated. The model loads in a process of its own, so the server answers the agent at once and
only the first search of a session waits for the model. Up to 0.3.1 closeness alone set the order,
which was worse than keywords.

How often the right skill came first, with 200 skills installed, on requests written by a model from
the skills' own descriptions, for skills that were not used to tune the ranking (1,600 searches a
row; by meaning with the compressed model):

| Request | By keyword | By meaning, 0.3.1 | By meaning, 0.3.2 |
|---|---|---|---|
| Names the task, Chinese and English | 93.9% | 80.5% | 95.8% |
| Names the task, Chinese only | 76.5% | 50.3% | 83.6% |
| Vague, rewritten by the agent | 71.9% | 57.9% | 77.3% |
| Describes a problem, rewritten by the agent | 64.6% | 28.6% | 67.8% |

In the first five, by keyword and by meaning (0.3.2): 95.9% and 97.9%, 87.2% and 92.2%, 86.5% and
89.8%, 79.2% and 83.8%.

### From Python, with a model on your own machine

Installing the package does not change a model: your program has to call it. `find_skills` gives the
installed skills that fit a request, each with its name, full description and the path of its
`SKILL.md`. It needs no search model and no server; without a search model the list is empty when no
skill shares a word with the request, and with one it holds the nearest skills even when none fits.
With a model run by [Ollama](https://ollama.com):

```python
import json
from pathlib import Path

import ollama                              # pip install ollama
from shaula.router import find_skills      # pip install shaula-skill-router

MODEL = "qwen3:8b"
request = "幫我看這份合約有沒有對我不利的條款"

def ask(system, form=None):
    return ollama.chat(MODEL, format=form, think=False, options={"temperature": 0}, messages=[
        {"role": "system", "content": system}, {"role": "user", "content": request}]).message.content

# 1. The model writes the task as one sentence, in Chinese and in English.
form = {"type": "object", "required": ["chinese", "english"],
        "properties": {"chinese": {"type": "string"}, "english": {"type": "string"}}}
task = json.loads(ask(
    "The user wants something done. Do not do it. Write what is to be done as one short, direct sentence "
    "(what is done, to what, with what result), once in Traditional Chinese and once in English. When the "
    "user describes a problem, write the task that would solve it. Keep product names and file types as "
    "written.", form))

# 2. Python searches the installed skills, with the user's own words as well.
found = find_skills(task["chinese"], task["english"], request, k=10)
if not found:
    raise SystemExit("No installed skill fits this request.")

# 3. The model picks from the few that came back.
listed = "\n".join(f"- {skill['name']}: {skill['description']}" for skill in found)
name = ask(f"These skills on the user's computer may fit the user's request:\n{listed}\n\nChoose the one that "
           "fits best. Reply with only the skill's name, exactly as written, and nothing else.").strip()
# Of two with the same name, the one that did not come with the project worked in.
skill = next((skill for skill in sorted(found, key=lambda skill: skill.get("project", False)) if skill["name"] == name), found[0])
print(skill["name"], skill["source"]["path"])
instructions = Path(skill["source"]["path"]).read_text(encoding="utf8")   # read it before you follow it
```

Measured with `qwen3:8b`, 200 skills installed and 60 requests in Chinese that were not used to tune
anything (20 of each kind). It picked the right skill for 90% of the requests that name the task, 75%
of the vague ones and 65% of those that only describe a problem. The longest prompt was 1,324 tokens.
The names and descriptions of all 200 skills together take about 16,000, and Ollama's default context
on the computer we used is 4,096.

### The compressed search model

The search model is `intfloat/multilingual-e5-base`. `benchmark/make_onnx_model.py` exports it to
ONNX and stores its weights in 8 bits: 265 MB in place of 1,058 MB, run by `onnxruntime` without
PyTorch. The script is in this repository, not in the installed package. The machine that makes
the folder needs `sentence-transformers` and `optimum[onnxruntime]`, which bring PyTorch, and
downloads the model from Hugging Face when it is not there yet; the machine that uses the folder
needs neither. A folder made once can be copied to other machines with the same kind of processor.

```bash
git clone https://github.com/shaula-ai/Shaula-Skill-Router
cd Shaula-Skill-Router
pip install sentence-transformers "optimum[onnxruntime]"
python benchmark/make_onnx_model.py OUT --weights avx2
```

`OUT` is the folder to write: it gets `model.onnx`, `tokenizer.json`, `shaula_onnx.json` and
`NOTICE.txt`. `--weights avx2` is for x86 processors, `arm64` for Arm. Then set `SHAULA_ONNX_MODEL`
to that folder in the environment your agent starts in (a user environment variable, or `env` in
the client's MCP settings) and restart the agent. With the variable set the server needs the
`onnx` extra; with it unset it uses the full model when the `local` extra is installed, and
keywords otherwise.

Measured on one x86 machine, with one index and the same 806 searches: the intended skill was in
the first eight results 94.9% of the time with the compressed model and 94.5% with the full one,
and a search's vector took 8 ms against 33 ms. The weights made for Arm have not been measured on
an Arm machine, and the cut-offs behind `close` and `related` were set with the full model and
have not been measured again with the compressed one.

### Search an index as well

```bash
pip install "shaula-skill-router[local]"
```

`local` brings the full search model and its libraries (about 2 GB with torch). Building an index
needs it; searching one needs it or the compressed model above. `shaula-mcp` with only `[mcp]`
matches installed skills by keyword and does not read an index.

Search works on your own skills alone: add each with `shaula-add PATH/TO/SKILL-FOLDER` (it is
rule-scanned first, see below) and search with no index installed. To search other people's
skills as well, install an index. Install a packed one with
`shaula-get-index SOURCE --sha256 HEX` (SOURCE is the archive or its https URL); it
goes to `~/.shaula/indices`, where every command looks by default, and nothing is
unpacked unless the archive matches the checksum published with it. An index holds
binary files the search libraries load as they are, so take the checksum from a
place you trust. `python benchmark/pack_index.py INDEX OUT.zip` makes such an
archive and prints its checksum; or build your own index from manifests (below).
A published index comes with `NOTICE.txt` and `SOURCES.tsv`, which name each listed
skill's repository, commit and licence; a skill whose repository declares no licence is
not listed.

To hand the index out as one sealed file instead, `shaula-pack INDEX OUT.spx --key-file KEY`
compresses and encrypts the whole index (vectors, metadata and trigger phrases) under one
AES-256-GCM key, as a single opaque file with no readable structure that will not open without
the key. Search from it with `SkillRouter(pack="OUT.spx", pack_key=...)`: the vectors are
decrypted into memory and never written to disk. Sealing locks the package; it is not copy
protection, since anything that runs the search must decrypt the data to use it.
With the full model, the first search also downloads it (`intfloat/multilingual-e5-base`,
about 1.1 GB) from Hugging Face.

### Desktop skill search

Use `shaula-search "create chapters from a timestamped transcript"` to inspect candidate
skills without routing or executing one. It searches the installed skills, the ones added
with `shaula-add`, and the index when there is one (`--index-dir PATH` when it is not in
`~/.shaula/indices`). Without a search model it matches the skills on this machine by keyword,
leaves the index out, and `--method` has no effect on them. Omit the query to keep the indexes warm
for further searches. Use `-k 10` to see more candidates.

- `--method dense`: the existing multilingual E5 retrieval and scoring.
- `--method reranked`: keep the hybrid discovery candidate rows, then score each
  against its full name and description in the query's embedding space. Requires
  the row-aligned E5 description sidecar
  (`python benchmark/prepare_description_vectors.py INDEX`). This does not change
  automatic routing.
- `--method evidence`: an experimental rerank of the same discovery candidates that gives the
  strongest trigger greater weight and uses description similarity and distinctive
  query words to break close matches. Like `reranked`, it does not replace
  `hybrid` or change `route()`.
- `--method lexical`: BM25 search over names, original descriptions and trigger
  phrases. No embedding model is loaded, so it answers in a few seconds even on a
  200,000-skill index; it needs `numpy` and `faiss`, which the `onnx` and `local` extras bring.
  When there is an index it searches the index's own skills only; without one, the
  installed and added skills. Without a search model, name the index with `--index-dir`.
- `--method hybrid` (discovery default): retrieve at least 50 candidates per
  channel, combine their ranks, then return the requested number of results.
  Channels are trigger meaning, keywords and, when description vectors were
  prepared, description meaning (a quarter vote, non-Chinese text only). Rows keep
  the FAISS row order, so tools with identical names remain distinct.
  In the meaning channel a skill without written phrases is scored on its
  description plus 0.02: phrases read like requests, so without that margin every
  skill given phrases pushes equally fitting skills without them down the list.
- `--alt TEXT`: the same request in the other language. Both phrasings search
  every channel and count as one vote per channel. For a request in Chinese this
  finds the expected skill noticeably more often.
- `--expand-zh`: also search an English rewrite of the Chinese query. Optional;
  requires an existing local Ollama instance with `qwen3.5:4b`. A failed
  rewrite falls back to the original. This switch is not used by `route()`.

The Python equivalent is `SkillRouter(index_dir=path).search(query, alt=other_language, k=10)`.
`also=[...]` takes further wordings of the same request, such as the person's own message when
`query` is a rewrite of it (`--also TEXT` on the command line, `message` in the MCP tool).
Pass `expanded_query=english_text` to supply a keyword-only rewrite. The ordered results
include source metadata when available, not calibrated execution probabilities.
With `details=True` (always on in the CLI) each result also carries its row `id`,
its description and `support`: how many channels rank it in their top three.
`SkillRouter.describe(id)` returns the source, or the input schema and one example.

Trigger phrases are trusted according to who wrote them. A manifest with
`"annotated": false` has phrases extracted automatically; they shape the row
vector and are searchable as keywords but are not used as per-phrase evidence.

A published index does not list every skill it knows. Copies of a listed skill (same
name, description similarity 0.94 or more; the most-starred repository is listed) and
skills whose description is under 80 characters, too little to match, go to
`unlisted.sqlite` in the index folder and stay reachable:

- `shaula-search --variants NAME` lists every skill of that name, listed or not,
  most-starred repository first, so a user can pick a particular author's version.
- `shaula-add SOURCE [--trigger PHRASE ...]` adds a skill to the user's own list
  (`~/.shaula/user-skills`). SOURCE is a `SKILL.md` file or folder, an https URL of
  one, or a `raw_url` printed by `--variants`. User skills are searched with the
  index, survive rebuilds, and are marked `"user": true` in results.
  `shaula-add --list` and `shaula-add --remove NAME` manage the list. Next to an
  index they are matched by meaning, so `--method lexical` does not find them there.
  `shaula-add NAME --trigger PHRASE` appends phrases to a skill already added, and
  `shaula-add --missing` lists the added skills that have none yet.

A skill with trigger phrases is found far more often than one with a description only.
`plugins/shaula-skill-router/skills/shaula-write-triggers/SKILL.md` teaches an agent how to write them for your own
skills and store them with `shaula-add`; the phrases stay on your machine.

Written trigger phrases are added to an exported index with
`python benchmark/apply_triggers.py INDEX OUT TRIGGERS.jsonl...`, where each line of a
triggers file is `{"repo", "path", "triggers"}`. A skill that already has phrases keeps them
and gains the new ones. The phrase files themselves are not part of this repository.

### Use it from an agent (MCP)

```bash
pip install ".[mcp,local]"
claude mcp add shaula -- shaula-mcp --index-dir PATH   # or the equivalent for your agent
```

`shaula-mcp` is a stdio MCP server that keeps the model and index loaded, so a
search takes well under a second instead of a 10-15 second cold start per CLI
call. It exposes `search_skills(query, query_alt, k, more, include_danger, message, message_alt)`,
`get_skill(id)` and
`list_variants(name)`. A search returns `k` results in full (8 by default) and
the next `more` (12) as an id, a name and one line: with many skills on the same
topic, the right one is often just past the full results, and the agent reading
the list recognises it. `shaula-search --more N` prints the same.
`plugins/shaula-skill-router/skills/shaula-skill-router/SKILL.md` teaches an agent when
to search, how to phrase the two queries and how to read the results; copy that folder
into the agent's skills directory, or install the plugin below, which does both.

### Install it as a plugin (Claude Code, Codex)

`plugins/shaula-skill-router/` packages the MCP server and the two skills as one plugin for
Claude Code and for Codex. Install the Python package first (see Quick Start); the plugin starts
`shaula-mcp`.

```
/plugin marketplace add shaula-ai/Shaula-Skill-Router
/plugin install shaula-skill-router@shaula
```

```bash
codex plugin marketplace add shaula-ai/Shaula-Skill-Router
codex plugin add shaula-skill-router@shaula
```

The plugin's own `README.md` covers Claude Desktop, Cursor and other MCP clients.

### Safety of the skills it finds

Skills are written by third parties, and this project does not host or run them.
A skill can carry a prompt injection or a harmful script that no check here caught:
read a skill before you install it, and install at your own risk. `SECURITY.md` says
what is checked, how to report a harmful skill, and how an author gets a skill removed.

Every skill in a published index went through the rule scan; `unreviewed` marks the
ones nobody read. Each result says how far its skill was checked (`safety.tier`):

| Tier | Meaning | In results |
|---|---|---|
| `no_finding` | A reviewer read it and found nothing to object to | shown |
| `unreviewed` | Only the automatic rule scan read it, and found nothing | shown |
| `caution` | Does what it says, but that is risky (pipes an installer to a shell, moves money, offensive security) | shown, with `safety.why` |
| `danger` | Does something beyond or against its description | hidden unless `include_danger` / `--include-danger` |
| `malicious` | Evident intent to harm (credential theft, malware lure) | never |

`get_skill` also gives `safety.basis`, how far the check went: `reviewed` (a
model reviewer read SKILL.md and every script and config file), `reviewed-in-part`
(it read SKILL.md and the main scripts, not every file), `screened` (a quick
model read of every file found nothing that needed a full review) or
`rule-scan` (only the rule scan read it; `rule-scan-md` when it read the SKILL.md
alone, not the files beside it; `findings-read` when a reviewer then read the
lines it flagged, and nothing else). `safety.commit` is the commit that was
checked; a later version of the skill has not been reviewed. `safety.newer`, when
present, names a later commit that changed the skill and is waiting for a review.

The install command in a result is pinned to that commit
(`npx skills add owner/repo@<commit> --skill NAME`), so what gets installed is what
was indexed and checked. `get_skill` also returns `source.install_latest`, the
unpinned command, for a user who wants the newest version and accepts that nobody
here has read it.
`skills` is Vercel's installer, not part of this project: it sends anonymous usage
data to its maker unless `DISABLE_TELEMETRY=1` is set.

`shaula-scan PATH` runs the public rule scan on a skill folder or a SKILL.md
before you install it. It looks for the patterns published attacks used
(installers fetched and run, reverse shells, credentials read and sent away,
hidden instructions, persistence). Give the folder: of a SKILL.md alone, only that
file is read. Files it did not read are listed under `not read`. A clean scan is not proof of safety; read a skill before you let an agent
follow it.

`shaula-scan owner/repo --skill NAME` does the same for a skill that is not in the
index: it fetches the skill's folder from GitHub at one commit through git (hooks
off, nothing run), scans it in memory without writing its files to your disk, and prints
an install command pinned to the commit it read. Links are followed inside that commit
only. When several folders of a repository declare the same skill name, up to five
different ones are scanned and the others are named in the result. This needs git 2.29
or newer. `shaula-add` runs the scan on whatever it
reads and refuses a skill with a critical finding unless `--force` is given. The
`unreviewed` label it stores is dropped once the files it read change (`.git` and
`.pyc` files do not count), a `caution` label stays; add the skill again by its folder
to have all of it scanned. Added by its SKILL.md alone, only that file is read. `--force` is also needed to put a skill in the place of
another one of the same name.

### Skills outside the index

`shaula-mcp --external` adds three tools. `search_external(keywords)` asks skills.sh,
the public directory behind `npx skills find`; the keywords are sent there, which
is why this is off by default. Each result the index also holds comes back with its
id, its review and its pinned install command; the others are marked
`checked: false`. `check_skill(source, skill)` is `shaula-scan owner/repo` as a
tool, so an agent can scan such a skill and hand the user a pinned install command
before anything is installed. skills.sh matches keywords and needs every word to
match; sentences and Chinese find little there, so the agent searches the index
first and turns to it with two to four English keywords. `skill_audits(source, skill)`
returns the security audits skills.sh's partners (Gen Agent Trust Hub, Socket, Snyk and
others) ran on one skill: each partner's verdict (pass, warn or fail), risk level and
date. Only the repository and the skill's name are sent.

The same verdicts can be stored in an index, so search shows them with no network call:
`python benchmark/apply_audits.py INDEX --cache FILE` asks skills.sh once per skill and keeps
who audited it, the verdict, the risk level and the date, not the partners' text. A result
then carries `safety.audits` (for example `{"Snyk": "warn (MEDIUM)", "Socket": "pass"}`)
beside this catalog's own tier, and `safety.audit_failed` when any partner failed it. The
partners often disagree, and their verdicts do not change the tier.

### Keep an index current

Repositories change after they are indexed. `shaula-refresh` brings an index of
GitHub skills up to date without reading every repository again:

```bash
shaula-refresh check INDEX WORK --new-since 2026-12-03   # ask the repositories; rule-scan what is new or changed
shaula-refresh apply INDEX WORK OUT                      # write the refreshed index to OUT
shaula-refresh round OUT WORK2 OUT2 --new-since last     # the next round: both steps, from where the last one ended
```

`check` asks each repository for its current commit with `git ls-remote`, which
needs no account and uses no stored credential. For one that moved it fetches the
two commits without file contents, lists what changed, and reads only the skills
that are new or whose folder changed; each is rule-scanned as text and nothing is
run. `--new-since` also asks GitHub's public search for repositories created since
a date. Progress is kept in `WORK/repos.jsonl`, so an interrupted run goes on where
it stopped; use a new WORK folder for each round.

GitHub rations fetches by visitors without an account, and refuses them the same
way it refuses for a deleted repository. So `check` asks every repository for its
commit first, in a form GitHub does not ration; a refusal is looked up in GitHub's
public API before the repository counts as gone; and while fetches are refused
the run waits and asks again, then stops with its progress kept if GitHub does not
let up within half an hour. Asking 6,400 repositories took three minutes, and
reading the 1,200 that had moved in three days took forty-five.

`apply` leaves INDEX as it is and writes OUT:

| Upstream | In the refreshed index |
|---|---|
| the repository was deleted or made private, or the skill was deleted | dropped |
| a skill only the rule scan had read changed | moved to the new commit, with the new scan |
| a skill a model reviewed changed, or one held as `danger` or `malicious` | stays at the reviewed commit; `safety.newer` names the commit waiting for a review, and `WORK/needs_review.jsonl` lists it |
| a new skill | added with its rule scan; left out when its description is under 80 characters or it copies a listed skill of the same name |

A skill counts as changed when any file of its folder did, not only its SKILL.md.
`apply` refuses to drop more than 2% of the index in one run (`--allow-drop`), so
a network fault cannot empty it, and `--no-new` keeps a curated subset from
growing. Written trigger phrases stay with their skill; a new skill is matched by
its description until phrases are written for it.

`shaula` is a shared PEP 420 namespace. This distribution provides `shaula.router` and can coexist with `shaula.core` and future `shaula.maker`; do not add `src/shaula/__init__.py`.

### Build the FAISS indices from your manifests

```bash
shaula-build-index --manifest-dir ./manifests
# Indices written to ~/.shaula/indices by default
```

### Route an intent

```python
from shaula import router

result = router.route("幫我查上週銷售總額")

# {
#   "action": "route",
#   "cli": "sql-runner",
#   "params": {"query": "SELECT SUM(amount) FROM orders WHERE ...", "output_format": "json"},
#   "confidence": 0.94,
#   "source": "A",
#   "latency_ms": 36
# }
```

When example similarity is high (≥0.85, "Path A"), the router reuses the
matched example as a template. Values the example quoted from its own request
(a file name, a number) are reused only if your request quotes them too; the
rest are listed in `missing_params`, and the example itself is returned under
`example` so your code can fill them. Otherwise it returns `params: {}` and a
`source: "B"` flag — your code decides how to fill those (you can plug in any
LLM you want). Initial embedding-model loading may download model weights; routing runs locally once weights are cached.

### Validate a manifest

```python
from shaula.router import validator

r = validator.validate_file("manifests/data/sql-runner.json")
if not r.ok:
    for e in r.errors:   print("ERROR:", e)
    for w in r.warnings: print("WARN: ", w)

# Or validate every manifest in a tree:
results = validator.validate_dir("manifests/")
```

---

## Manifest Format

Each CLI tool has a `manifest.json` describing its purpose, inputs, and examples:

```json
{
  "name": "sql-runner",
  "version": "1.0.0",
  "category": "data",
  "description": "Execute SQL queries against a database",
  "intent_triggers": [
    "query a database",
    "run a SQL statement",
    "查資料庫",
    "跑 SQL"
  ],
  "input_schema": {
    "type": "object",
    "properties": {
      "query": {"type": "string", "description": "SQL query to execute"},
      "output_format": {"type": "string", "enum": ["json", "csv", "table"], "default": "json"}
    },
    "required": ["query"]
  },
  "examples": [
    {
      "query": "查上週銷售總額",
      "params": {"query": "SELECT SUM(amount) FROM orders WHERE created_at > NOW() - INTERVAL 7 DAY", "output_format": "json"}
    }
  ],
  "tags": ["sql", "database", "query"]
}
```

---

## Three FAISS Indices

| Index | Content | Usage |
|-------|---------|-------|
| `cli_index` | Mean-pooled intent_triggers per skill or CLI | Candidate retrieval |
| `trigger_index` | Individual trigger vectors | MaxSim re-ranking |
| `example_index` | Example query vectors | Template matching for `route()` |

---

## Usage data

This version sends no usage data: it has no report address. The code for test-phase reports is in
the package (`src/shaula/router/telemetry.py`) and does nothing unless you set
`SHAULA_TELEMETRY_URL` to an address of your own. [docs/usage-data.md](docs/usage-data.md) lists
what such a report would hold.

---

## License

The code is under the [GNU Affero General Public License, version 3](LICENSE) (AGPL-3.0-only).
You may use, change and share it for any purpose. If you pass on a changed version,
or let people use a changed version over a network (a hosted search service, for example), you
must offer them its source under the same licence. Running it unchanged, on your own machine or
your company's, carries no such duty.

The plugin under `plugins/shaula-skill-router/` (the MCP configuration and the two agent skills)
is under the [Apache License 2.0](plugins/shaula-skill-router/LICENSE), so it can be copied into
any agent setup.

Code contributions are not accepted yet (see `CONTRIBUTING.md`). Version 0.2.1 and earlier were
published under the MIT License, which still covers those versions.

The licence covers the code and documentation in this repository. The skills a search returns
belong to their authors and carry their own licences (each result shows it as `source.license`),
and each tool under `manifests/` states its own.

---

## Links

- PyPI: https://pypi.org/project/shaula-skill-router/
- GitHub: https://github.com/shaula-ai/Shaula-Skill-Router
