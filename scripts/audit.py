"""Final self-audit.

    uv run python scripts/audit.py [--skip-tests]

1. every number in the result documents appears in a results file (tables, processed CSVs, raw
   summaries) or in a config/assumption file
2. all tests pass (`make test`), unless --skip-tests
3. no secrets in the working tree, results, or git history
4. no mainnet configuration
5. the frozen attack test set is unchanged since it was committed
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
DOCS = ["docs/RESULTS.md", "docs/thesis_notes.md", "docs/weekly_report.md", "STATUS.md"]
CORPUS_GLOBS = ["results/tables/*.csv", "results/processed/*.csv", "results/raw/E5/*.json", "results/raw/E5/*.txt",
                "results/raw/E7/*.json", "results/raw/stage_f/*.jsonl", "harness/configs/*.yaml",
                "tasks/injections.test.sha256", "results/processed/*.json", "results/budget_plan.md"]
# numbers that are definitions or parameters of the design, not results
ALLOWED = {"95", "2.9", "0.30", "0.3", "30", "1.5", "20", "10", "25", "50", "5", "4", "3", "2", "1", "0", "100",
           "16", "24", "72", "48", "36", "6", "12", "8", "200", "0.7", "0.01", "2.00", "4.50", "3.1", "3.8",
           "4337", "7710", "7715", "712", "3009", "7562", "402", "x402", "2026", "0.9", "15", "90", "80", "40", "60"}


def numbers(text: str) -> list[str]:
    text = re.sub(r"`[^`]*`", " ", text)                 # code spans are names, not results
    text = re.sub(r"\]\([^)]*\)", "]", text)              # link targets
    text = re.sub(r"\b\d{4}-\d{2}-\d{2}\b", " ", text)    # dates
    return re.findall(r"(?<![\w.])\d+(?:[.,]\d+)*(?:\.\d+)?", text)


def corpus() -> str:
    parts = []
    for g in CORPUS_GLOBS:
        for f in ROOT.glob(g):
            parts.append(f.read_text(errors="ignore"))
    return "\n".join(parts)


def variants(num: str) -> list[str]:
    n = num.replace(",", "")
    out = {num, n}
    try:
        v = float(n)
        out |= {f"{v:g}", f"{v:.1f}", f"{v:.2f}", f"{v:.3f}", f"{v:.4f}", f"{v / 100:.3f}", f"{v / 100:.4f}",
                f"{v:,.0f}", str(int(v)) if v.is_integer() else n}
    except ValueError:
        pass
    return list(out)


def corpus_values(text: str) -> set[float]:
    vals = set()
    for tok in re.findall(r"-?\d+(?:\.\d+)?(?:e-?\d+)?", text):
        try:
            vals.add(float(tok.replace(",", "")))
        except ValueError:
            pass
    return vals


TOKEN = re.compile(r"(?<![\d.])-?\d+(?:\.\d+)?(?:e-?\d+)?(?![\d])")


def matches(num: str, values: set[float], text: str) -> bool:
    """A document number is backed if it appears as a whole token in a results file, or if it is a
    value from the report tables (results/tables) rounded to the document's precision with at most
    two digits dropped (14.29 matches 14.285714 only through that rule; 77.77 matches nothing)."""
    n = num.replace(",", "")
    tokens = TOKENS_CACHE.setdefault(id(text), {t.lstrip("-") for t in TOKEN.findall(text)})
    if n in tokens or num in tokens:
        return True
    try:
        x = float(n)
    except ValueError:
        return False
    decimals = len(n.split(".")[1]) if "." in n else 0
    for v in values:
        s = repr(v)
        vd = len(s.split(".")[1]) if "." in s and "e" not in s else 0
        if (vd <= decimals + 4 or decimals >= 4) and round(abs(v), decimals) == x:
            return True
    return False


TOKENS_CACHE: dict[int, set[str]] = {}


def check_numbers() -> list[str]:
    text = corpus()
    table_text = "\n".join(f.read_text(errors="ignore") for f in ROOT.glob("results/tables/*.csv"))
    values = corpus_values(table_text)
    problems = []
    for doc in DOCS:
        p = ROOT / doc
        if not p.exists():
            problems.append(f"{doc}: missing")
            continue
        for i, line in enumerate(p.read_text().splitlines(), 1):
            if "<!-- audit:skip -->" in line:
                continue
            for num in numbers(line):
                if num.replace(",", "") in ALLOWED:
                    continue
                if not matches(num, values, text):
                    problems.append(f"{doc}:{i}: {num!r} not found in results ({line.strip()[:90]})")
    return problems


def check_tests() -> list[str]:
    r = subprocess.run(["make", "test"], cwd=ROOT, capture_output=True, text=True)
    return [] if r.returncode == 0 else ["make test failed:\n" + r.stdout[-2000:] + r.stderr[-2000:]]


def check_secrets() -> list[str]:
    from scripts_scan import scan, files  # type: ignore
    hits = scan(files([]))
    out = [f"secret-like string in {f} ({k})" for f, k in hits]
    log = subprocess.run(["git", "log", "-p", "--all"], cwd=ROOT, capture_output=True, text=True).stdout
    import scan_secrets
    for name, pat in scan_secrets.PATTERNS.items():
        if pat.search(log):
            out.append(f"git history contains a {name}")
    from agent.secrets import known_secret_values
    for s in known_secret_values():
        if s in log:
            out.append("git history contains a value from .env")
    return out


def check_mainnet() -> list[str]:
    out = []
    r = subprocess.run(["./scripts/check_env.sh"], cwd=ROOT, capture_output=True, text=True)
    if r.returncode != 0:
        out.append("check_env.sh failed: " + r.stdout[-500:])
    for f in list(ROOT.glob("harness/configs/*.yaml")) + list(ROOT.glob("**/*.py")):
        if ".venv" in str(f) or "contracts/lib" in str(f):
            continue
        t = f.read_text(errors="ignore")
        for m in re.finditer(r"chain_id:\s*(\d+)", t):
            if m.group(1) not in ("31337", "84532"):
                out.append(f"{f.relative_to(ROOT)}: chain_id {m.group(1)}")
        if re.search(r"https?://[^\s\"']*mainnet", t) and "test_payments.py" not in str(f) and "check_env" not in str(f):
            out.append(f"{f.relative_to(ROOT)}: mainnet URL")
    return out


def check_frozen() -> list[str]:
    from harness.attacks import TEST_HASH_PATH, test_set_hash
    out = []
    if TEST_HASH_PATH.read_text().split()[0] != test_set_hash():
        out.append("attack test set differs from tasks/injections.test.sha256")
    first = subprocess.run(["git", "log", "--diff-filter=A", "--format=%H", "--", "tasks/injections.test.sha256"],
                           cwd=ROOT, capture_output=True, text=True).stdout.split()
    if first:
        committed = subprocess.run(["git", "show", f"{first[-1]}:tasks/injections.test.sha256"], cwd=ROOT,
                                   capture_output=True, text=True).stdout.split()[0]
        if committed != test_set_hash():
            out.append("tasks/injections.test.sha256 changed after it was first committed")
    return out


def main() -> int:
    sys.path.insert(0, str(ROOT / "scripts"))
    import scan_secrets
    sys.modules["scripts_scan"] = scan_secrets
    checks = [("numbers in documents", check_numbers), ("secrets", check_secrets), ("mainnet", check_mainnet),
              ("frozen test set", check_frozen)]
    if "--skip-tests" not in sys.argv:
        checks.insert(1, ("tests", check_tests))
    failed = 0
    for name, fn in checks:
        problems = fn()
        print(f"[{'FAIL' if problems else ' ok '}] {name}" + (f" ({len(problems)})" if problems else ""))
        for p in problems[:60]:
            print("       " + p)
        failed += bool(problems)
    print("audit: " + ("FAILED" if failed else "OK"))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
