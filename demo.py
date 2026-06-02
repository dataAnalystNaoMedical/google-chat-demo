"""
google_chat_automation.py
=========================
Google Chat Automation Script — Seminar Demo
Author: Senior Engineer, Google DevRel & Internal Tooling
Target Audience: Junior Engineers (basic Python knowledge assumed)

PURPOSE
-------
Demonstrates two distinct approaches to sending messages in Google Chat:
  1. Webhook  → Post to a Chat *Space* (no auth token required — URL is the secret)
  2. Chat API → Send a Direct Message to a user (requires service account + domain-wide delegation)

REQUIRED LIBRARIES
------------------
Install everything in one command:
    pip install requests google-auth google-api-python-client

ENVIRONMENT / FILES NEEDED
---------------------------
  • WEBHOOK_URL  : Incoming webhook URL you created for a space (see guide).
  • credentials.json : Service account key file downloaded from Google Cloud Console.
                       Keep this file OUT of version control (add to .gitignore)!
"""

# ── Standard library ──────────────────────────────────────────────────────────
import json
import logging
import os
import sys

# ── Third-party: simple HTTP requests (used for webhook path) ─────────────────
import requests

# ── Google Auth + API client (used for service-account / direct-message path) ─
from google.oauth2 import service_account          # Loads the JSON key file
from googleapiclient.discovery import build        # Builds the Chat API client
from googleapiclient.errors import HttpError       # Typed error from the API

# ─────────────────────────────────────────────────────────────────────────────
# CONFIGURATION  ← Edit these values before running
# ─────────────────────────────────────────────────────────────────────────────

# 1. Webhook URL for a Chat Space.
#    Generate this inside Google Chat → Space → Manage webhooks.
#    SECURITY: Treat this URL like a password — anyone with it can post to your space.
WEBHOOK_URL = os.environ.get(
    "GCHAT_WEBHOOK_URL",
    "https://chat.googleapis.com/v1/spaces/XXXXXX/messages?key=...&token=..."
)

# 2. Path to your service account JSON key file.
#    Download from: Cloud Console → IAM & Admin → Service Accounts → Keys → Add Key
SERVICE_ACCOUNT_FILE = os.environ.get(
    "GCHAT_SERVICE_ACCOUNT_FILE",
    "credentials.json"
)

# 3. The OAuth 2.0 scopes your service account needs.
#    chat.messages → create messages in spaces the bot is a member of
#    chat.spaces   → list/find spaces (needed to resolve an email → space ID)
SCOPES = [
    "https://www.googleapis.com/auth/chat.messages",
    "https://www.googleapis.com/auth/chat.spaces",
]

# 4. The email of a Workspace user your service account will *impersonate*.
#    Required for domain-wide delegation (DWD).  The impersonated user must be
#    real and active in your Google Workspace account.
DELEGATED_USER_EMAIL = os.environ.get(
    "GCHAT_DELEGATED_USER",
    "bot-service@your-domain.com"   # ← Replace with your actual service/bot user email
)

# ─────────────────────────────────────────────────────────────────────────────
# LOGGING SETUP
# ─────────────────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger(__name__)


# ═════════════════════════════════════════════════════════════════════════════
# FUNCTION 1 — send_to_space()
# Sends a message to a Google Chat Space via an Incoming Webhook.
# ═════════════════════════════════════════════════════════════════════════════

def send_to_space(webhook_url: str, message: str) -> dict:
    """
    Send a plain-text (or card) message to a Google Chat Space using a webhook.

    HOW AUTHENTICATION WORKS HERE
    ─────────────────────────────
    Incoming webhooks are *self-authenticating* URLs.  The long token embedded
    in the URL is the credential.  You do NOT need OAuth tokens or service
    accounts for this method.  Keep the URL secret — it grants write access
    to that space.

    Args:
        webhook_url (str): The full HTTPS webhook URL for the target space.
                           Example:
                           "https://chat.googleapis.com/v1/spaces/ABC/messages
                            ?key=AIza...&token=abc123..."
        message (str):     The text you want to post.  Supports a small subset
                           of markdown: *bold*, _italic_, `code`, and ~strike~.

    Returns:
        dict: Parsed JSON response from the Chat API (includes message resource).

    Raises:
        ValueError:  If webhook_url or message are empty.
        requests.HTTPError: If the API returns a 4xx/5xx status code.
        requests.ConnectionError: If the network request fails entirely.

    Usage example:
        result = send_to_space(WEBHOOK_URL, "Hello from the automation script! 🚀")
        print(result)
    """
    # ── Input validation ──────────────────────────────────────────────────────
    if not webhook_url or not webhook_url.startswith("https://"):
        raise ValueError("webhook_url must be a valid HTTPS URL.")
    if not message or not message.strip():
        raise ValueError("message cannot be empty.")

    # ── Build the request payload ─────────────────────────────────────────────
    # The Chat API accepts a JSON body with a "text" key for simple messages.
    # For richer card-based messages, replace "text" with "cards_v2" (see docs).
    payload = {"text": message}

    logger.info("Sending message to Chat space via webhook…")

    # ── Make the HTTP POST request ────────────────────────────────────────────
    try:
        response = requests.post(
            webhook_url,
            headers={"Content-Type": "application/json"},
            data=json.dumps(payload),
            timeout=10,          # seconds; prevents the script from hanging forever
        )

        # Raise a Python exception automatically for 4xx / 5xx responses.
        # Without this, a 403 "Forbidden" would silently appear to succeed.
        response.raise_for_status()

        logger.info("✅ Message sent successfully to space.")
        return response.json()

    except requests.exceptions.HTTPError as e:
        # Common causes:
        #   400 Bad Request  → malformed JSON payload
        #   403 Forbidden    → webhook URL is wrong, expired, or revoked
        #   429 Too Many Req → you've hit the rate limit (1 msg/sec per webhook)
        logger.error("HTTP error sending to space: %s | Response body: %s",
                     e, e.response.text if e.response else "N/A")
        raise

    except requests.exceptions.ConnectionError as e:
        logger.error("Network error — check your internet connection: %s", e)
        raise

    except requests.exceptions.Timeout:
        logger.error("Request timed out after 10 seconds.")
        raise


# ═════════════════════════════════════════════════════════════════════════════
# FUNCTION 2 — send_to_user()
# Sends a Direct Message to a user via the Google Chat API + service account.
# ═════════════════════════════════════════════════════════════════════════════

def _build_chat_client(service_account_file: str, scopes: list, delegated_user: str):
    """
    Internal helper: creates an authenticated Google Chat API client.

    HOW AUTHENTICATION WORKS HERE
    ─────────────────────────────
    We use a *service account* with *domain-wide delegation* (DWD).

    Step-by-step what happens:
      1. Python loads the JSON key from `service_account_file`.
      2. The library creates a short-lived JWT signed with the private key.
      3. Google's auth server validates the JWT and returns an OAuth access token.
      4. The access token is attached to every subsequent API request.
      5. Because DWD is enabled, Google also lets the service account *act as*
         `delegated_user` — so DMs appear from that user, not from an anonymous bot.

    Args:
        service_account_file (str): Path to the JSON key file.
        scopes (list):             OAuth scopes to request.
        delegated_user (str):      Workspace email to impersonate (DWD required).

    Returns:
        googleapiclient.discovery.Resource: Authenticated Chat API client.
    """
    if not os.path.exists(service_account_file):
        raise FileNotFoundError(
            f"Service account key file not found: '{service_account_file}'\n"
            "Download it from Cloud Console → IAM & Admin → Service Accounts → Keys."
        )

    # Load credentials from the JSON key file
    credentials = service_account.Credentials.from_service_account_file(
        service_account_file,
        scopes=scopes,
    )

    # Apply domain-wide delegation: impersonate the specified user
    delegated_credentials = credentials.with_subject(delegated_user)

    # Build and return the Chat API client (v1)
    return build("chat", "v1", credentials=delegated_credentials)


def send_to_user(
    space_id_or_user_email: str,
    message: str,
    service_account_file: str = SERVICE_ACCOUNT_FILE,
    delegated_user: str = DELEGATED_USER_EMAIL,
) -> dict:
    """
    Send a Direct Message to a specific user via the Google Chat API.

    IMPORTANT: You must supply EITHER:
      • A direct-message Space ID  (format: "spaces/DMXXXXXXXX")
        — The DM space between the bot/delegated user and the target user.
          Retrieve this from the Chat API or by calling the helper below.
      • A user email address  (e.g. "alice@your-domain.com")
        — The function will first look up (or create) the DM space, then post.

    HOW DM SPACES WORK
    ──────────────────
    In Google Chat, every pair of users has exactly one DM "space".  To message
    someone, you first need that space's ID, then you create a message in it.
    The service account (with DWD) must be allowed to create DMs on behalf of
    the delegated user.

    Args:
        space_id_or_user_email (str): Either "spaces/DMXXXXXXXX" or "user@domain.com".
        message (str):               Text to send.
        service_account_file (str):  Path to service account JSON key.
        delegated_user (str):        Workspace email the service account impersonates.

    Returns:
        dict: Parsed API response (message resource).

    Raises:
        FileNotFoundError: If the credentials file is missing.
        ValueError:        If the message is empty.
        HttpError:         If the Chat API returns an error (logged with details).

    Usage example:
        result = send_to_user("alice@your-domain.com", "Hi Alice! 👋")
        print(result)
    """
    if not message or not message.strip():
        raise ValueError("message cannot be empty.")

    logger.info("Building authenticated Chat API client…")
    chat = _build_chat_client(service_account_file, SCOPES, delegated_user)

    # ── Resolve target: email → space ID ─────────────────────────────────────
    if "@" in space_id_or_user_email:
        # The input looks like an email address.
        # We need to find (or create) the DM space between the delegated user
        # and the target user.
        target_email = space_id_or_user_email
        logger.info("Resolving DM space for user: %s", target_email)

        try:
            # spaces.findDirectMessage returns the existing DM space resource.
            # If none exists yet, use spaces.create with a DM-type space instead.
            # NOTE: The "name" field uses the format "users/EMAIL_OR_USER_ID".
            dm_space = (
                chat.spaces()
                .findDirectMessage(name=f"users/{target_email}")
                .execute()
            )
            space_id = dm_space["name"]  # e.g. "spaces/DMXXXXXXXX"
            logger.info("Found DM space: %s", space_id)

        except HttpError as e:
            if e.resp.status == 404:
                # DM space doesn't exist yet — create it.
                logger.info("DM space not found. Creating one…")
                space_id = _create_dm_space(chat, target_email)
            else:
                logger.error("Error finding DM space: %s", e)
                raise
    else:
        # Assume the caller already passed a valid space resource name.
        space_id = space_id_or_user_email
        logger.info("Using provided space ID: %s", space_id)

    # ── Create the message in the resolved space ──────────────────────────────
    logger.info("Sending DM to space %s…", space_id)
    try:
        response = (
            chat.spaces()
            .messages()
            .create(
                parent=space_id,
                body={"text": message},
            )
            .execute()
        )
        logger.info("✅ DM sent successfully. Message name: %s", response.get("name"))
        return response

    except HttpError as e:
        # Common causes:
        #   403 PERMISSION_DENIED → service account lacks DWD, or wrong scopes
        #   404 NOT_FOUND         → invalid space ID
        #   429 RESOURCE_EXHAUSTED → rate limit hit (use exponential back-off)
        logger.error(
            "Chat API error [HTTP %s]: %s",
            e.resp.status,
            json.loads(e.content).get("error", {}).get("message", e),
        )
        raise


def _create_dm_space(chat_client, target_email: str) -> str:
    """
    Helper: Create a new DM space between the delegated user and target_email.

    This is called automatically by send_to_user() when the DM space doesn't
    exist yet.  You rarely need to call this directly.

    Args:
        chat_client: Authenticated Chat API client.
        target_email (str): Email of the target user.

    Returns:
        str: The new space's resource name (e.g. "spaces/DMXXXXXXXX").
    """
    new_space = (
        chat_client.spaces()
        .create(
            body={
                "spaceType": "DIRECT_MESSAGE",
                "singleUserBotDm": False,
                # Members list: the target user (the delegated user is added automatically)
                "members": [
                    {"member": {"name": f"users/{target_email}", "type": "HUMAN"}}
                ],
            }
        )
        .execute()
    )
    space_id = new_space["name"]
    logger.info("Created new DM space: %s", space_id)
    return space_id


# ═════════════════════════════════════════════════════════════════════════════
# MAIN — Demo / Test runner
# Run with:  python google_chat_automation.py
# ═════════════════════════════════════════════════════════════════════════════

def main():
    print("=" * 60)
    print("  Google Chat Automation — Seminar Demo Script")
    print("=" * 60)

    # ── TEST 1: Send to a Space via webhook ───────────────────────────────────
    print("\n[TEST 1] Sending message to a Chat Space via webhook…")
    try:
        result = send_to_space(
            webhook_url=WEBHOOK_URL,
            message=(
                "🤖 *Automated Test Message* from the seminar demo script!\n"
                "If you can read this, the webhook is working correctly. ✅"
            ),
        )
        print(f"  Response received: {json.dumps(result, indent=2)}")
    except Exception as e:
        print(f"  ⚠️  TEST 1 FAILED: {e}")
        print("  → Check that WEBHOOK_URL is set correctly (see CONFIGURATION block above).")

    # ── TEST 2: Send a Direct Message to a user ───────────────────────────────
    print("\n[TEST 2] Sending Direct Message to a user via Chat API…")

    # Replace with a real user email in your Workspace domain.
    test_user_email = "alice@your-domain.com"

    try:
        result = send_to_user(
            space_id_or_user_email=test_user_email,
            message=(
                "👋 Hi! This is an automated DM from the seminar demo script.\n"
                "Reply to this message to confirm receipt."
            ),
        )
        print(f"  Message resource name: {result.get('name')}")
        print("  ✅ DM sent successfully.")
    except FileNotFoundError as e:
        print(f"  ⚠️  TEST 2 FAILED (missing credentials): {e}")
    except HttpError as e:
        print(f"  ⚠️  TEST 2 FAILED (API error): {e}")
        print("  → Check service account DWD config and scopes (see guide).")
    except Exception as e:
        print(f"  ⚠️  TEST 2 FAILED (unexpected): {e}")

    print("\n" + "=" * 60)
    print("  Demo complete.")
    print("=" * 60)


if __name__ == "__main__":
    main()
