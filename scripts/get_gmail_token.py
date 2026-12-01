"""One-time helper: sign in to Gmail and print the three values the hosted app needs.

Usage (from the project folder, with credentials.json downloaded from Google Cloud Console):
    python scripts/get_gmail_token.py

A browser opens; sign in with the Gmail account that should SEND the invitations.
Then paste the printed values into Vercel -> Project -> Settings -> Environment Variables.
Keep them secret: anyone with them can send email as that account.
"""
import json
import sys
from pathlib import Path

from google_auth_oauthlib.flow import InstalledAppFlow

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bb.mailer import SCOPES  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
creds_file = ROOT / "credentials.json"
if not creds_file.exists():
    sys.exit("credentials.json not found in the project folder. Download your OAuth Desktop client first.")

flow = InstalledAppFlow.from_client_secrets_file(str(creds_file), SCOPES)
creds = flow.run_local_server(port=0, prompt="consent", access_type="offline")
client = json.loads(creds_file.read_text())["installed"]

print("\nAdd these three environment variables in Vercel (Settings -> Environment Variables):\n")
print(f"GMAIL_CLIENT_ID={client['client_id']}")
print(f"GMAIL_CLIENT_SECRET={client['client_secret']}")
print(f"GMAIL_REFRESH_TOKEN={creds.refresh_token}")
print("\nAlso add APP_PASSCODE=<a passcode you choose> so only you can start live events.")
# Also cache for the local CLI (python main.py run ...)
(ROOT / "token.json").write_text(creds.to_json())
print("Saved token.json for local CLI runs too.")
