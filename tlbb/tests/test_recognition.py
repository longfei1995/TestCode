"""运行时绘制独立测试画面，使用真实离线 OCR，不读取桌面或游戏资源。"""
from pathlib import Path
import sys
import unittest

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from return_vision import Box, ReturnVision, Uncertain, kSkillLuma


def form(scale=1, filled=False, label="移动", coords=(107, 109)):
    image = Image.new("RGB", (160, 36), "#262626")
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype("msyh.ttc", 12)
    draw.text((17, 17), "坐标", font=font, fill="gold", anchor="mm")
    for x, number in zip((36, 68), coords):
        draw.rectangle((x-1, 9, x+27, 26), fill="black", outline="#998855")
        if filled:
            draw.text((x+13, 17), str(number), font=font, fill="white", anchor="mm")
    draw.rectangle((99, 9, 136, 26), fill="#271700", outline="#bf9b61")
    draw.text((118, 17), label, font=font, fill="gold", anchor="mm")
    return cv2.resize(np.array(image)[:, :, ::-1], None, fx=scale, fy=scale)


class RecognitionTest(unittest.TestCase):
    def battleScreen(self, lines, size=(1024, 768)):
        image = Image.new("RGB", size, "#252531")
        draw = ImageDraw.Draw(image)
        font = ImageFont.truetype("msyh.ttc", 16)
        for x, y, text in lines:
            draw.text((x, y), text, font=font, fill="gold", anchor="mm")
        return ReturnVision(np.array(image)[:, :, ::-1])

    def testBattleMessages(self):
        for text, expected in (("自动战斗已开启", "已开启"), ("正在自动战斗", "已开启"),
                               ("自动战斗已关闭", "已关闭"), ("已退出自动战斗状态", "已关闭"),
                               ("该场景中无法使用自动战斗", "受限"),
                               ("开启自动战斗", "未确认"), ("关闭自动战斗", "未确认"),
                               ("自动战斗", "未确认"), ("战斗中", "未确认"),
                               ("无法开启自动战斗", "未确认"), ("自动战斗已开启吗", "未确认")):
            with self.subTest(text=text):
                self.assertEqual(self.battleScreen([(512, 236, text)]).battleState(), expected)

    def testBattleButtonsNeedAlignedTitle(self):
        for text, expected in (("开启自动战斗", "已关闭"), ("关闭自动战斗", "已开启")):
            view = self.battleScreen([(382, 125, "自动战斗设置"), (390, 600, text)])
            self.assertEqual(view.battleState(), expected)
            self.assertIn("战斗提示", view.hits)
        view = self.battleScreen([(382, 125, "自动战斗设置"), (580, 600, "关闭自动战斗")])
        self.assertEqual(view.battleState(), "未确认")

    def testConflictingOrOffCenterBattleText(self):
        view = self.battleScreen([(512, 180, "自动战斗已开启"), (512, 236, "自动战斗已关闭")])
        self.assertEqual(view.battleState(), "冲突")
        view = self.battleScreen([(275, 280, "自动战斗已开启"), (512, 630, "自动战斗已开启")])
        self.assertEqual(view.battleState(), "未确认")

    def testSkillIconRequiresUniqueGoldMatchAtBottom(self):
        for size in (32, 48, 64):
            gray = cv2.resize(kSkillLuma, (size, size)).astype(np.int16)
            icon = np.clip(gray[:, :, None]+[-35, 0, 28], 0, 255).astype(np.uint8)
            image = np.zeros((360, 500, 3), np.uint8)
            image[:size, :size] = icon
            image[-size:, 120:120+size] = gray[:, :, None]
            self.assertIsNone(ReturnVision(image).skillIcon())
            image[-size:, 120:120+size] = icon
            self.assertEqual(ReturnVision(image).skillIcon().point(), (120+size//2, 360-size//2))
            image[-size:, 300:300+size] = icon
            with self.assertRaisesRegex(Uncertain, "多个技能图标"):
                ReturnVision(image).skillIcon()

    def testSkillTabNeedsTitleAndNeighbor(self):
        title = ("普通技能", Box(290, 40, 156, 28))
        tab = ("战斗", Box(408, 686, 57, 31))
        life = ("生活", Box(320, 685, 56, 33))
        for words in ([title, tab, life], [tab, life], [tab, title], [tab]):
            view = ReturnVision(np.zeros((740, 620, 3), np.uint8))
            view.words = lambda _: words
            self.assertEqual(view.battleState(), "未确认")
            self.assertEqual(view.battleTab, tab[1] if len(words) == 3 else None)
            self.assertEqual(view.battleState(), "未确认")

    def testBattleButtonOffsetAndConflict(self):
        title = ("自动战斗设置", Box(352, 42, 231, 27))
        start = ("开启自动战斗", Box(490, 914, 155, 31))
        stop = ("关闭自动战斗", start[1])
        for words, state in (([title, start], "已关闭"), ([title, stop], "已开启"),
                             ([title, start, stop], "冲突"), ([title, title, stop], "冲突"),
                             ([title, start, ("自动战斗已开启", Box(340, 222, 130, 28))], "冲突"),
                             ([start], "未确认"), ([title], "未确认")):
            view = ReturnVision(np.zeros((1047, 805, 3), np.uint8))
            view.words = lambda _: words
            self.assertEqual(view.battleState(), state)
            self.assertEqual(view.hits.get("开启自动战斗"), start[1] if state == "已关闭" else None)
            if state in ("未确认", "冲突"):
                self.assertIsNone(view.battleButton)

    def testSyntheticScreens(self):
        for w, h, scale in ((1024, 768, 1), (1280, 720, 1.25), (1920, 1080, 1.5)):
            for scene in ("雪原", "苗人洞", "地府", "汗血岭"):
                with self.subTest(size=(w, h), scene=scene):
                    coords = (82, 53) if scene == "汗血岭" else (107, 109)
                    image = Image.new("RGB", (w, h))
                    draw = ImageDraw.Draw(image)
                    x = w-round(102*scale)
                    draw.text((x, round(18*scale)), scene, font=ImageFont.truetype("msyhbd.ttc", round(15*scale)),
                              fill="gold", anchor="mm")
                    draw.text((x, round(39*scale)), f"{coords[0]}   {coords[1]}", font=ImageFont.truetype("msyh.ttc", round(13*scale)),
                              fill="white", anchor="mm")
                    view = ReturnVision(np.array(image)[:, :, ::-1])
                    self.assertEqual(view.position(), (scene, coords))

    def testPanelScales(self):
        for factor in (0.8, 1, 1.25, 1.5, 2):
            with self.subTest(scale=factor):
                image = np.zeros((720, 1280, 3), np.uint8)
                row = form(factor)
                h, w = row.shape[:2]
                image[315:315+h, 1280-w:] = row
                view = ReturnVision(image)
                panel = view.panel()
                self.assertIsNotNone(panel)
                for field, x in zip((panel.xField, panel.yField, panel.move), (49, 81, 118)):
                    self.assertAlmostEqual(field.point()[0], 1280-w+x*factor, delta=3)
                self.assertIsNone(view.entry())

    def testWrongButtonAndDuplicate(self):
        image = np.zeros((720, 1280, 3), np.uint8)
        image[300:336, -160:] = form(label="取消")
        self.assertIsNone(ReturnVision(image).panel())
        image[300:336, -160:] = image[450:486, -160:] = form()
        with self.assertRaises(Uncertain):
            ReturnVision(image).panel()

    def testFilledForm(self):
        for coords in ((107, 109), (82, 53)):
            with self.subTest(coords=coords):
                image = np.zeros((720, 1280, 3), np.uint8)
                image[300:336, 910:1070] = form(filled=True, coords=coords)
                view = ReturnVision(image)
                panel = view.panel()
                self.assertIn("坐标栏", view.expanded)
                self.assertIsNotNone(panel)
                self.assertTrue(view.verifyFields(panel, coords))
                self.assertFalse(view.verifyFields(panel, coords[::-1]))

    def testDuplicateAcrossSearchRegions(self):
        image = np.zeros((720, 1280, 3), np.uint8)
        image[300:336, -160:] = image[450:486, 910:1070] = form()
        with self.assertRaises(Uncertain):
            ReturnVision(image).panel()


if __name__ == "__main__":
    unittest.main()
