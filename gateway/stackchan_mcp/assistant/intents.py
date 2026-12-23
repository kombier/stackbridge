"""Explicit voice controls; ordinary language remains a Hermes prompt."""
import re

NUMBERS = {name: i for i, name in enumerate("一二三四五六七八九十", 1)}


def voice_action(text, sessions):
    text = text.strip().rstrip("。！？.!?")
    if text in {"有哪些会话", "有哪些对话", "列出会话", "列出对话", "会话列表", "对话列表"}:
        return {"operation": "list"}
    if text in {"取消当前任务", "取消任务", "停止任务", "停止执行"}:
        return {"operation": "cancel"}
    if text in {"别说了", "停止播报", "安静", "停一下"}:
        return {"operation": "quiet"}
    if text in {"继续说", "重新播报", "再说一遍"}:
        return {"operation": "repeat"}
    match = re.fullmatch(r"(?:切换到|使用)(简洁|详细)模式", text)
    if match:
        return {"operation": "mode", "name": match[1]}
    match = re.fullmatch(r"(?:音色(?:切换到|改为)|换成)(.+?)(?:的声音|音色)?", text)
    if match:
        return {"operation": "voice", "name": match[1]}
    match = re.fullmatch(r"音量(?:调到|设置为|改为)(\d+)", text)
    if match:
        volume = int(match[1])
        if not 0 <= volume <= 100:
            raise ValueError("音量需要在零到一百之间")
        return {"operation": "volume", "volume": volume}
    match = re.fullmatch(r"(?:新开|新建)(?:一个)?(?:对话|会话)(?:[，, ]*(?:名字叫|叫)(.+))?", text)
    if match:
        title = (match[1] or "").strip(' “”。「」"')
        return {"operation": "new", **({"title": title} if title else {})}
    match = re.fullmatch(r"切换到(.+?)(?:那个|这个|的)?(?:对话|会话)", text)
    if match:
        name = match[1].strip(' “”。「」"')
        index = re.fullmatch(r"第([一二三四五六七八九十]|\d+)个", name)
        if index:
            number = NUMBERS.get(index[1]) or int(index[1])
            if 1 <= number <= len(sessions):
                return {"operation": "switch", "target_session_id": sessions[number - 1]["id"]}
        candidates = [row for row in sessions if row.get("title") == name]
        if not candidates:
            candidates = [row for row in sessions if name and name in (row.get("title") or "")]
        if len(candidates) != 1:
            raise ValueError("会话名称不唯一或不存在，请先说有哪些会话，再选择名称或第几个会话")
        return {"operation": "switch", "target_session_id": candidates[0]["id"]}
    return {"operation": "chat", "text": text}
