# Changelog

## 2027.01.01

- "What's new" cards for the iPhone/iPad app 1.0.7
- Search results can show the passage itself: the server cuts the matching lines out of the original letter and marks
  the search words (used by the iPhone/iPad app 1.0.7). Scans without a text layer are read once on the first search
- Updated Python packages

## 2026.12.30

- "What's new" cards for the iPhone/iPad app 1.0.6
- Analyze again: if someone changed fields or tags by hand, you can now keep those changes – the AI only fills in the
  rest (before: it replaced everything without asking)
- Deadlines show the line of the letter they come from, so you can check them at a glance
- A sender you cleared by hand stays empty (before: it could be filled in again on servers without AI)
- Updated Python packages

## 2026.12.27

- Two-factor sign-in: turning it on signs out your other devices (they had signed in without a code). The device you
  turn it on with stays signed in
- Photos and scans from mail, upload boxes and the inbox folder are converted page by page – only one page is held in
  memory at a time (before: all pages together, up to about 900 MB). A single page may have at most 60 megapixels
- Refunds (GOÄ/GOZ doctor's bills): a statement that arrives by mail or through an upload box no longer marks an open
  refund as done by itself – anyone can send those. It stays under "Keep an eye on" until you tick it off. Statements
  you add yourself still close it automatically
- Debian/Proxmox installer: releases now carry the source package, the installer and a SHA256SUMS file. `install.sh`
  installs only if the download matches its checksum, and `papigator.sh` takes `install.sh` from the latest release
  instead of the main branch

## 2026.12.16

- Today: admins see a warning when the data or backup folder runs low on disk space (under 2 GB or 5 % free).
  iPhone apps before the next version don't get it
- Sign-in: wrong passwords no longer lock an account for everyone. Each device waits a little longer after every
  failed attempt (1, 2, 4 … minutes, at most an hour); devices that signed in before always get through, so nobody on
  the network can lock you out. Guessing from many addresses is still capped per account
- Password-protected share links: new links need at least 8 characters (existing links keep working). Wrong passwords
  slow down only that visitor instead of locking the link for the recipient
- Web app: a Content-Security-Policy blocks injected scripts (only the app's own scripts run, connections only
  to your server)
- Paperless-ngx import, checked against real exports from Paperless-ngx 3.6: for documents with several versions
  the newest one is imported (before: the oldest), document notes come along, and exports without files
  (`--data-only`) or packed with zstd get a clear message
- Restore: restoring a backup onto a freshly set up server no longer drops all share and mailbox links, calendar
  subscriptions, invitations and device sign-ins
- Folders and people: a private folder no longer shows up for other people when a person (shared between accounts)
  sits inside it. Before, the folder name could appear on their documents, in exports, filters and the clean-up list.
  Saving a document's tags now keeps people as people and never drops tags you can't see
- Updated dependencies: FastAPI 0.168.1, Uvicorn 0.58.0, PyYAML 6.0.5, markdown-it-py 4.4.0

## 2026.12.15

- “What's new” in the iPhone app 1.0.4: search inside PDFs, sign-in code and formatted notes. Older
  apps don't get these cards and see them after the update

## 2026.12.14

- Two-factor sign-in (optional, per account): Settings → Account & devices → turn on, scan the QR code with an
  authenticator app, confirm a code and note the ten recovery codes. Sign-in with a password then also asks for the
  code (web, and the iPhone app from 1.0.4). Wrong codes count like wrong passwords; admins can reset it for an
  account. Sign-in through an identity provider (OIDC) is not affected
- Cloud OCR (optional, off by default): an admin can additionally let Mistral OCR (EU) read scans without a text
  layer, with an own API key – helps with handwriting, tables and poor photos. Local OCR keeps running; uploads
  through mailbox links always stay local
- Separator sheet: print it under Settings → Scanner inbox, put it between documents and scan the whole stack at
  once – Papigator splits the scan at each sheet and removes the sheet (and its blank back). Tags from the inbox folder
  stay on every part. On by default; switch it off under Settings → AI & recognition
- PDF passwords: each account can save the passwords of its protected PDFs (payslips, insurance letters) under
  Settings → PDF passwords. Papigator opens such PDFs on arrival and stores them without a password. Saved encrypted,
  never shown again, never tried on uploads through mailbox links
- iPhone photos in HEIC format are accepted (web upload, scanner folder, mail)
- Notes support a little Markdown: **bold**, *italic*, `code`, links and “- ” lists
- iOS app: search inside a PDF (magnifier in the full-screen view, when the PDF has text)
- “What’s new” in the iOS app shows “Edit pages” (app 1.0.3); “What’s new?” in the settings shows the newest
  edition that has cards for the web or the app
- “What’s new” got new animations that match each card (separator sheet, two-factor code, locked PDF, photo to PDF,
  editing pages, history, checklist and more) instead of reusing the same few pictures; older iPhone apps get a
  picture they already know
- Security: the web app and API send `X-Content-Type-Options: nosniff`, `X-Frame-Options: SAMEORIGIN` and
  `Referrer-Policy: same-origin`. If two-factor secrets cannot be decrypted (backup restored with a different
  `PAPIGATOR_SECRET_KEY`), recovery codes still work instead of the sign-in failing
- Mail import: HTML mails are converted to text in a single pass with a size cap (some crafted mails could keep
  the server busy for a long time)
- Security review (December 2026), hardening throughout:
  - Changing your own password now needs the current one for admins too; an admin can no longer reset their own
    password or two-factor sign-in from the user list. Emergencies on the server: `python -m app.auth password
    <username>` and `python -m app.twofactor off <username>` (see README)
  - The setup token must have at least 16 characters while no account exists; sign-in answers take the same time
    for unknown names; cross-site protection and client-IP detection behind proxies are stricter
  - Sharing between accounts: read-only partners can no longer create folders in, or restore from the trash of,
    someone else's collection; history and person photos follow the same visibility rules as notes
  - Untrusted files: blank-page and separator detection render pages at a fixed size; temporary files no longer
    keep file handles open; the scanner folder never writes through symbolic links; date detection without AI
    stays fast on unusual text; new user names are checked for look-alike characters
  - Note for iPhone users: app versions up to 1.0.3 have no "current password" field for admins – until the next app
    update, admins change their own password in the web app
  - AI: the § 35a share is only taken when the amount appears in the document
  - The web app keeps recently viewed titles and the cancellation helper's address per account and clears them
    when signing out
  - Debian/Proxmox installer: the public share service gets no write access to the backups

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
