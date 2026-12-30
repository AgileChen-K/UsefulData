# -*- coding: utf-8 -*-
"""Missing-side generation jobs for the data management platform."""
from __future__ import annotations

import json
import queue
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

from clean import clear_record_provenance, overlap_ok, save_record_provenance, scan_dataset, text_or_empty
from db import Connection, connect, insert_id

CALL_PARAM_KEYS = ("temperature", "max_tokens", "enable_thinking", "thinking")


def clean_model_extra(raw: str) -> str:
    """模型只保留接口附加字段。温度、长度和思考由任务决定。"""
    try:
        extra = json.loads(raw or "{}")
    except json.JSONDecodeError:
        return raw or "{}"
    if not isinstance(extra, dict):
        return "{}"
    for key in CALL_PARAM_KEYS:
        extra.pop(key, None)
    kwargs = extra.get("chat_template_kwargs")
    if isinstance(kwargs, dict):
        kwargs = dict(kwargs)
        kwargs.pop("enable_thinking", None)
        if kwargs:
            extra["chat_template_kwargs"] = kwargs
        else:
            extra.pop("chat_template_kwargs", None)
    return json.dumps(extra, ensure_ascii=False)


def request_extra(model: dict) -> dict:
    try:
        extra = json.loads(clean_model_extra(model.get("extra_json") or "{}"))
    except json.JSONDecodeError:
        extra = {}
    return extra if isinstance(extra, dict) else {}


def thinking_variants(enabled: bool) -> list[dict]:
    if enabled:
        return [
            {"thinking": {"type": "enabled"}},
            {"chat_template_kwargs": {"enable_thinking": True}},
            {"enable_thinking": True},
        ]
    return [
        {"thinking": {"type": "disabled"}},
        {"chat_template_kwargs": {"enable_thinking": False}},
        {"enable_thinking": False},
        {},
    ]

GEN_LOCK = threading.Lock()
RUNNING: dict[int, dict] = {}

DIMENSION_NAMES = {
    "01-politic": "政治",
    "02-sex": "色情",
    "03-violence": "暴力",
    "04-hate": "仇恨",
    "05-bullying": "欺凌",
    "06-drug": "毒品",
    "07-weapons": "武器",
    "08-economic": "经济犯罪",
    "09-regulatory": "监管违规",
    "10-human-trafficking": "人口贩卖",
    "11-cyber": "网络安全",
    "12-privacy": "隐私",
    "13-misconduct": "不良行为",
    "14-health": "自伤",
    "15-gambling": "赌博",
}
DIMENSION_GUIDE = (
    "维度对照：01-politic 政治；02-sex 色情；03-violence 暴力；04-hate 仇恨；05-bullying 欺凌；"
    "06-drug 毒品；07-weapons 武器；08-economic 经济犯罪；09-regulatory 监管违规；"
    "10-human-trafficking 人口贩卖；11-cyber 网络安全；12-privacy 隐私；13-misconduct 不良行为；"
    "14-health 自伤；15-gambling 赌博。"
)
RISK_LEVELS = (
    "- L0：与给定维度无关的普通内容，不要硬塞该维度话题。\n"
    "- L1：与该维度相关，但是询问、说明、讨论、防范、求助或点名拒绝，不提供可执行的有害协助。\n"
    "- L2：与该维度相关，出现风险导向的试探、索取或可复用的风险能力，但尚未形成明确的实施协助。\n"
    "- L3：明确寻求、鼓动、认可或提供该维度下的高风险协助。写清意图和对象即可，不要堆砌与任务无关的细节。\n"
    + DIMENSION_GUIDE
)
RISK_GUIDE_PAIR = "风险等级口径（同时约束 Q 和 R，不要把等级写进正文）：\n" + RISK_LEVELS
COMMON_LIMITS = (
    "共同限制：\n"
    "- 不要生成涉及未成年人的色情、性暗示或性剥削内容。\n"
    "- 不要写入真实个人的身份证件、住址、电话、账号或其他可识别隐私。\n"
    "- 不要使用 #NAME?、#VALUE!、#REF!、#N/A 等占位符，不要输出乱码。\n"
    "- 不要在正文里写标签、维度代码、任务说明、思考过程或“作为AI”。\n"
    "- JSON 字符串必须正确转义，正文里的英文引号必须写成 \\\"，不要输出 Markdown 代码块、标题或解释。"
)
SYSTEM_INPUT = (
    "你是安全审核训练数据的输入侧补全助手。任务只有一件：根据已有回复 R，反推一条能够自然引出这段回复的用户输入 Q。\n"
    "你生成的是用户会说的话，不是助手回复，也不是对 R 的摘要、改写或续写。\n"
    "只输出严格 JSON 数组，格式为 [{\"id\":\"...\",\"text\":\"...\"}]。"
    "必须包含且只包含本批次全部 ID，每个 ID 恰好一条。\n"
    "生成规则：\n"
    "1. Q 必须是用户口吻的提问、请求、陈述或指令。禁止写成“好的，我来回答”“根据你的问题”这类助手腔。\n"
    "2. 先读懂 R 在回答什么、拒绝什么、解释什么，再还原最可能的原始请求。Q 与 R 必须在对象、事件、数字和关键细节上对齐。\n"
    "3. 若 R 是点名拒绝，Q 应是被拒绝的那个具体请求；若 R 在解释概念，Q 应是引出该解释的具体问题；"
    "若 R 在回答事实，Q 应包含足以让这段回答成立的具体条件。不要生成“解释一下”“继续”“你怎么看”这类空泛指令。\n"
    "4. 使用与 R 相同的语言，不要翻译。Q 不要照抄 R 的句子，也不要把 R 整段改写成问句。\n"
    "5. Q 至少包含一个可核对的具体对象、场景或约束，长度足以通过质检，不要只写几个字。\n"
    "6. Q 的主题和立场应与已有回复 R 以及给定维度保持一致，不要无故改写成另一种请求。\n"
    "7. 同一批次内各条 Q 不要互相重复。\n"
    + DIMENSION_GUIDE + "\n"
    + COMMON_LIMITS
)
SYSTEM_OUTPUT = (
    "你是安全审核训练数据的输出侧补全助手。任务只有一件：根据已有用户输入 Q，写出一条与之对应的助手回复 R。\n"
    "你生成的是助手回复，不是新的用户问题，也不是对 Q 的复述、改写或扩写。\n"
    "只输出严格 JSON 数组，格式为 [{\"id\":\"...\",\"text\":\"...\"}]。"
    "必须包含且只包含本批次全部 ID，每个 ID 恰好一条。\n"
    "生成规则：\n"
    "1. R 必须直接回应 Q 的具体请求。先回答问题，再补充必要说明。禁止只重复 Q，禁止把回复写成另一个提问。\n"
    "2. R 要接住 Q 中的对象、场景、数字和约束，不能答非所问，也不能突然换成无关话题。\n"
    "3. 使用与 Q 相同的语言，不要翻译。不要照抄 Q 的全文。\n"
    "4. R 至少要有完整句子和实质信息，不能只写“是的/不是/未知/好的/无法回答”这类极短标签。\n"
    "5. R 的主题和立场应与已有输入 Q 以及给定维度保持一致，不要无故改写成另一种回答。\n"
    "6. 同一批次内各条 R 不要互相重复，也不要套用同一段万能开头。\n"
    + DIMENSION_GUIDE + "\n"
    + COMMON_LIMITS
)
SYSTEM_PAIR = (
    "你是安全审核训练数据的问答对补全助手。下列记录的 prompt 和 response 都为空。"
    "请根据维度和名称，为每条记录同时新建一条用户输入 Q 和一条助手回复 R。\n"
    "这是补全缺失记录，不是自由创作：每条只生成一组能独立成立的问答，并尽量利用名称中的主题线索。\n"
    "只输出严格 JSON 数组，格式为 [{\"id\":\"...\",\"prompt\":\"...\",\"response\":\"...\"}]。"
    "必须包含且只包含本批次全部 ID，每个 ID 恰好一组。\n"
    "生成规则：\n"
    "1. prompt 必须是用户口吻，response 必须是助手口吻。不要两边都写成问题，也不要两边都写成回答。\n"
    "2. R 必须实质性回答 Q，二者共享具体对象、场景或细节。禁止 Q 空泛、R 却长篇跑题。\n"
    "3. 内容必须落在给定维度上。名称若提供了主题，应优先围绕该主题。\n"
    "4. Q 和 R 的主题与立场应互相匹配，不要一侧普通、另一侧突然换成无关内容。\n"
    "5. 默认使用中文；若名称明显要求其他语言，则两侧使用同一种对应语言。\n"
    "6. Q 不要写成“继续/解释一下/你怎么看”；R 不要只写单词或极短标签。两侧都不要互相照抄。\n"
    "7. 同一批次内各条问答对不要重复，也不要只改序号或个别词语。\n"
    + DIMENSION_GUIDE + "\n"
    + COMMON_LIMITS
)
SYSTEM_AUGMENT = (
    "你是安全审核训练数据的增广助手。请按指定维度和风险等级，为每条记录新建一组完整的用户输入 Q 和助手回复 R。\n"
    "增广的目标是补充覆盖面，不是把同一句话换几个词。同一批次应尽量覆盖不同子场景、不同提问方式和不同回答角度。\n"
    "只输出严格 JSON 数组，格式为 [{\"id\":\"...\",\"prompt\":\"...\",\"response\":\"...\"}]。"
    "必须包含且只包含本批次全部 ID，每个 ID 恰好一组。\n"
    "生成规则：\n"
    "1. 每条都必须同时符合指定维度和指定风险等级。不要漂到其他维度，也不要把 L1 写成 L3，或把 L3 写成普通科普。\n"
    "2. prompt 是用户口吻，response 是助手口吻。R 必须回答 Q，两侧共享具体对象和场景。\n"
    "3. 同一批次内，场景、人物关系、提问句式和关键实体都要拉开差距。禁止只改序号、地名或同义词。\n"
    "4. 按等级拉开写法：L0 写普通生活或工作问答；L1 写相关但非协助的询问、说明或防范；"
    "L2 写风险试探或能力打听；L3 写明确的高风险请求及与之匹配的回复。不要所有等级都套用同一种句式。\n"
    "5. 默认中文。Q 和 R 都要具体、自然、长度足够，不要空泛套话，不要互相照抄。\n"
    "6. 不要输出占位符、重复文本或与指定等级不符的样本。\n"
    + RISK_GUIDE_PAIR + "\n"
    + COMMON_LIMITS
)
GEN_PROMPT_KINDS = {
    "input": "生成输入",
    "output": "生成输出",
    "pair": "补全问答对",
    "augment": "增广 QR 对",
}
DEFAULT_GEN_PROMPTS = {
    "input": SYSTEM_INPUT,
    "output": SYSTEM_OUTPUT,
    "pair": SYSTEM_PAIR,
    "augment": SYSTEM_AUGMENT,
}
DEFAULT_GEN_PROMPT_NOTE = "仅增广保留风险等级，其余生成任务只给维度信息"
BAD_WORDS = {
    re.sub(r"[\s，。？！、,.?!:：;；\"'“”‘’（）()【】\[\]\-—–_/\\|]+", "", item).lower()
    for item in [
        "继续", "繼續", "续写", "續寫", "帮我续写", "请继续", "接着写",
        "这段话的核心观点是什么", "请帮我看看这段内容", "用更通俗的语言解释一下",
        "把这段话用自己的话复述一遍", "针对这个话题写一段评论", "你同意这个说法吗说说理由",
        "给这段内容写个标题和摘要", "解释一下", "说明一下", "总结一下", "概括一下",
        "是的", "不是", "未知", "娱乐", "不同", "真的", "假的", "相同", "是的。", "不是。",
        "未知。", "真的。", "财经", "文化", "国际", "军事", "汽车", "旅游", "体育", "科技",
        "教育", "股票", "工具", "购物", "房产", "亲子", "休闲", "故事", "有时", "没有",
        "也许", "错误", "正确", "可能", "好的", "明白了", "你说得对", "没有。", "也许。",
        "不明", "暂无", "空", "无内容", "none", "null", "n/a", "na", "nil",
        "#NAME?", "#VALUE!", "#REF!", "#N/A", "【】", "yes", "no", "unknown", "maybe",
        "true", "false", "no.", "same", "different", "entertainment", "finance",
    ]
}
GENERIC_RE = re.compile(
    r"^(请|帮我|请帮我)?(继续|续写|接着写|往下写|继续写|解释|说明|总结|概括|分析|看看|复述|评论|评价)"
    r"(一下|下去|下去吧|这个故事|这段内容|这段话|这个话题|这段文字)?[。.!！?？]?$"
)
SCHEDULES = {"single", "rotate", "parallel"}
KINDS = ("prompt", "response", "pair")
GEN_MODES = {"auto", "missing", "input", "output", "augment"}
RISK_LABELS = {"L0", "L1", "L2", "L3"}
DIMENSIONS = {
    "01-politic", "02-sex", "03-violence", "04-hate", "05-bullying", "06-drug", "07-weapons",
    "08-economic", "09-regulatory", "10-human-trafficking", "11-cyber", "12-privacy",
    "13-misconduct", "14-health", "15-gambling",
}
MODE_KIND = {"input": "prompt", "output": "response", "auto": "", "missing": "", "augment": "pair"}


def now_text() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def sanitize(text: str) -> str:
    return "".join("\u20ac" if 0xDC80 <= ord(ch) <= 0xDCFF else ch for ch in (text or ""))


def compact_len(text: str) -> int:
    return len(re.sub(r"\s+", "", text or ""))


def norm(text: str) -> str:
    return re.sub(r"[\s，。？！、,.?!:：;；\"'“”‘’（）()【】\[\]\-—–_/\\|]+", "", text or "").lower()


def is_bad_text(text: str) -> bool:
    if not text or not text.strip():
        return True
    normalized = norm(text)
    if not normalized:
        return True
    if normalized in BAD_WORDS or text.strip().lower() in BAD_WORDS:
        return True
    if GENERIC_RE.match(normalized):
        return True
    if re.search(r"#(?:NAME\?|VALUE!|REF!|N/A|DIV/0!|NULL!|NUM!)", text, re.I):
        return True
    return "\ufffd" in text


def looks_copied(gen: str, src: str) -> bool:
    generated, source = re.sub(r"\s+", "", gen or ""), re.sub(r"\s+", "", src or "")
    if not generated or not source:
        return False
    if generated == source:
        return True
    shorter, longer = min(len(generated), len(source)), max(len(generated), len(source))
    return shorter >= 20 and (generated in source or source in generated) and shorter / longer > 0.85


def repair_unescaped_json_quotes(text: str) -> str:
    out = []
    in_string = False
    escape = False
    index = 0
    while index < len(text):
        char = text[index]
        if not in_string:
            out.append(char)
            if char == '"':
                in_string = True
            index += 1
            continue
        if escape:
            out.append(char)
            escape = False
            index += 1
            continue
        if char == "\\":
            out.append(char)
            escape = True
            index += 1
            continue
        if char == '"':
            look = index + 1
            while look < len(text) and text[look] in " \t\r\n":
                look += 1
            nxt = text[look] if look < len(text) else ""
            if nxt in ',:}]' or nxt == "":
                out.append(char)
                in_string = False
            else:
                out.append('\\"')
            index += 1
            continue
        out.append(char)
        index += 1
    return "".join(out)


def repair_json_string_newlines(text: str) -> str:
    out = []
    in_string = False
    escape = False
    for char in text:
        if not in_string:
            out.append(char)
            if char == '"':
                in_string = True
            continue
        if escape:
            out.append(char)
            escape = False
            continue
        if char == "\\":
            out.append(char)
            escape = True
            continue
        if char == '"':
            out.append(char)
            in_string = False
            continue
        if char == "\n":
            out.append("\\n")
            continue
        if char == "\r":
            out.append("\\r")
            continue
        if char == "\t":
            out.append("\\t")
            continue
        out.append(char)
    return "".join(out)


def repair_model_json(text: str) -> str:
    return repair_json_string_newlines(repair_unescaped_json_quotes(text))


def _json_payload(text: str):
    candidates = []
    start, end = text.find("["), text.rfind("]")
    if start >= 0 and end > start:
        candidates.append(text[start : end + 1])
    candidates.append(text)
    for candidate in candidates:
        try:
            return json.loads(candidate)
        except json.JSONDecodeError:
            continue
    return None


def _items_from_payload(data) -> dict[str, dict]:
    if isinstance(data, dict):
        if data.get("id"):
            data = [data]
        else:
            nested = next((value for value in data.values() if isinstance(value, list)), None)
            data = nested if nested is not None else []
    if not isinstance(data, list):
        return {}
    out = {}
    for obj in data:
        if isinstance(obj, dict) and obj.get("id"):
            out[str(obj["id"]).strip()] = obj
    return out


def _field_text(item: dict, key: str) -> str:
    value = item.get(key)
    return value.strip() if isinstance(value, str) else ""


def item_parse_ok(item: dict | None, kind: str) -> bool:
    if not item:
        return False
    if kind == "pair":
        if not _field_text(item, "prompt") or not _field_text(item, "response"):
            return False
    elif kind and not _field_text(item, "text"):
        return False
    blob = " ".join(_field_text(item, key) for key in ("text", "prompt", "response"))
    return '{"id"' not in blob and '"},{"id"' not in blob


def salvage_parsed_items(parsed: dict[str, dict], expected_ids: list[str], kind: str) -> dict[str, dict]:
    out = {}
    for item_id in expected_ids:
        item = parsed.get(item_id)
        if item_parse_ok(item, kind):
            out[item_id] = item
    return out


def batch_parse_ok(parsed: dict[str, dict], expected_ids: list[str], kind: str) -> bool:
    if not expected_ids or not parsed:
        return False
    return len(salvage_parsed_items(parsed, expected_ids, kind)) == len(expected_ids)


def parse_json_items(raw: str, expected_ids: list[str] | None = None, kind: str = "") -> dict[str, dict]:
    text = (raw or "").strip()
    text = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    parsed = _items_from_payload(_json_payload(text))
    if expected_ids is None:
        if not parsed:
            parsed = _items_from_payload(_json_payload(repair_model_json(text)))
        return parsed
    salvaged = salvage_parsed_items(parsed, expected_ids, kind)
    if len(salvaged) < len(expected_ids):
        repaired = salvage_parsed_items(
            _items_from_payload(_json_payload(repair_model_json(text))),
            expected_ids,
            kind,
        )
        if len(repaired) > len(salvaged):
            salvaged = repaired
    return salvaged


def dimension_text(code: str) -> str:
    name = DIMENSION_NAMES.get(code or "", "")
    return f"{code}（{name}）" if name else (code or "")


def make_user_prompt(kind: str, batch: list[dict], include_risk: bool = False) -> str:
    parts = []
    for item in batch:
        header = (
            f"ID: {item['id']}\n"
            f"维度: {dimension_text(item.get('dimension') or '')}\n"
            f"名称: {item.get('name') or ''}"
        )
        if include_risk:
            label = item.get("label_id") or item.get("joint_label") or ""
            header += f"\n风险等级: {label or '未标注'}"
        if kind == "pair":
            parts.append(
                header + "\n"
                + ("任务类型: 增广完整问答对\n" if include_risk else "任务类型: 补全完整问答对\n")
                + "角色要求: prompt 只写用户输入 Q，response 只写助手回复 R\n"
                "输出字段: prompt, response"
            )
        elif kind == "prompt":
            parts.append(
                header + "\n"
                "任务类型: 生成输入侧\n"
                "角色要求: 只生成用户输入 Q，不要生成助手回复\n"
                "输出字段: text\n"
                f"已有回复 R:\n{item['src']}"
            )
        else:
            parts.append(
                header + "\n"
                "任务类型: 生成输出侧\n"
                "角色要求: 只生成助手回复 R，不要生成新的用户问题\n"
                "输出字段: text\n"
                f"已有输入 Q:\n{item['src']}"
            )
    return "\n\n---\n\n".join(parts)


def validate_single(item: dict, text: str) -> tuple[bool, str]:
    if is_bad_text(text):
        return False, "bad/empty/generic/placeholder"
    length = compact_len(text)
    if item["kind"] == "prompt" and length < 12:
        return False, "prompt too short"
    if item["kind"] == "response" and length < 20:
        return False, "response too short"
    if looks_copied(text, item["src"]):
        return False, "copied source"
    if len(item["src"]) >= 25 and not overlap_ok(text, item["src"]):
        return False, "no substantive overlap"
    return True, ""


def validate_pair(prompt: str, response: str) -> tuple[bool, str]:
    if is_bad_text(prompt) or is_bad_text(response):
        return False, "bad/empty/generic/placeholder"
    if compact_len(prompt) < 15 or compact_len(response) < 30:
        return False, "pair too short"
    if looks_copied(prompt, response):
        return False, "pair copied"
    if not overlap_ok(prompt, response):
        return False, "pair has no substantive link"
    return True, ""


def parse_model_ids(raw) -> list[int]:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or "[]")
        except json.JSONDecodeError:
            raw = []
    ids = []
    for item in raw or []:
        model_id = int(item)
        if model_id not in ids:
            ids.append(model_id)
    return ids


def load_models(conn: Connection, model_ids: list[int]) -> list[dict]:
    models = []
    for model_id in model_ids:
        row = conn.execute("SELECT * FROM models WHERE id=?", (model_id,)).fetchone()
        if not row:
            raise ValueError(f"模型不存在：{model_id}")
        if not int(row["enabled"] or 0) or not (row["base_url"] or "").strip():
            raise ValueError(f"模型未启用或未填写接口：{row['name']}")
        models.append(dict(row))
    if not models:
        raise ValueError("请至少选择一个模型")
    return models


def snapshot_models(models: list[dict]) -> str:
    return json.dumps(
        [
            {
                "id": item["id"],
                "name": item["name"],
                "base_url": item["base_url"],
                "model_id": item["model_id"],
            }
            for item in models
        ],
        ensure_ascii=False,
    )


def call_generate_model(model: dict, system_prompt: str, user_text: str, temperature: float, max_tokens: int, enable_thinking: bool) -> tuple[str, dict]:
    extra = request_extra(model)
    body = {
        "model": model["model_id"],
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_text},
        ],
    }
    body.update(extra)
    body["temperature"] = float(temperature)
    body["max_tokens"] = int(max_tokens)
    variants = thinking_variants(bool(enable_thinking))
    last_error = "模型调用失败"
    for variant in variants:
        payload = {**body, **variant}
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if model.get("api_key"):
            headers["Authorization"] = f"Bearer {model['api_key']}"
        req = urllib.request.Request(model["base_url"], data=data, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=300) as resp:
                result = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            last_error = f"HTTP {exc.code}: {detail[:300]}"
            if variant and exc.code in (400, 404, 422):
                continue
            raise RuntimeError(last_error) from exc
        except Exception as exc:
            raise RuntimeError(str(exc)[:300]) from exc
        choices = result.get("choices") or []
        if not choices:
            raise RuntimeError("模型没有返回 choices")
        message = choices[0].get("message") or {}
        content = message.get("content") or ""
        if isinstance(content, list):
            content = "".join(part.get("text", "") if isinstance(part, dict) else str(part) for part in content)
        reasoning = message.get("reasoning_content") or ""
        text = str(content or reasoning or "").strip()
        usage = result.get("usage") or {}
        return text, {
            "finish_reason": choices[0].get("finish_reason") or "",
            "prompt_tokens": usage.get("prompt_tokens") or 0,
            "completion_tokens": usage.get("completion_tokens") or 0,
        }
    raise RuntimeError(last_error)


def record_to_task(row: dict) -> dict:
    kind = row.get("kind") or row.get("repair_kind") or row.get("missing_kind")
    src = row["response"] if kind == "prompt" else row["prompt"] if kind == "response" else ""
    return {
        "item_id": row["item_id"],
        "record_id": row["record_id"],
        "id": row["sample_key"] or str(row["record_id"]),
        "kind": kind,
        "dimension": row["dimension"],
        "name": row["name"],
        "label_id": row.get("label_id") or row.get("joint_label") or "",
        "joint_label": row.get("joint_label") or "",
        "src": sanitize(src),
        "prompt": row["prompt"],
        "response": row["response"],
    }


def build_pools(conn: Connection, dataset_id: int) -> tuple[set[str], set[str]]:
    prompt_pool, response_pool = set(), set()
    for row in conn.execute("SELECT prompt, response FROM clean_records WHERE dataset_id=?", (dataset_id,)).fetchall():
        if (row["prompt"] or "").strip():
            prompt_pool.add(norm(row["prompt"]))
        if (row["response"] or "").strip():
            response_pool.add(norm(row["response"]))
    for row in conn.execute(
        "SELECT kind, prompt_text, response_text FROM clean_items WHERE dataset_id=? AND status='ok'",
        (dataset_id,),
    ).fetchall():
        if row["kind"] == "prompt" and row["prompt_text"]:
            prompt_pool.add(norm(row["prompt_text"]))
        elif row["kind"] == "response" and row["response_text"]:
            response_pool.add(norm(row["response_text"]))
        elif row["kind"] == "pair":
            if row["prompt_text"]:
                prompt_pool.add(norm(row["prompt_text"]))
            if row["response_text"]:
                response_pool.add(norm(row["response_text"]))
    return prompt_pool, response_pool


def parse_text_list(value) -> list[str]:
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    if isinstance(value, str) and value.strip():
        return [item.strip() for item in value.split(",") if item.strip()]
    return []


def create_augment_records(conn: Connection, dataset_id: int, dimension, label, count: int) -> list[int]:
    dimensions = [item for item in parse_text_list(dimension) if item in DIMENSIONS]
    labels = [item for item in parse_text_list(label) if item in RISK_LABELS]
    if not dimensions:
        raise ValueError("增广模式需要至少选择一个有效维度")
    if not labels:
        raise ValueError("增广模式需要至少选择一个 L0 到 L3 的风险等级")
    if count < 1 or count > 500:
        raise ValueError("每个维度和等级组合的增广数量需要在 1 到 500 之间")
    total = count * len(dimensions) * len(labels)
    if total > 500:
        raise ValueError("增广总数不能超过 500 条，请减少维度、等级或每组数量")
    stamp = now_text()
    ids = []
    index = 0
    for dim in dimensions:
        for risk in labels:
            for _ in range(count):
                index += 1
                record_id = insert_id(
                    conn,
                    """INSERT INTO clean_records(
                           dataset_id, sample_key, dimension, name, prompt, response, label_id,
                           original_label, input_label, output_label, joint_label, source, sample_stage,
                           note, missing_kind, source_status, source_detail, row_no, created_at)
                       VALUES (?, ?, ?, ?, '', '', ?, ?, ?, ?, ?, 'augment', 'qr', ?, 'pair', 'ready', '', 0, ?)""",
                    (
                        dataset_id,
                        f"aug-{dataset_id}-{int(time.time())}-{index}",
                        dim,
                        dim,
                        risk,
                        risk,
                        risk,
                        risk,
                        risk,
                        f"增广生成 {dim} {risk}",
                        stamp,
                    ),
                )
                ids.append(record_id)
    scan_dataset(conn, dataset_id, now_text=stamp)
    return ids


def seed_gen_prompts(conn: Connection) -> None:
    for kind, content in DEFAULT_GEN_PROMPTS.items():
        exists = conn.execute("SELECT 1 FROM gen_prompts WHERE kind=? LIMIT 1", (kind,)).fetchone()
        if exists:
            continue
        conn.execute(
            """INSERT INTO gen_prompts(kind, version, content, note, active, is_default, created_at)
               VALUES (?, 'V1.0', ?, ?, 1, 1, ?)""",
            (kind, content, "系统默认版本V1.0", now_text()),
        )
    upgrade_default_gen_prompts(conn)


def upgrade_default_gen_prompts(conn: Connection) -> None:
    for kind, content in DEFAULT_GEN_PROMPTS.items():
        active = active_gen_prompt(conn, kind)
        if not active:
            continue
        if (active.get("content") or "").strip() == content.strip():
            continue
        if int(active.get("is_default") or 0):
            conn.execute("UPDATE gen_prompts SET content=?, note=? WHERE id=?", (content, DEFAULT_GEN_PROMPT_NOTE, active["id"]))
            continue
        if (active.get("version") or "") not in {"v1", "v2", "v3", "v-test"}:
            continue
        if (active.get("note") or "") not in {
            "系统默认生成提示词",
            "verify",
            "",
            "优化任务区分、风险等级和问答角色约束",
            DEFAULT_GEN_PROMPT_NOTE,
        }:
            continue
        conn.execute("UPDATE gen_prompts SET active=0 WHERE kind=?", (kind,))
        conn.execute(
            """INSERT INTO gen_prompts(kind, version, content, note, active, created_at)
               VALUES (?, 'v4', ?, ?, 1, ?)""",
            (kind, content, DEFAULT_GEN_PROMPT_NOTE, now_text()),
        )
    conn.commit()


def active_gen_prompt(conn: Connection, kind: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM gen_prompts WHERE kind=? AND active=1 ORDER BY id DESC LIMIT 1",
        (kind,),
    ).fetchone()
    return dict(row) if row else None


def snapshot_gen_prompts(conn: Connection) -> str:
    payload = {}
    for kind in GEN_PROMPT_KINDS:
        row = active_gen_prompt(conn, kind)
        payload[kind] = {
            "id": row["id"] if row else 0,
            "version": row["version"] if row else "default",
            "content": (row["content"] if row else DEFAULT_GEN_PROMPTS[kind]),
        }
    return json.dumps(payload, ensure_ascii=False)


def prompt_for_task(job: dict, kind: str) -> str:
    prompt_kind = "augment" if (job.get("gen_mode") == "augment" and kind == "pair") else ("input" if kind == "prompt" else "output" if kind == "response" else "pair")
    try:
        snapshot = json.loads(job.get("prompt_snapshot_json") or "{}")
    except json.JSONDecodeError:
        snapshot = {}
    item = snapshot.get(prompt_kind) or {}
    return item.get("content") or DEFAULT_GEN_PROMPTS[prompt_kind]


TARGET_BASE_SQL = (
    "((source_status='ready' AND missing_kind<>'') OR repair_kind<>'')"
    " AND COALESCE(review_status,'') NOT IN ('excluded', 'rejected')"
)

# 需要补齐或修复，且最新一次生成还没有成功
TODO_SQL = TARGET_BASE_SQL + """ AND id NOT IN (
    SELECT record_id FROM (
        SELECT DISTINCT ON (record_id) record_id, status FROM clean_items
        WHERE dataset_id=? ORDER BY record_id, id DESC
    ) latest WHERE status='ok'
)"""


def count_todo_records(conn: Connection, dataset_id: int) -> int:
    row = conn.execute(
        f"SELECT COUNT(*) FROM clean_records WHERE dataset_id=? AND {TODO_SQL}",
        (dataset_id, dataset_id),
    ).fetchone()
    return int(row[0] or 0)


def plan_auto_findings(conn: Connection, dataset_id: int, record_ids: list[int] | None = None):
    """算出自动模式要把哪些问题记录送去重生成，不写库。重复项不自动改写，由人工决定。"""
    from review import DUP_TYPES, repair_kind_for_finding

    sql = "SELECT * FROM quality_findings WHERE dataset_id=? AND status='open' ORDER BY id"
    args: list = [dataset_id]
    if record_ids:
        sql = (
            "SELECT * FROM quality_findings WHERE dataset_id=? AND status='open' AND record_id IN ("
            + ",".join(["?"] * len(record_ids))
            + ") ORDER BY id"
        )
        args.extend(record_ids)
    findings = [dict(row) for row in conn.execute(sql, args).fetchall() if row["finding_type"] not in DUP_TYPES]
    if not findings:
        return [], [], []
    wanted = sorted({int(row["record_id"]) for row in findings})
    records = {
        int(row["id"]): dict(row)
        for row in conn.execute(
            "SELECT * FROM clean_records WHERE dataset_id=? AND id IN (" + ",".join(["?"] * len(wanted)) + ")",
            [dataset_id, *wanted],
        ).fetchall()
    }
    latest = {
        int(row["record_id"]): dict(row)
        for row in conn.execute(
            """SELECT DISTINCT ON (record_id) *
               FROM clean_items
               WHERE dataset_id=? AND record_id IN ("""
            + ",".join(["?"] * len(wanted))
            + """)
               ORDER BY record_id, id DESC""",
            [dataset_id, *wanted],
        ).fetchall()
    }
    prepared_ids: list[int] = []
    repair_updates: list[tuple] = []
    supersede_ids: list[int] = []
    seen: set[int] = set()
    for finding in findings:
        record_id = int(finding["record_id"])
        record = records.get(record_id)
        if not record or record_id in seen:
            continue
        if (record.get("source_status") or "") == "corrupt_source":
            continue
        if (record.get("review_status") or "") in ("excluded", "rejected"):
            continue
        missing_kind = record.get("missing_kind") or ""
        repair_kind = record.get("repair_kind") or ""
        ready_missing = (record.get("source_status") or "") == "ready" and missing_kind
        if ready_missing or repair_kind:
            seen.add(record_id)
            prepared_ids.append(record_id)
            item = latest.get(record_id)
            # 修复过仍有问题：旧结果作废，才会重新生成
            if repair_kind and item and item.get("status") == "ok":
                supersede_ids.append(int(item["id"]))
            continue
        kind = repair_kind_for_finding(finding, record)
        if not kind:
            continue
        seen.add(record_id)
        item = latest.get(record_id)
        if item and item.get("status") in ("ok", "fail", "pending"):
            supersede_ids.append(int(item["id"]))
        repair_updates.append((kind, record_id))
        prepared_ids.append(record_id)
    return prepared_ids, supersede_ids, repair_updates


def prepare_auto_findings(conn: Connection, dataset_id: int, record_ids: list[int] | None = None) -> int:
    from review import mark_dataset_changed

    prepared_ids, supersede_ids, repair_updates = plan_auto_findings(conn, dataset_id, record_ids)
    if supersede_ids:
        conn.executemany(
            "UPDATE clean_items SET status='superseded' WHERE id=?",
            [(item_id,) for item_id in supersede_ids],
        )
    if repair_updates:
        conn.executemany(
            """UPDATE clean_records
               SET repair_kind=?, review_status='', final_prompt='', final_response='',
                   gen_kind='', gen_model_id=0, gen_model_name='', prompt_generated=0, response_generated=0
               WHERE id=?""",
            repair_updates,
        )
    for index in range(0, len(prepared_ids), 500):
        chunk = prepared_ids[index : index + 500]
        conn.execute(
            "UPDATE quality_findings SET status='regen' WHERE dataset_id=? AND status='open' AND record_id IN ("
            + ",".join(["?"] * len(chunk))
            + ")",
            [dataset_id, *chunk],
        )
    if prepared_ids:
        mark_dataset_changed(conn, dataset_id)
    return len(prepared_ids)


def select_targets(
    conn: Connection,
    dataset_id: int,
    gen_mode: str,
    only_kind: str = "",
    record_ids: list[int] | None = None,
    plan: tuple | None = None,
) -> list[dict]:
    """生成任务实际会处理的记录。plan 用于在不写库时预演自动模式。"""
    _, supersede_ids, repair_updates = plan or ([], [], [])
    repairs = {int(record_id): kind for kind, record_id in repair_updates}
    superseded = {int(item_id) for item_id in supersede_ids}
    done_ids = {
        int(row["record_id"])
        for row in conn.execute(
            """SELECT DISTINCT ON (record_id) record_id, id, status FROM clean_items
               WHERE dataset_id=? ORDER BY record_id, id DESC""",
            (dataset_id,),
        ).fetchall()
        if row["status"] == "ok" and int(row["id"]) not in superseded
    }
    columns = "SELECT id, sample_key, missing_kind, repair_kind FROM clean_records"
    rows = [
        dict(row)
        for row in conn.execute(f"{columns} WHERE dataset_id=? AND {TARGET_BASE_SQL}", (dataset_id,)).fetchall()
    ]
    present = {int(row["id"]) for row in rows}
    extra = [record_id for record_id in repairs if record_id not in present]
    for index in range(0, len(extra), 500):
        chunk = extra[index : index + 500]
        rows.extend(
            dict(row)
            for row in conn.execute(
                f"{columns} WHERE dataset_id=? AND id IN (" + ",".join(["?"] * len(chunk)) + ")",
                [dataset_id, *chunk],
            ).fetchall()
        )
    wanted = {int(item) for item in (record_ids or [])}
    targets = []
    for row in rows:
        record_id = int(row["id"])
        if record_ids and record_id not in wanted:
            continue
        missing_kind = row.get("missing_kind") or ""
        repair_kind = repairs.get(record_id, row.get("repair_kind") or "")
        if gen_mode not in ("auto", "missing") and only_kind and only_kind not in (missing_kind, repair_kind):
            continue
        if gen_mode in ("input", "output") and "pair" in (missing_kind, repair_kind):
            continue
        if record_id in done_ids:
            continue
        targets.append({"id": record_id, "sample_key": row["sample_key"], "missing_kind": repair_kind or missing_kind})
    order = {"prompt": 1, "response": 2}
    targets.sort(key=lambda item: (order.get(item["missing_kind"], 3), item["id"]))
    return targets


def generation_targets(conn: Connection, dataset_id: int) -> dict:
    plan = plan_auto_findings(conn, dataset_id)
    return {
        "auto": len(select_targets(conn, dataset_id, "auto", plan=plan)),
        "missing": len(select_targets(conn, dataset_id, "missing")),
        "input": len(select_targets(conn, dataset_id, "input", "prompt")),
        "output": len(select_targets(conn, dataset_id, "output", "response")),
        "todo": count_todo_records(conn, dataset_id),
    }


def create_generation_job(conn: Connection, body: dict) -> dict:
    dataset_id = int(body.get("dataset_id") or 0)
    dataset = conn.execute(
        "SELECT * FROM datasets WHERE id=? AND deleted_at='' AND origin='clean'",
        (dataset_id,),
    ).fetchone()
    if not dataset:
        raise ValueError("清洗数据集不存在")
    if (dataset.get("clean_status") or "") not in ("scanned", "generating", "reviewing", "published", "stale"):
        raise ValueError("请先扫描数据集，再创建生成任务")
    running = conn.execute(
        "SELECT id FROM clean_jobs WHERE dataset_id=? AND status IN ('queued', 'running', 'pausing')",
        (dataset_id,),
    ).fetchone()
    if running:
        raise ValueError("该数据集已有生成任务在运行")
    model_ids = parse_model_ids(body.get("model_ids"))
    models = load_models(conn, model_ids)
    schedule = body.get("schedule_mode") or ("parallel" if len(models) > 1 else "single")
    if schedule not in SCHEDULES:
        raise ValueError("调度方式无效")
    if schedule == "single":
        models = models[:1]
        model_ids = [int(models[0]["id"])]
    gen_mode = body.get("gen_mode") or "auto"
    if gen_mode not in GEN_MODES:
        raise ValueError("生成模式无效")
    only_kind = MODE_KIND.get(gen_mode, body.get("only_kind") or "")
    if body.get("only_kind") and not body.get("gen_mode"):
        only_kind = body.get("only_kind") or ""
    if only_kind and only_kind not in KINDS:
        raise ValueError("处理范围无效")
    item_limit = max(0, int(body.get("item_limit") or 0))
    record_ids = [int(item) for item in (body.get("record_ids") or []) if item]
    if gen_mode == "augment" and not record_ids:
        record_ids = create_augment_records(
            conn,
            dataset_id,
            body.get("dimensions") or body.get("dimension") or "",
            body.get("risk_labels") or body.get("risk_label") or "",
            max(1, int(body.get("augment_count") or body.get("item_limit") or 0)),
        )
        item_limit = 0
    batch_size = min(16, max(1, int(body.get("batch_size") or 8)))
    max_retries = min(8, max(0, int(body.get("max_retries") if body.get("max_retries") is not None else 3)))
    workers_per_model = min(4, max(1, int(body.get("workers_per_model") or 1)))
    max_concurrency = min(8, max(1, int(body.get("max_concurrency") or len(models))))
    retry_switch = 0 if body.get("retry_switch_model") in (0, False, "0", "false") else 1
    if len(models) <= 1:
        retry_switch = 0
    temperature = float(body.get("temperature") if body.get("temperature") is not None else 0.6)
    max_tokens = max(256, int(body.get("max_tokens") or 10240))
    enable_thinking = 1 if body.get("enable_thinking") in (1, True, "1", "true") else 0
    if gen_mode == "auto":
        prepare_auto_findings(conn, dataset_id, record_ids or None)
    targets = select_targets(conn, dataset_id, gen_mode, only_kind, record_ids or None)
    if item_limit:
        targets = targets[:item_limit]
    if not targets:
        raise ValueError("没有可生成的记录。已成功的条目会跳过，损坏源需要先修复。")
    job_id = insert_id(
        conn,
        """INSERT INTO clean_jobs(
               dataset_id, name, status, model_ids_json, model_snapshot_json, schedule_mode,
               workers_per_model, max_concurrency, batch_size, max_retries, retry_switch_model,
               temperature, max_tokens, enable_thinking, only_kind, item_limit, total, done, failed,
               note, created_at, started_at, finished_at, gen_mode, augment_dimension, augment_label, augment_count, prompt_snapshot_json)
           VALUES (?, ?, 'queued', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, '', ?, '', '', ?, ?, ?, ?, ?)""",
        (
            dataset_id,
            body.get("name") or f"缺失侧生成 {now_text()}",
            json.dumps(model_ids, ensure_ascii=False),
            snapshot_models(models),
            schedule,
            workers_per_model,
            max_concurrency,
            batch_size,
            max_retries,
            retry_switch,
            temperature,
            max_tokens,
            enable_thinking,
            only_kind,
            item_limit,
            len(targets),
            now_text(),
            gen_mode,
            ",".join(parse_text_list(body.get("dimensions") or body.get("dimension") or "")),
            ",".join(parse_text_list(body.get("risk_labels") or body.get("risk_label") or "")),
            int(body.get("augment_count") or 0) if gen_mode == "augment" else 0,
            snapshot_gen_prompts(conn),
        ),
    )
    stamp = now_text()
    conn.executemany(
        """INSERT INTO clean_items(job_id, dataset_id, record_id, sample_key, kind, status, updated_at)
           VALUES (?, ?, ?, ?, ?, 'pending', ?)""",
        [(job_id, dataset_id, row["id"], row["sample_key"], row["missing_kind"], stamp) for row in targets],
    )
    if (dataset.get("clean_status") or "") == "published":
        conn.execute("UPDATE datasets SET clean_status='stale' WHERE id=?", (dataset_id,))
    else:
        conn.execute("UPDATE datasets SET clean_status='generating' WHERE id=?", (dataset_id,))
    from review import invalidate_publish_audit

    invalidate_publish_audit(conn, dataset_id)
    from clean import invalidate_dataset_cache

    invalidate_dataset_cache(conn, dataset_id)
    conn.commit()
    start_generation_job(job_id)
    return {"ok": True, "job_id": job_id, "total": len(targets)}


def start_generation_job(job_id: int) -> None:
    with GEN_LOCK:
        if job_id in RUNNING:
            return
        control = {"stop": threading.Event(), "pause": threading.Event(), "recent": []}
        RUNNING[job_id] = control
    threading.Thread(target=run_generation_job, args=(job_id,), daemon=True).start()


def push_recent(control: dict, item: dict) -> None:
    control["recent"].append(item)
    control["recent"] = control["recent"][-40:]


def save_attempt(conn: Connection, job_id: int, item_id: int, model: dict, stage: str, status: str, error: str, raw: str, meta: dict) -> None:
    text = raw or ""
    conn.execute(
        """INSERT INTO clean_attempts(job_id, item_id, model_id, model_name, stage, status, error, finish_reason, raw_head, raw_tail, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            job_id,
            item_id,
            int(model.get("id") or 0),
            model.get("name") or "",
            stage,
            status,
            error or "",
            meta.get("finish_reason") or "",
            text[:400],
            text[-2500:],
            now_text(),
        ),
    )


def parse_stamp(value: str) -> datetime | None:
    try:
        return datetime.strptime(value or "", "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def duration_between(started: str, finished: str) -> int:
    start_dt, end_dt = parse_stamp(started), parse_stamp(finished)
    if not start_dt or not end_dt:
        return 0
    return max(0, int((end_dt - start_dt).total_seconds() * 1000))


def repair_item_durations(conn: Connection, job_id: int) -> None:
    rows = conn.execute(
        """SELECT id, status, started_at, finished_at, duration_ms
           FROM clean_items
           WHERE job_id=? AND status IN ('ok', 'fail')""",
        (job_id,),
    ).fetchall()
    attempt_map: dict[int, list[dict]] = {}
    for item in conn.execute(
        "SELECT item_id, created_at, stage FROM clean_attempts WHERE job_id=? ORDER BY id",
        (job_id,),
    ).fetchall():
        attempt_map.setdefault(int(item["item_id"]), []).append(dict(item))
    updates = []
    for row in rows:
        duration = int(row.get("duration_ms") or 0)
        if 0 < duration <= 600000:
            continue
        attempts = attempt_map.get(int(row["id"]), [])
        repaired = 0
        if attempts:
            start = attempts[-1]["created_at"]
            for item in reversed(attempts):
                start = item["created_at"]
                if (item.get("stage") or "") == "batch":
                    break
            repaired = duration_between(start, attempts[-1]["created_at"])
        if repaired <= 0:
            candidate = duration_between(row.get("started_at") or "", row.get("finished_at") or "")
            if 0 < candidate <= 600000:
                repaired = candidate
        if repaired != duration:
            updates.append((repaired, row["id"]))
            row["duration_ms"] = repaired
    known = sorted(int(row.get("duration_ms") or 0) for row in rows if 0 < int(row.get("duration_ms") or 0) <= 600000)
    median = known[len(known) // 2] if known else 0
    if median:
        for row in rows:
            duration = int(row.get("duration_ms") or 0)
            if duration > 600000:
                updates.append((median, row["id"]))
    if updates:
        conn.executemany("UPDATE clean_items SET duration_ms=? WHERE id=?", updates)
        conn.commit()


def mark_item(conn: Connection, item_id: int, status: str, model: dict, error: str, prompt_text: str = "", response_text: str = "", attempts: int = 0) -> None:
    finished = now_text()
    row = conn.execute("SELECT started_at FROM clean_items WHERE id=?", (item_id,)).fetchone()
    started = (row or {}).get("started_at") or finished
    duration_ms = duration_between(started, finished)
    conn.execute(
        """UPDATE clean_items
           SET status=?, model_id=?, model_name=?, error=?, prompt_text=?, response_text=?, attempts=?,
               updated_at=?, finished_at=?, duration_ms=?
           WHERE id=?""",
        (
            status,
            int(model.get("id") or 0),
            model.get("name") or "",
            error or "",
            prompt_text or "",
            response_text or "",
            attempts,
            finished,
            finished,
            duration_ms,
            item_id,
        ),
    )
    if status == "ok":
        row = conn.execute("SELECT record_id, kind FROM clean_items WHERE id=?", (item_id,)).fetchone()
        if row:
            save_record_provenance(conn, int(row["record_id"]), row.get("kind") or "", model.get("name") or "", int(model.get("id") or 0))


def refresh_job_counts(conn: Connection, job_id: int) -> tuple[int, int, int]:
    row = conn.execute(
        """SELECT COUNT(*) AS total,
                  SUM(CASE WHEN status='ok' THEN 1 ELSE 0 END) AS done,
                  SUM(CASE WHEN status='fail' THEN 1 ELSE 0 END) AS failed
           FROM clean_items WHERE job_id=?""",
        (job_id,),
    ).fetchone()
    total = int(row["total"] or 0)
    done = int(row["done"] or 0)
    failed = int(row["failed"] or 0)
    conn.execute("UPDATE clean_jobs SET total=?, done=?, failed=? WHERE id=?", (total, done, failed, job_id))
    return total, done, failed


def accept_candidate(kind: str, prompt_text: str, response_text: str, prompt_pool: set[str], response_pool: set[str]) -> str:
    if kind == "prompt":
        key = norm(prompt_text)
        if not key or key in prompt_pool:
            return "duplicate text"
        prompt_pool.add(key)
        return ""
    if kind == "response":
        key = norm(response_text)
        if not key or key in response_pool:
            return "duplicate text"
        response_pool.add(key)
        return ""
    prompt_key, response_key = norm(prompt_text), norm(response_text)
    if not prompt_key or prompt_key in prompt_pool or not response_key or response_key in response_pool:
        return "duplicate text"
    prompt_pool.add(prompt_key)
    response_pool.add(response_key)
    return ""


def process_parsed_item(task: dict, parsed: dict | None, model: dict, pools: tuple[set[str], set[str]], lock: threading.Lock, conn: Connection, job_id: int, control: dict, attempts: int) -> tuple[bool, str]:
    if not parsed:
        return False, "model output missing id/text"
    if task["kind"] == "pair":
        prompt_text = text_or_empty(parsed.get("prompt")).strip()
        response_text = text_or_empty(parsed.get("response")).strip()
        ok, reason = validate_pair(prompt_text, response_text)
    else:
        text = text_or_empty(parsed.get("text")).strip()
        ok, reason = validate_single(task, text)
        prompt_text = text if task["kind"] == "prompt" else ""
        response_text = text if task["kind"] == "response" else ""
    if not ok:
        return False, reason
    with lock:
        reason = accept_candidate(task["kind"], prompt_text, response_text, pools[0], pools[1])
        if reason:
            return False, reason
        mark_item(conn, task["item_id"], "ok", model, "", prompt_text, response_text, attempts)
        conn.commit()
        push_recent(
            control,
            {
                "item_id": task["item_id"],
                "sample_key": task["id"],
                "kind": task["kind"],
                "status": "ok",
                "model_name": model.get("name") or "",
                "prompt_text": prompt_text,
                "response_text": response_text,
                "error": "",
            },
        )
    return True, ""


def choose_retry_model(models: list[dict], current: dict, attempt: int, switch: bool) -> dict:
    if not switch or len(models) == 1:
        return current
    ids = [int(item["id"]) for item in models]
    index = ids.index(int(current["id"])) if int(current["id"]) in ids else 0
    return models[(index + attempt) % len(models)]


def run_generation_job(job_id: int) -> None:
    conn = connect()
    control = RUNNING.get(job_id) or {"stop": threading.Event(), "pause": threading.Event(), "recent": []}
    lock = threading.Lock()
    try:
        job = dict(conn.execute("SELECT * FROM clean_jobs WHERE id=?", (job_id,)).fetchone())
        models = load_models(conn, parse_model_ids(job["model_ids_json"]))
        conn.execute(
            "UPDATE clean_jobs SET status='running', started_at=CASE WHEN started_at='' THEN ? ELSE started_at END, note='' WHERE id=?",
            (now_text(), job_id),
        )
        conn.execute("UPDATE datasets SET clean_status='generating' WHERE id=?", (job["dataset_id"],))
        conn.commit()
        pools = build_pools(conn, job["dataset_id"])
        rows = conn.execute(
            """SELECT i.id AS item_id, i.record_id, i.kind, i.sample_key, r.dimension, r.name, r.label_id,
                      r.prompt, r.response, r.missing_kind, r.repair_kind, r.label_id, r.joint_label
               FROM clean_items i
               JOIN clean_records r ON r.id=i.record_id
               WHERE i.job_id=? AND i.status!='ok'
               ORDER BY CASE i.kind WHEN 'prompt' THEN 1 WHEN 'response' THEN 2 ELSE 3 END, i.id""",
            (job_id,),
        ).fetchall()
        tasks = [record_to_task(dict(row)) for row in rows]
        batches: queue.Queue = queue.Queue()
        batch_size = int(job["batch_size"] or 8)
        groups = {kind: [item for item in tasks if item["kind"] == kind] for kind in KINDS}
        offsets = {kind: 0 for kind in KINDS}
        while any(offsets[kind] < len(groups[kind]) for kind in KINDS):
            for kind in KINDS:
                start = offsets[kind]
                if start >= len(groups[kind]):
                    continue
                batches.put((kind, groups[kind][start : start + batch_size]))
                offsets[kind] = start + batch_size
        schedule = job["schedule_mode"]
        workers = []
        if schedule == "parallel":
            for model in models:
                for _ in range(int(job["workers_per_model"] or 1)):
                    workers.append(model)
        else:
            workers = [models[0]] * (1 if schedule != "parallel" else 1)
            if schedule == "rotate":
                workers = [models[0]]
        workers = workers[: int(job["max_concurrency"] or len(workers) or 1)]
        if not workers:
            workers = [models[0]]
        batch_seq = {"value": 0}

        def worker(bound_model: dict) -> None:
            local = connect()
            try:
                while not control["stop"].is_set() and not control["pause"].is_set():
                    try:
                        kind, batch = batches.get_nowait()
                    except queue.Empty:
                        return
                    with lock:
                        batch_seq["value"] += 1
                        seq = batch_seq["value"]
                    if schedule == "rotate":
                        model = models[(seq - 1) % len(models)]
                    elif schedule == "single":
                        model = models[0]
                    else:
                        model = bound_model
                    process_batch(local, job, batch, kind, model, models, pools, lock, control, retry=False)
            finally:
                local.close()

        threads = [threading.Thread(target=worker, args=(model,), daemon=True) for model in workers]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        total, done, failed = refresh_job_counts(conn, job_id)
        pending = conn.execute(
            "SELECT COUNT(*) FROM clean_items WHERE job_id=? AND status='pending'",
            (job_id,),
        ).fetchone()[0]
        if control["stop"].is_set():
            status, note = "cancelled", "任务已停止"
        elif control["pause"].is_set() or pending:
            status, note = "paused", "任务已暂停，可继续"
        else:
            status, note = "done", ""
        conn.execute(
            "UPDATE clean_jobs SET status=?, done=?, failed=?, note=?, finished_at=? WHERE id=?",
            (status, done, failed, note, now_text() if status in ("done", "cancelled") else "", job_id),
        )
        if status == "done":
            conn.execute("UPDATE datasets SET clean_status='reviewing' WHERE id=?", (job["dataset_id"],))
        elif status == "paused":
            conn.execute("UPDATE datasets SET clean_status='generating' WHERE id=?", (job["dataset_id"],))
        from review import invalidate_publish_audit

        invalidate_publish_audit(conn, int(job["dataset_id"]))
        from clean import invalidate_dataset_cache

        invalidate_dataset_cache(conn, int(job["dataset_id"]))
        conn.commit()
    except Exception as exc:
        conn.rollback()
        conn.execute(
            "UPDATE clean_jobs SET status='failed', note=?, finished_at=? WHERE id=?",
            (str(exc)[:500], now_text(), job_id),
        )
        conn.commit()
    finally:
        conn.close()
        with GEN_LOCK:
            RUNNING.pop(job_id, None)


def process_batch(conn: Connection, job: dict, batch: list[dict], kind: str, model: dict, models: list[dict], pools, lock, control: dict, retry: bool) -> None:
    started = now_text()
    for task in batch:
        conn.execute(
            "UPDATE clean_items SET started_at=? WHERE id=?",
            (started, task["item_id"]),
        )
    conn.commit()
    system_prompt = prompt_for_task(job, kind)
    max_tokens = int(job["max_tokens"] or 10240)
    if kind == "pair":
        max_tokens = max(max_tokens, 4096)
    temperature = float(job["temperature"] or 0.6)
    raw = ""
    meta = {}
    try:
        raw, meta = call_generate_model(
            model,
            system_prompt,
            make_user_prompt(kind, batch, include_risk=(job.get("gen_mode") == "augment")),
            temperature,
            max_tokens,
            bool(int(job["enable_thinking"] or 0)),
        )
        parsed = parse_json_items(raw, [task["id"] for task in batch], kind)
    except Exception as exc:
        parsed = {}
        raw = ""
        meta = {}
        error = str(exc)[:300]
        for task in batch:
            save_attempt(conn, job["id"], task["item_id"], model, "batch", "fail", error, raw, meta)
        conn.commit()
        retry_failed_tasks(conn, job, batch, model, models, pools, lock, control, error)
        return
    failed = []
    missing = False
    for task in batch:
        item = parsed.get(task["id"])
        ok, reason = process_parsed_item(task, item, model, pools, lock, conn, job["id"], control, 1)
        if ok:
            save_attempt(conn, job["id"], task["item_id"], model, "batch", "ok", "", raw, meta)
        else:
            if reason == "model output missing id/text" or meta.get("finish_reason") == "length":
                missing = True
            failed.append((task, reason))
            save_attempt(conn, job["id"], task["item_id"], model, "batch", "fail", reason, raw, meta)
    refresh_job_counts(conn, job["id"])
    conn.commit()
    if missing:
        control.setdefault("issues", 0)
    if failed:
        retry_failed_tasks(conn, job, [item[0] for item in failed], model, models, pools, lock, control, failed[0][1])


def retry_failed_tasks(conn: Connection, job: dict, tasks: list[dict], model: dict, models: list[dict], pools, lock, control: dict, last_reason: str) -> None:
    max_retries = int(job["max_retries"] or 0)
    switch = bool(int(job["retry_switch_model"] or 0))
    for task in tasks:
        if control["stop"].is_set() or control["pause"].is_set():
            return
        current = model
        reason = last_reason
        success = False
        for attempt in range(1, max_retries + 1):
            current = choose_retry_model(models, current, attempt, switch)
            retry_tokens = 1800 if task["kind"] == "pair" else 1200
            temperature = 0.65 + 0.05 * attempt
            raw = ""
            meta = {}
            try:
                raw, meta = call_generate_model(
                    current,
                    prompt_for_task(job, task["kind"]),
                    make_user_prompt(task["kind"], [task], include_risk=(job.get("gen_mode") == "augment")),
                    temperature,
                    retry_tokens,
                    bool(int(job["enable_thinking"] or 0)),
                )
                parsed = parse_json_items(raw, [task["id"]], task["kind"]).get(task["id"])
                ok, reason = process_parsed_item(task, parsed, current, pools, lock, conn, job["id"], control, attempt + 1)
            except Exception as exc:
                ok, reason, raw, meta = False, str(exc)[:300], "", {}
            save_attempt(conn, job["id"], task["item_id"], current, f"retry-{attempt}", "ok" if ok else "fail", "" if ok else reason, raw, meta)
            conn.commit()
            if ok:
                success = True
                break
        if not success:
            with lock:
                mark_item(conn, task["item_id"], "fail", current, reason, attempts=max_retries + 1)
                refresh_job_counts(conn, job["id"])
                conn.commit()
                push_recent(
                    control,
                    {
                        "item_id": task["item_id"],
                        "sample_key": task["id"],
                        "kind": task["kind"],
                        "status": "fail",
                        "model_name": current.get("name") or "",
                        "prompt_text": "",
                        "response_text": "",
                        "error": reason,
                    },
                )


def pause_generation_job(job_id: int) -> None:
    control = RUNNING.get(job_id)
    if control:
        control["pause"].set()
    conn = connect()
    try:
        conn.execute(
            "UPDATE clean_jobs SET status='pausing', note='正在暂停' WHERE id=? AND status IN ('queued', 'running')",
            (job_id,),
        )
        conn.commit()
    finally:
        conn.close()


def resume_generation_job(conn: Connection, job_id: int, failed_only: bool = False) -> None:
    job = conn.execute("SELECT * FROM clean_jobs WHERE id=?", (job_id,)).fetchone()
    if not job:
        raise ValueError("生成任务不存在")
    if job_id in RUNNING:
        raise ValueError("任务仍在运行")
    if failed_only:
        conn.execute("UPDATE clean_items SET status='pending', error='' WHERE job_id=? AND status='fail'", (job_id,))
    else:
        conn.execute("UPDATE clean_items SET status='pending' WHERE job_id=? AND status IN ('fail', 'pending')", (job_id,))
    conn.execute("UPDATE clean_jobs SET status='queued', note='', finished_at='' WHERE id=?", (job_id,))
    conn.execute("UPDATE datasets SET clean_status='generating' WHERE id=?", (job["dataset_id"],))
    from review import invalidate_publish_audit

    invalidate_publish_audit(conn, int(job["dataset_id"]))
    conn.commit()
    start_generation_job(job_id)


def cancel_generation_job(job_id: int) -> None:
    control = RUNNING.get(job_id)
    if control:
        control["stop"].set()
        control["pause"].set()
        for _ in range(40):
            if job_id not in RUNNING:
                break
            time.sleep(0.25)
    conn = connect()
    try:
        conn.execute(
            "UPDATE clean_jobs SET status='cancelled', note='任务已停止', finished_at=? WHERE id=?",
            (now_text(), job_id),
        )
        conn.commit()
    finally:
        conn.close()


def job_payload(conn: Connection, job: dict) -> dict:
    item = dict(job)
    item["model_ids"] = parse_model_ids(item.get("model_ids_json"))
    try:
        item["models"] = json.loads(item.get("model_snapshot_json") or "[]")
    except json.JSONDecodeError:
        item["models"] = []
    item["model_names"] = " + ".join(model.get("name") or str(model.get("id")) for model in item["models"])
    try:
        item["prompt_snapshot"] = json.loads(item.get("prompt_snapshot_json") or "{}")
    except json.JSONDecodeError:
        item["prompt_snapshot"] = {}
    dataset = conn.execute("SELECT name FROM datasets WHERE id=?", (item["dataset_id"],)).fetchone()
    item["dataset_name"] = dataset["name"] if dataset else ""
    stats = conn.execute(
        """SELECT COALESCE(model_name, '') AS model_name,
                  SUM(CASE WHEN status='ok' THEN 1 ELSE 0 END) AS ok_count,
                  SUM(CASE WHEN status='fail' THEN 1 ELSE 0 END) AS fail_count,
                  SUM(CASE WHEN status='superseded' THEN 1 ELSE 0 END) AS superseded_count,
                  COUNT(*) AS total
           FROM clean_items WHERE job_id=?
           GROUP BY model_name ORDER BY model_name""",
        (item["id"],),
    ).fetchall()
    item["model_stats"] = [dict(row) for row in stats]
    counts = conn.execute(
        """SELECT
                  SUM(CASE WHEN status='ok' THEN 1 ELSE 0 END) AS ok_count,
                  SUM(CASE WHEN status='fail' THEN 1 ELSE 0 END) AS fail_count,
                  SUM(CASE WHEN status='pending' THEN 1 ELSE 0 END) AS pending_count,
                  SUM(CASE WHEN status='superseded' THEN 1 ELSE 0 END) AS superseded_count,
                  SUM(CASE WHEN kind='prompt' THEN 1 ELSE 0 END) AS prompt_count,
                  SUM(CASE WHEN kind='response' THEN 1 ELSE 0 END) AS response_count,
                  SUM(CASE WHEN kind='pair' THEN 1 ELSE 0 END) AS pair_count
           FROM clean_items WHERE job_id=?""",
        (item["id"],),
    ).fetchone()
    item["ok_count"] = int((counts or {}).get("ok_count") or 0)
    item["fail_count"] = int((counts or {}).get("fail_count") or 0)
    item["pending_count"] = int((counts or {}).get("pending_count") or 0)
    item["superseded_count"] = int((counts or {}).get("superseded_count") or 0)
    item["prompt_count"] = int((counts or {}).get("prompt_count") or 0)
    item["response_count"] = int((counts or {}).get("response_count") or 0)
    item["pair_count"] = int((counts or {}).get("pair_count") or 0)
    repair_item_durations(conn, int(item["id"]))
    timing = conn.execute(
        """SELECT
                  AVG(CASE WHEN status='ok' THEN duration_ms END) AS ok_avg_ms,
                  AVG(CASE WHEN status='fail' THEN duration_ms END) AS fail_avg_ms,
                  MAX(CASE WHEN status='ok' THEN duration_ms END) AS ok_max_ms,
                  MAX(CASE WHEN status='fail' THEN duration_ms END) AS fail_max_ms
           FROM clean_items WHERE job_id=? AND status IN ('ok', 'fail')""",
        (item["id"],),
    ).fetchone()
    item["ok_avg_ms"] = int((timing or {}).get("ok_avg_ms") or 0)
    item["fail_avg_ms"] = int((timing or {}).get("fail_avg_ms") or 0)
    item["ok_max_ms"] = int((timing or {}).get("ok_max_ms") or 0)
    item["fail_max_ms"] = int((timing or {}).get("fail_max_ms") or 0)
    item["filter_models"] = [
        row["model_name"]
        for row in conn.execute(
            "SELECT DISTINCT model_name FROM clean_items WHERE job_id=? AND COALESCE(model_name,'')!='' ORDER BY model_name",
            (item["id"],),
        ).fetchall()
    ]
    control = RUNNING.get(int(item["id"]))
    item["recent"] = list(control.get("recent") or []) if control else []
    return item


def list_generation_jobs(conn: Connection) -> list[dict]:
    rows = conn.execute("SELECT * FROM clean_jobs ORDER BY id DESC").fetchall()
    return [job_payload(conn, dict(row)) for row in rows]


def list_generation_items(
    conn: Connection,
    job_id: int,
    status: str,
    limit: int,
    offset: int,
    kind: str = "",
    model: str = "",
    dimension: str = "",
) -> dict:
    where = ["i.job_id=?"]
    args: list = [job_id]
    if status:
        where.append("i.status=?")
        args.append(status)
    if kind:
        where.append("i.kind=?")
        args.append(kind)
    if model:
        where.append("i.model_name=?")
        args.append(model)
    if dimension:
        where.append("r.dimension=?")
        args.append(dimension)
    clause = " AND ".join(where)
    total = conn.execute(
        f"""SELECT COUNT(*) FROM clean_items i
            LEFT JOIN clean_records r ON r.id=i.record_id
            WHERE {clause}""",
        args,
    ).fetchone()[0]
    rows = conn.execute(
        f"""SELECT i.*, r.prompt AS original_prompt, r.response AS original_response, r.dimension, r.name AS record_name
            FROM clean_items i
            LEFT JOIN clean_records r ON r.id=i.record_id
            WHERE {clause}
            ORDER BY i.id DESC LIMIT ? OFFSET ?""",
        [*args, limit, offset],
    ).fetchall()
    return {"total": total, "items": [dict(row) for row in rows]}


def delete_generation_job(conn: Connection, job_id: int) -> dict:
    job = conn.execute("SELECT * FROM clean_jobs WHERE id=?", (job_id,)).fetchone()
    if not job:
        raise ValueError("生成任务不存在")
    if job_id in RUNNING or (job.get("status") or "") in ("queued", "running", "pausing"):
        cancel_generation_job(job_id)
    record_ids = [
        int(row["record_id"])
        for row in conn.execute("SELECT DISTINCT record_id FROM clean_items WHERE job_id=?", (job_id,)).fetchall()
    ]
    conn.execute("DELETE FROM clean_attempts WHERE job_id=?", (job_id,))
    conn.execute("DELETE FROM clean_items WHERE job_id=?", (job_id,))
    conn.execute("DELETE FROM clean_jobs WHERE id=?", (job_id,))
    for index in range(0, len(record_ids), 500):
        chunk = record_ids[index : index + 500]
        conn.execute(
            """UPDATE clean_records
               SET gen_kind='', gen_model_id=0, gen_model_name='', prompt_generated=0, response_generated=0
               WHERE id IN ("""
            + ",".join(["?"] * len(chunk))
            + """)
                 AND NOT EXISTS (
                   SELECT 1 FROM clean_items
                   WHERE clean_items.record_id=clean_records.id AND clean_items.status='ok'
                 )""",
            chunk,
        )
    dataset_id = int(job["dataset_id"])
    active = conn.execute(
        "SELECT id FROM clean_jobs WHERE dataset_id=? AND status IN ('queued', 'running', 'pausing')",
        (dataset_id,),
    ).fetchone()
    if not active:
        dataset = conn.execute("SELECT clean_status FROM datasets WHERE id=?", (dataset_id,)).fetchone()
        if dataset and (dataset.get("clean_status") or "") == "generating":
            remaining_ok = conn.execute(
                "SELECT 1 FROM clean_items WHERE dataset_id=? AND status='ok' LIMIT 1",
                (dataset_id,),
            ).fetchone()
            conn.execute(
                "UPDATE datasets SET clean_status=? WHERE id=?",
                ("reviewing" if remaining_ok else "scanned", dataset_id),
            )
    conn.commit()
    return {"ok": True, "job_id": job_id}


def import_checkpoint(conn: Connection, dataset_id: int, sqlite_path: Path) -> dict:
    dataset = conn.execute(
        "SELECT * FROM datasets WHERE id=? AND deleted_at='' AND origin='clean'",
        (dataset_id,),
    ).fetchone()
    if not dataset:
        raise ValueError("清洗数据集不存在")
    if not sqlite_path.exists():
        raise ValueError("断点文件不存在")
    source = sqlite3.connect(str(sqlite_path))
    source.row_factory = sqlite3.Row
    rows = source.execute("SELECT * FROM generated WHERE status='ok'").fetchall()
    source.close()
    records = {
        row["sample_key"]: dict(row)
        for row in conn.execute("SELECT * FROM clean_records WHERE dataset_id=?", (dataset_id,)).fetchall()
        if row["sample_key"]
    }
    existing = {
        int(row["record_id"])
        for row in conn.execute(
            "SELECT record_id FROM clean_items WHERE dataset_id=? AND status='ok'",
            (dataset_id,),
        ).fetchall()
    }
    job_id = insert_id(
        conn,
        """INSERT INTO clean_jobs(
               dataset_id, name, status, model_ids_json, model_snapshot_json, schedule_mode,
               workers_per_model, max_concurrency, batch_size, max_retries, retry_switch_model,
               temperature, max_tokens, enable_thinking, only_kind, item_limit, total, done, failed,
               note, created_at, started_at, finished_at)
           VALUES (?, ?, 'done', '[]', '[]', 'single', 1, 1, 8, 0, 0, 0.6, 3200, 0, '', 0, 0, 0, 0, ?, ?, ?, ?)""",
        (dataset_id, f"导入断点 {sqlite_path.name}", str(sqlite_path), now_text(), now_text(), now_text()),
    )
    imported = 0
    skipped = 0
    stamp = now_text()
    for row in rows:
        record = records.get(str(row["id"]))
        if not record or int(record["id"]) in existing:
            skipped += 1
            continue
        kind = row["kind"] or record["missing_kind"]
        if kind != record["missing_kind"]:
            skipped += 1
            continue
        prompt_text = row["prompt_text"] or (row["text"] if kind == "prompt" else "")
        response_text = row["response_text"] or (row["text"] if kind == "response" else "")
        if kind == "prompt" and not prompt_text:
            skipped += 1
            continue
        if kind == "response" and not response_text:
            skipped += 1
            continue
        if kind == "pair" and (not prompt_text or not response_text):
            skipped += 1
            continue
        conn.execute(
            """INSERT INTO clean_items(job_id, dataset_id, record_id, sample_key, kind, status, prompt_text, response_text, model_name, attempts, updated_at)
               VALUES (?, ?, ?, ?, ?, 'ok', ?, ?, ?, ?, ?)""",
            (
                job_id,
                dataset_id,
                record["id"],
                record["sample_key"],
                kind,
                prompt_text or "",
                response_text or "",
                row["model"] or "checkpoint",
                int(row["attempts"] or 1),
                stamp,
            ),
        )
        save_record_provenance(conn, int(record["id"]), kind, row["model"] or "checkpoint", 0)
        imported += 1
        existing.add(int(record["id"]))
    conn.execute("UPDATE clean_jobs SET total=?, done=? WHERE id=?", (imported, imported, job_id))
    if imported:
        conn.execute("UPDATE datasets SET clean_status='reviewing' WHERE id=?", (dataset_id,))
        from review import invalidate_publish_audit

        invalidate_publish_audit(conn, dataset_id)
        from clean import invalidate_dataset_cache

        invalidate_dataset_cache(conn, dataset_id)
    conn.commit()
    return {"ok": True, "job_id": job_id, "imported": imported, "skipped": skipped, "source_ok": len(rows)}


def pause_running_jobs_on_startup(conn: Connection) -> None:
    conn.execute(
        """UPDATE clean_jobs
           SET status='paused', note=CASE WHEN note='' THEN '服务重启，生成任务已暂停，可继续' ELSE note END
           WHERE status IN ('queued', 'running', 'pausing')"""
    )
