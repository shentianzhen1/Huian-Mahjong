"""Read-only replay presentation. Prioritize only accepted structural candidates."""
from huian._legacy import env


def discard_text(row):
    hint = row.get("hint") or {}
    if (row.get("display_allowed") is not True or hint.get("allowed") is not True
            or hint.get("phase") != "POST_DRAW" or row.get("possible_action_pair")
            or row.get("completion_message")):
        return ""
    options = hint.get("best_discards") or ()
    if not options or any(item.get("discard") not in env.CN for item in options):
        return ""
    snapshot = row.get("snapshot") or {}
    if (not hint.get("visible_remainders_used") and snapshot.get("hand_trusted")
            and snapshot.get("gold_trusted")):
        from .discard_priority import priority_text
        ranked = priority_text(snapshot.get("own_hand"), snapshot.get("gold_tile"),
                               snapshot.get("melds"), [(o["discard"], o.get("shanten")) for o in options])
        if ranked:
            return ranked
    names = "、".join(env.CN[item["discard"]] for item in options)
    shanten = options[0].get("shanten")
    same = all(item.get("shanten") == shanten for item in options)
    level = f"打后 {shanten} 向听" if same and shanten is not None else "按牌型计算"
    return f"可打 {names}  ·  {level}"


def current_advice(row, seconds, blocker=""):
    hint = row.get("hint") or {}
    message = discard_text(row)
    if not message:
        if row.get("completion_message"):
            message = row["completion_message"]
        elif row.get("possible_action_pair") or hint.get("phase") == "ACTION_PROMPT":
            message = "请先确认操作按钮，暂停推荐"
        elif row.get("display_allowed") is not True or hint.get("allowed") is not True:
            message = blocker or "等待牌面确认"
        elif hint.get("phase") == "PRE_DRAW":
            count = hint.get("shanten")
            message = "等待摸牌" + (f"  ·  当前 {count} 向听" if count is not None else "")
        elif hint.get("phase") == "POST_DRAW_COMPLETE":
            message = "牌型已完成，请确认是否可胡"
        else:
            message = "暂无可显示的弃牌候选"
    return f"{seconds:.2f} 秒  |  {message}"


def advice_segments(rows):
    groups = []
    previous = None
    windows = 0
    for row in rows:
        message = discard_text(row)
        times = row.get("source_seconds") or []
        if not message or not times:
            previous = None
            continue
        windows += 1
        snapshot = row.get("snapshot") or {}
        key = (message, snapshot.get("own_hand"), snapshot.get("gold_tile"), snapshot.get("melds"))
        if key == previous:
            groups[-1][1] = times[-1]
        else:
            groups.append([times[-1], times[-1], message])
        previous = key
    return windows, [
        (f"{start:.2f}–{end:.2f} 秒" if start != end else f"{start:.2f} 秒", message)
        for start, end, message in groups
    ]


def advice_history(rows):
    windows, groups = advice_segments(rows)
    if not groups:
        return "本次未生成弃牌候选，请查看右侧识别结果。"
    lines = [f"历史建议  ·  {windows} 个采样窗口，合并为 {len(groups)} 段  ·  按牌型计算"]
    lines.extend(f"{stamp}  |  {message}" for stamp, message in groups)
    return "\n".join(lines)


def advice_lines(message):
    """Split presentation only. Never infer a level from an unknown state."""
    import re
    unknown = "向听　—"
    if "BLOCKED" in message or "未知" in message:
        return unknown, message
    choices = re.findall(r"\(向听(\d+)(?=,|\))", message)
    if choices:
        if len(set(choices)) != 1:
            return unknown, message
        body = re.sub(r"\(向听\d+\)", "", message)
        return "打后　" + choices[0] + " 向听", re.sub(r"\(向听\d+,", "(", body)
    match = re.search(r"(打后|当前)?\s*(\d+)\s*向听", message)
    if not match:
        return unknown, message
    phase = match[1] or ("打后" if "向听候选" in message else "当前")
    before = message[:match.start()].rstrip(" ·|")
    after = message[match.end():].lstrip(" ·|")
    if before.endswith("秒"):
        before += "  |"
    body = " ".join(filter(None, (before, after)))
    # Keep alternatives and efficiency details off the primary line.
    body = re.sub(r"\s+(?:\|\s*)?(?=备选 |理论进张 )", "\n", body)
    return f"{phase}　{match[2]} 向听", body.strip()
