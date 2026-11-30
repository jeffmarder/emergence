"""Boot an installed VM on the serial console: answer the LUKS prompt, wait for a login prompt.

    python3 vm/boot_check.py --answers ANSWERS.toml --timeout 900 --log boot.log -- qemu-system-x86_64 ...

Exit status 0 when a login prompt appears. Standard library only.
"""

from __future__ import annotations

import argparse
import os
import select
import subprocess
import sys
import time
import tomllib

PASSPHRASE_PROMPT = b"passphrase for"  # systemd-cryptsetup: "Please enter passphrase for disk ..."
LOGIN_PROMPT = b"login:"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--answers", required=True)
    ap.add_argument("--timeout", type=int, default=900)
    ap.add_argument("--log", required=True)
    ap.add_argument("qemu", nargs=argparse.REMAINDER)
    args = ap.parse_args()
    cmd = args.qemu[1:] if args.qemu[:1] == ["--"] else args.qemu

    with open(args.answers, "rb") as f:
        passphrase = tomllib.load(f).get("secrets", {}).get("luks_passphrase")

    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    assert proc.stdin and proc.stdout
    deadline = time.monotonic() + args.timeout
    seen = b""
    answered = False
    ok = False
    with open(args.log, "wb") as log:
        try:
            while time.monotonic() < deadline and proc.poll() is None:
                ready, _, _ = select.select([proc.stdout], [], [], 1.0)
                if not ready:
                    continue
                chunk = os.read(proc.stdout.fileno(), 4096)
                if not chunk:
                    break
                log.write(chunk)
                log.flush()
                seen = (seen + chunk)[-4096:]
                if not answered and PASSPHRASE_PROMPT in seen:
                    if not passphrase:
                        print("LUKS prompt seen but the answers file has no passphrase", file=sys.stderr)
                        break
                    time.sleep(1)
                    proc.stdin.write(passphrase.encode() + b"\n")
                    proc.stdin.flush()
                    answered = True
                    seen = b""
                if LOGIN_PROMPT in seen:
                    ok = True
                    break
        finally:
            proc.kill()
            proc.wait()
    print("boot check:", "login prompt reached" if ok else f"FAILED (see {args.log})")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
