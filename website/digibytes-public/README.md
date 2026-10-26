# DigiBytes public pages

Static product homepage, privacy policy, and terms for the Linux desktop app.
Public contact: chaos.aca@gmail.com. No app database, OAuth tokens, client secrets,
cookies, or user screenshots are included in this project.

Run `python3 build_site.py` to regenerate HTML, then `python3 validate_site.py` to
check links and the disclosure pages. The `dist/` directory is the hosting artifact;
its assets include the app logo and screenshots using demonstration data.

The Sites project ID is retained in `.openai/hosting.json`. Use that existing ID for
future versions; do not register another site for these pages. Public pages must be
accessible without signing in. A Sites hosting address alone does not establish
ownership of a domain for Google's OAuth brand verification. Attach a domain the
maintainer controls and verify it in Google Search Console before submitting the
branding for review. The homepage, privacy policy, and terms are at `/`, `/privacy/`,
and `/terms/` respectively.

When hosting is connected to a custom domain, use that domain for all three Google
Branding URLs and add the registrable domain under Authorized domains. Google
verification, publishing the OAuth app, and DNS ownership approval are separate
from publishing this static website.
