"""Interactive entry point for the same SIWC flow as the workbench."""

import sys
import time
import webbrowser
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.siwc import Login


def authorize():
    login = Login()
    try:
        result = login.start()
        if not result["authorize_url"]:
            sys.exit(result["message"])
        if not webbrowser.open(result["authorize_url"]):
            sys.exit("无法打开系统浏览器。")
        print("BROWSER_OPENED: ExamNotebook consent pending (10 minutes)", flush=True)
        while (result := login.status())["status"] == "pending":
            time.sleep(0.5)
        if result["status"] != "succeeded":
            sys.exit(result["message"])
        print("VERIFIED: ID signature, issuer, audience, expiry, nonce and ChatGPT plan scopes")
    except Exception:
        sys.exit("授权未完成，请在本机重试。")
    finally:
        login.cancel()


if __name__ == "__main__":
    authorize()
