#!/usr/bin/env python3
"""提交前的隐私扫描：仓库里将要提交的文件（按 .gitignore 排除后）不能出现禁用词清单里的词，也不能有像密钥的字符串。
禁用词清单放在仓库外（默认 ~/.agents/hub/privacy-denylist.txt，可用环境变量 AGENT_HUB_DENYLIST 改），一行一个，# 开头是注释。
用法：python3 tools/privacy_scan.py [--staged]   有命中返回 1（可挂成 git pre-commit 钩子：tools/install_hooks.sh）。
Privacy scan before commit: files to be committed must not contain any term from your private denylist (kept outside the repo)
or anything that looks like a secret. Exit code 1 on any hit."""
import os, re, subprocess, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DENY = Path(os.environ.get("AGENT_HUB_DENYLIST", "~/.agents/hub/privacy-denylist.txt")).expanduser()
SECRETS = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"), "私钥"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}"), "GitHub 令牌"),
    (re.compile(r"\bsk-(?:ant-)?[A-Za-z0-9_-]{24,}"), "API 密钥"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{30,}"), "Google API 密钥"),
    (re.compile(r"\"private_key_id\"\s*:"), "服务账号密钥"),
    (re.compile(r"(?i)\b(?:secret|token|password)\s*[=:]\s*['\"][A-Za-z0-9_\-]{16,}['\"]"), "疑似写死的密码或令牌"),
]
BINARY = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".pdf", ".mp4", ".mov", ".wav", ".mp3", ".woff", ".woff2", ".ttf", ".db", ".icns"}


def files(staged):
    args = ["git", "diff", "--cached", "--name-only", "--diff-filter=ACMR"] if staged else ["git", "ls-files", "-co", "--exclude-standard"]
    out = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, check=True).stdout
    return [ROOT / f for f in out.splitlines() if f]


def main():
    staged = "--staged" in sys.argv
    if not DENY.exists():
        print(f"找不到禁用词清单：{DENY}（设 AGENT_HUB_DENYLIST 指向它）", file=sys.stderr)
        return 2
    terms = [t.strip() for t in DENY.read_text(encoding="utf-8").splitlines() if t.strip() and not t.strip().startswith("#")]
    pats = [(t, re.compile(re.escape(t), re.I)) for t in terms]
    hits = 0
    for f in files(staged):
        if not f.is_file() or f.suffix.lower() in BINARY or f == Path(__file__).resolve():
            continue
        try:
            text = f.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for n, line in enumerate(text.splitlines(), 1):
            for t, p in pats:
                if p.search(line):
                    print(f"{f.relative_to(ROOT)}:{n}: 禁用词「{t}」"); hits += 1
            for p, what in SECRETS:
                if p.search(line):
                    print(f"{f.relative_to(ROOT)}:{n}: {what}"); hits += 1
    # 文件名本身也查
    for f in files(staged):
        for t, p in pats:
            if p.search(str(f.relative_to(ROOT))):
                print(f"{f.relative_to(ROOT)}: 文件名含禁用词「{t}」"); hits += 1
    print(f"隐私扫描：{len(terms)} 个禁用词，{hits} 处命中" + ("" if hits else "，可以提交"), file=sys.stderr)
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
