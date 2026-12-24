# Gold price monitor

Checks MNT.TO and ZGLD.TO every 5 minutes, 9:30 AM to 5:00 PM Toronto time on TSX trading days. Sends a Telegram alert when MNT is at least CA$0.01 above ZGLD, and rearms when MNT falls to or below ZGLD. Also sends price updates and VOO closing messages.

## Setup
1. Create a private GitHub repository. Extract this ZIP and upload all files including the hidden `.github/workflows/monitor.yml` directory to the default branch. Git CLI is recommended to preserve hidden files.
2. Follow the activation instructions at https://www.callmebot.com/blog/free-api-whatsapp-messages/ to authorize messages to your own WhatsApp number and obtain an API key. This is a third-party service, not an official WhatsApp API.
3. GitHub repository Settings > Secrets and variables > Actions > New repository secret: add WHATSAPP_PHONE (international format, e.g. +14165550123) and WHATSAPP_API_KEY (your CallMeBot key).
4. Ensure Actions are enabled and the workflow can write to the default branch (branch protection may prevent state commits).
5. Test the gateway using the instructions on the CallMeBot site, then Actions > Gold Price Monitor > Run workflow during market hours. Inspect logs. The monitor only sends when the crossover condition is met.

CallMeBot receives your phone number, API key and alert text. Its free service, activation availability and response format may change. The script expects a response containing “message queued”; queueing is not proof of delivery. Live integration has not been tested.

## Limitations
Free Yahoo Finance data may be delayed, missing, or rate limited. GitHub scheduling may be delayed or skipped. The weekday schedule includes holidays, but stale quotes are rejected. Outside-market jobs still consume some runner time. At 23 weekdays and 27 scheduled jobs/day, one minute per job is about 621 minutes; longer jobs increase usage. Check your account's free allowance and billing settings. A successful notification followed by a failed state commit can cause a duplicate. Crossovers between checks can be missed. No live integration test was performed.

## VOO morning update
The same workflow sends VinFast (NASDAQ: VOO) price in USD and percentage change versus previous close once per weekday, on the first successful check at or after 10 AM Toronto time. If data or delivery fails, it retries on subsequent market-hours runs. No extra secrets are needed. Preserve your existing state.json when upgrading to avoid resetting crossover state. The updated schedule runs at :00, :30 and :40; the first gold check is normally 9:40 AM. Holidays with stale quotes are skipped by the quote validation.
