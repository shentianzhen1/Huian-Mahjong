"""Shared read-only Runtime -> snapshot -> structural advisory boundary."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from numbers import Integral

from workspace.vision.live_opening_fact import (
    LiveOpeningFact,
    LiveOpeningTracker,
    live_opening_fact_from_snapshot,
)
from workspace.vision.runtime_public_adapter import current_snapshot_from_runtime
from .current_snapshot_advisor import analyze_snapshot_shanten
from .live_snapshot_stability import LiveSnapshotStability
from huian._legacy import env
from workspace.vision.live_opening_fact import LiveOpeningFactStatus


_ACTIVE_OPENING_TRACKER: ContextVar[LiveOpeningTracker | None] = ContextVar(
    "hint_alpha_active_opening_tracker",
    default=None,
)
_ACTIVE_STABILITY_TRACKER: ContextVar[LiveSnapshotStability | None] = ContextVar(
    "hint_alpha_active_stability_tracker", default=None,
)
_ACTIVE_CONTINUITY = ContextVar('hint_alpha_continuity', default=None)
_ACTIVE_MANUAL_GOLD = ContextVar('hint_alpha_manual_gold', default=None)
_ACTIVE_HAND_SOURCE_TRIAL = ContextVar('hint_alpha_hand_source_trial', default=False)
_ACTIVE_HAND_BOUNDARY_PENDING = ContextVar('hint_alpha_hand_boundary_pending', default=False)


@dataclass(frozen=True)
class ManualGoldSelection:
    tile_id: str
    source_session: str
    stream_epoch: int

    def applies_to(self, snapshot):
        return (snapshot.source_session, snapshot.stream_epoch) == (self.source_session, self.stream_epoch)

    def apply(self, snapshot):
        # The human supplies only Gold. Current hand/meld/public trust is intact.
        snapshot = replace(snapshot, gold_tile=self.tile_id, gold_trusted=True,
            adapter_issues=tuple(i for i in snapshot.adapter_issues
                                if not str(i).startswith(('runtime_gold_', 'live_gold_'))))
        fact = LiveOpeningFact(timestamp_seconds=snapshot.timestamp_seconds,
            source_session=snapshot.source_session, stream_epoch=snapshot.stream_epoch,
            status=LiveOpeningFactStatus.TRUSTED, gold_tile=self.tile_id,
            gold_trusted=True, source_kind='MANUAL_USER_SELECTED', state_tracker_ready=True)
        return snapshot, fact


def interrupt_runtime_observations():
    """Break live identity confirmation after an accepted worker error.

    The persisted opening fact belongs to the hand, not to one successful
    classification burst. Keep Gold memory and conflicts until a trusted reset.
    Stateless callers have no confirmation streak to interrupt.
    """
    continuity = _ACTIVE_CONTINUITY.get()
    if continuity is not None:
        continuity.clear()
    tracker = _ACTIVE_STABILITY_TRACKER.get()
    if tracker is not None:
        tracker.reset()


def confirmed_public_hand_boundary(previous_hand, observation, *, minimum_votes=2):
    """Return True only for an initial or sequentially confirmed public hand.

    Runtime ``stream_epoch`` is a capture generation and can span multiple
    Mahjong hands, so it cannot reset Gold by itself. PublicState hand number is
    the observable boundary, but a regression or jump must not clear a conflict.
    With an existing hand, only N -> N+1 is accepted. With no prior hand, an
    in-range consensus establishes the initial hand boundary.
    """
    if isinstance(minimum_votes, bool) or not isinstance(minimum_votes, Integral):
        raise ValueError("minimum_votes must be an integer")
    if minimum_votes < 1:
        raise ValueError("minimum_votes must be >= 1")

    hand_number = getattr(observation, "hand_number", None)
    hand_votes = getattr(observation, "hand_votes", 0)
    if (
        isinstance(hand_number, bool)
        or not isinstance(hand_number, Integral)
        or not 1 <= hand_number <= 8
    ):
        return False
    if (
        isinstance(hand_votes, bool)
        or not isinstance(hand_votes, Integral)
        or hand_votes < minimum_votes
    ):
        return False

    if previous_hand is None:
        return True
    if isinstance(previous_hand, bool) or not isinstance(previous_hand, Integral):
        return False
    return hand_number == previous_hand + 1


def public_hand_boundary_pending(trusted_hand, observation):
    """Shared live/replay pause policy; a same-hand number also needs consensus."""
    return bool(trusted_hand is not None and not (
        confirmed_public_hand_boundary(None, observation)
        and observation.hand_number == trusted_hand))


@dataclass
class HandContinuity:
    """Keep opening memory isolated while the optional hand label is unavailable."""
    unreadable: bool = False
    basic: bool = False
    temporary: LiveSnapshotStability = field(default_factory=LiveSnapshotStability)

    def clear(self):
        self.basic = False
        self.temporary.reset()

    def observe(self, observation, pending):
        self.basic = False
        if not pending:
            self.temporary.reset()
        self.unreadable = bool(
            pending and getattr(observation, "hand_number", None) is None
            and not set(getattr(observation, "issues", ()) or ()).intersection({
                "score_changed_inside_hand", "remaining_increased_inside_hand",
            })
        )
        if pending and not self.unreadable:
            self.clear()

    def permits(self, current, manual, report):
        # The adapter uses component_conflict for both zero and multiple
        # indicators. A manual selection can cover absence, not ambiguity.
        gold_count = sum(c.get("region_candidate") == "gold"
                         for c in report.get("components", ()) if isinstance(c, dict))
        if (not self.unreadable or not current.hand_trusted
                or gold_count > 1
                or any(i.startswith("runtime_gold_") and "conflict" in i
                       and not (gold_count == 0 and i == "runtime_gold_component_conflict")
                       for i in current.adapter_issues)
                or any(t not in env.BASE_TILES for t in current.own_hand)):
            return False
        if manual is None:
            return current.gold_trusted
        return manual.applies_to(current) and (
            not current.gold_trusted or manual.tile_id == current.gold_tile)


@dataclass(frozen=True)
class RuntimeAdvice:
    snapshot: object
    hint: object
    display_allowed: bool
    opening_fact: LiveOpeningFact
    safe_for_executor: bool = False
    hand_source_trial: bool = False
    gold_source_trial: bool = False


def _isolated_gold(report, captured):
    """Build a Gold-only trial input, leaving the rejected layout untouched."""
    from .gold_source_trial import trial_opened_gold_report
    frames = report.get("frames") or ()
    evidence = report.get("gold_identity_observations") or ()
    if (report.get("isolated_upper_indicator") is not True
            or report.get("geometry_untrusted") is not True
            or report.get("reason") != "geometry_not_stable" or report.get("components")
            or not isinstance(frames, (list, tuple)) or not isinstance(evidence, list)
            or not 3 <= len(frames) <= 5
            or any(isinstance(f, bool) or not isinstance(f, (int, str)) for f in frames)
            or len(set(frames)) != len(frames)
            or [e.get("frame") for e in evidence if isinstance(e, dict)] != list(frames)
            or len(evidence) != len(frames)
            or not report.get("geometry_issues")
            or set(report["geometry_issues"]) - {
                "no_trusted_frames", "layout_not_stable_across_frames"}):
        return None
    indicator = dict(evidence[-1], region_candidate="gold")
    isolated = dict(session=report.get("session"), stream_epoch=report.get("stream_epoch", 0),
                    frames=frames, components=[indicator], geometry_untrusted=False,
                    gold_identity_observations=evidence)
    qualified, _ = trial_opened_gold_report(isolated)
    snapshot = current_snapshot_from_runtime(qualified, timestamp_seconds=captured)
    return snapshot.gold_tile if snapshot.gold_trusted else None


def evaluate_runtime_report(
    report,
    *,
    captured,
    experimental=False,
    opening_tracker: LiveOpeningTracker | None = None,
    stability_tracker: LiveSnapshotStability | None = None,
    manual_gold: ManualGoldSelection | None = None,
    allow_unvalidated_hand_sources=None,
    hand_boundary_pending=None,
    continuity=None,
):
    """Evaluate one Runtime burst without enabling any action path.

    ``opening_tracker`` is explicit for tests and non-UI callers. A live UI may
    instead bind one tracker to the current synchronous evaluation context via
    :meth:`RuntimeAdvicePipeline.bind`. With neither form present the function
    stays stateless, preserving isolated diagnostics and replay behavior.
    """
    tracker = opening_tracker
    if tracker is None:
        tracker = _ACTIVE_OPENING_TRACKER.get()

    trial = (_ACTIVE_HAND_SOURCE_TRIAL.get() if allow_unvalidated_hand_sources is None
             else allow_unvalidated_hand_sources)
    trial_tiles = ()
    trial_gold = ()
    adapter_report = report
    meld_trial = report.get('experimental_local_meld_geometry') is True
    if meld_trial and not (trial and experimental):
        adapter_report = {**report, 'geometry_untrusted': True,
                          'geometry_issues': ['experimental_meld_geometry_requires_trial']}
    if trial and experimental:
        from .hand_source_trial import trial_hand_report
        adapter_report, trial_tiles = trial_hand_report(adapter_report)
        from .gold_source_trial import trial_opened_gold_report
        adapter_report, trial_gold = trial_opened_gold_report(adapter_report)
    snapshot = current_snapshot_from_runtime(adapter_report, timestamp_seconds=captured)
    pending = (_ACTIVE_HAND_BOUNDARY_PENDING.get() if hand_boundary_pending is None
               else hand_boundary_pending)
    if trial and experimental and meld_trial and not pending:
        isolated = _isolated_gold(report, captured)
        if isolated is not None:
            trial_gold = (isolated,)
            snapshot = replace(snapshot, gold_tile=isolated, gold_trusted=True,
                adapter_issues=tuple(i for i in snapshot.adapter_issues
                                     if i != "runtime_gold_not_fully_trusted")
                               + ("isolated_upper_indicator",))
    continuity = continuity or _ACTIVE_CONTINUITY.get()
    manual_gold = manual_gold or _ACTIVE_MANUAL_GOLD.get()
    basic = bool(pending and experimental and continuity is not None
                 and continuity.permits(snapshot, manual_gold, report))
    if continuity is not None:
        continuity.basic = False
    if basic:
        # Do not consume or update opening memory during an OCR gap.
        tracker = None
        stability_tracker = (stability_tracker or _ACTIVE_STABILITY_TRACKER.get()
                             or continuity.temporary)
        snapshot = replace(snapshot, river_trusted=(False, False),
                           adapter_issues=(*snapshot.adapter_issues, "basic_hand_number_unreadable"))
    elif pending:
        if continuity is not None:
            continuity.clear()
        # Preserve the old hand's opening memory internally, but neither use it
        # nor let a possibly new hand prime opening/identity trackers.
        snapshot = replace(snapshot, gold_tile=None, gold_trusted=False,
            adapter_issues=(*snapshot.adapter_issues, 'live_hand_boundary_unconfirmed'))
        confirmation = stability_tracker or _ACTIVE_STABILITY_TRACKER.get()
        if confirmation is not None:
            confirmation.reset()
        return RuntimeAdvice(snapshot=snapshot, hint=analyze_snapshot_shanten(snapshot),
            display_allowed=False, opening_fact=live_opening_fact_from_snapshot(snapshot))
    if meld_trial:
        snapshot = replace(snapshot, river_trusted=(False, False),
            adapter_issues=(*snapshot.adapter_issues, 'experimental_meld_geometry_unvalidated'))
    if trial_tiles:
        snapshot = replace(snapshot, river_trusted=(False, False),
            adapter_issues=(*snapshot.adapter_issues, 'experimental_hand_sources_unvalidated'))
    gold_trial_active = bool(trial_gold)
    if manual_gold is not None and manual_gold.applies_to(snapshot):
        snapshot, opening_fact = manual_gold.apply(snapshot)
        gold_trial_active = False
    elif tracker is None:
        opening_fact = live_opening_fact_from_snapshot(snapshot)
    else:
        scope = (snapshot.source_session, snapshot.stream_epoch)
        inherited_trial = getattr(tracker, '_experimental_reference_scope', None) == scope
        if inherited_trial and not (trial and experimental):
            tracker.reset()
        strict_gold_observed = snapshot.gold_trusted and not trial_gold
        snapshot, opening_fact = tracker.update(snapshot)
        if trial_gold and snapshot.gold_trusted:
            tracker._experimental_reference_scope = scope
        elif strict_gold_observed or not snapshot.gold_trusted:
            tracker._experimental_reference_scope = None
        gold_trial_active = bool(trial and experimental and snapshot.gold_trusted
            and getattr(tracker, '_experimental_reference_scope', None) == scope)
    if basic:
        opening_fact = replace(opening_fact, state_tracker_ready=False,
                               safe_for_environment_state=False, safe_for_executor=False)
    if gold_trial_active:
        snapshot = replace(snapshot, river_trusted=(False, False),
            adapter_issues=(*snapshot.adapter_issues, 'experimental_gold_sources_unvalidated'))
        opening_fact = replace(opening_fact, source_kind='EXPERIMENTAL_REFERENCE_GOLD',
            state_tracker_ready=False, safe_for_environment_state=False, safe_for_executor=False,
            issues=(*opening_fact.issues, 'experimental_gold_sources_unvalidated'))
    stability_tracker = stability_tracker or _ACTIVE_STABILITY_TRACKER.get()
    if stability_tracker is not None:
        snapshot = stability_tracker.update(snapshot, report)
    hint = analyze_snapshot_shanten(snapshot)
    if (hint.allowed and hint.best_discards and report.get("red_action_pair") is True):
        # A discard-derived shanten value would also imply an action here.
        hint = replace(hint, phase="ACTION_PROMPT", best_discards=(), shanten=None,
                       effective_tiles=(), visible_remainders_used=False,
                       issues=(*hint.issues, "red_action_pair_check_win"))
    if continuity is not None:
        continuity.basic = basic and hint.allowed
    return RuntimeAdvice(
        snapshot=snapshot,
        hint=hint,
        display_allowed=bool(
            hint.allowed and (report.get("safe_for_hint") is True or experimental)
        ),
        opening_fact=opening_fact,
        safe_for_executor=False,
        hand_source_trial=bool(trial_tiles),
        gold_source_trial=gold_trial_active,
    )


@dataclass
class RuntimeAdvicePipeline:
    """Long-lived advisory session with explicitly resettable Gold memory."""

    opening_tracker: LiveOpeningTracker = field(default_factory=LiveOpeningTracker)
    stability_tracker: LiveSnapshotStability | None = None
    manual_gold: ManualGoldSelection | None = None
    allow_unvalidated_hand_sources: bool = False
    hand_boundary_pending: bool = False
    continuity: HandContinuity = field(default_factory=HandContinuity)

    def select_manual_gold(self, tile_id, *, source_session, stream_epoch):
        if tile_id not in env.BASE_TILES:
            raise ValueError('请选择34种普通牌中的金牌')
        if (not isinstance(source_session, str) or not source_session
                or isinstance(stream_epoch, bool) or not isinstance(stream_epoch, int) or stream_epoch < 0):
            raise ValueError('手动金牌需要当前采集会话')
        self.reset()
        self.manual_gold = ManualGoldSelection(tile_id, source_session, stream_epoch)

    def reset(self, *, preserve_manual_gold=False) -> None:
        """Forget all persisted opening facts at a trusted boundary."""
        self.continuity = HandContinuity()
        self.opening_tracker.reset()
        if not preserve_manual_gold:
            self.manual_gold = None
        if self.stability_tracker is not None:
            self.stability_tracker.reset()

    @contextmanager
    def bind(self):
        """Bind this pipeline only for the current synchronous UI evaluation."""
        continuity_token = _ACTIVE_CONTINUITY.set(self.continuity)
        token = _ACTIVE_OPENING_TRACKER.set(self.opening_tracker)
        stability_token = _ACTIVE_STABILITY_TRACKER.set(self.stability_tracker)
        manual_token = _ACTIVE_MANUAL_GOLD.set(self.manual_gold)
        trial_token = _ACTIVE_HAND_SOURCE_TRIAL.set(self.allow_unvalidated_hand_sources)
        boundary_token = _ACTIVE_HAND_BOUNDARY_PENDING.set(self.hand_boundary_pending)
        try:
            yield self
        finally:
            _ACTIVE_CONTINUITY.reset(continuity_token)
            _ACTIVE_HAND_BOUNDARY_PENDING.reset(boundary_token)
            _ACTIVE_HAND_SOURCE_TRIAL.reset(trial_token)
            _ACTIVE_MANUAL_GOLD.reset(manual_token)
            _ACTIVE_STABILITY_TRACKER.reset(stability_token)
            _ACTIVE_OPENING_TRACKER.reset(token)

    def evaluate(self, report, *, captured, experimental=False) -> RuntimeAdvice:
        return evaluate_runtime_report(
            report,
            captured=captured,
            experimental=experimental,
            opening_tracker=self.opening_tracker,
            stability_tracker=self.stability_tracker,
            manual_gold=self.manual_gold,
            allow_unvalidated_hand_sources=self.allow_unvalidated_hand_sources,
            hand_boundary_pending=self.hand_boundary_pending,
            continuity=self.continuity,
        )
