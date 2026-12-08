import sqlite3
from datetime import date

import pytest
from fastapi.testclient import TestClient

from hka_tax import buchhaltung as bh
from hka_tax import festschreibung as fs
from hka_tax.app import create_app

HEUTE = date.today()


def _monat(vor: int) -> str:
    """Monat (yyyy-mm), der `vor` Monate vor dem laufenden liegt."""
    j, m = HEUTE.year, HEUTE.month - vor
    while m < 1:
        j, m = j - 1, m + 12
    return f"{j}-{m:02d}"


def _buchen(con, datum, partner="Telekom", betrag=11900, freigeben=True):
    bid = bh.beleg_anlegen(con, bh.BelegEingabe("A", datum, "eingang", partner, "Telefon", betrag, "bank"))
    vid = con.execute("SELECT id FROM vorschlaege WHERE beleg_id=?", (bid,)).fetchone()[0]
    nr = bh.freigeben(con, vid) if freigeben else None
    con.commit()
    return bid, vid, nr


def test_journal_nie_aendern_oder_loeschen(tmp_path):
    con = create_app(tmp_path / "t.db").state.con
    bid, vid, nr = _buchen(con, f"{_monat(2)}-05")
    with pytest.raises(sqlite3.IntegrityError, match="nicht geändert"):
        con.execute("UPDATE buchungen SET soll_cent = 1")
    with pytest.raises(sqlite3.IntegrityError, match="nicht gelöscht"):
        con.execute("DELETE FROM buchungen")
    with pytest.raises(sqlite3.IntegrityError, match="gebuchter Beleg"):
        con.execute("UPDATE belege SET brutto_cent = 1 WHERE id=?", (bid,))
    with pytest.raises(sqlite3.IntegrityError, match="gebuchter Beleg"):
        con.execute("DELETE FROM belege WHERE id=?", (bid,))
    with pytest.raises(sqlite3.IntegrityError, match="gebuchter Vorschlag"):
        con.execute("DELETE FROM vorschlaege WHERE id=?", (vid,))
    # Beleg nachreichen bleibt möglich
    con.execute("UPDATE belege SET datei='x.pdf' WHERE id=?", (bid,))


def test_festschreiben_sperrt_monat(tmp_path):
    con = create_app(tmp_path / "t.db").state.con
    alt, vormonat = _monat(2), _monat(1)
    _, _, nr = _buchen(con, f"{alt}-05")
    _buchen(con, f"{vormonat}-03", partner="Vodafone")
    assert fs.moegliche_monate(con)[:2] == [vormonat, alt]
    with pytest.raises(bh.Fehler, match="abgelaufene Monate"):
        fs.festschreiben(con, HEUTE.isoformat()[:7])

    erg = fs.festschreiben(con, alt)
    con.commit()
    assert erg["anzahl"] == 3  # Telekom: Aufwand, Vorsteuer, Bank
    assert fs.festgeschrieben_bis(con) == alt
    assert fs.moegliche_monate(con) == [vormonat]
    with pytest.raises(bh.Fehler, match="bereits festgeschrieben"):
        fs.festschreiben(con, alt)

    # Nichts mehr in den Monat buchen, Festschreibung nicht zurücknehmbar
    with pytest.raises(sqlite3.IntegrityError, match="festgeschrieben"):
        con.execute("INSERT INTO buchungen (buchungsnr, vorschlag_id, datum, belegnr, konto, text)"
                    " VALUES (99, 1, ?, 'X', '6805', 'x')", (f"{alt}-10",))
    with pytest.raises(sqlite3.IntegrityError, match="nicht zurückgenommen"):
        con.execute("DELETE FROM festschreibungen")
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("UPDATE festschreibungen SET bis_monat='2000-01'")

    # Storno einer festgeschriebenen Buchung landet im laufenden Monat
    neu = bh.stornieren(con, nr)
    con.commit()
    assert {r[0] for r in con.execute("SELECT datum FROM buchungen WHERE buchungsnr=?", (neu,))} == {HEUTE.isoformat()}
    # Neu freigeben ebenfalls mit heutigem Datum, mit Hinweis
    v = [v for v in bh.offene_vorschlaege(con) if v["partner"] == "Telekom"][0]
    assert v["buchungsdatum"] == HEUTE.isoformat() and "festgeschrieben" in v["hinweise"][0]
    nr3 = bh.freigeben(con, v["id"])
    con.commit()
    assert con.execute("SELECT DISTINCT datum FROM buchungen WHERE buchungsnr=?", (nr3,)).fetchone()[0] == HEUTE.isoformat()
    assert fs.protokoll(con)[0]["unveraendert"]


def test_offene_vorschlaege_blockieren(tmp_path):
    con = create_app(tmp_path / "t.db").state.con
    _buchen(con, f"{_monat(1)}-05", freigeben=False)
    with pytest.raises(bh.Fehler, match="Prüfen & freigeben"):
        fs.festschreiben(con, _monat(1))
    assert len(fs.vorschau(con, _monat(1))["offen"]) == 1


def test_pruefsumme_erkennt_manipulation(tmp_path):
    con = create_app(tmp_path / "t.db").state.con
    _buchen(con, f"{_monat(2)}-05")
    fs.festschreiben(con, _monat(2))
    con.commit()
    con.execute("DROP TRIGGER buchungen_nicht_aendern")  # wie ein Eingriff von außen
    con.execute("UPDATE buchungen SET soll_cent = soll_cent + 1 WHERE soll_cent > 0")
    assert not fs.protokoll(con)[0]["unveraendert"]


def test_seite(tmp_path):
    app = create_app(tmp_path / "t.db")
    con, c = app.state.con, TestClient(app)
    _buchen(con, f"{_monat(2)}-05")
    r = c.get("/festschreibung")
    assert r.status_code == 200 and "noch nichts" in r.text and 'href="/festschreibung"' in r.text
    assert "nicht rückgängig" in c.post("/festschreibung", data={"monat": _monat(2)}).text
    assert fs.festgeschrieben_bis(con) == ""
    r = c.post("/festschreibung", data={"monat": _monat(2), "bestaetigt": "1"})
    assert "Festgeschrieben bis einschließlich" in r.text and "unverändert" in r.text
    j = c.get("/journal").text
    assert "festgeschrieben" in j
    assert "heutigem Datum" in c.post("/journal/1/stornieren").text
