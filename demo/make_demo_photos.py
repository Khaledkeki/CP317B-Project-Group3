"""Build the demo photo sets from the openly licensed originals in demo/photos/sources.

Run from the repository root:  python -m demo.make_demo_photos

Creates:
  demo/photos/vehicles/*.jpg              catalog picture for each demo car
  demo/photos/inspection/pickup/*.jpg     "before" photos of one car, four angles
  demo/photos/inspection/return/*.jpg     "after" photos: retaken from a slightly
                                          different position and light, with new
                                          damage painted on the front and driver side

The damage is drawn digitally so the feature can be tested without a real damaged car.
Credits for every original are in demo/photos/CREDITS.md.
"""

import json
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent / "photos"
SOURCES = ROOT / "sources"
RNG = np.random.default_rng(317)

VEHICLES = ["toyota-corolla", "honda-civic", "toyota-rav4-hybrid", "tesla-model-3", "chrysler-pacifica",
            "mazda-3-hatch", "ford-f-150", "bmw-5-series"]
# angle -> (source file, mirror?)
ANGLES = {"front": ("corolla-front.jpg", False), "driver_side": ("toyota-corolla.jpg", False),
          "passenger_side": ("toyota-corolla.jpg", True), "rear": ("corolla-rear.jpg", False)}


def load(name: str, mirror: bool = False) -> np.ndarray:
    image = cv2.imread(str(SOURCES / name))
    return cv2.flip(image, 1) if mirror else image


def save(path: Path, image: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(path), image, [cv2.IMWRITE_JPEG_QUALITY, 90])


def retake(image: np.ndarray, brightness: float, shift: float) -> np.ndarray:
    """Simulate a second photo: slightly different position, zoom, and lighting."""
    h, w = image.shape[:2]
    corners = np.float32([[0, 0], [w, 0], [w, h], [0, h]])
    jitter = RNG.uniform(-shift, shift, size=(4, 2)) * [w, h]
    warp = cv2.getPerspectiveTransform(corners, np.float32(corners + jitter))
    moved = cv2.warpPerspective(image, warp, (w, h), borderMode=cv2.BORDER_REFLECT)
    lit = cv2.convertScaleAbs(moved, alpha=brightness, beta=8 * (brightness - 1) * 10)
    noise = RNG.normal(0, 2.5, lit.shape)
    return np.clip(lit.astype(np.float32) + noise, 0, 255).astype(np.uint8)


def scratch(image: np.ndarray, start: tuple[float, float], end: tuple[float, float]) -> None:
    """A long, slightly wandering paint scratch between two relative points."""
    h, w = image.shape[:2]
    xs = np.linspace(start[0] * w, end[0] * w, 40)
    ys = np.linspace(start[1] * h, end[1] * h, 40) + RNG.normal(0, h * 0.002, 40)
    points = np.int32(np.column_stack([xs, ys]))
    cv2.polylines(image, [points], False, (70, 70, 75), max(4, w // 260), cv2.LINE_AA)
    cv2.polylines(image, [points + [0, -2]], False, (235, 235, 240), max(2, w // 520), cv2.LINE_AA)


def dent(image: np.ndarray, centre: tuple[float, float], radius: float) -> None:
    """A dent: a darkened, shaded hollow with a bright crease along one edge."""
    h, w = image.shape[:2]
    cx, cy, r = int(centre[0] * w), int(centre[1] * h), int(radius * w)
    yy, xx = np.mgrid[0:h, 0:w]
    dist = ((xx - cx) / (r * 1.4)) ** 2 + ((yy - cy) / r) ** 2
    shade = np.clip(1 - dist, 0, 1)[..., None]
    image[:] = np.clip(image * (1 - 0.55 * shade), 0, 255).astype(np.uint8)
    cv2.ellipse(image, (cx - r // 5, cy - r // 4), (int(r * 1.1), int(r * 0.7)), 0, 200, 340, (230, 230, 235), 3,
                cv2.LINE_AA)


def main() -> None:
    for name in VEHICLES:
        image = load(name + ".jpg")
        save(ROOT / "vehicles" / (name + ".jpg"), image)
    for angle, (source, mirror) in ANGLES.items():
        pickup = load(source, mirror)
        save(ROOT / "inspection" / "pickup" / f"{angle}.jpg", pickup)
        returned = retake(pickup, brightness=0.9 if angle in ("front", "rear") else 1.08, shift=0.012)
        if angle == "front":
            scratch(returned, (0.20, 0.70), (0.38, 0.74))      # scraped front bumper
        if angle == "driver_side":
            scratch(returned, (0.36, 0.56), (0.58, 0.60))      # key scratch along the doors
            dent(returned, (0.21, 0.52), 0.028)                 # dent on the rear door
        save(ROOT / "inspection" / "return" / f"{angle}.jpg", returned)
    write_credits()
    print("Demo photos written to", ROOT)


def write_credits() -> None:
    credits = json.loads((SOURCES / "credits.json").read_text(encoding="utf-8"))
    lines = ["# Photo credits", "",
             "All original photos are from Wikimedia Commons and are used under the licenses below.",
             "The inspection \"return\" photos are modified versions: re-cropped, re-lit, and with",
             "damage painted on digitally for testing. The passenger-side photos are a mirrored copy",
             "of the driver-side photo. Modified photos are shared under the same license as the original.", "",
             "| File | Original | Author | License |", "| --- | --- | --- | --- |"]
    for name, credit in credits.items():
        lines.append(f"| `sources/{name}` | [{credit['title']}]({credit['page']}) | {credit['artist']} | "
                     f"{credit['license']} |")
    (ROOT / "CREDITS.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
