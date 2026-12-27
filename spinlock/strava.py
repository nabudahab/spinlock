"""Upload finished rides to Strava through the rider's own Strava API application.

Spinlock has no shared Strava app. Each rider creates one at strava.com/settings/api, sets its
Authorization Callback Domain to ``localhost`` and enters its Client ID and Client Secret. Those keys
and the OAuth tokens live in ``strava.json`` beside the settings file. The file is plain JSON that
only its owner can read (mode 0600), as with the gh and aws command-line tools: a key to encrypt it
would have to sit on the same disk, so encryption would only hide the tokens, not protect them.
"""
import base64
import gzip
import html
import http.client
import http.server
import json
import math
import os
from pathlib import Path
import re
import secrets
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from xml.etree import ElementTree as ET

from . import config
from .journal import SUFFIX

FILE = "strava.json"
APP_PAGE = "https://www.strava.com/settings/api"
AUTHORIZE = "https://www.strava.com/oauth/authorize"
TOKEN = "https://www.strava.com/oauth/token"
REVOKE = "https://www.strava.com/oauth/revoke"
UPLOADS = "https://www.strava.com/api/v3/uploads"
ACTIVITY = "https://www.strava.com/activities/"
SCOPE = "read,activity:write"  # read: the athlete's name for "Connected as"
TIMEOUT = 60
POLL_TIMEOUT = 15  # a status check is small; keep Esc from waiting long on one
BAD_REPLY = "Strava sent a reply Spinlock cannot read. Try again later."
RELINK = "Strava no longer accepts Spinlock's access. Connect again in Settings > Strava."
UPLOAD_BOX = "Keep the \"Upload your activities from Spinlock to Strava\" box ticked."


class StravaError(ValueError):
    """A problem worth showing the rider. *status* is the HTTP status, *url* an existing activity."""

    def __init__(self, message, status=None, url=None):
        super().__init__(message)
        self.status, self.url = status, url


def path() -> Path:
    return config.directory() / FILE


def _valid_expiry(value):
    return type(value) is int or (type(value) is float and math.isfinite(value))


def load() -> dict:
    """The saved keys and tokens, or {} before setup."""
    file = path()
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise StravaError(f"Cannot read {file}: {exc}. Delete it and set up Strava again.") from None
    if not isinstance(data, dict):
        raise StravaError(f"{file} must hold a JSON object. Delete it and set up Strava again.")
    if linked(data):
        fields = ("client_id", "client_secret", "refresh_token")
        if not all(isinstance(data.get(k), str) and data[k] for k in fields):
            raise StravaError(f"Incomplete Strava login in {file}. Set up Strava again.")
        # The refresh token can repair a missing or malformed cached access token.
        if not isinstance(data.get("access_token"), str) or not _valid_expiry(data.get("expires_at")):
            data["expires_at"] = 0
    return data


def save(data: dict) -> Path:
    """Write *data* atomically into a file that only this user can read or write."""
    file = path()
    config.write(file, json.dumps(data, indent=2) + "\n")  # a fresh 0600 file, never an old file's mode
    return file


def linked(data: dict) -> bool:
    return bool(data.get("refresh_token"))


def check_client_id(text):
    if not text.strip().isdecimal():
        raise ValueError("The Client ID is the number shown under My API Application.")
    return text.strip()


def check_secret(text):
    text = text.strip()
    if not re.fullmatch(r"[0-9a-fA-F]{20,}", text):
        raise ValueError("The Client Secret is a long string of letters a-f and digits. Copy it from the API page.")
    return text.lower()


def set_app(client_id, client_secret):
    """Save the rider's API application keys. New keys drop any link made with the old ones."""
    client_id, client_secret = check_client_id(client_id), check_secret(client_secret)
    with locked():
        try:
            data = load()
        except StravaError:
            data = {}  # entering keys is how the rider repairs an unreadable file
        if (data.get("client_id"), data.get("client_secret")) != (client_id, client_secret):
            data = {"auto_upload": data.get("auto_upload", True)}
        data.update(client_id=client_id, client_secret=client_secret)
        save(data)
    return data


def locked():
    """Every change to strava.json reads, changes and writes it under this lock, in any Spinlock process,
    so a token refresh in an upload never undoes a setting changed meanwhile, or the other way round."""
    return config.locked(path())


def change(**values):
    with locked():
        data = load()
        data.update(values)
        save(data)
    return data


def forget():
    """Delete the keys and tokens."""
    with locked():
        path().unlink(missing_ok=True)


def wants_upload(demo) -> bool:
    """Whether a finished ride should go to Strava. An unreadable strava.json says so when uploading."""
    try:
        data = load()
    except StravaError:
        return not demo
    return not demo and linked(data) and data.get("auto_upload", True)


def open_browser(url) -> bool:
    """Open *url* in a desktop browser. False on a console, where a text browser would take over."""
    if sys.platform.startswith("linux") and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return False
    try:
        return webbrowser.open(url)
    except webbrowser.Error:
        return False


def _call(url, form=None, body=None, kind=None, token=None, basic=None, timeout=TIMEOUT):
    """POST *form* or *body* (GET without either) and return the JSON reply."""
    headers = {"Accept": "application/json"}
    if form is not None:
        body, kind = urllib.parse.urlencode(form).encode(), "application/x-www-form-urlencoded"
    if kind:
        headers["Content-Type"] = kind
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if basic:
        headers["Authorization"] = "Basic " + base64.b64encode(":".join(basic).encode()).decode()
    request = urllib.request.Request(url, body, headers, method="GET" if body is None else "POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            reply = response.read()
    except urllib.error.HTTPError as exc:
        raise _refused(exc) from None
    except (http.client.HTTPException, OSError) as exc:
        reason = getattr(exc, "reason", None) or exc
        raise StravaError(f"Could not reach Strava ({reason}). Check the internet connection.") from None
    try:
        data = json.loads(reply or b"{}")
    except ValueError:
        raise StravaError(BAD_REPLY) from None
    if not isinstance(data, dict):
        raise StravaError(BAD_REPLY)
    return data


def _tokens(reply):
    """The token fields of a token reply."""
    for key in ("access_token", "refresh_token"):
        if not isinstance(reply.get(key), str) or not reply[key]:
            raise StravaError(BAD_REPLY)
    if not _valid_expiry(reply.get("expires_at")):
        raise StravaError(BAD_REPLY)
    return {key: reply[key] for key in ("access_token", "refresh_token", "expires_at")}


def _refused(exc):
    if exc.code == 429:
        return StravaError("Strava's rate limit for your API application is used up. "
                           "Try again in 15 minutes, or tomorrow if the daily limit is reached.", 429)
    if exc.code >= 500:
        return StravaError(f"Strava is having trouble (HTTP {exc.code}). Try again later.", exc.code)
    try:
        reply = json.loads(exc.read())
        detail = reply.get("message", "")
        detail += "".join(f"; {e.get('resource', '')} {e.get('field', '')} {e.get('code', '')}".rstrip()
                          for e in reply.get("errors") or [])
    except (OSError, http.client.HTTPException, ValueError, AttributeError, TypeError):
        detail = exc.reason
    return StravaError(f"Strava refused the request (HTTP {exc.code}: {detail}).", exc.code)


def _scopes(text):
    if not isinstance(text, str):
        raise StravaError(BAD_REPLY)
    return set(re.split(r"[,\s]+", text or "")) - {""}


class Login:
    """One OAuth approval: the address to open and a localhost listener for Strava's redirect.

    Use it as a context manager. ``poll()`` collects the redirect without blocking. When the rider
    approves on another device the redirect cannot reach this one, so ``finish()`` also takes the
    address the browser landed on, pasted by hand.
    """

    def __init__(self, data):
        if not data.get("client_id") or not data.get("client_secret"):
            raise StravaError("Enter your Strava API application's Client ID and Client Secret first.")
        self.data = data
        self.state = secrets.token_urlsafe(16)
        self.reply = None
        login = self

        class Redirect(http.server.BaseHTTPRequestHandler):
            timeout = 5

            def do_GET(self):
                address = urllib.parse.urlsplit(self.path)
                query = urllib.parse.parse_qs(address.query)
                # Only Strava's redirect for this attempt counts; anything else leaves the listener waiting.
                found = (address.path == "/strava" and query.keys() & {"code", "error"}
                         and query.get("state") == [login.state])
                if found:
                    login.reply = address.query
                page = ("<h1>Spinlock received Strava's answer</h1><p>Close this tab and return to Spinlock.</p>"
                        if found else "<h1>Spinlock</h1><p>Waiting for Strava.</p>")
                self.send_response(200 if found else 404)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(page.encode())

            def log_message(self, *args):
                pass

        self.server = http.server.HTTPServer(("127.0.0.1", 0), Redirect)
        self.server.timeout = 0
        port = self.server.server_address[1]
        self.url = AUTHORIZE + "?" + urllib.parse.urlencode({
            # The address the listener is bound to; Strava allows 127.0.0.1 as well as localhost.
            "client_id": data["client_id"], "redirect_uri": f"http://127.0.0.1:{port}/strava",
            "response_type": "code", "approval_prompt": "auto", "scope": SCOPE, "state": self.state,
        })

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.server.server_close()

    def poll(self):
        """Serve one waiting browser request, if any. Returns the redirect's query once it came."""
        if self.reply is None:
            self.server.handle_request()
        return self.reply

    def code(self, answer):
        """The approval code from a redirect query or a pasted address.

        Raises StravaError if the rider declined, the answer belongs to another attempt or the
        upload permission was unticked. A bare code is refused: without its state it could come
        from another attempt, or another athlete.
        """
        answer = answer.strip()
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(answer).query or answer)
        value = {key: values[0] for key, values in query.items()}
        if value.get("error"):
            raise StravaError("Strava access was not granted. Select Connect and choose Authorize.")
        if not value.get("code"):
            raise StravaError("Paste the whole address from the browser. It contains code=.")
        if value.get("state") != self.state:
            raise StravaError("That address belongs to an older Connect attempt. Use the newest one.")
        if "scope" in value and "activity:write" not in _scopes(value["scope"]):
            raise StravaError(f"Strava did not grant permission to upload rides. Connect again. {UPLOAD_BOX}")
        return value["code"]

    def finish(self, answer):
        """Exchange the approval for tokens, save them and return the saved data."""
        code = self.code(answer)
        data = self.data
        try:
            reply = _call(TOKEN, {"client_id": data["client_id"], "client_secret": data["client_secret"],
                                  "code": code, "grant_type": "authorization_code"})
        except StravaError as exc:
            if exc.status in (400, 401):
                raise StravaError("Strava rejected the approval. Check the Client ID and Client Secret "
                                  f"on {APP_PAGE} and connect again.", exc.status) from None
            raise
        if "scope" in reply and "activity:write" not in _scopes(reply["scope"]):
            raise StravaError(f"Strava did not grant permission to upload rides. Connect again. {UPLOAD_BOX}")
        athlete = reply.get("athlete") or {}
        if not isinstance(athlete, dict) or any(not isinstance(athlete.get(k) or "", str)
                                               for k in ("firstname", "lastname")):
            raise StravaError(BAD_REPLY)
        name = " ".join(filter(None, (athlete.get("firstname"), athlete.get("lastname"))))
        with locked():
            try:
                current = load()
            except StravaError:
                current = {}
            if (current.get("client_id"), current.get("client_secret")) != (data["client_id"], data["client_secret"]):
                raise StravaError("The app keys changed while connecting. Select Connect again.")
            # Each completed login gets its own id. Refreshes keep it, so code holding an older copy can
            # tell a refreshed token of its own login from a different athlete's login.
            current.update(_tokens(reply), athlete=name or "your Strava account", login=secrets.token_hex(8),
                           auto_upload=current.get("auto_upload", True))
            save(current)
        self.data = current
        return current


def access_token(data, refresh=False):
    """A current access token, refreshed and saved when it has less than ten minutes left."""
    if not linked(data):
        raise StravaError("Strava is not connected. Connect it in Settings > Strava.")
    if refresh or not data.get("access_token") or data.get("expires_at", 0) < time.time() + 600:
        refresh_token = data["refresh_token"]
        try:
            reply = _call(TOKEN, {"client_id": data["client_id"], "client_secret": data["client_secret"],
                                  "grant_type": "refresh_token", "refresh_token": data["refresh_token"]})
        except StravaError as exc:
            if exc.status not in (400, 401):
                raise
            # Another upload may have refreshed first: Strava then rejects this older refresh token.
            try:
                current = load()
            except StravaError:
                current = {}
            if (linked(current) and current.get("login") == data.get("login")
                    and current["refresh_token"] != refresh_token):
                data.update({key: current[key] for key in ("access_token", "refresh_token", "expires_at")})
                return data["access_token"]  # the token that other refresh of this same login just saved
            raise StravaError(RELINK, 401) from None
        data.update(_tokens(reply))
        with locked():
            # Merge into the file as it is now: a disconnect or auto-upload change made meanwhile stands.
            try:
                current = load()
            except StravaError:
                current = None
            # Only while this login is still the linked one (never after a disconnect or another login),
            # and only over the token this refresh used: a later refresh may already have rotated it.
            if (current is not None and linked(current) and current.get("login") == data.get("login")
                    and current["refresh_token"] == refresh_token):
                current.update(_tokens(reply))
                save(current)
    return data["access_token"]


def _api(data, url, stop=None, **request):
    """Call the API, refreshing the token once if Strava rejects it, unless *stop* was set meanwhile."""
    token = access_token(data)  # may refresh first, which takes a while
    if stop is not None and stop.is_set():
        raise StravaError("Stopped waiting for Strava.")
    try:
        return _call(url, token=token, **request)
    except StravaError as exc:
        if exc.status != 401 or (stop is not None and stop.is_set()):
            raise
    token = access_token(data, refresh=True)
    if stop is not None and stop.is_set():
        raise StravaError("Stopped waiting for Strava.")
    try:
        return _call(url, token=token, **request)
    except StravaError as exc:
        if exc.status == 401:
            raise StravaError(f"{RELINK} {UPLOAD_BOX}", 401) from None
        raise


def disconnect():
    """Revoke Spinlock's access if Strava can be reached, then delete the tokens but keep the app keys."""
    # Unlink first, under the lock, taking the latest tokens with us: a refresh still in flight then
    # finds its login gone and saves nothing, so the rider cannot stay linked after Disconnect.
    with locked():
        data = load()
        if not linked(data):
            return data
        detached = dict(data)
        for key in ("access_token", "refresh_token", "expires_at", "athlete", "login"):
            data.pop(key, None)
        save(data)
    try:
        _call(REVOKE, {"token": detached["refresh_token"], "token_type_hint": "refresh_token"},
              basic=(detached["client_id"], detached["client_secret"]))
    except StravaError:
        pass  # unlinked here either way; strava.com/settings/apps can revoke access later
    return data


def ride_name(gpx: Path):
    """The track name in a Spinlock GPX file, or None."""
    path = []
    try:
        for event, element in ET.iterparse(gpx, events=("start", "end")):
            tag = element.tag.rpartition("}")[2]
            if event == "start":
                path.append(tag)
                if tag == "trkpt":
                    return None
            else:
                if path == ["gpx", "trk", "name"]:
                    return element.text or ""  # the track's own name, never a metadata or waypoint name
                path.pop()
    except (ET.ParseError, LookupError, ValueError):
        return None
    return None


def multipart(fields, filename, content):
    """A multipart/form-data body and its Content-Type for *fields* plus one file."""
    boundary = "spinlock-" + secrets.token_hex(16)
    parts = [f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
             for name, value in fields.items()]
    filename = filename.replace('"', "")
    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\n'
                 f'Content-Type: application/octet-stream\r\n\r\n'.encode() + content + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def upload(gpx, patience=120, stop=None) -> str:
    """Upload a finished ride and return its Strava activity address. Demo rides are refused.

    Setting the *stop* event ends the wait for Strava's processing early.
    """
    gpx = Path(gpx)
    stop = threading.Event() if stop is None else stop
    if gpx.with_suffix(SUFFIX).exists():
        raise StravaError("This ride is saved for later and can still be resumed. Finish it first "
                          "(F during the ride, or Saved rides > Finish ride).")
    name = ride_name(gpx)
    if name is None or not name.startswith("Virtual ride - "):
        raise StravaError("Demo rides use simulated sensors, so Spinlock never uploads them to Strava."
                          if name and name.startswith("Demo - ") else
                          f"{gpx.name} is not a ride Spinlock recorded from a trainer.")
    data = load()
    if not linked(data):
        raise StravaError("Strava is not connected. Connect it in Settings > Strava.")
    body, kind = multipart({
        "data_type": "gpx.gz", "name": name.removeprefix("Virtual ride - "), "trainer": 1,
        # VirtualRide keeps a virtual ride on real roads off outdoor segment leaderboards.
        "sport_type": "VirtualRide",
        "external_id": gpx.stem, "description": "Ridden in Spinlock",
    }, gpx.name + ".gz", gzip.compress(gpx.read_bytes()))
    status = _api(data, UPLOADS, body=body, kind=kind)
    deadline = time.monotonic() + patience
    while True:
        if error := status.get("error"):
            if not isinstance(error, str):
                raise StravaError(BAD_REPLY)
            if "duplicate" in error.lower():
                found = re.search(r"activit(?:y|ies)\D{0,3}(\d+)", error)
                url = ACTIVITY + found.group(1) if found else "https://www.strava.com/athlete/training"
                raise StravaError("This ride is already on Strava.", url=url)
            raise StravaError(f"Strava could not import the ride: {html.unescape(re.sub('<[^>]+>', '', error))}")
        if status.get("activity_id"):
            activity_id = str(status["activity_id"])
            if not activity_id.isdecimal():
                raise StravaError(BAD_REPLY)
            return ACTIVITY + activity_id
        upload_id = status.get("id_str") or status.get("id")
        if not str(upload_id).isdecimal():
            raise StravaError(BAD_REPLY)
        # Strava asks for at most one status check a second.
        if time.monotonic() > deadline or stop.wait(2):
            raise StravaError("Strava is still processing the ride. It should appear in your feed shortly.")
        status = _api(data, f"{UPLOADS}/{upload_id}", stop=stop, timeout=POLL_TIMEOUT)


def link_terminal():
    """Set up Strava from the terminal: app keys, then approval in a browser or by pasting."""
    from getpass import getpass

    try:
        data = load()
    except StravaError as exc:
        print(f"{exc} Entering the keys again replaces it.")
        data = {}
    print(f"""Spinlock uploads rides through your own Strava API application.
  1. Open {APP_PAGE} and create an application (a Strava subscription is needed).
     Any name works. Category: Training. Website: http://localhost
  2. Set Authorization Callback Domain to: localhost
  3. Copy the Client ID and Client Secret below. They are saved in {path()} (mode 0600).""")
    client_id = input(f"Client ID [{data.get('client_id', '')}] > ").strip() or data.get("client_id", "")
    secret = getpass("Client Secret (hidden, Enter keeps the saved one) > ").strip() or data.get("client_secret", "")
    data = set_app(check_client_id(client_id), check_secret(secret))
    with Login(data) as login:
        print(f"\nOpen this address, sign in and choose Authorize. {UPLOAD_BOX}\n\n  {login.url}\n")
        reply = None
        if open_browser(login.url):
            print("Waiting for the browser. Press Ctrl+C to paste the address instead.", flush=True)
            try:
                while (reply := login.poll()) is None:
                    time.sleep(.2)
            except KeyboardInterrupt:
                print()
        if reply is None:
            print("On another device the last page will not load. That is expected: copy its address.")
            reply = input("Paste the address from the browser > ")
        data = login.finish(reply)
    setting = "Finished rides upload automatically." if data["auto_upload"] else "Auto-upload is off."
    print(f"Connected as {data['athlete']}. {setting}")
