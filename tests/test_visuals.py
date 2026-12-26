import io
import json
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
    _chart_value_label,
    _commons_candidates,
    _evidence_card_copy,
    _pexels_candidates,
    _render_chart,
    _safe_media_url,
    _visual_search_query,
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


def _commons_payload(license_name: str = "CC BY-SA 4.0") -> dict:
    return {
        "query": {
            "pages": {
                "101": {
                    "title": "File:Technology.jpg",
                    "canonicalurl": (
                        "https://commons.wikimedia.org/wiki/File:Technology.jpg"
                    ),
                    "imageinfo": [
                        {
                            "url": "https://upload.wikimedia.org/technology.jpg",
                            "thumburl": (
                                "https://upload.wikimedia.org/thumb/technology.jpg"
                            ),
                            "width": 2400,
                            "height": 1600,
                            "extmetadata": {
                                "LicenseShortName": {"value": license_name},
                                "LicenseUrl": {
                                    "value": "https://creativecommons.org/licenses/by-sa/4.0/"
                                },
                                "Artist": {"value": "<a href='/wiki/User:Example'>Example Artist</a>"},
                            },
                        }
                    ],
                }
            }
        }
    }


def _commons_image_bytes() -> bytes:
    stream = io.BytesIO()
    Image.new("RGB", (1600, 900), (40, 100, 160)).save(stream, format="JPEG")
    return stream.getvalue()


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

    def test_commons_accepts_only_permitted_licenses_and_landscape_resolution(self) -> None:
        for license_name in ("CC0 1.0", "Public domain", "CC BY 4.0", "CC BY-SA 4.0"):
            self.assertEqual(len(_commons_candidates(_commons_payload(license_name))), 1)

        array_pages = _commons_payload()
        array_pages["query"]["pages"] = list(array_pages["query"]["pages"].values())
        self.assertEqual(len(_commons_candidates(array_pages)), 1)
        rejected = _commons_payload("CC BY-NC 4.0")
        self.assertEqual(_commons_candidates(rejected), [])
        low_resolution = _commons_payload()
        low_resolution["query"]["pages"]["101"]["imageinfo"][0]["width"] = 1279
        self.assertEqual(_commons_candidates(low_resolution), [])
        portrait = _commons_payload()
        portrait_info = portrait["query"]["pages"]["101"]["imageinfo"][0]
        portrait_info["width"], portrait_info["height"] = 1400, 1600
        self.assertEqual(_commons_candidates(portrait), [])

    def test_missing_stock_keys_downloads_commons_image_and_records_attribution(self) -> None:
        with (
            patch.dict("os.environ", {}, clear=True),
            patch(
                "yt_tier1_engine.visuals.urlopen",
                side_effect=[
                    VideoResponse(json.dumps(_commons_payload()).encode("utf-8")),
                    VideoResponse(_commons_image_bytes()),
                ],
            ) as urlopen_mock,
        ):
            outputs = render_scene_visuals(
                database_path=self.database_path,
                video_id=self.video_id,
                script={
                    "selected_title": "A technology story",
                    "scenes": [
                        {
                            "scene_id": 4,
                            "visual_type": "stock_video",
                            "visual_brief": "An early chip manufacturing line",
                            "narration": "The industry was changing.",
                            "chart_spec": None,
                        }
                    ],
                },
                dossier={"source_urls": []},
                output_dir=self.root / "visuals",
            )

        visual = outputs[4]
        self.assertFalse(visual.is_video)
        with Image.open(visual.media_path) as image:
            self.assertEqual(image.size, (1920, 1080))
        api_request = urlopen_mock.call_args_list[0].args[0]
        self.assertIn("commons.wikimedia.org/w/api.php", api_request.full_url)
        self.assertIn("YT-Tier1-Engine", api_request.get_header("User-agent"))
        image_request = urlopen_mock.call_args_list[1].args[0]
        self.assertEqual(
            image_request.get_header("User-agent"),
            api_request.get_header("User-agent"),
        )
        licenses = get_asset_licenses(self.database_path, self.video_id)
        self.assertEqual(len(licenses), 1)
        self.assertEqual(licenses[0].provider, "wikimedia_commons")
        self.assertEqual(licenses[0].license_name, "CC BY-SA 4.0")
        self.assertIn("Example Artist", licenses[0].attribution)
        self.assertTrue(licenses[0].commercial_ok)

    def test_failed_stock_api_falls_back_to_commons_image(self) -> None:
        with (
            patch.dict("os.environ", {}, clear=True),
            patch(
                "yt_tier1_engine.visuals._http_json",
                side_effect=[
                    RuntimeError("API rate limited"),
                    _commons_payload("CC BY 4.0"),
                ],
            ),
            patch(
                "yt_tier1_engine.visuals.urlopen",
                return_value=VideoResponse(_commons_image_bytes()),
            ),
        ):
            path = fetch_stock_clip(
                database_path=self.database_path,
                video_id=self.video_id,
                scene_id=6,
                query="semiconductor plant",
                output_dir=self.root / "visuals",
                pexels_api_key="test-key",
            )
        self.assertIsNotNone(path)
        self.assertEqual(path.suffix, ".png")
        licenses = get_asset_licenses(self.database_path, self.video_id)
        self.assertEqual(licenses[0].provider, "wikimedia_commons")

    def test_failed_stock_api_and_no_commons_match_uses_generated_card(self) -> None:
        with (
            patch.dict("os.environ", {}, clear=True),
            patch(
                "yt_tier1_engine.visuals._http_json",
                side_effect=[RuntimeError("rate limited"), {"query": {"pages": {}}}],
            ) as api_mock,
        ):
            outputs = render_scene_visuals(
                database_path=self.database_path,
                video_id=self.video_id,
                script={
                    "selected_title": "A technology story",
                    "scenes": [
                        {
                            "scene_id": 5,
                            "visual_type": "stock_video",
                            "visual_brief": "A chip factory",
                            "narration": "A new era began.",
                            "chart_spec": None,
                        }
                    ],
                },
                dossier={"source_urls": []},
                output_dir=self.root / "visuals",
                pexels_api_key="test-key",
            )
        api_mock.assert_called()
        self.assertEqual(api_mock.call_count, 2)
        self.assertFalse(outputs[5].is_video)
        self.assertTrue(outputs[5].media_path.is_file())
        self.assertIn("fallback", outputs[5].media_path.name)
        with Image.open(outputs[5].media_path) as image:
            self.assertEqual(image.size, (1920, 1080))

    def test_stock_queries_and_fallback_cards_use_concise_scene_copy(self) -> None:
        scene = {
            "visual_search_terms": "computer chip server room",
            "visual_brief": "Cinematic B-roll of an advanced computer chip factory.",
            "on_screen_text": "The chip race accelerates",
            "key_takeaway": "Capacity decisions shaped the next generation of products.",
            "narration": "This long narration should never be printed on the card.",
        }
        self.assertEqual(
            _visual_search_query(scene, "A long technology company title"),
            "computer chip server room",
        )
        headline, takeaway = _evidence_card_copy(scene, "A long technology company title")
        self.assertEqual(headline, "The chip race accelerates")
        self.assertEqual(
            takeaway,
            "Capacity decisions shaped the next generation of products.",
        )
        card_copy = f"{headline} {takeaway}"
        self.assertNotIn(scene["visual_brief"], card_copy)
        self.assertNotIn(scene["narration"], card_copy)

    def test_chart_points_get_bold_value_labels_with_units(self) -> None:
        scene = SimpleNamespace(
            scene_id=1,
            chart_spec={
                "title": "Market share",
                "chart_type": "bar",
                "unit": "percent",
                "points": [
                    {"label": "2023", "value": 90.8},
                    {"label": "2024", "value": 83.0},
                ],
            },
        )
        with patch(
            "matplotlib.axes.Axes.annotate", autospec=True
        ) as annotate:
            _render_chart(
                scene,
                "Technology company",
                {"source_urls": []},
                self.root / "chart.png",
            )
        self.assertEqual(
            [call.args[1] for call in annotate.call_args_list],
            ["90.8%", "83.0%"],
        )
        self.assertTrue(
            all(call.kwargs["fontweight"] == "bold" for call in annotate.call_args_list)
        )
        self.assertEqual(_chart_value_label(15000, "USD"), "$15,000.0")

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
        for concept in concepts:
            concept.visual_concept = "Internal directions should never appear on screen"
        alternate = generate_thumbnails(
            script=SimpleNamespace(thumbnail_concepts=concepts),
            output_dir=self.root / "alternate",
        )
        self.assertEqual([p.read_bytes() for p in thumbnails], [p.read_bytes() for p in alternate])
        for thumbnail in thumbnails:
            with Image.open(thumbnail) as image:
                self.assertEqual(image.format, "PNG")
                self.assertGreaterEqual(image.width, 1280)
                self.assertGreaterEqual(image.height, 720)


if __name__ == "__main__":
    unittest.main()
