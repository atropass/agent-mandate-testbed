"""No API key may appear in tracked files, results or logs."""
import subprocess
import sys
from pathlib import Path

from agent.secrets import ENV_PATH, known_secret_values

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import scan_secrets  # noqa: E402


def test_env_is_git_ignored():
    r = subprocess.run(["git", "check-ignore", "-q", ".env"], cwd=ROOT)
    assert r.returncode == 0
    tracked = subprocess.run(["git", "ls-files", ".env"], cwd=ROOT, capture_output=True, text=True).stdout
    assert tracked.strip() == ""


def test_scanner_detects_key_shapes_and_env_values(tmp_path):
    fake = tmp_path / "leak.jsonl"
    fake.write_text('{"x": "AIza' + "A" * 35 + '"}\n')
    assert scan_secrets.scan([fake]) == [(str(fake), "google_api_key")]
    for s in known_secret_values():  # the real values are only compared, never printed
        f = tmp_path / "real.txt"
        f.write_text("prefix " + s + " suffix")
        assert any(kind == "value_from_.env" for _, kind in scan_secrets.scan([f]))
        f.unlink()


def test_no_secrets_in_repo_results_or_logs():
    hits = scan_secrets.scan(scan_secrets.files([]))
    assert hits == [], f"possible secrets in: {sorted({h[0] for h in hits})}"
