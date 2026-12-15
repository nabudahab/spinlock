"""Strava keys, OAuth, uploads and the setup screen, with a fake Strava in place of the network."""
import asyncio
from contextlib import redirect_stderr, redirect_stdout
import email
from email import policy
import gzip
import http.client
from importlib.util import find_spec
import io
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import AsyncMock, patch
import urllib.error
import urllib.parse

from spinlock import strava
from spinlock.__main__ import main, options

# Keep the suite away from the real settings file.
os.environ.setdefault("SPINLOCK_CONFIG_DIR", os.path.join(tempfile.gettempdir(), f"spinlock-tests-{os.getpid()}"))

SECRET = "0123456789abcdef0123456789abcdef01234567"
TOKENS = {"token_type": "Bearer", "access_token": "a1", "refresh_token": "r1", "expires_at": 4_000_000_000,
          "expires_in": 21600, "scope": "read activity:write", "athlete": {"firstname": "Ada", "lastname": "L"}}
GPX = ('<?xml version="1.0" encoding="UTF-8"?>\n<gpx><trk><name>{name}</name><type>VirtualRide</type><trkseg>\n'
       '<trkpt lat="40.4" lon="-86.9"><ele>190.00</ele><time>2026-12-09T10:00:00.000Z</time></trkpt>\n'
       '</trkseg></trk></gpx>\n')


class Pauses(list):
    """Stands in for upload's stop event: records each wait and never stops unless told to."""

    def __init__(self, stop=False):
        super().__init__()
        self.stop = stop

    def wait(self, seconds):
        self.append(seconds)
        return self.stop

    def is_set(self):
        return self.stop


class FakeStrava:
    """Stands in for urlopen: records each request and answers with the next reply.

    A reply is a JSON object, an HTTP status code to fail with, or an exception to raise.
    """

    def __init__(self, *replies):
        self.replies, self.requests = list(replies), []

    def __call__(self, request, timeout=None):
        self.requests.append(request)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, int):
            raise urllib.error.HTTPError(request.full_url, reply, "refused", {},
                                         io.BytesIO(b'{"message": "Authorization Error", "errors": []}'))
        return io.BytesIO(json.dumps(reply).encode())

    def form(self, index):
        return dict(urllib.parse.parse_qsl(self.requests[index].data.decode()))


class Folder(unittest.TestCase):
    """Each test gets its own config folder, so strava.json starts absent."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        environment = patch.dict(os.environ, SPINLOCK_CONFIG_DIR=folder.name)
        environment.start()
        self.addCleanup(environment.stop)

    def serve(self, *replies):
        fake = FakeStrava(*replies)
        patcher = patch("urllib.request.urlopen", fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        return fake

    def link(self, **values):
        data = {"client_id": "12345", "client_secret": SECRET, "access_token": "a0", "refresh_token": "r0",
                "expires_at": time.time() + 3600, "athlete": "Ada L", "login": "ada", "auto_upload": True, **values}
        strava.save(data)
        return data

    def ride(self, name="Virtual ride - Kerber Hill", stem="ride-20261209-100000"):
        gpx = self.folder / f"{stem}.gpx"
        gpx.write_text(GPX.format(name=name), encoding="utf-8")
        return gpx


class StravaTests(Folder):
    @unittest.skipIf(sys.platform == "win32", "POSIX file modes")
    def test_keys_file_is_private_and_separate_from_settings(self):
        strava.path().parent.mkdir(parents=True, exist_ok=True)
        strava.path().write_text("{}")
        os.chmod(strava.path(), 0o644)
        strava.set_app("12345", SECRET.upper())
        self.assertEqual(stat.S_IMODE(strava.path().stat().st_mode), 0o600)
        self.assertEqual(strava.load(), {"auto_upload": True, "client_id": "12345", "client_secret": SECRET})
        self.assertFalse((self.folder / "config.json").exists())
        with self.assertRaises(ValueError):
            strava.check_client_id("12a")
        with self.assertRaises(ValueError):
            strava.check_secret("not a secret")

    def test_new_keys_drop_the_old_link(self):
        self.link()
        strava.set_app("12345", SECRET)
        self.assertTrue(strava.linked(strava.load()))
        strava.set_app("999", SECRET)
        self.assertFalse(strava.linked(strava.load()))

    def test_login_listens_on_localhost_and_exchanges_the_code(self):
        fake = self.serve(TOKENS)
        with strava.Login(strava.set_app("12345", SECRET)) as login:
            query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(login.url).query))
            self.assertEqual((query["client_id"], query["response_type"], query["approval_prompt"]),
                             ("12345", "code", "auto"))
            self.assertIn("activity:write", query["scope"].split(","))
            redirect = urllib.parse.urlsplit(query["redirect_uri"])
            self.assertEqual(redirect.hostname, "127.0.0.1")  # the address the listener is bound to
            pages = []

            def visit(target):
                # Exactly where the browser goes: the advertised host and port.
                connection = http.client.HTTPConnection(redirect.hostname, redirect.port, timeout=5)
                connection.request("GET", target)
                pages.append(connection.getresponse().status)
                connection.close()

            def answer(target):
                browser = threading.Thread(target=visit, args=(target,))
                browser.start()
                deadline = time.monotonic() + 5
                while (reply := login.poll()) is None and browser.is_alive() and time.monotonic() < deadline:
                    time.sleep(.01)
                browser.join(5)
                return reply

            # A stray request or another attempt's redirect leaves the listener waiting for the real one.
            self.assertIsNone(answer("/favicon.ico"))
            self.assertIsNone(answer("/strava?state=forged&code=evil&scope=read,activity:write"))
            reply = answer(f"/strava?state={login.state}&code=c0de&scope=read,activity:write")
            self.assertEqual(pages, [404, 404, 200])
            data = login.finish(reply)
        self.assertEqual(fake.form(0), {"client_id": "12345", "client_secret": SECRET, "code": "c0de",
                                        "grant_type": "authorization_code"})
        self.assertEqual(fake.requests[0].full_url, strava.TOKEN)
        saved = strava.load()
        self.assertEqual((saved["access_token"], saved["refresh_token"], saved["athlete"]), ("a1", "r1", "Ada L"))
        self.assertEqual(data, saved)
        self.assertTrue(strava.wants_upload(demo=False))
        self.assertFalse(strava.wants_upload(demo=True))

    def test_state_mismatch_denial_and_missing_upload_scope_are_rejected(self):
        fake = self.serve({**TOKENS, "scope": "read"})
        with strava.Login(strava.set_app("12345", SECRET)) as login:
            for answer, words in (
                ("http://localhost:1/strava?state=forged&code=c0de&scope=activity:write", "older Connect"),
                (f"http://localhost:1/strava?state={login.state}&error=access_denied", "not granted"),
                (f"http://localhost:1/strava?state={login.state}&code=c0de&scope=read", "upload"),
                ("http://localhost:1/strava", "code="),
                ("0123456789abcdef0123456789abcdef", "code="),  # a bare code carries no state to check
            ):
                with self.subTest(answer=answer), self.assertRaisesRegex(strava.StravaError, words):
                    login.finish(answer)
            self.assertFalse(fake.requests)  # nothing reached Strava
            # The token reply's granted scope is checked too.
            with self.assertRaisesRegex(strava.StravaError, "permission to upload"):
                login.finish(f"state={login.state}&code=c0de")
        self.assertFalse(strava.linked(strava.load()))

    def test_refresh_before_expiry_then_upload_and_poll(self):
        self.link(expires_at=time.time() + 60)
        fake = self.serve(
            {"access_token": "a2", "refresh_token": "r2", "expires_at": 4_000_000_000, "expires_in": 21600},
            {"id": 98765432109, "id_str": "98765432109", "error": None, "activity_id": None,
             "status": "Your activity is still being processed."},
            {"id": 98765432109, "id_str": "98765432109", "error": None, "activity_id": 555,
             "status": "Your activity is ready."},
            {"id": 555, "sport_type": "VirtualRide", "trainer": True},
        )
        gpx = self.ride()
        pauses = Pauses()
        self.assertEqual(strava.upload(gpx, stop=pauses), "https://www.strava.com/activities/555")
        self.assertEqual(fake.form(0)["grant_type"], "refresh_token")
        self.assertEqual(fake.form(0)["refresh_token"], "r0")
        self.assertEqual(fake.requests[1].get_header("Authorization"), "Bearer a2")
        self.assertEqual(fake.requests[2].full_url, strava.UPLOADS + "/98765432109")
        self.assertEqual(fake.requests[2].get_method(), "GET")
        self.assertEqual(fake.requests[3].full_url, strava.ACTIVITIES + "/555")
        self.assertEqual(fake.requests[3].get_method(), "PUT")
        self.assertEqual(json.loads(fake.requests[3].data.decode()), {"sport_type": "VirtualRide", "trainer": True})
        self.assertTrue(all(pause >= 1 for pause in pauses))
        self.assertEqual(strava.load()["refresh_token"], "r2")

        # The multipart body carries the gzipped GPX and the upload fields.
        request = fake.requests[1]
        self.assertEqual((request.full_url, request.get_method()), (strava.UPLOADS, "POST"))
        message = email.message_from_bytes(b"Content-Type: " + request.get_header("Content-type").encode()
                                           + b"\r\n\r\n" + request.data, policy=policy.HTTP)
        self.assertTrue(message.is_multipart())
        parts = {part.get_param("name", header="content-disposition"): part for part in message.iter_parts()}
        fields = {name: part.get_content().strip() for name, part in parts.items() if name != "file"}
        self.assertEqual(fields, {"data_type": "gpx.gz", "name": "Kerber Hill", "trainer": "1",
                                  "external_id": gpx.stem, "description": "Ridden in Spinlock",
                                  "activity_type": "VirtualRide", "sport_type": "VirtualRide"})
        self.assertEqual(parts["file"].get_filename(), gpx.name + ".gz")
        self.assertEqual(gzip.decompress(parts["file"].get_payload(decode=True)), gpx.read_bytes())

    def test_failed_virtual_ride_update_keeps_activity_url(self):
        self.link()
        self.serve({"id": 7, "id_str": "7", "error": None, "activity_id": 555}, 503)
        with self.assertRaisesRegex(strava.StravaError, "could not mark it as a Virtual Ride") as caught:
            strava.upload(self.ride())
        self.assertEqual(caught.exception.url, "https://www.strava.com/activities/555")

    def test_gpx_log_marks_track_as_virtual_ride(self):
        from datetime import datetime, timezone
        from spinlock.ride import GpxLog

        gpx = self.folder / "virtual.gpx"
        with GpxLog(gpx, "Kerber Hill", demo=False, start=datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)) as log:
            log.count = 1  # keep the file on exit
        self.assertIn("<type>VirtualRide</type>", gpx.read_text(encoding="utf-8"))

    def test_duplicate_and_processing_errors(self):
        self.link()
        upload = {"id": 7, "id_str": "7", "error": None, "activity_id": None}
        self.serve(upload, {**upload, "error": "ride.gpx.gz duplicate of activity 21234316"},
                   {**upload, "error": "Time information is missing from file."})
        with self.assertRaises(strava.StravaError) as caught:
            strava.upload(self.ride(), stop=Pauses())
        self.assertEqual(str(caught.exception), "This ride is already on Strava.")
        self.assertEqual(caught.exception.url, "https://www.strava.com/activities/21234316")
        with self.assertRaisesRegex(strava.StravaError, "could not import the ride: Time information") as caught:
            strava.upload(self.ride(), stop=Pauses())
        self.assertIsNone(caught.exception.url)

    def test_stopping_ends_the_wait_for_processing(self):
        self.link()
        fake = self.serve({"id": 7, "id_str": "7", "error": None, "activity_id": None})
        with self.assertRaisesRegex(strava.StravaError, "still processing"):
            strava.upload(self.ride(), stop=Pauses(stop=True))
        self.assertEqual(len(fake.requests), 1)  # the upload went; no status checks after the stop

    def test_unfinished_unknown_and_demo_rides_never_upload(self):
        self.link()
        fake = self.serve()
        saved = self.ride(stem="saved")
        saved.with_suffix(".spin").write_bytes(b"")
        stranger = self.folder / "stranger.gpx"
        stranger.write_text('<?xml version="1.0"?><gpx><trk><trkseg/></trk></gpx>')
        # A workout name may hold a line break; the name is read as XML, not by pattern.
        demo = self.ride(name="Demo - Kerber Hill / Two\nlines")
        for gpx, words in ((saved, "Finish it first"), (stranger, "not a ride Spinlock recorded"), (demo, "Demo rides")):
            with self.subTest(gpx=gpx.name), self.assertRaisesRegex(strava.StravaError, words):
                strava.upload(gpx)
            with self.subTest(gpx=gpx.name), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertEqual(main(["--strava-upload", str(gpx)]), 1)
        self.assertFalse(fake.requests)

    def test_a_token_refresh_keeps_changes_made_meanwhile(self):
        self.link(expires_at=time.time() + 60)
        snapshot = strava.load()  # an upload thread's copy, taken before the rider turned uploads off
        strava.change(auto_upload=False)
        self.serve({"access_token": "a2", "refresh_token": "r2", "expires_at": 4_000_000_000})
        self.assertEqual(strava.access_token(snapshot), "a2")
        saved = strava.load()
        self.assertEqual((saved["access_token"], saved["auto_upload"]), ("a2", False))
        # A disconnect made meanwhile stands as well.
        self.serve({})
        strava.disconnect()
        self.serve({"access_token": "a3", "refresh_token": "r3", "expires_at": 4_000_000_000})
        strava.access_token(dict(snapshot, refresh_token="r2"), refresh=True)
        self.assertFalse(strava.linked(strava.load()))

    def test_another_process_holding_the_file_makes_a_refresh_wait(self):
        import subprocess
        self.link(expires_at=time.time() + 60)
        snapshot = strava.load()
        child = subprocess.Popen([sys.executable, "-c", (
            "import sys, time\nfrom spinlock import strava\n"
            "with strava.locked():\n    strava.save(dict(strava.load(), auto_upload=False))\n"
            "    print('locked', flush=True)\n    time.sleep(.5)\n")],
            stdout=subprocess.PIPE, text=True, env=dict(os.environ, PYTHONPATH=os.getcwd()))
        self.addCleanup(child.wait)
        self.assertEqual(child.stdout.readline().strip(), "locked")
        self.serve({"access_token": "a2", "refresh_token": "r2", "expires_at": 4_000_000_000})
        began = time.monotonic()
        strava.access_token(snapshot)
        self.assertGreater(time.monotonic() - began, .3)  # it waited for the other process
        saved = strava.load()
        self.assertEqual((saved["access_token"], saved["auto_upload"]), ("a2", False))

    def test_a_refresh_beaten_by_another_upload_uses_its_tokens(self):
        self.link(expires_at=time.time() + 60)
        snapshot = strava.load()
        strava.save(dict(snapshot, access_token="a9", refresh_token="r9", expires_at=4_000_000_000))  # the other upload
        self.serve(400)  # Strava rejects the rotated refresh token r0
        self.assertEqual(strava.access_token(snapshot), "a9")
        self.assertEqual(strava.load()["refresh_token"], "r9")

    def test_a_slow_disconnect_leaves_an_account_linked_meanwhile(self):
        self.link()
        call = strava._call

        def revoke_while_relinking(url, *args, **kwargs):
            self.assertEqual(url, strava.REVOKE)
            strava.save(dict(strava.load(), access_token="b1", refresh_token="b2", athlete="Bea"))
            return {}

        with patch.object(strava, "_call", revoke_while_relinking):
            strava.disconnect()
        self.assertEqual((strava.load()["refresh_token"], strava.load()["athlete"]), ("b2", "Bea"))
        self.assertIs(strava._call, call)

    def test_stopping_during_a_refresh_skips_the_retry(self):
        self.link()
        fake = self.serve(401, {"access_token": "a2", "refresh_token": "r2", "expires_at": 4_000_000_000})

        class StopDuringRefresh:
            checks = 0

            def is_set(self):
                self.checks += 1
                return self.checks > 2  # Esc arrives while the refresh after the rejected check is in flight

        with self.assertRaisesRegex(strava.StravaError, "Stopped"):
            strava._api(strava.load(), strava.UPLOADS + "/7", stop=StopDuringRefresh())
        self.assertEqual(len(fake.requests), 2)  # the check and the refresh, no retry

    def test_a_stopped_upload_does_not_refresh_and_retry_a_rejected_check(self):
        self.link()
        fake = self.serve(401)

        class StopDuringCheck:
            checks = 0

            def is_set(self):
                self.checks += 1
                return self.checks > 1  # Esc arrives while the check is in flight

        with self.assertRaises(strava.StravaError):
            strava._api(strava.load(), strava.UPLOADS + "/7", stop=StopDuringCheck())
        self.assertEqual(len(fake.requests), 1)  # no refresh after it

    def test_stopping_during_a_routine_refresh_skips_the_check(self):
        import threading
        self.link(expires_at=time.time() + 60)  # the next call refreshes first
        stop = threading.Event()
        replies = iter([{"access_token": "a2", "refresh_token": "r2", "expires_at": 4_000_000_000}])

        def refresh_then_escape(request, timeout=None):
            stop.set()  # Esc while the refresh is in flight
            return FakeStrava(next(replies))(request, timeout)

        with patch("urllib.request.urlopen", refresh_then_escape), \
                self.assertRaisesRegex(strava.StravaError, "Stopped"):
            strava._api(strava.load(), strava.UPLOADS + "/7", stop=stop)

    def test_a_late_refresh_never_overwrites_a_newer_rotation(self):
        self.link(expires_at=time.time() + 60)
        snapshot = strava.load()  # two uploads of one login both hold r0
        later = {"access_token": "a1", "refresh_token": "r1", "expires_at": 4_000_000_000}

        def network(request, timeout=None):
            # The second upload's refresh rotates r0 to r1 while the first's reply is still on its way.
            strava.save(dict(strava.load(), **later))
            return io.BytesIO(json.dumps({"access_token": "a0b", "refresh_token": "r0",
                                          "expires_at": 4_000_000_000}).encode())

        with patch("urllib.request.urlopen", network):
            self.assertEqual(strava.access_token(dict(snapshot)), "a0b")  # its own token works for this call
        self.assertEqual(strava.load()["refresh_token"], "r1")  # the valid, newer token stays

    def test_a_refresh_never_adopts_another_athletes_login(self):
        self.link(expires_at=time.time() + 60)
        snapshot = strava.load()  # rider A's upload
        strava.save(dict(snapshot, access_token="b1", refresh_token="b2", athlete="Bea", login="bea"))
        self.serve(400)  # Strava rejects A's old refresh token
        with self.assertRaisesRegex(strava.StravaError, "Connect again"):
            strava.access_token(snapshot)
        self.assertEqual(strava.load()["login"], "bea")

    def test_disconnect_wins_over_a_refresh_in_flight(self):
        self.link()
        snapshot = strava.load()  # an upload's copy

        def network(request, timeout=None):
            if request.full_url == strava.REVOKE:
                strava.access_token(dict(snapshot), refresh=True)  # the upload's refresh lands mid-revoke
                return io.BytesIO(b"{}")
            return io.BytesIO(json.dumps({"access_token": "a2", "refresh_token": "r2",
                                          "expires_at": 4_000_000_000}).encode())

        with patch("urllib.request.urlopen", network):
            strava.disconnect()
        self.assertFalse(strava.linked(strava.load()))
        self.assertFalse(strava.wants_upload(demo=False))

    def test_the_track_name_decides_not_a_metadata_name(self):
        self.link()
        fake = self.serve()
        gpx = self.folder / "mixed.gpx"
        gpx.write_text('<?xml version="1.0"?><gpx><metadata><name>Virtual ride - edited</name></metadata>'
                       '<trk><name>Demo - Kerber Hill</name><trkseg/></trk></gpx>')
        with self.assertRaisesRegex(strava.StravaError, "Demo rides"):
            strava.upload(gpx)
        self.assertFalse(fake.requests)

    def test_entering_keys_repairs_an_unreadable_file(self):
        strava.path().parent.mkdir(parents=True, exist_ok=True)
        strava.path().write_text("{broken")
        strava.set_app("12345", SECRET)
        self.assertEqual(strava.load()["client_id"], "12345")

    def test_rejected_token_refreshes_once_then_asks_to_relink(self):
        self.link()
        fake = self.serve(401, {"access_token": "a2", "refresh_token": "r2", "expires_at": 4_000_000_000},
                          {"id": 7, "id_str": "7", "error": None, "activity_id": 8},
                          {"id": 8, "sport_type": "VirtualRide", "trainer": True})
        self.assertTrue(strava.upload(self.ride()).endswith("/8"))
        self.assertEqual([r.get_header("Authorization") for r in (fake.requests[0], fake.requests[2])],
                         ["Bearer a0", "Bearer a2"])
        self.serve(401, {"access_token": "a3", "refresh_token": "r3", "expires_at": 4_000_000_000}, 401)
        with self.assertRaisesRegex(strava.StravaError, "Connect again"):
            strava.upload(self.ride())
        self.serve(401, 400)  # a revoked refresh token
        with self.assertRaisesRegex(strava.StravaError, "Connect again"):
            strava.upload(self.ride())

    def test_rate_limit_and_network_errors_are_friendly(self):
        self.link()
        self.serve(429, urllib.error.URLError("Name or service not known"), 503)
        for words in ("rate limit", "Could not reach Strava", "Strava is having trouble"):
            with self.subTest(words), self.assertRaisesRegex(strava.StravaError, words):
                strava.upload(self.ride())

    def test_demo_rides_are_never_uploaded(self):
        self.link()
        fake = self.serve()  # any request would fail on an empty reply list
        with self.assertRaisesRegex(strava.StravaError, "Demo"):
            strava.upload(self.ride(name="Demo - Kerber Hill", stem="demo-1"))
        output = self.folder / "demo.gpx"
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(main(["--demo", "--fast", "--duration", "5", "--output", str(output)]), 0)
        self.assertTrue(output.exists())
        self.assertFalse(fake.requests)

    def test_command_line_upload_and_unlink(self):
        self.link()
        self.serve({"id": 7, "id_str": "7", "error": None, "activity_id": 8},
                   {"id": 8, "sport_type": "VirtualRide", "trainer": True})
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(main(["--strava-upload", str(self.ride())]), 0)
        self.assertIn("On Strava: https://www.strava.com/activities/8", out.getvalue())

        self.serve(urllib.error.URLError("offline"))
        gpx = self.ride()
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            self.assertEqual(main(["--strava-upload", str(gpx)]), 1)
        self.assertIn(f"spinlock --strava-upload {gpx}", err.getvalue())

        fake = self.serve({})
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(["--strava-unlink"]), 0)
        self.assertEqual(fake.requests[0].full_url, strava.REVOKE)
        self.assertEqual(fake.form(0)["token"], "r0")
        self.assertTrue(fake.requests[0].get_header("Authorization").startswith("Basic "))
        self.assertEqual(set(strava.load()), {"client_id", "client_secret", "auto_upload"})

    def test_only_finished_rides_are_uploaded(self):
        gpx = self.ride()
        journal = gpx.with_suffix(".spin")
        journal.write_bytes(b"")  # a ride saved for later keeps its journal
        with patch("spinlock.__main__.run", AsyncMock(return_value=gpx)), patch.object(strava, "wants_upload", return_value=True), \
                patch("spinlock.__main__.upload") as upload:
            self.assertEqual(main(["--demo"]), 0)
            upload.assert_not_called()
            journal.unlink()  # Finish removes it
            self.assertEqual(main(["--demo"]), 0)
            upload.assert_called_once_with(gpx)

    def test_disconnect_forgets_tokens_even_offline(self):
        self.link()
        self.serve(urllib.error.URLError("offline"))
        strava.disconnect()
        self.assertFalse(strava.linked(strava.load()))
        self.assertEqual(strava.load()["client_id"], "12345")


@unittest.skipUnless(find_spec("pygame"), "install the gui extra for SDL tests")
class StravaScreenTests(Folder):
    def test_setup_screen_enters_keys_and_connects_by_pasting(self):
        from spinlock.gui import Window, pg

        fake = FakeStrava(TOKENS)
        with patch.dict(os.environ, SDL_VIDEODRIVER="dummy"), patch("urllib.request.urlopen", fake), \
             patch.object(strava, "open_browser", return_value=False):
            window = Window(options().parse_args(["--gui"]))
            self.addCleanup(window.close)
            seen, pages = [], []
            original_page, original_notice = window.strava_page, window.notice

            def key(code):
                pg.event.post(pg.event.Event(pg.KEYDOWN, key=code, mod=0))

            def typed(text):
                pg.event.post(pg.event.Event(pg.TEXTINPUT, text=text))
                key(pg.K_RETURN)

            def page(data, problem=""):
                original_page(data, problem)
                pages.append((window.focus, strava.linked(data), data.get("client_id"), problem))
                key(pg.K_ESCAPE if strava.linked(data) else pg.K_RETURN)

            def notice(title, detail="", *rest, **kwargs):
                original_notice(title, detail, *rest, **kwargs)
                if seen[-1:] == [title]:
                    return  # prompts redraw every frame; act once per screen
                seen.append(title)
                if title == "Strava Client ID":
                    typed("12345")
                elif title == "Strava Client Secret":
                    typed(SECRET)
                elif title == "Connect Strava":
                    self.state = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(str(detail).split()[-1]).query))["state"]
                    key(pg.K_RETURN)  # Paste address has focus
                elif title == "Paste the address":
                    typed(f"http://localhost:8/strava?state={self.state}&code={'c' * 40}&scope=read,activity:write")

            with patch.object(window, "strava_page", page), patch.object(window, "notice", notice):
                asyncio.run(asyncio.wait_for(window.strava(), 15))
        self.assertEqual(seen, ["Strava Client ID", "Strava Client Secret", "Connect Strava",
                                "Paste the address", "Connecting"])
        self.assertEqual(pages, [("keys", False, None, ""), ("connect", False, "12345", ""), ("done", True, "12345", "")])
        self.assertEqual(fake.form(0)["code"], "c" * 40)
        self.assertEqual(strava.load()["athlete"], "Ada L")

    def test_ride_upload_notice_links_to_the_activity(self):
        from spinlock.gui import Window, pg

        gpx = self.folder / "ride.gpx"
        gpx.write_text(GPX.format(name="Virtual ride - Kerber Hill"))
        titles = []
        with patch.dict(os.environ, SDL_VIDEODRIVER="dummy"), \
             patch.object(strava, "upload", return_value="https://www.strava.com/activities/8"):
            window = Window(options().parse_args(["--gui"]))
            self.addCleanup(window.close)
            original = window.notice

            def notice(title, *rest, **kwargs):
                original(title, *rest, **kwargs)
                titles.append(title)
                if title == "On Strava":
                    pg.event.post(pg.event.Event(pg.KEYDOWN, key=pg.K_RETURN, mod=0))

            with patch.object(window, "notice", notice):
                asyncio.run(asyncio.wait_for(window.upload(gpx), 15))
        self.assertEqual(titles, ["Uploading to Strava", "On Strava"])
        self.assertIn("view", window.buttons)
