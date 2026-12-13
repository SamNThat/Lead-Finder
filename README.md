# Lead finder

Finds Greater Manchester companies, scores them, writes a draft for the good ones and waits for
you to press Approve. History and settings are saved in the `SamiLeadFinder` folder inside your
Windows user folder, so closing the app or replacing it with a newer version loses nothing.

## Start it (Windows)

1. Install Python from python.org/downloads. Tick "Add to PATH".
2. Right-click the zip, choose **Extract All** (it will not run from inside the zip).
3. Double-click **Start.bat**. The first start takes a minute or two. Your browser then opens.
4. Keep the black window open. Closing it stops the app.

## Get your two keys (needed even for practice)

- **Claude:** platform.claude.com. Add credit on the Billing page (minimum $5), then create an API key.
  Make sure web search is allowed for your account.
- **Companies House (free):** developer.company-information.service.gov.uk. Register, create a
  "live" application, then create a **REST** key.

Paste both into **Settings** and save. Searching starts on its own.

## Set up your business email

1. Buy a new domain just for outreach, not samifr.com, so complaints cannot hurt your main one.
2. Sign up for Google Workspace (Business Starter) with that domain.
3. In the Google admin console, turn on DKIM for Gmail, and add the SPF and DMARC records it
   suggests. These are ID checks that tell other mail servers the email really is from you.
4. In your new Google account, turn on **2-Step Verification**, then create an app password at
   myaccount.google.com/apppasswords.
5. In Settings, enter the address and app password, save, then press **Send a test to myself**.

## Going live

1. Stay in practice mode until you like the drafts. Edit "About you" to change how they sound.
2. Set "Emails to send per day" to 5, untick Practice mode and save. Raise the number over a few weeks.
3. Add your employer's website, and its clients and competitors, to "Websites never to contact".
4. Check the **Sent** page. The app reads your inbox (read-only, every ten minutes) and marks replies,
   "no thanks" answers and bounced addresses by itself. It adds opt-outs and bounces to the
   do-not-contact list. You can still press **Interested**, **Said no** or **Mark as won** by hand.
   It needs IMAP switched on in your mailbox (on by default in Google Workspace).

## Finding more clients

- **Today** shows your pipeline (found, checked, emailed, replied, interested, won) and which kinds of
  business actually reply, so you can search for more of those.
- **Find more clients** on Today: type a business type and a place ("dental practices", "Leeds") and the
  app searches for them next. **Find more like this** on any lead does the same for lookalikes.
- **Settings > Who to find**: add areas outside Greater Manchester, or more business types. The app works
  round your lists on its own.
- **Follow-ups**: five days after an email with no reply, the app writes one short follow-up, in the same
  email thread. It waits in Approvals marked "Follow-up", and nothing is ever sent without your approval.
  Each company gets at most one. Turn it off in Settings.
- **Notes** on each lead, and **Export CSV** on the Leads and Sent pages.

## What to expect

- It only works while the app is open and the computer is awake.
- Many companies will show "cannot email": no number on their site, a sole trader, or no address
  on their own domain. That is deliberate. You can check one yourself and enter its company number.
- The score: app need 20, AI automation 20, portfolio match 25, able to pay 15, easy to reach 10,
  local 10. A company with its own tech team loses 20.
- The Claude cost shown is an estimate. The Claude console has the real figure.
- Do not send through Resend: its rules ban cold outreach. Mail providers also forbid bulk
  unsolicited email, so keep volume low. This app is not legal advice.

## For tinkering

    pip install -r requirements.txt -r requirements-dev.txt
    pytest
