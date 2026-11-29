# Kampala Mart — Render deployment

This package keeps the supplied storefront design and adds server-backed accounts, shared listings, PostgreSQL-backed shop data and photos, owner permissions, and three country markets: Uganda, Kenya, and Tanzania.

## Deploy on Render

1. Extract this package and put its files at the root of a private GitHub repository.
2. In Render, choose **New > Blueprint**, connect that repository, and deploy `render.yaml`.
3. This Blueprint provisions a **Free** web service and **Free Render Postgres** database. Products, accounts, settings, chats, notifications, and uploaded images are stored in Postgres, so they survive the web service sleeping/restarting. The free web service sleeps after 15 minutes idle and may take about a minute to wake. The free database is only for trying the service: it has 1 GB, expires after 30 days, has no backups, and after the expiry grace period Render deletes it. Upgrade the database before that deadline if you want to keep data. Render documents free-plan limits [here](https://render.com/docs/free).
4. After the service is created, open its **Environment** page and set:
   - `OWNER_PHONE`: the owner's full phone number in international format, digits only (for example `2567...`).
   - `OWNER_PASSWORD`: a new, unique password of at least 12 characters.
5. Keep those values private. Do not put them in HTML, GitHub, or chat. Use **Save, rebuild, and deploy**, wait for the service to become Live, and check `https://YOUR-SERVICE.onrender.com/api/health`. The health response should report `"storage":"render-postgres"`.
6. Open the service URL, choose the market if needed, and sign in with `OWNER_PHONE` and `OWNER_PASSWORD`. The owner uses the same account when switching markets, but the app signs out on a market change and asks the owner to sign in again.

Render account, domain, and plan charges are controlled by the account owner. Have the adult who manages the marketplace set up Render, payment-provider accounts, and advertising accounts.

## How the three markets work

- On first use, a Kampala Mart country chooser asks the visitor to select Uganda, Kenya, or Tanzania. The selected market is shown in the desktop header; on phones it is available in the **Menu** drawer. The existing footer selector remains. Changing markets signs out and loads that market. Existing accounts can log in again with the same phone and password; login does not create an account. Register only if that phone has never been registered.
- Live products, banners, categories, locations, settings, fees, ads, support records, boost requests, and OneSignal broadcasts are stored by country. A user's shop feed only returns live products from the selected market. New product uploads are tagged with the selected market; paid listings remain private until payment and owner approval.
- Uganda uses UGX, Kenya KES, and Tanzania TZS. Product prices use the local market currency: UGX in Uganda, KES in Kenya, and TZS in Tanzania. Listing and boost fees use UGX in Uganda and USD in Kenya and Tanzania. These are separate currencies; the app does not convert product prices using exchange rates. The owner can edit fee tiers and boost amounts in the selected market.
- Starter locations are included for each market. The owner can edit the selected market's locations and categories in **Owner Panel > Locations / Categories**; those lists are saved on the server and used in listing forms after the shop refreshes. Registration and sign-in accept an international phone number; include its country code when it differs from the selected shop.
- The selector is manual. The site does not collect IP location. English remains the default; the site's existing language control can still be used.

## Listings, approvals, chat, and owner changes

- **Free listings:** set the selected market to Free in **Owner Panel > Payments Settings**. New seller listings in that market publish immediately.
- **Paid listings:** set that market to Paid, set its fee tiers, and select Manual or Automatic payments. Paid listings stay hidden until the required payment is verified and the owner approves them. The fee is calculated on the server.
- The owner panel saves banners, social links, bank instructions, OneSignal settings, ads, categories, locations, fees, and boost amounts against the selected market. Changes are saved server-side and show to other visitors on their next successful shop-data sync; network delay means a one-second update is not guaranteed.
- Product photos and optional profile photos are validated and stored as images in Postgres. A profile photo appears as the account avatar; leaving it blank keeps the initial-letter avatar. Seller listing updates are limited to that seller's own products.
- Chat messages are stored on the server and visible to the other conversation participant when their app syncs. Opening **Messages / My Chats** records the latest message as read on the server; the message badge counts unread messages. Opening the notification bell marks the current account's notifications read.
- Boost requests are stored on the server. Boost fees use UGX in Uganda and USD in Kenya/Tanzania. Boost payment currently uses manual proof and owner review; automatic boost collection is not offered. The owner can approve or reject requests in the selected market.

## Payments by market

- **Uganda:** listing fees and boosts use UGX. MTN MoMo, Airtel, or bank can be used where enabled/configured. Manual bank or mobile-money instructions are editable for Uganda.
- **Kenya and Tanzania:** product prices use KES/TZS, but listing and boost fees are in USD. Listing checkout only offers bank payment. Configure each market's bank instructions for Manual mode or that bank's compatible API for Automatic mode. Uganda's bank details are not copied into Kenya or Tanzania.
- The bank API connector uses a generic contract because each bank exposes a different API. The API must accept an authenticated JSON `POST` to **Bank API URL** with `phone`, `amount`, `currency`, `countryCode`, `reference`, `externalId`, and `description`. In Kenya/Tanzania, listing fee amounts are sent with `currency: USD`; Uganda listing fees use `UGX`. The API must respond with a payment reference. Set **Bank status URL** with `{reference}` where appropriate. The status endpoint should return a JSON `status` such as `SUCCESSFUL`, `COMPLETED`, `PAID`, `FAILED`, or `CANCELLED`. Set **Bank health URL** to a GET endpoint that returns 2xx, then use **Test API Connection**. Your bank's documentation may require a small provider-specific adapter before this generic connector can be used for real transactions. Do not accept real payments until a sandbox transaction and status check both pass.
- Automatic provider credentials stay on the server. Manual mode records the seller's payment reference/proof and waits for the owner to review it.

## OneSignal, Google Ads, and social links

- Configure OneSignal's App ID and REST key under the selected market in the Owner Panel. Browser subscriptions are tagged with the selected country; broadcasts target the matching tag. Users need to open the site in each selected market for the browser's OneSignal subscription to receive that market tag.
- Google AdSense still requires an approved account and site verification. A publisher ID by itself does not activate ads. Ad settings are saved per market.
- Social links and banner content are saved per market and read from the shared server data.

## Where the database and photos are stored

On Render, `DATABASE_URL` connects the app to a Blueprint-managed Postgres database. Marketplace state is saved as JSONB and photos are stored as database image blobs. This avoids Render's temporary web-service filesystem for uploaded data. The included Blueprint uses Free Postgres (1 GB), which expires after 30 days and has no backups. Export/back up the data and upgrade the database before it expires; do not use the free database for long-term public-shop records. A paid web service is not required just to keep the free web service and database connected, but the free web service sleeps when idle. Local runs without `DATABASE_URL` continue to use `data.json` and an `uploads/` folder in `DATA_DIR`.

## Install as an app

Open the live HTTPS site in Chrome and choose **Install app** on desktop, or **Add to Home screen / Install app** on Android. The package includes a web app manifest and service workers. Publishing through Google Play is a separate process and is not done by this Render package.

## Before opening to the public

A full browser refresh signs the current user out and asks them to sign in again. Products and shop data remain on the server; refreshing does not delete them. The package is prepared for deployment but is not itself deployed. After deployment, the owner still needs to set the Render secrets, review country-specific bank details and fee tiers, configure real provider and OneSignal credentials, and test those services on the live HTTPS site. On Free Render, plan for a roughly one-minute cold start after 15 minutes of inactivity, and upgrade the expiring database before day 30 to keep its data. Free-tier use is for testing/preview, not a dependable public launch. Review privacy, seller, refund, and marketplace rules with the marketplace's adult owner before launch.

To run locally, use Python 3: `python server.py`, then open `http://localhost:10000`. Set `DATA_DIR` to a writable folder for local persistence.


## FIX v14.3-fixed - country-switch crash (React #301)

What was wrong: entering another country shop crashed with `Minified React error #301`
even though `/api/shop` returned 200. Root causes fixed in this package, layout unchanged:

1. `Clear saved app data & retry` only cleared caches/service-worker, NOT `localStorage`.
   The bad `km_country` / session stayed, so the crash replayed on every reload. It now
   clears those keys, resets country to UG, unregisters the SW, clears caches, and
   navigates to `/?fresh=1`.
2. `switchCountry()` awaited `POST /api/auth/logout` before saving the new country.
   The early auth check can `location.reload()` on 401 first, restarting the app with
   the OLD country mid-switch. It now saves the NEW country first, logs out best-effort
   via `sendBeacon` (never awaited), and does a hard `location.replace('/?fresh=...')`.
3. The service worker could serve the previous country's cached shell. `?fresh=` now
   bypasses the cache, and the shell/SW/manifest are served `no-store` by `server.py`.
4. Added missing `icon-192.png` / `icon-512.png` / `icon.png` (your KM logo) - the
   splash screen referenced them but they were not in the package.

Redeploy: push these files, in Render use Manual Deploy > Deploy latest commit
(or New Blueprint if this is a fresh service). Then hard-refresh `/?fresh=1` once
on your phone - do NOT just reload, or the old SW shell may come back.


## FIX v14.8-fixed - #301 persists because STALE CODE keeps running

Proof: in v14.7, every render call goes through sanitized Mc (verified: zero
direct createElement calls, zero positional-children calls in the app render
code), and the sanitizer makes #301 impossible. A #301 after deploying v14.7
therefore means the browser/installed PWA is still serving an OLD index.html
from its service-worker cache, and redeploys never reach the screen.

v14.8 ends that loop:
- The Error Boundary now PRINTS the running build ("Build: v14.8-fixed").
  If a future screenshot shows any other build, the device is running old
  saved code - uninstall the installed app, do not just refresh.
- The ?fresh= escape now fires on ANY ?fresh= value (it used to require
  fresh=1 and only worked by luck when timestamps started with 1).
- All "restart" paths now use canonical /?fresh=1.
- The "Clear saved data" button now really wipes localStorage/sessionStorage
  before navigating to /?fresh=1.
- The service worker's ?fresh= branch now has a cache fallback instead of a
  bare fetch that could reject with nothing; shell cache bumped to
  km-shell-v148-fixed; SW registration bumped to /sw.js?v=148.
- Kept: all v14.6 guards, KmTxt #301 sanitizer, Mc -> React.createElement,
  real-class boundary, all v14.3 fixes. No layout/design changes.

HOW TO VERIFY AFTER DEPLOY (important): do NOT just refresh. If you ever
installed the app (Install App button / Add to Home Screen), UNINSTALL that
installed app first - it holds old code. Then open the website in the
browser at https://kampala-mart-0eu9.onrender.com/?fresh=1 . If any error
screen appears, it must say v14.8-fixed.
