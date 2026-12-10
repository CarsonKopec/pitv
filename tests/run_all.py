"""Run the test suites, each in its own process and its own new folder.

    python tests/run_all.py                  every suite
    python tests/run_all.py linking crypto   only these
    python tests/run_all.py --verbose        show every check as it runs
    python tests/run_all.py --keep           keep the test folders (linking's has pictures of the simulated TV)

Needs Python 3.8+ and the cryptography package; the suites that draw on the screen also need Pillow
and are skipped without it (a hub doesn't need Pillow), and the videos suite needs ffmpeg and ffprobe
on the PATH. The suites use TCP/UDP ports 18740-18834 and 47812 on 127.0.0.1, so run one copy at a time.
"""
import os, shutil, subprocess, sys, tempfile, threading, time

HERE = os.path.dirname(os.path.abspath(__file__))
SUITES = [  # name, what it needs besides cryptography, what it covers
    ("crypto", (), "the cryptography on its own"),
    ("minimal", (), "linking with only Python and the cryptography package"),
    ("hub_service", (), "the hub as the installers run it, and a Pi linking to it"),
    ("screen", ("pillow",), "drawing pictures and text on the Pi's screen"),
    ("linking", ("pillow",), "discovery, link codes, the encrypted link, and attacks on it"),
    ("features", ("pillow",), "the dashboard's features end to end"),
    ("restart", ("pillow",), "Restart Pi"),
    ("updates", ("pillow",), "updates from GitHub Releases, for the hub and the Pis, and Roll back"),
    ("videos", ("pillow", "ffmpeg"), "videos: upload, conversion, download and playing; exporting and importing sets"),
    ("wifi", (), "a Pi's Wi-Fi from its Settings: scanning, joining, going back, forgetting"),
]
MISSING = {"pillow": "Pillow: pip install pillow", "ffmpeg": "ffmpeg and ffprobe on the PATH"}


def main(args):
    verbose = "--verbose" in args or "-v" in args
    keep = "--keep" in args
    wanted = [a for a in args if not a.startswith("-")]
    unknown = set(wanted) - {name for name, *_ in SUITES}
    if unknown:
        sys.exit(f"No such suite: {', '.join(sorted(unknown))}. Suites: {', '.join(n for n, *_ in SUITES)}")
    try:
        import cryptography  # noqa: F401
    except ImportError:
        sys.exit("The cryptography package is missing: pip install cryptography  (Debian/Ubuntu: apt install python3-cryptography)")
    have = set()
    try:
        import PIL  # noqa: F401
        have.add("pillow")
    except ImportError:
        pass
    if shutil.which("ffmpeg") and shutil.which("ffprobe"):
        have.add("ffmpeg")

    root = tempfile.mkdtemp(prefix="tvctl-tests-")
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
    results = []
    for name, needs, what in SUITES:
        if wanted and name not in wanted:
            continue
        missing = [MISSING[n] for n in needs if n not in have]
        if missing:
            print(f"SKIP  {name:12} {what} (needs {', '.join(missing)})")
            results.append((name, None))
            continue
        folder = os.path.join(root, name)
        start = time.time()
        proc = subprocess.Popen([sys.executable, "-u", os.path.join(HERE, f"test_{name}.py"), folder], env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", errors="replace")
        lines = []
        # A suite stuck on the network shouldn't hang the run: stop it after 5 minutes.
        timer = threading.Timer(300, proc.kill)
        timer.start()
        for line in proc.stdout:
            lines.append(line)
            if verbose:
                print("      " + line, end="")
        proc.wait()
        timer.cancel()
        if proc.returncode and time.time() - start >= 299:
            lines.append("FAIL stopped after 5 minutes\n")
        passes = sum(line.startswith("PASS ") for line in lines)
        ok = proc.returncode == 0 and any(line.strip() == "ALL PASSED" for line in lines)
        print(f"{'ok  ' if ok else 'FAIL'}  {name:12} {passes:3} checks, {time.time() - start:4.0f} s   {what}")
        if not ok and not verbose:
            shown = [l for l in lines if l.startswith("FAIL ")] or lines[-25:]
            for line in shown:
                print("      " + line, end="")
        results.append((name, ok))

    failed = [n for n, ok in results if ok is False]
    skipped = [n for n, ok in results if ok is None]
    print()
    if failed or keep:
        print(f"Test folders kept in {root}")
    else:
        shutil.rmtree(root, ignore_errors=True)
    print(f"{len(failed)} of {len(results) - len(skipped)} suites failed: {', '.join(failed)}" if failed
          else f"All {len(results) - len(skipped)} suites passed" + (f" ({len(skipped)} skipped)" if skipped else "") + ".")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
