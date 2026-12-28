# Put hookday.in live on Render

Hookday runs as one Render web service in **Singapore**, the closest region to India, with a 1 GB disk for its database. `render.yaml` in this repository describes the whole setup, so Render builds it from a few clicks.

**Cost:** about **$7.25 a month**: the smallest paid web service ($7) plus 1 GB of disk ($0.25). The free plan can't keep a disk, so it would lose every Instagram connection on each restart.

## 1. Before you start

- Make the GitHub repository **private** (Settings, then General, then Danger zone, then Change visibility). Render can deploy private repositories.
- Have access to the DNS settings for hookday.in, at the place you bought the domain.

## 2. Create the service

1. Sign up at render.com with your GitHub account.
2. Click **New**, then **Blueprint**, and connect the `tryhookday` repository. Give Render access to that repository only.
3. Render reads `render.yaml` and shows one web service, **hookday**, in Singapore with a disk.
4. It asks for `INSTAGRAM_APP_ID` and `INSTAGRAM_APP_SECRET`. Leave them empty if the Meta app isn't ready. Hookday then shows "Connecting Instagram is being set up" and keeps the file upload.
5. Click **Apply**. The first deploy takes a few minutes. Render creates `HOOKDAY_SECRET_KEY` and `HOOKDAY_TOKEN_KEY` for you. Don't change or delete them later: a new token key means every brand has to connect Instagram again.
6. Open the `…onrender.com` address Render shows. The Hookday app loads.

## 3. Point hookday.in at it

1. In the service, open **Settings**, then **Custom Domains**, and add `hookday.in` and `www.hookday.in`.
2. Render shows the DNS records to add. At your domain registrar, add exactly those records, and delete any old A records for `hookday.in` that point somewhere else.
3. Back in Render, click **Verify**. HTTPS certificates come automatically once DNS has updated. That usually takes minutes, sometimes a few hours.
4. Open https://hookday.in and check https://hookday.in/privacy.

## 4. Connect the Meta app

When the Meta app exists (see `docs/instagram.md`):

1. In the Meta app, set these addresses:
   - redirect `https://hookday.in/instagram/callback`
   - deauthorize `https://hookday.in/instagram/deauthorize`
   - data deletion `https://hookday.in/instagram/data-deletion`
   - privacy policy `https://hookday.in/privacy`
2. In Render, open the service's **Environment** and set `INSTAGRAM_APP_ID` and `INSTAGRAM_APP_SECRET`. Render redeploys.
3. In Hookday, open **Results** and click **Connect Instagram** with your own tester account.

## How it runs

- **Deploys:** every push to `main` redeploys. A service with a disk restarts in place, so hookday.in is down for a few seconds on each deploy.
- **Daily jobs:** the server itself syncs every connected brand's posts and refreshes Instagram tokens once a day. You don't need a cron job, which on Render couldn't reach the disk anyway.
- **Backups:** Render snapshots disks daily. To restore one, go to the service, then **Disks**, then **Snapshots**.
- **Logs:** the service's **Logs** tab. Tokens are never logged.
- **Scaling:** one instance, because the database is a single SQLite file. That is plenty for the first few hundred brands. Move to Postgres before running more than one instance.
