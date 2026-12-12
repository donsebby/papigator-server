# Changelog

## 2026.12.12

- Edit pages: rotate, delete or split a document into several (web and iOS app). Split-off parts are recognized
  again; the original goes to the trash
- Optional: remove blank pages (back sides of duplex scans) on arrival – Settings → AI recognition
- Removing pages (by hand or as blank pages) can be undone: “Bring back the original pages” in the page editor, for as
  long as the trash keeps documents
- Installed OCR languages show up in the settings without a restart
- Tag suggestions in any language: typing the start of an existing tag (“Insur” → “Insurance”) or leaving out accents
  (“Electricite” → “Électricité”) now asks “Did you mean …?” too (web and iOS app)
- Any OCR language: admins add one of the ~120 Tesseract languages in Settings → AI recognition. The server downloads
  the official file from GitHub only on that click, checks it against a built-in checksum and keeps it in the data
  folder, so it survives updates; downloaded languages can be removed again
- Retention periods and the tax package say that they follow German law
- OCR: French, Italian, Spanish and Dutch are included now (image and Proxmox installer). Choose them in the
  settings, e.g. `deu+eng+fra`; the settings list the installed languages and refuse missing ones, and a
  language that isn’t installed is skipped instead of making every OCR fail

## 2026.12.04.2

- Fix: every request failed with error 500 in fresh installs and images built on 4 December 2026 – a new
  `opentelemetry-api` (1.46.0) no longer fits FastAPI's built-in telemetry. It is now kept below 1.46

## 2026.12.04.1

- Tax package: new option “tax-relevant only” – tradesman services with a § 35a share, donation receipts and
  documents with “Steuer” in a tag name
- The “Tax year” card on Today downloads exactly that package for its year in one click (web; iOS app 1.0.2)
- The tax package form preselects the tax year (January to July the previous year, after that the current one)

## 2026.11.30.3

- The iOS app is on the App Store now: the “Get started” card on Today says so instead of linking to TestFlight

## 2026.11.30.2

- Web app: Settings mark themselves as fully loaded; a very quick change right after opening (e.g. the recognition
  language) could be overwritten by the values still loading

## 2026.11.30.1

- New: ask about a single document – the sparkle button in a document lets the AI answer from that document only
  (long documents: beginning, action items and end)
- New: history per document – who changed what and when (by hand, by the AI or by the system); only visible to those
  who can see the document, never in share links or exports
- New: sign in with your identity provider (OIDC, e.g. Pocket ID, Authentik, Keycloak): admins set it up under
  Settings, every account links itself once under Settings → Account & devices; accounts are never created
  automatically. The iOS app signs in through it as well (PKCE, one-time code with verifier)
- Possible typo when creating a new tag (“Did you mean …?”)
- “No” to a suggested person is remembered per account
- Weekly mail lists open refunds (without amounts)
- “To review” only counts documents you can edit (own ones, partners with write access)

## 2026.11.29.2

- Tags belong to each account's archive now: the same tag name in two archives is two tags, lists still show one
  entry per name (for shared archives), and nobody can learn tag or folder names of archives they cannot see. Tagging
  a partner's document creates the tag in the partner's archive. Existing data is converted once on start (checked:
  everyone sees exactly the same tags and folders as before)
- Proxmox/Debian install script: no locale warnings during installation

## 2026.11.29.1

- Proxmox VE script: picks the Debian 13 template for the host's CPU (it chose an arm64 template on x86 hosts, so
  the container did not start), prefers local-lvm/local-zfs, removes a container that fails to start

## 2026.11.28.2

- New: install script for Proxmox VE (`proxmox/papigator.sh` creates a Debian 13 container) and for plain Debian 13
  without Docker (`proxmox/install.sh`, run again to update) – see the README
- README: what a family server shares on purpose (display names, tag and folder names, backup retention)

## 2026.11.28.1

- Customize “Today” per account: hide any section, e.g. the emergency folder (web: Settings → Customize Today)
- New cards on “Today”: time to cancel (contracts whose notice period ends within 8 weeks, with the yearly cost),
  tax year (§ 35a labour costs, donations), drop box, a year ago, recently viewed, this week, and a system status
  for admins (only when something is wrong)
- Web app: drag a document onto another folder in the folder view; picking a tag from the suggestions adds it
  without Enter; “Overview” closes a document in one step after a double click; drop-down lists stay readable
  with a light theme on a dark Windows desktop

## 2026.11.27.1

- AppArmor profile for the add-on (higher security rating)
- Deadlines as Home Assistant sensors: the calendar subscription link with `/summary.json` (see the documentation)
- Without AI: dates, senders and titles are taken from the text when they are unambiguous – otherwise left empty;
  tags that all recent letters from the same sender carry are added (once for existing documents, too); much
  faster with large archives
- The AI no longer overwrites fields you changed by hand
- Security fixes: hidden tags and folders reveal nothing, no tokens or search terms in the access log, mail
  certificates are checked, restoring a backup does not revive revoked sessions or links, size limits for TIFF and
  mail attachments
- The iPhone app also finds the add-on at homeassistant.local:8000
- Web app: keyboard support for cards and chips, Enter runs the main action in dialogs, clearer error messages,
  better layout on phones

## 2026.11.26.1

- Rebuilt web app: one field for searching and asking questions
- Pay by QR code (EPC/GiroCode, opt-in per account)
- Connect the iPhone/iPad app with a QR code from the web app
- Onboarding for new accounts, photo upload (JPEG/PNG/TIFF become PDFs), Paperless-ngx import
- English interface and English AI recognition (add-on option *language*)
- Weekly email digest (per account, needs SMTP in the settings)
- Document type, recipient and reference numbers for every document
- Emergency folder checklist: what belongs in it, what is already there, suggestions from your archive
- Worker fixes

## 2026.11.25.3

- The progress of filling in older documents only shows while the AI is reachable
- An unexpected error while filling in an older document no longer retries the same document in a loop

## 2026.11.25.2

- Document type, recipient and contract/customer/case numbers for every document, not only invoices – taken over
  only when they appear in the text; editable and filterable by type
- Existing documents are filled in quietly in the background while the AI is idle

## 2026.11.25.1

- Welcome tour on first start and "What's new" after updates (once per account)
- Notes on documents, calendar subscription for all open deadlines, cancellation letter helper
- Warranty reminders under "Coming up", profile pictures, update notice for admins
- Assign several deadlines at once, pages in the tile view, family view in the web app

## 2026.11.25

- Home Assistant backups stop the add-on for a moment, so the database copy is consistent; Papigator's own backup
  is off by default (a copy under `/share` would be readable via Samba)
- Inbox and backup folder must be subfolders, never `/share` itself
- Fixed server version per add-on version instead of `latest`
- The inbox no longer follows symbolic links

## 2026.11.24

- First version of the Home Assistant add-on
