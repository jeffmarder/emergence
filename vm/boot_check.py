"""Boot an installed VM on the serial console: answer the LUKS prompt, wait for a login prompt.

    python3 vm/boot_check.py --answers ANSWERS.toml --timeout 900 --log boot.log -- qemu-system-x86_64 ...

With --check NAME, it then logs in as the answers file's user and runs vm/checks/NAME as root
(through sudo). The QEMU command must share vm/checks over 9p with the tag emvm-check. The check
passes when the script prints "CHECK-RESULT: PASS".

Exit status 0 when everything passed. Standard library only.
"""

from __future__ import annotations

import argparse
import os
import select
import shlex
import subprocess
import sys
import time
import tomllib

PASSPHRASE_PROMPT = b"passphrase for"  # systemd-cryptsetup: "Please enter passphrase for disk ..."
LOGIN_PROMPT = b"login:"
PASSWORD_PROMPT = b"Password:"
SHELL_PROMPT = b"$ "
SUDO_PROMPT = b"SUDO-PASSWORD:"  # set with sudo -p
PASS, FAIL = b"CHECK-RESULT: PASS", b"CHECK-RESULT: FAIL"
CHECK_TAG = "emvm-check"  # 9p mount tag of vm/checks


class Console:
    """The VM's serial console: wait for text, type text, log everything."""

    def __init__(self, proc: subprocess.Popen, log, deadline: float):
        self.proc, self.log, self.deadline = proc, log, deadline
        self.seen = b""

    def _read(self, timeout: float) -> bool:
        """Read what is there within `timeout` seconds. False when the VM is gone."""
        if self.proc.poll() is not None:
            return False
        ready, _, _ = select.select([self.proc.stdout], [], [], timeout)
        if ready:
            chunk = os.read(self.proc.stdout.fileno(), 4096)
            if not chunk:
                return False
            self.log.write(chunk)
            self.log.flush()
            self.seen = (self.seen + chunk)[-65536:]
        return True

    def wait(self, *patterns: bytes, timeout: float | None = None) -> bytes | None:
        """Read until one of the patterns appears (returns it) or time runs out (None).
        Output up to and including the match is consumed."""
        deadline = min(self.deadline, time.monotonic() + timeout) if timeout else self.deadline
        while True:
            for p in patterns:
                if (i := self.seen.find(p)) >= 0:
                    self.seen = self.seen[i + len(p):]
                    return p
            if time.monotonic() >= deadline or not self._read(1.0):
                return None

    def settle(self, quiet: float = 3.0) -> None:
        """Wait until nothing has been printed for `quiet` seconds, and forget what was."""
        while time.monotonic() < self.deadline:
            before = len(self.seen)
            if not self._read(quiet) or len(self.seen) == before:
                break
        self.seen = b""

    def type(self, text: str, *, secret: bool = False, end: bytes = b"\r") -> None:
        """Type a line. Enter is CR, as from a real terminal."""
        time.sleep(1)
        self.log.write(f"\n<<boot_check types: {'(secret)' if secret else text}>>\n".encode())
        self.proc.stdin.write(text.encode() + end)
        self.proc.stdin.flush()


def run_check(con: Console, user: str, password: str, check: str) -> bool:
    # systemd probes the serial terminal with escape sequences around the login prompt and reads
    # the answers from the same line, which can swallow what is typed: retype until it is taken.
    # So type only once the console has been quiet for a while, and once per prompt.
    for _ in range(5):
        con.settle()
        con.type(user)
        if con.wait(PASSWORD_PROMPT, LOGIN_PROMPT, timeout=20) == PASSWORD_PROMPT:
            break
    else:
        print("the username was never accepted", file=sys.stderr)
        return False
    con.type(password, secret=True)
    if not con.wait(SHELL_PROMPT):
        print("no shell prompt after logging in", file=sys.stderr)
        return False
    mnt = "/run/emvm-check"
    script = (f"mkdir -p {mnt} && (mountpoint -q {mnt} || mount -t 9p -o trans=virtio,ro {CHECK_TAG} {mnt})"
              f" && bash {mnt}/{shlex.quote(check)} {shlex.quote(user)}")
    # The prompt is quoted in two parts, so the shell's echo of this line does not match it.
    con.type(f"sudo -p 'SUDO''-PASSWORD: ' sh -c {shlex.quote(script)}")
    result = con.wait(SUDO_PROMPT, PASS, FAIL)
    if result == SUDO_PROMPT:
        con.type(password, secret=True)
        result = con.wait(PASS, FAIL)
    return result == PASS


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--answers", required=True)
    ap.add_argument("--timeout", type=int, default=900)
    ap.add_argument("--log", required=True)
    ap.add_argument("--check", help="script in vm/checks to run as root after logging in")
    ap.add_argument("qemu", nargs=argparse.REMAINDER)
    args = ap.parse_args()
    cmd = args.qemu[1:] if args.qemu[:1] == ["--"] else args.qemu

    with open(args.answers, "rb") as f:
        answers = tomllib.load(f)
    secrets = answers.get("secrets", {})
    passphrase = secrets.get("luks_passphrase")

    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    assert proc.stdin and proc.stdout
    booted = checked = False
    with open(args.log, "wb") as log:
        con = Console(proc, log, time.monotonic() + args.timeout)
        try:
            found = con.wait(PASSPHRASE_PROMPT, LOGIN_PROMPT)
            if found == PASSPHRASE_PROMPT:
                if not passphrase:
                    print("LUKS prompt seen but the answers file has no passphrase", file=sys.stderr)
                else:
                    con.type(passphrase, secret=True, end=b"\n")
                    found = con.wait(LOGIN_PROMPT)
            booted = found == LOGIN_PROMPT
            print("boot check:", "login prompt reached" if booted else f"FAILED (see {args.log})")
            if booted and args.check:
                user = answers.get("user", {}).get("username", "")
                password = secrets.get("user_password", "")
                if not (user and password):
                    print("--check needs [user] username and [secrets] user_password", file=sys.stderr)
                else:
                    checked = run_check(con, user, password, args.check)
                print(f"{args.check}:", "PASS" if checked else f"FAILED (see {args.log})")
        finally:
            proc.kill()
            proc.wait()
    return 0 if booted and (checked or not args.check) else 1


if __name__ == "__main__":
    sys.exit(main())
