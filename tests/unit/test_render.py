"""lib/render.py: placeholders, derived keys, refusals, Keepsake's texts."""
import ast
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "lib"))
import render  # noqa: E402


class Render(unittest.TestCase):
    def v(self, **env):
        base = {"DOMAIN": "example.org", "DOMAIN_ALIAS": "example.net", "BRAND": "Smith", "BRAND_SLUG": "smith"}
        base.update(env)
        return render.values(base)

    def test_domains_re(self):
        self.assertEqual(render.domains_re("example.ch", "example.com"), r"example\.(ch|com)")
        self.assertEqual(render.domains_re("a.org", "b.net"), r"(a\.org|b\.net)")
        rx = re.compile(render.domains_re("my-home.org", "other.net"))
        self.assertTrue(rx.fullmatch("my-home.org") and rx.fullmatch("other.net"))
        self.assertFalse(rx.fullmatch("myXhome.org") or rx.fullmatch("my-homeXorg"))

    def test_derived(self):
        v = self.v(NETBIRD_PROXY_PORT="")
        self.assertEqual(v["PUBLIC_PORT"], "9443")
        self.assertEqual(v["APP_ID"], "org.example.family")
        self.assertEqual(self.v(ADMIN_USER="jane")["ADMIN_LOGIN"], "jane")
        self.assertEqual(self.v(ADMIN_USER="jane", ADMIN_LOGIN="JaneS")["ADMIN_LOGIN"], "JaneS")

    def test_render_and_refuse(self):
        v = self.v()
        self.assertEqual(render.render("https://home.__DOMAIN__:__PUBLIC_PORT__/", v, "t"), "https://home.example.org:9443/")
        with self.assertRaisesRegex(SystemExit, "unknown placeholder"):
            render.render("__AK_SECRET_KEY__", v, "t")
        with self.assertRaisesRegex(SystemExit, "empty in .env: ADMIN_NAME"):
            render.render("__ADMIN_NAME__", v, "t")
        # Python dunders and lowercase are not placeholders
        self.assertEqual(render.render("__init__ x__y", v, "t"), "__init__ x__y")

    def test_no_secret_allowed(self):
        for k in render.ALLOWED:
            self.assertNotRegex(k, "SECRET|PASS|TOKEN|KEY$|_KEY_")

    def test_read_env_like_scripts(self):
        with tempfile.NamedTemporaryFile("w", suffix=".env", delete=False) as f:
            f.write("A='x y'\nB=\"q\"\nC=1\nC=2\n# D=no\nE='it'\\''s'\n")
        env = render.read_env(Path(f.name))
        self.assertEqual((env["A"], env["B"], env["C"], env["E"]), ("x y", "q", "2", "it's"))
        self.assertNotIn("D", env)


    def test_time_zone(self):
        self.assertEqual(self.v()["TIME_ZONE"], "UTC")   # as Keepsake defaults it (KEEPSAKE_TZ)
        for ok in ("Europe/Zurich", "America/Argentina/Buenos_Aires", "Etc/GMT+5", "UTC"):
            self.assertEqual(self.v(TIME_ZONE=ok)["TIME_ZONE"], ok)
        for bad in ('Europe/Zurich")', "../etc/passwd", "Europe//X", "a b"):
            with self.assertRaises(SystemExit):
                self.v(TIME_ZONE=bad)
        # well formed but no zone (a typo): refused, not UTC times on every page without a word
        from zoneinfo import available_timezones
        if available_timezones():
            for typo in ("Europe/Zurch", "Mars/Olympus", "CET5"):
                with self.assertRaises(SystemExit):
                    self.v(TIME_ZONE=typo)
        self.assertTrue(render.known_zone("Asia/Tokyo") or not available_timezones())


class Texts(unittest.TestCase):
    """authentik/texts/<language>.toml into a blueprint: every language like en.toml, JSON so a text never ends a YAML
    scalar or a Python string, and its own placeholders (BRAND) filled"""

    def v(self):
        return render.values({"DOMAIN": "example.org", "BRAND": "Smith", "BRAND_SLUG": "smith"})

    def copy(self, edit=None):
        d = Path(tempfile.mkdtemp())
        for f in render.TEXTS_DIR.glob("*.toml"):
            (d / f.name).write_text(f.read_text(encoding="utf-8"), encoding="utf-8")
        if edit:
            name, old, new = edit
            text = (d / name).read_text(encoding="utf-8")
            self.assertIn(old, text)
            (d / name).write_text(text.replace(old, new, 1), encoding="utf-8")
        return d

    def test_the_five_languages_alike(self):
        self.assertEqual(sorted(f.stem for f in render.TEXTS_DIR.glob("*.toml")), sorted(render.LANGUAGES))
        t = render.texts(self.v())
        self.assertEqual(list(t), ["en", "fr", "de", "hi", "ml"])
        for lang in t:
            self.assertEqual(set(t[lang]), set(t["en"]), lang)
            self.assertEqual(len(t[lang]["when"]["months"]), 12)
            self.assertEqual(t[lang]["refuse"]["own_account"].count("Smith"), 1, lang)   # __BRAND__ filled
            for sec in t[lang].values():
                for value in sec.values():
                    for x in value if isinstance(value, list) else [value]:
                        self.assertNotIn("__", x)
            # "Keepsake" in Latin letters, never translated or transliterated
            self.assertIn("Keepsake", t[lang]["invitation"]["text"])
        self.assertEqual([t[x]["language"]["name"] for x in t], ["English", "Français", "Deutsch", "हिन्दी", "മലയാളം"])

    def test_refused_unlike_en(self):
        for edit in (("fr.toml", 'gone = "', 'went = "'),                     # a key en doesn't have, en's missing
                     ("de.toml", "{who} kann", "{wer} kann"),                 # another placeholder
                     ("hi.toml", "[outcome]", "[outcomes]"),                  # another section
                     ("ml.toml", '"ജനുവരി", ', ""),                          # eleven months
                     ("fr.toml", 'nothing = "Rien n’a été décidé."', 'nothing = ""')):   # empty
            with self.subTest(edit=edit[0] + " " + edit[1]), self.assertRaisesRegex(SystemExit, "not like en.toml"):
                render.texts(self.v(), self.copy(edit))
        render.texts(self.v(), self.copy())

    def test_placeholders(self):
        v = self.v()
        out = render.render("a: __TEXT_FR_SIGNUP_NAME_LABEL__\nT = __TEXTS_REFUSE_MESH__\n", v, "t")
        first, second = out.splitlines()
        self.assertEqual(first, 'a: "Votre nom"')
        merged = json.loads(second.removeprefix("T = "))
        self.assertEqual(list(merged), ["de", "en", "fr", "hi", "ml"])
        self.assertEqual(set(merged["hi"]), {"address_taken", "unverified", "own_account", "approving", "inviting"})
        self.assertEqual(merged["en"]["own_account"], "Please sign in with your own Smith account instead.")
        # a quote or a backslash in a text stays inside its string, in YAML and in Python
        d = self.copy(("en.toml", 'once = "(a link that works once)"', 'once = "say \\"once\\" \\\\ \'twice\'"'))
        old = render.TEXTS_DIR
        try:
            render.TEXTS_DIR = d
            got = render.render("x = __TEXTS_INVITELINK__", v, "t")
        finally:
            render.TEXTS_DIR = old
        self.assertEqual(ast.literal_eval(got.removeprefix("x = "))["en"]["once"], "say \"once\" \\ 'twice'")
        for bad in ("__TEXTS_NOPE__", "__TEXT_FR_SIGNUP_NOPE__", "__TEXT_XX_SIGNUP_NAME_LABEL__", "__TEXT_FR_WHEN_MONTHS__"):
            with self.subTest(bad=bad), self.assertRaisesRegex(SystemExit, "unknown placeholder"):
                render.render(bad, v, "t")
        # a text file's own comments are never read as a placeholder of texts (no loop)
        self.assertEqual(render.render("__BRAND__", v, "t", with_texts=False), "Smith")
        with self.assertRaisesRegex(SystemExit, "unknown placeholder"):
            render.render("__TEXTS_REFUSE__", v, "t", with_texts=False)


if __name__ == "__main__":
    unittest.main()
