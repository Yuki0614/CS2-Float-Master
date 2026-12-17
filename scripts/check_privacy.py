"""Check the complete reachable history of outgoing commits, without printing secrets."""

import argparse
import re
import subprocess
import sys
from pathlib import PurePosixPath


PRIVATE_PATH = re.compile(
    r"(^|/)(data/private|buff_auto_buy/runtime|buffbrowser|node_modules|dist|\.ssh)(/|$)"
    r"|(^|/)(\.env(?!\.example$)(?:\..*)?|steam_gc_token\.bin|cookies?(\..+)?|login data)$"
    r"|\.(?:mafile|key|pem|pfx|db(?:-wal|-shm)?|sqlite\d*|jsonl|log|bundle|zip|7z|rar)$", re.I
)
STEAM_ID = re.compile(rb"(?<!\d)7656119\d{10}(?!\d)")
TEST_IDS = {b"765611980000000" + suffix for suffix in (b"00", b"01", b"02", b"99")}
SECRET = re.compile(
    rb"-----BEGIN [ A-Z]*PRIVATE KEY-----|(?:github_pat_|gh[pousr]_)[\w]{25,}"
    rb"|eyJ[\w-]{12,}\.[\w-]{12,}\.[\w-]{12,}"
    rb"|(?:session(?:id)?|steamLoginSecure|refresh[_-]?token|access[_-]?token|csrf_token"
    rb"|shared_secret|identity_secret|password|api[_-]?key)[\"']?(?:\s*[:=]\s*[\"']|=)[\w%+./=-]{16,}"
    rb"|steamcommunity\.com/tradeoffer/new/\?partner=\d+&token=[\w-]+", re.I
)
WEAR_VALUE = re.compile(rb"(?<![\d.])0\.\d{6,}(?=[,\s]|$)")


def issues(path, data, metadata=False):
    if PRIVATE_PATH.search(path):
        yield "private file or archive"
    if metadata:
        headers = data.split(b"\n\n", 1)[0]
        for email in re.findall(rb"^(?:author|committer|tagger) .*?<([^>]*)>", headers, re.M):
            if not email.lower().endswith(b"@users.noreply.github.com"):
                yield "non-noreply Git email"
    if b"\0" in data[:8192]:
        return
    fixture = path.startswith("tests/") or path.endswith(".test.js")
    if any(not fixture or sid not in TEST_IDS for sid in STEAM_ID.findall(data)):
        yield "possible SteamID64"
    if SECRET.search(data):
        yield "possible credential"
    if PurePosixPath(path).suffix.lower() in (".txt", ".csv", ".tsv") and len(WEAR_VALUE.findall(data)) >= 10:
        yield "possible wear list"


def git(*args, stdin=b""):
    return subprocess.check_output(["git", "--no-replace-objects", *args], input=stdin)


def scan(tips):
    # Read every tree so a rename to a private path cannot evade blob deduplication.
    objects = {}
    for tip in tips:
        objects[tip] = {"Git metadata"}
        git("rev-parse", "--verify", tip + "^{commit}")
    for commit in git("rev-list", *tips).decode().splitlines():
        objects[commit] = {"Git metadata"}
        for row in git("ls-tree", "-rz", commit).split(b"\0"):
            if not row:
                continue
            info, name = row.split(b"\t", 1)
            _, kind, oid = info.decode().split()
            if kind == "blob":
                objects.setdefault(oid, set()).add(name.decode("utf8", "replace"))

    request = ("\n".join(objects) + "\n").encode()
    contents = git("cat-file", "--batch", stdin=request)
    offset = 0
    for oid, paths in objects.items():
        end = contents.index(b"\n", offset)
        actual, kind, size = contents[offset:end].decode().split()
        if actual != oid:
            raise ValueError("Unexpected Git object")
        offset = end + 1 + int(size) + 1
        data = contents[end + 1:offset - 1]
        for path in paths:
            for reason in issues(path, data, kind in ("commit", "tag")):
                yield f"{oid[:10]} {path!r} - {reason}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pre-push", action="store_true")
    args = parser.parse_args()
    if args.pre_push:
        tips = {line.split()[1] for line in sys.stdin if line.strip()}
        tips = {tip for tip in tips if tip.strip("0")}
        if not tips:
            return 0
    else:
        tips = {git("rev-parse", "HEAD").decode().strip()}
    findings = sorted(set(scan(tips)))
    for finding in findings:
        print(finding, file=sys.stderr)
    if findings:
        print("Privacy check failed. Remove sensitive history before pushing.", file=sys.stderr)
        return 1
    print("Privacy check passed for reachable commits.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
