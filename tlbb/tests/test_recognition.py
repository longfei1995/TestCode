"""真实 ONNX 模型与仓库模板的合成画面验证，不访问屏幕。"""
from pathlib import Path
import sys
import unittest

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from return_vision import ReturnVision, template, kTemplates


class RecognitionTest(unittest.TestCase):
    def testSyntheticScreens(self):
        for w, h, scale in ((1024, 768, 1), (1280, 720, 1.25), (1920, 1080, 1.5)):
            for scene in ("雪原", "苗人洞", "地府"):
                with self.subTest(size=(w, h), scene=scene):
                    image = np.zeros((h, w, 3), np.uint8)
                    name = cv2.resize(template(kTemplates[scene]), None, fx=scale, fy=scale)
                    image[24:24+len(name), w-180:w-180+name.shape[1]] = name
                    cv2.putText(image, "(107,109)", (w-180, 100), cv2.FONT_HERSHEY_SIMPLEX,
                                0.55*scale, (255, 255, 255), 1, cv2.LINE_AA)
                    self.assertEqual(ReturnVision(image).position(), (scene, (107, 109)))

    def testFilledForm(self):
        image = np.zeros((720, 1280, 3), np.uint8)
        image[300:322, 900:1036] = template(kTemplates["坐标栏"])
        for x, t in ((933, "107"), (964, "109")):
            cv2.putText(image, t, (x, 315), cv2.FONT_HERSHEY_SIMPLEX,
                        0.38, (255, 255, 255), 1, cv2.LINE_AA)
        view = ReturnVision(image)
        panel = view.panel()
        self.assertTrue(view.verifyFields(panel, (107, 109)))
        self.assertFalse(view.verifyFields(panel, (109, 107)))


if __name__ == "__main__":
    unittest.main()
