import unittest
from workspace.hint_alpha.replay_advice import current_advice, advice_history, discard_text


class ReplayAdviceTests(unittest.TestCase):
    def test_hand_status_separates_raw_boxes_from_confirmed_hand(self):
        from workspace.hint_alpha.replay_advice import hand_status
        raw = dict(hand_identities=11, hand_boxes=17, hand_unknown=6)
        snapshot = dict(hand_trusted=True, own_hand=["M1"] * 3 + ["P2"] * 3 +
                        ["S3"] * 3 + ["M4"] * 3 + ["P5"] * 3 + ["S6"] * 2)
        self.assertEqual(hand_status(snapshot, raw), "手牌已确认 17 张 · 初识别 11/17")
        snapshot["hand_trusted"] = False
        self.assertEqual(hand_status(snapshot, raw), "手牌待确认 · 初识别 11/17")
        snapshot["own_hand"][0] = None
        self.assertEqual(hand_status(snapshot, raw), "手牌未认出 1 张 · 初识别 11/17")
        snapshot["own_hand"][1] = "UNKNOWN"
        self.assertEqual(hand_status(snapshot, raw), "手牌未认出 2 张 · 初识别 11/17")
        self.assertEqual(hand_status({}, raw), "手牌待确认 · 初识别 11/17")
        self.assertEqual(hand_status({}, dict(hand_boxes=0, hand_identities=0)),
                         "手牌未定位")

    def test_priority_first_keeps_ties_context_and_alternatives(self):
        from workspace.hint_alpha.replay_advice import advice_lines, recommendation_parts
        level, body = advice_lines("3.20 秒  |  并列 一筒、九条 | 打后 1 向听 · 理论进张 5 种 | 备选 中")
        self.assertEqual(level, "打后　1 向听")
        self.assertEqual(recommendation_parts(body),
                         ("并列首推  一筒、九条", "理论进张 5 种\n备选 中\n3.20 秒"))
        self.assertEqual(recommendation_parts("试用 优先打 中"), ("首推  中", "试用"))
        self.assertEqual(recommendation_parts("可打 中、发"), ("可打  中、发", ""))
        self.assertEqual(recommendation_parts("等待摸牌"), ("", "等待摸牌"))

    def test_preview_fits_canvas_without_changing_source(self):
        from workspace.hint_alpha.replay_advice import replay_preview
        try:
            from PIL import Image, ImageOps
        except ImportError:
            self.skipTest("Pillow unavailable")
        image = Image.new("RGB", (1398, 645), "navy")
        for size in ((480, 350), (800, 200), (1500, 800)):
            self.assertEqual(replay_preview(image, size).size, ImageOps.contain(image, size).size)
        self.assertEqual(image.size, (1398, 645))

    def setUp(self):
        self.row = dict(display_allowed=True, source_seconds=[0.1, 0.4],
                        hint=dict(allowed=True, phase="POST_DRAW", best_discards=[
                            dict(discard="S1", shanten=0), dict(discard="R", shanten=0)]))

    def test_chinese_ties_without_hand_number(self):
        self.assertEqual(current_advice(self.row, 0.4), "0.40 秒  |  可打 一条、中  ·  打后 0 向听")

    def test_never_carry_candidates_into_other_states(self):
        for phase in ("POST_DRAW_COMPLETE", "ACTION_PROMPT", "PRE_DRAW", None):
            row = dict(self.row, hint=dict(self.row["hint"], phase=phase))
            self.assertNotIn("可打", current_advice(row, 2))
        for row in (dict(self.row, display_allowed=False), dict(self.row, possible_action_pair=True),
                    dict(self.row, hint=dict(self.row["hint"], allowed=False))):
            self.assertFalse(discard_text(row))
            self.assertIn("未生成", advice_history([row]))

    def test_group_only_adjacent_equal_hands(self):
        second = dict(self.row, source_seconds=[0.8])
        changed = dict(second, snapshot={"own_hand": ["P1"]})
        history = advice_history([self.row, second, {}, second, changed])
        self.assertIn("4 个采样窗口，合并为 3 段", history)
        self.assertIn("0.40–0.80 秒", history)

    def test_order_and_duplicates_without_round_number(self):
        from workspace.hint_alpha.video_test import build_video_timeline
        hand = ["S5", "M1", "G", "M1"]
        rows = [dict(source_seconds=[i], snapshot=dict(hand_trusted=True, own_hand=h))
                for i, h in enumerate((hand, sorted(hand), hand[:-1], hand))]
        events = build_video_timeline(rows, [], {})["events"]
        self.assertEqual([e["details"]["tiles"] for e in events], [hand, hand[:-1], hand])

    def test_stable_shanten_row(self):
        from workspace.hint_alpha.replay_advice import advice_lines, advice_segments
        _, segments = advice_segments([self.row])
        self.assertEqual(advice_lines(segments[0][1]), ("打后　0 向听", "可打 一条、中"))
        self.assertEqual(advice_lines("试用 2向听 | 有效牌 中×1"), ("当前　2 向听", "试用 有效牌 中×1"))
        self.assertEqual(advice_lines("可考虑 中(向听1,活2) 发(向听1,活1)")[0], "打后　1 向听")
        self.assertEqual(advice_lines("可考虑 中(向听2) 发(向听1)")[0], "向听　—")
        self.assertEqual(advice_lines("等待牌面确认")[0], "向听　—")
        self.assertEqual(advice_lines("并列 中、发  |  打后 2 向听 · 理论进张 9 种  |  备选 一条"),
                         ("打后　2 向听", "并列 中、发\n理论进张 9 种\n备选 一条"))

    def test_history_saves_first_picture_and_breaks_at_blocked_rows(self):
        from workspace.hint_alpha.replay_advice import ReplaySegments
        from io import BytesIO
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Pillow not installed")
        h = ReplaySegments()
        red = Image.new("RGB", (320, 180), "red")
        blue = Image.new("RGB", (320, 180), "blue")
        h.observe(self.row, red)
        h.observe(dict(self.row, source_seconds=[.8]), blue)
        h.observe(dict(self.row, display_allowed=False), red)
        h.observe(dict(self.row, source_seconds=[1.2]), blue)
        self.assertEqual(h.windows, 3)
        self.assertEqual([t for t,_ in h.entries()], ["0.40–0.80 秒", "1.20 秒"])
        self.assertGreater(Image.open(BytesIO(h.previews[0])).getpixel((0,0))[0], 240)
        self.assertGreater(Image.open(BytesIO(h.previews[1])).getpixel((0,0))[2], 240)
        limited = ReplaySegments(budget=1)
        limited.observe(self.row, red)
        self.assertFalse(limited.previews)
        self.assertEqual(len(limited.entries()), 1)
