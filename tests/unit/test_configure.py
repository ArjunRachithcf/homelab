"""lib/configure.py: what it writes, from the example instance (tests/fixtures/full.env) and from .env.example."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "lib"))
import configure  # noqa: E402
import render  # noqa: E402


class Configure(unittest.TestCase):
    def test_instance(self):
        out = configure.outputs(render.read_env(ROOT / "tests/fixtures/full.env"))
        rel = {str(p.relative_to(ROOT)) for p in out}
        for must in ["authentik/templates/example/base.html", "authentik/mail-logo.png", "site/mark.png",
                     "site/manifest.webmanifest", "family-app/src-tauri/tauri.conf.json", "family-app/ui/index.html",
                     "family-app/src-tauri/icons/tray.png"]:
            self.assertIn(must, rel)
        for path, data in out.items():
            if path.suffix in (".html", ".txt", ".json", ".webmanifest"):
                self.assertNotIn(b"__", data.replace(b"__init__", b""), path)

    def test_fresh_install_defaults(self):
        env = render.read_env(ROOT / ".env.example")
        out = configure.outputs(env)  # BRAND=Home, branding/default
        self.assertIn(ROOT / "authentik/templates/home/base.html", out)
        self.assertEqual(out[ROOT / "site/mark.png"], (ROOT / "branding/default/site/mark.png").read_bytes())

    def test_bad_slug(self):
        env = render.read_env(ROOT / "tests/fixtures/full.env") | {"BRAND_SLUG": "Not OK"}
        with self.assertRaises(SystemExit):
            configure.outputs(env)

    def test_branding_sets_complete(self):
        names = lambda d: sorted(p.relative_to(d).as_posix() for p in d.rglob("*") if p.is_file())  # noqa: E731
        for d in (ROOT / "branding").iterdir():
            if d.is_dir():
                self.assertEqual(names(d), names(ROOT / "branding/default"), d.name)


class Recyclarr(unittest.TestCase):
    def config(self, **extra):
        env = render.read_env(ROOT / "tests/fixtures/full.env") | extra
        return configure.outputs(env)[ROOT / "recyclarr/configs/recyclarr.yml"].decode()

    def test_the_guides_own_without_choices(self):
        text = self.config(DOWNLOADS_ORIGINAL_LANGUAGE="false")
        self.assertIn("# sizes: TRaSH Guides' (MOVIE_SIZE_MB_PER_MIN empty)", text)
        self.assertIn("# sizes: TRaSH Guides' (EPISODE_SIZE_MB_PER_MIN empty)", text)
        self.assertNotIn("qualities:", text)
        self.assertNotIn("custom_formats:", text)
        self.assertNotIn("__", text)

    def test_original_language_by_default(self):
        # on unless set to false (an .env from before the option keeps it on): Not Original at the guide's -10000
        for extra in ({}, {"DOWNLOADS_ORIGINAL_LANGUAGE": "true"}):
            env = render.read_env(ROOT / "tests/fixtures/full.env") | extra
            env.pop("DOWNLOADS_ORIGINAL_LANGUAGE", None) if not extra else None
            text = configure.outputs(env)[ROOT / "recyclarr/configs/recyclarr.yml"].decode()
            radarr, sonarr = text.split("\nsonarr:\n")
            for section, kind, profile in ((radarr, "MOVIE", "d1d67249d3890e49bc12e275d989a7e9"),
                                           (sonarr, "EPISODE", "72dae194fc92bf828f32cde7744e51a1")):
                self.assertEqual(section.count("    custom_formats:"), 1)
                self.assertIn(f"      - trash_ids: [{configure.ORIGINAL_CF[kind]}, {configure.ONLY_ORIGINAL_CF[kind]}, "
                              f"{configure.MULTI_CF[kind]}]   # Language: Not Original", section)
                block = section[section.index(configure.ORIGINAL_CF[kind]):]
                self.assertIn(f"          - trash_id: {profile}   #", block)
                self.assertNotIn("score:", block.split("\n      - ")[0])   # the guide's own score
                self.assertLess(section.index("    quality_profiles:"), section.index("    custom_formats:"))

    def test_sizes_and_x265_in_each_section(self):
        text = self.config(MOVIE_SIZE_MB_PER_MIN="10/40/70", EPISODE_SIZE_MB_PER_MIN="7/20/35", DOWNLOADS_PREFER_X265="true")
        radarr, sonarr = text.split("\nsonarr:\n")
        for section, line, cf, profile in (
                (radarr, "{name: Bluray-1080p, min: 10, preferred: 40, max: 70}",
                 "dc98083864ea246d05a42df0d05f81cc", "d1d67249d3890e49bc12e275d989a7e9"),
                (sonarr, "{name: WEBDL-720p, min: 7, preferred: 20, max: 35}",
                 "47435ece6b99a0b477caf360e79ba0bb", "72dae194fc92bf828f32cde7744e51a1")):
            self.assertEqual(section.count("        - {name: "), len(configure.SIZED))
            self.assertIn(line, section)
            # the sizes under quality_definition, the scores under the instance, after its profile
            self.assertLess(section.index("quality_definition:"), section.index("      qualities:"))
            self.assertLess(section.index("      qualities:"), section.index("    media_management:"))
            self.assertIn(f"      - trash_ids: [{cf}]   # x265 (HD)", section)
            self.assertEqual(section.count("    custom_formats:"), 1)   # one key with both formats
            self.assertIn(f"          - trash_id: {profile}\n            score: {configure.X265_SCORE}", section)
            self.assertLess(section.index("    quality_profiles:"), section.index("    custom_formats:"))

    def test_our_formats_exist_for_their_ids(self):
        # each id configure syncs from recyclarr/custom-formats is one file there, for that service, and settings.yml
        # gives Recyclarr that folder
        import json
        for kind, service in (("MOVIE", "radarr"), ("EPISODE", "sonarr")):
            found = [json.loads(f.read_text()) for f in (ROOT / "recyclarr/custom-formats" / service).glob("*.json")]
            ours = [c for c in found if c["trash_id"] == configure.ONLY_ORIGINAL_CF[kind]]
            self.assertEqual(len(ours), 1, service)
            self.assertEqual(ours[0]["trash_scores"]["default"], -10000)
            spec = ours[0]["specifications"][0]
            self.assertEqual((spec["implementation"], spec["fields"]), ("LanguageSpecification", {"value": -2, "exceptLanguage": True}))
            multi = [c for c in found if c["trash_id"] == configure.MULTI_CF[kind]]
            self.assertEqual(len(multi), 1, service)
            self.assertEqual(multi[0]["trash_scores"]["default"], -10000)
            # one kind of condition per format: Radarr and Sonarr AND the kinds together
            for c in found:
                self.assertEqual(len({x["implementation"] for x in c["specifications"]}), 1, c["name"])
            self.assertEqual([x["implementation"] for x in multi[0]["specifications"]], ["ReleaseTitleSpecification"])
            self.assertEqual(len({c["trash_id"] for c in found}), len(found))
        settings = (ROOT / "recyclarr/settings.yml").read_text()
        for service in ("sonarr", "radarr"):
            self.assertIn(f"    service: {service}\n    path: /config/homelab-cf/{service}", settings)
        compose = (ROOT / "docker-compose.yml").read_text()
        self.assertIn("./recyclarr/custom-formats:/config/homelab-cf:ro,Z", compose)
        self.assertIn("./recyclarr/settings.yml:/config/settings.yml:ro,Z", compose)

    def test_blocked_groups(self):
        import json
        env = render.read_env(ROOT / "tests/fixtures/full.env")
        # none: the files exist (Recyclarr's provider reads the folder) and match nothing; recyclarr.yml doesn't name them
        out = configure.outputs(env)
        for kind, service in configure.SERVICE.items():
            cf = json.loads(out[ROOT / "recyclarr/custom-formats" / service / configure.BLOCKED_FILE])
            self.assertEqual(cf["trash_id"], configure.BLOCKED_CF[kind])
            self.assertEqual(cf["specifications"][0]["fields"]["value"], "(?i)^$")
            self.assertNotIn(configure.BLOCKED_CF[kind], out[ROOT / "recyclarr/configs/recyclarr.yml"].decode())
        out = configure.outputs(env | {"DOWNLOADS_BLOCKED_GROUPS": " TBK, Some.Group "})
        text = out[ROOT / "recyclarr/configs/recyclarr.yml"].decode()
        for kind, service in configure.SERVICE.items():
            cf = json.loads(out[ROOT / "recyclarr/custom-formats" / service / configure.BLOCKED_FILE])
            self.assertEqual(cf["specifications"][0]["fields"]["value"], r"(?i)^(TBK|Some\.Group)$")
            self.assertEqual(cf["specifications"][0]["implementation"], "ReleaseGroupSpecification")
            self.assertIn(f"      - trash_ids: [{configure.BLOCKED_CF[kind]}]   # Release Group: Blocked", text)
        for bad in ("TBK|.*", "a b", "(x)", "x" * 41):
            with self.subTest(bad), self.assertRaises(SystemExit):
                configure.outputs(env | {"DOWNLOADS_BLOCKED_GROUPS": bad})

    def test_sizes_must_rise(self):
        for bad in ("40/10/70", "10/40", "big", "10/40/70/90"):
            with self.subTest(bad), self.assertRaises(SystemExit):
                self.config(MOVIE_SIZE_MB_PER_MIN=bad)


if __name__ == "__main__":
    unittest.main()
