"""Automated damage detection (app.damage) on the demo before/after photo set."""

from pathlib import Path
import unittest

import cv2
import numpy as np

from app import damage

PHOTOS = Path(__file__).resolve().parent.parent / "demo" / "photos" / "inspection"


def photo(stage: str, angle: str) -> bytes:
    return (PHOTOS / stage / f"{angle}.jpg").read_bytes()


class DamageDetectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.results = {angle: damage.compare(photo("pickup", angle), photo("return", angle))
                       for angle in ("front", "driver_side", "passenger_side", "rear")}

    def test_painted_damage_is_detected_and_marked(self):
        self.assertEqual(self.results["front"].status, "damage")
        self.assertEqual(self.results["driver_side"].status, "damage")
        self.assertEqual(len(self.results["driver_side"].regions), 2)  # door scratch and dent

    def test_retaken_photos_without_damage_are_clear(self):
        # The passenger side and rear were re-shot from a shifted position in different light.
        self.assertEqual(self.results["passenger_side"].status, "clear")
        self.assertEqual(self.results["rear"].status, "clear")

    def test_marked_region_is_where_the_damage_was_painted(self):
        width = damage.WORK_WIDTH
        height = round(cv2.imdecode(np.frombuffer(photo("return", "driver_side"), np.uint8),
                                    cv2.IMREAD_COLOR).shape[0] * width / 1200)
        scratch = max(self.results["driver_side"].regions, key=lambda r: r.w)
        # The scratch was painted from 36% to 58% across, about 58% down (demo/make_demo_photos.py).
        self.assertLess(abs((scratch.x + scratch.w / 2) / width - 0.47), 0.05)
        self.assertLess(abs((scratch.y + scratch.h / 2) / height - 0.58), 0.06)

    def test_identical_photos_are_clear(self):
        result = damage.compare(photo("pickup", "front"), photo("pickup", "front"))
        self.assertEqual((result.status, result.regions), ("clear", []))
        self.assertGreater(result.similarity, 0.99)

    def test_photos_of_different_angles_cannot_be_compared(self):
        result = damage.compare(photo("pickup", "front"), photo("pickup", "rear"))
        self.assertEqual(result.status, "unaligned")
        self.assertIn("Retake", result.message)

    def test_brighter_retake_without_damage_is_clear(self):
        # Blown-out highlights used to be mistaken for damage on sunnier return photos.
        side = cv2.imdecode(np.frombuffer(photo("pickup", "driver_side"), np.uint8), cv2.IMREAD_COLOR)
        brighter = cv2.convertScaleAbs(side, alpha=1.25)
        result = damage.compare(photo("pickup", "driver_side"), cv2.imencode(".jpg", brighter)[1].tobytes())
        self.assertEqual(result.status, "clear")

    def test_smooth_dent_without_a_crease_is_detected(self):
        # A dent shows up only as a smooth local shadow; overall lighting changes must not hide it.
        side = cv2.imdecode(np.frombuffer(photo("pickup", "driver_side"), np.uint8), cv2.IMREAD_COLOR)
        h, w = side.shape[:2]
        cx, cy, r = int(w * 0.40), int(h * 0.60), int(w * 0.03)
        yy, xx = np.mgrid[0:h, 0:w]
        shade = np.clip(1 - (((xx - cx) / (r * 1.4)) ** 2 + ((yy - cy) / r) ** 2), 0, 1)[..., None]
        dented = np.clip(side * (1 - 0.5 * shade) * 0.9, 0, 255).astype(np.uint8)  # dent, and dimmer light
        result = damage.compare(photo("pickup", "driver_side"), cv2.imencode(".jpg", dented)[1].tobytes())
        self.assertEqual(result.status, "damage")
        scale = damage.WORK_WIDTH / w
        self.assertTrue(any(g.x <= cx * scale <= g.x + g.w and g.y <= cy * scale <= g.y + g.h
                            for g in result.regions))

    def test_annotated_output_is_a_jpeg(self):
        self.assertTrue(self.results["front"].annotated.startswith(b"\xff\xd8"))

    def test_invalid_and_tiny_uploads_are_rejected(self):
        for data in (b"", b"not an image", cv2.imencode(".png", np.zeros((50, 50, 3), np.uint8))[1].tobytes()):
            with self.assertRaises(damage.ImageError):
                damage.normalise_upload(data)

    def test_uploads_are_shrunk_and_reencoded_as_jpeg(self):
        big = cv2.imencode(".png", np.full((2400, 3200, 3), 128, np.uint8))[1].tobytes()
        stored = cv2.imdecode(np.frombuffer(damage.normalise_upload(big), np.uint8), cv2.IMREAD_COLOR)
        self.assertEqual(max(stored.shape[:2]), damage.MAX_STORED_SIDE)
        self.assertTrue(damage.normalise_upload(big).startswith(b"\xff\xd8"))


if __name__ == "__main__":
    unittest.main()
