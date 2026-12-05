#!/bin/bash
# Run one Codex review round on a COPY of the project (Codex may write in the copy only).
# usage: review/run_codex.sh <round-number>      (reads REVIEW_PROMPT.md from the project root)
# Needs: Codex CLI from the VS Code OpenAI extension. Model is passed per call (never edits ~/.codex/config.toml):
#   default  -m gpt-5.6-luna -c model_reasoning_effort=low ; if rejected, falls back to gpt-6.2-sol (low).
set -u
SRC="$(cd "$(dirname "$0")/.." && pwd)"
N="${1:?round number}"
WORK="${ALM_REVIEW_DIR:-/tmp/alm-review}/round-$N-$(date +%Y%m%d-%H%M%S)"      # neutral path on purpose: the working directory is visible to the reviewer, keep user names out of it      # a fresh directory every time: this script never deletes anything
CODEX="$(ls -d "$HOME"/.vscode/extensions/openai.chatgpt-*/bin/macos-aarch64/codex 2>/dev/null | sort -V | tail -1)"
[ -x "$CODEX" ] || { echo "Codex binary not found"; exit 3; }
[ -f "$SRC/REVIEW_PROMPT.md" ] || { echo "write $SRC/REVIEW_PROMPT.md first"; exit 3; }
sum_tree() { (cd "$1" && find . -type f -not -path './db/*' -not -path './log/*' -not -path './.snapshots/*' -not -path '*/__pycache__/*' -not -path './review/*' -not -name 'REVIEW_REPORT_*' -not -name 'last_message.txt' -print0 | sort -z | xargs -0 shasum | shasum | cut -c1-16); }
mkdir -p "$WORK" || exit 3
# What is sent to the reviewer (OpenAI): ONLY the new code, tests, docs and design notes. NEVER real configs (bot tokens, chat ids),
# lab/server details, snapshots, legacy engine files or databases/logs. Sanitised samples of the legacy configs are generated below.
COPYFILE_DISABLE=1 rsync -a \
  --exclude '/config/' --exclude '/demo/' --exclude '/web/' --exclude '/web-mockup/' --exclude '/packaging/' --exclude '/dist/' \
  --exclude '/db/' --exclude '/log/' --exclude '/.snapshots/' --exclude '__pycache__/' --exclude '/.git/' \
  --exclude '/run.py' --exclude '/web.py' --exclude '/store.py' --exclude '/rulefmt.py' --exclude '/projects.py' \
  --exclude '/deploy.sh' --exclude '/release.sh' --exclude '/build-deb.sh' --exclude '/git.sh' \
  --exclude '/bench/lab.sh' --exclude '/bench/results-lab/' --exclude '/memory/PLAN.md' --exclude '/memory/MEMORY.md' \
  --exclude '/review/OPUS_REPORT_*.md' --exclude '/review/run_codex.sh' --exclude '.DS_Store' --exclude '._*' "$SRC/" "$WORK/"
# (patterns are anchored at the project root: an unanchored 'web/' or 'projects.py' also matched alm/web/ and alm/projects.py in round 1)
for must in alm/service.py alm/projects.py alm/web/app.py alm/engine.py tests/test_engine.py; do
  [ -f "$WORK/$must" ] || { echo "ABORT: $must is missing from the review copy"; exit 5; }
done
python3 - "$SRC" "$WORK" <<'PY'
import os, re, shutil, sys
src, work = sys.argv[1], sys.argv[2]
TOKEN = re.compile(r"\b\d{8,12}:[A-Za-z0-9_-]{25,}\b")
CHAT = re.compile(r"-100\d{8,}")
def clean(text):
    text = TOKEN.sub("0000000000:SANITIZED-TOKEN-0000000000000000", text)
    text = CHAT.sub("-1000000000000", text)
    text = re.sub(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", "192.0.2.1", text)       # internal addresses -> documentation address
    text = re.sub(r"(?im)^(\s*(?:password|passwd|secret|api_key|token|bot_token)\s*:\s*).+$", r"\1SANITIZED", text)
    return text
# sanitised samples of the legacy configs, only for reviewing `alm config migrate`
for name in ("vng", "demo"):
    d = os.path.join(src, "config", name)
    if not os.path.isdir(d):
        continue
    out = os.path.join(work, "legacy-sample", name)
    for root, _, files in os.walk(d):
        if ".backup" in root or ".trash" in root:
            continue
        for f in files:
            if not f.endswith((".yml", ".yaml")):
                continue
            rel = os.path.relpath(os.path.join(root, f), d)
            dst = os.path.join(out, rel)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            with open(os.path.join(root, f), encoding="utf-8", errors="replace") as fh:
                open(dst, "w", encoding="utf-8").write(clean(fh.read()))
# the user's handle / bot name appear only as example data: replace them everywhere, consistently (tests keep passing); internal IPs in design notes
for root, _, files in os.walk(work):
    for f in files:
        if not f.endswith((".py", ".md", ".yml", ".yaml", ".sh", ".js", ".html", ".txt", ".css", ".json")):
            continue
        path = os.path.join(root, f)
        try:
            t = open(path, encoding="utf-8").read()
        except (UnicodeDecodeError, OSError):
            continue
        n = t.replace("hoanghd3", "opsuser").replace("hoanghd", "opsuser").replace("@vng_alert_bot", "@example_bot")
        if os.path.relpath(path, work).startswith("memory" + os.sep):
            n = re.sub(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", "192.0.2.1", n)
        if n != t:
            open(path, "w", encoding="utf-8").write(n)
# memory notes without lab/server details
DROP = re.compile(r"10\.10\.99|id_rsa|root@|125\.253\.|ssh -p|/opt/alm-test|OPENSTACK-NODE|1324|hoanghd|@vng", re.I)
os.makedirs(os.path.join(work, "memory"), exist_ok=True)
for f in ("MEMORY.md", "PLAN.md"):
    p = os.path.join(src, "memory", f)
    if os.path.exists(p):
        lines = [clean(l) for l in open(p, encoding="utf-8").read().split("\n") if not DROP.search(l)]
        open(os.path.join(work, "memory", f), "w", encoding="utf-8").write("\n".join(lines))
PY
# last line of defence: refuse to send if anything secret-looking is left (tests/ use obviously fake tokens)
if grep -rIE '7007279890|BEGIN [A-Z ]*PRIVATE KEY|id_rsa|10\.10\.99\.|125\.253\.|hoanghd|cls\.eng\.rnd' "$WORK" >/dev/null 2>&1; then
  echo "ABORT: secret/internal/personal-looking content found in the review copy:"; grep -rInE '7007279890|BEGIN [A-Z ]*PRIVATE KEY|id_rsa|10\.10\.99\.|125\.253\.|hoanghd|cls\.eng\.rnd' "$WORK" | cut -c1-160 | head; exit 4
fi
if grep -rIE '\b[0-9]{8,12}:[A-Za-z0-9_-]{30,}\b' "$WORK" --exclude-dir=tests --exclude-dir=legacy-sample | grep -v -E 'SANITIZED|FAKE|AAFAKE|123456789:' >/dev/null 2>&1; then
  echo "ABORT: a token-like string is left in the review copy:"; grep -rInE '\b[0-9]{8,12}:[A-Za-z0-9_-]{30,}\b' "$WORK" --exclude-dir=tests --exclude-dir=legacy-sample | grep -v -E 'SANITIZED|FAKE|AAFAKE|123456789:' | cut -c1-120 | head -5; exit 4
fi
BEFORE="$(sum_tree "$WORK")"
PROMPT="Read AGENTS.md and then do exactly what REVIEW_PROMPT.md asks. Write REVIEW_REPORT_$N.md and append your entry to review/REVIEW_MEMORY.md. Do not modify anything else."
run() { "$CODEX" exec -C "$WORK" -s workspace-write -c sandbox_workspace_write.network_access=true --skip-git-repo-check -m "$1" -c model_reasoning_effort=low -o "$WORK/last_message.txt" "$PROMPT" > "$WORK/codex.log" 2>&1; }
run gpt-5.6-luna; RC=$?
if [ $RC -ne 0 ] && grep -qi "not supported\|unknown model\|model_not_found" "$WORK/codex.log"; then echo "gpt-5.6-luna rejected; falling back to gpt-6.2-sol"; run gpt-6.2-sol; RC=$?; fi
AFTER="$(sum_tree "$WORK")"
echo "codex exit=$RC  tree-checksum before=$BEFORE after=$AFTER"
if [ "$BEFORE" != "$AFTER" ]; then echo "WARNING: Codex changed files other than its report/memory:"; (cd "$WORK" && diff -rq "$SRC" . 2>/dev/null | grep -v -E "db|log|\.snapshots|__pycache__|REVIEW_REPORT|review/|last_message|codex.log|wheels-amd64|dist|shots|DS_Store" | head -20); fi
[ -f "$WORK/REVIEW_REPORT_$N.md" ] && cp "$WORK/REVIEW_REPORT_$N.md" "$SRC/review/REVIEW_REPORT_$N.md" && echo "report: $SRC/review/REVIEW_REPORT_$N.md"
[ -f "$WORK/review/REVIEW_MEMORY.md" ] && cp "$WORK/review/REVIEW_MEMORY.md" "$SRC/review/REVIEW_MEMORY.md"
exit $RC
