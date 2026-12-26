import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from yt_tier1_engine.db import (
    approve_rendered_video,
    create_topic,
    create_video,
    get_upload_record,
    initialize_database,
    record_uploaded_video,
    transition_video,
)
from yt_tier1_engine.upload_yt import _chapters, _credentials, build_upload_plan, upload_video
from yt_tier1_engine.cli import main


class YouTubeConnectionTests(unittest.TestCase):
    def test_connect_only_reads_owned_channels(self):
        service = Mock()
        channels = service.channels.return_value
        channels.list.return_value.execute.return_value = {
            "items": [{"snippet": {"title": "Test channel"}, "id": "UC123"}]
        }
        modules = {
            "googleapiclient.discovery": SimpleNamespace(build=lambda *a, **kw: service),
            "googleapiclient.errors": SimpleNamespace(HttpError=Exception),
        }
        with (
            patch.dict("sys.modules", modules),
            patch("yt_tier1_engine.upload_yt.youtube_credentials") as authorize,
            patch("yt_tier1_engine.cli.initialize_database") as initialize,
            patch("builtins.print") as output,
        ):
            self.assertEqual(main(["youtube-connect"]), 0)
        authorize.assert_called_once_with(analytics=True)
        channels.list.assert_called_once_with(part="snippet", mine=True)
        service.videos.assert_not_called()
        initialize.assert_not_called()
        self.assertIn("Test channel (UC123)", output.call_args.args[0])

    def test_oauth_grants_and_partial_consent(self):
        flow = Mock()
        login = flow.from_client_config.return_value.run_local_server
        login.return_value.to_json.return_value = "saved"
        cached = Mock()
        cached.from_authorized_user_file.return_value.has_scopes.return_value = False
        cached.from_authorized_user_file.return_value.scopes = []
        modules = {
            "google.auth.transport.requests": SimpleNamespace(Request=Mock()),
            "google.oauth2.credentials": SimpleNamespace(Credentials=cached),
            "google_auth_oauthlib.flow": SimpleNamespace(InstalledAppFlow=flow),
        }
        prefix = "https://www.googleapis.com/auth/"
        with tempfile.TemporaryDirectory() as folder, patch.dict("sys.modules", modules):
            client = Path(folder) / "client.json"
            token = Path(folder) / "token.json"
            client.write_text(json.dumps({"installed": {
                "client_id": "test", "client_secret": "test",
                "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                "token_uri": "https://oauth2.googleapis.com/token",
            }}))
            for options, scopes in [
                ({"analytics": True}, ["yt-analytics.readonly", "youtube.readonly"]),
                ({"captions": True}, ["youtube.force-ssl"]),
                ({}, ["youtube.upload"]),
            ]:
                expected = {prefix + scope for scope in scopes}
                login.return_value.granted_scopes = expected
                _credentials(client, token, **options)
                self.assertEqual(set(flow.from_client_config.call_args.args[1]), expected)
                self.assertEqual(token.read_text(), "saved")
            login.return_value.granted_scopes = [prefix + "youtube.readonly"]
            login.return_value.to_json.return_value = "partial"
            with self.assertRaisesRegex(RuntimeError, "permissions"):
                _credentials(client, token, analytics=True)
            self.assertEqual(token.read_text(), "saved")
            with self.assertRaisesRegex(RuntimeError, "separate"):
                _credentials(client, client)


class GateTwoTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.db = self.root / "pipeline.db"
        initialize_database(self.db)
        topic = create_topic(self.db, "Example", "https://example.test/source")
        self.video_id = create_video(self.db, topic)

    def tearDown(self):
        self.temp.cleanup()

    def rendered(self):
        for state in ("RESEARCHED", "PACKAGED", "SCRIPT_APPROVED", "RENDERED"):
            transition_video(self.db, self.video_id, state)
        path = self.root / str(self.video_id) / "final.mp4"
        path.parent.mkdir()
        path.write_bytes(b"mp4")
        return path.parent

    def test_approval_persists_gate_two_fields_and_rejects_wrong_state(self):
        with self.assertRaisesRegex(ValueError, "Only RENDERED"):
            approve_rendered_video(self.db, self.video_id)
        self.rendered()
        at = approve_rendered_video(self.db, self.video_id, notes="Watched through", synthetic_disclosure=True)
        record = get_upload_record(self.db, self.video_id)
        self.assertEqual(record["status"], "QA_APPROVED")
        self.assertEqual(record["synthetic_disclosure"], 1)
        self.assertTrue(at)

    def test_approval_is_single_transition(self):
        self.rendered()
        approve_rendered_video(self.db, self.video_id)
        with self.assertRaisesRegex(ValueError, "Only RENDERED"):
            approve_rendered_video(self.db, self.video_id)

    def test_chapters_use_caption_boundaries_and_skip_short_or_unmatched_scenes(self):
        srt = self.root / "captions.srt"
        scenes = [{"narration": f"Part {n}", "on_screen_text": f"Chapter {n}"} for n in range(5)]
        times = [0, 4, 12, 24, 38, 40]
        srt.write_text("\n\n".join(
            f"{n+1}\n00:00:{start:02},000 --> 00:00:{end:02},000\nPart {n}"
            for n, (start, end) in enumerate(zip(times, times[1:]))
        ), encoding="utf8")
        self.assertEqual(_chapters(scenes, srt), ["00:00 Chapter 0", "00:12 Chapter 2", "00:24 Chapter 3"])
        scenes[1]["narration"] = "Different"
        self.assertEqual(_chapters(scenes, srt), [])

    def test_gate_two_rejects_bad_choices(self):
        self.rendered()
        for options in ({"made_for_kids": "no"}, {"thumbnail_index": 4}, {"thumbnail_index": True}):
            with self.assertRaises(ValueError):
                approve_rendered_video(self.db, self.video_id, **options)
        self.assertEqual(get_upload_record(self.db, self.video_id)["status"], "RENDERED")

    def test_approve_video_cli_requires_nonempty_final_mp4(self):
        run_dir = self.root / str(self.video_id)
        run_dir.mkdir()
        args = ["--database", str(self.db), "approve-video", "--video-id", str(self.video_id),
                "--output-dir", str(self.root), "--notes", "Watched end to end",
                "--synthetic-disclosure", "yes"]
        self.assertEqual(main(args), 2)
        self.assertEqual(get_upload_record(self.db, self.video_id)["status"], "DISCOVERED")
        (run_dir / "final.mp4").write_bytes(b"video")
        for state in ("RESEARCHED", "PACKAGED", "SCRIPT_APPROVED", "RENDERED"):
            transition_video(self.db, self.video_id, state)
        self.assertEqual(main(args), 0)
        record = get_upload_record(self.db, self.video_id)
        self.assertEqual(record["status"], "QA_APPROVED")
        self.assertEqual(record["synthetic_disclosure"], 1)

    def test_dry_run_assembles_sources_attributions_and_optional_media(self):
        run_dir = self.rendered()
        transition_video(self.db, self.video_id, "QA_APPROVED")
        from yt_tier1_engine.db import record_asset_license
        connection = __import__("sqlite3").connect(self.db)
        try:
            connection.execute("INSERT INTO dossiers (video_id, dossier_json, created_at) VALUES (?, ?, 'now')",
                (self.video_id, json.dumps({"source_urls": ["https://source.test/a"]})))
            connection.execute("INSERT INTO script_packages (video_id, script_json, created_at) VALUES (?, ?, 'now')",
                (self.video_id, json.dumps({"selected_title": "A science story",
                    "description": "Description\n\nSources:\n- https://source.test/a\n- https://source.test/b",
                    "source_urls": ["https://source.test/a", "https://source.test/b"]})))
            connection.commit()
        finally:
            connection.close()
        record_asset_license(self.db, video_id=self.video_id, scene_id=1, provider="Wikimedia Commons",
            source_url="https://commons.wikimedia.org/file", license_name="CC BY-SA",
            license_url="https://creativecommons.org/licenses/by-sa/4.0/", attribution="By Example",
            commercial_ok=True, local_path="asset.png", rights_note="")
        (run_dir / "thumbnail_1.png").write_bytes(b"png")
        (run_dir / "captions.srt").write_text("1\n", encoding="utf-8")
        plan = upload_video(self.db, self.video_id, output_dir=self.root, dry_run=True)
        self.assertIn("https://source.test/b", plan.metadata.description)
        self.assertEqual(plan.metadata.description.count("Sources:"), 1)
        self.assertEqual(plan.metadata.description.count("https://source.test/a"), 1)
        self.assertIn("By Example", plan.metadata.description)
        self.assertEqual(plan.metadata.category_id, "28")
        self.assertEqual(plan.metadata.default_language, "en-US")
        self.assertEqual(plan.privacy, "private")
        self.assertEqual(plan.thumbnail_path.name, "thumbnail_1.png")
        self.assertEqual(plan.captions_path.name, "captions.srt")

    def test_cli_prints_studio_link_for_uploaded_watch_url(self):
        with patch("yt_tier1_engine.upload_yt.upload_video", return_value="https://www.youtube.com/watch?v=abc123"), \
             patch("builtins.print") as output:
            self.assertEqual(main(["--database", str(self.db), "upload", "--video-id", str(self.video_id)]), 0)
        output.assert_called_once_with("YouTube Studio: https://studio.youtube.com/video/abc123/edit")

    def test_mock_upload_sets_privacy_thumbnail_captions_and_state(self):
        run_dir = self.rendered()
        approve_rendered_video(self.db, self.video_id, synthetic_disclosure=True,
                               made_for_kids=False, thumbnail_index=2)
        connection = __import__("sqlite3").connect(self.db)
        try:
            connection.execute("INSERT INTO script_packages (video_id, script_json, created_at) VALUES (?, '{}', 'now')", (self.video_id,))
            connection.commit()
        finally:
            connection.close()
        (run_dir / "thumbnail_1.png").write_bytes(b"png")
        (run_dir / "captions.srt").write_text("1\n", encoding="utf-8")
        inserted = {}
        with self.assertRaisesRegex(ValueError, "approved thumbnail"):
            build_upload_plan(self.db, self.video_id, output_dir=self.root)
        (run_dir / "thumbnail_2.png").write_bytes(b"png")
        class Request:
            def __init__(self, response=None): self.response = response
            def execute(self): return self.response or {}
        class Videos:
            def insert(self, **kwargs):
                inserted.update(kwargs)
                return Request({"id": "abc123"})
        class Thumbnails:
            def set(self, **kwargs): inserted["thumbnail"] = kwargs; return Request()
        class Captions:
            def insert(self, **kwargs): inserted["captions"] = kwargs; return Request()
        service = SimpleNamespace(videos=lambda: Videos(), thumbnails=lambda: Thumbnails(), captions=lambda: Captions())
        fake_google = SimpleNamespace(build=lambda *args, **kwargs: service)
        fake_http = SimpleNamespace(MediaFileUpload=lambda *args, **kwargs: (args, kwargs))
        with patch("yt_tier1_engine.upload_yt._credentials", return_value=object()) as authorize, \
             patch.dict("sys.modules", {"googleapiclient.discovery": fake_google, "googleapiclient.http": fake_http}):
            url = upload_video(self.db, self.video_id, output_dir=self.root, privacy="unlisted")
        self.assertEqual(url, "https://www.youtube.com/watch?v=abc123")
        self.assertTrue(authorize.call_args.kwargs["captions"])
        self.assertEqual(inserted["body"]["status"]["privacyStatus"], "unlisted")
        self.assertTrue(inserted["body"]["status"]["containsSyntheticMedia"])
        self.assertIs(inserted["body"]["status"]["selfDeclaredMadeForKids"], False)
        self.assertEqual(inserted["thumbnail"]["media_body"][0][0], str(run_dir / "thumbnail_2.png"))
        self.assertIn("thumbnail", inserted)
        self.assertIn("captions", inserted)
        self.assertEqual(get_upload_record(self.db, self.video_id)["status"], "UPLOADED")

    def test_thumbnail_failure_preserves_upload_and_still_sends_captions(self):
        run_dir = self.rendered()
        approve_rendered_video(self.db, self.video_id, synthetic_disclosure=True)
        (run_dir / "thumbnail_1.png").write_bytes(b"png")
        (run_dir / "captions.srt").write_text("1\n", encoding="utf-8")
        service = Mock()
        service.videos.return_value.insert.return_value.execute.return_value = {"id": "existing"}
        forbidden = PermissionError("denied")
        forbidden.resp = SimpleNamespace(status=403)
        service.thumbnails.return_value.set.return_value.execute.side_effect = forbidden
        modules = {
            "googleapiclient.discovery": SimpleNamespace(build=lambda *a, **kw: service),
            "googleapiclient.http": SimpleNamespace(MediaFileUpload=Mock()),
        }
        with (
            patch("yt_tier1_engine.upload_yt.get_script_package", return_value="{}"),
            patch("yt_tier1_engine.upload_yt.youtube_credentials"),
            patch.dict("sys.modules", modules),
            self.assertLogs("yt_tier1_engine.upload_yt", level="WARNING") as log,
        ):
            upload_video(self.db, self.video_id, output_dir=self.root)
            with self.assertRaisesRegex(ValueError, "UPLOADED"):
                upload_video(self.db, self.video_id, output_dir=self.root)
        self.assertIn("thumbnail (HTTP 403)", log.output[0])
        self.assertEqual(get_upload_record(self.db, self.video_id)["youtube_video_id"], "existing")
        service.videos.return_value.insert.assert_called_once()
        service.captions.return_value.insert.return_value.execute.assert_called_once()

    def test_record_upload_rejects_non_approved_state(self):
        with self.assertRaisesRegex(ValueError, "Only QA_APPROVED"):
            record_uploaded_video(self.db, self.video_id, "x")


if __name__ == "__main__":
    unittest.main()
