#!/usr/bin/env python3
"""THE RELEASE GATE — the mechanical enforcement of the ladder discipline.

The rule it enforces (LEDGER.md, THE DESIGN RULES): nothing ships without
verification. A promise is not enforcement; this script is. EVERY release
runs it BEFORE gh release create — the claims in the release notes must
match the shipped bytes, the tests must be green, the ladder must ascend.

Usage: python3 release_gate.py <tag> <zip> <notes_file>
Exits non-zero and prints THE GATE BLOCKED when any check fails.
"""
import json, sys, zipfile, hashlib, re, subprocess
from pathlib import Path

def fail(msg):
    print("THE GATE BLOCKED:", msg)
    sys.exit(1)

def main():
    if len(sys.argv) != 4:
        fail("usage: release_gate.py <tag> <zip> <notes>")
    tag, zip_path, notes_path = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])

    # 1. THE LADDER: the manifest's version = the tag, and it ASCENDS
    manifest = json.loads(Path("custom_components/nspanel_core/manifest.json").read_text())
    version = manifest["version"]
    if tag != "v" + version:
        fail(f"the manifest version {version} does not match the tag {tag}")

    git_tags = subprocess.run(["git", "tag"], capture_output=True, text=True).stdout.split()
    older = [t for t in git_tags if t.startswith("v") and _vkey(t) < _vkey(tag)]
    if len(older) < len([t for t in git_tags if t.startswith("v")]) - 1:
        fail("the tag is not a new ascending version")

    # 2. THE TESTS: green (the caller may have run them; the gate re-runs)
    r = subprocess.run(["/tmp/opencode/ha-venv/bin/python", "-m", "pytest", "tests/", "-q"],
                       capture_output=True, text=True)
    if "failed" in (r.stdout + r.stderr):
        fail("the tests are not green:\n" + (r.stdout[-500:]))

    # 3. THE ZIP IS THE TREE: the shipped bytes = the repo's component
    z = zipfile.ZipFile(zip_path)
    local = Path("custom_components/nspanel_core")
    for f in ("app/display.py", "app/www/app.js", "app/hub.py", "manifest.json"):
        local_md5 = hashlib.md5((local / f).read_bytes()).hexdigest()
        zipped_md5 = hashlib.md5(z.read("nspanel_core/" + f)).hexdigest()
        if local_md5 != zipped_md5:
            fail(f"the zip's {f} differs from the repo's (a stale zip)")

    # 4. THE NOTES' CLAIMS EXIST IN THE SHIPPED BYTES: every "PNNN" in the
    #    notes must appear in the shipped app.js or the .py files (a claim
    #    about a change that isn't in the zip = a lying release)
    notes = notes_path.read_text()
    claims = set(re.findall(r"P\d{3}[a-z]?", notes))
    shipped = ""
    for f in z.namelist():
        if f.endswith((".py", ".js")):
            shipped += z.read(f).decode("utf-8", "ignore")
    missing = [c for c in claims if c not in shipped and c not in notes.split("##")[0]]
    if missing:
        fail(f"the notes claim {missing} but the shipped bytes never mention them")

    # 4b. RULE-R1 (PERMANENT, user-ordered): every touched user-facing path
    #     is verified BEFORE the release. The enforcement: every P-claim in
    #     the notes must have a PINNING TEST in tests/ — the claim's number
    #     appears in a test's name or body. A claim without a test = a
    #     user-facing path shipped blind (the b33 placement lie).
    tests_dir = Path("tests")
    all_tests = ""
    for tf in tests_dir.glob("test_*.py"):
        all_tests += tf.read_text() + tf.name
    untested = [c for c in sorted(claims)
                if not any(c in tf_name or c in tf_text
                           for tf_name, tf_text in
                           [(tf.name, tf.read_text()) for tf in tests_dir.glob("test_*.py")])]
    if untested:
        fail(f"RULE-R1: the claims {untested} have no pinning test in tests/ — "
             "the user-facing paths shipped blind. Write the test, then release.")

    # 5. THE BRANCH: the tag's commit is pushed (the evergreen serves main)
    head = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    tag_commit = subprocess.run(["git", "rev-list", "-1", tag], capture_output=True, text=True).stdout.strip()
    if head != tag_commit:
        fail(f"the tag {tag} does not point at HEAD ({head} vs {tag_commit}) — the evergreen would serve other bytes")

    print(f"THE GATE PASSES: {tag} — the tests green, the zip byte-matches the tree, "
          f"the notes' claims ({len(claims)}) exist in the shipped bytes, the tag is HEAD")

def _vkey(tag):
    m = re.match(r"v(\d+)\.(\d+)\.(\d+)([a-z]\d*)?", tag)
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(4) or "")

if __name__ == "__main__":
    main()
