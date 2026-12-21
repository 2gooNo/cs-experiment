# Засъя / Zasya: public issue map for Mongolia

Citizens photograph hazards (potholes, open manholes, trees blocking the sidewalk…) with the
mobile app, or on the website from a phone's browser; the photo is uploaded with its GPS location.
Everyone (including district and aimag officials, with no account) sees them on a map and in a
ranked list on the website.

**Reporting from the website** works only on a phone, as the app does it: the report window takes
the photo with the phone's camera there and then (no file picker, so nothing from the gallery or a
computer) and waits for a position accurate to 100 m. Everywhere else the website's *Report a
problem* button opens a window that says to report from a phone. For a photo sent with a website
sign-in, the server checks again that it comes from a phone's browser (its User-Agent, or
Chromium's `Sec-CH-UA-Mobile`) and that the position is accurate to `WEB_MAX_ACCURACY_M` (100 m):
`403 report_needs_phone`, `422 location_imprecise`. A browser can be made to say anything, so this
keeps out the ordinary computer and the rough position, not a determined person. The app's sign-in
(a bearer token) is not affected.

**The more people report the same problem, the higher it ranks.** When someone reports within
40 m of an existing issue, the app asks “is this the same?” and adds their photo to it instead of
creating a duplicate.

Reporting a problem and showing that it is fixed (in the app, with a photo taken at the place) and
liking (website or app) need an account with a confirmed email address; browsing and reporting a bad
photo or a whole post need none. Moderators sign in with personal
accounts. People can delete their own photos and their whole account, in the app and on the
website; sign-up asks them to agree to the terms of use and the privacy policy. See
[Accounts](#accounts) and, before publishing the app, [App Store](#app-store).

Every photo is checked before it is published, for free: a selfie rule refuses photos where a
face fills a large part of the picture (selfies, friends posing); faces of passers-by are blurred;
anyone can report a bad photo, or a whole post (fake, a duplicate, in the wrong place, offensive),
to the moderators, who decide whether to hide or delete it and can block accounts (reports never
take anything down by themselves). An issue becomes *Fixed* only once a photo taken at the place
(within 100 m) has been checked against the earlier ones by a moderator (or, if the operator turns
it on, by the AI for clear cases, which a moderator then confirms); a new report reopens it. An
optional, paid AI check (Claude) can additionally reject memes and anything that isn't a hazard,
and compare fix photos with the earlier photos for the moderators; it is off by default. See
[Photo moderation](#photo-moderation).

```
server/   Python API + SQLite + photo storage + accounts; also serves the website
          (standard library only; optional packages add photo moderation)
web/      Website: map, ranked list, filters, CSV export, sign-in / sign-up (to like), account
          page (email confirmation, password reset), privacy policy + terms of use, moderator page;
          Leaflet and the fonts are served from web/vendor and web/fonts (no CDN)
mobile/   Expo / React Native app: the same map, full screen, with the list in a bottom sheet,
          plus sign-in, camera + GPS reporting
```

## Run it

### 1. Server + website

**Windows (recommended)**: needs Python 3.10+ from python.org:

```bat
powershell -ExecutionPolicy Bypass -File server\setup.ps1
notepad server\config.env
start-server.cmd --create-moderator
start-server.cmd --seed-demo
```

`setup.ps1` (safe to re-run) creates `server\.venv`, installs `server\requirements.txt` (Claude SDK,
OpenCV, NumPy), downloads the face-detection model to `server\models\`, and creates
`server\config.env` from `config.env.example` (an existing one is never touched). In `config.env`, set
at least `ZASYA_PUBLIC_URL` (the address phones use to reach this computer, e.g.
`http://192.168.1.20:8000`; links in emails point there) and the `ZASYA_SMTP_*` settings for sending
confirmation and password-reset emails (see [Email](#email)). Without SMTP the server prints every
email in its window instead, which is enough to try things out. Before real users arrive, also set
`ZASYA_CONTACT_EMAIL` (the support address on the privacy, terms and support pages), fill in
`company.txt` ([Company details](#company-details-companytxt)) and set a map tile provider
(`ZASYA_TILE_URL`, see [Map tiles](#map-tiles)). The paid AI check stays off unless
you paste a Claude API key after `ANTHROPIC_API_KEY=` and set `ZASYA_AI_CHECK=on` (see
[Cost](#photo-moderation)). `--create-moderator` asks for a username, email and password and creates
the first moderator account. `--seed-demo` adds ~27 sample issues (shown with a "Demo" badge).

Open http://localhost:8000. Remove all data (including demo data and accounts) with
`start-server.cmd --reset`.

**Updating:** stop the running server first (Ctrl+C in its window), then start the new version. A
second server refuses to start on a port that is already in use ("Is Zasya already running?"). The
database is upgraded in place at start (new tables and columns only; nothing is deleted).

**Without setup / other systems:** `cd server && python server.py --seed-demo` runs on any Python
3.9+ with no packages at all. Photo moderation is then off, and the startup log says so; accounts,
email and everything else work. To enable photo moderation on macOS/Linux:
`python3 -m venv server/.venv && server/.venv/bin/pip install -r server/requirements.txt`,
download [the YuNet model](https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx)
into `server/models/` (SHA-256 `8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4`; the
server refuses any other file), copy `server/config.env.example` to `server/config.env` and fill it in.

When it starts, the server prints which photo protections and account settings are active:

```
Photo protections:
  AI photo check  OFF  off (paid per use); to use it set ZASYA_AI_CHECK=on and ANTHROPIC_API_KEY in server/config.env
  AI fix check    OFF  off: moderators review every fix photo
  Selfie rule     on   photos with a face over 8% of the picture's shorter side are refused
  Face blurring   on   YuNet face detector
  Photo cleanup   on   resized to max 1600 px, EXIF/GPS metadata removed
Accounts:
  Email           on   smtp.gmail.com:587 (STARTTLS), from Zasya <your.address@gmail.com>
  Public URL      on   http://192.168.1.20:8000 (the address in email links)
  Moderator page  on   http://localhost:8000/admin.html (1 moderator account)
Public pages and app:
  Contact email   on   support@zasya.mn
  Company         on   <COMPANY_NAME_EN from company.txt>
  Map tiles       on   https://tiles.stadiamaps.com/tiles/alidade_smooth/{z}/{x}/{y}{r}.png?api_key=…
```

Photos from before thumbnails get theirs in the background after the start (a line says how many).

### 2. Mobile app (needs Node.js 20+ and the Expo Go app on your phone)

```bash
cd mobile
npm install
npx expo install --fix            # aligns package versions with the installed Expo SDK
npx expo start
```

Scan the QR code with Expo Go. The phone must be on the same Wi-Fi as the computer running the
server; the app automatically talks to `http://<that computer>:8000`. The project targets Expo SDK 57;
if Expo Go later says the SDK is too old, run `npm install expo@latest && npx expo install --fix`.

That automatic address is for development only. **Store builds** (`eas build`, profiles in
`mobile/eas.json`) talk to `EXPO_PUBLIC_API_URL`, which must be the server's `https://` address:
`https://zasya.mn` in every profile. A build without it shows an error screen
instead of quietly trying `localhost`. Profiles: `development` (an iOS simulator build and an
Android APK, for trying a real build on your own machines), `preview` (internal distribution: an ad hoc iOS build for iPhones registered with
`npx eas-cli@latest device:create`, or an Android build) and `production` (the App Store, and
TestFlight: build with it, `submit`, then add testers in App Store Connect). EAS keeps the build number on its servers
(`appVersionSource: remote`) and raises it for every production build; raise `version` in
`mobile/app.json` yourself for each new App Store version (`mobile/app.json` has no `buildNumber` or
`versionCode`; `npx eas-cli@latest build:version:set` changes the number EAS keeps). A
development *client* (`developmentClient: true`) would need `npx expo install expo-dev-client` first.
To publish: `npx eas-cli@latest build -p ios --profile production`, then
`npx eas-cli@latest submit -p ios` (`eas-cli` is the name of Expo's command-line package). See
[App Store](#app-store).

### 3. Online (hosting)

To put the server on the internet cheaply, with HTTPS, a disk for the database and photos, and
daily backups: **[docs/DEPLOY-RAILWAY.md](docs/DEPLOY-RAILWAY.md)** (Railway, Hobby plan, about
US$5 a month to start). The repository's `Dockerfile` builds the server image: settings come from
environment variables there, not from `config.env`.

### Tests

```bat
server\.venv\Scripts\python.exe -m unittest discover -s server\tests -v
```

No network, API key or mail server needed: the AI check is tested against a local fake of the
Claude API, and emails are captured instead of sent. `server/tests/test_auth.py` (accounts),
`server/tests/test_likes.py` (likes), `server/tests/test_store.py` (account deletion, terms, the
reviewer account, deleting one's own photos, blocking, the word filter) and
`server/tests/test_speed.py` (thumbnails, the issue list, gzip, caching), `server/tests/test_search.py`
(the list search: any letter case, Cyrillic included, with the other filters and blocks) and
`server/tests/test_hosting.py` (running behind a hosting platform's proxy, `/healthz`, backups, email
over HTTPS, the container's start), `server/tests/test_fixes.py` ("it's fixed" with a photo: the checks
and limits, the Fixes queue, approve, reject, restore and reopen, retired tags, strict JSON) and
`server/tests/test_post_reports.py` (*Report post* and the Reported posts queue) and
`server/tests/test_areas.py` (the aimag and district of a place, and correcting older issues) need
only the standard library, so they also run with a plain
`python -m unittest discover -s server\tests -p test_auth.py` (and `-p test_likes.py` and so on;
without OpenCV the thumbnail tests check the fallback and skip the rest).
Tests only ever use temp data. If `server\data\zasya.db` exists, a copy of it is upgraded to check
that the issue list stays exactly as it was (`test_speed.py`, `test_moderation.py`). To also check
that its likes, like counts and rankings come through unchanged, set
`ZASYA_TEST_REAL_DB=server\data\zasya.db` for one run. The database itself is only ever copied, so the
server may keep running.
`server/tests/test_rules_parity.py` runs the website's and the app's copies of the account input rules
with Node.js and checks that they give the same answers as the server, for every Unicode character
(skipped when Node.js isn't installed). `server/tests/test_strings.py` checks that no file people read
has an em dash and that the score is never called "ач холбогдол"; its second part loads the website's
and the app's strings with Node.js and checks that the texts they share (the 10 tags, "How it works",
the fix photo and *Report post* texts) are the same word for word, and that Mongolian and English
have the same keys (that part is skipped when Node.js isn't installed).

## Company details: `company.txt`

`company.txt` in the repository root names the company that runs Zasya: its legal name (Mongolian
and English), state registration number, registered address and phone. The privacy policy, the
terms and the support page show it (from `/api/meta`'s `company`), and it must be the same company
as the App Store seller (the organization you enrolled with in the Apple Developer Program). It is
public, so it is committed and built into the server image; edit it, commit and push, and Railway
deploys it. `KEY=VALUE` lines; only whole lines starting with `#` are comments, so an address may
contain `#`. The phone is optional: without one the pages leave its row out (the other fields
are needed, and the startup log warns while one is empty). `ZASYA_COMPANY` may point to another
file (tests). The support email stays `ZASYA_CONTACT_EMAIL`.

## Configuration: `server/config.env`

`KEY=VALUE` lines; see `server/config.env.example`. The file holds secrets and is gitignored.
Restart the server after a change. Real environment variables override the file.

| Key | Default | |
|---|---|---|
| `ZASYA_PUBLIC_URL` | *(empty = `http://localhost:<port>`)* | The site's address, used for links in emails. Never taken from requests. Set it: the startup log warns while it is empty. |
| `ZASYA_GOOGLE_CLIENT_ID` / `ZASYA_GOOGLE_CLIENT_SECRET` | *(empty = off)* | *Continue with Google* on the website and in the Android app (see *Accounts*). A Google Cloud OAuth client of type *Web application* whose redirect URI is `<ZASYA_PUBLIC_URL>/api/auth/google/callback`; steps in `config.env.example`. |
| `ZASYA_SMTP_HOST` | *(empty = DEV mode)* | Mail server for confirmation and password-reset emails. Empty: emails are printed in the server window. Set but with another `ZASYA_SMTP_*` value wrong: nothing is sent *or printed*, and the startup log warns. |
| `ZASYA_SMTP_PORT` | `587` (`465` with `ssl`) | |
| `ZASYA_SMTP_SECURITY` | `starttls` | `starttls` or `ssl`. The connection is always encrypted and the certificate checked. |
| `ZASYA_SMTP_USER` / `ZASYA_SMTP_PASSWORD` | *(empty)* | Mail account. Use an app-specific password, never the mailbox's main password. |
| `ZASYA_SMTP_FROM` | `ZASYA_SMTP_USER` | Sender, e.g. `Zasya <no-reply@zasya.mn>`. |
| `ZASYA_COOKIE_SECURE` | `auto` | Website session cookie (public site and moderator page): `auto` = Secure when the request came over HTTPS through a trusted proxy; `on` = always; `off` = never. A Secure cookie is named `__Host-zasya_session`. |
| `ZASYA_CLOSE_FACE_RATIO` | `0.08` | Selfie rule (free): refuse photos with a face at least this share of the picture's shorter side (~2.5 m or closer). `0` = off. |
| `ZASYA_AI_CHECK` | `off` | `on` turns on the paid AI check (needs `ANTHROPIC_API_KEY`). A key alone never turns it on. It also compares every fix photo with the earlier photos of its issue (up to 4 images per check), in the background, and shows the verdict to the moderators. |
| `ZASYA_AI_FIX_AUTO` | `off` | With `ZASYA_AI_CHECK=on` only: `on` lets the AI approve a fix photo without waiting for a moderator when all of these hold: verdict *fixed* with at least 90% confidence, taken within 50 m even allowing for the phone's GPS accuracy (sent by the app; a fix photo without it, or sent from exactly the issue's or a report's published coordinates, is left to the moderators), the issue still open and shown, nobody reported the problem again after the photo, and the sender's account is at least 7 days old, not banned, not App Review's, had no fix photo rejected in 30 days and fewer than 3 AI approvals in 24 hours. The issue then shows *Fixed*, but the after photo stays hidden until a moderator confirms it (*Fixes* tab), and a moderator can still reject it, which reopens the issue. Not in `/api/meta`. |
| `ANTHROPIC_API_KEY` | *(empty)* | Claude API key, only used when `ZASYA_AI_CHECK=on`. |
| `ZASYA_AI_MODEL` | `claude-opus-5` | Model for the AI check. |
| `ZASYA_TRUSTED_PROXIES` | *(empty)* | Behind a reverse proxy only: its IP(s), e.g. `127.0.0.1`. `*` = whatever connects is the proxy, for a hosting platform such as Railway whose proxy is the only way in; never when clients can connect directly (the startup log shows a `NOTE`). The client is the right-most `X-Forwarded-For` address that isn't a listed network (`*, 100.64.0.0/10` skips Railway's internal hops), unless `ZASYA_CLIENT_IP_HEADER` names it. See [Hosting](#known-limitations--before-going-live). |
| `ZASYA_CLIENT_IP_HEADER` | *(empty)* | A header in which the trusted proxy always puts the client's address, e.g. `X-Real-IP` on Railway (which can add hops of its own after the client in `X-Forwarded-For`). Read before `X-Forwarded-For`, only from a trusted proxy. Never a header the proxy passes through from clients. |
| `ZASYA_RESEND_API_KEY` / `ZASYA_RESEND_FROM` | *(empty)* | Email through Resend's HTTPS API instead of SMTP (for hosts that block SMTP, like Railway's Hobby plan). The sender must be at a domain verified in Resend. Set this or `ZASYA_SMTP_HOST`, not both. See [Email](#email). |
| `ZASYA_BACKUP_KEEP` | `0` (off) | A daily copy of the database in `<data>/backups/zasya-YYYYMMDD.db`, made in the background while the server runs; this many are kept (`7` = a week). Never served over HTTP. One-off copy: `server.py --backup DIR`; put a copy back: `server.py --restore FILE` (saves the current database first; restart afterwards). |
| `ZASYA_PHOTO_SLOTS` | `3` | Uploaded photos decoded at the same time (memory: up to ~120 MB each for a 40 MP photo). `2` on a small (0.5 GB) server. |
| `ZASYA_RUN_AS` | *(empty)* | Set by the `Dockerfile` (`zasya`): started as root, the server gives the data folder to that user and continues as it. Nothing to set by hand. |
| `ZASYA_REQUIRE_VOLUME` | *(empty = off)* | Set by the `Dockerfile` (`1`): the server refuses to start (`ERROR: /data is not a volume...`) unless the data folder is a mounted volume, so the data can't silently end up inside the container, where the next deploy deletes it. `0` allows that for a throwaway test. |
| `ZASYA_CONTACT_EMAIL` | *(empty)* | Support address shown on the privacy, terms and support pages, in the website's About window and on the app's Account screen (`contact_email` in `/api/meta`). Empty or not an email address: those places ask the operator to set it, and the startup log says so. |
| `ZASYA_APP_STORE_URL` / `ZASYA_PLAY_STORE_URL` | *(empty)* | The app's App Store and Google Play pages (e.g. `https://apps.apple.com/app/id1234567890`), linked from the window the website's *Report a problem* button opens on a computer or tablet (`app_links: {ios, android}` in `/api/meta`). Empty or not `https://`: the window says the app is coming soon. Set them once the app is published; no code change needed. |
| `ZASYA_TILE_URL` | OpenStreetMap | Map tile address for the website and the app, e.g. `https://tiles.stadiamaps.com/tiles/alidade_smooth/{z}/{x}/{y}{r}.png?api_key=…`. Its host is the only image host the pages' CSP allows. `https://` only (the iOS app and an HTTPS site can't show `http://` tiles; plain `http` only for a tile server on `localhost`). Not a tile address, or `http://` elsewhere: ignored, with a startup `WARNING`. See [Map tiles](#map-tiles). |
| `ZASYA_TILE_ATTRIBUTION` | the OpenStreetMap credit | The credit shown on the map. Only text and `<a href="https://…">` links are kept; anything else is shown as text. |
| `ZASYA_BLOCKED_WORDS` | *(empty)* | Extra words that are never published, comma-separated (a word ending in `*` also matches longer words starting with it). A short built-in list of swear words and slurs always applies. A description or tag with one is refused (`422 text_rejected`); the person changes the text and sends again. |
| ~~`ZASYA_ADMIN_TOKEN`~~ | | **Retired.** Moderators have personal accounts now; the shared token is accepted nowhere. Delete the line; the startup log reminds you while it is still set. |
| ~~`ZASYA_FLAGS_TO_HIDE`~~ | | **Retired.** Reports no longer hide a photo after a number of them: moderators decide (see [Report photo](#photo-moderation)). Delete the line; the startup log reminds you while it is still set. |

## Accounts

| | Account needed? |
|---|---|
| Map, list, issue details, photos, CSV download | No |
| Report a photo or a post | No (per-install ID) |
| Show an issue is fixed (photo, in the app) | Yes, **with a confirmed email** |
| Like an issue | Yes, on the website or in the app, **with a confirmed email**, once per account |
| Report a problem / “I see it too” (upload a photo) | Yes, in the app, **with a confirmed email** |
| Delete one's own photo | Yes, the account that sent it (app or website) |
| Delete one's account | Yes, with its password (app: the round menu button → *Account*; website: the user menu). A banned account too, from the sign-in screen |
| Block someone (*Block sender* under a report) | Yes, any account (app or website) |
| Moderator page | Yes, an account with the moderator role, signed in with a **moderator session** (below) |

Likes given before liking needed an account (anonymous, once per device) **still count**, so no
issue lost its place in the ranking; nothing adds to them any more. Only accounts can add likes now.

**Flows.**

- **Sign up** (app, or *Sign in → Create account* on the website): username, email, password, and a
  tick for *I agree to the Terms of use and the Privacy policy* (the server refuses a sign-up without
  it, `400 terms_required`, and stores when the account agreed in `users.terms_accepted_at`). Accounts
  without that date (from before the terms, and those made on the command line, such as App Review's)
  are asked to agree once, in the app or on the website, before their first report or like: until
  then those answer `403 terms_required`, and `POST /api/auth/accept-terms` records the agreement. The
  server emails a link to `<ZASYA_PUBLIC_URL>/account.html#verify=…`; opening it confirms the address
  at once, with no password to type (see *Security design*). People can sign in before confirming, but reporting and
  liking then say “confirm your email first” (with *Send the email again*). **An account whose email
  isn't confirmed within 7 days is deleted** (with its sessions and links), which frees its username
  and email again; accounts with a confirmed email, moderators, banned accounts and accounts with
  reports are never deleted. This happens at startup and at each sign-up, with no timer.
- **Continue with Google** (website, and the Android app; not the iPhone app until Sign in with Apple
  is added, which the App Store asks for alongside it). Shown while `ZASYA_GOOGLE_CLIENT_ID` and
  `ZASYA_GOOGLE_CLIENT_SECRET` are set. The server runs the exchange with Google itself
  (`server/google_auth.py`: authorization code with PKCE, state and nonce; the ID token comes straight
  from Google's token endpoint over HTTPS, so no crypto library is needed). The app opens it in the
  phone's browser (`expo-web-browser`) and collects a ticket at `zasya://google`, which works only
  with the PKCE verifier the app made. A Google account already linked, or an account with the same
  email address, is signed in (linking it); an unconfirmed account with that address counts as
  confirmed from then on, and the password chosen at its sign-up stops working. Someone new picks a
  username and agrees to the terms, and gets an account with a confirmed email and **no password**:
  it is deleted with a confirmation instead of a password, and a password can be added with
  *Forgot password*.
- **Sign in** with the username or the email. The app keeps its session token only in the phone's
  secure storage (`expo-secure-store`); the website (public site and moderator page, one cookie for
  both) gets an HttpOnly cookie and keeps the CSRF token in memory only.
- **Forgot password** (app, the website's sign-in window, the moderator page or `/account.html`):
  a link to `/account.html#reset=…`, valid for 1 hour. Setting a new password signs the account out
  everywhere, lifts a login lock and counts as email confirmation.
- **Change password** (app, Account screen): needs the current password; other sessions are signed out.
- **Delete a photo one sent** (app and website, *Your report → Delete* in the issue): the photo, its
  thumbnail and its text are deleted for good. An issue left without photos is deleted with it; one
  left with hidden photos only disappears from the map (moderators still see it). The server lets
  the author delete a report that has been hidden as well (anyone else gets `404` for it), so
  hiding can't keep it stored against the author's will; the apps don't list hidden reports,
  so in practice those go with the account or on request. 60 deletions an hour per account.
- **Block someone** (app and website, *Block sender* under someone else's report): from then on the
  account sees nothing that person sent: their reports are left out of its issues, lists, map, CSV
  and duplicate check, and an issue only they reported disappears for it. (The app's *Download CSV*
  opens in the browser, without the app's sign-in, so that file still lists everyone.) The photo is
  also reported to the moderators (like *Report photo*). *Show blocked people again* (app: the round
  menu button → *Account*; website: the user menu) undoes all blocks. An author is an account, or for reports from before accounts the
  phone that sent them. Nobody is told they were blocked. 60 blocks an hour per account.
- **Delete the account** (app: the round menu button → *Account → Delete account*; website: user menu → *Delete account*),
  confirmed with the password (a wrong one counts towards the lockout, like a sign-in). In one
  transaction: the account, all its reports (photos and thumbnails are deleted from disk right
  after), its likes, sessions and email links; rejection records forget the account (their phone ID
  and network go after 24 hours as always). Its fix photos: waiting, rejected and reopened ones are
  deleted with their files; one only the AI approved (no moderator confirmed it) reopens its issue
  and is deleted; one a moderator approved stays without the account and without the photo, so the
  issue stays *Fixed* (without an after photo). Every issue it reported, liked or sent a fix photo
  for is recounted (issues left without photos are deleted). Deleted text is overwritten in the database file too (the database's write-ahead log is
  emptied in the background right after). Moderators can delete their own account the same way. A
  **banned** account can't sign in, but its owner can still delete it: after the “blocked by a
  moderator” answer, the sign-in screen offers *Delete this account* (username or email + password,
  with the same lockout as signing in).
- **Block an account** (moderator page, *Users* tab or *Ban reporter* on a photo): the account is
  signed out everywhere and can neither sign in, report nor like until unbanned (its earlier likes
  still count). Moderators can't be banned.

**Rules** (the same in the website, the app and the server; the server always checks again):
usernames 3–30 characters, starting with a letter or number, then letters, numbers, `.` `_` `-`
(Cyrillic is fine; `Бат` and `бат` are the same name), with no invisible letters (the Hangul
fillers) and no mixing of Latin, Greek and Cyrillic letters, so `аdmin` with a Cyrillic `а` can't
pass for `admin`. Email: at most 254 characters; before the `@` at most 64 letters, numbers and
``!#$%&'*+/=?^_`{|}~-``, with single dots between them (no quotes, spaces, commas, `<>`, `()`:
mail software reads `a,b@x.mn` or `x<y>z@x.mn` as other recipients than the address stored).
Passwords: 8–128 characters with at least one letter (any alphabet: Unicode category L, JavaScript
`\p{L}`) and one digit (`\p{Nd}`). Spaces and symbols are allowed but not needed. The same check
runs on all three sides.

**Security design.**

- **Passwords** are hashed with PBKDF2-HMAC-SHA256, 600,000 iterations, a 16-byte random salt per
  password (Python standard library, no extra package), stored as
  `pbkdf2_sha256$600000$<salt>$<hash>` and compared in constant time. Plain passwords are never
  stored, logged or returned. If the iteration count is raised later, older hashes are upgraded at the
  next sign-in. At most 4 hashes are computed at once, so a flood of sign-ins can't take every CPU.
- **Little account discovery.** Sign-in answers only “wrong username/email or password”, and a
  name without an account costs the same hashing time. *Forgot password* and *Send the email
  again* answer the same for every valid address, and all emails are sent in the background.
  Signing up with an email that already has an account gets the same answer as a new sign-up,
  and the owner is emailed instead (“someone tried to create an account with your address”, at
  most once a day). The username is then reserved for 7 days, exactly as long as a new,
  unconfirmed account would hold it, so signing up again with that username gets `409` either way
  (both paths also hash the password and write to the database alike). Signing in with the details
  just used can still tell the two apart (see
  [Known limitations](#known-limitations--before-going-live)). Usernames are public, so a taken
  username is simply refused.
- **The confirmation link works with one click.** The page it opens posts the token itself, so
  mail scanners that only open links confirm nothing. Anyone can sign up with somebody else's address
  and a password of their own; the email tells people who didn't sign up not to open the link. If
  the owner of the address opens it anyway, they can take the account over with *Forgot password*
  (the confirmed page says so), which sets their own password and signs everyone else out.
- **Lockout.** 5 wrong passwords in a row within 15 minutes lock the account for 1 hour
  (`423 account_locked` with `retry_after` in seconds). While locked, no password is checked and
  more attempts don't extend the lock. Names without an account lock the same way. A wrong current
  password in *Change password* counts too. The lock ends early with a
  password reset. The server machine itself is not exempt.
- **Per-network limits** (per IPv4 address or IPv6 /64): 20 failed sign-ins per 10 minutes, 10
  sign-ups per hour, 5 “send email” requests per hour, 20 email-link confirmations per 10 minutes;
  reports 30 per hour per network and per account; fix photos 10 per account per 24 hours (counted
  in the database, so a restart doesn't reset it) and 20 per network per hour; likes 120 taps (like or
  unlike) per hour per account; 60 deleted photos per hour per account; photo and post reports
  together 60 per network per hour (`429 rate_limited`). An account with **3 fix photos rejected in
  30 days** (as *not fixed*, *another place* or *inappropriate*; *unclear* doesn't count) can't send
  more until those are older (`403 fix_blocked`). **Per address**, each kind of email has its own
  budget: 3 confirmation emails and 3 password-reset emails an hour, 1 “someone tried to sign up
  with your address” a day. So sign-ups with someone's address can't use up the reset emails they
  need to get into an account someone locked on purpose.
- **Sessions** are random 256-bit tokens; the database stores only their SHA-256, and every sign-in
  makes a new one. Each session has a **scope**, fixed at sign-in:

  | Scope | Who | Carried as | Ends after |
  |---|---|---|---|
  | `app` | anyone, in the app | `Authorization: Bearer <token>` | 30 days unused or 90 days in any case |
  | `user` | a non-moderator on the website | cookie | 14 days unused or 30 days in any case |
  | `moderator` | a moderator on the website (public site or moderator page) | cookie | 2 hours unused or 12 hours in any case |

  The website's cookie is `zasya_session` with `HttpOnly; SameSite=Strict; Path=/` and `Max-Age` =
  the session's absolute lifetime (plus `Secure` over HTTPS, see `ZASYA_COOKIE_SECURE`, and then
  named `__Host-zasya_session`, which browsers accept only from this very host over HTTPS: no other
  subdomain or plain-HTTP page can plant a session). The public site and the moderator page share
  it (same origin). A request with two session cookies counts as signed out. A token only works the
  way it was issued (an app token is no cookie and vice versa). Signing out deletes the session (both,
  when a request carries a bearer token and the cookie); a password change or reset, a ban, becoming
  a moderator (`--make-moderator`) and losing the role end sessions, including a sign-in that was
  checking the old password at that very moment. Sessions from before scopes got one at the upgrade
  (app → `app`; a browser's → `moderator` if the account is a moderator, else `user`; their expiry
  stays as it was).
- **Moderator powers need a moderator session.** The moderator API accepts only a cookie session of
  scope `moderator` (2 h / 12 h, CSRF token) of an account that still has the role. Never an app
  token, even a moderator's (a lost phone or a leaked app token is not a 90-day moderator credential),
  and never a 30-day `user` session, even if its account became a moderator later
  (`403 not_moderator`): the new moderator signs in again.
- **CSRF.** Every POST that is signed in by the cookie must send the header `X-CSRF-Token` with the
  session's own random token (from the sign-in answer or `GET /api/auth/me`; the website keeps it in
  memory only), else `403 csrf_failed`. On top of that the cookie is `SameSite=Strict`, POST
  bodies must be JSON, and CORS preflights are never granted, so other websites can't post here.
  App requests with a bearer token need no CSRF token. Photo and post reports stay anonymous: they
  work with or without the cookie and its token (the session isn't read). Fix photos need an account,
  like reports.
- **Headers.** Every HTML page: `Content-Security-Policy: default-src 'self'; script-src 'self';
  style-src 'self' 'unsafe-inline'; font-src 'self'; img-src 'self' data: blob: <tile host>;
  connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'`
  (no inline scripts or event handlers anywhere; scripts, styles and fonts only from this server:
  Leaflet, its marker clusters and the fonts are in `web/vendor` and `web/fonts`, no CDN and no
  Google Fonts; images only from here and the host of `ZASYA_TILE_URL`, by default
  `https://*.tile.openstreetmap.org`), `X-Frame-Options: DENY`. The vendored Leaflet files keep their
  `integrity="sha384-…"` hashes. To upgrade Leaflet, put the new version in a new folder
  (`web/vendor/leaflet-<version>/`, files under one name never change: they are cached for a year)
  and change the paths and hashes in `index.html` and `embed.html`.
  Every response: `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`; only the map
  tiles send the site's address (origin only) to the tile host, as tile providers ask. `/api/auth/*`
  and `/api/admin/*` are `Cache-Control: no-store` and not readable by other websites (public data
  stays readable).
- **Email links** are built from `ZASYA_PUBLIC_URL`, never from the request's `Host` header (which
  anyone can fake to get a reset link to their own site mailed to a victim); so are the links in the
  CSV download. The token sits after `#`, so browsers never send it to a server or in a `Referer`,
  and it never reaches a log. Links are single-use, expire (confirmation 48 h, reset 1 h), are stored
  only as SHA-256, and a new link replaces the previous one. Emails go to exactly the stored address
  (the SMTP envelope is set from it, not from the `To` header).
- **Input** is validated in the website and the app for quick feedback and again on the server;
  all SQL uses parameters; everything people typed is escaped wherever it is shown. Report texts
  lose control characters (line breaks and tabs stay) and broken UTF-16 halves before anything else.
- **Privacy.** Public API answers, the map and the CSV never contain usernames, emails or account IDs,
  nor who liked an issue (only the count, and for the signed-in person their own `liked` and, on
  each photo, `mine`; such a personal answer is sent `Cache-Control: private, no-store`); moderators
  see the reporter's username. Nor do they say whether or how often a photo or a post was reported
  (*Report photo*, *Report post*): only the device's own `flagged_by_me`; the counts and reasons are
  for moderators only. Who sent a fix photo is never public (moderators see the username), and its
  exact position is kept only until a moderator (or the AI) decides; then it is rounded to ~100 m.
  Only the photo a moderator approved is shown, and only while the issue is *Fixed*.
  Unknown sign-in names are stored in the lockout table only as a hash. Failed-email log lines mask
  every address in them (`b***@gmail.com`).

### Email

Without `ZASYA_SMTP_HOST` the server is in **DEV mode**: each email is printed in the server window,
marked `[DEV EMAIL: SMTP not configured]`, with its link: copy it into a browser to confirm an
account while testing. Only then: with `ZASYA_SMTP_HOST` set and another setting wrong (e.g.
`ZASYA_SMTP_SECURITY=tls`, or no sender), **nothing is sent or printed**: the startup log shows
`Email  OFF  … NO email is sent` plus a `WARNING`, and each attempt is logged without its content, so
a typo never writes working reset links into a live server's log. For real users, configure SMTP:

**Gmail** (fine for a pilot; Gmail limits sending to about 500 emails a day):

1. Turn on 2-Step Verification for the Google account (Google Account → Security).
2. Google Account → Security → 2-Step Verification → **App passwords**: create one named “Zasya”.
   Google shows a 16-character password once.
3. In `server/config.env`:

   ```
   ZASYA_SMTP_HOST=smtp.gmail.com
   ZASYA_SMTP_PORT=587
   ZASYA_SMTP_SECURITY=starttls
   ZASYA_SMTP_USER=your.address@gmail.com
   ZASYA_SMTP_PASSWORD=<the 16-character app password>
   ZASYA_SMTP_FROM=Zasya <your.address@gmail.com>
   ```

4. Restart the server; the startup log shows `Email  on  smtp.gmail.com:587 (STARTTLS)`.

Use a separate mailbox for Zasya, and an **app password, never the mailbox's main password**: it can
be revoked on its own and can't be used to sign in to the account. Other providers (Microsoft 365,
Yandex, Mail.ru, a transactional email service such as Amazon SES, Postmark or Brevo) work the same
way with their SMTP host, port and credentials. With your own domain (e.g. `no-reply@zasya.mn`) set
up SPF and DKIM at the provider, or emails end up in spam. Failed sends are logged in the server
window (without the password); the person can ask for the email again.

**Resend (email over HTTPS)**: for hosts that block outgoing SMTP. Railway's Hobby plan does
(SMTP needs its Pro plan), so there Gmail's SMTP can't work. Resend sends through an HTTPS API
instead and has a free tier (3,000 emails a month, 100 a day). It needs a domain of your own
(e.g. `zasya.mn`): until one is verified, Resend only delivers to the address of your own Resend
account.

1. Sign up at resend.com. *Domains* → add your domain and put the DNS records it shows (SPF,
   DKIM) at your domain's DNS provider; wait until it says *Verified*.
2. *API Keys* → create one with *Sending access*. It is shown once.
3. Set (in `server/config.env`, or as variables on the host), and leave `ZASYA_SMTP_HOST` empty:

   ```
   ZASYA_RESEND_API_KEY=re_...
   ZASYA_RESEND_FROM=Zasya <no-reply@zasya.mn>
   ```

4. Restart; the startup log shows `Email  on  Resend (HTTPS API), from Zasya <no-reply@zasya.mn>`.

Failed sends are logged with Resend's reason (e.g. an unverified domain), without the key and with
every address masked.

### Moderator accounts (command line)

These run on the server machine, change the database and exit; they work while the server is running.
Passwords are typed (hidden), never given as command-line arguments.

```bat
start-server.cmd --create-moderator          :: asks for username, email and password; email counts as confirmed
start-server.cmd --make-moderator NAME       :: give an existing account the moderator role; signs it out everywhere
start-server.cmd --remove-moderator NAME     :: take it away; signs that account out everywhere
start-server.cmd --list-moderators
start-server.cmd --create-reviewer           :: App Store review account (see App Store); asks like --create-moderator
start-server.cmd --make-reviewer NAME        :: an existing ordinary account becomes the reviewer account
start-server.cmd --remove-reviewer NAME      :: an ordinary account again
```

### Keeping secrets secret

- **`server/config.env`** holds the SMTP password and the Claude API key. It is gitignored: never
  commit it, paste it into chats or show it in screenshots. Only `config.env.example` (no values)
  belongs in git.
- **Rotating the SMTP password:** create a new app password at the provider, put it in
  `config.env`, restart the server, then revoke the old one. Same for `ANTHROPIC_API_KEY` (Claude
  Console → API keys). Do it at once if the file may have leaked.
- **`server/data/zasya.db`** contains email addresses, password *hashes* and hashed session tokens.
  Back it up (`ZASYA_BACKUP_KEEP`, or `server.py --backup DIR`; copies go to `server/data/backups`,
  which is never served), but keep backups private. If a copy may have leaked: sign everyone out (stop the server,
  then run `server\.venv\Scripts\python.exe -c "import sqlite3; c = sqlite3.connect(r'server\data\zasya.db'); c.execute('DELETE FROM sessions'); c.commit()"`)
  and ask users to change their passwords.
- There is no server-wide signing key to rotate: sessions are random tokens looked up in the database.
- **`ZASYA_ADMIN_TOKEN` is retired**: delete it from `config.env`; it no longer opens anything. When a
  moderator leaves, run `--remove-moderator NAME` (signed out immediately).
- Serve the site over **HTTPS** before real use (see [Hosting](#known-limitations--before-going-live)):
  over plain HTTP, passwords and session tokens cross the network readable by anyone on the same Wi-Fi.

## Photo moderation

What happens to an upload (`POST /api/reports`), in order:

1. **Cheap checks first**: a signed-in account with a confirmed email that isn't blocked and has
   agreed to the terms, location inside Mongolia, rate limits (per network and per account), a block
   for phones, networks or accounts that had **5 photos rejected in the last 24 hours**, and the
   **word filter**: a description or tag with a word from the built-in list of swear words and slurs
   (English, and the Russian ones common in Mongolian) or from `ZASYA_BLOCKED_WORDS` is refused
   (`422 text_rejected`; whole words only, so ordinary words that contain one are fine). The app
   keeps the photo, and the person changes the text. Nothing expensive runs before these.
2. **Size guard**: the image size is read from the file header before decoding; anything over
   40 megapixels or 12,000 px per side is refused (`413 photo_too_large`, protects against
   decompression bombs). At most 3 photos are decoded at the same time (`503 busy` after waiting
   30 s), which caps the memory uploads can take.
3. **Cleanup**: the photo is decoded (turned upright using its EXIF orientation), resized to at
   most 1600 px on the long edge and saved as a fresh JPEG. **All EXIF metadata, including GPS, is
   dropped.** The original file is never stored.
4. **Selfie rule (free)**: the local face detector looks for a face that is big in the picture:
   at least `ZASYA_CLOSE_FACE_RATIO` (8 %) of its shorter side, i.e. someone about 2.5 m or closer
   facing the camera. Only confident detections count (score ≥ 0.85), so a face-like pattern can't
   get a real hazard refused. Such photos are rejected as *person is the main subject* before any
   AI call; passers-by further away are only blurred (step 6). Tested on a real portrait photo:
   a selfie and a waist-up "friend posing" shot were refused; the same person at 2.5 m and further,
   and photos without people, were accepted. It can't tell *who* is in a photo or catch trolling
   without a person in it: reports and moderators cover that.
5. **AI check (optional, paid, off by default)**: only with `ZASYA_AI_CHECK=on` and an API key.
   The cleaned photo goes to Claude (vision), which answers with a decision, a
   reason and the position of every face it can see. Rejected reasons:
   *person is the main subject* (selfies, portraits, friends posing), *screenshot or meme*,
   *inappropriate*, *too dark/blurry*, *not a hazard*. People in the background of a real hazard
   are fine. When unsure between accepting and "not a hazard", Claude is told to accept. The
   description and tags go along and are judged too (obscenity, insults, hate, threats, someone's
   personal details: `422 text_rejected`), so the check covers more than the word list can.
   A rejected photo is not stored at all. For moderators, the reason, time and rough place
   (rounded to ~100 m) are kept for 30 days; the phone ID, network (IP address) and account only for
   24 hours, for the rejection block. The app shows the reason and offers to retake the photo.
6. **Face blurring**: faces found by the local YuNet detector (and by Claude, when on) are pixelated and
   blurred (with a 30 % margin) so they can't be recognised. YuNet only sees faces of about
   10–300 px at a time, so it searches the photo at several sizes: shrunk (for a face filling the
   frame) and, when the upload is at least 1.5 times the stored size, at the upload's resolution
   (up to 3100 px) in tiles, for small faces in the background. The app shrinks photos to 2400 px
   before sending them, exactly 1.5 times, so this pass runs for its photos: a face 8 px tall in
   the stored photo is 12 px there. Automatic detection can still miss a face (turned away,
   covered, tiny); reports and moderators are the backstop.
7. The blurred JPEG is stored and published, with a **thumbnail** for lists (`<name>_t.jpg`, 360 px
   long edge, JPEG quality 72) made from that stored photo, so its faces are blurred too. A
   thumbnail that would be no smaller than its photo (tiny, flat pictures such as the demo seed's)
   isn't kept: the photo serves as its own. See [Speed](#speed).

Everything except step 5 is free and runs on your own server.

**Cost of the AI check.** The Claude API is paid per use (prepaid credits in the Claude Console; a
Claude.ai subscription does not include API use). One check sends one ≤1600 px image (~2,450
tokens) plus ~1,000 tokens of instructions and output schema, and gets a short answer with
low-effort thinking: roughly **2–4 US cents per photo** with `claude-opus-5` ($5 / $25 per million
input / output tokens), about $20–40 per 1,000 photos. Rejected uploads cost the same (photos the
free selfie rule refuses never reach it). Watch usage in the Claude Console. The notes below apply
only while the AI check is on.

**Server-side fallbacks** are enabled (`fallbacks: "default"`, beta `server-side-fallback-2026-07-01`):
if Claude Opus 5's safety filters decline a photo, the API automatically re-runs the check on
Anthropic's recommended fallback model within the same request. If every model declines (with or
without an explanation), the photo is treated as *inappropriate* and rejected.

**Fail-open.** If the Claude API can't be reached, times out, returns an error or an unreadable
answer, the photo is **published anyway** as *not AI-checked* (still resized, stripped and
face-blurred, by YuNet alone) and appears in the moderators' "Not AI-checked" tab. A Claude
outage never stops people from reporting hazards. Each request may take 30 s and is retried once,
but the whole check never takes more than 55 s (a long `Retry-After` from the API means: give up
now), so the app's 90 s upload timeout is never reached. Failures are logged with their request
IDs. Someone who can make the check fail on purpose (e.g. by exhausting your API rate limit) can
publish a photo unchecked, so look at the "Not AI-checked" tab regularly.

**Privacy note.** For the check, the cleaned (resized, metadata-free) but not yet blurred photo is
sent to Anthropic's API, because Claude needs to see faces to report them. Without OpenCV, a copy
of the uploaded file with its metadata (EXIF/GPS, XMP, comments) removed is sent instead. Mention
this in your privacy policy.

**Fix photos ("it's fixed").** In the app, on an open issue, someone at the place takes a photo
(the in-app camera only) and sends it with the phone's position (`POST /api/issues/{id}/fix`). It
must be taken within **100 m** of the issue (`422 too_far`, with the distance); one fix photo waits
at a time per issue (`409 fix_pending`). The photo goes through steps 1 to 7 except the AI's hazard
verdict (a repaired road shows no hazard): the same size limits, metadata strip, selfie rule (`422
photo_rejected`, recorded like a rejected upload) and face blurring (where the YuNet model is missing
and the AI check is on, Claude is asked for the faces only, and its *person* refusal stands in for
the selfie rule; its other verdicts are ignored). The issue stays *open* while
it waits, with a quiet *Fix being checked* mark in the lists and on the map (a small accent dot on
its pin); the sender sees *Your photo is being checked*. Only when a moderator approves it (or the
AI, with `ZASYA_AI_FIX_AUTO`, see below) does the issue become *Fixed*, with that photo shown as the
*after* photo once a moderator has approved it. A rejected fix photo is deleted at
once (the record goes after 30 days); the sender sees *Your fix photo wasn't accepted* for 7 days.
With `ZASYA_AI_CHECK=on` the AI compares the fix photo with the issue's earlier photos (the original
report and the two newest from other people, plus the new one: up to 4 images, roughly **3 to 6 US
cents per fix photo**) in the background, at most two at a time, and the moderators see its verdict
(*fixed*, *not fixed*, *another place* or *unclear*, with its confidence and a reason in Mongolian
and English). Any failure leaves the photo to the moderators (fail-open: nothing is approved). The
same privacy note applies: those photos are sent to Anthropic's API. `ZASYA_AI_FIX_AUTO=on` lets a
sure verdict approve it (see [Configuration](#configuration-serverconfigenv)); a moderator still
confirms it before the after photo is shown.

**Report post.** Under each issue, anyone can report the whole post (fake, a duplicate of another
issue, the wrong place, offensive, other), once per phone, with *Report post*. Like a photo report,
it never hides anything and no count is public: the issue goes to the moderators' *Reported posts*
tab (most reported first, with the reasons) until a moderator keeps it (*Keep*: those reports are
dealt with; only someone new puts it back) or deletes it. Photo and post reports share the limit of
60 per network per hour.

**Report photo.** Under each photo on the website and in the app, anyone can report it (person /
not a hazard / inappropriate / other), as on YouTube and similar sites: the photo goes to the
moderators' *Reported photos* tab and **stays published until a moderator decides**. No number of reports
hides a photo by itself, so nobody can take down someone else's photo by reporting it (or by making
up phone IDs). The person is told "Thanks. Our moderators will review this photo." and sees *You
reported this* on it afterwards (one report per phone or account; reporting again changes nothing).
**How often a photo was reported is visible only to moderators** (count and reasons on the moderator
page); no public answer, page or CSV shows it. The issue's own *Reports* number (people who
photographed the hazard) is something else and stays public. *Block sender* reports the photo the
same way. Limit: 60 photo reports per network per hour (the network only counts towards that limit,
in memory: it isn't stored with the photo report, and the server empties what older versions stored
there at its next start). Photos that earlier versions hid automatically (after reports from 3
networks) stay hidden: they wait in the *Hidden* tab, marked as hidden by reports, until a
moderator restores them.

**Look at the *Reported photos*, *Reported posts* and *Fixes* tabs every day.** Apple expects
reported content to be acted on quickly (the terms promise a look within 24 hours): hide or delete
what breaks the terms, approve or keep the rest. The report tabs list the most-reported first (then
the newest), and the number on each tab shows how many are waiting. Waiting fix photos keep an
issue from being *Fixed* until someone looks.

**Moderator page**: http://localhost:8000/admin.html (not linked from the public site). Sign in with
a moderator account (username or email + password; see [Moderator accounts](#moderator-accounts-command-line));
*Forgot password?* leads to `/account.html`. Tabs: *Засвар / Fixes*, *Мэдэгдсэн нийтлэл / Reported
posts*, *Мэдээлэгдсэн зураг / Reported photos*, *Hidden*, *Not AI-checked*, *Rejected uploads*, *Бүх
нийтлэл / All posts* (every report, hidden ones too, newest first, 200 at a time with *Show older
posts*) and *Users*. Hide, delete and ban ask for a reason (and an optional note): the person is told, a
post's author the next time they open Zasya (`user.notices`, until they press *Got it*), a banned
account when it tries to sign in. Each photo shows who sent it (rows load the thumbnail; the full photo only when opened).
Photo actions: **Approve** (keep; removes it from the queues and forgets its reports), **Hide**,
**Restore** (un-hide and forget its reports), **Delete photo** and **Delete whole issue** (both
permanent: files, and the deleted text is overwritten in the database file), **Ban reporter** /
**Unban reporter**. *Fixes* shows each fix photo next to the earlier photos, with the distance, the
sender's record and the AI's verdict: **Approve** (the issue becomes *Fixed*; never your own fix
photo: another moderator checks that), **Reject** with a reason (*not fixed*, *another place*,
*unclear*, *inappropriate*; the photo is deleted), for approvals by the AI or by the old votes
**Confirm** or **Reject and reopen**, and for a fix photo whose issue a new report reopened
**Restore Fixed** or **Keep open** (its photo is deleted). A *Fixed* issue can be reopened with
**Reopen issue**. *Reported posts*: **Keep** or **Delete whole issue**. The *Users* tab finds
accounts by username or email and bans or unbans them. The same login lockout as everywhere applies
(5 wrong passwords lock the account for an hour; reset the password to get in at once). Serve the site
over HTTPS in production so passwords and the session cookie aren't sent in clear text.

## Design

Both apps share one palette and type system (`web/styles.css`, `mobile/src/theme.js`): white and
charcoal with a single blue accent, `#1d4ed8` (`#6b9cff` in dark mode; the Report button, the main
button of a window, the focused search bar, the name), ruled lines instead of cards, and one scale
of rounded corners:

| Radius | CSS / app | Used for |
|---|---|---|
| **sm 6px** | `--r-sm` / `radius.sm` | tags, badges, boxed inputs and selects, thumbnails, map pins and clusters |
| **md 10px** | `--r-md` / `radius.md` | buttons, chips, the search bar, floating map buttons, segmented controls, menus, toasts, cards |
| **lg 16px** | `--r-lg` / `radius.lg` | windows (dialogs), and the top corners of bottom sheets |

Small indicators (the severity swatch, the unconfirmed-email dot, the location marker) keep 2px and
the sheet's grip 1px; ruled boxes, bars, full-bleed photos, underline fields and the map attribution
stay square; only the avatar is round. Nothing is a pill (a radius always stays under half the
height), and floating surfaces have a 1px ink border, never a shadow, blur or gradient.
Light is the default; the moon/sun button (in the app and on phones: the round menu button →
*Appearance*) switches to dark and is remembered. Pages and panels are pure white (`#ffffff`): two
white surfaces are told apart by a 1px rule (`#d9dee6`), never a tint, and `#f3f5f8` is the one
quiet fill (hovers, pressed rows, photos and the map while they load). Dark mode is neutral grey
(`#12161b` page, `#1a1f26` panels). Red (`#b42318`, `#f97066` in dark mode) is only for errors and
for deleting something for good; the accent never means danger. The map tiles are shown in neutral
greys, so the pins are the map's only colour. Pins are rounded squares with a stem in one blue
ramp (`#8fb0f5` `#5584ec` `#2a5fdb` `#173a99`; in dark mode `#3a5ea8` `#4f7ee6` `#7ea3ff`
`#b9cdff`): darker (or brighter, in dark mode) means more people reported it; grey means fixed; a
small accent dot at a pin's top right means a fix photo is being checked.
Your own location is an ink square, never a blue dot.
Text is set in **Onest** only, because it includes the Mongolian letters Ө and Ү (Plus Jakarta
Sans doesn't fully cover them): 400 for body text, 500 and 600 for labels and buttons, 600 with
-0.3 to -0.5px letter-spacing for headings and figures, and 700 at -0.3px for the name *Засъя*, in
the accent colour. The website serves it from `web/fonts` (variable-weight WOFF2 subsets for
Cyrillic and Latin, loaded per `unicode-range`; SIL Open Font License, `web/fonts/OFL-Onest.txt`),
so no page contacts Google Fonts; the app bundles the four weights from `@expo-google-fonts/onest`.

**Map first.** The app, and the website on phones (up to 820px wide, or a phone held sideways),
show the map full screen. Floating on top:

- **The search bar**: the Zasya mark on the left (back to Ulaanbaatar), the search, and a round menu
  button on the right (account or sign-in, language МН/EN, appearance, privacy policy and terms).
  Search applies 300 ms after typing stops, or at once with Enter.
- **One row of quick chips**, scrolling sideways: *Filters · N* (inked while N filters are set), the
  sort (*Most urgent ▾*, a menu with all six orders), *Open* (on by default; off also shows fixed
  issues) and the four most common types. A chip applies at once.
- **The Filters sheet** (*Filters* chip) keeps the rest out of the way: sort, status, types (six,
  then *N more*) and area; *More options* holds the other sort orders, the time window, how many
  people reported it and *Download CSV*. Changes are a draft until *Show N issues* (the count updates
  as you choose); *Clear* keeps the search and the sort; closing the sheet discards the draft.
- **The list lives in a bottom sheet** you drag between collapsed, half and full. It lists the
  issues in the part of the map you can see (*N issues in this area*), with *Show all* when some are
  elsewhere; an issue opened from the list or a pin shows in the same sheet, its summary (figures,
  Like, Directions, Share or Copy link) first. The app has no separate List tab any more.
- **The locate button** (and in the app *Report*) floats just above the sheet.

The desktop website keeps its masthead, with a side column next to the map: the search box and the
same chips, then the count with a quiet *CSV* link (the applied filters' export, one click away),
then the list. Its Filters window opens in the middle of the page and adds “only what’s visible on
the map”.

To point the app at a deployed server: `EXPO_PUBLIC_API_URL=https://your-domain npx expo start`
(store builds take it from `mobile/eas.json`, see [App Store](#app-store)).

## How ranking and status work

| | |
|---|---|
| **Reports** | Distinct people (accounts) who uploaded a photo of the issue; reports from before accounts count per device. Hidden photos don't count. |
| **Likes** | Signed-in accounts with a confirmed email, on the website or in the app, once per account; plus the anonymous likes (once per device) given before that, which still count |
| **Score** (Оноо) | `reports × 3 + likes`. *Most urgent* (the default sort) lists the highest score first; the CSV's `priority_score` column is this number. |
| **Fixed** | Someone at the place (within 100 m) sends a photo with the app; the issue stays open, marked *Fix being checked*, until a moderator approves the photo (or the AI, with `ZASYA_AI_FIX_AUTO`; a moderator still confirms it). Then it is *Fixed*, with that photo as the after photo. A new report reopens it; the approved photo is kept 30 days (never shown) so a moderator can restore *Fixed* if the report was wrong. Issues the old anonymous votes closed (3 taps of “It’s been fixed”) stay *Fixed* and wait in the *Fixes* tab, as approvals by `votes`, until a moderator confirms or reopens them. |
| **Tags** | `pothole`, `open-manhole`, `tree`, `sidewalk`, `streetlight`, `trash`, `ice`, `traffic-sign`, `construction`, `other` (in this order on the website and in the app). |

Old app builds that still send flooding or stray-dogs have those tags stored as other.

Filters, the same on the website and in the app: search text (in any letter case), sort (most
urgent = highest score / most liked / newest, and under *More options* most reported / oldest / recently
updated), status, aimag or UB district, types, time window and how many people reported it (2, 5 or
10 or more); the desktop website also has “only what’s visible on the map”. *Filters · N* counts all
the chosen types as one filter; search and sort never count. **Download CSV** (under *More options*;
on the desktop website also the *CSV* link next to the count) exports exactly the filtered list
(opens correctly in Excel, Cyrillic included); the app opens it in the browser.

Photo and post reports use a random per-install ID and need no account; likes and fix photos need one.

## Speed

What keeps the website and the app quick, also on a slow mobile connection:

- **Thumbnails.** Lists (the website's list and photo strip, the app's list, the duplicate check,
  report rows, the moderator queue) load `thumb_url`, a 360 px JPEG, instead of the 1600 px photo;
  only an opened photo loads at full size. A thumbnail is served and hidden exactly like its photo
  (`404` once the report is hidden or deleted) and deleted with it. Photos from before thumbnails
  get theirs in the background after the next start. Without OpenCV there are none and lists show
  the photo, as they do for pictures already smaller than a thumbnail would be (the demo seed's).
- **One query for the list.** Each issue row keeps its list summary (`cover_photo`, `cover_thumb`,
  `summary_description`, `tags_text`, `fix_pending`, maintained by `refresh_counts()` and filled in for older
  databases at the start), so `GET /api/issues` is one SQL query instead of three per issue. The
  answers are the same as before (checked against the old code on a copy of the real database).
- **gzip.** JSON, HTML, CSS, JavaScript, CSV and SVG answers over 1 KB are gzipped for clients that
  accept it (browsers and the app do), with `Vary: Accept-Encoding`. Photos and fonts are compressed
  already and go as they are; the account API (`/api/auth/*`) is never compressed.
- **Caching.** Every file of the website has an ETag and a `Last-Modified` (browsers revalidate an
  HTTP/1.0 answer, which this server sends, only with the date). Pages, scripts and styles are
  `Cache-Control: no-cache`: the browser asks each time and gets a tiny `304 Not Modified` while they
  are unchanged, so an update reaches everyone at once. A page's validators include its
  Content-Security-Policy, and a `304` for a page carries the policy too, so changing
  `ZASYA_TILE_URL` reaches pages that browsers (and the app's map) already have. `web/vendor/**` and
  `web/fonts/**` are `public, max-age=31536000, immutable` (a new version gets a new folder or file
  name). Photos and thumbnails stay `public, max-age=300` (they can be hidden), then revalidated.
- **The issue list is kept ready.** `GET /api/issues` (the first request of every app start and
  website visit) is built once per filter combination and kept, plain and gzipped, until anything in
  the database changes (at most 30 s, so a change made from the command line shows soon too), with
  an ETag. The list of an account that has blocked someone is made for it alone and never kept.
- **No other hosts** for code or fonts (Leaflet and the fonts are served from `web/vendor` and
  `web/fonts`): no extra DNS lookups and TLS connections before the map appears.

Measured with the old (committed) and the new server code on copies of the database:

| | Before | After |
|---|---|---|
| SQL queries for `GET /api/issues`, current database (27 issues) | 82 | 1 |
| SQL queries, test database (1,000 issues listed) | 3,001 | 1 |
| Answer size, 27 issues | 13.4 KB | 15.1 KB (`thumb_url` added); **3.5 KB** gzipped |
| Answer size, 1,000 issues | 552 KB | 614 KB; **38.6 KB** gzipped |
| Time to build the list, 1,000 issues | 27 ms | 15 ms |
| Leaflet script | cdnjs | this server: 147 KB, **43 KB** gzipped, cached for a year |
| One list picture of a phone photo (synthetic 12 MP test photos) | ~490 KB photo | **~17 KB** thumbnail |

## Map tiles

The map pictures come from a tile server; by default openstreetmap.org, whose
[tile usage policy](https://operations.osmfoundation.org/policies/tiles/) is for light use only. A
published app is not light use, and heavy users get blocked. Before going live, sign up with a tile
provider (several have a free tier with an API key, e.g. Stadia Maps or MapTiler; check their current
limits and terms) and set, in `server/config.env`:

```
ZASYA_TILE_URL=https://tiles.stadiamaps.com/tiles/alidade_smooth/{z}/{x}/{y}{r}.png?api_key=YOUR-KEY
ZASYA_TILE_ATTRIBUTION=&copy; <a href="https://stadiamaps.com/">Stadia Maps</a> &copy; <a href="https://openmaptiles.org/">OpenMapTiles</a> &copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>
```

Whatever the provider, keep "OpenStreetMap" linked to https://www.openstreetmap.org/copyright in
the credit: it also credits the district borders (see [Aimags and districts](#aimags-and-districts)).

Restart the server. The website and the app's map (the app shows the server's `embed.html`) read
both from `/api/meta`, and the pages' CSP then allows images from that host only; nothing else needs
changing. The key is visible to everyone who opens the map, so in the provider's dashboard allow it
only for your domain: tile requests send the site's origin as `Referer` (and nothing more).

## Aimags and districts

Every issue gets the aimag, and in Ulaanbaatar the district, its location is in (`server/areas.py`),
from the boundaries in `server/areas.json`:

- **Aimags**: the National Statistical Office of Mongolia's administrative boundaries (valid from
  19 October 2020), published by OCHA as the
  [Common Operational Dataset for Mongolia](https://data.humdata.org/dataset/cod-ab-mng) under
  [CC BY-IGO](https://creativecommons.org/licenses/by/3.0/igo/), outlines simplified to about 50 m.
- **Ulaanbaatar's 9 districts**: OpenStreetMap's district boundaries (relations 14669140 to
  14669148), © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright), under the
  [ODbL](https://opendatacommons.org/licenses/odbl/). They follow the streets and rivers that are
  the borders. The NSO file draws the borders between the central districts as long straight lines,
  up to about 350 m off: places with official addresses (the University of Finance and Economics,
  Government Building IX, School No. 21, Bayanzurkh's 6th khoroo office on Peace Avenue; a
  hospital and khoroo building in Bayangol; firms on the Khan-Uul and Bayangol border) came out in
  the neighbouring district, and come out right with OpenStreetMap's. The city's outer edge is the
  same in both.

A point in none of them (a sliver between two outlines, or just over the border) gets the area
whose boundary is nearest. At every start the server checks every issue's area against these
boundaries and corrects those that differ (older versions used the nearest district or aimag
centre, which was often wrong near a district border).

`server/areas.json` keeps the two sources apart: the district borders are OpenStreetMap data
under the ODbL, the aimag outlines the NSO's under CC BY-IGO, and neither is built from or refers
to the other. That makes the file a Collective Database in the ODbL's terms: the ODbL covers the
district part only, and the aimag part stays under CC BY-IGO (which allows no other licence for
it). Each issue's district is a reverse-geocoding result, so the names themselves (on the issues,
in the API and in the CSV export) need no notice, but the website and the app that show them must
credit OpenStreetMap. The website's About window and the app's About page do (`data_credit`, with
a link to openstreetmap.org/copyright), and both offer a free copy of the district borders:
whoever writes to `ZASYA_CONTACT_EMAIL` for it gets the committed `server/areas.json`, whose
`sources` name both licences. The map's own credit (`ZASYA_TILE_ATTRIBUTION`) names OpenStreetMap
too. Keep all of this when the data is rebuilt.

To rebuild (when the NSO publishes new boundaries, or OpenStreetMap's borders are improved): the
steps are at the top of `server/build_areas.py` (one NSO download, one OpenStreetMap request, one
command). Run the tests afterwards (`server/tests/test_areas.py` holds places next to district
borders whose official address names their district), then commit `server/areas.json`.

## API

| Method | Path | |
|---|---|---|
| GET | `/api/issues?sort=&status=&province=&district=&tag=a,b&q=&days=&min_reports=&bbox=` | List (tags match any; `q` is found in any visible report's description in any letter case, Cyrillic included, so `нүх` finds `Нүх`, and `%` and `_` are plain characters; at most `limit` issues, default 1000, which the apps show as 1000+; `days`, `min_reports` and `limit` are whole numbers, capped at 36,500 days, 1,000,000,000 and 5000; anything else is ignored, as if it weren't sent). Each issue has `photo_url` (its first visible photo) and `thumb_url` (that photo's thumbnail, or the photo itself while it has none): lists show `thumb_url`; `fix_pending` (a fix photo waits to be checked; the issue is still open); `fixed_votes` is deprecated (kept one release for old app builds). ETag (`304` with `If-None-Match`). For a signed-in account that blocked someone (optional bearer or cookie), their reports are left out (this also goes for the CSV, nearby and the detail) |
| GET | `/api/issues.csv?…same…` | CSV export |
| GET | `/api/issues/{id}?device_id=` | Detail: the list fields, `reports` (all visible photos; each has `photo_url`, `thumb_url`, `flagged_by_me`, `faces_blurred` and `mine`: the signed-in account sent it, so it may delete it), `photo_count`, `liked` (whether the signed-in account, bearer or cookie, likes it; optional: a missing, expired or unknown token just reads as anonymous, never `401`), `flagged_by_me` (this device reported the post; a malformed `device_id` reads as none), `my_fix` (the signed-in account's own fix photo: `pending`, `rejected` for 7 days while the issue is open, else `null`), `after_photo` (`{photo_url, thumb_url, created_at}` of the fix photo a moderator approved, only while the issue is *Fixed*; else `null`). Deprecated, for old app builds: `fixed_votes_needed` (always 3) and `voted_fixed` (always `false`) |
| GET | `/api/issues/nearby?lat=&lng=&radius=` | Duplicate check (the list fields with `distance_m`) |
| POST | `/api/reports` | **Signed in, confirmed email, terms agreed.** `{photo (base64), lat, lng, accuracy, description, tags[], device_id, issue_id?}` → adds `moderation` (`approved` / `unchecked` / `skipped`) and `faces_blurred`. With a website sign-in (cookie) also only from a phone's browser (`403 report_needs_phone`) and with `accuracy` at most 100 m (`422 location_imprecise`); fix photos too · `taken_at?` (ISO 8601 UTC): a report finished later from a draft in the app, when its photo was taken; at most 7 days old (`422 draft_too_old`, `400 bad_taken_at`), shown as the report's `taken_at` |
| POST | `/api/reports/{report_id}/delete` | **Signed in** (cookie + `X-CSRF-Token`, or bearer), the photo's own account (also when it is hidden) → `{ok, issue_deleted}` (`true`: the issue is gone from the map and lists with it) · `401 auth_required` · `403 not_owner` / `csrf_failed` · `404 not_found` (unknown, or someone else's hidden one) · `429 rate_limited` (60 an hour per account) |
| POST | `/api/reports/{report_id}/block` | **Signed in** (cookie + `X-CSRF-Token`, or bearer). `{device_id?, reason?}`: blocks the report's sender for this account and reports the photo (as `/flag`; `reason` one of the flag reasons, else `other`) → `{ok, issue_hidden}` (`issue_hidden`: nothing of the issue is left for this account) · `400 own_report` · `401` · `403 csrf_failed` · `404 not_found` · `429 rate_limited` (60 an hour per account) |
| POST | `/api/reports/{report_id}/flag` | `{device_id, reason: person\|not_hazard\|inappropriate\|other}` → `{flagged: true}` (also when this device already reported it). Puts the photo in the moderators' *Reported photos* tab (`kind=flagged`); it never hides anything, and no count is returned · `400 bad_reason` / `bad_device` · `404 not_found` (unknown or hidden) · `429 rate_limited` (60 an hour per network, shared with post reports) |
| POST | `/api/issues/{id}/like` | **Signed in, confirmed email, terms agreed.** Toggles this account's like → the issue detail (`liked` for this account; optional `{device_id}` only keeps `flagged_by_me` right) · `401 auth_required` · `403 email_not_verified` / `account_banned` / `terms_required` / `csrf_failed` · `404 not_found` (unknown or hidden) · `429 rate_limited` (120 an hour per account) |
| POST | `/api/issues/{id}/fix` | **Signed in, confirmed email, terms agreed** (bearer, or cookie + `X-CSRF-Token`). `{photo (base64), lat, lng, accuracy?, device_id}`: a photo taken at the place showing it is fixed → `201 {fix_id, status: "pending", faces_blurred, issue}` (the issue stays open: `fix_pending: true`, `my_fix: "pending"`). Checked in this order: `401` · `403 csrf_failed` / `account_banned` / `email_not_verified` / `terms_required` · `400 bad_lat` / `bad_lng` / `bad_device` · `403 fix_blocked` (3 fix photos rejected in 30 days) · `404 not_found` (unknown or hidden; the reviewer account: any issue but its own demo ones) · `409 not_open` · `409 fix_pending` · `422 too_far` (+ `distance_m`, `max_m: 100`) · `429 too_many_rejections` · `429 rate_limited` (10 per account per 24 h, 20 per network per hour) · `400 no_photo` / `bad_photo` · `413 photo_too_large` · `415 bad_photo_type` · `503 busy` · `422 photo_rejected` (`reason: person_main_subject`) |
| POST | `/api/issues/{id}/flag` | *Report post*, anonymous like photo reports (a cookie, with or without its CSRF token, is fine; the session isn't read). `{device_id, reason: fake\|duplicate\|wrong_place\|inappropriate\|other}` → `{flagged: true}` (also when this device already reported it; a later reason changes nothing). It never hides anything, and no count is returned · `400 bad_device` / `bad_reason` · `429 rate_limited` (shares the 60 an hour per network with photo reports) · `404 not_found` (unknown or hidden) |
| POST | `/api/issues/{id}/fixed` | **Gone** (the anonymous “It’s been fixed” votes of older app builds): always `410 fix_needs_photo`, with a message in Mongolian and English asking to update the app; nothing changes |
| GET | `/api/meta` | Areas, tag counts, totals, `moderation: {ai_check, face_blur, close_faces}`, `contact_email` (`""` = not set), `company: {name_mn, name_en, register, address_mn, address_en, phone}` (from `company.txt`, `""` = not filled in), `app_links: {ios, android}` (`ZASYA_APP_STORE_URL`, `ZASYA_PLAY_STORE_URL`; `""` = not set), `tile_url`, `tile_attribution` |
| GET | `/config.js` | `window.ZASYA_CONFIG = {contact_email, company, app_links, tile_url, tile_attribution}`, for a page that wants them before anything else loads (ETag, revalidated) |
| GET | `/healthz` | `{ok: true}` when the database answers (one tiny query), else `503 {ok: false}`; for a hosting platform's health check (`Cache-Control: no-store`) |
| GET | `/uploads/{name}` | A visible photo or thumbnail; `404` once its report is hidden or deleted. Also the after photo (and its thumbnail) of a *Fixed*, shown issue, once a moderator approved it; any other fix photo (waiting, rejected, reopened, approved by the AI or the old votes only) is `404` (`Cache-Control: public, max-age=300`, ETag) |

Errors are `{"error": code, "message": text}`. Upload-specific: `401 auth_required`,
`403 email_not_verified`, `403 account_banned`, `403 terms_required`, `422 text_rejected` (+ `reason:
inappropriate_text`: a word in the description or a tag), `422 photo_rejected` (+ `reason`:
`person_main_subject`, `not_a_hazard`, `inappropriate`, `screenshot_or_meme`, `unclear`),
`429 too_many_rejections`, `413 photo_too_large`, `400 bad_photo` (can't be read), `503 busy`,
`429 rate_limited`; fix photos: see `/fix` above. A POST body must be JSON sent with
`Content-Type: application/json` (`415 bad_content_type` otherwise), of at most 64 KB (`413 too_large`),
except for the two photo uploads (`/api/reports` and `/fix`, at most 12 MB). Their body is read only
once the account may post (the `401` and `403` answers above come first) and only 4 at a time (`503 busy`
after 30 s), so big bodies sent by anyone, or many at once, can't fill the server's memory. A request
that fails in a way no check expected (a bug) gets `500 server_error`, and its traceback goes to the log. Every answer is strict JSON (never
`NaN` or `Infinity`): an `accuracy` that isn't a finite number from 0 to 100,000 is not stored. Other websites can't use the API from a
browser: no answer carries `Access-Control-Allow-Origin` and CORS preflights are not granted. Over HTTPS
every answer carries `Strict-Transport-Security: max-age=31536000`.

Accounts: a signed-in request sends `Authorization: Bearer <token>` (app) or the `zasya_session`
cookie (`__Host-zasya_session` over HTTPS; website) plus `X-CSRF-Token` on POST (`403 csrf_failed`). A user is
`{id, username, email, email_verified, role: user|moderator, banned, created_at, terms_accepted, blocked_count}`. A web sign-in's
session scope (and cookie `Max-Age`) follows the role: `moderator` 12 h, else `user` 30 days.

| Method | Path | |
|---|---|---|
| POST | `/api/auth/register` | `{username, email, password, accept_terms: true}` → `201 {ok, message}` · `400 bad_username` / `bad_email` / `weak_password` (+ `failed: [length, letter, number]`) / `terms_required` (anything but JSON `true`) · `409 username_taken` · `429` |
| POST | `/api/auth/verify-email` | `{token}` → `{ok}` · `400 token_invalid` · `429 rate_limited` |
| POST | `/api/auth/resend-verification` | `{email}` → `{ok}` (the same whether or not an account exists) · `400 bad_email` · `429 rate_limited` |
| POST | `/api/auth/login` | `{identifier, password, client: app\|web}` → app: `{user, token, expires_at}`; web: `{user, csrf_token}` + cookie · `401 invalid_credentials` · `423 account_locked` (+ `retry_after` s) · `403 account_banned` · `429 rate_limited` |
| POST | `/api/auth/logout` | → `{ok}`; deletes the bearer token's session and the cookie's (the cookie's needs `X-CSRF-Token`, else `403 csrf_failed` and nothing ends), clears the cookie |
| GET | `/api/auth/me` | → `{user}` (+ `csrf_token` for the cookie); `user.notices`: what a moderator did to the account's posts and why, not yet read: `[{id, kind: report_hidden\|report_deleted\|issue_deleted, reason, note, issue_id, description, tags, created_at}]` · `401 auth_required` |
| POST | `/api/auth/notices/seen` | **Signed in** (cookie + `X-CSRF-Token`, or bearer). `{ids: [...]}` (1-50 notice ids): read → `{ok, notices}` (those still unread) · `400 bad_ids` |
| POST | `/api/auth/password-reset/request` | `{email}` → `{ok}` (the same whether or not an account exists) · `400 bad_email` · `429 rate_limited` |
| POST | `/api/auth/password-reset/confirm` | `{token, password}` → `{ok}` · `400 token_invalid` / `weak_password` |
| POST | `/api/auth/change-password` | `{current_password, new_password}` → `{ok}` · `401 invalid_credentials` · `400 weak_password` · `423` |
| POST | `/api/auth/delete-account` | `{password}` (signed in), or `{identifier, password}` without a session (a banned account, which can't sign in) → `{ok}`; deletes the account with its reports, photos, fix photos (see *Delete the account*), likes, blocks, sessions and links, and clears the cookie · `400 password_required` · `401 auth_required` / `invalid_credentials` (counts towards the lockout; an unknown name answers the same) · `403 csrf_failed` · `423 account_locked` · `429 rate_limited` |
| POST | `/api/auth/accept-terms` | **Signed in.** `{accept_terms: true}` → `{user}` with `terms_accepted: true` (for accounts without the agreement; see *Sign up*) · `400 terms_required` (anything but JSON `true`) |
| POST | `/api/auth/unblock-all` | **Signed in.** → `{ok, unblocked}`: the account sees everyone's reports again |

Moderator API: needs an account with the moderator role and a cookie session of scope `moderator`
(`401 auth_required`, `403 not_moderator`, also for an app's bearer token and a `user` session;
POSTs also need `X-CSRF-Token`). Answers are `Cache-Control: no-store`.

| Method | Path | |
|---|---|---|
| GET | `/api/admin/summary` | `{flagged, hidden, unchecked, rejections, fixes, reported, all}` (`all`: every report; `fixes`: fix photos waiting, approvals by the AI or the old votes to confirm, reopened ones whose photo is kept; `reported`: shown issues with post reports nobody kept yet) |
| GET | `/api/admin/queue?kind=fixes\|reported\|flagged\|hidden\|unchecked\|rejections\|all[&before=N]` | `{kind, items: [...], more}` (at most 200; another kind: `400 bad_kind`). `all`: every report as a photo item, visible or hidden, newest first; `before=N` gives the next page (reports older than report N; not a number: `400 bad_before`), and `more` is true when the page was full. `fixes`: unconfirmed approvals first, then waiting, then reopened, oldest first; each `{fix_id, issue_id, status, reviewed_by, photo_url, thumb_url (null without a photo), before: [{report_id, photo_url, thumb_url, created_at, by_claimant, after_claim}] (the original report, then the two newest by other people), distance_m, accuracy, lat, lng, faces_blurred, created_at, reopened_at, reports_after, votes, claimant: {id, username, banned, created_at, fixes_approved, fixes_rejected_30d, reports_on_issue} or null, ai: {verdict, confidence, reason_mn, reason_en} or null, tags, province, district, issue_status, issue_hidden, is_demo}`. `reported`: most reports first, then the latest; each `{issue_id, flag_count, flag_reasons: {fake, duplicate, wrong_place, inappropriate, other}, last_flagged_at, status, fix_pending, report_count, like_count, tags, description, province, district, lat, lng, created_at, is_demo, cover_report_id, photo_url, thumb_url}`. Photo items have `photo_url`, `thumb_url`, `flag_count`, `flag_reasons: {person, not_hazard, inappropriate, other}`, `hidden_reason` (`moderator`, or `flags` for photos the old automatic rule hid) and `reporter: {id, username, banned}` (null for reports from before accounts). `flagged`: visible photos with reports no moderator has dealt with yet, most reports first, then newest |
| GET | `/api/admin/reports/{id}/photo` · `/thumb` | The photo or its thumbnail (the photo when it has none), also when hidden |
| POST | `/api/admin/reports/{id}/approve` · `/hide` · `/restore` · `/delete` | `{ok: true, …}`. Hide and delete take `{reason?: not_hazard\|person\|inappropriate\|fake\|duplicate\|wrong_place\|other, note?}` (note at most 300 characters): with a reason the photo's account gets a notice (`user.notices`); restore takes back a hide notice not yet read · `400 bad_reason` / `bad_note` |
| GET | `/api/admin/fixes/{id}/photo` · `/thumb` | A fix photo or its thumbnail, whatever its state (`private, no-store`) · `404 not_found` (unknown, or its photo was deleted) |
| POST | `/api/admin/fixes/{id}/approve` | → `{ok, fix_id, issue_id, status: "approved", reviewed_by: "moderator", issue_status}`: a waiting fix photo (the issue becomes *Fixed*), an approval by the AI or the old votes (confirmed), or a reopened one with its photo (*Fixed* restored; `409 not_open` / `fix_pending` otherwise) · `409 own_claim` (the moderator's own fix photo) · `409 already_reviewed` · `404` |
| POST | `/api/admin/fixes/{id}/reject` | `{reason: not_fixed\|different_place\|unclear\|inappropriate}` → `{ok, fix_id, issue_id, status: "rejected", issue_status}`: a waiting one, or an approval by the AI or the old votes (the issue reopens); the photo is deleted · `400 bad_reason` (checked first) · `404` · `409 already_reviewed` |
| POST | `/api/admin/fixes/{id}/dismiss` | → `{ok, fix_id, issue_id, status: "reopened", issue_status}`: a reopened one stays open and its photo is deleted · `409 already_reviewed` · `404` |
| POST | `/api/admin/issues/{id}/reopen` | → `{ok, issue_id, issue_status: "open"}`: a *Fixed* issue is open again, its fix photos deleted · `409 not_fixed` · `404` |
| POST | `/api/admin/issues/{id}/keep` | → `{ok, issue_id, flags_cleared}`: the post reports nobody kept yet are dealt with (the same phones can't put it back; someone new can) · `404` |
| POST | `/api/admin/issues/{id}/delete` | Deletes the issue with all photos, fix photos and post reports → `{ok, issue_id, reports_deleted}` · `{reason?, note?}` as for a photo: every account that sent a photo of it gets a notice |
| GET | `/api/admin/users?q=` | Up to 50 accounts whose username or email contains `q`: `{items: [{…user, report_count, ban_reason, ban_note}]}` |
| POST | `/api/admin/users/{id}/ban` · `/unban` | `{ok, user}`; a ban signs the account out. A ban takes `{reason?: spam\|abuse\|fake\|other, note?}`: signing in then answers `403 account_banned` with `ban_reason` and `ban_note`; an unban forgets them · `403 cannot_ban_moderator` · `404` · `400 bad_reason` / `bad_note` |

## Drafts in the app ("Finish later")

In the report screen, once the photo is taken and the position found, **Finish later** saves the
report as a draft: the photo (as it would be uploaded), the place and the time it was taken, and the
type and description written so far. Drafts stay only on the phone (the app's own documents folder
and AsyncStorage, never the camera roll, never uploaded until sent), at most 10, each for 7 days
(`mobile/src/drafts.js`). A **Drafts** button above *Report a problem* on the map lists them while
there are some; finishing one opens the report screen with its photo and place as they were (no
camera, no GPS) and sends it with `taken_at`, which the server accepts for 7 days. From November to
March the hint under the buttons says it is for the cold. The website has no drafts (yet).

## App Store

What Apple's review looks for, and where Zasya has it:

| Apple asks for | In Zasya |
|---|---|
| Deleting the account in the app (guideline 5.1.1(v)) | App: the round menu button at the right end of the search bar → *Account → Delete account* (with the password); website: user menu → *Delete account*. Deletes the account with its reports, photos and fix photos; see [Accounts](#accounts). |
| A privacy policy (5.1.1) | `https://zasya.mn/privacy.html`, linked at sign-up, in the app's round menu and on its Account screen, and in the website's About window. Enter `https://zasya.mn/privacy.html?lang=en` in App Store Connect (*App Privacy → Privacy Policy URL*; `?lang=mn` for a Mongolian page). |
| User-generated content (1.2): agreeing to terms against objectionable content | `terms.html` (zero tolerance), agreed to at sign-up; accounts without the agreement (older ones, and the reviewer account) are asked once before their first report or like. |
| 1.2: filtering objectionable content | The word filter on descriptions and tags (always on), the free selfie rule and face blurring, *Report photo* / *Report post*, and moderators who look every day. The AI check (`ZASYA_AI_CHECK`) is **off** on zasya.mn: switching it on later also needs an in-app notice that photos go to an AI service (5.1.2(i)). |
| 1.2: reporting objectionable content, acting on it quickly | *Report photo* under every photo and *Report post* under every issue: they go to the moderators' *Reported photos* and *Reported posts* tabs (most-reported first; how often is shown to moderators only), and moderators hide or delete photos and issues and ban accounts. Reports never hide anything by themselves, so **someone must review those tabs every day** (the terms promise a look within 24 hours). |
| 1.2: blocking abusive users | *Block sender* under every other person's report (app and website): everything that person sent disappears for the blocker, and the photo goes to the moderators. Undo: the round menu button → *Account → Show blocked people again*. |
| A support contact (1.2, 1.5) | `https://zasya.mn/support.html`: the company from `company.txt` (name, registration number, address, phone) and `ZASYA_CONTACT_EMAIL`, plus how to report content, remove a photo, delete the account and ask about data. Linked in the app (round menu, Account screen and sign-in screen, *Support*), in the website's menu and About window, and from the privacy and terms pages. Enter `https://zasya.mn/support.html?lang=en` as *Support URL* in App Store Connect. The startup log warns while `company.txt` or the contact address is not filled in. |
| Not an emergency service (5.1.5) | A notice at the top of the app's Report screen (call 101, 102 or 103), clause 1.2 of the terms and the support page. |
| The seller and the policy name the same company | The App Store shows the organization you enrolled with as the seller; `company.txt` must name the same company, and the privacy policy, terms and support page show it. |
| A server that works for the review | Over HTTPS at the address in `mobile/eas.json` (`production` profile, `EXPO_PUBLIC_API_URL`), with email set up (Resend on Railway), a tile provider (`ZASYA_TILE_URL`, `https://`), the contact address and `company.txt`. |

**Privacy policy, terms and support.** `web/privacy.html`, `web/terms.html` and `web/support.html`
(Mongolian and English) are written for zasya.mn: they name the company from `company.txt` and the
contact address from `/api/meta`, and the privacy policy names the providers (Railway in Singapore,
Resend, Cloudflare, the map tile provider; Anthropic only while the AI check is on) and says they
protect data at least as well as the policy (5.1.1(i)). They describe what this server stores and
for how long: accounts (username, email, password hash), photos with place and time (metadata
removed, faces blurred), descriptions and tags, the app's random device ID (for photo and post
reports), fix photos (stored like report photos; rejected ones are deleted at once), IP addresses
(rate limits; rejection records: 30 days, device and IP 24 hours; the request log, which Railway
keeps 7 days), likes, blocks, sessions, database copies (daily ones 7 days, downloaded ones 30 days at most);
unconfirmed accounts go after 7 days. Support email arrives through Cloudflare Email Routing in a
Gmail mailbox, which the policy names too. When a provider or a retention time changes, change the pages (both languages) and
their date, and have them checked against Mongolia's Law on Personal Data Protection (2021).
Answer Apple's *App Privacy* questions the same way the privacy policy does.

### App Store review account

Apple's reviewers are not in Mongolia, and the app refuses reports from outside Mongolia. So give
them an account that may report from anywhere:

```bat
start-server.cmd --create-reviewer       :: asks for a username, an email and a password; email counts as confirmed
```

(`--make-reviewer NAME` turns an existing ordinary account into one; `--remove-reviewer NAME` makes it
ordinary again.) A reviewer account is an ordinary account (no moderator powers) except for two
things: its reports from **outside Mongolia** are accepted, and the AI check's *not a hazard*,
*too dark/blurry* and *screenshot* refusals don't stop it (such photos are stored as *Not
AI-checked*, so moderators see them; it never hits the 5-rejections block, since reviewers share
Apple's networks). People in the photo, inappropriate content and abusive text are refused for it
like for everyone. Its reports from abroad become demo issues (with the *Demo* badge) in the
province “Outside Mongolia” (no district) and are **deleted automatically 7 days after they were
made** (at the start, and whenever someone reports or signs up); a moderator can delete them
earlier. In Mongolia the account reports like anyone else. Only the command line can set the flag;
nothing an app or website sends can make an account a reviewer or an issue a demo. Like every
account made on the command line it hasn't agreed to the terms yet, so the reviewer sees the
agreement before the first report or like.

In App Store Connect, under *App Review Information*, tick *Sign-in required*, enter the reviewer's
username and password, and write in *Notes* something like:

> Zasya lets people in Mongolia report street hazards (potholes, open manholes…) with a photo and
> its location. Viewing needs no account; reporting does. The app opens in Mongolian: tap the round
> button at the right end of the search bar, then "EN" in the "Хэл" (Language) row, to switch to
> English. The same menu has "Sign in" (once signed in: "Account"). This demo account may report from any
> country (normal accounts only from Mongolia); its reports from outside Mongolia are marked "Demo"
> and deleted automatically after 7 days. To try it: tap Report and photograph something like a crack
> in the pavement, a kerb or a drain (photos of people are refused, and faces are blurred). The first
> report or like asks you to agree to the Terms of use. Tap a pin or a row in the list to open an
> issue. Under each photo: "Report photo" (sends it to our moderators, who review reported photos
> daily) and "Block sender" (hides everything that person sent; undo: round button → Account → "Show
> blocked people again"); your own photos have "Delete". Under each issue, "Report post" sends the
> whole post to our moderators (fake, duplicate, wrong place, offensive). "It's fixed" on an issue asks
> for a photo taken at the place (within 100 m): on your own demo issue from abroad, photograph it
> again from where you are; it stays "being checked" until a moderator approves it. Round button → Account → "Delete account"
> really deletes this account with all its photos: if you test it, please tell us, so we can create
> it again before the next review. Privacy policy: https://zasya.mn/privacy.html?lang=en
> Support: https://zasya.mn/support.html?lang=en

Use a password that is used nowhere else. **Before every submission or resubmission**, check that
the reviewer account still signs in (App Review may have deleted it while testing account deletion)
and create it again with `--create-reviewer` if not; remove it (or change its password) once the app
is approved.

## Known limitations / before going live

- **Areas are as good as their sources**: the aimags follow the NSO's 2020 boundaries (exact to
  about 50 m), Ulaanbaatar's districts OpenStreetMap's (see "Aimags and districts"). In the ger
  areas on the west side the Songinokhairkhan and Bayangol border can still be 60 to 80 m off. If a
  border moves, rebuild `server/areas.json`.
- **The AI check makes mistakes** in both directions. Community reports and the moderator page are
  the backstop; check the "Rejected uploads" tab now and then for false rejections.
- **Per-network limits and shared IPs**: mobile carriers put many phones behind one IP address, so
  the per-network limits (30 reports/hour, 20 fix photos/hour, 60 photo and post reports/hour, 5 rejected photos/24 h, 20 failed
  sign-ins/10 min, 10 sign-ups/hour, 5 email requests/hour) can affect unrelated people on the same
  carrier. IPv6 clients count per /64 network.
- **Reported photos stay up until a moderator looks**: reports never hide a photo by themselves (so
  nobody can take down someone else's photo by reporting it), which means a bad photo stays visible
  until a moderator hides it. Review the *Reported photos* and *Reported posts* tabs daily. Their counts come from phone IDs and
  accounts, which one determined person can multiply, so a high count moves a photo up the list but
  proves nothing on its own.
- **Account lockout can be used to annoy**: anyone who knows a username can lock that account for an
  hour with 5 wrong passwords (that is the price of stopping password guessing). The owner can get in
  at once with *Forgot password* (reset emails have their own per-address budget, which sign-ups and
  confirmation requests can't use up); sessions that are already signed in keep working.
- **Sign-up can still reveal whether an email already has an account** to someone willing to sign
  up with that address and then sign in: a new address gets an unconfirmed account that its creator
  can sign in to at once, an address that already has an account gets no new one. (Signing up again
  with the same username no longer tells: the username is reserved for 7 days on both paths.) The
  owner of the address is emailed either way, and the limit of 10 sign-ups per hour per network
  applies. Closing it completely would mean creating the account only when the email link is
  opened, so that nobody can sign in before confirming.
- **Unconfirmed accounts last 7 days**: someone who signs up and never confirms (the link itself
  lasts 48 hours; *Send the email again* gives a new one) has to sign up again after that.
- **Look-alike usernames**: mixing Latin, Greek and Cyrillic letters in one username is refused, but a
  name written entirely in one script can still look like a name in another (Cyrillic `аре` vs
  Latin `ape`). The moderator page's *Users* tab shows each account's email next to its username.
- **One person, several accounts**: an account needs only a working email address, so a determined
  troll can make several (and like once with each). Bans, the rejection block and per-network limits
  slow this down.
- **A phone's position can be faked**, so the 100 m rule for fix photos is a speed bump, not proof:
  moderators compare the fix photo with the earlier photos (the AI's verdict helps) and see the
  sender's record. If an approved fix photo turns out to be false, a moderator can reopen the issue
  (*Reopen issue*); this does not count as a rejection of the sender's fix photo (no step towards
  the fix photo block), so block the account if needed.
- **The AI's auto-approve can be wrong** (`ZASYA_AI_FIX_AUTO`): an issue it approved shows *Fixed*
  without an after photo until a moderator confirms or rejects it in the *Fixes* tab; rejecting
  reopens the issue. It is off by default.
- **Reopened fix photos are kept 30 days**: when a new report reopens a *Fixed* issue, the approved
  fix photo is kept (never shown) so a moderator can restore *Fixed*; *Keep open* deletes it at once,
  and it goes by itself after 30 days.
- **Likes from before accounts** belong to no account: they keep counting, can't be taken back, and
  someone who liked an issue anonymously back then and likes it again with an account counts twice.
- **Client IPs** are the addresses that connect to the server. Behind a reverse proxy (nginx,
  Caddy) every request would come from the proxy, so set `ZASYA_TRUSTED_PROXIES` to its address;
  the server then takes the client IP from the right end of the proxy's `X-Forwarded-For` header
  (nginx: `proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;`) and HTTPS from
  `X-Forwarded-Proto` (`proxy_set_header X-Forwarded-Proto $scheme;`). These headers from anyone
  else are ignored, since clients can write anything in them; the server logs a note the first
  time it ignores one. On a hosting platform whose proxy addresses aren't published (Railway),
  `ZASYA_TRUSTED_PROXIES=*` trusts whatever connects. Railway's proxy chain can add hops of its
  own after the client in `X-Forwarded-For` (an internal `100.64.x.x` address, or a CDN's), so
  the right-most address isn't always the visitor; there the client is taken from the header
  Railway documents for it, `ZASYA_CLIENT_IP_HEADER=X-Real-IP`, which its edge sets itself.
  Behind a trusted proxy the request log shows the client's address instead of the proxy's: check
  it once after deploying (docs/DEPLOY-RAILWAY.md, step 8).
- **Without OpenCV** (plain `python server.py`), photos are stored as uploaded except for their
  metadata (EXIF with the GPS position, XMP and comments are removed from the file; a file whose
  structure can't be read is refused), faces are not blurred, photos are not resized, and there are
  no thumbnails (lists load the photos).
- **Very high-resolution camera modes** (50 MP and up) produce photos over the server's 40-megapixel
  limit. The app shrinks every photo to 2400 px before sending it, so this only matters when the
  phone itself can't open such a photo (short of memory): the app then asks the user to lower the
  camera resolution and retake the photo.
- **Hosting**: run the server behind HTTPS (nginx/Caddy, or a platform such as Railway: see
  [docs/DEPLOY-RAILWAY.md](docs/DEPLOY-RAILWAY.md)): store builds of the app require HTTPS,
  and passwords and session tokens must not travel in clear text. Set `ZASYA_PUBLIC_URL` to the
  `https://` address and put the same address in `mobile/eas.json`. A proxy that compresses on its own
  must leave already-gzipped answers alone (nginx and Caddy do). For more traffic, move from SQLite
  to PostgreSQL and photos to object storage.
- **Map tiles** come from openstreetmap.org until `ZASYA_TILE_URL` is set; its usage policy doesn't
  allow an app's traffic. Set up a tile provider before publishing (see [Map tiles](#map-tiles)).
- **The privacy policy, terms and support page** name the providers and retention times zasya.mn uses
  and the company from `company.txt`: fill that in before App Review, and change the pages (both
  languages, and their date) when a provider or retention time changes (see [App Store](#app-store)).
