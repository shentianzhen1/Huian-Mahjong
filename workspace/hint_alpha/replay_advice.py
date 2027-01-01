"""Read-only replay presentation. Prioritize only accepted structural candidates."""
from huian._legacy import env


def hand_status(snapshot, diagnostics):
    """Keep raw detector counts distinct from the final multi-frame decision."""
    tiles = snapshot.get("own_hand") or ()
    boxes = diagnostics["hand_boxes"]
    if not tiles and not boxes:
        return "手牌未定位"
    missing = sum(not tile or tile == "UNKNOWN" for tile in tiles)
    if missing:
        status = f"手牌未认出 {missing} 张"
    elif tiles and snapshot.get("hand_trusted") is True:
        status = f"手牌已确认 {len(tiles)} 张"
    else:
        status = "手牌待确认"
    return f"{status} · 初识别 {diagnostics['hand_identities']}/{boxes}"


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


class ReplaySegments:
    """One pass over every window, independent of the lossy UI progress queue."""
    def __init__(self, budget=24 * 1024 * 1024):
        self.groups = []
        self.previous = None
        self.windows = 0
        self.previews = {}
        self.remaining = budget

    def observe(self, row, image=None):
        message = discard_text(row)
        times = row.get("source_seconds") or []
        if not message or not times:
            self.previous = None
            return
        self.windows += 1
        snapshot = row.get("snapshot") or {}
        key = (message, snapshot.get("own_hand"), snapshot.get("gold_tile"), snapshot.get("melds"))
        if key == self.previous:
            self.groups[-1][1] = times[-1]
            return
        self.previous = key
        index = len(self.groups)
        self.groups.append([times[-1], times[-1], message])
        if image is None or self.remaining <= 0:
            return
        from io import BytesIO
        from PIL import Image, ImageOps
        try:
            thumb = ImageOps.contain(image, (1120, 540), Image.Resampling.BILINEAR)
            buffer = BytesIO()
            thumb.save(buffer, format="JPEG", quality=90, subsampling=0)
            data = buffer.getvalue()
        except (OSError, ValueError):
            return
        if len(data) <= self.remaining:
            self.previews[index] = data
            self.remaining -= len(data)

    def entries(self):
        return [
            (f"{start:.2f}–{end:.2f} 秒" if start != end else f"{start:.2f} 秒", message)
            for start, end, message in self.groups
        ]


def advice_segments(rows):
    history = ReplaySegments()
    for row in rows:
        history.observe(row)
    return history.windows, history.entries()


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


def recommendation_parts(body):
    """Separate an existing recommendation from its context without ranking ties."""
    import re
    first, _, rest = body.partition("\n")
    match = re.search(r"(优先打|并列|可打|可考虑|候选：)\s*(.+)$", first)
    if not match or "BLOCKED" in first or "未知" in first:
        return "", body
    label, tiles = match.groups()
    tiles, _, note = tiles.partition("|")
    prefix = first[:match.start()].rstrip(" ，·|")
    title = {"优先打": "首推", "并列": "并列首推", "候选：": "候选"}.get(label, label)
    details = [s for s in (rest.strip(), note.strip(), prefix) if s]
    return f"{title}  {tiles.strip()}", "\n".join(details)


def replay_preview(image, size):
    """Resize only the UI preview. Preserve the original pixels used by Vision."""
    from PIL import Image
    scale = min(size[0] / image.width, size[1] / image.height)
    target = tuple(max(1, round(n * scale)) for n in image.size)
    return image.resize(target, Image.Resampling.BILINEAR, reducing_gap=1.5)
