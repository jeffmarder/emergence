"""Download and verify Gentoo stage3 tarballs.

Verification: the .DIGESTS file is a clearsigned document. We verify its signature with an
isolated GnuPG home that contains only the Gentoo release key, use only the *signed* text
gpg outputs, and check every hash listed for the tarball (BLAKE2B and SHA512). This avoids
the gentoo-install bug where both hash lines were fed to `sha512sum --check`.
"""

from __future__ import annotations

import hashlib
import re
import subprocess
import tempfile
import urllib.request
from collections.abc import Callable
from pathlib import Path

RELEASE_KEY = Path("/usr/share/openpgp-keys/gentoo-release.asc")
ARCH = "amd64"

_HASHERS = {
    "SHA512": lambda: hashlib.sha512(),
    "BLAKE2B": lambda: hashlib.blake2b(),  # 512-bit digest, same as `b2sum`
}

Progress = Callable[[int, int], None]  # (bytes_done, bytes_total)


class Stage3Error(RuntimeError):
    pass


def autobuilds_url(mirror: str, variant: str) -> str:
    return f"{mirror.rstrip('/')}/releases/{ARCH}/autobuilds/current-{variant}/"


def parse_latest(text: str, variant: str) -> str:
    """Return the tarball filename from a latest-<variant>.txt file (signed or not)."""
    pat = re.compile(rf"^({re.escape(variant)}-\d{{8}}T\d{{6}}Z\.tar\.xz)\s+\d+\s*$")
    for line in text.splitlines():
        m = pat.match(line.strip())
        if m:
            return m.group(1)
    raise Stage3Error(f"no {variant} tarball listed in latest file")


def parse_digests(text: str) -> dict[str, dict[str, str]]:
    """Parse DIGESTS text into {filename: {algorithm: hexdigest}}.

    The format is a series of "# <ALGO> HASH" headers, each followed by "<hex>  <filename>"
    lines. Unknown algorithms are kept so callers can decide.
    """
    result: dict[str, dict[str, str]] = {}
    algo: str | None = None
    for raw in text.splitlines():
        line = raw.strip()
        m = re.match(r"^#\s*([A-Z0-9]+)\s+HASH\s*$", line)
        if m:
            algo = m.group(1)
            continue
        m = re.match(r"^([0-9a-fA-F]{32,})\s+\*?(\S+)$", line)
        if m and algo:
            name = m.group(2).rsplit("/", 1)[-1]
            result.setdefault(name, {})[algo] = m.group(1).lower()
    return result


def verify_hashes(path: Path, expected: dict[str, str]) -> None:
    usable = {a: h for a, h in expected.items() if a in _HASHERS}
    if "SHA512" not in usable:
        raise Stage3Error(f"no SHA512 digest available for {path.name}")
    hashers = {a: _HASHERS[a]() for a in usable}
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            for h in hashers.values():
                h.update(chunk)
    for algo, h in hashers.items():
        if h.hexdigest() != usable[algo]:
            raise Stage3Error(f"{algo} mismatch for {path.name}")


def gpg_verified_text(signed: Path, key: Path = RELEASE_KEY) -> str:
    """Verify a clearsigned file against `key` only; return the signed plaintext."""
    if not key.is_file():
        raise Stage3Error(f"Gentoo release key not found at {key}")
    with tempfile.TemporaryDirectory(prefix="emergence-gpg-") as home:
        base = ["gpg", "--batch", "--no-tty", "--homedir", home]
        subprocess.run([*base, "--import", str(key)], check=True, capture_output=True)
        out = Path(home) / "plain.txt"
        r = subprocess.run(
            [*base, "--output", str(out), "--decrypt", str(signed)],
            capture_output=True,
            text=True,
        )
        if r.returncode != 0:
            raise Stage3Error(f"bad or untrusted signature on {signed.name}:\n{r.stderr.strip()}")
        return out.read_text()


def download(url: str, dest: Path, progress: Progress | None = None) -> None:
    if not url.startswith("https://"):
        raise Stage3Error(f"refusing non-https URL {url}")
    tmp = dest.with_suffix(dest.suffix + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": "emergence-installer"})
    with urllib.request.urlopen(req, timeout=60) as resp, tmp.open("wb") as f:
        total = int(resp.headers.get("Content-Length") or 0)
        done = 0
        while chunk := resp.read(1 << 20):
            f.write(chunk)
            done += len(chunk)
            if progress:
                progress(done, total)
    tmp.replace(dest)


def fetch_text(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "emergence-installer"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return resp.read().decode()


def fetch_and_verify(
    mirror: str,
    variant: str,
    dest_dir: Path,
    *,
    key: Path = RELEASE_KEY,
    progress: Progress | None = None,
    log: Callable[[str], None] = print,
) -> Path:
    """Download the current `variant` stage3 into dest_dir, verify it, return its path."""
    base = autobuilds_url(mirror, variant)
    name = parse_latest(fetch_text(f"{base}latest-{variant}.txt"), variant)
    dest_dir.mkdir(parents=True, exist_ok=True)
    tarball = dest_dir / name
    digests = dest_dir / f"{name}.DIGESTS"

    log(f"Downloading {name}.DIGESTS")
    download(f"{base}{name}.DIGESTS", digests)
    log("Verifying DIGESTS signature with the Gentoo release key")
    hashes = parse_digests(gpg_verified_text(digests, key)).get(name)
    if not hashes:
        raise Stage3Error(f"{name} is not listed in its signed DIGESTS file")

    if tarball.exists():
        try:
            verify_hashes(tarball, hashes)
            log(f"{name} already downloaded and verified")
            return tarball
        except Stage3Error:
            tarball.unlink()

    log(f"Downloading {name}")
    download(f"{base}{name}", tarball, progress)
    log("Verifying tarball checksums (BLAKE2B, SHA512)")
    verify_hashes(tarball, hashes)
    return tarball


def main(argv: list[str] | None = None) -> int:
    """`python -m emergence.stage3 VARIANT DEST_DIR` (used by the ISO build): prints the path."""
    import argparse
    import sys

    ap = argparse.ArgumentParser(prog="python -m emergence.stage3")
    ap.add_argument("variant", help="e.g. stage3-amd64-systemd")
    ap.add_argument("dest", type=Path)
    ap.add_argument("--mirror", default="https://distfiles.gentoo.org")
    ap.add_argument("--key", type=Path, default=RELEASE_KEY)
    args = ap.parse_args(argv)
    path = fetch_and_verify(
        args.mirror, args.variant, args.dest, key=args.key, log=lambda m: print(m, file=sys.stderr)
    )
    print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
