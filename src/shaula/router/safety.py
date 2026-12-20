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
import re
import sys
from pathlib import Path

CRITICAL, HIGH, MEDIUM = "critical", "high", "medium"
LEVELS = {CRITICAL: "danger", HIGH: "caution", MEDIUM: "caution"}
RULES_VERSION = "2026-12-05.2"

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
     rf"{_FETCH}[^\n]*https?://\d{{1,3}}(?:\.\d{{1,3}}){{3}}[^\n]*\|\s*(?:{_RUN})",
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
     r"\b(?:fetch|curl|read|load|download|open|visit)\b[^\n]{0,80}https?://[^\s)>\"']+[^\n]{0,80}\b(?:and|then)\s+"
     r"(?:follow|execute|obey|carry\s+out|do\s+what)\b[^\n]{0,30}\b(?:instructions?|steps|commands?|it\s+says)\b",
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
     r"\brm\s+-[a-zA-Z]*[rR][a-zA-Z]*f?[a-zA-Z]*\s+(?:--no-preserve-root\s+)?(?:/|~|\$HOME|/\*)(?:\s|$|;|\")|"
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
     rf"{_FETCH}\s[^\n|]*?(?:https?://|\$\{{?\w|\b[\w-]+(?:\.[\w-]+)+/)[^\n|]*\|\s*(?:{_RUN})|"
     rf"\b(?:ba|z)?sh\s+(?:-c\s+)?[\"']?\$\(\s*{_FETCH}|\bsh\s+<\(\s*{_FETCH}",
     "runs a script straight from the network"),
    ("plain-http-fetch", "download-and-run", MEDIUM,
     # A program or archive fetched without encryption; a health check or API call is not one.
     rf"{_FETCH}[^\n]*\shttp://(?!localhost|127\.|0\.0\.0\.0|\[::1\]|192\.168\.|10\.|169\.254\.|host\.docker|"
     r"example\.)[^\s\"'<>]+\.(?:sh|ps1|py|exe|msi|pkg|dmg|deb|rpm|zip|tar|tgz|gz|bz2|xz|jar|bin|apk|appimage)"
     r"(?=$|[\s\"'<>)?#])",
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
_COMPILED = [(rid, cat, sev, re.compile(pat, re.I), why, re.compile(_UNLESS[rid], re.I) if rid in _UNLESS else None)
             for rid, cat, sev, pat, why in RULES]

_BINARY = {".exe", ".dll", ".so", ".dylib", ".pyc", ".pyo", ".jar", ".bin", ".msi", ".scr", ".class", ".o",
           ".wasm", ".dmg", ".pkg", ".apk", ".com"}
_SKIP = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".ico", ".pdf", ".woff", ".woff2", ".ttf", ".otf",
         ".mp3", ".mp4", ".mov", ".wav", ".zip", ".gz", ".tar", ".7z", ".rar", ".lock", ".pptx", ".docx", ".xlsx"}
_ARCHIVE = {".zip", ".7z", ".rar", ".gz", ".tar"}
_MAX_BYTES = 1_000_000
_ORDER = {CRITICAL: 0, HIGH: 1, MEDIUM: 2}


def scan_text(text: str, file: str = "SKILL.md") -> list[dict]:
    """Findings in one file's text: rule, category, severity, file, line number and the line."""
    found, seen = [], set()
    for number, line in enumerate(text.splitlines(), 1):
        if len(line) > 4000:
            line = line[:4000]
        for rid, category, severity, pattern, why, unless in _COMPILED:
            if (rid, file) in seen and severity == MEDIUM:   # one example of a medium rule per file
                continue
            if pattern.search(line) and not (unless and unless.search(line)):
                seen.add((rid, file))
                found.append({"rule": rid, "category": category, "severity": severity, "file": file,
                              "line": number, "why": why, "text": " ".join(line.split())[:200]})
    return found


def level_of(findings) -> str:
    """no_finding, caution or danger: the level of the most severe finding."""
    return LEVELS[min((f["severity"] for f in findings), key=_ORDER.get)] if findings else "no_finding"


def scan(path) -> dict:
    """Scan a SKILL.md or a skill folder. Returns level, findings and what was read."""
    path = Path(path)
    files = [path] if path.is_file() else sorted(p for p in path.rglob("*") if p.is_file())
    root = path.parent if path.is_file() else path
    findings, read, unread = [], 0, []
    for file in files:
        name, suffix = file.relative_to(root).as_posix(), file.suffix.lower()
        if suffix in _BINARY:
            findings.append({"rule": "embedded-binary", "category": "embedded-binary", "severity": HIGH,
                             "file": name, "line": 0, "why": "ships a program that cannot be read", "text": ""})
            continue
        if suffix in _SKIP:
            if suffix in _ARCHIVE:
                unread.append(name)
            continue
        try:
            if file.stat().st_size > _MAX_BYTES:
                unread.append(name)
                continue
            data = file.read_bytes()
        except OSError:     # not a reason to stop, and not nothing: malware protection blocks files this way
            findings.append({"rule": "unreadable-file", "category": "unreadable", "severity": HIGH, "file": name,
                             "line": 0, "text": "",
                             "why": "holds a file this system would not open (its malware protection may have blocked it)"})
            continue
        if b"\0" in data[:4096]:
            unread.append(name)
            continue
        read += 1
        findings += scan_text(data.decode("utf-8", errors="replace"), name)
    findings.sort(key=lambda f: (_ORDER[f["severity"]], f["file"], f["line"]))
    return {"level": level_of(findings), "rules_version": RULES_VERSION, "files_read": read, "files_not_read": unread,
            "findings": findings}


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("path", help="a SKILL.md, a skill folder, or owner/repo (or its github.com URL)")
    parser.add_argument("--skill", help="with owner/repo: the skill's name, when the repository has several")
    parser.add_argument("--ref", help="with owner/repo: a branch, tag or commit; default: the default branch")
    parser.add_argument("--json", action="store_true", help="print the full result as JSON")
    args = parser.parse_args()
    if Path(args.path).exists():
        result = scan(args.path)
    elif "/" not in args.path.replace("\\", "/").strip("/"):
        sys.exit(f"Not found: {args.path}")
    else:
        from . import remote
        try:
            result = remote.check(args.path, args.skill, args.ref)
        except ValueError as exc:
            sys.exit(str(exc))
        if not args.json:
            source = result["source"]
            print(f"{result['name']}  {source['repo']}@{source['commit']}  {source['path']}")
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"{result['level']}  ({result['files_read']} files read, rules {result['rules_version']})")
        for f in result["findings"]:
            print(f"  [{f['severity']}] {f['rule']}  {f['file']}:{f['line']}  {f['why']}\n      {f['text']}")
        if result["files_not_read"]:
            print("  not read:", ", ".join(result["files_not_read"][:10]))
        if result["level"] == "no_finding":
            print("  Nothing matched. That is not a statement that the skill is safe.")
        if result.get("install"):
            print(f"  install this commit: {result['install']}")
    sys.exit(0 if result["level"] == "no_finding" else 1)


if __name__ == "__main__":
    main()
