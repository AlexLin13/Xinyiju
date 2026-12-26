"""试读推荐和试译用例的材料：自造的各种页。不含用例。字是为测试写的，页的画法借八页书那一份。"""

from __future__ import annotations

from tests.helpers import SRC_DIR  # noqa: F401 - 先把 src 放进路径
from tests.bonfire_pdf import BOLD, H, ROMAN, W, body, centred, make, show

LAMP = ("The keeper climbed the stairs every evening with the oil can in one hand and the book in the other, and he wrote down each sail he saw "
        "before the light went. ")
COVER = centred(BOLD, 24, 380, "THE HARBOUR LAMP") + centred(ROMAN, 13, 330, "By Hannah Corrie")
EMPTY = ""
RIGHTS = "".join(centred(ROMAN, 9, 300 - 14 * k, x) for k, x in enumerate((
    "Copyright 1931 by Hannah Corrie. All rights reserved.", "First published by T. Pell, Bridge Lane, Saltreach.", "Printed in England by the Saltreach Press.")))
CONTENTS = centred(BOLD, 14, 480, "CONTENTS") + "".join(show(ROMAN, 11, 60, 440 - 18 * k, f"{x} . . . . . . . . . . {9 + 14 * k}") for k, x in enumerate((
    "I. The Stairs", "II. The Oil", "III. The Winter Boats", "IV. The Inspector", "V. The Fog Bell", "VI. The Last Keeper")))
VERSE = "".join(show(ROMAN, 11, 90, 480 - 15 * k, x) for k, x in enumerate(["The lamp is low,", "the tide is slow,", "and who can know", "where sailors go?", ""] * 6) if x)
SCANNED = "".join(f"{58 + 7 * (k % 3)} {500 - 14 * k} {300 - 11 * (k % 4)} 6 re f\n" for k in range(32))  # 一行行的墨，没有字
STAIN = f"{W * .3:.0f} {H * .4:.0f} 120 90 re f\n"


def prose(paragraphs: int, times: int = 2) -> str:
    """一页连续正文，几段，每段写几遍那一句。"""
    return body([("段", LAMP * times) for _ in range(paragraphs)])


ENDLESS = body([("半段", LAMP * 7)])  # 整页一段，还没有完


def book(*drawn: str) -> bytes:
    return make(list(drawn))
