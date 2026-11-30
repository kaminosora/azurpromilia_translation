"""Reviewed, exact-source interaction labels for JP-only rows in the words table."""


INTERACTION_TABLE = "words"

# Several actions occur under other IDs in the two official clients. In
# particular, 確認する in the interaction UI is 查看, and 解放する is 激活.
# Each candidate must exist verbatim under a real index in the local CN pool.
_INTERACTIONS = {
    "押す": "推动",
    "入れる": "放入",
    "確認する": "查看",
    "拾う": "拾取",
    "調べる": "调查",
    "解放する": "激活",
    "時計回りに回転": "顺时针旋转",
    "反時計回りに回転": "逆时针旋转",
    "扉を開ける": "打开大门",
    "跳ね橋を開ける": "开吊桥",
    "本を読む": "阅读",
    "マウントの試練": "坐骑挑战",
    "宝箱": "宝箱",
    "急いで寒悠悠を追いかけよう！": "追上寒悠悠",
    "急いで塗山小玉を追いかけよう！": "追上涂山小玉",
    "右に回す": "向右旋转",
    "左に回す": "向左旋转",
    "石柱を調べる": "调查石柱",
    "トーテムを修復": "修复图腾",
    "ボールを拾う": "捡起球",
    "ボールを入れる": "放入球",
    "ボールを取り出す": "取出球",
    "操作を終了": "结束操作",
    "開始": "开始",
}


def existing_interaction_keys(cn_pool):
    """Return exact JP text -> (indexed CN string key, official CN string).

    Call only for missing row IDs in INTERACTION_TABLE. A matching label in
    an account prompt, shop, quest narrative, or any other table is unrelated.
    """
    wanted = set(_INTERACTIONS.values())
    keys = {}
    for _, index in cn_pool.entries():
        value = cn_pool.text(index)
        if value in wanted and (value not in keys or index < keys[value]):
            keys[value] = index
    return {jp: (keys[cn], cn) for jp, cn in _INTERACTIONS.items() if cn in keys}
