"""Automated damage detection: compare a return photo with the pickup photo of the same angle.

Classical computer vision with OpenCV, so no training data, model download, or network
access is needed:

1. Normalise lighting on both photos (grayscale + CLAHE).
2. Align the pickup photo onto the return photo (ORB features + RANSAC homography),
   because staff never stand in exactly the same spot twice.
3. Compare them two ways: a structural-similarity (SSIM) map, which reacts to new
   scratches, cracks and marks, and a local-shading map, which reacts to dents (a smooth
   dip in brightness) while ignoring a change in overall lighting. Blown-out white areas,
   where the camera recorded no detail, are left out.
4. Keep only differences on the car itself (GrabCut foreground estimate), clean them
   up with morphology, and box each remaining area as possible new damage.

It detects *changes*, not damage types: dirt or a sticker also changes the car, which
is why staff confirm the result before the vehicle is sent to repair.
"""

from dataclasses import dataclass, field

import cv2
import numpy as np

WORK_WIDTH = 960            # analysis resolution; photos are scaled to this width
MAX_STORED_SIDE = 1600      # uploads are re-encoded no larger than this
MIN_MATCHES = 20            # feature matches needed before trusting an alignment
MIN_INLIERS = 15
DIFF_THRESHOLD = 0.32       # 1 - SSIM above this counts as changed
MIN_AREA_FRACTION = 0.0006  # ignore specks smaller than this share of the image
MIN_REGION_SCORE = 0.45     # weaker changes are lighting, reflections, or photo noise
MAX_AREA_FRACTION = 0.30    # a change this large means a bad photo, not damage
MAX_REGIONS = 8
SHADING_FULL_SCALE = 0.45   # local brightness change (log ratio) that counts as fully changed
SATURATED = 245             # pixels this bright have no detail left to compare


class ImageError(ValueError):
    """The uploaded file is not a usable photo."""


@dataclass
class Region:
    x: int
    y: int
    w: int
    h: int
    score: float  # mean dissimilarity inside the region, 0..1


@dataclass
class Comparison:
    status: str  # "clear", "damage", or "unaligned"
    regions: list[Region] = field(default_factory=list)
    similarity: float = 0.0  # mean SSIM over the compared car area, 0..1
    annotated: bytes = b""   # JPEG of the return photo with damage boxes drawn on it

    @property
    def message(self) -> str:
        if self.status == "unaligned":
            return "These photos could not be lined up. Retake the return photo from the same position as at pickup."
        if self.status == "clear":
            return "No new damage detected."
        count = len(self.regions)
        return f"Possible new damage: {count} area{'' if count == 1 else 's'} marked."


def decode(data: bytes) -> np.ndarray:
    if not data:
        raise ImageError("Choose a photo to upload.")
    image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if image is None or min(image.shape[:2]) < 200:
        raise ImageError("That file isn't a usable photo. Upload a JPEG or PNG at least 200 pixels wide.")
    return image


def normalise_upload(data: bytes) -> bytes:
    """Validate an uploaded photo and re-encode it as a JPEG without metadata (e.g. GPS)."""
    image = decode(data)
    height, width = image.shape[:2]
    scale = min(1.0, MAX_STORED_SIDE / max(height, width))
    if scale < 1.0:
        image = cv2.resize(image, (round(width * scale), round(height * scale)), interpolation=cv2.INTER_AREA)
    ok, encoded = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 88])
    if not ok:
        raise ImageError("That photo couldn't be processed. Try another file.")
    return encoded.tobytes()


def _to_width(image: np.ndarray, width: int = WORK_WIDTH) -> np.ndarray:
    height, current = image.shape[:2]
    return cv2.resize(image, (width, round(height * width / current)), interpolation=cv2.INTER_AREA)


def _normalised_gray(image: np.ndarray) -> np.ndarray:
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    return cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(gray)


def _smooth(gray: np.ndarray) -> np.ndarray:
    """Remove sensor noise and JPEG artefacts so only real surface changes remain."""
    return cv2.GaussianBlur(gray, (5, 5), 0)


def _align(pickup_gray: np.ndarray, return_gray: np.ndarray):
    """Homography mapping the pickup photo onto the return photo, or None if unreliable."""
    orb = cv2.ORB_create(nfeatures=4000)
    kp1, des1 = orb.detectAndCompute(pickup_gray, None)
    kp2, des2 = orb.detectAndCompute(return_gray, None)
    if des1 is None or des2 is None or len(kp1) < MIN_MATCHES or len(kp2) < MIN_MATCHES:
        return None
    pairs = cv2.BFMatcher(cv2.NORM_HAMMING).knnMatch(des1, des2, k=2)
    good = [m for m, n in (p for p in pairs if len(p) == 2) if m.distance < 0.75 * n.distance]
    if len(good) < MIN_MATCHES:
        return None
    src = np.float32([kp1[m.queryIdx].pt for m in good]).reshape(-1, 1, 2)
    dst = np.float32([kp2[m.trainIdx].pt for m in good]).reshape(-1, 1, 2)
    homography, inliers = cv2.findHomography(src, dst, cv2.RANSAC, 4.0)
    if homography is None or int(inliers.sum()) < MIN_INLIERS:
        return None
    scale = abs(np.linalg.det(homography[:2, :2]))
    if not 0.5 < scale < 2.0:  # a wild warp means the match is wrong
        return None
    return homography


def _ssim_map(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    a, b = a.astype(np.float32), b.astype(np.float32)
    c1, c2 = (0.01 * 255) ** 2, (0.03 * 255) ** 2

    def blur(x):
        return cv2.GaussianBlur(x, (11, 11), 1.5)
    mu_a, mu_b = blur(a), blur(b)
    var_a = blur(a * a) - mu_a ** 2
    var_b = blur(b * b) - mu_b ** 2
    cov = blur(a * b) - mu_a * mu_b
    ssim = ((2 * mu_a * mu_b + c1) * (2 * cov + c2)) / ((mu_a ** 2 + mu_b ** 2 + c1) * (var_a + var_b + c2))
    return np.clip(ssim, 0.0, 1.0)


def _shading_change(pickup: np.ndarray, returned: np.ndarray, homography) -> tuple[np.ndarray, np.ndarray]:
    """Local brightness change (dents, dark marks) with overall lighting differences removed.

    Returns a 0..1 change map and a mask of blown-out pixels to ignore.
    """
    height, width = returned.shape[:2]
    before = cv2.warpPerspective(cv2.cvtColor(pickup, cv2.COLOR_BGR2GRAY), homography, (width, height))
    after = cv2.cvtColor(returned, cv2.COLOR_BGR2GRAY)
    before_f = cv2.GaussianBlur(before, (9, 9), 0).astype(np.float32)
    after_f = cv2.GaussianBlur(after, (9, 9), 0).astype(np.float32)
    ratio = np.log((after_f + 40.0) / (before_f + 40.0))  # the offset damps noise in dark areas
    lighting = cv2.GaussianBlur(ratio, (0, 0), sigmaX=width * 0.05)  # smooth, car-wide lighting change
    shading = np.clip(np.abs(ratio - lighting) / SHADING_FULL_SCALE, 0.0, 1.0)
    saturated = cv2.dilate(((before >= SATURATED) | (after >= SATURATED)).astype(np.uint8),
                           np.ones((9, 9), np.uint8)) > 0
    return shading, saturated


def car_mask(image: np.ndarray) -> np.ndarray:
    """Rough foreground mask of the car (staff are guided to centre the car in the frame)."""
    height, width = image.shape[:2]
    small = _to_width(image, 400)
    sh, sw = small.shape[:2]
    rect = (round(sw * 0.04), round(sh * 0.06), round(sw * 0.92), round(sh * 0.88))
    mask = np.zeros((sh, sw), np.uint8)
    try:
        cv2.grabCut(small, mask, rect, np.zeros((1, 65), np.float64), np.zeros((1, 65), np.float64), 4,
                    cv2.GC_INIT_WITH_RECT)
        foreground = np.isin(mask, (cv2.GC_FGD, cv2.GC_PR_FGD)).astype(np.uint8) * 255
    except cv2.error:
        foreground = np.zeros((sh, sw), np.uint8)
    share = foreground.mean() / 255
    if not 0.08 < share < 0.95:  # segmentation failed: fall back to the central area
        foreground[:] = 0
        foreground[rect[1]:rect[1] + rect[3], rect[0]:rect[0] + rect[2]] = 255
    foreground = cv2.dilate(foreground, np.ones((5, 5), np.uint8))
    return cv2.resize(foreground, (width, height), interpolation=cv2.INTER_NEAREST) > 0


def _merge(boxes: list[list[int]]) -> list[list[int]]:
    """Merge boxes that overlap or nearly touch, so one scratch is one region."""
    merged = True
    while merged:
        merged = False
        for i in range(len(boxes)):
            for j in range(i + 1, len(boxes)):
                a, b = boxes[i], boxes[j]
                gap = 8
                if (a[0] - gap < b[0] + b[2] and b[0] - gap < a[0] + a[2]
                        and a[1] - gap < b[1] + b[3] and b[1] - gap < a[1] + a[3]):
                    x, y = min(a[0], b[0]), min(a[1], b[1])
                    boxes[i] = [x, y, max(a[0] + a[2], b[0] + b[2]) - x, max(a[1] + a[3], b[1] + b[3]) - y]
                    del boxes[j]
                    merged = True
                    break
            if merged:
                break
    return boxes


def compare(pickup_data: bytes, return_data: bytes) -> Comparison:
    """Compare one angle: the pickup photo against the return photo."""
    pickup = _to_width(decode(pickup_data))
    returned = _to_width(decode(return_data))
    pickup_gray, return_gray = _normalised_gray(pickup), _normalised_gray(returned)
    homography = _align(pickup_gray, return_gray)
    if homography is None:
        return Comparison("unaligned", annotated=_encode(returned))
    height, width = return_gray.shape
    warped = cv2.warpPerspective(pickup_gray, homography, (width, height), flags=cv2.INTER_LINEAR)
    valid = cv2.warpPerspective(np.full(pickup_gray.shape, 255, np.uint8), homography, (width, height)) > 0
    valid = cv2.erode(valid.astype(np.uint8), np.ones((25, 25), np.uint8)) > 0  # ignore warped edges
    region = valid & car_mask(returned)
    if region.mean() < 0.05:
        return Comparison("unaligned", annotated=_encode(returned))

    structure = 1.0 - _ssim_map(_smooth(warped), _smooth(return_gray))
    shading, saturated = _shading_change(pickup, returned, homography)
    dissimilarity = cv2.GaussianBlur(np.maximum(structure, shading), (7, 7), 0)
    region &= ~saturated
    changed = ((dissimilarity > DIFF_THRESHOLD) & region).astype(np.uint8) * 255
    changed = cv2.morphologyEx(changed, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    changed = cv2.morphologyEx(changed, cv2.MORPH_CLOSE, np.ones((11, 11), np.uint8))

    area = width * height
    contours, _ = cv2.findContours(changed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    boxes = [list(cv2.boundingRect(c)) for c in contours if cv2.contourArea(c) >= MIN_AREA_FRACTION * area]
    regions = []
    for x, y, w, h in _merge(boxes):
        if w * h > MAX_AREA_FRACTION * area:
            return Comparison("unaligned", annotated=_encode(returned))
        patch = dissimilarity[y:y + h, x:x + w][changed[y:y + h, x:x + w] > 0]
        score = float(patch.mean()) if patch.size else 0.0
        if score >= MIN_REGION_SCORE:
            regions.append(Region(x, y, w, h, round(score, 3)))
    regions.sort(key=lambda r: r.score, reverse=True)
    regions = regions[:MAX_REGIONS]
    similarity = round(float(1.0 - dissimilarity[region].mean()), 3)
    return Comparison("damage" if regions else "clear", regions, similarity, _annotate(returned, regions))


def _annotate(image: np.ndarray, regions: list[Region]) -> bytes:
    marked = image.copy()
    for number, r in enumerate(regions, start=1):
        pad = 8
        top_left = (max(r.x - pad, 0), max(r.y - pad, 0))
        bottom_right = (min(r.x + r.w + pad, marked.shape[1] - 1), min(r.y + r.h + pad, marked.shape[0] - 1))
        cv2.rectangle(marked, top_left, bottom_right, (255, 255, 255), 6)
        cv2.rectangle(marked, top_left, bottom_right, (30, 30, 220), 3)
        label_origin = (top_left[0], max(top_left[1] - 8, 22))
        cv2.putText(marked, str(number), label_origin, cv2.FONT_HERSHEY_SIMPLEX, 0.8, (255, 255, 255), 5, cv2.LINE_AA)
        cv2.putText(marked, str(number), label_origin, cv2.FONT_HERSHEY_SIMPLEX, 0.8, (30, 30, 220), 2, cv2.LINE_AA)
    return _encode(marked)


def _encode(image: np.ndarray) -> bytes:
    return cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 88])[1].tobytes()
