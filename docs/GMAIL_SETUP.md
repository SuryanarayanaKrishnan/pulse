# Turn on Gmail (free, about 10 minutes, once)

Everything else is built and live. Gmail stays off until Google gives Pulse a "client". No billing account, no card.

**No new app build is needed.** Google talks to the Pulse server, not to the app, so the app needs no client ID and no iOS bundle ID. You only put two values into GitHub, and the server picks them up.

Use a computer browser, signed in to the Google account that owns the Gmail you will test with.

## Part A: Google (about 8 minutes)

1. Open https://console.cloud.google.com/projectcreate
   - Project name: `Pulse`. Leave Location as is. Click **Create**.
   - If Google asks for billing at any point, close that page. Nothing here needs it.
2. Make sure `Pulse` is the project shown at the top of the page.
3. Open https://console.cloud.google.com/apis/library/gmail.googleapis.com and click **Enable**.
4. Open https://console.cloud.google.com/auth/overview and click **Get started**.
   - App name: `Pulse`. User support email: your email. **Next**.
   - Audience: **External**. **Next**.
   - Contact information: your email. **Next**.
   - Tick "I agree...". **Continue**, then **Create**.
5. Left menu **Audience**. Under **Test users** click **Add users**, type your Gmail address (and any friend who will test, up to 100), **Save**.
6. Left menu **Data Access** > **Add or remove scopes**.
   - In "Manually add scopes", paste `https://www.googleapis.com/auth/gmail.readonly`, click **Add to table**, tick it, **Update**, then **Save** at the bottom.
7. Left menu **Clients** > **Create client**.
   - Application type: **Web application**. Name: `Pulse server`.
   - Under **Authorised redirect URIs** click **Add URI** and paste exactly (no space, no slash at the end):
     `https://129-151-139-52.sslip.io/v1/email-connections/gmail/callback`
   - Leave "Authorised JavaScript origins" empty. Click **Create**.
8. A box shows **Client ID** and **Client secret**. Keep this tab open (you can also download the JSON).

## Part B: GitHub (about 2 minutes)

9. Open https://github.com/SuryanarayanaKrishnan/pulse/settings/secrets/actions/new
   - Name `GOOGLE_CLIENT_ID`, Secret: paste the Client ID. **Add secret**.
10. Same page again (the link above):
   - Name `GOOGLE_CLIENT_SECRET`, Secret: paste the Client secret. **Add secret**.
   - Do not edit `PULSE_ENV`.
11. Open https://github.com/SuryanarayanaKrishnan/pulse/actions/workflows/deploy-oci.yml, click **Run workflow** > **Run workflow**. Wait for the green tick (about 5 minutes). If you skip this, the server picks the values up on its own within 2 hours.

## Part C: the app

12. Install the latest build, sign in, then Settings > Connections > turn on **Gmail**.
13. Google shows "Google hasn't verified this app": tap **Advanced** > **Go to Pulse (unsafe)**. This is normal for a personal project and only appears for test users.
14. Tick **Read your email** (read-only) > **Continue**.
15. The page says "Gmail connected" and opens Pulse on **Filling Pulse from Gmail** (tap **Back to Pulse** if it does not). This month appears first, older months keep filling in.

## If something goes wrong

- "Error 403: access_denied": the Gmail address is not in Test users (step 5).
- "Error 400: redirect_uri_mismatch": the URI in step 7 has a typo or a trailing slash.
- The app says "Gmail reading is not switched on yet": the server does not have the two Google secrets, or the deploy in step 11 has not finished. Check https://129-151-139-52.sslip.io/v1/email-connections/gmail/available in any browser: it shows `{"available":true}` once Gmail is on. The deploy run's summary shows the same line.
- After 7 days the app shows "Sign in to Gmail again": Google ends Testing-mode links weekly. One tap fixes it, nothing is lost. To stop it, Audience > **Publish app** (stays free, unverified, max 100 users, same warning screen).

## Things to know

- The client secret only goes into GitHub. Never paste it in chat or in the code.
- If the server's address ever changes, step 7's URI must change with it.
- Privacy: the server stores only the encrypted read-only sign-in. The phone reads the bank emails itself and parses them on the phone; email text never reaches the server.
