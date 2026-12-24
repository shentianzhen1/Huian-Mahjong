import unittest

from huian import (HuContext, HuianEnvironment, HuianGameState, HuianRules,
                   HuianRulesAdapter, RulesConfig, UnknownRuleError, DeadLoopError)
from huian._legacy import env


HAND = ["M1", "M2", "M4", "M5", "M7", "M8", "P1", "P2",
        "P4", "S1", "S2", "S4", "E", "E", "E", "N"]

YOUJIN_READY = [
    "M1", "M2", "M3",
    "M4", "M5", "M6",
    "P1", "P2", "P3",
    "S1", "S2", "S3",
    "E", "E", "E",
    "P9",
]


def scenario(phase="AFTER_DISCARD", hand=None, discard="M3"):
    state = HuianGameState(phase=phase, gold_tile="P9", special_states=["NORMAL", "NORMAL"])
    state.hands[0] = list(HAND if hand is None else hand)
    state.reserved_tiles = ["P9"]  # Explicit fixture accounting, not an opening rule.
    if phase == "AFTER_DISCARD":
        state.discards[1] = [discard]
        state.pending_discard = dict(player=1, tile=discard, river_index=0)
    remaining = env.full_wall()
    for tile in state.physical_tiles():
        remaining.remove(tile)
    for tile in remaining.copy():
        if tile in env.BASE_TILES and tile != "P9" and len(state.hands[1]) < 16:
            state.hands[1].append(tile)
            remaining.remove(tile)
    state.wall = remaining
    return state



def rob_kong_scenario():
    """A has an M3 PENG plus the fourth M3; B is waiting on that M3."""
    state = HuianGameState(
        phase="AFTER_DRAW", gold_tile="P9",
        special_states=["NORMAL", "NORMAL"], current_player=0,
    )
    state.hands[0] = [
        "M3", "M7", "M8", "M9",
        "P4", "P5", "P6", "P7", "P8",
        "S4", "S5", "S6", "W", "R",
    ]
    state.melds[0] = [env.Meld("PENG", ["M3"] * 3, 1)]
    state.hands[1] = [
        "M1", "M2", "M4", "M5", "M6",
        "P1", "P2", "P3",
        "S1", "S2", "S3",
        "E", "E", "E", "N", "N",
    ]
    state.reserved_tiles = ["P9"]
    remaining = env.full_wall()
    for tile in state.physical_tiles():
        remaining.remove(tile)
    state.wall = remaining
    return state

def youjin_offer_scenario(response_hand=None):
    """17-tile action node with exactly one known single-Youjin entry discard."""
    state = HuianGameState(
        phase="AFTER_DRAW", gold_tile="P9",
        special_states=["NORMAL", "NORMAL"],
    )
    state.hands[0] = YOUJIN_READY + ["N"]
    state.hands[1] = list(response_hand or [
        "P4", "P4", "P5", "P5", "P6", "P6",
        "S4", "S4", "S5", "S5", "S6", "S6",
        "W", "W", "R", "R",
    ])
    state.reserved_tiles = ["P9"]
    state.last_action = env.Action(
        0, env.ActionType.PASS_QIANGJIN,
        metadata={"window": "current_only"},
    ).to_dict()
    remaining = env.full_wall()
    for tile in state.physical_tiles():
        remaining.remove(tile)
    state.wall = remaining
    return state


def game(state, experimental=False, **kwargs):
    adapter = HuianRulesAdapter(HuianRules(RulesConfig(experimental_no_rob_kong=experimental)))
    result = HuianEnvironment(adapter, **kwargs)
    result.set_state(state)
    return result


def choose(instance, kind):
    return next(a for a in instance.action_report().known_actions if a.type == kind)


def single_youjin_progression_instance():
    instance = game(youjin_offer_scenario())
    offer = next(
        action for action in instance.legal_actions()
        if action.type == env.ActionType.YOUJIN
    )
    instance.step(offer)
    complete_youjin_response_miss(instance)
    return instance


def youjin_stage_success_with_peng():
    """Single-You own progression node with one exposed honor Peng."""
    state = HuianGameState(
        phase="YOUJIN_STAGE_SUCCESS",
        gold_tile="P9",
        special_states=["YOUJIN", "NORMAL"],
        current_player=0,
    )
    state.hands[0] = [
        "M1", "M2", "M3",
        "M4", "M5", "M6",
        "P1", "P2", "P3",
        "S1", "S2", "S3",
        "P9",
    ]
    state.melds[0] = [env.Meld("PENG", ["E"] * 3, 1)]
    state.discards[1] = ["N"]
    state.last_action = env.Action(
        1, env.ActionType.DISCARD, tile="N",
        metadata={
            "youjin_response_discard": True,
            "stage": "YOUJIN",
            "declined_self_hu": False,
        },
    ).to_dict()
    state.reserved_tiles = ["P9"]
    remaining = env.full_wall()
    for tile in state.physical_tiles():
        remaining.remove(tile)
    for tile in remaining.copy():
        if (tile in env.BASE_TILES and tile not in ("P9", "E")
                and len(state.hands[1]) < 16):
            state.hands[1].append(tile)
            remaining.remove(tile)
    state.wall = remaining
    return state


def complete_youjin_response_miss(instance):
    """Draw the one response tile, then perform the mandatory discard."""
    draw = next(
        a for a in instance.legal_actions()
        if a.type == env.ActionType.DRAW
    )
    after_draw, _ = instance.step(draw)
    if after_draw.phase != "YOUJIN_RESPONSE_AFTER_DRAW":
        raise AssertionError("expected Youjin response-after-draw phase")
    discards = [
        a for a in instance.legal_actions()
        if a.type == env.ActionType.DISCARD
    ]
    if not discards:
        raise AssertionError("fixture unexpectedly produced a response Hu")
    return instance.step(discards[0])


class EnvironmentTests(unittest.TestCase):
    def test_robbed_added_kong_is_cancelled_and_settles_as_x2_hu(self):
        instance = game(rob_kong_scenario())
        add_kong = next(
            action for action in instance.action_report().known_actions
            if action.type == env.ActionType.ADD_KONG and action.tile == "M3"
        )
        window, _ = instance.step(add_kong)
        self.assertEqual(window.phase, "ROB_KONG_WINDOW")
        self.assertEqual(window.melds[0][0].kind, "PENG")
        self.assertEqual(window.hands[0].count("M3"), 1)

        rob = next(
            action for action in instance.action_report().known_actions
            if action.type == env.ActionType.ROB_KONG_HU
        )
        declared, _ = instance.step(rob)
        self.assertEqual(declared.phase, "ROB_KONG_HU_DECLARED")
        self.assertEqual(declared.melds[0][0].kind, "PENG")
        self.assertEqual(declared.hands[0].count("M3"), 1)

        terminal, event = instance.finalize_ordinary_outcome(
            current_dealer_base=10
        )
        metadata = event["action"]["metadata"]
        self.assertEqual(terminal.terminal_reason, "AUTO_ZIMO")
        self.assertEqual(metadata["multiplier"], 2)
        self.assertEqual(metadata["hu_declaration"]["source"], "rob_kong")
        self.assertEqual(metadata["winner_fan"], 2)
        self.assertEqual(terminal.rewards, [-24, 24])
        self.assertEqual(terminal.melds[0][0].kind, "PENG")
        self.assertEqual(terminal.hands[0].count("M3"), 1)
        self.assertIsNone(terminal.pending_kong)
        self.assertFalse(any(
            component["category"] == "kong"
            for component in metadata["fan_components"]
        ))


    def test_observed_rob_kong_outcome_uses_zimo_and_cancels_pending_kong(self):
        instance = game(rob_kong_scenario())
        add_kong = next(
            action for action in instance.action_report().known_actions
            if action.type == env.ActionType.ADD_KONG and action.tile == "M3"
        )
        instance.step(add_kong)
        rob = next(
            action for action in instance.action_report().known_actions
            if action.type == env.ActionType.ROB_KONG_HU
        )
        instance.step(rob)

        terminal, event = instance.finalize_observed_outcome(
            winner=1,
            current_dealer_base=10,
            winner_fan=2,
            win_type="ZIMO",
        )
        metadata = event["action"]["metadata"]
        self.assertEqual(terminal.terminal_reason, "OBSERVED_ZIMO")
        self.assertEqual(terminal.rewards, [-24, 24])
        self.assertEqual(metadata["multiplier"], 2)
        self.assertEqual(metadata["hu_declaration"]["source"], "rob_kong")
        self.assertEqual(terminal.melds[0][0].kind, "PENG")
        self.assertEqual(terminal.hands[0].count("M3"), 1)
        self.assertIsNone(terminal.pending_kong)


    def test_single_youjin_offer_coexists_with_same_ordinary_discard(self):
        instance = game(youjin_offer_scenario())
        actions = instance.legal_actions()
        offer = next(a for a in actions if a.type == env.ActionType.YOUJIN)
        self.assertEqual(offer.tile, "N")
        self.assertEqual(offer.metadata, {
            "stage": "YOUJIN",
            "optional": True,
            "entry_rule": "complete_melds_plus_one_roaming_gold",
        })
        self.assertIn(env.Action(0, env.ActionType.DISCARD, tile="N"), actions)

        # Choosing ordinary DISCARD is the confirmed decline path: no permanent
        # Youjin flag is created.
        declined = game(youjin_offer_scenario())
        after, _ = declined.step(env.Action(0, env.ActionType.DISCARD, tile="N"))
        self.assertEqual(after.special_states, ["NORMAL", "NORMAL"])
        self.assertEqual(after.phase, "AFTER_DISCARD")

    def test_single_youjin_response_miss_requires_discard_then_own_draw(self):
        instance = game(youjin_offer_scenario())
        offer = next(
            a for a in instance.legal_actions()
            if a.type == env.ActionType.YOUJIN
        )
        after, _ = instance.step(offer)
        self.assertEqual(after.special_states, ["YOUJIN", "NORMAL"])
        self.assertEqual(after.current_player, 1)
        self.assertEqual(after.phase, "YOUJIN_RESPONSE_DRAW")
        self.assertEqual(after.discards[0][-1], "N")
        self.assertIsNone(after.pending_discard)

        before_response_len = len(after.hands[1])
        draw = instance.legal_actions()[0]
        self.assertEqual(draw.type, env.ActionType.DRAW)
        after_draw, _ = instance.step(draw)
        self.assertEqual(after_draw.phase, "YOUJIN_RESPONSE_AFTER_DRAW")
        self.assertEqual(after_draw.current_player, 1)
        self.assertEqual(len(after_draw.hands[1]), before_response_len + 1)

        # A missed response cannot advance directly: opponent must discard one.
        response_discards = instance.legal_actions()
        self.assertTrue(response_discards)
        self.assertTrue(all(
            action.type == env.ActionType.DISCARD
            and action.metadata.get("youjin_response_discard") is True
            for action in response_discards
        ))
        chosen = response_discards[0]
        resolved, _ = instance.step(chosen)
        self.assertEqual(resolved.phase, "YOUJIN_STAGE_SUCCESS")
        self.assertEqual(resolved.current_player, 0)
        self.assertEqual(resolved.special_states, ["YOUJIN", "NORMAL"])
        self.assertEqual(len(resolved.hands[1]), before_response_len)
        self.assertEqual(resolved.discards[1][-1], chosen.tile)
        self.assertIsNone(resolved.pending_discard)

        # Only after the mandatory response discard does the Youjin player draw.
        report = instance.action_report()
        self.assertEqual(len(report.known_actions), 1)
        self.assertEqual(report.known_actions[0].type, env.ActionType.DRAW)
        self.assertEqual(report.known_actions[0].metadata, {
            "source": "wall_head",
            "youjin_progression": "YOUJIN",
        })

    def test_single_youjin_unrelated_own_draw_settles_current_stage(self):
        state = youjin_offer_scenario()
        instance = game(state)
        offer = next(a for a in instance.legal_actions()
                     if a.type == env.ActionType.YOUJIN)
        instance.step(offer)
        complete_youjin_response_miss(instance)

        # Force an unrelated non-gold draw for the Youjin player.
        candidate = "N"
        index = instance.state.wall.index(candidate)
        mutable = instance.state
        mutable.wall[0], mutable.wall[index] = mutable.wall[index], mutable.wall[0]
        instance.set_state(mutable)

        after, _ = instance.step(instance.legal_actions()[0])
        self.assertEqual(after.phase, "YOUJIN_SETTLEMENT_READY")
        self.assertEqual(after.special_states, ["YOUJIN", "NORMAL"])
        self.assertEqual(after.current_player, 0)
        self.assertEqual(instance.action_report().unresolved,
                         ("youjin_settlement_context",))

        terminal, event = instance.finalize_youjin_outcome(
            current_dealer_base=30
        )
        self.assertTrue(terminal.terminal)
        self.assertEqual(terminal.terminal_reason, "AUTO_YOUJIN")
        self.assertEqual(terminal.rewards, [132, -132])
        metadata = event["action"]["metadata"]
        self.assertEqual(metadata["winner_fan"], 3)
        self.assertEqual(metadata["multiplier"], 4)
        self.assertEqual(metadata["source"], "automatic_youjin_fan")
        self.assertEqual(
            sorted((item["category"], item["fan"])
                   for item in metadata["fan_components"]),
            [("concealed_triplet", 2), ("gold", 1)],
        )

    def test_single_youjin_direct_gold_draw_offers_optional_double_you(self):
        instance = game(youjin_offer_scenario())
        offer = next(a for a in instance.legal_actions()
                     if a.type == env.ActionType.YOUJIN)
        instance.step(offer)
        complete_youjin_response_miss(instance)

        mutable = instance.state
        index = mutable.wall.index("P9")
        mutable.wall[0], mutable.wall[index] = mutable.wall[index], mutable.wall[0]
        instance.set_state(mutable)

        after, _ = instance.step(instance.legal_actions()[0])
        self.assertEqual(after.phase, "YOUJIN_UPGRADE_CHOICE")
        report = instance.action_report()
        kinds = {action.type for action in report.known_actions}
        self.assertEqual(kinds, {env.ActionType.DOUBLE_YOU, env.ActionType.PASS})

        # Upgrade is optional. PASS settles the current single-You stage.
        declined = instance.clone()
        pass_action = next(a for a in declined.legal_actions()
                           if a.type == env.ActionType.PASS)
        settled, _ = declined.step(pass_action)
        self.assertEqual(settled.phase, "YOUJIN_SETTLEMENT_READY")
        self.assertEqual(settled.special_states, ["YOUJIN", "NORMAL"])

        # Choosing the upgrade discards one gold and starts Double-You response.
        upgrade = next(a for a in instance.legal_actions()
                       if a.type == env.ActionType.DOUBLE_YOU)
        before_gold = instance.state.hands[0].count("P9")
        upgraded, _ = instance.step(upgrade)
        self.assertEqual(upgraded.phase, "YOUJIN_RESPONSE_DRAW")
        self.assertEqual(upgraded.special_states, ["DOUBLE_YOU", "NORMAL"])
        self.assertEqual(upgraded.current_player, 1)
        self.assertEqual(upgraded.hands[0].count("P9"), before_gold - 1)
        self.assertEqual(upgraded.discards[0][-1], "P9")
        self.assertIsNone(upgraded.pending_discard)

    def test_youjin_progression_flower_chain_replaces_until_nonflower_before_kong_choice(self):
        instance = single_youjin_progression_instance()
        mutable = instance.state

        # Head draw F1; tail replacements F2 then E. Final E makes EEEE.
        head_index = mutable.wall.index("F1")
        mutable.wall[0], mutable.wall[head_index] = (
            mutable.wall[head_index], mutable.wall[0]
        )
        tail_flower_index = mutable.wall.index("F2")
        mutable.wall[-1], mutable.wall[tail_flower_index] = (
            mutable.wall[tail_flower_index], mutable.wall[-1]
        )
        final_index = mutable.wall.index("E")
        mutable.wall[-2], mutable.wall[final_index] = (
            mutable.wall[final_index], mutable.wall[-2]
        )
        instance.set_state(mutable)

        after, event = instance.step(instance.legal_actions()[0])
        self.assertEqual(after.phase, "YOUJIN_KONG_CHOICE")
        self.assertEqual(after.special_states, ["YOUJIN", "NORMAL"])
        self.assertIn("F1", after.flowers[0])
        self.assertIn("F2", after.flowers[0])
        self.assertEqual(event["action"]["metadata"]["drawn_tile"], "F1")
        self.assertEqual(event["action"]["metadata"]["effective_drawn_tile"], "E")
        self.assertTrue(any(
            action.type == env.ActionType.AN_GANG and action.tile == "E"
            for action in instance.legal_actions()
        ))

    def test_youjin_declining_kong_preserves_previous_progression_logic(self):
        instance = single_youjin_progression_instance()
        mutable = instance.state
        index = mutable.wall.index("E")
        mutable.wall[0], mutable.wall[index] = mutable.wall[index], mutable.wall[0]
        instance.set_state(mutable)

        after, _ = instance.step(instance.legal_actions()[0])
        self.assertEqual(after.phase, "YOUJIN_KONG_CHOICE")
        decline = next(
            action for action in instance.legal_actions()
            if action.type == env.ActionType.PASS
            and action.metadata.get("youjin_kong_decline")
        )
        settled, _ = instance.step(decline)
        self.assertEqual(settled.phase, "YOUJIN_SETTLEMENT_READY")
        self.assertEqual(settled.special_states, ["YOUJIN", "NORMAL"])

    def test_youjin_concealed_kong_tail_ordinary_tile_discards_and_keeps_stage(self):
        instance = single_youjin_progression_instance()
        mutable = instance.state
        index = mutable.wall.index("E")
        mutable.wall[0], mutable.wall[index] = mutable.wall[index], mutable.wall[0]
        instance.set_state(mutable)
        instance.step(instance.legal_actions()[0])

        an_gang = next(
            action for action in instance.legal_actions()
            if action.type == env.ActionType.AN_GANG and action.tile == "E"
        )
        after_kong, _ = instance.step(an_gang)
        self.assertEqual(after_kong.phase, "AFTER_AN_GANG")
        self.assertEqual(after_kong.special_states, ["YOUJIN", "NORMAL"])

        mutable = instance.state
        index = mutable.wall.index("N")
        mutable.wall[-1], mutable.wall[index] = mutable.wall[index], mutable.wall[-1]
        instance.set_state(mutable)

        tail_draw = instance.legal_actions()[0]
        self.assertEqual(tail_draw.metadata["source"], "wall_tail")
        after_tail, event = instance.step(tail_draw)
        self.assertEqual(after_tail.phase, "YOUJIN_KONG_AFTER_DRAW")
        self.assertEqual(event["action"]["metadata"]["drawn_tile"], "N")

        report = instance.action_report()
        self.assertTrue(report.known_actions)
        self.assertTrue(all(
            action.type == env.ActionType.DISCARD
            for action in report.known_actions
        ))
        discard_n = next(
            action for action in report.known_actions if action.tile == "N"
        )
        continued, _ = instance.step(discard_n)
        self.assertEqual(continued.phase, "YOUJIN_RESPONSE_DRAW")
        self.assertEqual(continued.special_states, ["YOUJIN", "NORMAL"])
        self.assertEqual(continued.current_player, 1)
        self.assertEqual(continued.discards[0][-1], "N")
        self.assertIsNone(continued.pending_discard)

    def test_youjin_concealed_kong_tail_gold_can_upgrade(self):
        instance = single_youjin_progression_instance()
        mutable = instance.state
        index = mutable.wall.index("E")
        mutable.wall[0], mutable.wall[index] = mutable.wall[index], mutable.wall[0]
        instance.set_state(mutable)
        instance.step(instance.legal_actions()[0])
        instance.step(next(
            action for action in instance.legal_actions()
            if action.type == env.ActionType.AN_GANG and action.tile == "E"
        ))

        mutable = instance.state
        index = mutable.wall.index("P9")
        mutable.wall[-1], mutable.wall[index] = mutable.wall[index], mutable.wall[-1]
        instance.set_state(mutable)
        instance.step(instance.legal_actions()[0])

        self.assertEqual(instance.state.phase, "YOUJIN_KONG_AFTER_DRAW")
        upgrade = next(
            action for action in instance.legal_actions()
            if action.type == env.ActionType.DOUBLE_YOU
        )
        upgraded, _ = instance.step(upgrade)
        self.assertEqual(upgraded.phase, "YOUJIN_RESPONSE_DRAW")
        self.assertEqual(upgraded.special_states, ["DOUBLE_YOU", "NORMAL"])

    def test_youjin_kong_tail_real_hu_offers_selfdraw_or_current_stage_settlement(self):
        instance = single_youjin_progression_instance()
        mutable = instance.state
        index = mutable.wall.index("E")
        mutable.wall[0], mutable.wall[index] = mutable.wall[index], mutable.wall[0]
        instance.set_state(mutable)
        instance.step(instance.legal_actions()[0])
        instance.step(next(
            action for action in instance.legal_actions()
            if action.type == env.ActionType.AN_GANG and action.tile == "E"
        ))

        # M1 forms a genuine alternative ordinary Hu:
        # pair M1-M1, M2-M3-GOLD, M4-M5-M6, P123, S123.
        mutable = instance.state
        index = mutable.wall.index("M1")
        mutable.wall[-1], mutable.wall[index] = mutable.wall[index], mutable.wall[-1]
        instance.set_state(mutable)
        instance.step(instance.legal_actions()[0])

        actions = instance.legal_actions()
        hu = next(action for action in actions if action.type == env.ActionType.HU)
        special = next(
            action for action in actions
            if action.type == env.ActionType.PASS
            and action.metadata.get("youjin_kong_tail_settle")
        )
        self.assertEqual(hu.metadata["win_source"], "kong_tail_draw")
        self.assertEqual(hu.metadata["kong_kind"], "AN_GANG")

        ordinary = instance.clone()
        declared, _ = ordinary.step(hu)
        self.assertEqual(declared.phase, "HU_DECLARED")
        self.assertEqual(declared.pending_hu["source"], "kong_tail_draw")
        self.assertIn("GANG_HU_SCORING_UNKNOWN",
                      ordinary.action_report().unresolved)

        settled, _ = instance.step(special)
        self.assertEqual(settled.phase, "YOUJIN_SETTLEMENT_READY")
        terminal, event = instance.finalize_youjin_outcome(
            current_dealer_base=30
        )
        self.assertEqual(terminal.terminal_reason, "AUTO_YOUJIN")
        # Honor concealed Kong 4 + Jin 1 = 5 fan; Kong fan remains additive.
        self.assertEqual(event["action"]["metadata"]["winner_fan"], 5)
        self.assertEqual(terminal.rewards, [140, -140])

    def test_youjin_added_kong_keeps_rob_window_then_tail_draw(self):
        state = youjin_stage_success_with_peng()
        instance = game(state)

        mutable = instance.state
        index = mutable.wall.index("E")
        mutable.wall[0], mutable.wall[index] = mutable.wall[index], mutable.wall[0]
        instance.set_state(mutable)
        after, _ = instance.step(instance.legal_actions()[0])
        self.assertEqual(after.phase, "YOUJIN_KONG_CHOICE")

        add_kong = next(
            action for action in instance.legal_actions()
            if action.type == env.ActionType.ADD_KONG and action.tile == "E"
        )
        rob_window, _ = instance.step(add_kong)
        self.assertEqual(rob_window.phase, "ROB_KONG_WINDOW")
        self.assertEqual(rob_window.special_states, ["YOUJIN", "NORMAL"])
        pass_rob = next(
            action for action in instance.action_report().known_actions
            if action.type == env.ActionType.PASS
        )
        completed, _ = instance.step(pass_rob)
        self.assertEqual(completed.phase, "AFTER_ADDED_GANG")
        self.assertEqual(completed.current_player, 0)
        self.assertEqual(completed.melds[0][0].kind, "ADDED_GANG")

        tail = instance.legal_actions()[0]
        self.assertEqual(tail.metadata["source"], "wall_tail")
        self.assertEqual(tail.metadata["kong_kind"], "ADDED_GANG")

    def test_double_you_response_miss_discards_and_never_accumulates_extra_tiles(self):
        instance = game(youjin_offer_scenario())
        offer = next(
            a for a in instance.legal_actions()
            if a.type == env.ActionType.YOUJIN
        )
        instance.step(offer)
        complete_youjin_response_miss(instance)

        # Force the Youjin player's progression draw to be gold and upgrade.
        mutable = instance.state
        index = mutable.wall.index("P9")
        mutable.wall[0], mutable.wall[index] = mutable.wall[index], mutable.wall[0]
        instance.set_state(mutable)
        instance.step(instance.legal_actions()[0])
        upgrade = next(
            a for a in instance.legal_actions()
            if a.type == env.ActionType.DOUBLE_YOU
        )
        instance.step(upgrade)

        before = len(instance.state.hands[1])
        draw = instance.legal_actions()[0]
        after_draw, _ = instance.step(draw)
        self.assertEqual(after_draw.phase, "YOUJIN_RESPONSE_AFTER_DRAW")
        self.assertEqual(len(after_draw.hands[1]), before + 1)

        response_discards = instance.legal_actions()
        self.assertTrue(response_discards)
        self.assertTrue(all(a.type == env.ActionType.DISCARD for a in response_discards))
        after_discard, _ = instance.step(response_discards[0])
        self.assertEqual(len(after_discard.hands[1]), before)
        self.assertEqual(after_discard.phase, "YOUJIN_STAGE_SUCCESS")
        self.assertEqual(after_discard.current_player, 0)
        self.assertEqual(after_discard.special_states, ["DOUBLE_YOU", "NORMAL"])
        self.assertIsNone(after_discard.pending_discard)

    def test_triple_you_response_miss_discards_then_settles(self):
        state = HuianGameState(
            phase="YOUJIN_RESPONSE_DRAW",
            gold_tile="P9",
            special_states=["TRIPLE_YOU", "NORMAL"],
            current_player=1,
        )
        state.hands[0] = list(YOUJIN_READY)
        state.hands[1] = [
            "P4", "P4", "P5", "P5", "P6", "P6",
            "S4", "S4", "S5", "S5", "S6", "S6",
            "W", "W", "R", "R",
        ]
        state.reserved_tiles = ["P9"]
        remaining = env.full_wall()
        for tile in state.physical_tiles():
            remaining.remove(tile)
        state.wall = remaining

        instance = game(state)
        before = len(instance.state.hands[1])
        instance.step(instance.legal_actions()[0])
        discards = instance.legal_actions()
        self.assertTrue(discards)
        self.assertTrue(all(a.type == env.ActionType.DISCARD for a in discards))
        settled, _ = instance.step(discards[0])
        self.assertEqual(len(settled.hands[1]), before)
        self.assertEqual(settled.phase, "YOUJIN_SETTLEMENT_READY")
        self.assertEqual(settled.current_player, 0)
        self.assertEqual(settled.special_states, ["TRIPLE_YOU", "NORMAL"])

        terminal, event = instance.finalize_youjin_outcome(
            current_dealer_base=35
        )
        self.assertTrue(terminal.terminal)
        self.assertEqual(terminal.terminal_reason, "AUTO_TRIPLE_YOU")
        self.assertEqual(terminal.rewards, [608, -608])
        metadata = event["action"]["metadata"]
        self.assertEqual(metadata["winner_fan"], 3)
        self.assertEqual(metadata["multiplier"], 16)
        self.assertEqual(metadata["source"], "automatic_youjin_fan")

    def test_youjin_response_draw_can_self_hu_and_cancels_active_stage(self):
        response_tenpai = [
            "P4", "P5", "P6",
            "P4", "P5", "P6",
            "S4", "S5", "S6",
            "S4", "S5", "S6",
            "W", "W", "W",
            "N",
        ]
        state = youjin_offer_scenario(response_tenpai)
        n_index = state.wall.index("N")
        state.wall[0], state.wall[n_index] = state.wall[n_index], state.wall[0]
        instance = game(state)
        offer = next(
            a for a in instance.legal_actions()
            if a.type == env.ActionType.YOUJIN
        )
        instance.step(offer)
        instance.step(instance.legal_actions()[0])

        self.assertEqual(instance.state.phase, "YOUJIN_RESPONSE_AFTER_DRAW")
        report = instance.action_report()
        hu = next(a for a in report.known_actions if a.type == env.ActionType.HU)
        self.assertEqual(hu.tile, "N")
        self.assertTrue(hu.metadata["youjin_interception"])
        self.assertTrue(hu.metadata["optional"])
        self.assertEqual(report.unresolved, ())
        self.assertTrue(any(
            a.type == env.ActionType.DISCARD
            and a.metadata.get("declined_self_hu") is True
            for a in report.known_actions
        ))

        # Even with a legal self-Hu, the responder may deliberately decline it
        # and discard one tile to continue the Youjin chain.
        declined = instance.clone()
        discard = next(
            a for a in declined.legal_actions()
            if a.type == env.ActionType.DISCARD
        )
        after_decline, _ = declined.step(discard)
        self.assertEqual(after_decline.phase, "YOUJIN_STAGE_SUCCESS")
        self.assertEqual(after_decline.current_player, 0)
        self.assertEqual(after_decline.special_states, ["YOUJIN", "NORMAL"])
        self.assertIsNone(after_decline.pending_discard)

        declared, _ = instance.step(hu)
        self.assertEqual(declared.phase, "HU_DECLARED")
        self.assertEqual(declared.special_states, ["NORMAL", "NORMAL"])
        self.assertEqual(declared.current_player, 1)
        self.assertEqual(declared.pending_hu["source"], "self_draw")
        self.assertEqual(declared.pending_hu["winning_tile"], "N")

    def test_chi_transfers_river_tile_and_requires_discard(self):
        instance = game(scenario())
        self.assertIn(env.Action(0, env.ActionType.PASS), instance.legal_actions())
        before = sorted(instance.state.physical_tiles())
        state, event = instance.step(choose(instance, env.ActionType.CHI))
        self.assertEqual(state.discards[1], [])
        self.assertIsNone(state.pending_discard)
        self.assertEqual(state.melds[0][0].tiles, ["M1", "M2", "M3"])
        self.assertEqual(len(state.hands[0]), 14)
        self.assertEqual(state.phase, "AFTER_CHI")
        self.assertEqual(sorted(state.physical_tiles()), before)
        self.assertTrue(all(a.type == env.ActionType.DISCARD for a in instance.legal_actions()))
        after, _ = instance.step(instance.legal_actions()[0])
        self.assertEqual(after.phase, "AFTER_DISCARD")
        self.assertEqual(after.current_player, 1)
        self.assertEqual(len(after.hands[0]), 13)
        self.assertEqual(event["after_hash"], state.state_hash())

    def test_peng_transfers_only_latest_river_copy(self):
        # Move another physical E from wall into the earlier river position.
        # HAND has three E, so use a two-E hand to leave one spare copy.
        state = scenario(hand=HAND[:-2] + ["P6", "N"], discard="E")
        state.wall.remove("E")
        state.discards[1].insert(0, "E")
        state.pending_discard["river_index"] = 1
        instance = game(state)
        after, _ = instance.step(choose(instance, env.ActionType.PENG))
        self.assertEqual(after.discards[1], ["E"])
        self.assertEqual(after.melds[0][0].tiles, ["E"] * 3)
        self.assertEqual(after.phase, "AFTER_PENG")

    def test_ming_and_an_kong_tail_draw_explicit_experiment(self):
        for kind in (env.ActionType.MING_GANG, env.ActionType.AN_GANG):
            if kind == env.ActionType.MING_GANG:
                state = scenario(discard="E")
            else:
                state = scenario("AFTER_DRAW", HAND + ["E"])
            state.wall.remove("P8")
            state.wall.append("P8")
            instance = game(state, experimental=True)
            after, event = instance.step(choose(instance, kind))
            self.assertEqual(len(after.hands[0]), 13)
            self.assertEqual(after.phase, "AFTER_" + kind.value)
            self.assertTrue(event["rules_config"]["experimental_no_rob_kong"])
            action = instance.legal_actions()[0]
            self.assertEqual(action.metadata, {
                "source": "wall_tail", "kong_kind": kind.value
            })
            final, _ = instance.step(action)
            self.assertEqual(final.hands[0][-1], "P8")
            self.assertEqual(len(final.wall), len(state.wall) - 1)
            self.assertEqual(len(final.hands[0]), 14)
            self.assertEqual(final.phase, "AFTER_DRAW")
            self.assertEqual(final.last_action["metadata"]["source"], "wall_tail")
            self.assertEqual(final.last_action["metadata"]["kong_kind"], kind.value)
            self.assertEqual(final.last_action["metadata"]["drawn_tile"], "P8")
            self.assertTrue(HuContext.from_draw_metadata(final.last_action["metadata"]).is_gang_hu)

    def test_big_ming_gang_from_opponent_discard_is_confirmed_unrobbable(self):
        instance = game(scenario(discard="E"))
        report = instance.action_report()
        self.assertNotIn("rob_kong", report.unresolved)
        action = next(a for a in report.known_actions if a.type == env.ActionType.MING_GANG)
        after, _ = instance.step(action)
        self.assertEqual(after.phase, "AFTER_MING_GANG")

    def test_resolved_kong_tail_draw_needs_no_experimental_override(self):
        experimental = game(scenario(discard="E"), experimental=True)
        experimental.step(choose(experimental, env.ActionType.MING_GANG))
        # External verified scenario begins AFTER kong response resolution.
        instance = game(experimental.state)
        self.assertEqual(instance.legal_actions()[0].metadata, {
            "source": "wall_tail", "kong_kind": "MING_GANG"
        })
        instance.step(instance.legal_actions()[0])

    def test_tail_flower_runs_dealer_first_replacement_rounds(self):
        instance = game(scenario(discard="E"), experimental=True)
        instance.step(choose(instance, env.ActionType.MING_GANG))
        after, event = instance.step(instance.legal_actions()[0])  # Full-wall order ends with F8.
        self.assertEqual(after.phase, "AFTER_DRAW")
        self.assertFalse(any(tile in env.FLOWERS for hand in after.hands for tile in hand))
        self.assertIn("F8", after.flowers[0])
        self.assertEqual(len(after.hands[0]), 14)
        self.assertIn("flower_replacements", event)
        self.assertTrue(event["flower_replacements"])

    def test_head_flower_replaces_from_tail_and_audits_event(self):
        state = scenario("NEED_DRAW")
        flower_index = state.wall.index("F1")
        state.wall[0], state.wall[flower_index] = state.wall[flower_index], state.wall[0]
        normal_index = next(i for i, tile in enumerate(state.wall[:-1]) if tile == "M9")
        state.wall[-1], state.wall[normal_index] = state.wall[normal_index], state.wall[-1]
        instance = game(state)
        before_wall = len(state.wall)
        after, event = instance.step(instance.legal_actions()[0])
        self.assertEqual(after.phase, "AFTER_DRAW")
        self.assertEqual(after.flowers[0], ["F1"])
        self.assertEqual(after.hands[0][-1], "M9")
        self.assertEqual(len(after.wall), before_wall - 2)
        self.assertEqual(event["flower_replacements"][0]["player"], 0)
        self.assertEqual(event["flower_replacements"][0]["flowers"], ("F1",))
    def test_head_draw_and_wrong_source_rejected(self):
        instance = game(scenario("NEED_DRAW"))
        expected = instance.state.wall[0]
        before = instance.state.state_hash()
        with self.assertRaises(ValueError):
            instance.step(env.Action(0, env.ActionType.DRAW, metadata={"source": "wall_tail"}))
        self.assertEqual(instance.state.state_hash(), before)
        after, _ = instance.step(instance.legal_actions()[0])
        self.assertEqual(after.hands[0][-1], expected)

    def test_legacy_draw_source_alias_is_logged_canonically(self):
        instance = game(scenario("NEED_DRAW"))
        after, event = instance.step(
            env.Action(0, env.ActionType.DRAW, metadata={"source": "head"})
        )
        self.assertEqual(event["action"]["metadata"]["source"], "wall_head")
        self.assertEqual(event["action"]["metadata"]["drawn_tile"], after.hands[0][-1])

    def test_atomic_post_validation_failure(self):
        class Broken(HuianEnvironment):
            @staticmethod
            def _apply(state, action):
                HuianEnvironment._apply(state, action)
                state.wall.pop()  # Inject tile loss AFTER mutation.
        instance = Broken()
        instance.set_state(scenario("NEED_DRAW"))
        token = instance.checkpoint()
        before = instance.state.state_hash()
        with self.assertRaises(ValueError):
            instance.step(instance.legal_actions()[0])
        self.assertEqual(instance.state.state_hash(), before)
        self.assertEqual(instance.events, [])
        self.assertEqual(instance.rollback(token).state_hash(), before)

    def test_set_state_failure_preserves_existing_history(self):
        instance = game(scenario("NEED_DRAW"))
        instance.step(instance.legal_actions()[0])
        before, events = instance.state.state_hash(), instance.events
        invalid = instance.state
        invalid.wall.append("M1")
        with self.assertRaises(ValueError):
            instance.set_state(invalid)
        self.assertEqual(instance.state.state_hash(), before)
        self.assertEqual(instance.events, events)

    def test_missing_tile_bad_pending_and_hand_size_rejected(self):
        for mutate in (
            lambda s: s.wall.pop(),
            lambda s: s.pending_discard.update(tile="P9"),
            lambda s: s.pending_discard.update(player=0),
            lambda s: s.pending_discard.update(river_index=-1),
            lambda s: s.wall.append(s.hands[0].pop()),
            lambda s: s.special_states.clear(),
            lambda s: setattr(s, "pending_hu", {
                "winner": 0, "source": "self_draw", "winning_tile": "E",
                "kong_kind": None, "discard_player": None, "river_index": None,
            }),
        ):
            state = scenario()
            mutate(state)
            with self.assertRaises(ValueError):
                game(state)

    def test_gold_and_special_history_block_claims(self):
        for special in ("UNKNOWN", "YOUJIN", "DOUBLE_YOU", "TRIPLE_YOU"):
            state = scenario()
            state.special_states[1] = special
            instance = game(state)
            self.assertFalse(instance.action_report().known_actions)
            with self.assertRaises(UnknownRuleError):
                instance.legal_actions()

    def test_gold_in_acting_hand_blocks_without_using_wildcard_in_chi(self):
        state = scenario(hand=["P9"] + HAND[1:])
        instance = game(state)
        self.assertFalse(instance.action_report().known_actions)
        with self.assertRaises(UnknownRuleError):
            instance.legal_actions()

    def test_sanjindao_pass_keeps_ordinary_self_draw(self):
        hand = "M1 M3 M4 M6 P1 P3 S1 S2 S3 S4 S5 S6 E E P9 P9".split()
        for head_tile, reward in (("P9", 26), ("F1", 28)):
            with self.subTest(head_tile=head_tile):
                state = scenario("NEED_DRAW", hand)
                if head_tile == "F1":
                    state.wall.append(state.wall.pop(state.wall.index("P9")))
                state.wall.insert(0, state.wall.pop(state.wall.index(head_tile)))
                instance = game(state)
                instance.step(choose(instance, env.ActionType.DRAW))
                offered = choose(instance, env.ActionType.HU)
                self.assertEqual(offered.metadata["special"], "SANJINDAO")
                instance.step(choose(instance, env.ActionType.PASS_QIANGJIN))

                actions = instance.legal_actions()
                self.assertIn(env.ActionType.DISCARD, {a.type for a in actions})
                self.assertNotIn(env.ActionType.PASS_QIANGJIN, {a.type for a in actions})
                hu, = [a for a in actions if a.type == env.ActionType.HU]
                self.assertEqual(hu.metadata, {"win_source": "self_draw", "kong_kind": None})
                self.assertEqual(hu.tile, "P9")
                instance.step(hu)
                terminal, _ = instance.finalize_ordinary_outcome(current_dealer_base=10)
                self.assertEqual(terminal.rewards, [reward, -reward])

    def test_legacy_sanjindao_pass_replays_only_the_actual_draw(self):
        state = scenario("NEED_DRAW", ["P9"] * 2 + HAND[2:])
        state.wall.insert(0, state.wall.pop(state.wall.index("P9")))
        instance = game(state)
        instance.step(choose(instance, env.ActionType.DRAW))
        legacy = env.Action(0, env.ActionType.PASS_QIANGJIN, metadata={
            "window": "current_only", "declined": "SANJINDAO", "continue_play": True,
        })
        forged = env.Action.from_dict(legacy.to_dict())
        forged.metadata["draw_metadata"] = {"source": "wall_head", "drawn_tile": "E"}
        with self.assertRaisesRegex(ValueError, "Illegal action"):
            instance.step(forged)
        expected = choose(instance, env.ActionType.PASS_QIANGJIN)
        passed, _ = instance.step(legacy)
        self.assertEqual(passed.last_action, expected.to_dict())
        instance.step(choose(instance, env.ActionType.DISCARD))

    def test_sanjindao_pass_closes_current_prompt_but_later_draw_reopens(self):
        state = scenario("AFTER_DRAW", hand=["P9"] * 3 + HAND[2:])
        state.last_action = env.Action(
            0, env.ActionType.DRAW,
            metadata={"source": "wall_head", "drawn_tile": "P9"},
        ).to_dict()
        instance = game(state)
        report = instance.action_report()
        self.assertFalse(report.unresolved)
        self.assertEqual(report.known_actions[0].metadata.get("special"), "SANJINDAO")
        self.assertTrue(any(
            action.type == env.ActionType.PASS_QIANGJIN
            and action.metadata.get("continue_play")
            for action in report.known_actions
        ))

        # PASS closes this exact decision node; it must not immediately loop.
        instance.step(next(
            a for a in report.known_actions if a.type == env.ActionType.PASS_QIANGJIN
        ))
        self.assertFalse(any(
            a.metadata.get("special") == "SANJINDAO"
            for a in instance.action_report().known_actions
        ))

        # match_evidence_002/player clarification: a later own draw while the
        # same three golds remain can offer Sanjindao again.
        later_state = scenario("AFTER_DRAW", hand=["P9"] * 3 + HAND[2:])
        later_state.last_action = env.Action(
            0, env.ActionType.DRAW,
            metadata={"source": "wall_head", "drawn_tile": HAND[2]},
        ).to_dict()
        later = game(later_state).action_report()
        self.assertTrue(any(
            a.metadata.get("special") == "SANJINDAO"
            for a in later.known_actions
        ))

    def test_sanjindao_can_reopen_more_than_once_after_separate_passes(self):
        def later_report(draw_tile):
            state = scenario("AFTER_DRAW", hand=["P9"] * 3 + HAND[2:])
            state.last_action = env.Action(
                0, env.ActionType.DRAW,
                metadata={"source": "wall_head", "drawn_tile": draw_tile},
            ).to_dict()
            return game(state).action_report()

        first = later_report(HAND[2])
        self.assertTrue(any(
            a.metadata.get("special") == "SANJINDAO"
            for a in first.known_actions
        ))

        # A later, separate own-draw node is still eligible even though an
        # earlier Sanjindao prompt was passed. match_evidence_002 shows repeated
        # PASS nodes while the same three gold tiles remain visible.
        second = later_report(HAND[3])
        self.assertTrue(any(
            a.metadata.get("special") == "SANJINDAO"
            for a in second.known_actions
        ))

    def test_eight_flower_special_is_fixed_16_fan_without_extra_multiplier(self):
        state = scenario("AFTER_DRAW", hand=HAND + ["M9"])
        for flower in env.FLOWERS:
            state.wall.remove(flower)
            state.flowers[0].append(flower)
        state.last_action = env.Action(
            0, env.ActionType.DRAW,
            metadata={"source": "wall_head", "drawn_tile": "F8"},
        ).to_dict()
        instance = game(state)
        actions = instance.legal_actions()
        declare = next(
            a for a in actions if a.metadata.get("special") == "EIGHT_FLOWER_YOU"
        )
        self.assertEqual(declare.metadata["fixed_fan"], 16)
        self.assertEqual(declare.metadata["multiplier"], 1)
        self.assertTrue(declare.metadata["project_rule"])
        instance.step(declare)
        self.assertEqual(instance.state.phase, "EIGHT_FLOWER_YOU_DECLARED")
        terminal, event = instance.finalize_eight_flower_outcome(
            current_dealer_base=5)
        self.assertTrue(terminal.terminal)
        self.assertEqual(terminal.rewards, [21, -21])
        self.assertEqual(terminal.terminal_reason, "PROJECT_EIGHT_FLOWER_YOU")
        metadata = event["action"]["metadata"]
        self.assertEqual(metadata["winner_fan"], 16)
        self.assertEqual(metadata["fixed_fan"], 16)
        self.assertEqual(metadata["multiplier"], 1)
        self.assertEqual(metadata["fan_policy"], "FIXED_SPECIAL_FAN_NO_STACKING")
        self.assertEqual(metadata["evidence_status"], "WORKING")

    def test_eight_flower_special_rejects_ordinary_or_extra_fan_stacking(self):
        state = scenario("AFTER_DRAW", hand=HAND + ["M9"])
        for flower in env.FLOWERS:
            state.wall.remove(flower)
            state.flowers[0].append(flower)
        state.last_action = env.Action(
            0, env.ActionType.DRAW,
            metadata={"source": "wall_head", "drawn_tile": "F8"},
        ).to_dict()
        instance = game(state)
        declare = next(
            a for a in instance.legal_actions()
            if a.metadata.get("special") == "EIGHT_FLOWER_YOU"
        )
        instance.step(declare)
        for invalid_fan in (8, 24, 17):
            with self.subTest(invalid_fan=invalid_fan):
                with self.assertRaisesRegex(ValueError, "fixed at 16"):
                    instance.finalize_eight_flower_outcome(
                        current_dealer_base=5, winner_fan=invalid_fan
                    )

    def test_eight_flower_pass_closes_window_and_keeps_eight_flowers(self):
        state = scenario("AFTER_DRAW", hand=HAND + ["M9"])
        for flower in env.FLOWERS:
            state.wall.remove(flower)
            state.flowers[0].append(flower)
        state.last_action = env.Action(
            0, env.ActionType.DRAW,
            metadata={"source": "wall_head", "drawn_tile": "F8"},
        ).to_dict()
        instance = game(state)
        pass_action = next(
            a for a in instance.legal_actions()
            if a.type == env.ActionType.PASS_QIANGJIN
        )
        after, _ = instance.step(pass_action)
        self.assertEqual(len(after.flowers[0]), 8)
        self.assertTrue(all(
            a.type == env.ActionType.DISCARD for a in instance.legal_actions()
        ))

    def test_fifth_copy_rejected_even_when_total_remains_144(self):
        state = scenario()
        replacement = next(i for i, tile in enumerate(state.wall) if tile != "E")
        state.wall[replacement] = "E"
        self.assertEqual(len(state.physical_tiles()), 144)
        with self.assertRaises(ValueError):
            game(state)

    def test_ordinary_win_is_explicitly_blocked_pending_settlement(self):
        hand = ["M1", "M1", "M2", "M3", "M4", "M5", "M6", "M7",
                "P1", "P2", "P3", "S1", "S2", "S3", "E", "E", "E"]
        instance = game(scenario("AFTER_DRAW", hand))
        self.assertFalse(instance.action_report().known_actions)
        self.assertIn("win_declaration_and_settlement", instance.action_report().unresolved)

    def test_draw_hu_is_declared_then_observed_zimo_settles(self):
        complete = ["M1", "M1", "M2", "M3", "M4", "M5", "M6", "M7",
                    "P1", "P2", "P3", "S1", "S2", "S3", "E", "E", "E"]
        state = scenario("NEED_DRAW", complete[:-1])
        index = state.wall.index("E")
        state.wall[0], state.wall[index] = state.wall[index], state.wall[0]
        instance = game(state)
        instance.step(instance.legal_actions()[0])
        report = instance.action_report()
        hu = next(action for action in report.known_actions
                  if action.type == env.ActionType.HU)
        self.assertEqual(hu.tile, "E")
        self.assertEqual(hu.metadata, {"win_source": "self_draw", "kong_kind": None})
        self.assertIn("self_draw_decline", report.unresolved)
        declared, _ = instance.step(hu)
        self.assertEqual(declared.phase, "HU_DECLARED")
        self.assertEqual(declared.pending_hu, {
            "winner": 0, "source": "self_draw", "winning_tile": "E",
            "kong_kind": None, "discard_player": None, "river_index": None,
        })
        with self.assertRaises(UnknownRuleError):
            instance.legal_actions()
        terminal, event = instance.finalize_observed_outcome(
            winner=0, current_dealer_base=10, winner_fan=1, win_type="ZIMO"
        )
        self.assertTrue(terminal.terminal)
        self.assertIsNone(terminal.pending_hu)
        self.assertEqual(event["action"]["metadata"]["hu_declaration"]["source"],
                         "self_draw")

    def test_discard_hu_keeps_source_tile_in_river_until_observed_settlement(self):
        complete = ["M1", "M1", "M2", "M3", "M4", "M5", "M6", "M7",
                    "P1", "P2", "P3", "S1", "S2", "S3", "E", "E", "E"]
        instance = game(scenario("AFTER_DISCARD", complete[:-1], discard="E"))
        hu = next(action for action in instance.action_report().known_actions
                  if action.type == env.ActionType.HU)
        declared, _ = instance.step(hu)
        self.assertEqual(declared.phase, "HU_DECLARED")
        self.assertEqual(declared.discards[1], ["E"])
        self.assertIsNone(declared.pending_discard)
        self.assertEqual(declared.pending_hu["discard_player"], 1)
        self.assertEqual(declared.pending_hu["river_index"], 0)
        with self.assertRaises(ValueError):
            instance.finalize_observed_outcome(
                winner=0, current_dealer_base=10, winner_fan=1, win_type="ZIMO"
            )
        terminal, _ = instance.finalize_observed_outcome(
            winner=0, current_dealer_base=10, winner_fan=1, win_type="PINGHU"
        )
        self.assertEqual(terminal.rewards, [11, -11])

    def test_automatic_zimo_settlement_uses_fan_aggregator(self):
        complete = ["M1", "M1", "M2", "M3", "M4", "M5", "M6", "M7",
                    "P1", "P2", "P3", "S1", "S2", "S3", "E", "E", "E"]
        state = scenario("NEED_DRAW", complete[:-1])
        index = state.wall.index("E")
        state.wall[0], state.wall[index] = state.wall[index], state.wall[0]
        instance = game(state)
        instance.step(instance.legal_actions()[0])
        hu = next(action for action in instance.action_report().known_actions
                  if action.type == env.ActionType.HU)
        instance.step(hu)

        terminal, event = instance.finalize_ordinary_outcome(
            current_dealer_base=10)
        self.assertEqual(terminal.terminal_reason, "AUTO_ZIMO")
        self.assertEqual(terminal.rewards, [24, -24])
        metadata = event["action"]["metadata"]
        self.assertEqual(metadata["winner_fan"], 2)
        self.assertEqual(metadata["multiplier"], 2)
        self.assertEqual(metadata["source"], "automatic_fan")
        self.assertEqual(
            [(item["category"], item["fan"]) for item in metadata["fan_components"]],
            [("concealed_triplet", 2)],
        )

    def test_automatic_pinghu_does_not_count_discard_completed_triplet(self):
        complete = ["M1", "M1", "M2", "M3", "M4", "M5", "M6", "M7",
                    "P1", "P2", "P3", "S1", "S2", "S3", "E", "E", "E"]
        instance = game(scenario("AFTER_DISCARD", complete[:-1], discard="E"))
        hu = next(action for action in instance.action_report().known_actions
                  if action.type == env.ActionType.HU)
        instance.step(hu)

        terminal, event = instance.finalize_ordinary_outcome(
            current_dealer_base=10)
        self.assertEqual(terminal.terminal_reason, "AUTO_PINGHU")
        self.assertEqual(terminal.rewards, [10, -10])
        metadata = event["action"]["metadata"]
        self.assertEqual(metadata["winner_fan"], 0)
        self.assertEqual(metadata["multiplier"], 1)
        self.assertEqual(metadata["fan_components"], [])

    def test_automatic_settlement_uses_maximum_fan_decomposition(self):
        hand = [
            "M1", "M1", "M1",
            "M2", "M2", "M2",
            "M3", "M3", "M3",
            "M4", "M4", "M4",
            "M5", "M5", "M5",
            "M6", "M6",
        ]
        state = scenario("HU_DECLARED", hand)
        state.pending_hu = {
            "winner": 0, "source": "self_draw", "winning_tile": "M6",
            "kong_kind": None, "discard_player": None, "river_index": None,
        }
        instance = game(state)
        terminal, event = instance.finalize_ordinary_outcome(
            current_dealer_base=10)
        metadata = event["action"]["metadata"]
        self.assertTrue(terminal.terminal)
        self.assertEqual(metadata["fan_selection_policy"], "MAX_TOTAL_FAN")
        self.assertEqual(
            metadata["winner_fan"], max(metadata["fan_candidate_fans"]))
        self.assertEqual(
            terminal.rewards,
            [2 * (10 + metadata["winner_fan"]),
             -2 * (10 + metadata["winner_fan"])],
        )

    def test_flower_replacement_records_effective_self_draw_for_hu(self):
        complete = ["M1", "M1", "M2", "M3", "M4", "M5", "M6", "M7",
                    "P1", "P2", "P3", "S1", "S2", "S3", "E", "E", "E"]
        state = scenario("NEED_DRAW", complete[:-1])
        flower_index = state.wall.index("F1")
        state.wall[0], state.wall[flower_index] = state.wall[flower_index], state.wall[0]
        gold_index = state.wall.index("E")
        state.wall[-1], state.wall[gold_index] = state.wall[gold_index], state.wall[-1]
        instance = game(state)
        _, event = instance.step(instance.legal_actions()[0])
        self.assertEqual(event["action"]["metadata"]["drawn_tile"], "F1")
        self.assertEqual(event["action"]["metadata"]["effective_drawn_tile"], "E")
        hu = next(action for action in instance.action_report().known_actions
                  if action.type == env.ActionType.HU)
        self.assertEqual(hu.tile, "E")

    def test_an_gang_tail_hu_preserves_kind_and_uses_normal_zimo_scoring(self):
        state = HuianGameState(phase="AFTER_AN_GANG", gold_tile="P9",
                               special_states=["NORMAL", "NORMAL"])
        state.hands[0] = ["M1", "M1", "M2", "M3", "M4", "M5", "M6",
                          "M7", "P1", "P2", "P3", "E", "E"]
        state.melds[0] = [env.Meld("AN_GANG", ["S9"] * 4, None)]
        state.reserved_tiles = ["P9"]
        remaining = env.full_wall()
        for tile in state.physical_tiles():
            remaining.remove(tile)
        for tile in remaining.copy():
            if tile in env.BASE_TILES and tile != "P9" and len(state.hands[1]) < 16:
                state.hands[1].append(tile)
                remaining.remove(tile)
        index = remaining.index("E")
        remaining[-1], remaining[index] = remaining[index], remaining[-1]
        state.wall = remaining
        instance = game(state)
        instance.step(instance.legal_actions()[0])
        hu = next(action for action in instance.action_report().known_actions
                  if action.type == env.ActionType.HU)
        self.assertEqual(hu.metadata, {
            "win_source": "kong_tail_draw", "kong_kind": "AN_GANG",
        })
        declared, _ = instance.step(hu)
        self.assertEqual(declared.pending_hu["kong_kind"], "AN_GANG")

        settled, event = instance.finalize_observed_outcome(
            winner=0, current_dealer_base=10, winner_fan=1, win_type="ZIMO"
        )
        self.assertTrue(settled.terminal)
        self.assertEqual(settled.terminal_reason, "OBSERVED_ZIMO")
        self.assertEqual(settled.rewards, [22, -22])
        metadata = event["action"]["metadata"]
        self.assertEqual(metadata["multiplier"], 2)
        self.assertEqual(metadata["winner_fan"], 1)
        self.assertEqual(metadata["hu_declaration"]["kong_kind"], "AN_GANG")

    def test_pass_known_and_startup_remains_unknown(self):
        instance = game(scenario())
        instance.step(env.Action(0, env.ActionType.PASS))
        self.assertEqual(instance.state.phase, "NEED_DRAW")
        instance.reset(seed=42)
        with self.assertRaises(UnknownRuleError):
            instance.legal_actions()

    def test_boundary_import_and_invalid_short_wall(self):
        for count in (0, 15, 16):
            state = scenario("NEED_DRAW")
            state.reserved_tiles.extend(state.wall[count:])
            state.wall = state.wall[:count]
            if count < 16:
                with self.assertRaises(ValueError):
                    game(state)
            else:
                instance = game(state)
                self.assertTrue(instance.is_terminal())
                self.assertEqual(instance.get_reward(), [0, 0])
                self.assertEqual(instance.state.wall_remaining(), 16)

    def test_no_legality_bypass_and_no_caller_mutation(self):
        instance = game(scenario("NEED_DRAW"))
        action = instance.legal_actions()[0]
        with self.assertRaises(ValueError):
            instance.step(action, strict=False)
        result, event = instance.step(action)
        expected = instance.state.state_hash()
        result.wall.clear()
        action.metadata["source"] = "wall_tail"
        event["action"]["metadata"]["source"] = "wall_tail"
        instance.events.clear()
        self.assertEqual(instance.state.state_hash(), expected)
        self.assertEqual(instance.events[0]["action"]["metadata"]["source"], "wall_head")

    def test_seed_clone_rollback_and_replayed_actions(self):
        a, b = HuianEnvironment(), HuianEnvironment()
        self.assertEqual(a.reset(seed=71).state_hash(), b.reset(seed=71).state_hash())
        a.set_state(scenario())
        token = a.checkpoint()
        b = a.clone()
        action = choose(a, env.ActionType.CHI)
        a.step(action)
        action2 = a.legal_actions()[0]
        a.step(action2)
        for event in a.events:
            b.step(env.Action.from_dict(event["action"]))
        self.assertEqual(a.events, b.events)
        a.rollback(token)
        a.step(action)
        a.step(action2)
        self.assertEqual(a.events, b.events)
        with self.assertRaises(ValueError):
            a.rollback(token)
        fresh = a.checkpoint()
        a.reset(seed=1)
        a.checkpoint()
        with self.assertRaises(ValueError):
            a.rollback(fresh)

    def test_loop_detection_ignores_turn_counter(self):
        class NoProgress(HuianEnvironment):
            @staticmethod
            def _apply(state, action):
                pass
        instance = NoProgress()
        instance.set_state(scenario("NEED_DRAW"))
        before = instance.state.state_hash()
        with self.assertRaises(DeadLoopError):
            instance.step(instance.legal_actions()[0])
        self.assertEqual(instance.state.state_hash(), before)
        self.assertEqual(instance.events, [])

    def test_step_limit_and_zero_sum_terminal(self):
        instance = game(scenario(), max_steps=1)
        instance.step(choose(instance, env.ActionType.CHI))
        with self.assertRaises(DeadLoopError):
            instance.step(instance.legal_actions()[0])
        self.assertFalse(instance.is_terminal())
        state = instance.state
        state.phase, state.terminal, state.rewards = "TERMINAL", True, [44, -44]
        terminal = game(state)
        self.assertEqual(terminal.legal_actions(), [])
        self.assertEqual(terminal.get_reward(), [44, -44])
        state.rewards = [44, 0]
        with self.assertRaises(ValueError):
            terminal.set_state(state)


if __name__ == "__main__":
    unittest.main()
