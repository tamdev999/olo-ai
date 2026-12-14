"""Operator authorization and audit (olo.operator, post-audit batch 3).

The authorized resolution path stands beside the DenyAll OperatorToken
stubs, which stay DenyAll (tests/olo/m3/test_identity_safety_authz.py).

X0.5: operator decisions on unresolved ledger events are removed (nothing in the ledger waits
for a person, I13).  The grant tests that exercised them (forged, foreign, expired and revoked
grants; a reason is required; review and resolve through the CLI) exercise the identity
questions that remain, with the same assertions: nothing is decided, and the question stays
open.
"""
from __future__ import annotations

import sqlite3

import pytest

from olo.adapters.contacts import OperatorToken, create_operator_token
from olo.ledger import AuthorizationError
from olo.operator import (
    OperatorGrant,
    assign_signal_identity,
    authorize,
    enroll,
    migrate,
    resolve_identifier,
    revoke,
)
from olo.store import connect
from olo.store import migrate as migrate_store
from tests.olo.test_s5_pipeline import Pipeline, content

NOW = "2026-11-26T12:00:00.000000Z"
LATER = "2026-11-26T12:16:00.000000Z"
PASS = "correct horse battery"


@pytest.fixture()
def db(tmp_path) -> sqlite3.Connection:
    conn = connect(tmp_path / "olo.db")
    migrate_store(conn)
    migrate(conn)
    return conn


def decisions(db) -> list[tuple]:
    return [tuple(r) for r in db.execute(
        "SELECT actor, subject_kind, decision, result FROM operator_decisions ORDER BY id")]


def identifier_conflict(db) -> None:
    """shared@x.com belongs to cid_a; a second source claims it for cid_b."""
    from olo.adapters.contacts import migrate_contacts
    migrate_contacts(db)
    db.executescript("""
        INSERT INTO contacts (id, display_name, source, created_at, updated_at) VALUES
          ('cid_a', 'A', 'crm', 'x', 'x'), ('cid_b', 'B', 'crm', 'x', 'x'), ('cid_c', 'C', 'crm', 'x', 'x');
        INSERT INTO contact_identifiers (identifier_type, identifier_value, contact_id, source, verified_at)
          VALUES ('email', 'shared@x.com', 'cid_a', 'crm', 'x');
        INSERT INTO identifier_conflicts (identifier_type, identifier_value, existing_contact_id,
          new_contact_id, source, detected_at) VALUES ('email', 'shared@x.com', 'cid_a', 'cid_b', 'crm2', 'x');
    """)
    db.commit()


def open_conflicts(db) -> int:
    return db.execute("SELECT COUNT(*) FROM identifier_conflicts WHERE resolved_at IS NULL"
                      ).fetchone()[0]


def _decide(db, grant, now=NOW, reason="x"):
    return resolve_identifier(db, grant, "email", "shared@x.com", "cid_b", reason=reason, now=now)


class TestAuthorization:
    def test_the_first_operator_bootstraps_and_later_ones_need_a_grant(self, db) -> None:
        enroll(db, "ops", PASS, now=NOW)
        with pytest.raises(AuthorizationError):
            enroll(db, "intruder", PASS, now=NOW)
        g = authorize(db, "ops", PASS, now=NOW)
        enroll(db, "second", "another long passphrase", now=NOW, grant=g)
        assert [d[:3] for d in decisions(db)] == [
            ("bootstrap", "operator", "enroll"), ("ops", "operator", "authorize"),
            ("ops", "operator", "enroll")]

    def test_short_passphrases_are_refused(self, db) -> None:
        with pytest.raises(ValueError):
            enroll(db, "ops", "short", now=NOW)

    def test_a_wrong_passphrase_is_refused_and_audited(self, db) -> None:
        enroll(db, "ops", PASS, now=NOW)
        with pytest.raises(AuthorizationError):
            authorize(db, "ops", "wrong passphrase!", now=NOW)
        with pytest.raises(AuthorizationError):
            authorize(db, "nobody", PASS, now=NOW)
        assert [d[3] for d in decisions(db)][-2:] == [
            "refused: unknown operator or wrong passphrase"] * 2
        assert db.execute("SELECT COUNT(*) FROM operator_grants").fetchone()[0] == 0

    @pytest.mark.parametrize("forged", [
        None, "ops", OperatorToken(actor="ops"), OperatorGrant("ops", "made-up", "made-up")])
    def test_forged_or_foreign_tokens_cannot_decide(self, db, forged) -> None:
        enroll(db, "ops", PASS, now=NOW)
        identifier_conflict(db)
        with pytest.raises(AuthorizationError):
            _decide(db, forged)
        assert open_conflicts(db) == 1

    def test_expired_and_revoked_grants_are_refused(self, db) -> None:
        enroll(db, "ops", PASS, now=NOW)
        g = authorize(db, "ops", PASS, now=NOW)
        enroll(db, "second", "another long passphrase", now=NOW, grant=g)
        identifier_conflict(db)
        with pytest.raises(AuthorizationError, match="expired"):
            _decide(db, g, now=LATER)
        g2 = authorize(db, "second", "another long passphrase", now=NOW)
        revoke(db, g, "second", now=NOW, reason="left the company")
        with pytest.raises(AuthorizationError, match="revoked"):
            _decide(db, g2)
        assert open_conflicts(db) == 1

    def test_the_audit_trail_is_append_only(self, db) -> None:
        enroll(db, "ops", PASS, now=NOW)
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            db.execute("UPDATE operator_decisions SET actor='someone else'")
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            db.execute("DELETE FROM operator_decisions")

    def test_the_deny_all_token_paths_are_unchanged(self, db) -> None:
        from olo.adapters.contacts import IdentityResolutionError
        with pytest.raises(IdentityResolutionError):
            create_operator_token("ops")


class TestDecisionsNeedAReason:
    def test_decisions_need_a_reason(self, db) -> None:
        identifier_conflict(db)
        enroll(db, "ops", PASS, now=NOW)
        with pytest.raises(ValueError):
            _decide(db, authorize(db, "ops", PASS, now=NOW), reason="  ")
        assert open_conflicts(db) == 1


class TestIdentityDecisions:
    TWO = "Dear both, your delivery is confirmed for 2024-04-10."

    def test_an_ambiguous_signal_is_assigned_only_to_a_party_it_names(self, tmp_path) -> None:
        # Decision A (X2): two recipients are two participants; only a contested address
        # (here Alice's, in recorded dispute) makes a signal ambiguous.
        p = Pipeline(tmp_path)
        p.run(content("m0", sent=False, body="hello", day=1, frm="Alice <alice@x.com>"),
              content("m8", sent=False, body="hey", day=1, frm="Dave <dave@w.com>",
                      to="owner@biz.example"),
              content("m9", sent=False, body="hi", day=1, frm="Carol <carol@z.com>",
                      to="owner@biz.example"))
        res = p.resolution()
        alice, carol = res["c:m0"]["contact_id"], res["c:m9"]["contact_id"]
        conn = connect(p.db)
        conn.execute("INSERT INTO identifier_conflicts (identifier_type, identifier_value,"
                     " existing_contact_id, new_contact_id, source, detected_at)"
                     " VALUES ('email', 'alice@x.com', ?, ?, 'crm', 'x')", (alice, carol))
        conn.commit()
        conn.close()
        p.run(content("m1", sent=True, body=self.TWO, day=2,
                      to="Alice <alice@x.com>, Bob <bob@y.com>"))
        res = p.resolution()
        assert res["c:m1"]["identity_status"] == "ambiguous"
        conn = connect(p.db)
        enroll(conn, "ops", PASS, now=NOW)
        g = authorize(conn, "ops", PASS, now=NOW)
        # Per address (Fable, X2): only a claimant of the contested address may be chosen.
        dave = res["c:m8"]["contact_id"]
        with pytest.raises(AuthorizationError, match="not a claimant"):
            assign_signal_identity(conn, g, "gmail_biz", "c:m1", dave, reason="guess", now=NOW)
        assign_signal_identity(conn, g, "gmail_biz", "c:m1", alice,
                               reason="Bob was copied for information", now=NOW)
        conn.close()
        res = p.resolution()
        # Alice by the decision; Bob, whose address no contact held, joins as the identity stage
        # would have made him: two participants, no one counterparty (decision A).
        assert (res["c:m1"]["identity_status"], res["c:m1"]["contact_id"]) == ("resolved", None)
        conn = connect(p.db)
        found = {r[0] for r in conn.execute(
            "SELECT i.identifier_value FROM signal_participants sp JOIN contact_identifiers i"
            " ON i.contact_id = sp.contact_id WHERE sp.signal_id='c:m1'")}
        assert alice in {r[0] for r in conn.execute(
            "SELECT contact_id FROM signal_participants WHERE signal_id='c:m1'")}
        conn.close()
        assert found == {"alice@x.com", "bob@y.com"}
        assert res["c:m1"]["commitment_status"] == "pending"   # processed on the next run

    def test_an_identifier_conflict_is_resolved_for_a_claimant_only(self, db) -> None:
        from olo.adapters.contacts import IdentityResolutionError, migrate_contacts
        migrate_contacts(db)
        db.executescript("""
            INSERT INTO contacts (id, display_name, source, created_at, updated_at) VALUES
              ('cid_a', 'A', 'crm', 'x', 'x'), ('cid_b', 'B', 'crm', 'x', 'x'), ('cid_c', 'C', 'crm', 'x', 'x');
            INSERT INTO contact_identifiers (identifier_type, identifier_value, contact_id, source, verified_at)
              VALUES ('email', 'shared@x.com', 'cid_a', 'crm', 'x');
            INSERT INTO identifier_conflicts (identifier_type, identifier_value, existing_contact_id,
              new_contact_id, source, detected_at) VALUES ('email', 'shared@x.com', 'cid_a', 'cid_b', 'crm2', 'x');
        """)
        db.commit()
        enroll(db, "ops", PASS, now=NOW)
        g = authorize(db, "ops", PASS, now=NOW)
        with pytest.raises(IdentityResolutionError):
            resolve_identifier(db, g, "email", "shared@x.com", "cid_c", reason="guess", now=NOW)
        resolve_identifier(db, g, "email", "shared@x.com", "cid_b", reason="CRM owner", now=NOW)
        owners = db.execute("SELECT contact_id FROM contact_identifiers WHERE identifier_value="
                            "'shared@x.com' AND revoked_at IS NULL").fetchall()
        assert [r[0] for r in owners] == ["cid_b"]
        assert [d[3].split(":")[0] for d in decisions(db)][-2:] == ["refused", "applied"]


class TestCli:
    def _cli(self, *argv: str):
        import argparse
        from olo.hermes_plugin.cli import handler, setup_parser
        parser = argparse.ArgumentParser()
        setup_parser(parser)
        handler(parser.parse_args(list(argv)))

    def test_review_then_resolve_through_the_cli(self, tmp_path, monkeypatch, capsys) -> None:
        from olo.hermes_plugin import cli_operator
        from olo.paths import db_path
        monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
        db = db_path()
        db.parent.mkdir(parents=True, exist_ok=True)
        conn = connect(db)
        migrate_store(conn)
        migrate(conn)
        identifier_conflict(conn)
        conn.close()
        answers = iter([PASS, PASS, PASS])
        monkeypatch.setattr(cli_operator, "_passphrase", lambda prompt: next(answers))
        self._cli("operator", "enroll", "--name", "ops")
        self._cli("review")
        out = capsys.readouterr().out
        assert "Identifier conflicts: 1" in out and "shared@x.com" in out
        assert "ledger" not in out.lower()                  # X0.5: no ledger events wait
        self._cli("resolve", "identifier", "--type", "email", "--value", "shared@x.com",
                  "--contact", "cid_b", "--reason", "CRM owner", "--operator", "ops")
        assert "shared@x.com" in capsys.readouterr().out
        self._cli("review")
        assert "Identifier conflicts: 0" in capsys.readouterr().out

    def test_passphrases_are_never_read_from_a_pipe(self, monkeypatch) -> None:
        import io
        from olo.hermes_plugin.cli_operator import _passphrase
        monkeypatch.setattr("sys.stdin", io.StringIO("correct horse battery\n"))
        with pytest.raises(SystemExit, match="interactive terminal"):
            _passphrase("Passphrase: ")
