from sentry.association import Box
from sentry.still import capture_url, still_job


def test_capture_url_comes_from_the_camera_stream_url():
    assert capture_url("http://10.43.110.27/stream") == "http://10.43.110.27:81/capture"
    assert capture_url("http://sentry-cam.local:80/stream") == "http://sentry-cam.local:81/capture"


def test_no_capture_url_for_webcams_and_files():
    assert capture_url("0") is None
    assert capture_url("video.mp4") is None


class FakeImage:
    """Stands in for a numpy image: has a shape and records the crop."""

    def __init__(self, width, height):
        self.shape = (height, width, 3)
        self.cropped = None

    def __getitem__(self, index):
        self.cropped = index
        return self


def test_the_job_returns_the_card_area_of_the_still():
    still = FakeImage(1600, 1200)
    fetched = []
    job = still_job(
        "http://cam:81/capture", Box(160, 120, 320, 220), (640, 480),
        fetch=lambda url: fetched.append(url) or still, brightness=lambda img: 100.0,
    )
    image, to_frame = job()
    assert fetched == ["http://cam:81/capture"]
    rows, cols = image.cropped
    # Card scaled 2.5x, with a 25 % margin on each side.
    assert (cols.start, rows.start, cols.stop, rows.stop) == (300, 237, 900, 613)
    assert to_frame(Box(0, 0, 0, 0)) == Box(120, 94.8, 120, 94.8)


def test_dark_stills_are_retaken_and_the_brightest_kept():
    levels = iter([30.0, 45.0, 40.0])
    stills = []

    def fetch(url):
        stills.append(FakeImage(1600, 1200))
        return stills[-1]

    job = still_job("u", Box(160, 120, 320, 220), (640, 480), fetch=fetch,
                    brightness=lambda img: next(levels), tries=3)
    image, _ = job()
    assert len(stills) == 3
    assert image is stills[1]  # brightness 45


def test_a_bright_still_is_used_at_once():
    stills = []

    def fetch(url):
        stills.append(FakeImage(1600, 1200))
        return stills[-1]

    job = still_job("u", Box(160, 120, 320, 220), (640, 480), fetch=fetch, brightness=lambda img: 90.0)
    job()
    assert len(stills) == 1
