"""KI-Knopf in der Dokumentansicht (29.11.2026): Frage zu genau einem Dokument."""
from app import ask
from app.db import connect


def _set(doc_id, **fields):
    with connect() as con:
        con.execute(f"UPDATE documents SET {', '.join(f'{k}=?' for k in fields)} WHERE id=?", (*fields.values(), doc_id))


def _ai_on(admin):
    admin.patch("/settings", json={"llm_enabled": True, "llm_url": "http://192.168.1.50:11434/v1", "llm_model": "m"})


def _fake(monkeypatch, answer="Du musst bis 15.12.2026 zahlen."):
    prompts = []

    def fake(prompt, timeout=180, purpose="tag"):
        prompts.append((prompt, purpose))
        return answer
    monkeypatch.setattr(ask, "_chat", fake)
    return prompts


def test_question_sees_only_this_document_and_its_facts(admin, monkeypatch):
    _ai_on(admin)
    i = admin.upload("Stadtwerke Beispielstadt Rechnung Bitte zahlen Sie 84,20 EUR bis 15.12.2026", "Stromrechnung").json()["id"]
    other = admin.upload("Ganz anderes Dokument Geheimwort Zebrafink", "Anderes").json()["id"]
    _set(i, sender="Stadtwerke Beispielstadt", amount=84.2, due_date="2026-12-15", due_note="Zahlungsziel",
         summary="Stromrechnung für November", doc_kind="rechnung")
    prompts = _fake(monkeypatch)
    r = admin.post(f"/documents/{i}/ask", json={"question": "Muss ich da noch was machen?"})
    assert r.status_code == 200, r.text
    assert r.json()["answer"] == "Du musst bis 15.12.2026 zahlen." and r.json()["lang"] == "de"
    (prompt, purpose), = prompts                     # genau ein Aufruf, keine Suchbegriffe
    assert purpose == "ask"
    assert "Bitte zahlen Sie 84,20 EUR bis 15.12.2026" in prompt
    assert "Frist: 15.12.2026 (Zahlungsziel)" in prompt and "Absender: Stadtwerke Beispielstadt" in prompt
    assert "Betrag: 84,20 €" in prompt and "Zusammenfassung: Stromrechnung für November" in prompt
    assert "Zebrafink" not in prompt
    assert other


def test_done_deadline_is_marked(admin, monkeypatch):
    _ai_on(admin)
    i = admin.upload("Rechnung zahlbar bis 01.11.2026", "Rechnung").json()["id"]
    _set(i, due_date="2026-11-01", due_done=1)
    prompts = _fake(monkeypatch)
    admin.post(f"/documents/{i}/ask", json={"question": "Was muss ich tun?"})
    assert "in Papigator als erledigt markiert" in prompts[0][0]


def test_english_question_gets_english_rule(admin, monkeypatch):
    _ai_on(admin)
    i = admin.upload("Rechnung über 10,00 EUR", "Rechnung").json()["id"]
    prompts = _fake(monkeypatch, "Nothing to do.")
    r = admin.post(f"/documents/{i}/ask", json={"question": "What do I have to do with this?", "lang": "en"}).json()
    assert r["lang"] == "en" and "Antworte auf Englisch" in prompts[0][0]


def test_long_document_keeps_start_and_matching_part(admin, monkeypatch):
    _ai_on(admin)
    text = "Vertrag Anfang Betreff " + "Füllwort " * 5000 + " Die Kündigungsfrist beträgt drei Monate. " + "Rest " * 3000
    i = admin.upload(text, "Langer Vertrag").json()["id"]
    prompts = _fake(monkeypatch)
    admin.post(f"/documents/{i}/ask", json={"question": "Wie lang ist die Kündigungsfrist?"})
    prompt = prompts[0][0]
    assert "Vertrag Anfang Betreff" in prompt and "Kündigungsfrist beträgt drei Monate" in prompt
    assert len(prompt) < ask.CONTEXT_CHARS + 4000
    assert "nur Anfang, passende Stellen und Schluss" in prompt


def test_long_document_finds_demand_deep_inside_for_generic_question(admin, monkeypatch):
    """„Muss ich etwas tun?“ hat keine Suchwörter – die Zahlungsaufforderung mitten im langen Text muss trotzdem mit."""
    _ai_on(admin)
    text = ("Kontoauszug Seite 1 " + "Buchung Füllwort " * 3000 + " Bitte überweisen Sie den Rückstand von 120,00 EUR "
            "spätestens bis 10.01.2027. " + "Buchung Füllwort " * 3000 + " Schlusszeile Mit freundlichen Grüßen")
    i = admin.upload(text, "Langer Auszug").json()["id"]
    prompts = _fake(monkeypatch)
    r = admin.post(f"/documents/{i}/ask", json={"question": "Muss ich etwas tun?"}).json()
    prompt = prompts[0][0]
    assert "120,00 EUR spätestens bis 10.01.2027" in prompt
    assert "Schlusszeile Mit freundlichen Grüßen" in prompt and "Kontoauszug Seite 1" in prompt
    assert r["partial"] is True


def test_short_document_is_not_partial(admin, monkeypatch):
    _ai_on(admin)
    i = admin.upload("Kurzer Brief", "Kurz").json()["id"]
    prompts = _fake(monkeypatch)
    assert admin.post(f"/documents/{i}/ask", json={"question": "Muss ich etwas tun?"}).json()["partial"] is False
    assert "nur Anfang, passende Stellen" not in prompts[0][0]


def test_rights_like_opening_the_document(admin, sam, monkeypatch):
    _ai_on(admin)
    i = admin.upload("Privat Rechnung", "Privat").json()["id"]
    prompts = _fake(monkeypatch)
    assert sam.post(f"/documents/{i}/ask", json={"question": "Muss ich was tun?"}).status_code == 404
    assert admin.post("/documents/999999/ask", json={"question": "Muss ich was tun?"}).status_code == 404
    assert not prompts
    assert admin.post(f"/documents/{i}/ask", json={"question": "a"}).status_code == 400
    assert admin.post(f"/documents/{i}/ask", json={"question": "x" * 1001}).status_code == 400


def test_partner_may_ask_shared_document(admin, sam, monkeypatch):
    _ai_on(admin)
    admin.put("/shares", json={"user_id": sam.id, "can_edit": False})
    i = admin.upload("Gemeinsame Rechnung", "Gemeinsam").json()["id"]
    _fake(monkeypatch, "Nichts zu tun.")
    r = sam.post(f"/documents/{i}/ask", json={"question": "Muss ich was tun?"})
    assert r.status_code == 200 and r.json()["answer"] == "Nichts zu tun."


def test_ai_off_and_empty_text(admin, monkeypatch):
    i = admin.upload("Rechnung", "Rechnung").json()["id"]
    prompts = _fake(monkeypatch)
    r = admin.post(f"/documents/{i}/ask", json={"question": "Muss ich was tun?"}).json()
    assert r["error"] and "ausgeschaltet" in r["answer"]
    _ai_on(admin)
    _set(i, text="")
    r = admin.post(f"/documents/{i}/ask", json={"question": "Muss ich was tun?"}).json()
    assert r["error"] and "keinen Text" in r["answer"]
    assert not prompts


def test_unreachable_ai(admin, monkeypatch):
    _ai_on(admin)
    i = admin.upload("Rechnung", "Rechnung").json()["id"]

    def boom(prompt, timeout=180, purpose="tag"):
        raise OSError("weg")
    monkeypatch.setattr(ask, "_chat", boom)
    r = admin.post(f"/documents/{i}/ask", json={"question": "Muss ich was tun?"}).json()
    assert r["error"] and "nicht erreichbar" in r["answer"]
