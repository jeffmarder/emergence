from pathlib import Path

import pytest

from emergence import config as C

ANSWERS = Path(__file__).parent.parent / "vm" / "answers"


def valid_cfg() -> C.InstallConfig:
    cfg = C.InstallConfig()
    cfg.disk.device = "/dev/vda"
    cfg.user.username = "alice"
    return cfg


def test_defaults_are_sensible():
    cfg = C.InstallConfig()
    assert cfg.disk.encrypt is True
    assert cfg.disk.esp_size_mib == 1024  # the Handbook's ESP size
    assert cfg.desktop is C.Desktop.KDE


def test_roundtrip():
    cfg = valid_cfg()
    cfg.desktop = C.Desktop.GNOME
    cfg.portage.extra_packages = ["app-editors/vim", "dev-vcs/git"]
    cfg.user.full_name = 'Alice "Al" Example'
    text = C.dumps(cfg)
    back, secrets = C.loads(text)
    assert back == cfg
    assert secrets == C.Secrets()


def test_dumps_never_contains_secrets():
    assert "secrets" not in C.dumps(valid_cfg())


def test_secrets_rejected_unless_allowed():
    text = C.dumps(valid_cfg()) + '\n[secrets]\nuser_password = "x"\n'
    with pytest.raises(C.ConfigError, match="secrets"):
        C.loads(text)
    _, s = C.loads(text, allow_secrets=True)
    assert s.user_password == "x"


@pytest.mark.parametrize(
    "toml, match",
    [
        ('desktop = "xfce"', "must be one of"),
        ('[disk]\nencrypt = "yes"', "true/false"),
        ("[disk]\nesp_size_mib = true", "integer"),
        ('[disk]\nbogus = 1', "unknown key"),
        ('[portage]\nextra_packages = "vim"', "list of strings"),
        ("not toml [", "invalid TOML"),
    ],
)
def test_type_errors(toml, match):
    with pytest.raises(C.ConfigError, match=match):
        C.loads(toml)


@pytest.mark.parametrize(
    "mutate, needle",
    [
        (lambda c: setattr(c.disk, "device", ""), "no target disk"),
        (lambda c: setattr(c.disk, "device", "sda; rm -rf /"), "not a /dev path"),
        (lambda c: setattr(c.system, "hostname", "-bad-"), "hostname"),
        (lambda c: setattr(c.system, "timezone", "../../etc/passwd"), "timezone"),
        (lambda c: setattr(c.system, "locale", "en_US.UTF-8; x"), "locale"),
        (lambda c: setattr(c.user, "username", "root"), "reserved"),
        (lambda c: setattr(c.user, "username", "Bad User"), "username"),
        (lambda c: setattr(c.user, "password_hash", "plaintext"), "crypt"),
        (lambda c: setattr(c.portage, "mirror", "http://x"), "https"),
        (lambda c: setattr(c.portage, "extra_packages", ["--oneshot"]), "atom"),
        (lambda c: setattr(c.boot, "extra_cmdline", "a\nb"), "single line"),
    ],
)
def test_validation(mutate, needle):
    cfg = valid_cfg()
    assert C.validate(cfg) == []
    mutate(cfg)
    errs = C.validate(cfg)
    assert any(needle in e for e in errs), errs


def test_secret_requirements():
    cfg = valid_cfg()
    errs = C.validate(cfg, C.Secrets())
    assert any("passphrase is required" in e for e in errs)
    assert any("user password is required" in e for e in errs)
    errs = C.validate(cfg, C.Secrets(luks_passphrase="short", user_password="pw"))
    assert any("at least 8" in e for e in errs)
    assert C.validate(cfg, C.Secrets(luks_passphrase="longenough", user_password="pw")) == []
    cfg.disk.encrypt = False
    cfg.user.password_hash = "$6$salt$hash"
    assert C.validate(cfg, C.Secrets()) == []


def test_timezone_checked_against_zoneinfo(tmp_path):
    (tmp_path / "Europe").mkdir()
    (tmp_path / "Europe" / "Berlin").write_text("")
    cfg = valid_cfg()
    cfg.system.timezone = "Europe/Berlin"
    assert C.validate(cfg, zoneinfo=tmp_path) == []
    cfg.system.timezone = "Mars/Olympus"
    assert C.validate(cfg, zoneinfo=tmp_path)


@pytest.mark.parametrize("name", sorted(p.name for p in ANSWERS.glob("*.toml")))
def test_vm_answer_files_are_valid(name):
    cfg, secrets = C.load(ANSWERS / name, allow_secrets=True)
    assert C.validate(cfg, secrets) == []
