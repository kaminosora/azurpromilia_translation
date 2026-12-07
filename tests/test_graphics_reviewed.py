import unittest

from graphics_reviewed import banner_is_current


class ReviewedBannerTests(unittest.TestCase):
    def test_gacha_2001_accepts_only_reviewed_digest_pairs(self):
        banner = "UI/Texture/MainBanner/tex_main_banner_gacha_2001.png"
        jp = {
            "active": "9f76a0b8df72ca93f02b4986c2e746dbd7558ff958464d7cb7f3be941e3796d0",
            "builtin": "c3ea637a3b23ca6ef16837dc5a3ce351c8a919a6a5574a304e7f14e2e82fb195",
            "unknown": "0" * 64,
        }
        cn = {
            "previous": "d9becc52966b04c2f2a1df36b893d9fc5859bc3f2a2cb60b6612856a6544f5d3",
            "updated": "b95e192cf39bee656cc5cac631852fce44b4d78d810f49f9993d037895651e06",
            "unknown": "f" * 64,
        }
        reviewed = {("active", "previous"), ("active", "updated"), ("builtin", "previous")}
        for target in jp:
            for donor in cn:
                with self.subTest(target=target, donor=donor):
                    actual = banner_is_current(banner, target, donor, jp.__getitem__, cn.__getitem__)
                    self.assertEqual(actual, (target, donor) in reviewed)

        other_banner = "UI/Texture/MainBanner/tex_main_banner_gacha_2002.png"
        self.assertFalse(banner_is_current(other_banner, "active", "updated", jp.__getitem__, cn.__getitem__))

    def test_unreviewed_path_never_grants_an_exact_pair_without_reading_digests(self):
        logo = "UI/Texture/Photo/tex_login_icon_logo2.png"
        self.assertFalse(banner_is_current(logo, "jp", "cn", self.fail, self.fail))
