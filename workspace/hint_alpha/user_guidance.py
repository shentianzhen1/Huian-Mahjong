"""Plain-language status for the read-only live assistant."""
import math


def runtime_timing_text(worker_seconds, capture_age):
    """Show worker duration separately from capture-to-consumer age."""
    def milliseconds(value):
        if type(value) in (int, float) and math.isfinite(value) and value >= 0:
            return f'{value * 1000:.0f} 毫秒'
        return '未知'

    return f'牌面计算 {milliseconds(worker_seconds)}；采集到界面接收 {milliseconds(capture_age)}'


def format_advice_blockers(counts):
    """A diagnostic priority summary, not an accuracy or counterfactual claim."""
    if counts is None:
        return '向听暂停原因：未统计（旧版报告）'
    labels = {'hand_boundary': '局号未确认', 'geometry': '画面/牌面位置未稳定',
              'stability': '等待多帧确认', 'hand_identity': '手牌未确认',
              'concealed_gold_reference_missing': '手牌缺少已审核的金标样本',
              'concealed_hand_count': '手牌张数异常',
              'gold': '金牌未确认', 'meld_count': '手牌/副露数量',
              'display_policy': '显示模式限制', 'state_conflict': '牌面状态冲突',
              'other_state_or_policy': '其他状态或策略限制'}
    details = '；'.join(f'{labels.get(key, "其他状态或策略限制")} {count}窗'
                       for key, count in counts.items())
    return '向听暂停原因：' + (details or '无')


def format_geometry_region_changes(counts):
    if not counts:
        return ''
    labels = {'hand': '手牌', 'draw_visual': '独立摸牌区', 'gold': '开金区',
              'meld': '副露', 'unknown': '未归类牌框'}
    details = '；'.join(f'{labels.get(region, region)} {count}窗' for region, count in counts.items())
    return '\n定位不稳时的牌框数量变化（可重叠）：' + details


def format_replay_window_blocker(blocker, geometry_issues):
    if blocker == 'geometry':
        if 'no_trusted_frames' in geometry_issues:
            return '向听暂停：当前窗口没有可用的牌区定位。'
        if 'layout_not_stable_across_frames' in geometry_issues:
            return '向听暂停：连续帧的牌区布局不一致，等待画面稳定。'
    return format_advice_blockers({blocker: 1} if blocker else {})


def blocked_guidance(issues, *, geometry_untrusted=False, promotion_blocked=False):
    if geometry_untrusted:
        return '画面或牌面位置尚未稳定。请保持投屏画面完整，等待重新识别。'
    issues = set(issues)
    if 'live_hand_boundary_unconfirmed' in issues:
        return '局号尚未确认，已暂停向听和弃牌建议；等待当前局重新确认。'
    if any(x.startswith('live_identity_') or x == 'live_hand_meld_waiting_confirmation' for x in issues):
        return '正在确认当前手牌，请等待画面稳定。'
    messages = []
    if issues & {'gold_untrusted', 'gold_identity_unknown', 'runtime_gold_not_fully_trusted'}:
        messages.append('金牌未确认；可使用“手动选金牌”。')
    if issues & {'hand_untrusted', 'hand_identity_unknown', 'runtime_hand_not_fully_trusted'}:
        messages.append('手牌未识别完整；请保持牌面清晰并等待。')
    if issues & {'player_meld_count_untrusted', 'player_meld_count_invalid', 'concealed_hand_count_invalid'}:
        messages.append('手牌或副露数量尚未确认；请等待画面稳定。')
    if messages:
        return '\n'.join(messages)
    if promotion_blocked:
        return '当前处于严格识别模式；内测时可勾选“试用识别”。'
    return '当前状态尚未确认，请查看诊断信息并等待画面稳定。'


def capture_to_hint_text(captured, updated, *, displayed):
    """Capture timestamp to UI text update; excludes upstream mirror and display paint."""
    if not displayed or not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in (captured, updated)) or updated < captured:
        return '本次提示耗时：暂无'
    return f'本次提示耗时：{(updated-captured)*1000:.0f} 毫秒（采集到文字更新）'


def format_replay_context(runtime):
    """Context counts overlap the original totals and never reclassify them."""
    lines = []
    overlays = runtime.get("hand_identity_upper_overlay_windows", 0)
    if overlays:
        lines.append(f"手牌未确认中有 {overlays} 窗上方出现金色大图案，可能处于动画中")
    checks = runtime.get("short_hand_recheck_windows", 0)
    if checks:
        advised = runtime.get("short_hand_recheck_discard_windows", 0)
        lines.append(f"副露后手牌补采 {checks} 窗，其中 {advised} 窗有弃牌建议")
    return "".join("\n" + line for line in lines)
