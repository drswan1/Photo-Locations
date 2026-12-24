"""The backend's own metadata reader: right answers, and no file that keeps it busy."""
import multiprocessing
import os
import sys
import unittest

sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.dirname(os.path.dirname(os.path.abspath(__file__)))]
import fast_meta  # noqa: E402
import helpers as h  # noqa: E402


def _read(data, ext):
    try:
        fast_meta.read(data, b"", len(data), ext)
    except Exception:  # noqa: BLE001 - giving a file up is fine, being busy with it is not
        pass


class CraftedFiles(unittest.TestCase):
    def assert_quick(self, data, ext, seconds=2):
        p = multiprocessing.get_context("fork").Process(target=_read, args=(data, ext))
        p.start()
        p.join(seconds)
        busy = p.is_alive()
        p.kill()
        p.join()
        self.assertFalse(busy, "still busy with a file of %d KB after %s s" % (len(data) // 1024, seconds))

    def test_png_whose_text_inflates_to_1_mb(self):
        self.assert_quick(h.png(h.many_prefixes(1 << 20)), "png")

    def test_png_whose_text_inflates_to_15_mb(self):
        self.assert_quick(h.png(h.many_prefixes(15 << 20)), "png")

    def test_jpeg_that_repeats_the_xmp_tag(self):
        self.assert_quick(h.jpeg_with_repeated_xmp_tag(1000, h.many_prefixes(50000)), "jpg")


class Reading(unittest.TestCase):
    def test_date_and_location_of_a_jpeg(self):
        data = h.jpeg("2024:07:20 11:09:31", (((48, 30, 0), "N"), ((2, 15, 0), "W")))
        rec = fast_meta.read(data, b"", len(data), "jpg")
        self.assertEqual(rec["EXIF:DateTimeOriginal"], "2024:07:20 11:09:31")
        self.assertAlmostEqual(rec["Composite:GPSLatitude"], 48.5)
        self.assertAlmostEqual(rec["Composite:GPSLongitude"], -2.25)

    def test_xmp_date_after_many_other_namespaces(self):
        xmp = " ".join('xmlns:n%d="http://example.org/%d/"' % (i, i) for i in range(40))
        data = h.jpeg(xmp='<x %s xmlns:exif="%s" exif:DateTimeOriginal="2021-02-03T04:05:06"/>' % (xmp, h.EXIF_NS))
        self.assertEqual(fast_meta.read(data, b"", len(data), "jpg")["XMP:DateTimeOriginal"], "2021-02-03T04:05:06")


class HeadFirst(unittest.TestCase):
    """read_more() tells whether the end of the file could change the answer."""

    HEAD = 128 * 1024

    def test_jpeg_needs_only_its_head(self):
        data = h.jpeg("2024:07:20 11:09:31", image=h.noise(700, 700), quality=95)
        rec, more, _ = fast_meta.read_more(data[:self.HEAD], b"", len(data), "jpg")
        self.assertEqual((rec["EXIF:DateTimeOriginal"], more), ("2024:07:20 11:09:31", False))

    def test_video_asks_for_its_end(self):
        data = h.mp4(3_800_000_000)
        self.assertTrue(fast_meta.read_more(data[:self.HEAD], b"", len(data), "mp4")[1])
        rec, more, _ = fast_meta.read_more(data[:self.HEAD], data[-self.HEAD:], len(data), "mp4")
        self.assertEqual((rec["QuickTime:CreateDate"], more), ("2024:05:31 11:33:20", False))

    def test_jpeg_without_metadata_has_nothing_more_to_find(self):
        data = h.jpeg(image=h.noise(700, 700), quality=95)
        self.assertEqual(fast_meta.read_more(data[:self.HEAD], b"", len(data), "jpg")[1:], (False, True))

    def test_jpeg_cut_off_before_its_picture_is_not_done(self):
        data = h.jpeg("2024:07:20 11:09:31")
        self.assertFalse(fast_meta.read_more(data[:40], b"", 40, "jpg")[2])


class RawPreviews(unittest.TestCase):
    def test_finds_the_embedded_jpeg_and_the_orientation(self):
        preview = h.jpeg(image=h.noise(640, 424))
        data = h.raw(preview, orientation=8)
        self.assertEqual(fast_meta.raw_previews(data[:256 * 1024], len(data)), ([(50, len(preview))], 8))

    def test_ignores_a_preview_beyond_the_end_of_the_file(self):
        data = h.raw(h.jpeg(image=h.noise(640, 424)), sensor=0)[:-1]
        self.assertEqual(fast_meta.raw_previews(data, len(data))[0], [])


if __name__ == "__main__":
    unittest.main()
