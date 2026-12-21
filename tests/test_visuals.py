import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image

from yt_tier1_engine.db import (
    create_topic,
    create_video,
    get_asset_licenses,
    initialize_database,
)
from yt_tier1_engine.visuals import (
    _pexels_candidates,
    _safe_media_url,
    fetch_stock_clip,
    generate_thumbnails,
    render_scene_visuals,
)


class VideoResponse:
    def __init__(self, content: bytes) -> None:
        self.content = content

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, size: int = -1) -> bytes:
        if size < 0:
            content, self.content = self.content, b""
            return content
        content, self.content = self.content[:size], self.content[size:]
        return content


class VisualsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.database_path = self.root / "pipeline.db"
        initialize_database(self.database_path)
        topic_id = create_topic(
            self.database_path,
            "Visual test topic",
            "https://example.org/visual",
        )
        self.video_id = create_video(self.database_path, topic_id)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_selects_landscape_full_hd_pexels_file(self) -> None:
        candidates = _pexels_candidates(
            {
                "videos": [
                    {
                        "url": "https://www.pexels.com/video/example/",
                        "user": {"name": "Creator"},
                        "video_files": [
                            {
                                "width": 1280,
                                "height": 720,
                                "file_type": "video/mp4",
                                "link": "https://videos.pexels.com/sd.mp4",
                            },
                            {
                                "width": 1920,
                                "height": 1080,
                                "file_type": "video/mp4",
                                "link": "https://videos.pexels.com/hd.mp4",
                            },
                        ],
                    }
                ]
            }
        )
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0].width, 1920)
        self.assertEqual(candidates[0].height, 1080)
        self.assertEqual(candidates[0].attribution, "Video by Creator on Pexels")

    def test_stock_clip_download_records_license_and_reuses_cached_asset(self) -> None:
        response_data = {
            "videos": [
                {
                    "url": "https://www.pexels.com/video/example/",
                    "user": {"name": "Creator"},
                    "video_files": [
                        {
                            "width": 1920,
                            "height": 1080,
                            "file_type": "video/mp4",
                            "link": "https://videos.pexels.com/hd.mp4",
                        }
                    ],
                }
            ]
        }
        media = bytearray(512)
        media[4:8] = b"ftyp"
        with (
            patch("yt_tier1_engine.visuals._http_json", return_value=response_data),
            patch(
                "yt_tier1_engine.visuals.urlopen",
                return_value=VideoResponse(bytes(media)),
            ) as urlopen_mock,
        ):
            path = fetch_stock_clip(
                database_path=self.database_path,
                video_id=self.video_id,
                scene_id=3,
                query="semiconductor factory",
                output_dir=self.root / "visuals",
                pexels_api_key="test-key",
            )
        self.assertTrue(path.is_file())
        self.assertEqual(urlopen_mock.call_count, 1)
        licenses = get_asset_licenses(self.database_path, self.video_id)
        self.assertEqual(len(licenses), 1)
        self.assertEqual(licenses[0].license_name, "Pexels License")
        self.assertTrue(licenses[0].commercial_ok)
        self.assertIn("verify", licenses[0].rights_note)

        with patch("yt_tier1_engine.visuals._http_json") as api_mock:
            cached = fetch_stock_clip(
                database_path=self.database_path,
                video_id=self.video_id,
                scene_id=3,
                query="changed query",
                output_dir=self.root / "visuals",
            )
        api_mock.assert_not_called()
        self.assertEqual(cached, path)

    def test_rejects_non_provider_download_hosts(self) -> None:
        with self.assertRaisesRegex(ValueError, "untrusted media"):
            _safe_media_url("pexels", "https://example.org/video.mp4")

    def test_chart_and_callout_visuals_are_full_hd_pngs(self) -> None:
        chart_scene = SimpleNamespace(
            scene_id=1,
            visual_type="custom_chart",
            visual_brief="Compare chip production over time",
            narration="This comparison shows a grounded trend.",
            chart_spec={
                "title": "Production trend",
                "chart_type": "line",
                "unit": "million units",
                "points": [
                    {"label": "2022", "value": 12, "source_url": "https://example.org/a"},
                    {"label": "2023", "value": 18, "source_url": "https://example.org/b"},
                ],
            },
        )
        card_scene = SimpleNamespace(
            scene_id=2,
            visual_type="primary_doc",
            visual_brief="A filing reveals a pivotal investment decision.",
            narration="The company documented its plans in a public filing.",
            chart_spec=None,
        )
        script = SimpleNamespace(
            selected_title="Inside a semiconductor decision",
            scenes=[chart_scene, card_scene],
        )
        outputs = render_scene_visuals(
            database_path=self.database_path,
            video_id=self.video_id,
            script=script,
            dossier={"source_urls": ["https://example.org/dossier"]},
            output_dir=self.root / "visuals",
        )
        self.assertEqual(set(outputs), {1, 2})
        for visual in outputs.values():
            with Image.open(visual.media_path) as image:
                self.assertEqual(image.format, "PNG")
                self.assertEqual(image.size, (1920, 1080))
        self.assertFalse(outputs[1].is_video)
        self.assertFalse(outputs[2].is_video)

    def test_thumbnail_candidates_are_distinct_and_minimum_resolution(self) -> None:
        concepts = [
            SimpleNamespace(
                visual_concept=f"Visual composition {index}",
                text_overlay=f"BIG IDEA {index}",
                fact_ref=f"fact_{index}",
            )
            for index in range(1, 4)
        ]
        thumbnails = generate_thumbnails(
            script=SimpleNamespace(
                selected_title="A technology story",
                thumbnail_concepts=concepts,
            ),
            output_dir=self.root / "thumbs",
        )
        self.assertEqual(len(thumbnails), 3)
        self.assertEqual(len({path.read_bytes() for path in thumbnails}), 3)
        for thumbnail in thumbnails:
            with Image.open(thumbnail) as image:
                self.assertEqual(image.format, "PNG")
                self.assertGreaterEqual(image.width, 1280)
                self.assertGreaterEqual(image.height, 720)


if __name__ == "__main__":
    unittest.main()
