"""Content-Security-Policy der Web-App (15.12.2026): Kopfzeile vorhanden, Theme-Skript läuft, eingeschleuste Skripte
werden blockiert – und die Wache in conftest.py bemerkt es."""
import conftest


def test_csp_header_and_theme_script(page):
    r = page.request.get("/app/")
    csp = r.headers.get("content-security-policy", "")
    assert "script-src 'self' 'sha256-" in csp and "object-src 'none'" in csp and "frame-ancestors 'self'" in csp
    # Das Inline-Theme-Skript im <head> lief (es setzt data-theme vor dem ersten Zeichnen)
    assert page.evaluate("document.documentElement.dataset.theme") in ("system", "light", "dark")


def test_injected_inline_handler_is_blocked(page):
    page.evaluate("""() => { window.__pwned = false;
        const d = document.createElement('div');
        d.innerHTML = '<img src="/app/does-not-exist.png" onerror="window.__pwned = true">';
        document.body.appendChild(d); }""")
    page.wait_for_timeout(500)
    assert page.evaluate("window.__pwned") is False
    assert any("Content Security Policy" in e for e in conftest.CSP_ERRORS)
    conftest.CSP_ERRORS.clear()       # erwarteter Verstoß – die Wache soll hier nicht anschlagen
