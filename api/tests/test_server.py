"""The backend's endpoints against a stand-in OpenCloud, with the real ExifTool and Pillow."""
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.dirname(os.path.dirname(os.path.abspath(__file__)))]
import helpers as h  # noqa: E402

cloud = h.FakeOpenCloud()
_dir = tempfile.TemporaryDirectory()
os.environ.update(OC_INTERNAL_URL=cloud.url, DATA_DIR=_dir.name + "/data", TMP_DIR=_dir.name + "/tmp")
import photo_meta as pm  # noqa: E402
import server  # noqa: E402
from PIL import Image  # noqa: E402

SPACE, TOKEN = "store$space", "Bearer test"
MUNICH = (48.137154, 11.576124)


def setUpModule():
    os.makedirs(server.TMP_ROOT)
    os.makedirs(server.PREVIEW_DIR)
    server.log = lambda *parts: None
    server.cache_init()


def tearDownModule():
    server._db.close()
    cloud.shutdown()
    cloud.server_close()


class Case(unittest.TestCase):
    def setUp(self):
        self.tool = []  # ExifTool commands: "read" or "write"
        for name in ("read", "write"):
            self._watch(name)

    def _watch(self, name):
        real = getattr(pm, name)

        def call(*args, **kwargs):
            self.tool.append(name)
            return real(*args, **kwargs)
        setattr(pm, name, call)
        self.addCleanup(setattr, pm, name, real)

    def scan(self, *names):
        files = [{"fileId": "store$space!" + n, "path": "/" + n, "etag": "", "size": len(cloud.files.get("/" + n, b"x"))}
                 for n in names]
        res = server.ep_metadata("user-%d" % id(self), TOKEN, {"spaceId": SPACE, "files": files})["results"]
        return [res["store$space!" + n] for n in names]

    def write(self, name, place=MUNICH, **more):
        body = {"spaceId": SPACE, "fileId": "store$space!" + name, "path": "/" + name, "etag": cloud.etag("/" + name),
                "size": len(cloud.files["/" + name]), "latitude": place[0], "longitude": place[1], **more}
        return server.ep_location("user", TOKEN, body)

    def preview(self, name):
        return server.ep_preview("user", TOKEN, {"spaceId": SPACE, "path": "/" + name}).data

    def tags(self, name, *tags):
        """What ExifTool finds in the file OpenCloud holds now."""
        with tempfile.NamedTemporaryFile(suffix="-" + name) as f:
            f.write(cloud.files["/" + name])
            f.flush()
            out = subprocess.run(["exiftool", "-j", "-n", "-G0", *("-" + t for t in tags), f.name],
                                 capture_output=True, check=True)
        return json.loads(out.stdout)[0]


class Scan(Case):
    def test_a_photo_is_read_from_its_head_alone(self):
        cloud.reset(a__jpg=h.jpeg("2024:07:20 11:09:31", image=h.noise(700, 700), quality=95))
        self.assertEqual(self.scan("a.jpg")[0]["taken"], "2024-07-20T11:09:31")
        self.assertEqual(cloud.gets("/a.jpg"), ["bytes=0-131071"])

    def test_a_video_is_read_from_its_end_too(self):
        cloud.reset(v__mp4=h.mp4(3_800_000_000))
        self.assertEqual(self.scan("v.mp4")[0]["taken"], "2024-05-31T11:33:20")
        self.assertEqual(len(cloud.gets("/v.mp4")), 2)

    def test_a_small_file_is_read_whole(self):
        cloud.reset(a__jpg=h.jpeg("2024:07:20 11:09:31"))
        self.assertEqual(self.scan("a.jpg")[0]["taken"], "2024-07-20T11:09:31")

    def test_photos_without_metadata_do_not_go_to_exiftool(self):
        cloud.reset(a__jpg=h.jpeg(), b__png=h.png(), c__jpg=h.jpeg(image=h.noise(700, 700), quality=95))
        self.assertEqual([(r["taken"], r["location"]) for r in self.scan("a.jpg", "b.png", "c.jpg")], [(None, None)] * 3)
        self.assertEqual(self.tool, [])

    def test_other_types_go_to_exiftool(self):
        cloud.reset(t__tif=h.tiff("2019:12:31 23:59:58"))
        self.assertEqual(self.scan("t.tif")[0]["taken"], "2019-12-31T23:59:58")
        self.assertEqual(self.tool, ["read"])

    def test_a_file_exiftool_gives_up_on_does_not_cost_the_others(self):
        cloud.reset(good__tif=h.tiff("2019:12:31 23:59:58"), bad__nef=b"slow")
        real = pm.read

        def read(paths, *args, **kwargs):  # ExifTool takes too long as soon as bad.nef is among the files
            if any(p.endswith(".nef") for p in paths):
                raise pm.ExifToolError("exiftool timed out")
            return real(paths, *args, **kwargs)
        pm.read = read
        self.addCleanup(setattr, pm, "read", real)
        good, bad = self.scan("good.tif", "bad.nef")
        self.assertEqual(good["taken"], "2019-12-31T23:59:58")
        self.assertIn("error", bad)

    def test_a_missing_file_does_not_cost_the_others(self):
        cloud.reset(a__jpg=h.jpeg("2024:07:20 11:09:31"))
        found, gone = self.scan("a.jpg", "gone.jpg")
        self.assertEqual((found["taken"], gone["code"]), ("2024-07-20T11:09:31", "not-found"))


class Write(Case):
    def test_a_location_goes_into_the_photo_and_nothing_else_changes(self):
        cloud.reset(a__jpg=h.jpeg("2024:07:20 11:09:31", image=h.noise(200, 150)))
        before = Image.open(io.BytesIO(cloud.files["/a.jpg"])).tobytes()
        self.assertEqual(self.write("a.jpg")["status"], "written")
        tags = self.tags("a.jpg", "GPSLatitude", "GPSLongitude", "DateTimeOriginal")
        self.assertAlmostEqual(tags["Composite:GPSLatitude"], MUNICH[0], 6)
        self.assertAlmostEqual(tags["Composite:GPSLongitude"], MUNICH[1], 6)
        self.assertEqual(tags["EXIF:DateTimeOriginal"], "2024:07:20 11:09:31")
        self.assertEqual(Image.open(io.BytesIO(cloud.files["/a.jpg"])).tobytes(), before)

    def test_a_jpeg_needs_exiftool_only_for_the_write_itself(self):
        cloud.reset(a__jpg=h.jpeg("2024:07:20 11:09:31"))
        self.write("a.jpg")
        self.assertEqual(self.tool, ["write"])

    def _after_write(self, change):
        real = pm.write

        def write(path, *args, **kwargs):
            real(path, *args, **kwargs)
            with open(path, "rb") as f:
                data = bytearray(f.read())
            with open(path, "wb") as f:
                f.write(change(data))
        pm.write = write
        self.addCleanup(setattr, pm, "write", real)

    def test_a_photo_the_write_damaged_is_not_saved(self):
        original = h.jpeg("2024:07:20 11:09:31", image=h.noise(200, 150))
        cloud.reset(a__jpg=original)

        def flip_a_bit(data):
            data[len(data) // 2] ^= 1
            return data
        self._after_write(flip_a_bit)
        with self.assertRaises(server.ApiError) as e:
            self.write("a.jpg")
        self.assertEqual((e.exception.code, cloud.files["/a.jpg"]), ("verify", original))

    def test_bytes_added_after_the_picture_are_no_damage(self):
        cloud.reset(a__jpg=h.jpeg("2024:07:20 11:09:31"))
        self._after_write(lambda data: data + b"trailer")
        self.assertEqual(self.write("a.jpg")["status"], "written")

    def test_an_xmp_location_is_replaced_too(self):
        for old in ("48,30.0N", "somewhere"):  # valid, and not a coordinate
            with self.subTest(old):
                xmp = ('<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
                       '<rdf:Description rdf:about="" xmlns:exif="%s" exif:GPSLatitude="%s" exif:GPSLongitude="2,15.0E"/>'
                       "</rdf:RDF></x:xmpmeta>" % (h.EXIF_NS, old))
                cloud.reset(a__jpg=h.jpeg("2024:07:20 11:09:31", xmp=xmp))
                self.write("a.jpg", overwrite=True)
                self.assertAlmostEqual(self.tags("a.jpg", "XMP:GPSLatitude")["XMP:GPSLatitude"], MUNICH[0], 5)

    def test_a_photo_with_a_location_is_kept_unless_told(self):
        cloud.reset(a__jpg=h.jpeg("2024:07:20 11:09:31", (((48, 30, 0), "N"), ((2, 15, 0), "E"))))
        self.assertEqual(self.write("a.jpg")["status"], "skipped")
        self.assertEqual(self.write("a.jpg", overwrite=True)["status"], "written")

    def test_removing_a_location(self):
        cloud.reset(a__jpg=h.jpeg("2024:07:20 11:09:31", (((48, 30, 0), "N"), ((2, 15, 0), "E"))))
        self.assertEqual(self.write("a.jpg", clear=True)["status"], "cleared")
        self.assertNotIn("Composite:GPSLatitude", self.tags("a.jpg", "GPSLatitude"))


class Preview(Case):
    def assert_no_preview(self, name):
        with self.assertRaises(server.ApiError) as e:
            self.preview(name)
        self.assertEqual(e.exception.code, "no-preview")

    def test_a_photo_is_scaled_and_upright(self):
        exif = Image.Exif()
        exif[0x0112] = 6
        out = io.BytesIO()
        h.noise(1200, 800).save(out, "JPEG", exif=exif)
        cloud.reset(a__jpg=out.getvalue())
        self.assertEqual(Image.open(io.BytesIO(self.preview("a.jpg"))).size, (267, 400))

    def test_a_file_that_only_calls_itself_a_photo_gets_none(self):
        for kind in ("GIF", "TGA", "ICNS", "JPEG2000"):
            with self.subTest(kind):
                out = io.BytesIO()
                h.noise(64, 64).save(out, kind)
                cloud.reset(a__jpg=out.getvalue())
                self.assert_no_preview("a.jpg")

    def test_a_huge_progressive_jpeg_gets_none(self):
        out = io.BytesIO()
        Image.new("L", (9000, 9000), 90).save(out, "JPEG", quality=5, progressive=True)
        cloud.reset(a__jpg=out.getvalue())
        self.assert_no_preview("a.jpg")

    def test_a_large_ordinary_jpeg_gets_one(self):
        out = io.BytesIO()
        Image.new("L", (9000, 9000), 90).save(out, "JPEG", quality=5)
        cloud.reset(a__jpg=out.getvalue())
        self.assertEqual(Image.open(io.BytesIO(self.preview("a.jpg"))).size, (400, 400))

    def test_the_preview_in_a_raw_file_is_found_without_exiftool(self):
        real = pm.preview_regions
        pm.preview_regions = lambda *args, **kwargs: self.tool.append("preview") or real(*args, **kwargs)
        self.addCleanup(setattr, pm, "preview_regions", real)
        cloud.reset(r__arw=h.raw(h.jpeg(image=h.noise(640, 424)), orientation=8))
        self.assertEqual(Image.open(io.BytesIO(self.preview("r.arw"))).size, (265, 400))
        self.assertEqual(self.tool, [])


if __name__ == "__main__":
    unittest.main()
