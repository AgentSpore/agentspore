"""One human approval of the reward terms, then numbered attempts checked against it."""

import hashlib
import json
import os
import sys
import time

import pytest
from solders.hash import Hash
from solders.keypair import Keypair

from payout_signer.signer import sign_request
from payout_signer.term_approvals import approve_terms, revoke_terms
from payout_signer.term_approvals import main as cli
from payout_signer.verdict import Verdict

from . import conftest
from .test_terms import case as case
from .test_terms import change
from .test_usdt import usdt as usdt
from .test_verified import approve, assert_only_terms
from .test_verified import pilot as pilot


@pytest.fixture
def quote(pilot):
    return json.loads(pilot[0][1].read_bytes())["quote_id"]


@pytest.fixture
def attempt(pilot, usdt, monkeypatch):
    """Rebuild request, binding and evidence for a later attempt with a new blockhash."""
    files = pilot[0]
    wallet = json.loads(files[1].read_bytes())["wallet"]

    def build(epoch=2, height=1001, prior="expired", seed=7, at=761):
        monkeypatch.setattr(time, "time", lambda: at)
        blockhash = Hash.from_bytes(bytes([seed]) * 32)
        monkeypatch.setattr(conftest, "BLOCKHASH", blockhash)
        dest = conftest.get_associated_token_address(
            conftest.Pubkey.from_string(wallet), usdt.mint, usdt.program
        )
        request = usdt.request(usdt.message(dest=dest), name=f"request-{epoch}-{seed}")
        context = {"epoch": epoch, "last_valid_block_height": str(1000 * epoch)}
        change(request, **context)
        change(files[2], recent_blockhash=str(blockhash), **context)
        change(
            files[4],
            epoch=epoch,
            height=height,
            checked_at=at - 1,
            lease_expires_at=at + 59,
            prior_outcome=prior,
            request_sha256=hashlib.sha256(request.read_bytes()).hexdigest(),
        )
        return [files[0], files[1], files[2], request, files[4]]

    return build


def sign(usdt, files, out):
    return sign_request(usdt.config, files[3], usdt.root / out)


def test_one_terms_approval_covers_a_second_attempt(pilot, usdt, attempt, quote):
    files = pilot[0]
    assert approve(files) == 0
    assert sign(usdt, files, "first") is Verdict.SIGNED
    second = attempt()
    assert approve(second) == 0
    assert sign(usdt, second, "second") is Verdict.SIGNED
    assert {p.name for p in files[0].glob("quote-*")} == {f"quote-{quote}.1", f"quote-{quote}.2"}


def test_skipped_epochs_are_allowed(pilot, attempt):
    assert approve(pilot[0]) == 0
    assert approve(attempt(epoch=4)) == 0


@pytest.mark.parametrize(
    "bad",
    [
        {"height": 1000},
        {"height": 999},
        {"height": 900},
        {"prior": None},
        {"prior": "settled"},
        {"prior": "x"},
        {"prior": ["expired"]},
    ],
)
def test_second_attempt_refused(pilot, attempt, quote, bad):
    files = pilot[0]
    assert approve(files) == 0
    assert approve(attempt(**bad)) == 1
    assert not (files[0] / f"quote-{quote}.2").exists()


@pytest.mark.parametrize("prior", ["failed", "expired"])
def test_first_attempt_has_no_prior_outcome(pilot, prior):
    files = pilot[0]
    change(files[4], prior_outcome=prior)
    assert approve(files) == 1
    assert_only_terms(files)


def test_prior_outcome_is_required(pilot):
    files = pilot[0]
    proof = json.loads(files[4].read_bytes())
    del proof["prior_outcome"]
    files[4].write_text(json.dumps(proof))
    assert approve(files) == 1


def test_height_must_pass_every_bound_attempt(pilot, attempt, quote):
    files = pilot[0]
    assert approve(files) == 0
    other = files[0] / f"quote-{quote}.2"
    other.write_text(f"{'a' * 64} 1500 101")
    assert approve(attempt(epoch=3, height=1001)) == 1
    assert approve(attempt(epoch=3, height=1501)) == 0


def test_same_or_lower_epoch_with_another_request(pilot, attempt):
    files = pilot[0]
    assert approve(files) == 0
    assert approve(attempt(epoch=3, seed=7)) == 0
    assert approve(attempt(epoch=3, seed=8)) == 1
    assert approve(attempt(epoch=2, seed=9)) == 1


def test_unnumbered_legacy_binding_refuses(pilot, quote):
    files = pilot[0]
    (files[0] / f"quote-{quote}").write_text(pilot[1])
    assert approve(files) == 1


def test_interrupted_new_file_is_ignored(pilot, quote):
    files = pilot[0]
    (files[0] / f"quote-{quote}.1.abc.new").write_text("partial")
    assert approve(files) == 0


def test_crash_after_binding_allows_the_same_request(pilot, usdt, monkeypatch, quote):
    files = pilot[0]
    real = os.replace

    def stop(src, dst, **kwargs):
        if dst.endswith(".verified"):
            raise OSError
        real(src, dst, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", stop)
        assert approve(files) == 1
    assert (files[0] / f"quote-{quote}.1").exists()
    assert approve(files) == 0
    assert sign(usdt, files, "out") is Verdict.SIGNED


def test_signer_group_can_read_the_quote_of_a_request(pilot):
    files, digest = pilot
    assert approve(files) == 0
    assert (files[0] / f"{digest}.quote").stat().st_mode & 0o777 == 0o640


@pytest.mark.parametrize(("key", "value"), [("wallet", None), ("usdt_raw", "99")])
def test_other_terms_are_not_this_reservation(pilot, usdt, quote, key, value):
    files = pilot[0]
    (files[0] / f"terms-{quote}").unlink()
    other = usdt.root / "other"
    other.write_bytes(files[1].read_bytes())
    change(other, **{key: value or str(Keypair().pubkey())})
    approve_terms(files[0], other)
    assert approve(files) == 1
    with pytest.raises(ValueError):
        approve_terms(files[0], files[1])


def test_missing_terms_refuses(pilot, quote):
    files = pilot[0]
    (files[0] / f"terms-{quote}").unlink()
    assert approve(files) == 1
    assert not list(files[0].iterdir())


def test_terms_expire_and_repeat_extends(pilot, monkeypatch):
    files = pilot[0]
    change(files[4], checked_at=86500, lease_expires_at=86600)
    monkeypatch.setattr(time, "time", lambda: 101 + 86400)
    assert approve(files) == 1
    assert_only_terms(files)
    approve_terms(files[0], files[1])
    assert approve(files) == 0


@pytest.mark.parametrize(("start", "end"), [(102, 200), (101, 101 + 86401), (50, 101)])
def test_terms_outside_their_window_refuse(pilot, quote, start, end):
    files = pilot[0]
    path = files[0] / f"terms-{quote}"
    terms = path.read_text().rsplit(" ", 2)[0]
    path.write_text(f"{terms} {start} {end}")
    assert approve(files) == 1
    assert_only_terms(files)


def test_approval_never_outlives_terms(pilot, monkeypatch):
    files, digest = pilot
    change(files[4], checked_at=86490, lease_expires_at=86600)
    monkeypatch.setattr(time, "time", lambda: 86495)
    assert approve(files) == 0
    assert (files[0] / f"{digest}.verified").read_text() == f"{digest} 86490 86501"


def test_revoked_terms_block_signing_at_once_and_forever(pilot, usdt, quote):
    files = pilot[0]
    assert approve(files) == 0
    revoke_terms(files[0], quote)
    assert sign(usdt, files, "out") is Verdict.REJECTED
    assert not (usdt.root / "out").exists()
    assert approve(files) == 1
    with pytest.raises(ValueError):
        approve_terms(files[0], files[1])


def test_signing_needs_the_quote_of_the_request(pilot, usdt):
    files, digest = pilot
    assert approve(files) == 0
    (files[0] / f"{digest}.quote").unlink()
    assert sign(usdt, files, "out") is Verdict.REJECTED


@pytest.mark.parametrize("damage", [lambda q: q[:-1], lambda q: q + b"0", lambda q: b""])
def test_damaged_quote_of_a_request_cannot_hide_revoked_terms(pilot, usdt, quote, damage):
    files, digest = pilot
    assert approve(files) == 0
    revoke_terms(files[0], quote)
    path = files[0] / f"{digest}.quote"
    path.write_bytes(damage(path.read_bytes()))
    assert sign(usdt, files, "out") is Verdict.REJECTED
    assert not (usdt.root / "out").exists()


@pytest.mark.parametrize(
    "damage",
    [
        "symlink",
        "hardlink",
        "group_write",
        "truncated",
        "extra",
    ],
)
@pytest.mark.parametrize("target", ["terms-{}", "quote-{}.1"])
def test_damaged_decision_file_refuses(pilot, usdt, attempt, quote, target, damage):
    files = pilot[0]
    assert approve(files) == 0
    path = files[0] / target.format(quote)
    if damage == "symlink":
        moved = usdt.root / "moved"
        path.rename(moved)
        path.symlink_to(moved)
    elif damage == "hardlink":
        os.link(path, usdt.root / "second-link")
    elif damage == "group_write":
        path.chmod(0o660)
    elif damage == "truncated":
        path.write_bytes(path.read_bytes().rsplit(b" ", 1)[0])
    else:
        path.write_bytes(path.read_bytes() + b"\n")
    assert approve(attempt()) == 1


@pytest.mark.parametrize("name", ["quote-{}.0", "quote-{}.01", "quote-{}.1.bak"])
def test_malformed_binding_name_refuses(pilot, quote, name):
    files = pilot[0]
    (files[0] / name.format(quote)).write_text(f"{'a' * 64} 500 101")
    assert approve(files) == 1


@pytest.mark.parametrize(
    ("key", "value"), [("usdt_raw", "0"), ("wallet", "x"), ("quote_id", "x"), ("extra", "y")]
)
def test_malformed_reservation_is_not_approved(pilot, usdt, key, value):
    other = usdt.root / "other"
    other.write_bytes(pilot[0][1].read_bytes())
    change(other, **{key: value})
    with pytest.raises(ValueError):
        approve_terms(pilot[0][0], other)


def test_terms_commands(pilot, quote, monkeypatch, capsys):
    files = pilot[0]
    for action, value, expected, code in [
        ("approve", str(files[1]) + ".missing", "decision_failed", 1),
        ("approve", str(files[1]), "terms_approved", 0),
        ("revoke", "../x", "decision_failed", 1),
        ("revoke", quote, "terms_revoked", 0),
        ("approve", str(files[1]), "decision_failed", 1),
    ]:
        monkeypatch.setattr(sys, "argv", ["term_approvals", action, str(files[0]), value])
        assert cli() == code
        assert capsys.readouterr().out == expected + "\n"


@pytest.mark.parametrize(("at", "code"), [(760, 1), (761, 0)])
def test_later_epoch_waits_on_the_signer_clock(pilot, attempt, at, code):
    assert approve(pilot[0]) == 0
    assert approve(attempt(at=at)) == code


def test_forged_height_cannot_skip_the_wait(pilot, attempt, quote):
    files = pilot[0]
    assert approve(files) == 0
    assert approve(attempt(height=1900, at=200)) == 1
    assert not (files[0] / f"quote-{quote}.2").exists()


def test_every_earlier_binding_must_be_old_enough(pilot, attempt):
    assert approve(pilot[0]) == 0
    assert approve(attempt()) == 0
    assert approve(attempt(epoch=3, height=2001, at=1420, seed=8)) == 1
    assert approve(attempt(epoch=3, height=2001, at=1421, seed=8)) == 0


@pytest.mark.parametrize("bound_at", ["99999999999", "x", "-1", "1.5", "", "1" * 13])
def test_future_or_malformed_bind_time_refuses(pilot, attempt, quote, bound_at):
    files = pilot[0]
    assert approve(files) == 0
    path = files[0] / f"quote-{quote}.1"
    path.write_text(path.read_text().rsplit(" ", 1)[0] + " " + bound_at)
    assert approve(files) == 1
    assert approve(attempt()) == 1


def test_retry_keeps_the_first_bind_time(pilot, monkeypatch, quote):
    files, digest = pilot
    assert approve(files) == 0
    path = files[0] / f"quote-{quote}.1"
    assert path.read_text() == f"{digest} 1000 101"
    monkeypatch.setattr(time, "time", lambda: 130)
    change(files[4], checked_at=129)
    assert approve(files) == 0
    assert path.read_text() == f"{digest} 1000 101"
