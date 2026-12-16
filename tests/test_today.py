"""Zusatzkarten für „Heute“ (app/today.py, 28.11.2026): Kündigen möglich, Steuerjahr, Briefkasten, vor einem Jahr,
Woche, Systemzustand (nur Admins) – nur aus sichtbaren Beständen. Alle Daten erfunden."""
from datetime import date

from app import today as todaymod
from app.auth import User
from app.db import connect

TODAY = date(2026, 11, 10)


def _set(i, **f):
    with connect() as con:
        con.execute(f"UPDATE documents SET {''.join(k + '=?, ' for k in f)}status='done' WHERE id=?", (*f.values(), i))


def _doc(api, title, **f):
    i = api.upload(f"{title} Text", title).json()["id"]
    _set(i, **f)
    return i


def _build(api, is_admin):
    with connect() as con:
        return todaymod.build(con, User(api.id, "x", "X", is_admin, False), TODAY)


def test_extras_cards(admin, sam):
    for y in (2023, 2024, 2025):    # Jahresvertrag, „bis 30.11. kündbar“ – fortgeschrieben auf 2026
        _doc(admin, f"Beitrag {y + 1}", sender="Lindwurm", amount=650.0, document_date=f"{y}-11-18", direction="out",
             recurring="jährlich", due_date=f"{y}-11-30", due_note="Kündigungsfrist", due_done=1)
    _doc(admin, "Schornsteinfeger", sender="Kehrbezirk", amount=120.0, document_date="2026-05-01", tax_35a=80.0)
    _doc(admin, "Spende", sender="Tierheim", amount=50.0, document_date="2026-03-01", doc_kind="spende")
    _doc(admin, "Eingeworfen", ext_pending=1, ext_from="Oma")
    _doc(admin, "Brief vom Vorjahr", sender="Stadtwerke", document_date="2025-11-15")
    err = _doc(admin, "Fehler-Scan")
    with connect() as con:
        con.execute("UPDATE documents SET status='error' WHERE id=?", (err,))
    x = _build(admin, True)
    c = x["cancel"][0]
    assert (c["sender"], c["date"], c["per_year"], c["in_days"]) == ("Lindwurm", "2026-11-30", 650.0, 20)
    assert x["tax"] == {"year": 2026, "craft_count": 1, "craft_labor": 80.0, "donation_count": 1, "donations": 50.0,
                        "package": True}
    assert x["inbox"]["count"] == 1 and x["inbox"]["from"] == ["Oma"]
    assert [d["title"] for d in x["year_ago"]] == ["Brief vom Vorjahr", "Beitrag 2026"]   # 15.11. und 18.11.2025
    assert x["week"]["new"] >= 7
    assert {"kind": "errors", "count": 1} in x["system"]
    # Sam sieht Alex' Bestand nicht – und keinen Systemzustand
    s = _build(sam, False)
    assert s["cancel"] == [] and s["tax"] is None and s["inbox"] is None and s["year_ago"] == [] and s["system"] == []


def test_tax_year_switches_in_august():
    assert todaymod.tax_year(date(2026, 7, 31)) == 2025 and todaymod.tax_year(date(2026, 8, 1)) == 2026


def test_endpoint(admin, client):
    r = admin.get("/today/extras")
    assert r.status_code == 200 and set(r.json()) == {"cancel", "tax", "inbox", "year_ago", "week", "system"}
    assert client.get("/today/extras").status_code == 401


def test_disk_warning_only_for_admins_and_new_apps(admin, sam, monkeypatch, tmp_path):
    """Wenig freier Speicher (15.12.2026): Karte „Systemzustand“ nur für Admins; iPhone-Apps vor Build 76 kennen `disk`
    nicht (sie zeigten „Dokumente mit Fehler“) und bekommen es nicht."""
    import shutil
    from collections import namedtuple
    Usage = namedtuple("Usage", "total used free")
    free = {"n": 1 * 1024 ** 3}
    monkeypatch.setattr(shutil, "disk_usage", lambda p: Usage(100 * 1024 ** 3, 0, free["n"]))
    x = _build(admin, True)
    disk = [p for p in x["system"] if p["kind"] == "disk"]
    assert disk and disk[0]["where"] == "data" and disk[0]["free_bytes"] == 1024 ** 3
    assert _build(sam, False)["system"] == []
    # genug frei (über 2 GB und über 5 %): keine Warnung
    free["n"] = 50 * 1024 ** 3
    assert not [p for p in _build(admin, True)["system"] if p["kind"] == "disk"]
    # unter 5 %, aber über 2 GB auf einer großen Platte: Warnung
    monkeypatch.setattr(shutil, "disk_usage", lambda p: Usage(1000 * 1024 ** 3, 0, 40 * 1024 ** 3))
    assert [p for p in _build(admin, True)["system"] if p["kind"] == "disk"]
    # Endpunkt: Web und neue App ja, alte App nein
    assert any(p["kind"] == "disk" for p in admin.get("/today/extras").json()["system"])
    new = admin.get("/today/extras", headers={"User-Agent": "Papigator/76 CFNetwork"}).json()["system"]
    old = admin.get("/today/extras", headers={"User-Agent": "Papigator/75 CFNetwork"}).json()["system"]
    assert any(p["kind"] == "disk" for p in new) and not any(p["kind"] == "disk" for p in old)


def test_disk_warning_backup_folder_on_other_disk(admin, monkeypatch, tmp_path):
    import os
    import shutil
    from collections import namedtuple
    from app import backup as backupmod
    Usage = namedtuple("Usage", "total used free")
    bdir = tmp_path / "sicherung"
    bdir.mkdir()
    monkeypatch.setattr(backupmod, "settings", lambda: {"dir": str(bdir), "last": None})
    real_stat = os.stat

    class FakeStat:
        def __init__(self, st, dev):
            self._st, self.st_dev = st, dev

        def __getattr__(self, k):
            return getattr(self._st, k)

    from pathlib import Path
    monkeypatch.setattr(Path, "stat", lambda self, **k: FakeStat(real_stat(self), 2 if str(self) == str(bdir) else 1))
    monkeypatch.setattr(shutil, "disk_usage", lambda p: Usage(100 * 1024 ** 3, 0,
                                                              1024 ** 3 if str(p) == str(bdir) else 50 * 1024 ** 3))
    disk = [p for p in _build(admin, True)["system"] if p["kind"] == "disk"]
    assert [p["where"] for p in disk] == ["backup"]
    # fehlender Sicherungsordner: keine Warnung, kein Fehler
    monkeypatch.setattr(backupmod, "settings", lambda: {"dir": str(tmp_path / "fehlt"), "last": None})
    assert not [p for p in _build(admin, True)["system"] if p["kind"] == "disk"]
