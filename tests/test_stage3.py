import hashlib

import pytest

from emergence import stage3

NAME = "stage3-amd64-desktop-systemd-20261122T164601Z.tar.xz"


def digests_for(data: bytes, name: str = NAME) -> str:
    """DIGESTS text in the current Gentoo format (BLAKE2B and SHA512 for tarball + CONTENTS)."""
    b2 = hashlib.blake2b(data).hexdigest()
    s5 = hashlib.sha512(data).hexdigest()
    return (
        f"# BLAKE2B HASH\n{b2}  {name}\n"
        f"# SHA512 HASH\n{s5}  {name}\n"
        f"# BLAKE2B HASH\n{'a' * 128}  {name}.CONTENTS.gz\n"
        f"# SHA512 HASH\n{'b' * 128}  {name}.CONTENTS.gz\n"
    )


def test_parse_latest_signed_file():
    text = (
        "-----BEGIN PGP SIGNED MESSAGE-----\nHash: SHA256\n\n"
        "# Latest as of Sun, 29 Nov 2026 19:30:00 +0000\n# ts=1795980600\n"
        f"{NAME} 905503944\n-----BEGIN PGP SIGNATURE-----\nxyz\n-----END PGP SIGNATURE-----\n"
    )
    assert stage3.parse_latest(text, "stage3-amd64-desktop-systemd") == NAME


def test_parse_latest_does_not_match_other_variant():
    text = f"{NAME} 1\n"
    with pytest.raises(stage3.Stage3Error):
        stage3.parse_latest(text, "stage3-amd64-systemd")


def test_parse_digests_keeps_each_algorithm_separate():
    d = stage3.parse_digests(digests_for(b"hello"))
    assert set(d[NAME]) == {"BLAKE2B", "SHA512"}
    assert d[NAME]["SHA512"] == hashlib.sha512(b"hello").hexdigest()
    assert d[NAME]["BLAKE2B"] == hashlib.blake2b(b"hello").hexdigest()
    assert f"{NAME}.CONTENTS.gz" in d


def test_parse_digests_strips_paths():
    text = f"# SHA512 HASH\n{'c' * 128}  /var/tmp/catalyst/builds/{NAME}\n"
    assert stage3.parse_digests(text)[NAME]["SHA512"] == "c" * 128


def test_verify_hashes_accepts_good_file(tmp_path):
    """Regression test for the gentoo-install bug: BLAKE2B lines must not be checked as SHA512."""
    f = tmp_path / NAME
    f.write_bytes(b"stage3 contents")
    stage3.verify_hashes(f, stage3.parse_digests(digests_for(b"stage3 contents"))[NAME])


def test_verify_hashes_rejects_tampered_file(tmp_path):
    f = tmp_path / NAME
    f.write_bytes(b"tampered")
    with pytest.raises(stage3.Stage3Error, match="mismatch"):
        stage3.verify_hashes(f, stage3.parse_digests(digests_for(b"original"))[NAME])


def test_verify_hashes_requires_sha512(tmp_path):
    f = tmp_path / NAME
    f.write_bytes(b"x")
    with pytest.raises(stage3.Stage3Error, match="SHA512"):
        stage3.verify_hashes(f, {"BLAKE2B": hashlib.blake2b(b"x").hexdigest()})


def test_download_refuses_http(tmp_path):
    with pytest.raises(stage3.Stage3Error, match="https"):
        stage3.download("http://example.com/x", tmp_path / "x")
