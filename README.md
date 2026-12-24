# SwingScan setup
1. Create a public GitHub repository and upload everything here, including the .github folder.
2. Add stock symbols to shariah.csv, one per line under "Symbol".
3. Settings > Secrets and variables > Actions: add ANGEL_API_KEY, ANGEL_CLIENT_ID, ANGEL_PIN,
   ANGEL_TOTP_SECRET, TG_TOKEN, TG_CHAT_ID, APP_PASSCODE (long, not your PIN), CAPITAL.
4. Settings > Pages > Source: GitHub Actions.
5. Actions > scan > Run workflow.
6. Open the Pages link in Chrome on your phone > menu > Add to Home screen.

Never put keys, PIN or TOTP secret in a file. Anyone can read a public repository.
