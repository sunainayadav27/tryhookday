# Connecting Instagram

Hookday learns from a brand's own Instagram posts in two ways.

## Today, in the demo: upload an export

The Results tab reads files a brand downloads itself. Nothing connects to Instagram.

- **Meta Business Suite content CSV (best).** Insights, then Content, then Export. It has reach, views, likes, comments, shares and saves per post. Hookday then finds what gets shared and saved, the best format and the best time to post, and how Hookday's own posts did.
- **Instagram "Download your information" (JSON).** Accounts Center, then Your information and permissions, then Download your information. Upload `posts_1.json` or `reels.json`. It has captions only, so Hookday learns the voice but not the results.
- **Pasted captions.** Gives the voice only.

The lessons go into every planning and writing prompt (`learnedBlock` in `app/index.html`). The brand can turn them off.

## On hookday.in: connect once

`server/` runs the **Connect Instagram** button: login, encrypted token storage, daily sync, disconnect and Meta's callbacks (see `docs/server.md`). `connect/instagram.py` is the Instagram client it uses, built on the **Instagram API with Instagram Login**, which works for Business and Creator accounts without a Facebook Page.

| Step | Call | Notes |
|---|---|---|
| Login | `authorize_url` → `exchange_code` → `long_lived_token` | Use a random `state` and check it on return. Tokens last 60 days. |
| Stay logged in | `refresh_token` | Run it every few weeks for active brands. |
| Learn | `posts_for_app` | Returns posts with results in the same shape the CSV import produces. Run it daily. |
| Publish | `publish_image`, `publish_carousel`, `publish_reel` | Needs public HTTPS media URLs. Hookday's job runner calls these at the planned time. |

### What we need to set up

1. **A Meta developer app** (type Business) with the Instagram product. Add the hookday.in redirect URL (for example `https://hookday.in/instagram/callback`).
2. **Permissions:** `instagram_business_basic`, `instagram_business_manage_insights` and `instagram_business_content_publish`. Before you apply, check the current names in Meta's permissions reference.
3. **App review.** Meta has to approve each permission before brands outside the app's own testers can connect. They want a screencast of the login and of each feature that uses the permission, plus a privacy policy and a data deletion URL on hookday.in.
4. **Business verification** of the company that owns the app.
5. **Server secrets:** `INSTAGRAM_APP_ID` and `INSTAGRAM_APP_SECRET` live in the server's environment, never in the repository or the page. Store brand tokens encrypted. Delete a brand's tokens and data when they disconnect.
6. **Media hosting.** Publishing needs each image or video at a public HTTPS URL. Upload the designs to storage first, for example a bucket behind a CDN.

### Limits to plan around

- Instagram allows only a limited number of API-published posts per account in 24 hours. `publishing_limit` shows what is left.
- Insights can be missing for a post. The API then leaves that metric out, so treat a missing metric as unknown, not zero.
- Stories can be published through the API, but sticker interactions (polls, quizzes) cannot be added. Hookday should keep Stories as a reminder for the brand to post by hand.
- Rate-limit errors are raised as `InstagramError` with `retry=True`. Back off and try later.

Check the Instagram Platform changelog whenever you change `VERSION` in `connect/instagram.py`.
