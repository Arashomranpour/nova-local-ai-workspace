# Gmail setup (Desktop app, OAuth 2.0)

## What is enabled
- Search/list messages (read-only)
- Read message content (read-only)
- Create Gmail drafts (draft only in this app)
- No send, archive, delete, label, or modify tool is implemented.

## Important Google API permission detail
Google does not provide a Gmail API scope that only creates drafts. The
`gmail.compose` scope is required for draft creation and technically also
allows sending. This application deliberately exposes no send function/tool.
It combines `gmail.readonly` and `gmail.compose`.

## Configure Google Cloud
1. Open https://console.cloud.google.com/
2. Create/select a Google Cloud project.
3. Enable **Gmail API**: https://console.cloud.google.com/apis/library/gmail.googleapis.com
4. Configure Google Auth Platform / OAuth consent screen.
5. For a personal test app, choose External if this is a regular Gmail account,
   and add your own Gmail address as a Test user while the app is in Testing.
6. Create an OAuth Client ID with application type **Desktop app**.
7. Download the JSON file and place it in this project root as `credentials.json`.

Official instructions:
https://developers.google.com/workspace/gmail/api/quickstart/python

## Connect
1. Run `START.bat`.
2. Click **Connect Gmail** in the desktop app.
3. Choose your Google account and approve the requested permissions.
4. The app stores the local token at `data/gmail_token.json`.

Keep `credentials.json` and `data/gmail_token.json` private. Do not upload
them to GitHub or share them. `.gitignore` excludes both.

If you change OAuth scopes or receive an insufficient-scope error, close the
app, delete `data/gmail_token.json`, restart, and connect Gmail again.

## Example requests
- "Show my unread emails from the last 7 days."
- "Find the email from the recruiter about the interview."
- "Read the second email and summarize it."
- "Draft a polite reply to this email saying I am available Tuesday."

The app creates a draft in Gmail. It does not send it.


## Credentials are already installed
This personalized ZIP includes your `credentials.json` OAuth Desktop client file in the project root. Do not publish or share this ZIP. The app creates `data/gmail_token.json` after you authorize Gmail; keep that token private too.
