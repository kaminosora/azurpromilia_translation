"""Visual review of region artwork. Digests identify the reviewed official UnityFS segments."""

import hashlib
import struct
from functools import lru_cache
from pathlib import Path

from graphics_fitted_titles import BUILTIN_BANNER_PAIRS


HOME_JP = "Assets/Arts/UI/LangRes/jp/Icon/HomeCollectionIcon/"
HOME_CN = "Assets/Arts/UI/Icon/HomeCollectionIcon/"
HOME_NAMES = frozenset(f"{prefix}_tap{color}.png"
                       for prefix in ("tex_home_collection_bg", "tex_homeequipment_made_dec")
                       for color in ("bule", "purple", "yellow"))
HOME_SPRITES = {f"tex_homeequipment_made_dec_tap{color}": f"tex_homeequipment_made_dec_{name}"
                for color, name in (("bule", "xiyou"), ("purple", "shishi"), ("yellow", "chaoxiyou"))}


# Independent single sprites whose use and Chinese counterpart were checked in both clients.
STANDALONE = frozenset(HOME_JP + name for name in HOME_NAMES) | frozenset((
    "UI/Texture/ActiveSunSet/tex_game_events_langstring_word_logo.png",
    "UI/Texture/ActivityBenefits/tex_rewards_guide_title.png",
    "UI/Texture/ActivityLinkVehicle/tex_activity_title.png",
    "UI/Texture/ActivityMain/tex_game_events_day_attendance_bg_btnrukou.png",
    "UI/Texture/ActivityNDayTask/tex_gameevents_seven_day_word_01.png",
    "UI/Texture/ActivitySimpleSign/tex_game_events_gift_350001_img_banner_image03.png",
    "UI/Texture/ActivitySurvey/tex_kibo_survey01_logo_01.png",
    "UI/Texture/ActivitySurvey/tex_kibo_survey01_logo_word_01.png",
    "UI/Texture/ActivitySurvey/tex_kibo_survey01_logo_word_02.png",
    "UI/Texture/ActivitySurvey/tex_kibo_survey01_logo_word_03.png",
    "UI/Texture/ActivitySurvey/tex_kibo_survey01_logo_word_04.png",
    "UI/Texture/ActivitySurvey/tex_kibo_survey01_logo_word_05.png",
    "UI/Texture/ActivityVersionSign/tex_attendance2d_sign_logo_01.png",
    "UI/Texture/ActivityVersionSign/tex_attendance2d_sign_logotitle2.png",
    "UI/Texture/GameActBg/tex_cul104001_cultivate_bg_story.png",
    "UI/Texture/GameActBg/tex_game_events_mainstory_worg_logo_text.png",
    "UI/Texture/GameActBg/tex_gameevents_starjourney_logo_01.png",
    "UI/Texture/MainBanner/tex_main_banner_101.png",
    "UI/Texture/MainBanner/tex_main_banner_102.png",
    "UI/Texture/MainBanner/tex_main_banner_109.png",
    "UI/Texture/MainBanner/tex_main_banner_110.png",
    "UI/Texture/MainBanner/tex_main_banner_208.png",
    "UI/Texture/MainBanner/tex_main_banner_209.png",
    "UI/Texture/MainBanner/tex_main_banner_210.png",
    "UI/Texture/MainBanner/tex_main_banner_212.png",
    "UI/Texture/MainBanner/tex_main_banner_213.png",
    "UI/Texture/MainBanner/tex_main_banner_216.png",
    "UI/Texture/MainBanner/tex_main_banner_218.png",
    "UI/Texture/MainBanner/tex_main_banner_gacha_1001.png",
    "UI/Texture/MainBanner/tex_main_banner_gacha_1002.png",
    "UI/Texture/MainBanner/tex_main_banner_gacha_2001.png",
    "UI/Texture/MainBanner/tex_main_banner_gacha_2002.png",
    "UI/Texture/PamiTalk/tex_pamiletter_word_mailbox_01.png",
    "UI/Texture/Photo/tex_login_icon_logo2.png",
    "UI/Texture/PtShop/tex_pointexchange_bg_title_08.png",
))

SURVEY_COMPONENTS = frozenset(s for s in STANDALONE if "/ActivitySurvey/" in s)

SMALL_BANNERS = frozenset(f"UI/Texture/MainBanner/tex_main_banner_{name}.png"
                          for name in ("208", "210", "212", "213", "gacha_2001"))


def compact_banner(suffix, parts, pixels):
    """Retain alpha and reduce RGB to the nearest six-bit value for reviewed banners."""
    width, height = parts["dimensions"]
    if suffix not in SMALL_BANNERS or parts["format"] != 4 or len(pixels) != width * height * 4:
        return None
    lut = bytes(((v * 63 + 127) // 255 * 255 + 31) // 63 for v in range(256))
    compact = bytearray(pixels)
    for channel in (0, 1, 2):
        compact[channel::4] = pixels[channel::4].translate(lut)
    max_error = max(abs(a - b) for a, b in zip(pixels, compact))
    if compact[3::4] != pixels[3::4] or max_error > 2:
        raise ValueError("横幅压缩后的逐像素误差或透明度超出预期")
    return bytes(compact), max_error

# Rotating banners may retain the same path, character and dimensions next season.
# Require both reviewed official segments, including pixel data and geometry.
BANNER_PAIRS = {
    "UI/Texture/MainBanner/tex_main_banner_101.png": (
        "30f5ae3a720d75d4ad38e992b642266a7c6dcc56dbbe42c0c9806a06922459d2",
        "286c7d5b66bf819e506e421f0404c09cdb3ac1e2c0381df9cef4d9590616139e"),
    "UI/Texture/MainBanner/tex_main_banner_102.png": (
        "587244005418f0cbac8f71d9d591af3c73595809eba87d1022af83f9163b9bf1",
        "78e2a79d8f8fc7699eba17f09cfe5ce20ec4891141a388180230ec74764193af"),
    "UI/Texture/MainBanner/tex_main_banner_109.png": (
        "9f3604cae7ed83b2e37cb3a0165906a04fe00ccd8bfbfa78818e2c1855878a44",
        "5bf8d8ec7ddcea68d34ce3deef36549aa792047679987734b3bb7960fbbc9831"),
    "UI/Texture/MainBanner/tex_main_banner_110.png": (
        "cb047fac0f3fe1fcb2095bdec8936567c15dc4ab499b16de166981b958595b38",
        "d85dfdbefe2abd222a3fba116169af9cd8dd7c29211b405b9a65887b58c51662"),
    "UI/Texture/MainBanner/tex_main_banner_208.png": (
        "df56a28bbf6e9ea5352b8134baaf0615624f68c185c3975150d0b0d9116fad74",
        "891b49f674ce365c395c1496469e1766910b78b34f8ba8c17cda2696d4defbbe"),
    "UI/Texture/MainBanner/tex_main_banner_209.png": (
        "82242e5d2a59bbc4cae5136e920d295ffaf7b8274eaeff9446c1ab57b311541c",
        "0130cae96f9d77b56565e1e68e7fe614b7a9f5783a61c4cbee733250bc7ed9e6"),
    "UI/Texture/MainBanner/tex_main_banner_210.png": (
        "45eab3c6aa29be582090a10de4e7a05637733dc117266ae9cb17f4b1a71900ce",
        "d374a330546765e5a19e50b64d2850e226a8ab2b1c6a6845e50b41b26238450e"),
    "UI/Texture/MainBanner/tex_main_banner_212.png": (
        "1a8433cef03bf4c5c25d4ea700b60e853a9a5ba284e652af366a2c1b4ce8943c",
        "9d0b7f42479a0138ebd4f029f1c61462b02b4b7cb595409c0c5824ec1f731911"),
    "UI/Texture/MainBanner/tex_main_banner_213.png": (
        "fdeaffe367e1ec2a661ba75686334aa0703699a7c504f21980495916a3e41c2f",
        "62b558bebb85389323cda140df5a13fee9dcbad402ee75b4edf846785616bb0d"),
    "UI/Texture/MainBanner/tex_main_banner_216.png": (
        "bd7a3bbe30bb233c740b54781ccdc39d8d8282070c0f1a4e5e9f41b4851d89c6",
        "9f379177d6f9a955f581d9ccd04b3b522a24b7553a6caa7a9876386b5ce927c8"),
    "UI/Texture/MainBanner/tex_main_banner_218.png": (
        "99f79c1e62b85f78515108818e778a4fadd9286803411c3fa68700748fee8db9",
        "d92fe9bfdf472134053e53f3817ed9aceb25b917e13bafcc2b6a9140393f672b"),
    "UI/Texture/MainBanner/tex_main_banner_gacha_1001.png": (
        "699237d7fef2b23903e2107664b0821eba05617f49ead75b6275cc99b145fe15",
        "0d7c60c84c9d52c0d1f99d8d865729071bd6c306cfcae70c4aeacc06970122fb"),
    "UI/Texture/MainBanner/tex_main_banner_gacha_1002.png": (
        "6617dd3c4f05bba199e8ebeec38e9456203fe64f48d722415b27037a36bdd24d",
        "30834843e39e9e6540c35dc46559ec4615b2c2b86be717737cfe7c568b008560"),
    "UI/Texture/MainBanner/tex_main_banner_gacha_2001.png": (
        "9f76a0b8df72ca93f02b4986c2e746dbd7558ff958464d7cb7f3be941e3796d0",
        "d9becc52966b04c2f2a1df36b893d9fc5859bc3f2a2cb60b6612856a6544f5d3"),
    "UI/Texture/MainBanner/tex_main_banner_gacha_2002.png": (
        "452cdcbc464f21f9fb665df2f450922257dce5ad2a6cc0b537628b340cf22844",
        "2c3047684120ca00ba6f626ba6dc920e058b0664eb451757b0454d951807fcfe"),
}

# CN 3292500 revised the character artwork on 绯影入怀. The JP banner is unchanged.
REVIEWED_BANNER_UPDATES = {
    ("UI/Texture/MainBanner/tex_main_banner_gacha_2001.png",
     "9f76a0b8df72ca93f02b4986c2e746dbd7558ff958464d7cb7f3be941e3796d0",
     "b95e192cf39bee656cc5cac631852fce44b4d78d810f49f9993d037895651e06"),
}

REASONS = {
    "same": "本次核对的两服图像显示相同，无需替换",
    "font": "属于字体或字形图集，需与字体或逐字坐标配套处理",
    "prefab": "文字嵌在共享预制体内，不能作为独立精灵替换",
    "component": "日本地区的文字动画部件，国服无同名对应项",
    "missing": "日服图中有文字，完整国服路径索引中无同名素材",
    "owner": "国服同名精灵在 MiniGameCommon 图集中是橘色背景，与日服的星链成功文字不同",
    "decorative": "已核对的光效、背景、通用英文或其他无须本地化的绘制组件",
}

# Each digest identifies the JP segment in which these named objects were reviewed.
_REVIEWED_BATCHES = (
    ("Prefab/UI/ActivityNdaySign/titlewords",
     "7bc431bae549dda3568d2480bfc7a344d38d5293bb9addfd61c2cc3aed2961dd", "decorative", (
        "fx_ui_Nday_CN_WordsBig_Dissolve02_000.png",
        "fx_ui_Nday_CN_Words_G_Dissolve01.png",
        "fx_ui_Nday_Icon_Trail_01.png",
        "fx_ui_Nday_Icon_Trail_02.png",
        "fx_ui_Nday_Icon_mask_01_Glow.png",
        "fx_ui_Nday_Icon_mask_Glow_05.png",
        "fx_ui_Nday_Icon_ramp_01.png",
        "tex_glow_002.png",
        "tex_glow_06__w1.tga",
        "tex_glow_205.png",
        "tex_mask_001__w1.png",
        "tex_mask_402.png",
        "tex_star_405.png",
        "tex_ui_specialshop_words_mask01.png",
     )),
    ("Prefab/UI/ActivityNdaySign/titlewords",
     "7bc431bae549dda3568d2480bfc7a344d38d5293bb9addfd61c2cc3aed2961dd", "same", (
        "fx_ui_Nday_CN_WordsStar_01.png",
        "fx_ui_Nday_CN_Words_G.png",
        "fx_ui_Nday_CN_Words_Of.png",
        "fx_ui_Nday_CN_Words_Stars.png",
        "fx_ui_Nday_CN_Words_ifts.png",
        "fx_ui_Nday_Icon_Clock_01.png",
        "fx_ui_Nday_Icon_Clock_02.png",
        "fx_ui_Nday_Icon_Clock_03.png",
        "fx_ui_Nday_Icon_Clock_Mid.png",
        "fx_ui_Nday_Icon_Clock_Nmask_01.png",
        "fx_ui_Nday_Icon_Clock_Nmask_02.png",
     )),
    ("Prefab/UI/ActivityNdaySign/titlewords",
     "7bc431bae549dda3568d2480bfc7a344d38d5293bb9addfd61c2cc3aed2961dd", "prefab", (
        "fx_ui_Nday_CN_Words_01.png",
        "fx_ui_Nday_CN_Words_02.png",
        "fx_ui_Nday_CN_Words_03.png",
        "fx_ui_Nday_CN_Words_04.png",
        "fx_ui_Nday_CN_Words_05.png",
        "fx_ui_Nday_CN_Words_06.png",
        "fx_ui_Nday_Icon_mask_glow_de.png",
        "fx_ui_Nday_Icon_mask_glow_hai.png",
        "fx_ui_Nday_Icon_mask_glow_lai.png",
        "fx_ui_Nday_Icon_mask_glow_lizeng.png",
        "fx_ui_Nday_Icon_mask_glow_xing.png",
        "fx_ui_Nday_Icon_mask_glow_zi.png",
     )),
    ("Prefab/UI/ActivityNdaySign/titlewords",
     "7bc431bae549dda3568d2480bfc7a344d38d5293bb9addfd61c2cc3aed2961dd", "component", (
        "fx_ui_Nday_CN_Words_01_00.png",
        "fx_ui_Nday_CN_Words_02_00.png",
        "fx_ui_Nday_CN_Words_03_00.png",
        "fx_ui_Nday_CN_Words_04_00.png",
        "fx_ui_Nday_CN_Words_05_00.png",
        "fx_ui_Nday_CN_Words_06_00.png",
     )),
    ("Prefab/UI/ActivityStarLevel",
     "3c617e976d21b0cee137e69ddeb6cdfcbc105c1ea0d47817744b4e0d408b5eb8", "prefab", (
        "tex_gameevents_starbornlevel_maintitle.png",
        "tex_gameevents_starbornlevel_maintitle_01.png",
        "tex_gameevents_starbornlevel_maintitle_02.png",
        "tex_gameevents_starbornlevel_maintitle_03.png",
        "tex_gameevents_starbornlevel_maintitle_glow.png",
     )),
    ("Prefab/UI/ActivityStarLevel",
     "3c617e976d21b0cee137e69ddeb6cdfcbc105c1ea0d47817744b4e0d408b5eb8", "same", (
        "tex_gameevents_starbornlevel_maintitle_star.png",
        "tex_gameevents_starbornlevel_maintitle_text_Starry.png",
        "tex_gameevents_starbornlevel_maintitle_text_Surge.png",
        "tex_gameevents_starbornlevel_maintitle_text_Wave.png",
     )),
    ("Prefab/UI/ActivityStarLevel",
     "3c617e976d21b0cee137e69ddeb6cdfcbc105c1ea0d47817744b4e0d408b5eb8", "decorative", (
        "tex_gameevents_starbornlevel_txt_bgparts01.png",
        "tex_gameevents_starbornlevel_txt_bgparts02.png",
        "tex_glow_003__w1.png",
        "tex_glow_012.png",
        "tex_glow_06__w1.tga",
        "tex_glow_406.tga",
        "tex_mask_604.png",
        "tex_mask_701.png",
        "tex_moduleGameActivityStarLevel_Down.png",
        "tex_noise_003.tga",
        "tex_noise_01_clear.png",
        "tex_noise_117_1.png",
        "tex_uifx_common_diss001.png",
     )),
    ("Prefab/UI/ActivitySunSet",
     "3e972ced5adf5be824f45ddf845da9af0081e24be114c34ab593355ca9fad06c", "prefab", (
        "tex_game_events_langstring_word_logo.png",
     )),
    ("Prefab/UI/ActivitySunSet",
     "3e972ced5adf5be824f45ddf845da9af0081e24be114c34ab593355ca9fad06c", "decorative", (
        "tex_game_events_mainstory_img_bg03.png",
        "tex_game_events_mainstory_img_bg04.png",
        "tex_game_events_mainstory_img_black.png",
        "tex_game_events_mainstory_img_cloud.png",
        "tex_game_events_mainstory_img_inverted01.png",
        "tex_game_events_mainstory_img_line.png",
        "tex_game_events_mainstory_img_text6.png",
        "tex_mask_025.png",
        "tex_noise_111.png",
        "tex_noise_117.png",
        "tex_noise_121.psd",
        "tex_noise_207.png",
        "tex_noise__w1.png",
        "tex_star_galaxy_noise3__s0w0.png",
        "tex_uifx_common_diss001.png",
        "tex_uifx_common_noise_airflow.png",
        "tex_uifx_mask006.png",
        "tex_uifx_smog_004.png",
        "tex_uifx_smog_008.png",
        "tex_vx_common_flare.png",
     )),
    ("Prefab/UI/ActivitySunSet",
     "3e972ced5adf5be824f45ddf845da9af0081e24be114c34ab593355ca9fad06c", "component", (
        "tex_game_events_mainstory_img_text1.png",
        "tex_game_events_mainstory_img_text2.png",
        "tex_game_events_mainstory_img_text3.png",
        "tex_game_events_mainstory_img_text4-1.png",
        "tex_game_events_mainstory_img_text4.png",
        "tex_game_events_mainstory_img_text5.png",
     )),
    ("Prefab/UI/pageActivityScenarioMain",
     "61b6bfb606de9fd645f9142da6ee22021743908d567efac379830e77e619304f", "prefab", (
        "tex_vx_scenario_outer.png",
        "tex_vx_scenario_outer_cul104001.png",
        "tex_vx_scenario_star.png",
        "tex_vx_scenario_star_cul104001.png",
     )),
    ("Prefab/UI/pageHeroGiveGift",
     "07b683778b42a17d8813ff9d3f3dd5421a84eff9f061fa8300273f8ddabdacd0", "prefab", (
        "tex_vx_herofavor_word_upgrade.png",
     )),
    ("UI/Font",
     "aac8d66ef06a8e7d3ceb7ed5fe45780e7efea352c967ae4b6c27c86f9f60cbb9", "font", (
        "tex_word_skillsbattlel_jp_big__ig.png",
     )),
    ("UI/FontAsset",
     "56e8a36cd1d7b1b4950d5f0f679cad58b7e5c0506ca44444a5246825ab18f28f", "font", (
        "sdf_a00 Atlas__ig.png",
     )),
    ("UI/FontAsset",
     "2c2970424fda326aba019ddb44216ee9ead3d62b0c924bc68c3ff05e68124a34", "font", (
        "sdf_b00 Atlas__ig.png",
     )),
    ("UI/FontAsset",
     "88a4c1c1100cfb4d7b301eeff90820aed02990bb2439aa083cd58766326add10", "font", (
        "sdf_c00 Atlas__ig.png",
     )),
    ("UI/Texture/Bg/Activity/ActivityTravelLog",
     "7ae62c6e3ac14706cfaa0686cc407fa5d83626f8bce9d88ccb7fcea4f1c95703", "missing", (
        "tex_activity_travellog_title_text.png",
     )),
    ("UI/Texture/Bg/ActivitySevenDaySign",
     "c321444e1ad06a067dfa3592ea074f59267cd47574f69017bf55ee5b3a8e8a2e", "missing", (
        "tex_Ndaysigm_Title_CN_Words_01.png",
     )),
    ("UI/Texture/Bg/PetDuel",
     "dc028087a6f3c1c1d5da16f147d6d220363269f7462a99b136a9414e8c024e65", "owner", (
        "tex_common_word_success02.png",
     )),
    ("UI/Texture/Bg/Scenario",
     "3868eb52d5c03bd572a7dfda001db4078229b2b9a226d652ff8f514d7920bad7", "missing", (
        "tex_cul101010_window_word_01.png",
     )),
)
_RETAINED = {f"{directory}/{name}": (digest, category)
             for directory, digest, category, names in _REVIEWED_BATCHES for name in names}


def segment_reader(original_path):
    """Memoize per build since multiple prefab texture paths share one physical segment."""
    @lru_cache(maxsize=None)
    def read(path, offset, size):
        with original_path(Path(path).resolve()).open("rb") as source:
            source.seek(offset)
            raw = source.read(size)
        if len(raw) != size:
            raise ValueError("审查图片时无法完整读取资源段")
        return hashlib.sha256(raw).hexdigest()

    return lambda item: read(item["path"], item["offset"], item["slot"])


def retained_outcome(suffix, target, digest):
    entry = _RETAINED.get(suffix)
    if entry and target and digest(target) == entry[0]:
        category = entry[1]
        return {"status": "reviewed", "category": category, "reason": REASONS[category]}
    return {"status": "unreviewed", "reason": "该图片的当前版本需要核对用途及对应的国服素材"}


def banner_is_current(suffix, target, donor, jp_digest, cn_digest):
    expected = BANNER_PAIRS.get(suffix)
    if expected is None:
        return False
    pair = (jp_digest(target), cn_digest(donor))
    return (pair == expected or pair == BUILTIN_BANNER_PAIRS.get(suffix)
            or (suffix, *pair) in REVIEWED_BANNER_UPDATES)


def banner_content_digest(parts):
    """Bind all encoded pixels, sampling settings, sprite placement and render mesh."""
    _, _, start, length = parts["sprite"]
    h = hashlib.sha256(b"JP-CN reviewed banner v1\0")
    for data in (parts["texture"], parts["geometry"], parts["data"][parts["mesh"]:start + length],
                 parts["stream"].read_bytes()):
        h.update(struct.pack("<Q", len(data)))
        h.update(data)
    return h.digest()


def banner_content_pair(target, donor):
    return hashlib.sha256(banner_content_digest(target) + banner_content_digest(donor)).hexdigest()


# Each entry is a complete JP/CN pair, derived only from an already reviewed pair of official segments.
BANNER_CONTENT_PAIRS = {
    "UI/Texture/MainBanner/tex_main_banner_101.png": (
        "ea704bd9a2ed864b49c3a8c2ecfa9ca1f4feb36e8ac07489e6bfd792ea8b2b93",
    ),
    "UI/Texture/MainBanner/tex_main_banner_102.png": (
        "13eb5bbd0055bc4eb833e2ab4ff7d3119e6d553d5bbf16107a82172f58edbada",
    ),
    "UI/Texture/MainBanner/tex_main_banner_109.png": (
        "f55daeefc048c1145790658ac3a9139100c7d58ec2e945fd14b0e2bd89a66657",
    ),
    "UI/Texture/MainBanner/tex_main_banner_110.png": (
        "6cbe68f69eff523e2da7f987ab50b3c854bcb2e97ed2b5ad3b60daef51429b42",
    ),
    "UI/Texture/MainBanner/tex_main_banner_208.png": (
        "2fc54d3f78f2760aa5e67f7185fab87df6cf7ba302fa1a36b5ea0d0697c153e0",
    ),
    "UI/Texture/MainBanner/tex_main_banner_209.png": (
        "77c407ea3bb38c945d64e16954fd797ef5a9a6160c6d2d82d1245188303327f8",
    ),
    "UI/Texture/MainBanner/tex_main_banner_210.png": (
        "a7887fcd3cb8789fe4a4ab2309042a846065bf02b2066d9d17e143d1e34d6cc4",
    ),
    "UI/Texture/MainBanner/tex_main_banner_212.png": (
        "0ed4463a8f6bff77bd9f73ea20ad2abacc69c61e3dfeb3cb17789cc068d18434",
    ),
    "UI/Texture/MainBanner/tex_main_banner_213.png": (
        "b86c07d6d95e27bfe85b0a3f207c840c4360bcdeec62570e2c7c23447fd72309",
    ),
    "UI/Texture/MainBanner/tex_main_banner_216.png": (
        "abff715b31e0f7bd5cb29228ad0b4a83fe2bed4a0f15401984a7309bc411ef6f",
    ),
    "UI/Texture/MainBanner/tex_main_banner_218.png": (
        "689de01acc32ce9a03fdf6caf68e062c316dd8ec0a5e0ed7820e9afe1c24329b",
    ),
    "UI/Texture/MainBanner/tex_main_banner_gacha_1001.png": (
        "55100f6df903ffc890456d3d11d533f375a4a7790bccc13371d5ca577d653b32",
        "601a3149aecd79bb6ec42a6bc35c240aa80a7e662e871b8afff71b8ecf9c2149",
    ),
    "UI/Texture/MainBanner/tex_main_banner_gacha_1002.png": (
        "0fa008a834c94028d7e38779fa25850d049590a512823d9aef5ab616d1278bb2",
        "fbcca52dbc32d03696f16cd206b7a8ede6c9a0839a639a2c293229b2036b3e55",
    ),
    "UI/Texture/MainBanner/tex_main_banner_gacha_2001.png": (
        "34df99288ad161167fc76b716586b320729723591c1497f48bb998a935be11f6",
        "ad6d4ee420867b1b48b6f40bd0dd5d3212739abde9c51757e24612493eb680e5",
    ),
    "UI/Texture/MainBanner/tex_main_banner_gacha_2002.png": (
        "38ae63d976281916ff10453c92f734ccfefc8489c5621fc1a6160e285f5c956d",
        "7eab499c752a349bc72b37483c1362bbf200f1474cf44446ae4c1f50ec30af8b",
    ),
}
