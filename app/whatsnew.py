"""Willkommen und „Was ist neu“ (25.11.2026): animierte Karten in Web und App.

Beim ersten Start zeigt der Client eine kurze Tour, nach einem Update die Neuerungen – einmal pro Konto, nicht pro Gerät:
`whatsnew_seen.seen` ist die zuletzt gesehene Ausgabe (RELEASES[i]["id"]). Kein Eintrag = noch nie etwas gesehen → Tour;
Konten, die es beim Einführen schon gab, bekommen „0“ (kennen die App, die Neuerungen aber noch nicht).

Inhalte stehen nur hier. Für einen neuen Stand oben in RELEASES eine Ausgabe ergänzen (id: Datum, aufsteigend sortierbar).
`anim` wählt die Animation im Client (unbekannte zeigen ein schlichtes Bild), `only` beschränkt eine Karte auf "ios" oder
"web", `ios_since` auf iPhone-Apps ab diesem Build (Funktion, die ältere Apps nicht haben). In der Demo gibt es nur die Tour (Besucher sind jeden Tag neu).
"""
import re
from typing import Optional

from fastapi import APIRouter, Depends, Header

from . import config
from .auth import User, current_user
from .db import connect

router = APIRouter()

TOUR = [
    {"anim": "scan", "de": ("Füttere ihn", "Fotografiere Briefe mit der App oder lade PDFs hoch. Papigator liest sie, "
                                           "benennt sie und legt sie richtig ab."),
     "en": ("Feed him", "Snap letters with the app or upload PDFs. Papigator reads, names and files them for you.")},
    {"anim": "search", "de": ("Alles wiederfinden", "Suche in jedem Wort – oder frag einfach: „Wann läuft die "
                                                    "Kfz-Versicherung aus?“"),
     "en": ("Find anything", "Search every word – or just ask: “When does the car insurance run out?”")},
    {"anim": "due", "de": ("Keine Frist verpassen", "Zahlungsziele, Kündigungsfristen und Garantien landen von selbst "
                                                    "unter „Heute“."),
     "en": ("Never miss a deadline", "Due dates, notice periods and warranties show up under “Today” on their own.")},
    {"anim": "money", "de": ("Geld im Blick", "Kontoumsätze aus der Bank-CSV, Verträge, Abos und jährliche Kosten – "
                                              "mit Summen."),
     "en": ("Money at a glance", "Bank statements from CSV, contracts, subscriptions and yearly costs – with totals.")},
    {"anim": "family", "de": ("Gemeinsam ablegen", "Für die ganze Familie – jeder sieht, was er sehen soll. Auch Kinder "
                                                   "ohne eigenes Konto."),
     "en": ("File together", "For the whole family – everyone sees what they should. Even kids without an account.")},
]

# Neueste zuerst
RELEASES = [
    # App 1.0.7 ab Build 87: eigene App-Ausgabe; ältere Apps und das Web bekommen hier nichts
    {"id": "2027-01-01", "label": {"de": "Januar 2027", "en": "January 2027"}, "cards": [
        {"anim": "search", "only": "ios", "ios_since": 87,
         "de": ("Die Stelle im Brief", "Die Suche zeigt dir den Ausschnitt aus dem Brief, in dem dein Wort steht. Antippen "
                                       "öffnet den Brief genau dort."),
         "en": ("The spot in the letter", "Search shows you the part of the letter that contains your word. Tap it to open "
                "the letter right there.")},
        {"anim": "kinds", "only": "ios", "ios_since": 87,
         "de": ("Eine Suche für alles", "„Rechnungen aus 2026“ – ganze Sätze versteht jetzt auch die Suche unter „Dokumente“, "
                                        "zusammen mit deinen Filtern."),
         "en": ("One search everywhere", "“Invoices from 2026” – the search under “Documents” now understands whole sentences "
                "too, together with your filters.")},
    ]},
    # App 1.0.6 ab Build 79: eigene App-Ausgabe wie „2026-12-15“; ältere Apps und das Web bekommen hier nichts
    {"id": "2026-12-30", "label": {"de": "Dezember 2026", "en": "December 2026"}, "cards": [
        {"anim": "scan", "only": "ios", "ios_since": 79,
         "de": ("Scannen und weiter", "Du siehst sofort, wann dein Brief sicher abgelegt ist. Titel, Datum und Frist kommen "
                                      "von selbst dazu – du kannst gleich den nächsten scannen."),
         "en": ("Scan and move on", "You see right away when your letter is safely filed. Title, date and due date follow by "
                "themselves – you can scan the next one straight away.")},
        {"anim": "today", "only": "ios", "ios_since": 79,
         "de": ("Nur, was neu ist", "Ein Punkt zeigt Dokumente, die seit deinem letzten Besuch dazugekommen sind. Auch die Zahl "
                                    "an „Heute“ zählt nur noch Neues."),
         "en": ("Only what's new", "A dot marks documents added since your last visit. The number on “Today” now only counts "
                "what's new, too.")},
        {"anim": "pages", "only": "ios", "ios_since": 79,
         "de": ("Lange drücken", "Lange auf ein Dokument drücken: teilen, in den Kalender eintragen oder in den Papierkorb legen. "
                                 "In der Übersicht steht dort auch „Auswählen“ für mehrere."),
         "en": ("Touch and hold", "Touch and hold a document to share it, add it to your calendar or move it to the trash. In the "
                "overview you'll also find “Select” there, for several at once.")},
    ]},
    # App 1.0.4 seit 15.12.2026 im Store: eigene App-Ausgabe (wie „2026-12-13“). `ios_since`: ältere Apps (1.0.3) bekommen
    # die Karten nicht; steht sonst nichts an, zeigen sie nichts und merken nichts als gesehen – nach dem Update kommt sie.
    # Web bekommt hier keine Karte und zeigt nichts.
    {"id": "2026-12-15", "label": {"de": "Dezember 2026", "en": "December 2026"}, "cards": [
        {"anim": "search", "only": "ios", "ios_since": 73,
         "de": ("Suchen im PDF", "Dokument groß öffnen, oben auf die Lupe tippen und ein Wort eingeben – Papigator "
                                 "springt von Fundstelle zu Fundstelle."),
         "en": ("Search inside PDFs", "Open a document full screen, tap the magnifying glass at the top and type a word – "
                "Papigator jumps from match to match.")},
        {"anim": "twofactor", "only": "ios", "ios_since": 73,
         "de": ("Code bei der Anmeldung", "Hast du die Zwei-Faktor-Anmeldung eingeschaltet, fragt jetzt auch die App nach "
                                          "dem Code aus deiner Authentifizierungs-App."),
         "en": ("Sign-in code", "If you turned on two-factor sign-in, the app now also asks for the code from your "
                "authenticator app.")},
        {"anim": "notes", "only": "ios", "ios_since": 73,
         "de": ("Notizen mit Format", "Notizen zeigen **fett**, *kursiv*, Links und Listen jetzt auch in der App."),
         "en": ("Formatted notes", "Notes now show **bold**, *italic*, links and lists in the app too.")},
    ]},
    # Nur Web: die App-Karten stehen in „2026-12-15“ (erst nach App 1.0.4 im Store)
    {"id": "2026-12-14", "label": {"de": "Dezember 2026", "en": "December 2026"}, "cards": [
        {"anim": "separator", "only": "web", "de": ("Stapel auf einmal scannen", "Trennblatt ausdrucken (Einstellungen → "
                                               "Scanner-Eingang), zwischen die Briefe legen, alles in einem Rutsch scannen – "
                                               "Papigator teilt den Scan in einzelne Dokumente."),
         "en": ("Scan a whole stack", "Print a separator sheet (Settings → Scanner inbox), put it between the letters and "
                "scan everything at once – Papigator splits the scan into separate documents.")},
        {"anim": "twofactor", "only": "web", "de": ("Zwei-Faktor-Anmeldung", "Auf Wunsch fragt die Anmeldung zusätzlich nach "
                                                  "einem Code aus deiner Authentifizierungs-App – Einstellungen → Konto & Geräte."),
         "en": ("Two-factor sign-in", "If you like, signing in also asks for a code from your authenticator app – "
                "Settings → Account & devices.")},
        {"anim": "pdflock", "only": "web", "de": ("PDFs mit Passwort", "Lohnabrechnung mit Passwort? Hinterlege es einmal unter "
                                                "Einstellungen → PDF-Passwörter – Papigator öffnet solche PDFs dann selbst."),
         "en": ("PDFs with a password", "Payslip with a password? Save it once under Settings → PDF passwords – Papigator "
                "then opens such PDFs by itself.")},
        {"anim": "photo", "only": "web", "de": ("iPhone-Fotos und mehr in Notizen", "HEIC-Fotos vom iPhone lassen sich "
                                               "direkt hochladen. Notizen können **fett**, *kursiv*, Links und Listen."),
         "en": ("iPhone photos and richer notes", "HEIC photos from the iPhone upload directly. Notes can do **bold**, "
                "*italic*, links and lists.")},
    ]},
    # App 1.0.3 seit 13.12.2026 im Store: eigene Ausgabe, damit auch Konten, die „2026-12-08“ im Web schon gesehen
    # haben, die Karte in der App bekommen (gesehen wird pro Konto). Web bekommt hier keine Karte und zeigt nichts.
    {"id": "2026-12-13", "label": {"de": "Dezember 2026", "en": "December 2026"}, "cards": [
        {"anim": "pages", "only": "ios", "de": ("Seiten bearbeiten", "Seiten drehen, einzelne löschen oder einen Stapel "
                                               "Briefe in mehrere Dokumente teilen – im Dokument unter „Mehr“."),
         "en": ("Edit pages", "Rotate pages, delete single ones or split a stack of letters into several documents – "
                "under “More” in a document.")},
    ]},
    {"id": "2026-12-08", "label": {"de": "Dezember 2026", "en": "December 2026"}, "cards": [
        # Nur Web (Entscheidung 29.11.2026); die App-Karte steht in „2026-12-13“
        {"anim": "pages", "only": "web", "de": ("Seiten bearbeiten", "Seiten drehen, einzelne löschen oder einen Stapel Briefe in mehrere "
                                "Dokumente teilen – im Dokument unter „Seiten bearbeiten“."),
         "en": ("Edit pages", "Rotate pages, delete single ones or split a stack of letters into several documents – "
                "“Edit pages” in a document.")},
        {"anim": "blank", "only": "web", "de": ("Leere Rückseiten weg", "Wer beidseitig scannt: Admins schalten in den "
                                               "Einstellungen ein, dass leere Seiten beim Eingang verschwinden."),
         "en": ("No more blank backs", "Scanning both sides? Admins can turn on in Settings that blank pages are removed "
                "on arrival.")},
        {"anim": "ocrlang", "only": "web", "de": ("Texterkennung in jeder Sprache", "Polnisch, Türkisch, alte Fraktur … "
                                                 "Admins laden in den Einstellungen jede der rund 120 Sprachen mit einem Klick nach."),
         "en": ("Text recognition in any language", "Polish, Turkish, old German Fraktur … Admins add any of about 120 "
                "languages in Settings with one click.")},
    ]},
    {"id": "2026-12-04", "label": {"de": "Dezember 2026", "en": "December 2026"}, "cards": [
        {"anim": "taxpack", "only": "web", "de": ("Steuer-Paket mit einem Klick", "Auf der Karte „Steuerjahr“ unter „Heute“ lädt "
                                                "„Steuer-Paket“ alle steuerrelevanten Belege des Jahres: Handwerker, Spenden und "
                                                "alles mit „Steuer“ im Tag."),
         "en": ("Tax package in one click", "On the “Tax year” card under “Today”, “Tax package” downloads every "
                "tax-relevant receipt of the year: tradesmen, donations and anything with “Steuer” in a tag.")},
    ]},
    {"id": "2026-11-30", "label": {"de": "November 2026", "en": "November 2026"}, "cards": [
        {"anim": "askdoc", "de": ("Frag dieses Dokument", "Der Funkel-Knopf im Dokument fragt die KI – sie antwortet nur "
                                  "aus diesem einen Dokument."),
         "en": ("Ask this document", "The sparkle button in a document asks the AI – it answers from that one document "
                "only.")},
        {"anim": "history", "de": ("Verlauf am Dokument", "Wer hat wann Titel, Betrag, Frist oder Tags geändert? Der Verlauf "
                                 "am Dokument zeigt es."),
         "en": ("Document history", "Who changed the title, amount, deadline or tags, and when? The document's history "
                "shows it.")},
        {"anim": "sso", "only": "web", "de": ("Anmelden mit deinem Anmelde-Dienst", "Admins verbinden Pocket ID, "
                                                  "Authentik & Co. in den Einstellungen; jedes Konto verknüpft sich dort einmal."),
         "en": ("Sign in with your identity provider", "Admins connect Pocket ID, Authentik and the like in Settings; "
                "each account links itself there once.")},
    ]},
    {"id": "2026-11-28", "label": {"de": "November 2026", "en": "November 2026"}, "cards": [
        {"anim": "today", "de": ("Heute nach deinem Geschmack", "Neue Karten auf „Heute“: Kündigen möglich, Steuerjahr, vor einem "
                               "Jahr, zuletzt angesehen und deine Woche. Was du nicht brauchst, blendest du unter „Heute "
                               "anpassen“ aus."),
         "en": ("Today, your way", "New cards on “Today”: time to cancel, tax year, a year ago, recently viewed and your week. "
                "Hide what you don't need under “Customize Today”.")},
        {"anim": "drag", "only": "web", "de": ("Ziehen und ablegen", "In der Ordner-Ansicht ziehst du ein Dokument einfach "
                                                 "auf einen anderen Ordner."),
         "en": ("Drag and drop", "In the folder view, simply drag a document onto another folder.")},
    ]},
    {"id": "2026-11-27", "label": {"de": "November 2026", "en": "November 2026"}, "cards": [
        {"anim": "kinds", "de": ("Ordentlich auch ohne KI", "Ohne KI übernimmt Papigator Datum und Absender, wenn sie eindeutig "
                              "im Brief stehen, und Tags, die frühere Briefe desselben Absenders hatten."),
         "en": ("Tidy even without AI", "Without AI, Papigator takes the date and sender when the letter states them "
                "clearly, and the tags earlier letters from the same sender had.")},
        {"anim": "calendar", "only": "web", "de": ("Fristen in Home Assistant", "Das Kalender-Abo gibt es jetzt auch als Sensor: offene "
                                    "und überfällige Fristen auf deinem Dashboard."),
         "en": ("Deadlines in Home Assistant", "The calendar subscription now also works as a sensor: open and overdue "
                "deadlines on your dashboard.")},
    ]},
    {"id": "2026-11-26", "label": {"de": "November 2026", "en": "November 2026"}, "cards": [
        {"anim": "search", "only": "web", "de": ("Ein Feld für alles", "Die Web-App ist neu gebaut: Suchen und Fragen in "
                                                 "einem Feld, am Handy mit Leiste unten wie in der App."),
         "en": ("One field for everything", "The web app has been rebuilt: search and ask in one field, with a tab bar "
                "on phones just like the app.")},
        {"anim": "pay", "de": ("Bezahlen per QR", "Rechnungen mit IBAN zeigen einen GiroCode für deine Banking-App. "
                               "Einschalten in den Einstellungen – und Betrag mit dem Brief vergleichen."),
         "en": ("Pay by QR code", "Invoices with an IBAN show a GiroCode for your banking app. Turn it on in Settings – "
                "and check the amount against the letter.")},
        {"anim": "connect", "only": "ios", "de": ("Server leicht finden", "Im Heimnetz findet die Anmeldung deinen Papigator – "
                                                  "oder du scannst den QR-Code „App verbinden“ aus dem Web."),
         "en": ("Find your server easily", "On your home network, sign-in finds your Papigator – or scan the "
                "“Connect app” QR code from the web.")},
        {"anim": "qrconnect", "only": "web", "de": ("App verbinden", "Unter Einstellungen zeigt „App verbinden“ einen QR-Code. "
                                                  "Mit dem iPhone scannen – Adresse und Name sind schon eingetragen."),
         "en": ("Connect the app", "In Settings, “Connect app” shows a QR code. Scan it with your iPhone – address and "
                "name are filled in.")},
        {"anim": "ai", "only": "ios", "de": ("Sehen, was die KI tut", "„Heute“ zeigt, wie viele Dokumente die KI gerade "
                                             "liest und ergänzt."),
         "en": ("See what the AI is doing", "“Today” shows how many documents the AI is reading and filling in.")},
        {"anim": "photo", "only": "web", "de": ("Fotos statt Scanner", "Lade Fotos von Briefen hoch – mehrere Seiten werden "
                                               "ein PDF."),
         "en": ("Photos instead of a scanner", "Upload photos of letters – several pages become one PDF.")},
        {"anim": "import", "only": "web", "de": ("Umzug von Paperless", "Bring deinen Paperless-Export mit: Titel, Tags, "
                                                 "Absender und Text kommen mit (Einstellungen, nur Admins)."),
         "en": ("Moving from Paperless", "Bring your Paperless export: titles, tags, correspondents and text come along "
                "(Settings, admins only).")},
        {"anim": "checklist", "de": ("Checkliste für die Notfallmappe", "Die Notfallmappe zeigt, was hineingehört, was schon "
                                    "drin ist – und schlägt passende Dokumente aus deiner Ablage vor."),
         "en": ("Checklist for the emergency folder", "The emergency folder shows what belongs in it, what is already "
                "there – and suggests matching documents from your files.")},
        {"anim": "lang", "de": ("Papigator spricht Englisch", "App, Web und KI gibt es jetzt auch auf Englisch."),
         "en": ("Papigator speaks English", "The app, the web and the AI now speak English too.")},
        {"anim": "mail", "de": ("Die Woche per Mail", "Neue Dokumente und offene Fristen einmal pro Woche im Postfach – "
                                "ohne Beträge. Einschalten in den Einstellungen."),
         "en": ("Your week by email", "New documents and open deadlines in your inbox once a week – no amounts. Turn it "
                "on in Settings.")},
    ]},
    {"id": "2026-11-25.2", "label": {"de": "November 2026", "en": "November 2026"}, "cards": [
        {"anim": "kinds", "de": ("Jedes Dokument, nicht nur Rechnungen", "Papigator erkennt jetzt auch Art, Empfänger und "
                                 "Nummern – vom Zeugnis bis zum Befund. Filtern kannst du über „Art“."),
         "en": ("Every document, not just invoices", "Papigator now also recognizes the type, recipient and reference "
                "numbers – from school reports to medical reports. Filter by “Type”.")},
    ]},
    {"id": "2026-11-25", "label": {"de": "November 2026", "en": "November 2026"}, "cards": [
        {"anim": "notes", "de": ("Notizen am Dokument", "Schreib dazu, was wichtig ist – alle, die das Dokument sehen, "
                                                        "lesen mit."),
         "en": ("Notes on documents", "Jot down what matters – everyone who sees the document can read it.")},
        {"anim": "calendar", "de": ("Fristen im Kalender", "Abonniere alle offenen Fristen in deinem Kalender – sie "
                                                           "aktualisieren sich von selbst."),
         "en": ("Deadlines in your calendar", "Subscribe to all open deadlines in your calendar – they stay up to date.")},
        {"anim": "cancel", "de": ("Kündigungshelfer", "Ein Tipp beim Vertrag, und das Kündigungsschreiben ist fertig – "
                                                      "als PDF oder gleich abgelegt."),
         "en": ("Cancellation helper", "One tap on a contract and the cancellation letter is ready – as a PDF or filed.")},
        {"anim": "warranty", "de": ("Garantie im Blick", "Läuft eine Garantie in vier Wochen ab, erinnert „Im Blick“ "
                                                         "daran."),
         "en": ("Warranty on watch", "When a warranty ends in four weeks, “Coming up” reminds you.")},
        {"anim": "avatars", "de": ("Gesichter statt Buchstaben", "Profilbilder für dich und alle in der Familie – auch "
                                                                 "für Kinder ohne Konto."),
         "en": ("Faces, not letters", "Profile pictures for you and the whole family – kids without an account too.")},
        {"anim": "appicon", "only": "ios", "de": ("Dein App-Icon", "Unter Einstellungen → Darstellung: Alligator, "
                                                                   "Buchstabe, Stapel oder Ordner."),
         "en": ("Your app icon", "In Settings → Appearance: alligator, letter, stack or folder.")},
    ]},
]
LATEST = RELEASES[0]["id"]

# Bilder, die die iPhone-App erst ab einem Build kennt, mit Ersatz für ältere Apps (sonst zeigen die nur den Alligator).
# Ab Build 72 (14.12.2026) kennt die App die neuen Bilder. Ältere Apps erkennt der Server an der Kennung, die iOS von
# selbst mitschickt: „Papigator/<Build> CFNetwork/… Darwin/…“. Neue Bilder für die App hier eintragen.
IOS_ANIM_SINCE = {
    "separator": (72, "scan"), "twofactor": (72, "connect"), "pdflock": (72, "notes"), "photo": (72, "scan"),
    "pages": (72, "scan"), "askdoc": (72, "search"), "history": (72, "notes"), "today": (72, "due"),
    "checklist": (72, "warranty"),
}


def ios_build(user_agent: Optional[str]) -> Optional[int]:
    m = re.match(r"Papigator/(\d+)\b", user_agent or "")
    return int(m.group(1)) if m else None


def _anim(anim: str, client: str, build: Optional[int]) -> str:
    since = IOS_ANIM_SINCE.get(anim)
    if client == "ios" and since and build is not None and build < since[0]:
        return since[1]
    return anim


def _cards(items, client: str, lang: str, build: Optional[int] = None) -> list[dict]:
    out = []
    for c in items:
        if c.get("only") and c["only"] != client:
            continue
        if client == "ios" and build is not None and build < c.get("ios_since", 0):
            continue   # Funktion gibt es in dieser App noch nicht
        title, text = c.get(lang) or c["de"]
        out.append({"anim": _anim(c["anim"], client, build), "title": title, "text": text})
    return out


def _key(rid: Optional[str]) -> tuple:
    """„2026-11-25.10“ → (2026, 11, 25, 10): Zahlen vergleichen, nicht Text (sonst wäre .10 älter als .2)."""
    return tuple(int(n) for n in re.findall(r"\d+", rid or ""))


def _seen(con, uid: int) -> Optional[str]:
    r = con.execute("SELECT seen FROM whatsnew_seen WHERE user_id=?", (uid,)).fetchone()
    return r["seen"] if r else None


@router.get("/whatsnew")
def whatsnew(client: str = "web", lang: str = "de", show: Optional[str] = None,
             user_agent: Optional[str] = Header(None), user: User = Depends(current_user)):
    """Was der Client jetzt zeigen soll: mode "tour" | "news" | null (nichts). show=tour|news zeigt es auf Wunsch
    (Einstellungen → „Was ist neu“), auch wenn es schon gesehen wurde."""
    client = "ios" if client == "ios" else "web"
    lang = "en" if lang.lower().startswith("en") else "de"
    build = ios_build(user_agent) if client == "ios" else None
    if user.id == 0:
        return {"mode": None, "cards": [], "release": LATEST, "label": None}
    with connect() as con:
        seen = _seen(con, user.id)
    mode = show if show in ("tour", "news") else ("tour" if seen is None else ("news" if _key(seen) < _key(LATEST) else None))
    if config.DEMO and mode == "news" and show != "news":
        mode = None
    if mode == "tour":
        return {"mode": "tour", "cards": _cards(TOUR, client, lang, build), "release": LATEST, "label": None}
    if mode == "news":
        # auf Wunsch die neueste Ausgabe mit Karten für diesen Client (eine reine App-Ausgabe ließe das Web sonst leer),
        # sonst alles seit der zuletzt gesehenen
        if show == "news":
            rel = next(([r] for r in RELEASES if _cards(r["cards"], client, lang, build)), RELEASES[:1])
        else:
            rel = [r for r in RELEASES if _key(r["id"]) > _key(seen)] or RELEASES[:1]
        cards = [c for r in rel for c in _cards(r["cards"], client, lang, build)][:8]
        # Überschrift der neuesten Ausgabe, aus der dieser Client wirklich Karten bekommt (ältere Apps, Web)
        top = next((r for r in rel if _cards(r["cards"], client, lang, build)), rel[0])
        return {"mode": "news", "cards": cards, "release": LATEST, "label": top["label"][lang]}
    return {"mode": None, "cards": [], "release": LATEST, "label": None}


@router.post("/whatsnew/seen", status_code=204)
def whatsnew_seen(user: User = Depends(current_user)):
    """Tour oder Neuerungen gesehen (auch „Überspringen“) – kommt bis zur nächsten Ausgabe nicht wieder."""
    if user.id == 0:
        return
    with connect() as con:
        con.execute("INSERT INTO whatsnew_seen(user_id, seen) VALUES (?, ?) "
                    "ON CONFLICT(user_id) DO UPDATE SET seen=excluded.seen", (user.id, LATEST))
