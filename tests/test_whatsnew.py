"""Willkommen/„Was ist neu“: neue Konten sehen die Tour, danach nichts bis zur nächsten Ausgabe; bestehende Konten beim
Einführen die Neuerungen; App-Karten nur in der App; in der Demo nur die Tour."""
from app import whatsnew


def test_tour_then_nothing(admin, sam):
    w = admin.get("/whatsnew").json()
    assert w["mode"] == "tour" and len(w["cards"]) == len(whatsnew.TOUR)
    assert all(c["title"] and c["text"] and c["anim"] for c in w["cards"])
    assert admin.post("/whatsnew/seen").status_code == 204
    assert admin.get("/whatsnew").json()["mode"] is None
    assert sam.get("/whatsnew").json()["mode"] == "tour"          # pro Konto, nicht global
    # auf Wunsch (Einstellungen) trotzdem
    again = admin.get("/whatsnew?show=news&client=web").json()
    assert again["mode"] == "news" and again["label"]
    assert admin.get("/whatsnew?show=tour").json()["mode"] == "tour"


def test_existing_accounts_get_news_and_app_only_cards(admin):
    from app.db import connect, init_db
    with connect() as con:
        con.execute("DROP TABLE whatsnew_seen")
    init_db()                                                   # wie beim Update: Konto gab es schon
    web = admin.get("/whatsnew?client=web").json()
    ios = admin.get("/whatsnew?client=ios&lang=en").json()
    assert web["mode"] == ios["mode"] == "news"
    # reine App-Karten (hier „Suchen im PDF“) nur in der App, reine Web-Karten (Trennblatt) nur im Web
    assert "Suchen im PDF" not in {c["title"] for c in web["cards"]} and "Search inside PDFs" in {c["title"] for c in ios["cards"]}
    assert "separator" in {c["anim"] for c in web["cards"]} and "separator" not in {c["anim"] for c in ios["cards"]}
    assert len(web["cards"]) <= 8 and len(ios["cards"]) <= 8                # neueste zuerst, höchstens 8
    assert ios["cards"][0]["title"] != web["cards"][0]["title"]   # englisch
    admin.post("/whatsnew/seen")
    assert admin.get("/whatsnew?client=ios").json()["mode"] is None


def test_news_includes_everything_since_last_seen(admin, monkeypatch):
    admin.post("/whatsnew/seen")
    newer = {"id": "2999-01-01", "label": {"de": "Neu", "en": "New"},
             "cards": [{"anim": "x", "de": ("Neu", "Neu."), "en": ("New", "New.")}]}
    monkeypatch.setattr(whatsnew, "RELEASES", [newer] + whatsnew.RELEASES)
    monkeypatch.setattr(whatsnew, "LATEST", newer["id"])
    w = admin.get("/whatsnew").json()
    assert w["mode"] == "news" and [c["anim"] for c in w["cards"]] == ["x"]


def test_edit_pages_card_reaches_app_after_web_release(admin):
    """Wer die Web-Ausgabe 2026-12-08 schon gesehen hat, bekommt „Seiten bearbeiten“ noch in der App – im Web nur Neueres."""
    from app.db import connect
    admin.post("/whatsnew/seen")
    with connect() as con:
        con.execute("UPDATE whatsnew_seen SET seen='2026-12-08'")
    ios = admin.get("/whatsnew?client=ios").json()
    assert ios["mode"] == "news" and [c["title"] for c in ios["cards"]] == [
        "Die Stelle im Brief", "Eine Suche für alles", "Scannen und weiter", "Nur, was neu ist", "Lange drücken",
        "Suchen im PDF", "Code bei der Anmeldung", "Notizen mit Format"]                     # höchstens 8, die ältesten fallen weg
    # … die App 1.0.6 kennt die neue Suche nicht und bekommt dafür noch „Seiten bearbeiten“
    older = admin.get("/whatsnew?client=ios", headers={"User-Agent": "Papigator/82 CFNetwork/1 Darwin/1"}).json()
    assert [c["title"] for c in older["cards"]] == [
        "Scannen und weiter", "Nur, was neu ist", "Lange drücken", "Suchen im PDF", "Code bei der Anmeldung", "Notizen mit Format", "Seiten bearbeiten"]
    # Web: nur die neue Web-Ausgabe 2026-12-14 (Trennblatt usw.), die App-Karte nicht
    web = [c["title"] for c in admin.get("/whatsnew?client=web").json()["cards"]]
    assert "Seiten bearbeiten" not in web and web[0] == "Stapel auf einmal scannen"
    # „Was ist neu?“ auf Wunsch: im Web die neueste Ausgabe mit Web-Karten, in der App die App-Karte
    assert admin.get("/whatsnew?client=web&show=news").json()["cards"]
    assert admin.get("/whatsnew?client=ios&show=news").json()["cards"][0]["title"] == "Die Stelle im Brief"


def test_demo_only_tour(admin, monkeypatch):
    from app import config
    from app.db import connect
    monkeypatch.setattr(config, "DEMO", True)
    assert admin.get("/whatsnew").json()["mode"] == "tour"
    assert admin.post("/whatsnew/seen").status_code == 204
    with connect() as con:
        con.execute("UPDATE whatsnew_seen SET seen='0'")
    assert admin.get("/whatsnew").json()["mode"] is None


def test_every_card_has_its_animation():
    """Jede Karte nutzt ein Bild, das ihr Client kennt (14.12.2026) – sonst zeigt er nur den Alligator.
    Web: Schlüssel in WN_ILL (app.js). App: `case "…"` in WhatsNewView.swift (nur im privaten Repo vorhanden)."""
    import re
    from pathlib import Path
    from app import whatsnew
    js = (Path(__file__).parent.parent / "app/static/app.js").read_text()
    block = js[js.index("const WN_ILL = {"):js.index("let wn = null")]
    web = set(re.findall(r"^  (\w+): \(\) =>", block, re.M))
    swift = Path(__file__).parent.parent.parent / "apps/ios/Papigator/Views/WhatsNewView.swift"
    ios = set(re.findall(r'case "(\w+)":', swift.read_text())) if swift.exists() else None
    cards = [c for r in whatsnew.RELEASES for c in r["cards"]] + whatsnew.TOUR
    for c in cards:
        if c.get("only") != "ios":
            assert c["anim"] in web, f"Web kennt „{c['anim']}“ nicht ({c['de'][0]})"
        if c.get("only") != "web" and ios is not None:
            assert c["anim"] in ios, f"App kennt „{c['anim']}“ nicht ({c['de'][0]})"


def test_older_apps_get_pictures_they_know(admin):
    """Ältere iPhone-Apps (Kennung „Papigator/<Build> CFNetwork/…“) bekommen für neue Bilder ein bekanntes Ersatzbild;
    neue Apps, das Web und Clients ohne erkennbaren Build das neue Bild."""
    def anims(ua, client="ios"):
        r = admin.get(f"/whatsnew?client={client}&show=news", headers={"User-Agent": ua} if ua else {})
        return [c["anim"] for c in r.json()["cards"]]
    # App 1.0.3 (Build 70) kennt die 1.0.4-Funktionen nicht: „Was ist neu?“ zeigt ihr die Ausgabe davor
    assert anims("Papigator/70 CFNetwork/3826.500.111.2.2 Darwin/25.0.0") == ["scan"]      # App 1.0.3
    assert anims("Papigator/71 CFNetwork/3826.500.111.2.2 Darwin/25.0.0") == ["scan"]
    assert anims("Papigator/72 CFNetwork/3826.500.111.2.2 Darwin/25.0.0") == ["pages"]
    assert anims("Papigator/74 CFNetwork/1 Darwin/1") == ["search", "twofactor", "notes"]   # App 1.0.4
    assert anims("Papigator/78 CFNetwork/1 Darwin/1") == ["search", "twofactor", "notes"]
    assert anims("Papigator/82 CFNetwork/1 Darwin/1") == ["scan", "today", "pages"]         # App 1.0.6 ab Build 79
    assert anims("Papigator/86 CFNetwork/1 Darwin/1") == ["scan", "today", "pages"]
    assert anims("Papigator/87 CFNetwork/1 Darwin/1") == ["search", "kinds"]                # App 1.0.7 ab Build 87
    assert anims(None) == ["search", "kinds"]
    # das Web bleibt unberührt, auch mit fremder Kennung
    assert anims("Papigator/70 CFNetwork/1 Darwin/1", client="web")[0] == "separator"
    # jeder Ersatz ist ein Bild, das es schon vorher gab
    old = {"scan", "search", "due", "money", "family", "calendar", "notes", "cancel", "warranty", "avatars", "appicon",
           "kinds", "pay", "connect", "ai", "lang", "mail"}
    assert all(fb in old for _, fb in whatsnew.IOS_ANIM_SINCE.values())


def test_app_104_edition_waits_for_the_update(admin):
    """App-Ausgabe 2026-12-15 (App 1.0.4): die Store-App 1.0.3 bekommt sie nicht und merkt sie nicht als gesehen;
    nach dem Update kommt sie. Das Web zeigt nichts."""
    from app.db import connect
    admin.post("/whatsnew/seen")
    with connect() as con:
        con.execute("UPDATE whatsnew_seen SET seen='2026-12-14'")
    old = admin.get("/whatsnew?client=ios", headers={"User-Agent": "Papigator/70 CFNetwork/1 Darwin/1"}).json()
    assert old["cards"] == []                                  # App zeigt bei leeren Karten nichts
    new = admin.get("/whatsnew?client=ios", headers={"User-Agent": "Papigator/74 CFNetwork/1 Darwin/1"}).json()
    assert new["mode"] == "news" and [c["anim"] for c in new["cards"]] == ["search", "twofactor", "notes"]
    assert admin.get("/whatsnew?client=web").json()["cards"] == []
    en = admin.get("/whatsnew?client=ios&lang=en", headers={"User-Agent": "Papigator/78 CFNetwork/1 Darwin/1"}).json()
    assert en["cards"][0]["title"] == "Search inside PDFs" and en["label"] == "December 2026"
