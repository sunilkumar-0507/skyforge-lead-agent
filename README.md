# Skyforge lead agent

An AI agent that finds businesses around the world that need digital work (a website, an online store,
digital marketing, a portfolio site, online booking or custom software), works out which of those services
each one needs, writes them a personal email with Claude, waits for your approval on a web dashboard, sends
slowly from a warmed-up mailbox, follows up, and keeps the conversation going when they reply.

```
Find (Google Places) -> Audit site + find email -> Score + match services -> Claude drafts -> YOU APPROVE -> Send
  -> Follow up -> They reply -> Claude drafts your answer -> YOU SEND -> Nudge if they go quiet -> Pipeline + reports
```

Nothing is ever sent without your approval on the dashboard.

## What it costs (about ₹600 to ₹1,500 a month)

| Part | Service | Monthly cost |
| --- | --- | --- |
| Scheduler | GitHub Actions (private repo: 2,000 free minutes a month, the agent uses about 700) | ₹0 |
| Database | Supabase free Postgres | ₹0 |
| Dashboard | Render free web service (sleeps when idle, wakes in about a minute) | ₹0 |
| Lead discovery | Google Places API (New). Agent stops at 900 calls a month, inside the 1,000 free | ₹0 |
| Website speed check | Google PageSpeed Insights API | ₹0 |
| Writing emails | Claude Sonnet 5.5 ($2 / $10 per million tokens), about 500 leads a month | about ₹300 to ₹700 |
| Labelling replies | Claude Haiku 5.5 ($0.10 / $0.50 per million tokens) | under ₹20 |
| Outreach mailbox | Zoho Mail Lite, 1 user (₹59 a month, billed yearly) | ₹59 |
| Domain | one `.com` or `.in` domain for Skyforge (approx. ₹700 to ₹1,200 a year) | about ₹100 |

Prices were checked in December 2026. Google needs a billing card on file even for the free tier; set a budget alert of ₹500 in Google Cloud so you are never surprised.

## Why not your personal Gmail?

Cold email from a personal Gmail breaks Google's terms and can get the account you rely on suspended.
Use a separate domain for Skyforge (for example `skyforge.in` or `getskyforge.com`) with one Zoho mailbox on it.
If that domain ever gets a bad reputation, your personal email is untouched.

## Setup, step by step (about 2 hours)

### 1. Domain and mailbox (day 1, then wait 2 to 3 weeks)
1. Buy a domain for Skyforge from any registrar (GoDaddy, Hostinger, Namecheap, Cloudflare).
2. Sign up for **Zoho Mail Lite** (India data centre, zoho.in) with that domain and create one mailbox, e.g. `sunil@yourdomain`.
3. In your domain's DNS, add the records Zoho shows you: **MX**, **SPF**, **DKIM**, and add a **DMARC** record:
   `_dmarc` TXT `v=DMARC1; p=none; rua=mailto:sunil@yourdomain`
4. In Zoho, turn on two-factor login and create an **app-specific password** for the agent. Turn on IMAP access.
5. **Warm the mailbox by hand for 2 to 3 weeks**: send a few normal emails a day to friends and clients and get replies.
   Set `WARMUP_START_DATE` to the day you start the agent. It sends 5 a day in week 1, 10 in week 2, up to 25 a day.

### 2. API keys
- **Claude**: create an API key at [platform.claude.com](https://platform.claude.com), add ₹500 to ₹1,000 of credit, and set a monthly spend limit.
- **Google Places + PageSpeed**: in Google Cloud Console create a project, enable *Places API (New)* and *PageSpeed Insights API*,
  create one API key restricted to those two APIs, and add a budget alert.

### 3. Database
Create a free project at [supabase.com](https://supabase.com). Copy the **connection string** (Session pooler, URI) into `DATABASE_URL`.

### 4. GitHub Actions (runs the agent)
In this repo: **Settings → Secrets and variables → Actions**.

Secrets: `DATABASE_URL`, `ANTHROPIC_API_KEY`, `GOOGLE_PLACES_API_KEY`, `PAGESPEED_API_KEY`, `MAIL_PASSWORD`, `SECRET_KEY` (any long random text).

Variables: `SENDER_NAME`, `SENDER_EMAIL`, `MAIL_USERNAME` (same as SENDER_EMAIL), `SENDER_ADDRESS` (a postal address is legally required in US emails), `REPORT_EMAIL` (your Gmail), `PUBLIC_URL` (dashboard address, step 5), `WARMUP_START_DATE` (YYYY-MM-DD).

The workflow in `.github/workflows/agent.yml` then runs every 2 hours on weekdays, sends a daily report at 9:00 IST and a weekly report on Monday.
You can also run any step by hand from the **Actions** tab (Run workflow).

### 5. Dashboard (approve emails from your phone)
On [render.com](https://render.com) create a free **Web Service** from this repo:
- Build command: `pip install -r requirements.txt`
- Start command: `python -m skyforge dashboard`
- Environment: the same values as above, plus `DASHBOARD_USER` and a strong `DASHBOARD_PASSWORD`.

Put the Render address (e.g. `https://skyforge-leads.onrender.com`) in the `PUBLIC_URL` variable. It is used for the dashboard link in reports and for one-click unsubscribe links.

### 6. Choose your targets
Edit `targets.toml`: niches, cities, countries and the services to pitch to each niche. It ships with 13 niches
across India, Singapore, Dubai, the UK, the US and Europe (about 75 Places calls a month). After a few weeks, keep
the niches and cities that reply and drop the rest.

## Which service gets pitched

After the website audit, each lead is matched to up to 3 services, best first, and the first email pitches only
the top one (follow-ups can try the others). Every match has a reason the agent actually saw:

| Service | Pitched when |
| --- | --- |
| Online store (`ecommerce`) | a shop-type business with no website, or a site where customers can't order |
| Portfolio site (`portfolio`) | a creative or expert business (designer, photographer, architect) with no site |
| Online booking (`booking`) | an appointment business (clinic, salon, gym) with no booking on its site |
| Website (`website`) | no site, a broken site, or one that is slow, insecure or not mobile-friendly |
| Digital marketing (`digital_marketing`) | very thin page or no title (hard to find on Google), or a busy business that could win more from search |
| Custom software (`saas`) | a busy business of a type that often runs on spreadsheets (logistics, institutes, clinics, real estate), when listed in `targets.toml` |

The match shows on the dashboard next to each draft.

## When someone replies

1. The agent reads the mailbox every run. Bounces and opt-outs are suppressed for good; every other reply stops
   the cold follow-ups.
2. Claude labels the reply and drafts your answer for *interested*, *question*, *not now* and *wrong person*.
   Interested replies and questions also email you an alert.
3. Open **Replies** on the dashboard, edit the draft, and press **Send reply**. It goes out at once from your
   outreach mailbox, threaded under their email, and a copy lands in your Zoho Sent folder.
4. If they go quiet after your answer, a nudge is drafted after 4 days, then another after 10 (`NUDGE_DAYS`).
   After a "not now", a friendly check-in is drafted 60 days later (`CHECKIN_DAYS`).
   Nudges wait on the **Replies** page for your approval, then go out in the lead's business hours.
5. Move the lead through meeting, proposal, won or lost on its page; won and lost stop all nudges.

## Run it on your own computer

```bash
python -m venv .venv && source .venv/bin/activate    # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env      # fill it in
python -m skyforge run --no-send   # find, audit, score and draft without sending
python -m skyforge dashboard       # open http://localhost:8000
```

Commands: `init-db`, `source`, `audit`, `score`, `draft`, `send`, `inbox`, `followup`, `report daily|weekly`, `run`, `dashboard`.

## How a lead is scored (0 to 85, emails go to 60+)

| Signal | Points |
| --- | --- |
| No real website (none, or only Facebook/Instagram/Justdial) | 35 |
| Website down or broken | 30 |
| Website problems (no HTTPS, not mobile friendly, slow, outdated, no contact form): 10 each | up to 25 |
| Active business: 20+ Google reviews (8 for 5 to 19) | 15 |
| Business email found on their site (10 for a Gmail-type address) | 15 |
| Priority niche from `targets.toml` | 10 |
| Country in `allowed_countries` | 10 |

Good leads with no email go to the **Contact by hand** page with their phone number.

## Safety and compliance built in

- Every email carries your name, Skyforge, your postal address and an opt-out line; a `List-Unsubscribe` header and one-click unsubscribe link are added.
- "unsubscribe", "stop" or "no thanks" replies, unsubscribe clicks and bounces add the address to a permanent suppression list.
- Follow-ups stop as soon as someone replies.
- Sends only on weekdays, 9 AM to 5 PM in the recipient's time zone (for the US, only when it is business hours on both coasts), with gaps between emails and a daily cap.
- Sending pauses by itself if more than 5% of emails bounce; resume from the dashboard after checking.
- EU/UK leads are only emailed at business-domain addresses (GDPR / UK PECR). Canada is excluded by default (CASL).
- India's DPDP Rules take full effect around May 2027; the agent already gives notice, opt-out and keeps only business contact data.
- The agent never sends LinkedIn, Instagram or WhatsApp messages and never makes calls. Automating those breaks platform rules (account bans) and call-consent laws (TCPA in the US, TRAI DND in India).

This is practical guidance, not legal advice.

## Tests

```bash
pip install -r requirements.txt
python -m pytest
```
The tests fake Google, Claude and the mailbox, and run the whole pipeline from sourcing, through a reply,
your answer and a nudge, to a won deal.
