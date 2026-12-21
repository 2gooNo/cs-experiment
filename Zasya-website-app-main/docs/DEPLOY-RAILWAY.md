# Putting Zasya online with Railway

This guide puts the Zasya server (website + API) on the internet with
[Railway](https://railway.com). It is the cheap way to start: the **Hobby plan** costs US$5 a month,
and that includes US$5 of usage. A quiet first month fits inside it.

You get:

- an `https://<name>.up.railway.app` address (your own domain can come later),
- a disk (a Railway **volume**) for the database and the photos,
- a daily copy of the database on that disk,
- a server in **Singapore**, the closest Railway region to Mongolia.

The app is then built with Expo's EAS and tested with **TestFlight**.

Railway's documentation: <https://docs.railway.com>. The facts below were checked there in
October 2026. Railway changes its dashboard now and then, so a button may have moved a little.

---

## Two things to know first

**1. Railway's Hobby plan does not send email over SMTP.** Railway blocks outgoing SMTP on the
Free, Trial and Hobby plans; only Pro (US$20 a month) allows it
([Railway: outbound networking](https://docs.railway.com/networking/outbound-networking)).
Zasya needs email for sign-up confirmation and password resets. So on Hobby, Zasya sends email
through **Resend** instead, over HTTPS. Resend has a free tier (3,000 emails a month, 100 a day).
Resend needs **a domain of your own** (for example `zasya.mn`) to send to other people. You can buy
the domain now and use it only for email; the website can stay on the railway.app address. See
[step 6](#6-email-resend).

**2. Settings are made in Railway's dashboard.** Railway's old settings file (`railway.json`,
"Config as Code") is deprecated: new services can't use it, and old ones stop reading it on
1 December 2026 ([Railway: Config as Code](https://docs.railway.com/config-as-code)). So this
repository has no `railway.json`. The `Dockerfile` does the build, and you make the few
settings below by hand, once.

---

## What you need

- The GitHub repository `zacoconut/Zasya-website-app`, with this guide's files on `main`.
- A Railway account and a payment card (for the Hobby plan).
- A domain for email (see above), and a free [Resend](https://resend.com) account.
- For the app: an [Apple Developer Program](https://developer.apple.com/programs/) membership
  (US$99 a year) and a free [Expo](https://expo.dev) account.
- On your computer: Git, and Node.js (for the Railway and Expo command-line tools).

---

## 1. Railway account, Hobby plan, spending limit

1. Sign up at <https://railway.com> (signing in with GitHub is easiest).
2. Choose the **Hobby** plan. (A new account starts as a Trial with a one-time US$5 credit; to keep
   going after that you need Hobby.)
3. Set a spending limit, so a surprise can't cost much:
   - Open the **Usage** page of your workspace (<https://railway.com/workspace/usage>).
   - Click **Set Usage Limits**.
   - **Custom email alert**: `5` (US$). Railway emails you when usage passes it. Nothing stops.
   - **Hard limit**: `10` (US$, the lowest allowed). At this amount Railway **takes the server
     offline** until you raise the limit. Pick a number you are happy with; you can change it later.

Railway's docs: [plans](https://docs.railway.com/reference/pricing/plans),
[usage limits](https://docs.railway.com/reference/usage-limits).

## 2. A `release` branch

Railway will deploy from a branch called `release`, not from `main`. Then a push to `main` (work in
progress) doesn't change the live server. You decide when to release.

On your computer, in the Zasya folder:

```bat
git push origin main:release
```

This makes (or moves) the `release` branch on GitHub to what `main` is now.

## 3. Create the project from GitHub

1. In Railway, click **New Project** → **GitHub repo** (Railway asks you to connect GitHub the first
   time; give it access to `zacoconut/Zasya-website-app`).
2. Pick `zacoconut/Zasya-website-app`.
3. If Railway offers **Deploy Now** or **Add Variables**, choose **Add Variables**. (If it already
   started a deploy, that's fine: it stops with `ERROR: /data is not a volume ...` until you add the
   volume in step 5. Zasya refuses to run without one, so no data can end up in a place the next
   deploy deletes.)

Railway sees the `Dockerfile` in the repository and builds with it. Nothing to choose.

You now see the project canvas with one service. Click the service to open it.

## 4. Service settings

Open the service → **Settings**. Set these, in this order:

| Setting | Value | Why |
|---|---|---|
| **Region** (the region picker) | **Southeast Asia Metal (Singapore)**, id `asia-southeast1-eqsg3a` | Closest to Mongolia. Set it **before** adding the volume: moving a service with a volume to another region means copying the volume, with downtime. |
| **Service Source** → branch | `release` | Only a push to `release` deploys. |
| **Healthcheck Path** | `/healthz` | Railway waits for this to answer before it sends visitors to a new version. It only checks during a deploy. |
| **Restart Policy** | **On Failure** (the default) | Railway restarts the server if it crashes. |
| **Replicas** | `1` (the default) | A service with a volume can't have more than one. |
| **Serverless** | **off** (the default) | When on, Railway stops an idle server and the first request after that may fail with a 502 error. |

Under **Networking**, don't add a **TCP Proxy**. Zasya must be reachable only through Railway's
normal web address (see `ZASYA_TRUSTED_PROXIES` below).

Railway's docs: [regions](https://docs.railway.com/reference/deployment-regions),
[healthchecks](https://docs.railway.com/reference/healthchecks),
[restart policy](https://docs.railway.com/guides/restart-policy),
[autodeploys](https://docs.railway.com/guides/github-autodeploys),
[serverless](https://docs.railway.com/deployments/serverless).

## 5. The volume (the server's disk)

1. On the project canvas, press **Ctrl+K** (the Command Palette) and create a **Volume**, or
   right-click the canvas and add one.
2. Connect it to the Zasya service.
3. **Mount path**: `/data`

That's all. The database (`/data/zasya.db`), the photos (`/data/uploads`) and the daily copies
(`/data/backups`) live there and survive every new version.

About the size: on Hobby a volume can hold up to 5 GB, and you pay only for what is actually stored
(US$0.15 per GB per month). So there is nothing to choose; 5 GB is roughly 10,000 photos.

Railway mounts volumes as the `root` user. The Zasya image handles that itself: it starts as root
only to hand `/data` to its own user, then runs as that user. You **don't** need Railway's
`RAILWAY_RUN_UID` setting.

Railway's docs: [volumes](https://docs.railway.com/volumes),
[volume limits](https://docs.railway.com/reference/volumes).

## 6. Email (Resend)

Do this before the variables, so you have the key ready.

1. Sign up at <https://resend.com>.
2. **Domains** → add your domain. Resend shows a few DNS records (SPF, DKIM). Add them at the
   company that runs your domain's DNS. Wait until Resend says **Verified**.
3. **API Keys** → create a key with **Sending access**. Copy it (it starts with `re_`); it is shown
   once.

Until the domain is verified, Resend only delivers to your own Resend account's address. Zasya's
log then says why an email wasn't sent (`HTTP 403 ...`).

**No domain yet, only testers?** You can leave email unset for a short private test. Zasya is then
in "DEV mode": each email (with its link) is written into the server log instead of being sent.
For a few TestFlight testers you can copy their confirmation link from the log and send it to them
yourself. Never open the app to the public like this, and set up Resend before App Review.

**Prefer SMTP (e.g. Gmail)?** Only on Railway's Pro plan (from US$20 a month). Then use the
`ZASYA_SMTP_*` settings from `server/config.env.example` instead of the Resend ones.

## 7. Variables (the settings)

Zasya on Railway reads its settings from Railway **variables**, not from `config.env`. Secrets go in
Railway variables, **never** into git or the `Dockerfile`.

1. Open the service → **Variables** → **RAW Editor**.
2. Paste this, then change the values in `<...>`:

   ```
   ZASYA_TRUSTED_PROXIES=*,100.64.0.0/10
   ZASYA_CLIENT_IP_HEADER=X-Real-IP
   ZASYA_COOKIE_SECURE=auto
   ZASYA_CONTACT_EMAIL=support@zasya.mn
   ZASYA_RESEND_API_KEY=<re_... from Resend>
   ZASYA_RESEND_FROM=Zasya <no-reply@your-domain>
   ZASYA_TILE_URL=<your tile provider's https address, see README "Map tiles">
   ZASYA_TILE_ATTRIBUTION=<the credit your tile provider asks for>
   ZASYA_BACKUP_KEEP=7
   ZASYA_PHOTO_SLOTS=2
   ZASYA_AI_CHECK=off
   ZASYA_AI_FIX_AUTO=off
   RAILWAY_DEPLOYMENT_DRAINING_SECONDS=15
   ```

3. Save. Then **seal** the secret: on `ZASYA_RESEND_API_KEY` open the **⋮** menu → **Seal**. A sealed
   value is still given to the server, but nobody can read it in the dashboard again. It can't be
   un-sealed, and the RAW Editor can't change it (to replace it, delete it and add it again). Seal
   `ANTHROPIC_API_KEY` and `ZASYA_SMTP_PASSWORD` too if you ever add them.

What each one does:

| Variable | Value | Notes |
|---|---|---|
| `ZASYA_PUBLIC_URL` | `https://<name>.up.railway.app` | The address in email links. Added in [step 8](#8-first-deploy-and-the-public-address), once you have it. |
| `ZASYA_TRUSTED_PROXIES` | `*,100.64.0.0/10` | All visitors arrive through Railway's proxy. `*` makes Zasya believe the proxy's headers: who the visitor is (for the per-network limits) and Railway's `X-Forwarded-Proto` for "this was HTTPS". **Only safe because nobody can reach the server except through Railway's proxy** (that's why: no TCP Proxy). `100.64.0.0/10` is Railway's internal network: an address from it is never a visitor. The startup log shows a `NOTE` about it. |
| `ZASYA_CLIENT_IP_HEADER` | `X-Real-IP` | The header in which Railway's edge puts the visitor's address ([Railway: public networking](https://docs.railway.com/networking/public-networking/specs-and-limits) documents it "for identifying client's remote IP"). Railway's `X-Forwarded-For` can end with a hop of Railway's own (an internal address, or a CDN's), and then every visitor would look like that one address and share one set of limits. If `X-Real-IP` is missing or is an internal address, Zasya falls back to `X-Forwarded-For`. |
| `ZASYA_COOKIE_SECURE` | `auto` | The website's sign-in cookie is then HTTPS-only and named `__Host-zasya_session`. |
| `ZASYA_CONTACT_EMAIL` | your support address | Shown on the privacy and terms pages and in the app. App Review wants one. |
| `ZASYA_RESEND_API_KEY`, `ZASYA_RESEND_FROM` | see step 6 | Email. The sender must be at your verified domain. |
| `ZASYA_TILE_URL`, `ZASYA_TILE_ATTRIBUTION` | your tile provider's | OpenStreetMap's own tiles are not allowed for an app's traffic. See README, *Map tiles*. In the provider's dashboard, allow your railway.app address. |
| `ZASYA_APP_STORE_URL`, `ZASYA_PLAY_STORE_URL` | empty until the app is published | The window the website's *Report a problem* button opens on a computer or tablet links here (it says "coming soon" until then). Once Apple releases the app, set `ZASYA_APP_STORE_URL` to its page, e.g. `https://apps.apple.com/app/id1234567890` (the number is the app's *Apple ID* in App Store Connect → App Information), and click **Deploy**. The startup log's `App links` row shows what the website offers. |
| `ZASYA_BACKUP_KEEP` | `7` | A copy of the database every day, the last 7 kept, in `/data/backups`. |
| `ZASYA_PHOTO_SLOTS` | `2` | At most 2 photos are processed at the same time. Keeps memory around 0.3 GB. |
| `ZASYA_AI_CHECK` | `off` | The paid AI photo check (it also compares fix photos with the earlier photos for the moderators). Keep it `off`: zasya.mn goes to App Review without it (README, App Store). Turning it on later also needs `ANTHROPIC_API_KEY` (sealed) and an in-app notice that photos go to an AI service (App Review 5.1.2(i)). |
| `ZASYA_AI_FIX_AUTO` | `off` | Optional. With the AI check on, `on` lets the AI approve a fix photo it is sure about (taken within 50 m including the GPS accuracy, by an account in good standing); a moderator still confirms it before the after photo is shown. Leave it `off` to have moderators decide every fix photo. |
| `RAILWAY_DEPLOYMENT_DRAINING_SECONDS` | `15` | A Railway setting, not Zasya's: how long the old version may take to stop after Railway asks it to (SIGTERM), before Railway kills it. Zasya then finishes sending the emails it is in the middle of (up to 10 seconds) and stops; usually that takes no time at all. Railway doesn't document its default, which may be close to 0: a release during a sign-up could then lose the confirmation email. ([Railway: deployment teardown](https://docs.railway.com/deployments/deployment-teardown); also under the service's **Settings** → teardown.) |

Leave these **unset**: `PORT` (Railway sets it), `ZASYA_DATA`, `ZASYA_RUN_AS` and
`ZASYA_REQUIRE_VOLUME` (the `Dockerfile` sets them), `ZASYA_CONFIG`. Optional, as in
`server/config.env.example`: `ZASYA_BLOCKED_WORDS`, `ZASYA_CLOSE_FACE_RATIO`, and `ZASYA_AI_MODEL` and
`ZASYA_AI_FIX_AUTO` (only matter once the AI check is on).

Changing variables doesn't restart anything by itself: Railway shows the changes as staged, and
you click **Deploy** to apply them.

Railway's docs: [variables](https://docs.railway.com/guides/variables).

## 8. First deploy and the public address

1. Click **Deploy** (top of the canvas). Railway builds the image (a few minutes the first time)
   and starts it.
2. When it is running: service → **Settings** → **Networking** → **Public Networking** →
   **Generate Domain**. You get `https://<something>.up.railway.app`. (If Railway asks for a port,
   use the one in the startup log line `Zasya running on http://localhost:<port>`.)
3. Add the variable `ZASYA_PUBLIC_URL=https://<something>.up.railway.app` (no `/` at the end) and
   click **Deploy** again.

### Check the build log

In the build log, near the end, this line must appear:

```
Photo checks: YuNet face detector
```

It means OpenCV and the face detector work. If the build stops there instead, see
[Troubleshooting](#troubleshooting).

### Check the startup log

Service → **Deployments** → the newest one → **Deploy Logs** (or `railway logs` on your computer).
Good looks like this (your addresses will differ):

```
Zasya running on http://localhost:8080  (data: /data)
Photo protections:
  AI photo check  OFF  off (paid per use); to use it set ZASYA_AI_CHECK=on and ANTHROPIC_API_KEY in server/config.env
  AI fix check    OFF  off: moderators review every fix photo
  Selfie rule     on   photos with a face over 8% of the picture's shorter side are refused
  Face blurring   on   YuNet face detector
  Photo cleanup   on   resized to max 1600 px, EXIF/GPS metadata removed
Accounts:
  Email           on   Resend (HTTPS API), from Zasya <no-reply@zasya.mn>
  Public URL      on   https://zasya-production.up.railway.app (the address in email links)
  Moderator page  OFF  no moderator account yet: create one with  python /app/server/server.py --create-moderator
Data:
  Volume          on   /data is a mounted volume (kept across deploys)
  Backups         on   a daily copy of the database in /data/backups, the newest 7 kept
  Photo slots     on   2 photos decoded at once (ZASYA_PHOTO_SLOTS)
NOTE: ZASYA_TRUSTED_PROXIES=* trusts whatever connects to this server as a reverse proxy: the X-Real-IP header names the client, ...
Client IPs taken from X-Real-IP (else X-Forwarded-For) set by *, 100.64.0.0/10
NOTE: no AI check, so memes and other non-hazard photos are published (...)
Public pages and app:
  Contact email   on   support@zasya.mn
  Company         on   <COMPANY_NAME_EN from company.txt>
  Map tiles       on   https://tiles.example.com/...
Backup: /data/backups/zasya-20261016.db (168 KB); the newest 7 are kept.
```

What to look at:

- `Volume on`: the data is on the volume. (Without a volume at `/data` the server doesn't start at
  all: the log then ends with `ERROR: ... is not a volume` or `ERROR: the volume is mounted at ...`.
  See [Troubleshooting](#troubleshooting).)
- `Face blurring on` and `Photo cleanup on`: the photo protections work.
- `Email on`: email can go out. `OFF` or a `WARNING`: check the Resend variables.
- `Public URL on` with your railway.app address.
- `Backups on`, and soon after a `Backup: /data/backups/...` line.
- No `WARNING` lines (the `NOTE` lines are expected).

### Check it in a browser

- `https://<something>.up.railway.app/healthz` shows `{"ok": true}`.
- `https://<something>.up.railway.app/` shows the map.
- **Check that Zasya sees who visits.** Open the site on your phone (on mobile data, not Wi-Fi),
  then look at the Deploy Logs: the request lines must start with **your phone's public address**
  (search the web for "what is my IP" on the phone to compare; an IPv6 address shows as its network,
  e.g. `2001:db8:1:2::/64`). Then open it on your computer: those
  lines must show the computer's address, a different one. That means the per-network limits see
  real visitors. (Lines from Railway's own health check may show another address; that's fine.)

  If instead the lines start with an address that is **not** your phone's or computer's, the same
  one for both (a private one such as `10.…` or `100.64.…`, or a public one that belongs to
  Railway or a CDN), Zasya is counting a hop inside Railway as the visitor: every visitor would
  share one set of limits, and a few failed sign-ins or rejected photos from anyone would block
  everyone. Check that `ZASYA_CLIENT_IP_HEADER=X-Real-IP` is set (spelled exactly) and deployed. If
  it is and the lines are still wrong, ask Railway's support which header carries the visitor's
  address on your service.

- **Check that a visitor can't pretend to be someone else.** On your computer, in a terminal
  (Windows has `curl.exe` built in):

  ```bat
  curl.exe -H "X-Real-IP: 203.0.113.7" -H "X-Forwarded-For: 203.0.113.8" https://<something>.up.railway.app/healthz
  ```

  The newest request line in the Deploy Logs must start with your computer's address, **not** with
  `203.0.113.7` or `203.0.113.8`. Either of those would mean that anyone could pick their own
  address and dodge the limits. (`203.0.113.7` means Railway passed your made-up `X-Real-IP` on:
  delete the `ZASYA_CLIENT_IP_HEADER` variable, deploy, and ask Railway's support.)

## 9. Moderator and App Review accounts

These are made on the server itself, through Railway's command-line tool.

1. Install it (needs Node.js): `npm i -g @railway/cli`
2. `railway login` (opens the browser), then in the Zasya folder `railway link` and pick the
   project, the `production` environment and the Zasya service.
3. `railway ssh` opens a shell on the server. The first time, it asks to register an SSH key: say
   yes. (No key yet? Run `ssh-keygen -t ed25519`, press Enter at each question, then
   `railway ssh` again.)
4. In that shell:

   ```sh
   python /app/server/server.py --create-moderator
   ```

   The first line must say `Create a moderator account in /data/zasya.db`. If it names another
   file, press Ctrl+C, run `export ZASYA_DATA=/data ZASYA_RUN_AS=zasya`, and try again.
   It asks for a username, an email and a password (twice; the password isn't shown).
5. The account for Apple's reviewers (see README, *App Store review account*):

   ```sh
   python /app/server/server.py --create-reviewer
   ```

6. `exit` closes the shell.

Then sign in at `https://<something>.up.railway.app/admin.html`.

The other account commands work the same way (`--list-moderators`, `--make-moderator NAME`,
`--remove-moderator NAME`, `--remove-reviewer NAME`). One command without opening a shell:
`railway ssh -- python /app/server/server.py --list-moderators`.

Railway's docs: [CLI](https://docs.railway.com/guides/cli), [railway ssh](https://docs.railway.com/cli/ssh).

## 10. Backups and downloading data

**What Zasya does by itself** (`ZASYA_BACKUP_KEEP=7`): every day it copies the database to
`/data/backups/zasya-YYYYMMDD.db` and keeps the last 7. The copy is made with SQLite's backup
function while the server runs, so it is always a complete, consistent database. It never slows down
visitors. Backups are never served on the website.

**But these copies are on the same disk.** If the volume were lost, they would be lost with it. So
**download a copy now and then** (weekly is good), and keep it private: it holds email addresses and
password hashes. Delete downloaded copies after 30 days at most, and delete one-off (`--backup`) and
`zasya-before-restore-*.db` copies in `/data/backups` within 30 days too: the privacy policy (6.13)
promises that deleted data is gone from every copy within 30 days.

With the Railway CLI (in the Zasya folder, after `railway link`):

```bat
railway volume files list /backups
railway volume files download /backups/zasya-20261016.db .
```

(Paths here start at the volume: `/backups` is the server's `/data/backups`. If a path isn't found,
`railway volume files list /` shows what is there.)

The photos are plain files in the `uploads` folder of the volume. To copy all of them:

```bat
railway volume files download /uploads .\zasya-uploads
```

Another way, with the SSH key from step 9, is `scp` (built into Windows). The user name is your
railway.app address:

```bat
scp <something>.up.railway.app@ssh.railway.com:/data/backups/zasya-20261016.db .
scp -r <something>.up.railway.app@ssh.railway.com:/data/uploads .\zasya-uploads
```

**A fresh copy right now** (for example before a big change):

```bat
railway ssh -- python /app/server/server.py --backup /data/backups
```

It prints the name of the new file (`zasya-YYYYMMDD-HHMMSS.db`); download it as above. These one-off
copies are never deleted automatically.

**Putting a copy back** (restore):

1. If the copy is on your computer, upload it:
   `scp .\zasya-20261016.db <something>.up.railway.app@ssh.railway.com:/data/backups/restore.db`
2. `railway ssh -- python /app/server/server.py --restore /data/backups/restore.db`
   It first saves the current database as `/data/backups/zasya-before-restore-….db`, then puts the
   copy in place.
3. Restart the server: service → **Deployments** → the newest deployment's **⋮** menu →
   **Redeploy** (or press Ctrl+K and choose Restart). Photos uploaded after the copy was made are
   removed at that start, because no report refers to them any more.

**Railway's own volume backups** (service → **Backups**: daily, weekly or monthly snapshots of the
whole volume, photos included) would be a good second layer. Railway's documentation doesn't say
which plans have them, and Railway's support answers say Pro only. If the Backups tab works on your
plan, turn on a daily schedule; if not, rely on the downloads above.

Railway's docs: [volume CLI](https://docs.railway.com/cli/volume),
[volume backups](https://docs.railway.com/reference/backups).

## 11. The app: build and TestFlight

1. `mobile/eas.json` sets `EXPO_PUBLIC_API_URL` to `https://zasya.mn` (no `/` at the end) in every
   profile. If the address ever changes, change it there, commit and push.
2. In the `mobile` folder:

   ```bat
   npx eas-cli@latest login
   npx eas-cli@latest init
   ```

   `init` links the app to a project in your Expo account and writes its ID into `app.json`; commit
   that too.
3. Build for the App Store:

   ```bat
   npx eas-cli@latest build -p ios --profile production
   ```

   EAS asks you to sign in with your Apple Developer account and can create the certificates for you.
   The build runs on Expo's servers.
4. Send it to Apple:

   ```bat
   npx eas-cli@latest submit -p ios
   ```

   Pick the build you just made. If App Store Connect has no app for `mn.zasya.app` yet, create it
   there (or let EAS create it, if it offers). After Apple processes the build (usually 10–15
   minutes), it appears in **TestFlight**.
5. Testers: in [App Store Connect](https://appstoreconnect.apple.com) → your app → **TestFlight** →
   **Internal Testing** → create a group and add testers. Internal testers are people in your App
   Store Connect team (up to 100); they need **no App Review**. They install the **TestFlight** app
   on their iPhone and accept the invitation. (External testers, people outside your team, need
   Apple's beta review first.)
6. Once Apple has released the app on the App Store: set the Railway variable
   `ZASYA_APP_STORE_URL` to its page (`https://apps.apple.com/app/id` followed by the app's *Apple
   ID* from App Store Connect → App Information) and click **Deploy**. The website's *Report with
   the app* window then links to it instead of saying "coming soon".

The address is built into the app. If it changes (a custom domain), you need a new build.

Expo's docs: [EAS Build setup](https://docs.expo.dev/build/setup/),
[EAS Submit for iOS](https://docs.expo.dev/submit/ios/).

## 12. Releasing an update

1. Work on `main` as usual, and push it.
2. Test locally (`start-server.cmd`, and the tests in README → *Tests*).
3. When it's good: `git push origin main:release`
4. Railway sees the new commit on `release`, builds it and swaps it in. With a volume there are
   **a few seconds of downtime**: the old version must stop before the new one can use the disk. Data
   is kept. The old version stops at once, unless it is still sending an email (then it gets up to
   the 15 seconds of `RAILWAY_DEPLOYMENT_DRAINING_SECONDS` to finish).

If a release is bad: in **Deployments**, open an earlier deployment's **⋮** menu → **Rollback**.
That brings back its code and its variables; the data on the volume stays as it is. Then also
point `release` back, so the next push doesn't bring the bad version again
(`git push --force origin <good-commit>:release`). Railway's docs:
[deployment actions](https://docs.railway.com/deployments/deployment-actions).

A redeploy that changes only variables doesn't need a push: change them, then click **Deploy**.

## 13. Costs

You pay US$5 a month for Hobby. That includes US$5 of usage; only usage beyond it costs extra.
Usage is measured by the minute:

| What | Price (Railway) | Zasya, quiet first month |
|---|---|---|
| Memory | US$10 per GB per month | about 0.06 GB idle, 0.2–0.3 GB after photo uploads: about US$1–3 |
| CPU | US$20 per vCPU per month | almost nothing while idle |
| Volume | US$0.15 per GB per month | 1 GB of photos: US$0.15 |
| Outgoing traffic | US$0.05 per GB | 10 GB of photos viewed: US$0.50 |

(Memory figures measured on a test start with `ZASYA_PHOTO_SLOTS=2`: a photo from the app, which
sends 2400 px, peaked at about 0.25 GB; a full 12-megapixel upload at about 0.3 GB.) So a quiet
month should stay within the US$5. Those are peaks: after each photo the server hands the memory it
needed back (`malloc_trim`), and the Dockerfile keeps glibc to 2 memory pools and OpenCV and NumPy
to one thread each (`MALLOC_ARENA_MAX`, `OPENBLAS_NUM_THREADS`, `OMP_NUM_THREADS`). Without that,
memory stayed near its busiest level, around 0.5 GB, between uploads.

**Where to see it:** the workspace **Usage** page (what this month has cost so far), and the
service's **Metrics** tab (memory and CPU over time).

**When to change something:**

- Memory stays high, or uploads say "The server is busy": Hobby allows much more memory, you just
  pay for it. Raise `ZASYA_PHOTO_SLOTS` to `3` if many people upload at once.
- The volume gets near 5 GB (Hobby's maximum): Pro allows larger volumes.
- You want Gmail SMTP instead of Resend, Railway's own volume backups, or more than 2 custom
  domains: that's the Pro plan (from US$20 a month; see Railway's
  [plans](https://docs.railway.com/reference/pricing/plans)).

## 14. Your own domain, later

1. Service → **Settings** → **Networking** → **Custom Domain**: enter e.g. `zasya.mn`.
2. Railway shows a **CNAME** and a **TXT** record. Add both at your DNS provider. Railway then gets
   an HTTPS certificate by itself (usually within an hour; DNS changes can take up to 72 hours to
   reach everyone). Hobby allows 2 custom domains per service.
3. Change `ZASYA_PUBLIC_URL` to `https://zasya.mn` and deploy.
4. Put the new address in `mobile/eas.json`, build again, and send the new build to TestFlight /
   the App Store.
5. **Keep the railway.app address** as well: app versions already on phones still use it.
6. In your tile provider's dashboard, allow the new domain too. In App Store Connect, update the
   privacy policy address (`https://zasya.mn/privacy.html`).

People signed in on the website must sign in again on the new address (cookies belong to one
address).

Railway's docs: [working with domains](https://docs.railway.com/networking/domains/working-with-domains).

## 15. Privacy policy

`web/privacy.html` names Railway (servers in Singapore), Resend and Cloudflare, and the company from
`company.txt` (fill it in before App Review). Railway keeps the server log, which contains visitors'
IP addresses, for 7 days on Hobby; the policy says so. If you change providers, change the policy
(README → *App Store*).

## Troubleshooting

**The build stops after `Photo checks:` with an `ImportError` such as `libGL.so.1` or
`libgthread-2.0.so.0`.** OpenCV needs a system library that the base image lacks. In the
`Dockerfile`, add this line right before the `RUN pip install` line, push to `release` again:

```dockerfile
RUN apt-get update && apt-get install -y --no-install-recommends libglib2.0-0 && rm -rf /var/lib/apt/lists/*
```

**The deploy crashes with `ERROR: /data is not a volume ...`.** No volume is connected to the
service: add one mounted at `/data` (step 5), then deploy again. Zasya refuses to start without
it, because the database and photos would otherwise be kept inside the container and deleted at
the next deploy.

**The deploy crashes with `ERROR: the volume is mounted at ..., but Zasya keeps its data in /data`.**
The volume's mount path is wrong: open the volume, set its **Mount path** to `/data`, and deploy
again.

**The deploy fails its health check.** Read the Deploy Logs from the top. Common causes: one of the
`ERROR` lines above, or the server stopped on a setting (`ZASYA_RUN_AS=...: there is no such user`
means the `Dockerfile` was changed).

**"Application failed to respond".** The domain points at the wrong port. Use the port from the
log line `Zasya running on http://localhost:<port>` as the domain's port (Settings → Networking).

**Emails don't arrive.** Look in the Deploy Logs for `could not be sent via Resend:`. `HTTP 403`
usually means the domain isn't verified yet, or `ZASYA_RESEND_FROM` isn't at that domain.
`could not be sent via smtp...` with a timeout: SMTP is blocked on Hobby; use Resend.

**The first request after a quiet hour fails with 502.** Serverless is on: turn it off (step 4).

**Everyone hits "Too many requests" together, or uploads stop for everyone.** All visitors look like
one network: see "Check that Zasya sees who visits" in [step 8](#check-it-in-a-browser).
