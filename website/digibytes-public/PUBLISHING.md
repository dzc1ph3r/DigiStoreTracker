# Publication status and Google Branding handoff

The static pages are complete and validated. They have **not been published**.
Public contact approved by the maintainer: `chaos.aca@gmail.com`.

## What is ready

- `dist/index.html`: homepage describing DigiBytes, its actual features, and why it requests Google access.
- `dist/privacy/index.html`: privacy disclosures for local data, OAuth, Sheets reports, Google Limited Use, exchange-rate requests, retention, and deletion.
- `dist/terms/index.html`: product-use terms and integration limits.
- `digibytes-public-pages.zip`: complete static website, with its files at the ZIP root.
- `python3 validate_site.py`: checks pages, navigation, assets, and key disclosures.

Screenshots show demonstration data. No Google client secrets, session cookies,
tokens, local database, or user-provided Google Console screenshots are included.

## Hosting blocker

The Sites project was registered and its ID is saved in `.openai/hosting.json`.
Source synchronization failed because this environment could not resolve the Sites
Git endpoint. No source commit, saved version, or successful deployment was returned.
Reuse that project ID if resuming Sites; do not register another Site for these pages.

A Netlify check requiring elevated network access was rejected because sandbox
escalation is disabled. Vercel is an available alternative integration but needs a
confirmed user connection before it can be used. No public website URL is verified yet.

## Finish hosting

Connect a hosting account or upload the ZIP to a static host. Set the publish root to
the ZIP's extracted contents (`dist/` in this checkout). These are plain HTML/CSS
pages and need no server, app environment variables, login, or OAuth credentials.

Verify that `/`, `/privacy/`, and `/terms/` load over HTTPS in a signed-out browser.
The homepage and footer must link to exactly the same policy URLs used in Google
Branding. This site intentionally does not process Google account sign-in.

## Finish Google Branding

Google requires a publicly accessible homepage on a domain whose ownership the
maintainer can verify. A default hosting subdomain is a review URL, not proof of
ownership of the hosting provider's parent domain.

After the maintainer supplies a domain they control:

1. Attach the hostname to the published site and apply the host's DNS records.
2. Verify ownership in Google Search Console using the Google account associated
   with the OAuth project. Use Google's actual verification value; none is invented
   or included in these files.
3. Add the registrable domain under Google Auth Platform → Branding → Authorized domains.
4. Set the homepage URL to the hosted `/` page, privacy policy URL to `/privacy/`, and
   terms URL to `/terms/`, all under that hostname.
5. Confirm the app name and support email, save Branding, then return to Audience.
6. Complete any verification Google requests and publish the OAuth app when eligible.

References: [Google Branding](https://support.google.com/cloud/answer/15549049),
[homepage requirements](https://support.google.com/cloud/answer/13807376),
[Google API Services User Data Policy](https://developers.google.com/terms/api-services-user-data-policy).

The desktop app's in-product Privacy/Terms links can be connected to these stable
URLs once hosting and the domain are confirmed. Google Cloud settings, domain DNS,
and Search Console ownership have not been modified by this task.
