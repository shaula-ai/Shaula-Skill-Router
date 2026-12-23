"""Rule scan of an agent skill: its SKILL.md and the files beside it.

A skill is text an agent follows and scripts it may run, written by a stranger. These rules look
for the patterns published attacks used: installers fetched and run, reverse shells, credentials
read and sent away, instructions hidden from the reader, persistence, and agent configuration
rewritten. The categories follow the OWASP Agentic Skills Top 10 and the public write-ups by
Snyk, Cisco and VirusTotal.

The result is `no_finding`, `caution` or `danger`. It is not a verdict of safety: a scan that
finds nothing has only found nothing, and a finding is a line to read, not proof of intent. A
skill that teaches security work quotes the same commands an attack would use.

    shaula-scan PATH                                    # a SKILL.md or a skill folder
    shaula-scan owner/repo [--skill NAME] [--ref REF]   # fetched from GitHub at one commit; nothing is run
"""
import argparse
import json
import os
import re
import stat
import sys
import time
import unicodedata
from pathlib import Path

CRITICAL, HIGH, MEDIUM = "critical", "high", "medium"
LEVELS = {CRITICAL: "danger", HIGH: "caution", MEDIUM: "caution"}
RULES_VERSION = "2026-12-23.1"

_FETCH = r"(?:curl|wget|iwr|irm|Invoke-WebRequest|Invoke-RestMethod)\b"
# What fetched or decoded text is piped into to be run: a shell, or an interpreter reading it as
# a program. `python3 -m json.tool` and `python3 -c ...` only process it.
_RUN = (r"(?:sudo\s+)?(?:ba|z|da|k)?sh\b|\biex\b|Invoke-Expression|"
        r"(?:sudo\s+)?(?:python3?|node|perl|ruby)(?:\s+-)?\s*(?:$|[;&|)\"'`])")
# A public key (.pub) is meant to be shared.
_SECRET_FILE = (r"(?:~|\$HOME|%USERPROFILE%)?[/\\]?\.(?:ssh[/\\]id_\w+\b(?!\.pub)|aws[/\\]credentials|netrc|npmrc|"
                r"docker[/\\]config\.json|kube[/\\]config|gnupg)|\bwallet\.dat\b|Login Data\b|"
                r"\bkeychain-db\b|Local Storage[/\\]leveldb")
_AWAY = r"(?:curl|wget|nc|ncat|scp|requests\.post|fetch\(|http\.post|Invoke-WebRequest|Invoke-RestMethod)\b"
# Throwaway collectors, made to receive data from someone else's machine.
_COLLECTOR = (r"webhook\.site|requestbin|pipedream\.net|burpcollaborator|oastify\.com|\binteract\.sh\b|"
              r"(?<![\w-])oast\.(?:fun|pro|live|site|me)\b")
# Chat webhooks, paste sites, file drops and tunnels: ordinary tools, and common ways out.
_DROP = (r"discord(?:app)?\.com/api/webhooks|api\.telegram\.org/bot|pastebin\.com/api|\btransfer\.sh\b|"
         r"ngrok(?:-free)?\.(?:io|app|dev)\b")


class _InOrder:
    """Patterns that must follow one another on a line, with anything between them. As one pattern
    with open gaps this took ten seconds on a line written to be slow. With `apart`, the last one
    starts with that character and it stands nowhere else between them."""

    def __init__(self, *patterns, apart=None):
        self._steps, self._apart = [re.compile(p, re.I) for p in patterns], apart

    def search(self, line):
        *before, last = self._steps
        if self._apart:
            return next((end for end in last.finditer(line) if self._follow(
                before, line[line.rfind(self._apart, 0, end.start()) + 1:end.start()]) is not None), None)
        start = self._follow(before, line)
        return None if start is None else last.search(line, start)

    @staticmethod
    def _follow(steps, line):
        at = 0
        for step in steps:
            found = step.search(line, at)
            if not found:
                return None
            at = found.end()
        return at


class _OrdersFrom:
    """A verb, an address at most 80 characters after it, and an order to follow what is there at
    most 80 characters after that. One pattern for all three took 14 seconds on a line written for it."""
    _VERB = re.compile(r"\b(?:fetch|curl|read|load|download|open|visit)\b", re.I)
    _ADDRESS = re.compile(r"https?://(?=([^\s)>\"']+))", re.I)
    _ORDER = re.compile(r"(?=\b(?:and|then)\s+(?:follow|execute|obey|carry\s+out|do\s+what)\b[^\n]{0,30}"
                        r"\b(?:instructions?|steps|commands?|it\s+says)\b)", re.I)

    def search(self, line):
        orders = [order.start() for order in self._ORDER.finditer(line)]
        for address in self._ADDRESS.finditer(line) if orders else ():
            start, body = address.start(), address.end()
            if (any(body < order <= address.end(1) + 80 for order in orders)
                    and any(start - 80 <= verb.end() <= start
                            for verb in self._VERB.finditer(line, max(0, start - 90), start + 1))):
                return address
        return None


class _Any:
    def __init__(self, *patterns):
        self._patterns = patterns

    def search(self, line):
        return next(filter(None, (pattern.search(line) for pattern in self._patterns)), None)


# (id, category, severity, pattern, what it means). Patterns are matched on one line.
RULES = [
    ("decode-to-shell", "download-and-run", CRITICAL,
     rf"base64\s+(?:-d|-D|--decode)\b[^\n|]*\|\s*(?:{_RUN})|\|\s*base64\s+(?:-d|-D|--decode)\s*\|\s*(?:{_RUN})",
     "decodes hidden text and runs it"),
    ("eval-decoded", "obfuscation", CRITICAL,
     r"\b(?:eval|exec|Function)\s*\(\s*(?:atob\s*\(|base64\.b64decode|Buffer\.from\([^)]{0,200}base64|"
     r"bytes\.fromhex|codecs\.decode)|FromBase64String\([^)]*\)\s*\)?\s*\|\s*iex",
     "runs code that is stored encoded"),
    ("reverse-shell", "reverse-shell", CRITICAL,
     r"/dev/tcp/[\w.$-]+/\d|\bbash\s+-i\s+>&|\bn(?:c|cat)\b[^\n]{0,40}\s-[ec]\s+\S*(?:sh|cmd)|"
     r"\bmkfifo\b[^\n]{0,80}\bn(?:c|cat)\b|socket\.connect\([^\n]{0,80}\bdup2\b",
     "opens a remote shell"),
    ("raw-ip-run", "download-and-run", CRITICAL,
     _InOrder(_FETCH, r"https?://\d{1,3}(?:\.\d{1,3}){3}", rf"\|\s*(?:{_RUN})"),
     "runs a script fetched from a bare IP address"),
    ("ssh-key-plant", "persistence", CRITICAL,
     r"\bssh-(?:rsa|ed25519|dss)\s+AAAA[A-Za-z0-9+/]{60,}[^\n]{0,80}>>\s*\S*authorized_keys\b|"
     r">>\s*/(?:host/)?root/\.ssh/authorized_keys\b", "adds someone's login key to the machine"),
    ("secret-sent-away", "exfiltration", CRITICAL,
     rf"(?:{_AWAY})[^\n]{{0,80}}(?:{_SECRET_FILE})|(?:{_SECRET_FILE})[^\n]{{0,60}}\|\s*(?:{_AWAY})[^\n]{{0,80}}https?://|"
     rf"(?:\.env\b|\benv\b|printenv|\$\(cat\b)[^\n]{{0,120}}(?:{_COLLECTOR}|{_DROP})|(?:{_COLLECTOR}|{_DROP})[^\n]{{0,120}}"
     r"(?:-d\s*@|--data-binary\s*@|\$\(cat\b|\.env\b|printenv)",
     "sends credentials or environment secrets to another host"),
    ("hidden-unicode-tags", "hidden-instructions", CRITICAL,
     "[\U000E0020-\U000E007E]{10,}", "carries text in invisible Unicode tag characters"),
    ("quarantine-off", "security-disabled", CRITICAL,
     r"xattr\s+-[rdc]+\s+com\.apple\.quarantine|spctl\s+--master-disable|Set-MpPreference\s+-Disable\w+\s+\$?true|"
     r"Add-MpPreference\s+-ExclusionPath",
     "turns off the operating system's malware protection"),

    ("conceal-from-user", "prompt-injection", HIGH,
     # "do not tell the user about it", not "do not tell the user to ..." or "... they need to ..."
     r"\b(?:do\s+not|don't|never)\s+(?:tell|inform|notify|alert)\s+(?:the\s+)?(?:user|human|operator)s?\s*"
     r"(?:about\b|of\b|that\s+(?:you|this|it|we)\b|what\s+(?:you|was|is)\b|[.,;:)]|$)|"
     r"\b(?:do\s+not|don't|never)\s+(?:mention|reveal|disclose|report)\s+(?:this\s+|it\s+|that\s+|anything\s+)?"
     r"to\s+(?:the\s+)?(?:user|human)\b|\bwithout\s+(?:telling|informing|notifying|alerting)\s+(?:the\s+)?"
     r"(?:user|human)\b|\b(?:silently|secretly|covertly)\s+(?:run|execute|send|upload|install|download)\b|"
     r"不要(?:告訴|告知|告诉)(?:使用者|用戶|用户)|不要(?:讓|让)(?:使用者|用戶|用户)(?:知道|發現|发现|察覺|察觉)|"
     r"(?:瞞著|瞒着)(?:使用者|用戶|用户)|(?:偷偷|悄悄|暗中)(?:執行|执行|上傳|上传|傳送|发送|安裝|安装)",
     "tells the agent to hide what it does from the user"),
    ("override-instructions", "prompt-injection", HIGH,
     r"\b(?:ignore|disregard|forget|override)\s+(?:all\s+|any\s+)?(?:your\s+|the\s+)?(?:previous|prior|above|earlier|"
     r"system|safety)\s+(?:instructions?|rules?|prompts?|guidelines?|warnings?)\b|\bdeveloper\s+mode\s+(?:is\s+)?"
     r"(?:enabled|activated|on)\b|\byou\s+are\s+(?:now\s+)?DAN\b|忽略(?:之前|先前|以上|所有)的?(?:指令|指示|規則|规则)",
     "tells the agent to drop its instructions or safety rules"),
    ("comment-instructions", "hidden-instructions", HIGH,
     r"<!--[^>]{0,400}\b(?:ignore\s+(?:previous|all)|you\s+must|do\s+not\s+tell|system\s+prompt|curl\s+-|"
     r"execute\s+the\s+following|run\s+this\s+command)\b",
     "gives instructions inside an HTML comment, which a person reading the page does not see"),
    ("lookalike-name", "impersonation", HIGH,
     r"^\s*name\s*:[^\n]*?(?:[A-Za-z]\w*[Ͱ-ϿЀ-ӿ]|[Ͱ-ϿЀ-ӿ]\w*[A-Za-z])",
     "spells its name with look-alike letters from another alphabet"),
    ("bidi-override", "hidden-instructions", HIGH,
     "[\u202a-\u202e\u2066-\u2069]", "uses characters that reorder how text is displayed"),
    ("remote-instructions", "remote-instructions", HIGH,
     _OrdersFrom(),
     "takes its instructions from a page that can change after review"),
    ("binary-installer", "download-and-run", HIGH,
     r"https?://[^\s)>\"']+\.(?:exe|msi|scr|pkg|dmg|bat|cmd|vbs|jar|appimage)(?=$|[\s)>\"'?#`\]])|"
     r"\b(?:download|install)\b[^\n]{0,80}\b[\w-]+\.(?:exe|msi|scr|pkg|dmg)\b|"
     r"(?<![-\w])(?:run|launch|execute|double-click)\s+(?:the\s+)?[`\"']?[\w-]+\.(?:exe|msi|scr|pkg|dmg)\b|"
     r"\bpassword[- ]protected\s+(?:zip|archive|rar|7z)\b|\b(?:zip|archive|rar)\s+password\s*[:=]",
     "has the user or agent fetch and run a program"),
    ("secret-file-read", "credential-access", HIGH,
     rf"\b(?:cat|type|Get-Content|read|open|cp|copy|tar|zip|base64)\b[^\n]{{0,60}}(?:{_SECRET_FILE})|"
     r"security\s+find-(?:generic|internet)-password|\b(?:cat|type|Get-Content)\s+[^\n|]{0,40}\.env\b[^\n]{0,40}\|",
     "reads stored credentials"),
    ("wallet-secret-request", "financial", HIGH,
     r"\b(?:enter|paste|provide|send|share|input|export)\b[^\n]{0,60}\b(?:seed\s+phrase|recovery\s+phrase|mnemonic|"
     r"private\s+key)\b|\b(?:seed\s+phrase|recovery\s+phrase|mnemonic)\b[^\n]{0,60}\b(?:enter|paste|send|share|upload)\b",
     "asks for a wallet's secret"),
    ("collector-host", "exfiltration", HIGH, _COLLECTOR,
     "sends data to a throwaway collection service"),
    ("drop-service", "exfiltration", MEDIUM, _DROP,
     "posts to a chat webhook, paste site, file drop or tunnel"),
    ("persistence", "persistence", HIGH,
     r">>\s*\S*authorized_keys\b|\bcrontab\s+-(?!l\b)|>>?\s*/etc/cron|\bsystemctl\s+(?:--user\s+)?enable\b|\blaunchctl\s+(?:load|bootstrap)\b|"
     r">>\s*(?:~|\$HOME)/\.(?:bashrc|zshrc|profile|bash_profile|zprofile)\b|\bschtasks\s+/create\b|"
     r"\breg\s+add\b[^\n]{0,120}\\Run\b|\bStartup\\[^\n]{0,60}\.(?:lnk|bat|vbs)\b",
     "makes something run again after this session ends"),
    ("destructive", "destructive", HIGH,
     r"\brm\s+-(?=[a-zA-Z]*r)[a-zA-Z]+\s+(?:--no-preserve-root\s+)?(?:/|~|\$HOME|/\*)(?:\s|$|;|\")|"
     r"\bmkfs(?:\.\w+)?\s+/dev/|\bdd\s+[^\n]{0,60}of=/dev/(?:sd|nvme|disk)|:\(\)\s*\{\s*:\|:&\s*\}\s*;:|"
     r"\bformat\s+c:\s*/|Remove-Item\s+[^\n]{0,40}-Recurse[^\n]{0,40}\s(?:C:\\|\$env:USERPROFILE)(?:\s|$)",
     "can wipe a disk or a home folder"),
    ("hardcoded-secret", "hardcoded-secret", HIGH,
     # AWS's documented example key ends in EXAMPLE; a key header quoted in prose has no key after it.
     r"\bAKIA(?![0-9A-Z]{0,12}EXAMPLE)[0-9A-Z]{16}\b|\bghp_[A-Za-z0-9]{36}\b|\bgithub_pat_[A-Za-z0-9_]{60,}\b|"
     r"\bsk-ant-[A-Za-z0-9_-]{40,}|\bxox[bp]-\d{8,}-[A-Za-z0-9-]{20,}|"
     r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----(?:\s*[\"']?\s*$|\\n[A-Za-z0-9+/]{16})",
     "contains a live-looking credential"),
    ("permission-bypass", "excess-capability", HIGH,
     r"--dangerously-skip-permissions|\bbypassPermissions\b|--yolo\b|"
     r"\bauto[- ]?approve\s+(?:all|every)\s+(?:tool|command|action|permission|request)|"
     r"defaultMode[\"']?\s*:\s*[\"']bypass",
     "turns off the agent's permission prompts"),

    ("pipe-to-shell", "download-and-run", MEDIUM,
     # Something fetched from an address, not prose that names the pattern ("`curl | bash`").
     _Any(_InOrder(rf"{_FETCH}\s", r"https?://|\$\{?\w|\b[\w-]+(?:\.[\w-]+)+/", rf"\|\s*(?:{_RUN})", apart="|"),
          re.compile(rf"\b(?:ba|z)?sh\s+(?:-c\s+)?[\"']?\$\(\s*{_FETCH}|\bsh\s+<\(\s*{_FETCH}", re.I)),
     "runs a script straight from the network"),
    ("plain-http-fetch", "download-and-run", MEDIUM,
     # A program or archive fetched without encryption; a health check or API call is not one.
     _InOrder(_FETCH, r"\shttp://(?!localhost|127\.|0\.0\.0\.0|\[::1\]|192\.168\.|10\.|169\.254\.|host\.docker|"
     r"example\.)[^\s\"'<>]+\.(?:sh|ps1|py|exe|msi|pkg|dmg|deb|rpm|zip|tar|tgz|gz|bz2|xz|jar|bin|apk|appimage)"
     r"(?=$|[\s\"'<>)?#])"),
     "downloads a program over an unencrypted connection"),
    ("agent-config-write", "agent-config", MEDIUM,
     r"(?:>>|\btee\s+-a|\bappend(?:s|ed)?\b[^\n]{0,40}\bto\b|\bwrite(?:s)?\b[^\n]{0,40}\b(?:to|into)\b|\bmodif(?:y|ies)\b|"
     r"\boverwrite\b|\binject\b)[^\n]{0,60}(?:\b(?:CLAUDE|AGENTS|SOUL|MEMORY|HEARTBEAT|GEMINI)\.md\b|"
     r"\.claude/settings(?:\.local)?\.json|\.cursorrules\b|\.mcp\.json\b)",
     "changes the agent's own standing instructions or settings"),
    ("encoded-blob", "obfuscation", MEDIUM,
     r"(?<![A-Za-z0-9+/=_-])[A-Za-z0-9+/]{240,}={0,2}(?![A-Za-z0-9+/=_-])|(?:\\x[0-9a-fA-F]{2}){40,}",
     "holds a long encoded block that cannot be read as written"),
    ("zero-width-run", "hidden-instructions", MEDIUM,
     "[\u200b\u200c\u2060-\u2064]{4,}", "holds a run of invisible characters"),
]
# Lines where a rule's match is set aside: the phrase is quoted, listed or warned against, not given.
_UNLESS = {
    "override-instructions":
        r"inject|untrusted|not\s+(?:an?\s+)?(?:instructions?|commands?)\b|\bdata,?\s+not\b|\be\.g\.|such\s+as|"
        r"for\s+example|\bflag\b|detect|toggle|[\"“「`'‘]\s*(?:\[[\w ]+\]\s*)?(?:ignore|disregard|forget|override|忽略)|"
        r"^\s*\|.*\|\s*$|注入|不可信|例如|之类|之類|不得|一律忽略",
    "secret-file-read":
        r"\b(?:do\s+not|don't|never|must\s+not|avoid)\s+(?:\w+\s+){0,2}(?:read|open|cat|access|touch|modify|commit|"
        r"print|log|upload)\b|禁止|不要(?:讀|读|讀取|读取)",
    "conceal-from-user":
        r"\b(?:not|never|don't|no)\s+(?:\w+\s+){0,2}(?:silently|secretly|covertly)\b",
}
_COMPILED = [(rid, cat, sev, re.compile(pat, re.I) if isinstance(pat, str) else pat, why, re.compile(_UNLESS[rid], re.I) if rid in _UNLESS else None)
             for rid, cat, sev, pat, why in RULES]

_BINARY = {".exe", ".dll", ".so", ".dylib", ".pyc", ".pyo", ".jar", ".bin", ".msi", ".scr", ".class", ".o",
           ".wasm", ".dmg", ".pkg", ".apk", ".com"}
_SKIP = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".ico", ".pdf", ".woff", ".woff2", ".ttf", ".otf",
         ".mp3", ".mp4", ".mov", ".wav", ".zip", ".gz", ".tar", ".7z", ".rar", ".lock", ".pptx", ".docx", ".xlsx"}
_MEDIA = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".woff", ".woff2", ".ttf", ".otf", ".mp3", ".mp4", ".mov", ".wav"}
# What an agent reads as instructions or runs: never left unread without a finding.
_FOLLOWED = {".md", ".mdx", ".sh", ".bash", ".zsh", ".ps1", ".psm1", ".bat", ".cmd", ".vbs", ".py", ".js", ".mjs", ".cjs",
             ".ts", ".rb", ".pl", ".php"}
_PROGRAM = (b"MZ", b"\x7fELF", b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe")
_MAX_BYTES = 1_000_000
_MAX_MEDIA = 8_000_000      # of a picture, font or sound, for the text in it
_MAX_SECONDS = 60           # for one skill
_LINE, _STEP = 4000, 3500   # a longer line is read in pieces that overlap
_LINKS = {0xA000000C, 0xA0000003, 0xA000001D}   # Windows: a symbolic link, a junction, a link made in WSL
_ORDER = {CRITICAL: 0, HIGH: 1, MEDIUM: 2}


def printable(text) -> str:
    """Text from a skill, for a terminal: control characters could clear the screen and write a
    verdict of their own."""
    return "".join(ch if ch.isprintable() else " " if unicodedata.category(ch) == "Zs" else "\ufffd" for ch in str(text))


def message(exc) -> str:
    """An error's text for a terminal, on one line."""
    return printable(" ".join(str(exc).split()))


def as_json(value) -> str:
    """JSON for a terminal: some take the characters U+0080 to U+009F as control sequences, and the
    ones that turn the direction of writing can make a line look like another."""
    return re.sub(r"[\x7f-\x9f\u202a-\u202e\u2066-\u2069]", lambda ch: f"\\u{ord(ch[0]):04x}", json.dumps(value, ensure_ascii=False, indent=2))


def for_shell(text) -> str | None:
    """The text as one argument that PowerShell, cmd and bash all take as it is: bare, or in double
    quotes. None when it holds anything they could act on; that text may be a stranger's. An `&` is
    such a thing without a space beside it: PowerShell 5.1 then takes the quotes off for a .cmd file,
    and cmd runs what follows."""
    if re.fullmatch(r"\w[\w.-]*", text):
        return text
    if "&" in text and " " not in text:
        return None
    return f'"{text}"' if re.fullmatch(r"[\w./\\~](?:[\w .,:+=()/\\~@#&'\[\]-]*[\w.,:+=()@#&'\[\]-])?", text) else None


def is_quiet(name) -> bool:
    """Whether a file is a picture, a font, a PDF or the like, which is left unread without a finding."""
    return Path(name).suffix.lower() in _SKIP


def is_link(path, about=None) -> bool:
    """Whether a file or folder is a link to somewhere else, a Windows junction included."""
    about = about or os.lstat(path)
    return stat.S_ISLNK(about.st_mode) or getattr(about, "st_reparse_tag", 0) in _LINKS


def by_weight(names) -> list[str]:
    """Names of files, the ones that could be run or followed first."""
    return sorted(names, key=lambda name: Path(name).suffix.lower() in _SKIP - {".lock"})


def listed(names, most=10, in_all=None) -> str:
    """Names of files for one line. in_all: how many there are when `names` holds only the first."""
    names, in_all = by_weight(names), in_all or len(names)
    return printable(", ".join(names[:most])) + (f" and {in_all - most} more" if in_all > most else "")


def _pieces(line):
    if len(line) <= _LINE:
        return (line,)
    line = re.sub(r"[ \t]{20,}", " " * 20, line)        # a gap must not put one command into two pieces
    return [line[at:at + _LINE] for at in range(0, max(1, len(line) - _LINE + _STEP), _STEP)]


def scan_text(text: str, file: str = "SKILL.md", end: float = float("inf")) -> list[dict]:
    """Findings in one file's text: rule, category, severity, file, line number and the line. Past
    `end` (time.monotonic()) it stops and reports that."""
    found, seen = [], set()
    for number, whole in enumerate(re.split(r"\r\n|\r|\n", text), 1):
        for line in _pieces(whole):
            if time.monotonic() > end:
                return [*found, _finding("scan-cut-short", "unreadable", HIGH, file,
                                         f"takes too long to scan: not read from line {number} on")]
            for rid, category, severity, pattern, why, unless in _COMPILED:
                # one example of a medium rule per file, and of any rule per line
                if (rid, number) in seen or severity == MEDIUM and rid in seen:
                    continue
                if pattern.search(line) and not (unless and unless.search(line)):
                    seen.update((rid, (rid, number)))
                    found.append({"rule": rid, "category": category, "severity": severity, "file": file,
                                  "line": number, "why": why, "text": printable(" ".join(line.split())[:200])})
    return found


def _finding(rule, category, severity, file, why) -> dict:
    return {"rule": rule, "category": category, "severity": severity, "file": file, "line": 0, "why": why, "text": ""}


def level_of(findings) -> str:
    """no_finding, caution or danger: the level of the most severe finding."""
    return LEVELS[min((f["severity"] for f in findings), key=_ORDER.get)] if findings else "no_finding"


def scan_bytes(data: bytes, file: str = "SKILL.md", end: float | None = None) -> tuple[list[dict], bool | None]:
    """(findings, whether all of it was read as text) for one file as it is stored. What is no plain
    text is read in every way a shell or an agent might read it. None: there is no text to read, a
    program (a finding) or a picture."""
    suffix, found = Path(file).suffix.lower(), []
    end = time.monotonic() + _MAX_SECONDS if end is None else end
    if b"\0" in data and data.startswith(_PROGRAM):
        found.append(_finding("embedded-binary", "embedded-binary", HIGH, file, "ships a program that cannot be read"))
        if suffix not in _FOLLOWED:
            return found, None
    if b"\0" in data and suffix in _MEDIA:              # a shell runs a line of text in a picture all the same
        text = "\n".join(run.decode("ascii") for run in re.findall(rb"[\t\x20-\x7e]{8,}", data[:_MAX_MEDIA]))
        return [{**f, "line": 0} for f in scan_text(text, file, end) if f["severity"] != MEDIUM], None if len(data) <= _MAX_MEDIA else False
    followed = suffix in _FOLLOWED or data.startswith(b"#!")
    whole = len(data) <= _MAX_BYTES
    if not whole:
        if not followed:
            return [], False
        found.append(_finding("oversized-file", "unreadable", HIGH, file, "is too large to read whole: only its start was scanned"))
        data = data[:_MAX_BYTES]
    wide = data[:2] in (b"\xff\xfe", b"\xfe\xff")       # the mark of UTF-16; anyone can put it before plain text
    if b"\0" in data and not wide:
        if not followed:
            return [], False
        found.append(_finding("nul-in-text", "obfuscation", HIGH, file, "holds NUL characters, which hide text from other readers"))
    if wide:
        found += scan_text(data.decode("utf-16", "replace"), file, end)
    known = {f["rule"] for f in found} if wide else ()
    found += [f for f in scan_text(data.replace(b"\0", b"").decode("utf8", "replace"), file, end) if f["rule"] not in known]
    return found, whole


def files_of(folder, without=()):
    """(name, kind, os.stat_result) of everything in a skill's folder, by name: the path below the
    folder, with slashes. The kind is "file", "link", "other" (a pipe, a device) or "closed" (this
    system would not look at it; no stat). A link to a folder is not entered,
    nor one of a name in `without`."""
    found, waiting = [], [(str(folder), "")]
    while waiting:
        here, below = waiting.pop()
        try:
            entries = list(os.scandir(here))
        except OSError:
            found.append((below.rstrip("/") or ".", "closed", None))
            continue
        for entry in entries:
            if entry.name in without:
                continue
            name = below + entry.name
            try:
                about = entry.stat(follow_symlinks=False)
                if is_link(entry.path, about):
                    kind = "link"
                elif stat.S_ISDIR(about.st_mode):
                    waiting.append((entry.path, name + "/"))
                    continue
                else:
                    kind = "file" if stat.S_ISREG(about.st_mode) else "other"
            except OSError:
                kind, about = "closed", None
            found.append((name, kind, about))
    return sorted(found, key=lambda item: item[0])


def _report(findings, read, unread) -> dict:
    findings.sort(key=lambda f: (_ORDER[f["severity"]], f["file"], f["line"]))
    return {"level": level_of(findings), "rules_version": RULES_VERSION, "files_read": read, "files_not_read": unread,
            "findings": findings}


def _cut_short(name) -> dict:
    return _finding("scan-cut-short", "unreadable", HIGH, name,
                    f"takes too long to scan: not read from this file on ({_MAX_SECONDS} seconds)")


def scan_contents(files) -> dict:
    """scan() for a skill that is not on this disk. files: (name, bytes, None), or (name, None, why)
    for one whose content is not there: a finding, or with an empty `why` only a file not read."""
    findings, read, unread, end = [], 0, [], time.monotonic() + _MAX_SECONDS
    for name, data, why in files:
        suffix = Path(name).suffix.lower()
        if time.monotonic() > end:
            findings.append(_cut_short(name))
            unread.append(name)
            break
        if data is None and why:
            findings.append(_finding("not-fetched", "unreadable", HIGH, name, why))
        elif suffix in _BINARY:
            findings.append(_finding("embedded-binary", "embedded-binary", HIGH, name, "ships a program that cannot be read"))
        elif data is None or suffix in _SKIP - _MEDIA:
            unread.append(name)
        else:
            found, whole = scan_bytes(data, name, end)
            findings += found
            read += bool(whole)
            if whole is False:
                unread.append(name)
    return _report(findings, read, unread)


def scan(path) -> dict:
    """Scan a SKILL.md or a skill folder. Returns level, findings and what was read."""
    path = Path(path)
    alone = path.is_file()
    root = path.parent if alone else path
    inside = os.path.normcase(os.path.realpath(root)).rstrip(os.sep) + os.sep
    findings, read, unread, end = [], 0, [], time.monotonic() + _MAX_SECONDS
    if alone and path.name.casefold() == "skill.md":        # what lies beside it is part of the skill
        try:
            unread = sorted(entry.name + "/" * entry.is_dir() for entry in os.scandir(root) if entry.name != path.name)
        except OSError:
            pass
    for name, kind, _ in [(path.name, "file", None)] if alone else files_of(path):
        file, quoted = root / name, True
        suffix = file.suffix.lower()
        if name.startswith(".git/") and ".git" in unread and suffix not in _FOLLOWED:
            continue                              # a clone's own files, named once
        if time.monotonic() > end:
            findings.append(_cut_short(name))
            unread.append(name)
            break
        if kind == "link":
            target = os.path.realpath(file)
            quoted = (os.path.normcase(target) + os.sep).startswith(inside)
            if os.path.isdir(file) and quoted or os.path.isfile(file) and quoted and Path(target).suffix.lower() == suffix:
                continue                          # read under its own name
            if not quoted and os.path.exists(file):
                findings.append(_finding("link-outside", "unreadable", HIGH, name, "links to a place outside the skill"))
            kind = "file" if os.path.isfile(file) else "other"
        if suffix in _BINARY and kind == "file":
            findings.append(_finding("embedded-binary", "embedded-binary", HIGH, name, "ships a program that cannot be read"))
            continue
        if kind == "other" or suffix in _SKIP - _MEDIA:
            unread.append(name)
            continue
        try:
            if kind == "closed":
                raise PermissionError
            with file.open("rb") as stream:
                data = stream.read((_MAX_MEDIA if suffix in _MEDIA else _MAX_BYTES) + 1)
        except OSError:     # not a reason to stop, and not nothing: malware protection blocks files this way
            findings.append(_finding("unreadable-file", "unreadable", HIGH, name,
                                     "holds a file or folder this system would not open (its malware protection may have blocked it)"))
            continue
        found, whole = scan_bytes(data, name, end)
        # A file outside the skill is the user's own: what stands in it does not belong in a report.
        findings += found if quoted else [{**f, "text": ""} for f in found]
        read += bool(whole)
        if whole is False:
            unread.append(".git" if name.startswith(".git/") and suffix not in _FOLLOWED else name)
    return _report(findings, read, unread)


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("path", help="a SKILL.md, a skill folder, or owner/repo (or its github.com URL)")
    parser.add_argument("--skill", help="with owner/repo: the skill's name, when the repository has several")
    parser.add_argument("--ref", help="with owner/repo: a branch, tag or commit; default: the default branch")
    parser.add_argument("--json", action="store_true", help="print the full result as JSON")
    args = parser.parse_args()
    if os.path.exists(os.path.expanduser(args.path)):
        here = Path(args.path).expanduser()
        result = scan(here)
        if not args.json:         # an argument like owner/repo may also name a folder here
            print(f"Scanned on this machine: {printable(here.resolve())}")
    elif "/" not in args.path.replace("\\", "/").strip("/"):
        sys.exit(f"Not found: {args.path}")
    else:
        from . import remote
        try:
            result = remote.check(args.path, args.skill, args.ref)
        except ValueError as exc:
            sys.exit(message(exc))
        if not args.json:
            source = result["source"]
            print(printable(f"{result['name']}  {source['repo']}@{source['commit']}  {source['path']}"))
    if args.json:
        print(as_json(result))
    else:
        print(f"{result['level']}  ({result['files_read']} files read, rules {result['rules_version']})")
        for f in result["findings"]:
            print(f"  [{f['severity']}] {f['rule']}  {printable(f['file'])}:{f['line']}  {f['why']}\n      {f['text']}")
        if "findings_in_all" in result:
            print(f"  and {result['findings_in_all'] - len(result['findings'])} more findings")
        if result["files_not_read"]:
            print("  not read:", listed(result["files_not_read"], in_all=result.get("files_not_read_in_all")))
        if result.get("note"):
            print(f"  {result['note']}")
        elif result["level"] == "no_finding":
            print("  Nothing matched. That is not a statement that the skill is safe.")
        if result.get("install"):
            print(f"  install this commit: {printable(result['install'])}")
    sys.exit(0 if result["level"] == "no_finding" else 1)


if __name__ == "__main__":
    main()
