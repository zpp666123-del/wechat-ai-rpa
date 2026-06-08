# WeChat AI RPA Console
# Non-invasive local automation: screenshot -> AI analysis -> AI reply -> optional desktop input

from __future__ import annotations

import argparse
import base64
import ctypes
import hashlib
import io
import json
import os
import random
import re
import threading
import time
import unicodedata
import webbrowser
from collections import deque
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests


APP_DIR = Path(__file__).resolve().parent
CONFIG_PATH = APP_DIR / "config.json"
MAX_LOGS = 300
MAX_PROCESSED = 500
MAX_PENDING = 50
INTERNAL_TOKEN_RE = re.compile(r"__wechat_ai_(?:verify|sent_check)_\d+__")


DEFAULT_CONFIG: dict[str, Any] = {
    "api_base": "https://apihub.agnes-ai.com/v1",
    "api_key": "",
    "model": "agnes-2.0-flash",
    "vision_model": "",
    "temperature": 0.7,
    "max_tokens": 240,
    "system_prompt": "你是号主本人的微信代聊助手。目标不是回答问题，而是像号主本人在线聊天。你必须贴合号主的性格、关系边界和聊天习惯，不说自己是 AI，不解释规则。",
    "owner_profile": "",
    "owner_style": "短句为主，语气自然，熟人之间不要太正式。句末少用标点，不要每句都问问题。",
    "style_samples": "",
    "contact_profiles": "",
    "reply_rules": "1. 像号主本人，不像客服\n2. 看关系和上下文，不逐条机械回复\n3. 可以对方几句后只接一个重点\n4. 1 到 2 条微信气泡，换行分隔\n5. 拿不准就含糊一点或短问一句\n6. 涉及钱、验证码、隐私、承诺和决定时不代答",
    "reply_template": "你正在替号主本人微信聊天\n\n号主设定：\n{owner_profile}\n\n号主聊天习惯：\n{owner_style}\n\n号主聊天样本：\n{style_samples}\n\n聊天对象与关系：\n{contact_profile}\n\n最近上下文：\n{context}\n\n{contact} 这一轮说：\n{message}\n\n当前时间：{now}\n\n按号主本人的习惯自然接话。不要逐条答题，不要解释。输出 1 到 2 条微信气泡，多条用换行分隔。",
    "context_messages": 8,
    "reply_wait_seconds": 7.0,
    "max_batch_messages": 4,
    "max_reply_bubbles": 2,
    "bubble_delay_min": 0.8,
    "bubble_delay_max": 2.0,
    "vision_rules": "整屏理解当前聊天区可见上下文，重点合并底部附近对方连续消息，不要只看最后一条。",
    "auto_reply_contacts": [],
    "all_contacts_reply": False,
    "excluded_contacts": [],
    "blocked_keywords": ["验证码", "转账", "收款", "银行卡", "密码"],
    "trigger_keywords": [],
    "wechat_window_keyword": "微信",
    "poll_interval": 3.0,
    "screenshot_interval": 2.0,
    "min_msg_interval": 30.0,
    "typing_delay_min": 0.03,
    "typing_delay_max": 0.09,
    "send_delay_min": 0.8,
    "send_delay_max": 2.4,
    "focus_delay": 0.25,
    "input_mode": "clipboard",
    "send_hotkey": "button",
    "dry_run": True,
    "require_confirmation": True,
    "enable_auto_send": False,
}


def now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def to_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on", "y"}
    return bool(value)


def to_float(value: Any, fallback: float, minimum: float | None = None) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError):
        result = fallback
    if minimum is not None:
        result = max(minimum, result)
    return result


def to_int(value: Any, fallback: int, minimum: int | None = None) -> int:
    try:
        result = int(value)
    except (TypeError, ValueError):
        result = fallback
    if minimum is not None:
        result = max(minimum, result)
    return result


def split_lines(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    if not value:
        return []
    return [item.strip() for item in str(value).replace(",", "\n").splitlines() if item.strip()]


def normalize_config(raw: dict[str, Any], existing: dict[str, Any] | None = None) -> dict[str, Any]:
    base = deepcopy(DEFAULT_CONFIG)
    if existing:
        base.update(existing)
    if raw:
        base.update(raw)

    if not str(base.get("api_key", "")).strip() and existing:
        base["api_key"] = existing.get("api_key", "")

    for key in ("auto_reply_contacts", "excluded_contacts", "blocked_keywords", "trigger_keywords"):
        base[key] = split_lines(base.get(key))

    for key in ("all_contacts_reply", "dry_run", "require_confirmation", "enable_auto_send"):
        base[key] = to_bool(base.get(key))

    for key, minimum in (
        ("temperature", 0.0),
        ("poll_interval", 0.8),
        ("screenshot_interval", 0.8),
        ("min_msg_interval", 0.0),
        ("typing_delay_min", 0.0),
        ("typing_delay_max", 0.0),
        ("send_delay_min", 0.0),
        ("send_delay_max", 0.0),
        ("focus_delay", 0.0),
        ("reply_wait_seconds", 0.0),
        ("bubble_delay_min", 0.0),
        ("bubble_delay_max", 0.0),
    ):
        base[key] = to_float(base.get(key), float(DEFAULT_CONFIG[key]), minimum)

    base["max_tokens"] = to_int(base.get("max_tokens"), int(DEFAULT_CONFIG["max_tokens"]), 1)
    base["context_messages"] = to_int(base.get("context_messages"), int(DEFAULT_CONFIG["context_messages"]), 0)
    base["max_batch_messages"] = to_int(base.get("max_batch_messages"), int(DEFAULT_CONFIG["max_batch_messages"]), 1)
    base["max_reply_bubbles"] = to_int(base.get("max_reply_bubbles"), int(DEFAULT_CONFIG["max_reply_bubbles"]), 1)
    base["api_base"] = str(base.get("api_base", "")).rstrip("/")
    base["model"] = str(base.get("model") or DEFAULT_CONFIG["model"]).strip()
    base["vision_model"] = str(base.get("vision_model") or "").strip()
    base["wechat_window_keyword"] = str(base.get("wechat_window_keyword") or "微信").strip()
    for key in (
        "system_prompt",
        "owner_profile",
        "owner_style",
        "style_samples",
        "contact_profiles",
        "reply_rules",
        "reply_template",
        "vision_rules",
    ):
        base[key] = str(base.get(key) or "")
    base["input_mode"] = "keyboard" if base.get("input_mode") == "keyboard" else "clipboard"
    send_hotkey = str(base.get("send_hotkey") or "button")
    base["send_hotkey"] = send_hotkey if send_hotkey in {"button", "enter", "ctrl_enter"} else "button"

    if base["typing_delay_min"] > base["typing_delay_max"]:
        base["typing_delay_min"], base["typing_delay_max"] = base["typing_delay_max"], base["typing_delay_min"]
    if base["send_delay_min"] > base["send_delay_max"]:
        base["send_delay_min"], base["send_delay_max"] = base["send_delay_max"], base["send_delay_min"]
    if base["bubble_delay_min"] > base["bubble_delay_max"]:
        base["bubble_delay_min"], base["bubble_delay_max"] = base["bubble_delay_max"], base["bubble_delay_min"]

    return base


def public_config(config: dict[str, Any]) -> dict[str, Any]:
    result = deepcopy(config)
    key = str(result.pop("api_key", "") or "")
    result["api_key_set"] = bool(key)
    result["api_key_preview"] = f"{key[:5]}...{key[-4:]}" if len(key) > 10 else ""
    return result


class ConfigStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.lock = threading.RLock()
        self.config = self.load()

    def load(self) -> dict[str, Any]:
        if not self.path.exists():
            config = normalize_config({})
            self.path.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
            return config
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            backup = self.path.with_suffix(f".bad-{int(time.time())}.json")
            self.path.rename(backup)
            raw = {}
        return normalize_config(raw)

    def get(self) -> dict[str, Any]:
        with self.lock:
            return deepcopy(self.config)

    def save(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            patch = deepcopy(patch)
            if not str(patch.get("api_key", "")).strip():
                patch.pop("api_key", None)
            self.config = normalize_config(patch, self.config)
            self.path.write_text(json.dumps(self.config, ensure_ascii=False, indent=2), encoding="utf-8")
            return deepcopy(self.config)


@dataclass
class CapturedWechat:
    png_bytes: bytes
    left: int
    top: int
    width: int
    height: int


class BotController:
    def __init__(self, store: ConfigStore) -> None:
        self.store = store
        self.lock = threading.RLock()
        self.running = False
        self.thread: threading.Thread | None = None
        self.stop_event = threading.Event()
        self.logs: deque[dict[str, Any]] = deque(maxlen=MAX_LOGS)
        self.processed: deque[str] = deque(maxlen=MAX_PROCESSED)
        self.processed_set: set[str] = set()
        self.pending: deque[dict[str, Any]] = deque(maxlen=MAX_PENDING)
        self.histories: dict[str, deque[dict[str, str]]] = {}
        self.history_keys: deque[str] = deque(maxlen=MAX_PROCESSED)
        self.history_key_set: set[str] = set()
        self.incoming_batches: dict[str, dict[str, Any]] = {}
        self.last_reply_time = 0.0
        self.last_error = ""
        self.stats = {
            "seen": 0,
            "generated": 0,
            "sent": 0,
            "skipped": 0,
            "errors": 0,
        }

    def log(self, level: str, message: str, data: dict[str, Any] | None = None) -> None:
        entry = {
            "time": now_text(),
            "level": level,
            "message": message,
            "data": data or {},
        }
        with self.lock:
            self.logs.appendleft(entry)
            if level == "error":
                self.last_error = message
                self.stats["errors"] += 1
        print(f"[{entry['time']}] [{level.upper()}] {message}")

    def status(self) -> dict[str, Any]:
        config = self.store.get()
        with self.lock:
            return {
                "running": self.running,
                "last_error": self.last_error,
                "stats": deepcopy(self.stats),
                "pending": list(self.pending),
                "queued": self._queued_summary_locked(),
                "logs": list(self.logs)[:80],
                "config": public_config(config),
                "readiness": get_readiness_warnings(config),
            }

    def start(self) -> None:
        with self.lock:
            if self.running:
                return
            self.stop_event.clear()
            self.running = True
            self.thread = threading.Thread(target=self._run_loop, name="wechat-ai-bot", daemon=True)
            self.thread.start()
        self.log("info", "机器人已启动")

    def stop(self) -> None:
        with self.lock:
            self.stop_event.set()
            self.running = False
        self.log("info", "机器人已停止")

    def _remember_processed(self, key: str) -> None:
        with self.lock:
            if len(self.processed) == self.processed.maxlen and self.processed:
                old = self.processed.popleft()
                self.processed_set.discard(old)
            self.processed.append(key)
            self.processed_set.add(key)

    def _is_processed(self, key: str) -> bool:
        with self.lock:
            return key in self.processed_set

    def _is_queued(self, key: str) -> bool:
        with self.lock:
            return any(key in batch["keys"] for batch in self.incoming_batches.values())

    def _add_pending(self, item: dict[str, Any]) -> None:
        with self.lock:
            self.pending.appendleft(item)

    def _queued_summary_locked(self) -> list[dict[str, Any]]:
        return [
            {
                "contact": batch["contact"],
                "count": len(batch.get("keys") or batch.get("messages") or []),
                "last_seen": batch["last_seen_text"],
            }
            for batch in self.incoming_batches.values()
        ]

    def _queue_incoming(
        self,
        contact: str,
        text: str,
        keys: list[str],
        input_pos: dict[str, int] | None,
        config: dict[str, Any],
        reply: str | None = None,
    ) -> None:
        normalized_contact = normalize_contact_name(contact)
        now = time.time()
        clean_keys = [key for key in keys if key]
        if not clean_keys:
            return
        with self.lock:
            previous = self.incoming_batches.get(normalized_contact)
            if previous and all(key in previous["keys"] for key in clean_keys):
                return
            self.incoming_batches[normalized_contact] = {
                "contact": contact,
                "messages": [{"text": text, "key": clean_keys[0], "time": now_text()}],
                "keys": set(clean_keys),
                "last_seen_at": now,
                "last_seen_text": text,
                "input_pos": input_pos,
                "reply": reply or "",
            }

    def _ready_batches(self, config: dict[str, Any]) -> list[dict[str, Any]]:
        wait_seconds = float(config.get("reply_wait_seconds", 7.0))
        now = time.time()
        ready: list[dict[str, Any]] = []
        with self.lock:
            for normalized_contact, batch in list(self.incoming_batches.items()):
                if now - float(batch["last_seen_at"]) < wait_seconds:
                    continue
                if now - self.last_reply_time < float(config["min_msg_interval"]):
                    continue
                ready.append(batch)
                del self.incoming_batches[normalized_contact]
        return ready

    def _remember_history(self, contact: str, role: str, text: str, key: str | None = None) -> None:
        clean_text = sanitize_message_text(text)
        if not clean_text:
            return
        normalized_contact = normalize_contact_name(contact)
        history_key = key or f"{normalized_contact}:{role}:{clean_text[:80]}"
        with self.lock:
            if history_key in self.history_key_set:
                return
            if len(self.history_keys) == self.history_keys.maxlen and self.history_keys:
                old = self.history_keys.popleft()
                self.history_key_set.discard(old)
            self.history_keys.append(history_key)
            self.history_key_set.add(history_key)

            history = self.histories.setdefault(normalized_contact, deque(maxlen=40))
            history.append({"time": now_text(), "role": role, "text": clean_text, "key": history_key})

    def _get_history(self, contact: str, limit: int, exclude_key: str | None = None) -> list[dict[str, str]]:
        if limit <= 0:
            return []
        normalized_contact = normalize_contact_name(contact)
        with self.lock:
            history = list(self.histories.get(normalized_contact, ()))
        if exclude_key:
            history = [item for item in history if item.get("key") != exclude_key]
        return history[-limit:]

    def _pop_pending(self, item_id: str) -> dict[str, Any] | None:
        with self.lock:
            for item in list(self.pending):
                if item["id"] == item_id:
                    self.pending.remove(item)
                    return item
        return None

    def send_pending(self, item_id: str) -> dict[str, Any]:
        item = self._pop_pending(item_id)
        if not item:
            raise ValueError("待确认消息不存在")
        config = self.store.get()
        try:
            simulate_reply(item["reply"], item.get("input_pos"), config)
        except Exception:
            self._add_pending(item)
            raise
        self.last_reply_time = time.time()
        self._remember_history(item["contact"], "user", item.get("message", ""), f"pending-in:{item['id']}")
        self._remember_history(item["contact"], "assistant", item.get("reply", ""), f"pending-out:{item['id']}")
        with self.lock:
            self.stats["sent"] += 1
        self.log("info", f"已发送给 {item['contact']}: {item['reply']}")
        return item

    def skip_pending(self, item_id: str) -> dict[str, Any]:
        item = self._pop_pending(item_id)
        if not item:
            raise ValueError("待确认消息不存在")
        with self.lock:
            self.stats["skipped"] += 1
        self.log("info", f"已跳过 {item['contact']} 的回复")
        return item

    def test_api(self) -> str:
        config = self.store.get()
        reply = call_chat_completion(
            config,
            [
                {"role": "system", "content": "你是一个简短的连通性测试助手。"},
                {"role": "user", "content": "请回复：连接正常"},
            ],
            max_tokens=30,
        )
        return reply

    def test_reply(self, contact: str, message: str) -> str:
        config = self.store.get()
        return generate_reply(config, contact or "测试联系人", message or "你好")

    def _handle_ready_batches(self, config: dict[str, Any]) -> None:
        for batch in self._ready_batches(config):
            contact = str(batch["contact"])
            messages = list(batch["messages"])
            if not messages:
                continue
            batch_text = "\n".join(f"{index + 1}. {item['text']}" for index, item in enumerate(messages))
            keys = list(batch.get("keys") or [item["key"] for item in messages])
            history = self._get_history(contact, int(config.get("context_messages", 8)))
            self.log("info", f"对方停顿，使用整屏截图上下文准备回复 {contact}")

            reply = sanitize_message_text(str(batch.get("reply") or ""))
            if not reply:
                reply = generate_reply(config, contact, batch_text, history)
            with self.lock:
                self.stats["generated"] += 1

            item = {
                "id": f"{int(time.time() * 1000)}-{random.randint(1000, 9999)}",
                "time": now_text(),
                "contact": contact,
                "message": "\n".join(msg["text"] for msg in messages),
                "reply": reply,
                "input_pos": batch.get("input_pos"),
            }

            if config["dry_run"] or config["require_confirmation"] or not config["enable_auto_send"]:
                self._add_pending(item)
                for key in keys:
                    self._remember_processed(key)
                self._remember_batch_history(contact, messages, reply, keys)
                mode = "仅预览" if config["dry_run"] else "等待确认"
                self.log("info", f"{mode}: {contact} -> {reply}")
                continue

            try:
                simulate_reply(reply, batch.get("input_pos"), config)
            except Exception as exc:
                item["error"] = str(exc)
                self._add_pending(item)
                for key in keys:
                    self._remember_processed(key)
                self.log("error", f"自动发送失败，已转入待确认：{exc}")
                continue

            for key in keys:
                self._remember_processed(key)
            self._remember_batch_history(contact, messages, reply, keys)
            self.last_reply_time = time.time()
            with self.lock:
                self.stats["sent"] += 1
            self.log("info", f"已确认自动发送给 {contact}: {reply}")

    def _remember_batch_history(self, contact: str, messages: list[dict[str, str]], reply: str, keys: list[str]) -> None:
        for msg in messages:
            self._remember_history(contact, "user", msg["text"], f"in:{msg['key']}")
        joined_key = "|".join(keys)[:180]
        self._remember_history(contact, "assistant", reply, f"out:{joined_key}")

    def _run_loop(self) -> None:
        last_capture_at = 0.0
        while not self.stop_event.is_set():
            config = self.store.get()
            try:
                wait_for = max(0.2, float(config["poll_interval"]))
                self._handle_ready_batches(config)
                if time.time() - last_capture_at < float(config["screenshot_interval"]):
                    self.stop_event.wait(wait_for)
                    continue
                last_capture_at = time.time()

                captured = capture_wechat(config)
                if not captured:
                    self.stop_event.wait(wait_for)
                    continue

                analysis = analyze_screenshot(config, captured)
                if not isinstance(analysis, dict) or not to_bool(analysis.get("should_reply")):
                    self.stop_event.wait(wait_for)
                    continue

                contact = str(analysis.get("contact") or "").strip()
                visible_messages = analysis.get("visible_incoming_messages")
                if isinstance(visible_messages, list):
                    visible_message_texts = normalize_visible_message_texts(visible_messages)
                    visible_text = "\n".join(visible_message_texts)
                else:
                    visible_message_texts = []
                    visible_text = ""
                text = sanitize_message_text(str(analysis.get("message") or "").strip()) or visible_text
                reply = normalize_reply_output(str(analysis.get("reply") or ""), int(config.get("max_reply_bubbles", 2)))
                is_self = to_bool(analysis.get("is_self_latest", False))
                sender_side = str(analysis.get("sender_side") or "").strip().lower()
                input_pos = make_absolute_pos(analysis.get("input_pos"), captured)

                if is_self or sender_side in {"right", "self", "me", "mine"} or not contact or not text or not reply:
                    self.stop_event.wait(wait_for)
                    continue
                if contains_internal_token(text):
                    self.log("info", "跳过：内部校验文本")
                    self.stop_event.wait(wait_for)
                    continue

                ok, reason = should_reply(config, contact, text, -1)
                message_keys = [message_key(contact, item) for item in visible_message_texts] or [message_key(contact, text)]
                new_keys = [key for key in message_keys if not self._is_processed(key) and not self._is_queued(key)]
                if not new_keys:
                    self.stop_event.wait(wait_for)
                    continue
                with self.lock:
                    self.stats["seen"] += len(new_keys)
                self.log("info", f"整屏发现新消息 {contact}: {text[:120]}")
                if not ok:
                    for key in new_keys:
                        self._remember_processed(key)
                    self._remember_history(contact, "user", text, f"in:{new_keys[0]}")
                    with self.lock:
                        self.stats["skipped"] += 1
                    self.log("info", f"跳过：{reason}")
                    self.stop_event.wait(wait_for)
                    continue

                self._queue_incoming(contact, text, message_keys, input_pos, config, reply=reply)
                wait_seconds = float(config.get("reply_wait_seconds", 7.0))
                self.log("info", f"已加入整屏回复队列，新增 {len(new_keys)} 条，等待对方停顿 {wait_seconds:g} 秒")

            except Exception as exc:
                self.log("error", str(exc))
            self.stop_event.wait(max(0.2, float(config.get("poll_interval", 3.0))))

        with self.lock:
            self.running = False


def normalize_visible_message_texts(value: list[Any]) -> list[str]:
    messages: list[str] = []
    seen: set[str] = set()
    for item in value:
        text = sanitize_message_text(str(item))
        if not text:
            continue
        normalized = re.sub(r"\s+", " ", text).strip()
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        messages.append(normalized)
    return messages


def message_key(contact: str, text: str) -> str:
    normalized = re.sub(r"\s+", " ", text.strip())
    digest = hashlib.sha1(normalized.encode("utf-8", errors="ignore")).hexdigest()[:12]
    return f"{contact}:{normalized[:80]}:{digest}"


def should_reply(config: dict[str, Any], contact: str, text: str, last_reply_time: float) -> tuple[bool, str]:
    if last_reply_time >= 0 and time.time() - last_reply_time < float(config["min_msg_interval"]):
        return False, "回复间隔未到"

    normalized_contact = normalize_contact_name(contact)
    excluded = {normalize_contact_name(item) for item in config["excluded_contacts"]}
    if normalized_contact in excluded:
        return False, "联系人在排除名单"

    if not config["all_contacts_reply"]:
        allowed = {normalize_contact_name(item) for item in config["auto_reply_contacts"]}
        if not allowed or normalized_contact not in allowed:
            return False, "联系人不在回复名单"

    blocked = [word for word in config["blocked_keywords"] if word and word in text]
    if blocked:
        return False, f"命中敏感词：{blocked[0]}"

    triggers = [word for word in config["trigger_keywords"] if word]
    if triggers and not any(word in text for word in triggers):
        return False, "未命中触发词"

    return True, "ok"


def normalize_contact_name(name: str) -> str:
    normalized = unicodedata.normalize("NFKC", str(name or ""))
    normalized = re.sub(r"\s+", "", normalized)
    return normalized.strip(":：,，;；")


def get_readiness_warnings(config: dict[str, Any]) -> list[str]:
    warnings: list[str] = []
    api_key = str(config.get("api_key") or os.getenv("WECHAT_AI_API_KEY") or "").strip()
    if not api_key:
        warnings.append("未配置 API Key")
    if config.get("dry_run"):
        warnings.append("当前是仅预览模式，不会发送")
    if config.get("require_confirmation"):
        warnings.append("当前需要人工确认后才发送")
    if not config.get("enable_auto_send"):
        warnings.append("未开启允许自动发送")
    if not config.get("all_contacts_reply") and not config.get("auto_reply_contacts"):
        warnings.append("回复名单为空，且未开启回复所有联系人")
    if float(config.get("min_msg_interval", 0)) > 0:
        warnings.append(f"同一机器人全局最小回复间隔为 {config['min_msg_interval']} 秒")
    return warnings


def find_wechat_window(config: dict[str, Any]) -> int | None:
    try:
        import win32gui
    except ImportError:
        raise RuntimeError("缺少 pywin32，请先安装 requirements.txt 中的依赖")

    keyword = str(config.get("wechat_window_keyword") or "微信")
    excluded_title_parts = ("RPA 控制台", "127.0.0.1", "localhost", "Codex", "Chrome", "Edge")
    matches: list[tuple[int, int, int]] = []

    def enum_callback(hwnd: int, results: list[tuple[int, int, int]]) -> None:
        title = win32gui.GetWindowText(hwnd)
        if not title or any(part in title for part in excluded_title_parts):
            return
        if not (keyword in title or ("WeChat" in title and keyword in {"微信", "WeChat"})):
            return

        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        width = max(0, right - left)
        height = max(0, bottom - top)
        area = width * height
        if area < 80000:
            return

        score = 0
        if title in {"微信", "WeChat"} or title == keyword:
            score += 100
        if "WeChat" in title or "微信" in title:
            score += 20
        if win32gui.IsWindowVisible(hwnd):
            score += 40
        if left > -1000 and top > -1000:
            score += 10
        results.append((score, area, hwnd))

    win32gui.EnumWindows(enum_callback, matches)
    if not matches:
        return None
    matches.sort(reverse=True)
    return matches[0][2]


def capture_wechat(config: dict[str, Any]) -> CapturedWechat | None:
    try:
        import mss
        import mss.tools
        import win32con
        import win32gui
    except ImportError:
        raise RuntimeError("缺少 mss/pywin32，请先安装 requirements.txt 中的依赖")

    hwnd = find_wechat_window(config)
    if not hwnd:
        return None

    left, top, right, bottom = win32gui.GetWindowRect(hwnd)
    width = max(1, right - left)
    height = max(1, bottom - top)

    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)

    png = capture_window_png(hwnd, width, height)
    if png:
        return CapturedWechat(png_bytes=png, left=left, top=top, width=width, height=height)

    raise_window_for_capture(hwnd)
    time.sleep(0.15)
    left, top, right, bottom = win32gui.GetWindowRect(hwnd)
    width = max(1, right - left)
    height = max(1, bottom - top)
    with mss.mss() as sct:
        shot = sct.grab({"top": top, "left": left, "width": width, "height": height})
        png = mss.tools.to_png(shot.rgb, shot.size)
    return CapturedWechat(png_bytes=png, left=left, top=top, width=width, height=height)


def raise_window_for_capture(hwnd: int) -> None:
    try:
        import win32con
        import win32gui
    except ImportError:
        return

    try:
        if win32gui.IsIconic(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        win32gui.ShowWindow(hwnd, win32con.SW_SHOW)
        win32gui.BringWindowToTop(hwnd)
    except Exception:
        pass

    try:
        flags = win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_SHOWWINDOW
        win32gui.SetWindowPos(hwnd, win32con.HWND_TOPMOST, 0, 0, 0, 0, flags)
        win32gui.SetWindowPos(hwnd, win32con.HWND_NOTOPMOST, 0, 0, 0, 0, flags)
    except Exception:
        pass


def capture_window_png(hwnd: int, width: int, height: int) -> bytes | None:
    try:
        import win32gui
        import win32ui
        from PIL import Image
    except ImportError:
        return None

    hwnd_dc = win32gui.GetWindowDC(hwnd)
    mfc_dc = win32ui.CreateDCFromHandle(hwnd_dc)
    save_dc = mfc_dc.CreateCompatibleDC()
    bitmap = win32ui.CreateBitmap()
    bitmap.CreateCompatibleBitmap(mfc_dc, width, height)
    save_dc.SelectObject(bitmap)
    try:
        result = ctypes.windll.user32.PrintWindow(hwnd, save_dc.GetSafeHdc(), 2)
        if not result:
            result = ctypes.windll.user32.PrintWindow(hwnd, save_dc.GetSafeHdc(), 0)
        if not result:
            return None

        bmp_info = bitmap.GetInfo()
        bmp_bytes = bitmap.GetBitmapBits(True)
        image = Image.frombuffer(
            "RGB",
            (bmp_info["bmWidth"], bmp_info["bmHeight"]),
            bmp_bytes,
            "raw",
            "BGRX",
            0,
            1,
        )
        if is_nearly_blank(image):
            return None
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        return buffer.getvalue()
    finally:
        win32gui.DeleteObject(bitmap.GetHandle())
        save_dc.DeleteDC()
        mfc_dc.DeleteDC()
        win32gui.ReleaseDC(hwnd, hwnd_dc)


def is_nearly_blank(image: Any) -> bool:
    extrema = image.convert("L").getextrema()
    return bool(extrema and extrema[1] - extrema[0] < 3)


def call_chat_completion(
    config: dict[str, Any],
    messages: list[dict[str, Any]],
    model: str | None = None,
    temperature: float | None = None,
    max_tokens: int | None = None,
) -> str:
    api_key = str(config.get("api_key") or os.getenv("WECHAT_AI_API_KEY") or "").strip()
    if not api_key:
        raise RuntimeError("请先在控制台配置 API Key，或设置 WECHAT_AI_API_KEY 环境变量")

    api_base = str(config["api_base"]).rstrip("/")
    payload = {
        "model": model or config["model"],
        "messages": messages,
        "temperature": float(config["temperature"] if temperature is None else temperature),
        "max_tokens": int(config["max_tokens"] if max_tokens is None else max_tokens),
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            resp = requests.post(f"{api_base}/chat/completions", headers=headers, json=payload, timeout=(10, 45))
            if resp.status_code >= 500 and attempt < 2:
                time.sleep(1.2 * (attempt + 1))
                continue
            if resp.status_code >= 400:
                raise RuntimeError(f"API 请求失败 {resp.status_code}: {resp.text[:300]}")
            data = resp.json()
            return str(data["choices"][0]["message"]["content"]).strip()
        except (requests.RequestException, TimeoutError) as exc:
            last_error = exc
            if attempt >= 2:
                break
            time.sleep(1.2 * (attempt + 1))
    raise RuntimeError(f"API 请求失败，已重试 3 次：{last_error}")


def extract_json(text: str) -> dict[str, Any]:
    content = text.strip()
    fenced = re.search(r"```(?:json)?\s*(.*?)\s*```", content, re.S)
    if fenced:
        content = fenced.group(1).strip()
    start = content.find("{")
    end = content.rfind("}")
    if start >= 0 and end > start:
        content = content[start : end + 1]
    content = re.sub(r",\s*([}\]])", r"\1", content)
    parsed = json.loads(content)
    if not isinstance(parsed, dict):
        raise ValueError("JSON 根节点不是对象")
    return parsed


def analyze_screenshot(config: dict[str, Any], captured: CapturedWechat) -> dict[str, Any]:
    img_b64 = base64.b64encode(captured.png_bytes).decode("ascii")
    owner_profile = str(config.get("owner_profile", "")).strip() or "未填写"
    owner_style = str(config.get("owner_style", "")).strip() or "未填写"
    style_samples = str(config.get("style_samples", "")).strip() or "未填写"
    contact_profiles = str(config.get("contact_profiles", "")).strip() or "未填写"
    reply_rules = str(config.get("reply_rules", "")).strip() or "未填写"
    prompt = f"""你是微信当前聊天页的整屏分析与代回助手。请直接根据截图理解上下文并生成回复，返回严格 JSON。

{{
  "contact": "当前聊天对象名称",
  "visible_incoming_messages": ["截图里当前聊天区可见的对方左侧消息，按从上到下排序"],
  "message": "对方这一轮连续表达的完整内容，合并所有相关可见消息，不要只写最后一条",
  "should_reply": true,
  "reply": "要发到微信里的最终回复，1 到 2 条，换行分隔",
  "is_self_latest": false,
  "sender_side": "left",
  "input_pos": {{"x": 200, "y": 700}},
  "reason": "简短说明为什么回复或不回复"
}}

如果不该回复，返回：
{{
  "contact": "",
  "visible_incoming_messages": [],
  "message": "",
  "should_reply": false,
  "reply": "",
  "is_self_latest": true,
  "sender_side": "right",
  "input_pos": null,
  "reason": "原因"
}}

截图阅读规则：
1. 只看当前打开的聊天页聊天区，忽略左侧会话列表、搜索框、顶部标题、输入框草稿和控制台页面。
2. 重点读取底部附近对方连续发来的左侧灰色气泡；如果对方一口气发了很多条，要整体理解这一轮，不要只取最后一条。
3. visible_incoming_messages 要尽量包含截图里可见的对方左侧消息，按从上到下排序；message 要把这轮连续消息合成完整语义。
4. 如果最底部最新消息是用户自己发的右侧/绿色气泡，或者没有新的对方消息，should_reply=false。
5. 如果对方正在连续发消息，仍以当前截图可见内容整体回复，但回复要能接住整轮语境。
6. input_pos 是截图内微信输入框中心点的相对像素坐标；无法确定时填 null。
7. 只返回 JSON，不要 Markdown，不要解释。

回复人格与内容规则：
系统身份：
{config.get("system_prompt", "")}

号主设定：
{owner_profile}

号主聊天习惯：
{owner_style}

号主聊天样本：
{style_samples}

聊天对象与关系配置：
{contact_profiles}

回复规则：
{reply_rules}

当前时间：{now_text()}

生成 reply 时必须像号主本人随手回微信：短、口语、接对方这一整轮话，不逐条机械回答，不讲道理，不解释规则。
"""
    messages = [
        {"role": "system", "content": "你只返回可解析的 JSON。"},
        {
            "role": "user",
            "content": [
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:image/png;base64,{img_b64}"},
                },
                {"type": "text", "text": prompt},
            ],
        },
    ]
    content = call_chat_completion(
        config,
        messages,
        model=config.get("vision_model") or config["model"],
        temperature=min(0.6, max(0.2, float(config.get("temperature", 0.7)))),
        max_tokens=max(1000, int(config.get("max_tokens", 240)) + 700),
    )
    return extract_json(content)


def generate_reply(
    config: dict[str, Any],
    contact: str,
    message: str,
    history: list[dict[str, str]] | None = None,
) -> str:
    template = str(config.get("reply_template") or DEFAULT_CONFIG["reply_template"])
    clean_message = sanitize_message_text(message)
    context_text = format_history_for_prompt(history or [])
    contact_profile = get_contact_profile(contact, str(config.get("contact_profiles", "")))
    user_prompt = render_prompt_template(
        template,
        {
            "contact": contact,
            "message": clean_message,
            "now": now_text(),
            "rules": str(config.get("reply_rules", "")),
            "context": context_text,
            "owner_profile": str(config.get("owner_profile", "")).strip() or "未填写",
            "owner_style": str(config.get("owner_style", "")).strip() or "未填写",
            "style_samples": str(config.get("style_samples", "")).strip() or "未填写",
            "contact_profile": contact_profile or "未填写",
        },
    )
    if "{rules}" not in template:
        user_prompt += f"\n\n回复规则：\n{config.get('reply_rules', '')}"
    if context_text and "{context}" not in template:
        user_prompt += f"\n\n最近上下文：\n{context_text}"
    if contact_profile and "{contact_profile}" not in template:
        user_prompt += f"\n\n聊天对象与关系：\n{contact_profile}"
    content = call_chat_completion(
        config,
        [
            {"role": "system", "content": str(config["system_prompt"])},
            {"role": "user", "content": user_prompt},
        ],
    )
    return normalize_reply_output(content, int(config.get("max_reply_bubbles", 2)))


def render_prompt_template(template: str, values: dict[str, str]) -> str:
    rendered = template
    for key, value in values.items():
        rendered = rendered.replace("{" + key + "}", value)
    return rendered


def get_contact_profile(contact: str, raw_profiles: str) -> str:
    normalized_contact = normalize_contact_name(contact)
    fallback: list[str] = []
    for raw_line in str(raw_profiles or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = re.match(r"^(.+?)[=:：]\s*(.+)$", line)
        if not match:
            fallback.append(line)
            continue
        name, note = match.group(1).strip(), match.group(2).strip()
        if normalize_contact_name(name) == normalized_contact:
            return note
        if normalize_contact_name(name) in {"默认", "default", "*"}:
            fallback.append(note)
    return "\n".join(fallback).strip()


def contains_internal_token(text: str) -> bool:
    return bool(INTERNAL_TOKEN_RE.search(str(text or "")))


def sanitize_message_text(text: str) -> str:
    cleaned = INTERNAL_TOKEN_RE.sub("", str(text or ""))
    return cleaned.strip()


def normalize_reply_output(text: str, max_bubbles: int) -> str:
    raw = sanitize_message_text(text.strip().strip('"').strip("'"))
    if not raw:
        return ""
    parts = split_reply_bubbles(raw, max_bubbles)
    return "\n".join(parts)


def split_reply_bubbles(text: str, max_bubbles: int) -> list[str]:
    max_count = max(1, int(max_bubbles or 1))
    raw = sanitize_message_text(text)
    if not raw:
        return []

    normalized = raw.replace("\r\n", "\n").replace("\r", "\n")
    normalized = re.sub(r"```(?:text)?", "", normalized).replace("```", "")
    candidates = [part.strip(" \t-—:：") for part in normalized.split("\n") if part.strip(" \t-—:：")]
    if len(candidates) <= 1:
        candidates = [part.strip(" \t-—:：") for part in re.split(r"[|｜]+", normalized) if part.strip(" \t-—:：")]
    cleaned: list[str] = []
    for item in candidates:
        item = re.sub(r"^\d+[\.、)]\s*", "", item)
        item = re.sub(r"\s+", " ", item).strip()
        if item:
            cleaned.append(item)
    if not cleaned:
        one_line = re.sub(r"\s+", " ", normalized).strip()
        cleaned = [one_line] if one_line else []
    return cleaned[:max_count]


def format_history_for_prompt(history: list[dict[str, str]]) -> str:
    lines: list[str] = []
    for item in history:
        text = sanitize_message_text(item.get("text", ""))
        if not text:
            continue
        speaker = "我" if item.get("role") == "assistant" else "对方"
        lines.append(f"{speaker}: {text}")
    return "\n".join(lines)


def make_absolute_pos(pos: Any, captured: CapturedWechat) -> dict[str, int] | None:
    if not isinstance(pos, dict):
        return None
    try:
        x = int(float(pos["x"]))
        y = int(float(pos["y"]))
    except (KeyError, TypeError, ValueError):
        return None
    if x < 0 or y < 0 or x > captured.width or y > captured.height:
        return None
    return {"x": captured.left + x, "y": captured.top + y}


def set_clipboard_text(text: str) -> None:
    try:
        import win32clipboard
    except ImportError:
        raise RuntimeError("剪贴板输入需要 pywin32")

    win32clipboard.OpenClipboard()
    try:
        win32clipboard.EmptyClipboard()
        win32clipboard.SetClipboardData(win32clipboard.CF_UNICODETEXT, text)
    finally:
        win32clipboard.CloseClipboard()


def get_clipboard_text() -> str:
    try:
        import win32clipboard
    except ImportError:
        raise RuntimeError("剪贴板读取需要 pywin32")

    win32clipboard.OpenClipboard()
    try:
        if not win32clipboard.IsClipboardFormatAvailable(win32clipboard.CF_UNICODETEXT):
            return ""
        return str(win32clipboard.GetClipboardData(win32clipboard.CF_UNICODETEXT) or "")
    finally:
        win32clipboard.CloseClipboard()


def paced_sleep(min_value: float, max_value: float) -> None:
    time.sleep(random.uniform(min_value, max(max_value, min_value)))


def normalize_text_for_check(text: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(text or "")))


def simulate_reply(reply_text: str, input_pos: dict[str, int] | None, config: dict[str, Any]) -> None:
    try:
        import pyautogui
        import win32con
        import win32gui
    except ImportError:
        raise RuntimeError("桌面输入需要 pyautogui 和 pywin32")

    bubbles = split_reply_bubbles(reply_text, int(config.get("max_reply_bubbles", 2)))
    if not bubbles:
        raise RuntimeError("回复文本为空，已取消发送")

    hwnd = find_wechat_window(config)
    if not hwnd:
        raise RuntimeError("未找到微信窗口")

    left, top, right, bottom = win32gui.GetWindowRect(hwnd)
    width = max(1, right - left)
    height = max(1, bottom - top)
    target = stable_input_point(left, top, right, bottom)
    send_button = stable_send_button_point(left, top, right, bottom)

    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
    try:
        win32gui.ShowWindow(hwnd, win32con.SW_SHOW)
        win32gui.SetForegroundWindow(hwnd)
    except Exception:
        try:
            win32gui.BringWindowToTop(hwnd)
            win32gui.SetWindowPos(
                hwnd,
                win32con.HWND_TOP,
                0,
                0,
                0,
                0,
                win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_SHOWWINDOW,
            )
        except Exception:
            pass
    time.sleep(float(config["focus_delay"]))

    try:
        original_clipboard = get_clipboard_text()
    except Exception:
        original_clipboard = ""

    try:
        for index, bubble in enumerate(bubbles):
            send_one_bubble(pyautogui, target, send_button, bubble, config)
            if index < len(bubbles) - 1:
                paced_sleep(float(config["bubble_delay_min"]), float(config["bubble_delay_max"]))
    finally:
        try:
            set_clipboard_text(original_clipboard)
        except Exception:
            pass


def send_one_bubble(pyautogui: Any, target: dict[str, int], send_button: dict[str, int], text: str, config: dict[str, Any]) -> None:
    pyautogui.click(target["x"], target["y"])
    paced_sleep(0.12, 0.28)
    pyautogui.hotkey("ctrl", "a")
    paced_sleep(0.05, 0.12)

    set_clipboard_text(text)
    pyautogui.hotkey("ctrl", "v")
    paced_sleep(0.18, 0.35)

    pyautogui.hotkey("ctrl", "a")
    paced_sleep(0.05, 0.12)
    set_clipboard_text("")
    pyautogui.hotkey("ctrl", "c")
    paced_sleep(0.08, 0.18)
    copied = get_clipboard_text()
    if normalize_text_for_check(copied) != normalize_text_for_check(text):
        raise RuntimeError("未确认回复文本已进入微信输入框，已取消自动发送")

    paced_sleep(float(config["send_delay_min"]), float(config["send_delay_max"]))
    if config.get("send_hotkey") == "ctrl_enter":
        pyautogui.hotkey("ctrl", "enter")
    elif config.get("send_hotkey") == "enter":
        pyautogui.press("enter")
    else:
        pyautogui.click(send_button["x"], send_button["y"])

    paced_sleep(0.45, 0.75)
    pyautogui.click(target["x"], target["y"])
    paced_sleep(0.08, 0.16)
    pyautogui.hotkey("ctrl", "a")
    paced_sleep(0.05, 0.12)
    set_clipboard_text("")
    pyautogui.hotkey("ctrl", "c")
    paced_sleep(0.08, 0.18)
    after_send = get_clipboard_text()
    if normalize_text_for_check(after_send) == normalize_text_for_check(text):
        raise RuntimeError("发送后输入框仍保留回复文本，未确认发送成功")


def stable_input_point(left: int, top: int, right: int, bottom: int) -> dict[str, int]:
    width = max(1, right - left)
    height = max(1, bottom - top)
    return {
        "x": int(left + width * 0.70),
        "y": int(bottom - max(58, height * 0.075)),
    }


def stable_send_button_point(left: int, top: int, right: int, bottom: int) -> dict[str, int]:
    width = max(1, right - left)
    height = max(1, bottom - top)
    return {
        "x": int(right - max(52, width * 0.065)),
        "y": int(bottom - max(58, height * 0.075)),
    }


INDEX_HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>AI RPA 控制台</title>
  <style>
    :root {
      --bg: #f6f7f8;
      --panel: #ffffff;
      --ink: #1f2328;
      --muted: #667085;
      --line: #d9dee7;
      --green: #188a56;
      --amber: #b76500;
      --red: #c2413d;
      --blue: #2563eb;
      --shadow: 0 8px 26px rgba(31, 35, 40, .08);
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      background: var(--bg);
      color: var(--ink);
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "Microsoft YaHei", sans-serif;
      font-size: 14px;
      line-height: 1.45;
    }
    header {
      position: sticky;
      top: 0;
      z-index: 5;
      background: rgba(246, 247, 248, .94);
      border-bottom: 1px solid var(--line);
      backdrop-filter: blur(10px);
    }
    .bar {
      max-width: 1240px;
      margin: 0 auto;
      padding: 14px 20px;
      display: grid;
      grid-template-columns: 1fr auto;
      gap: 16px;
      align-items: center;
    }
    h1 { margin: 0; font-size: 20px; letter-spacing: 0; }
    .sub { color: var(--muted); font-size: 12px; margin-top: 3px; }
    main {
      max-width: 1240px;
      margin: 0 auto;
      padding: 20px;
      display: grid;
      grid-template-columns: minmax(0, 1fr) minmax(320px, 360px);
      gap: 16px;
      align-items: start;
    }
    section, .panel {
      background: var(--panel);
      border: 1px solid var(--line);
      border-radius: 8px;
      box-shadow: var(--shadow);
    }
    section { padding: 16px; }
    section + section { margin-top: 16px; }
    .workspace, .side-stack { min-width: 0; }
    .workspace-actions {
      display: flex;
      gap: 10px;
      align-items: center;
      justify-content: space-between;
      flex-wrap: wrap;
      margin-top: 4px;
    }
    .fold {
      background: transparent;
      border: 0;
      box-shadow: none;
      padding: 0;
      margin-top: 10px;
    }
    .fold summary {
      min-height: 40px;
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      padding: 9px 12px;
      border: 1px solid var(--line);
      border-radius: 8px;
      background: #fff;
      box-shadow: var(--shadow);
      cursor: pointer;
      font-weight: 800;
      list-style: none;
    }
    .fold summary::-webkit-details-marker { display: none; }
    .fold summary::after {
      content: "+";
      color: var(--muted);
      font-size: 18px;
      line-height: 1;
    }
    .fold[open] summary::after { content: "-"; }
    .fold-body {
      margin-top: 8px;
      padding: 14px;
      border: 1px solid var(--line);
      border-radius: 8px;
      background: #fff;
      box-shadow: var(--shadow);
    }
    h2 {
      margin: 0 0 12px;
      font-size: 15px;
      letter-spacing: 0;
    }
    label { display: block; color: #344054; font-weight: 600; margin-bottom: 6px; }
    input, textarea, select {
      width: 100%;
      border: 1px solid #cfd6e2;
      border-radius: 6px;
      padding: 9px 10px;
      color: var(--ink);
      background: #fff;
      font: inherit;
    }
    textarea { min-height: 92px; resize: vertical; }
    input:focus, textarea:focus, select:focus {
      outline: 2px solid rgba(37, 99, 235, .18);
      border-color: var(--blue);
    }
    .grid { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
    .grid3 { display: grid; grid-template-columns: repeat(3, 1fr); gap: 12px; }
    .field { margin-bottom: 12px; }
    .row { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }
    .preset-bar {
      display: grid;
      grid-template-columns: minmax(180px, 280px) auto;
      gap: 10px;
      align-items: end;
      margin-bottom: 12px;
    }
    .preset-buttons {
      display: flex;
      gap: 8px;
      flex-wrap: wrap;
      align-items: center;
      padding-bottom: 1px;
    }
    .switch {
      display: grid;
      grid-template-columns: 20px 1fr;
      gap: 8px;
      align-items: start;
      color: #344054;
      font-weight: 500;
      margin: 8px 0;
    }
    .switch input { width: 18px; height: 18px; margin: 1px 0 0; }
    button {
      min-height: 36px;
      border: 1px solid #b8c1cf;
      border-radius: 6px;
      padding: 8px 12px;
      color: var(--ink);
      background: #fff;
      cursor: pointer;
      font-weight: 700;
    }
    button:hover { border-color: #7d8da3; }
    button.primary { background: var(--green); border-color: var(--green); color: #fff; }
    button.blue { background: var(--blue); border-color: var(--blue); color: #fff; }
    button.warn { background: var(--amber); border-color: var(--amber); color: #fff; }
    button.danger { background: var(--red); border-color: var(--red); color: #fff; }
    button:disabled { opacity: .55; cursor: not-allowed; }
    .status {
      display: flex;
      gap: 8px;
      align-items: center;
      justify-content: flex-end;
      flex-wrap: wrap;
    }
    .pill {
      display: inline-flex;
      align-items: center;
      min-height: 28px;
      padding: 5px 9px;
      border-radius: 999px;
      border: 1px solid var(--line);
      background: #fff;
      color: var(--muted);
      font-size: 12px;
      font-weight: 700;
    }
    .pill.on { color: var(--green); border-color: rgba(24, 138, 86, .4); background: #eef8f2; }
    .pill.off { color: var(--red); border-color: rgba(194, 65, 61, .35); background: #fff1f1; }
    .notice {
      border-left: 4px solid var(--amber);
      background: #fff8ec;
      color: #6c4400;
      padding: 10px 12px;
      border-radius: 6px;
      margin-bottom: 14px;
    }
    .metrics {
      display: grid;
      grid-template-columns: repeat(4, 1fr);
      gap: 10px;
      margin-bottom: 12px;
    }
    .metric {
      border: 1px solid var(--line);
      border-radius: 8px;
      padding: 10px;
      background: #fbfcfe;
      min-height: 66px;
    }
    .metric b { display: block; font-size: 20px; margin-bottom: 2px; }
    .metric span { color: var(--muted); font-size: 12px; }
    .pending-list, .logs {
      display: grid;
      gap: 10px;
      overflow: auto;
    }
    .pending-list { max-height: 280px; }
    .log-workspace .logs { max-height: 560px; }
    .item {
      border: 1px solid var(--line);
      border-radius: 8px;
      padding: 11px;
      background: #fff;
    }
    .item-head {
      display: flex;
      justify-content: space-between;
      gap: 12px;
      color: var(--muted);
      font-size: 12px;
      margin-bottom: 7px;
    }
    .msg { margin: 6px 0; white-space: pre-wrap; word-break: break-word; }
    .reply { margin: 8px 0; padding: 8px; background: #f1f5f9; border-radius: 6px; white-space: pre-wrap; word-break: break-word; }
    .log {
      display: grid;
      grid-template-columns: 72px 56px 1fr;
      gap: 8px;
      align-items: start;
      border-bottom: 1px solid #eef1f5;
      padding: 8px 0;
      color: #344054;
      word-break: break-word;
    }
    .log:last-child { border-bottom: 0; }
    .log-empty {
      min-height: 180px;
      display: grid;
      place-items: center;
      color: var(--muted);
      border: 1px dashed var(--line);
      border-radius: 8px;
      background: #fbfcfe;
    }
    .level-error { color: var(--red); font-weight: 800; }
    .level-info { color: var(--green); font-weight: 800; }
    .muted { color: var(--muted); }
    @media (max-width: 980px) {
      .bar, main { grid-template-columns: 1fr; }
      main { padding: 12px; }
      .grid, .grid3, .metrics, .preset-bar { grid-template-columns: 1fr; }
      .status { justify-content: flex-start; }
    }
  </style>
</head>
<body>
  <header>
    <div class="bar">
      <div>
        <h1>微信 AI RPA 控制台</h1>
        <div class="sub">本地截图识别与桌面输入自动化，不注入或修改微信客户端。</div>
      </div>
      <div class="status">
        <span id="runPill" class="pill off">未运行</span>
        <span id="keyPill" class="pill">API Key 未配置</span>
        <button id="startBtn" class="primary">启动</button>
        <button id="stopBtn" class="danger">停止</button>
      </div>
    </div>
  </header>
  <main>
    <div class="workspace">
      <section class="prompt-workspace">
        <h2>Prompt 与规则</h2>
        <div class="preset-bar">
          <div class="field">
            <label>Prompt 预设</label>
            <select id="promptPreset"></select>
          </div>
          <div class="preset-buttons">
            <button id="applyPresetBtn" type="button">应用预设</button>
            <button id="applyDefaultPromptBtn" type="button">本人在线</button>
          </div>
        </div>
        <div class="field">
          <label>系统 Prompt</label>
          <textarea id="system_prompt"></textarea>
        </div>
        <div class="grid">
          <div class="field">
            <label>号主本人设定</label>
            <textarea id="owner_profile" placeholder="身份、性格、职业、说话边界"></textarea>
          </div>
          <div class="field">
            <label>聊天对象与关系</label>
            <textarea id="contact_profiles" placeholder="联系人=关系/称呼/注意点"></textarea>
          </div>
        </div>
        <div class="field">
          <label>本人聊天习惯</label>
          <textarea id="owner_style" placeholder="常用口头禅、标点习惯、回复长短、情绪风格"></textarea>
        </div>
        <div class="field">
          <label>本人聊天样本</label>
          <textarea id="style_samples" placeholder="粘贴几条号主自己发过的消息"></textarea>
        </div>
        <div class="field">
          <label>回复规则</label>
          <textarea id="reply_rules"></textarea>
        </div>
        <div class="field">
          <label>回复模板</label>
          <textarea id="reply_template"></textarea>
        </div>
        <div class="field">
          <label>上下文条数</label>
          <input id="context_messages" type="number" min="0" max="40" step="1" />
        </div>
        <div class="field">
          <label>视觉识别附加规则</label>
          <textarea id="vision_rules"></textarea>
        </div>
        <div class="grid">
          <div class="field">
            <label>测试联系人</label>
            <input id="test_contact" value="测试联系人" />
          </div>
          <div class="field">
            <label>测试消息</label>
            <input id="test_message" value="今晚有空吗？" />
          </div>
        </div>
        <div class="row">
          <button id="saveBtn" class="blue">保存配置</button>
          <button id="testReplyBtn">生成测试回复</button>
          <span id="saveHint" class="muted"></span>
          <span id="testReplyResult" class="muted"></span>
        </div>
      </section>

      <section class="log-workspace">
        <h2>日志</h2>
        <div id="logs" class="logs"></div>
      </section>
    </div>

    <aside class="side-stack">
      <section>
        <div class="notice">无法承诺任何平台账号风控结果。建议保留确认发送、限频、敏感词拦截，并遵守微信使用规则。</div>
        <h2>状态</h2>
        <div class="metrics">
          <div class="metric"><b id="seen">0</b><span>识别</span></div>
          <div class="metric"><b id="generated">0</b><span>生成</span></div>
          <div class="metric"><b id="sent">0</b><span>发送</span></div>
          <div class="metric"><b id="skipped">0</b><span>跳过</span></div>
        </div>
        <div id="readiness" class="notice"></div>
        <div id="lastError" class="muted"></div>
      </section>

      <section>
        <h2>待确认</h2>
        <div id="pending" class="pending-list"></div>
      </section>

      <section>
        <h2>对话队列</h2>
        <div id="queued" class="pending-list"></div>
      </section>

      <details class="fold">
        <summary>API</summary>
        <div class="fold-body">
          <div class="field">
            <label>API Base</label>
            <input id="api_base" placeholder="https://example.com/v1" />
          </div>
          <div class="field">
            <label>API Key</label>
            <input id="api_key" type="password" autocomplete="new-password" placeholder="留空则保留已保存密钥" />
          </div>
          <div class="field">
            <label>对话模型</label>
            <input id="model" />
          </div>
          <div class="field">
            <label>视觉模型</label>
            <input id="vision_model" placeholder="留空则使用对话模型" />
          </div>
          <div class="grid">
            <div class="field">
              <label>温度</label>
              <input id="temperature" type="number" min="0" max="2" step="0.1" />
            </div>
            <div class="field">
              <label>最大 Token</label>
              <input id="max_tokens" type="number" min="1" step="1" />
            </div>
          </div>
          <div class="field">
            <label>微信窗口关键词</label>
            <input id="wechat_window_keyword" />
          </div>
          <button id="testApiBtn">测试 API</button>
        </div>
      </details>

      <details class="fold">
        <summary>联系人与发送策略</summary>
        <div class="fold-body">
          <label class="switch"><input id="all_contacts_reply" type="checkbox" />回复所有联系人</label>
          <label class="switch"><input id="dry_run" type="checkbox" />仅预览，不发送</label>
          <label class="switch"><input id="require_confirmation" type="checkbox" />发送前需要确认</label>
          <label class="switch"><input id="enable_auto_send" type="checkbox" />允许自动发送</label>
          <div class="field">
            <label>回复名单</label>
            <textarea id="auto_reply_contacts" placeholder="每行一个联系人"></textarea>
          </div>
          <div class="field">
            <label>排除名单</label>
            <textarea id="excluded_contacts" placeholder="每行一个联系人"></textarea>
          </div>
          <div class="field">
            <label>敏感词拦截</label>
            <textarea id="blocked_keywords" placeholder="每行一个词"></textarea>
          </div>
          <div class="field">
            <label>触发词</label>
            <textarea id="trigger_keywords" placeholder="留空则不限制"></textarea>
          </div>
        </div>
      </details>

      <details class="fold">
        <summary>RPA 节奏</summary>
        <div class="fold-body">
          <div class="grid">
            <div class="field"><label>停顿后回复</label><input id="reply_wait_seconds" type="number" min="0" step=".5" /></div>
            <div class="field"><label>最多合并消息</label><input id="max_batch_messages" type="number" min="1" max="10" step="1" /></div>
            <div class="field"><label>最多回复气泡</label><input id="max_reply_bubbles" type="number" min="1" max="4" step="1" /></div>
            <div class="field"><label>轮询间隔</label><input id="poll_interval" type="number" min=".8" step=".1" /></div>
            <div class="field"><label>截图间隔</label><input id="screenshot_interval" type="number" min=".8" step=".1" /></div>
            <div class="field"><label>最小回复间隔</label><input id="min_msg_interval" type="number" min="0" step=".5" /></div>
            <div class="field"><label>聚焦等待</label><input id="focus_delay" type="number" min="0" step=".05" /></div>
            <div class="field"><label>发送前等待下限</label><input id="send_delay_min" type="number" min="0" step=".1" /></div>
            <div class="field"><label>发送前等待上限</label><input id="send_delay_max" type="number" min="0" step=".1" /></div>
            <div class="field"><label>气泡间隔下限</label><input id="bubble_delay_min" type="number" min="0" step=".1" /></div>
            <div class="field"><label>气泡间隔上限</label><input id="bubble_delay_max" type="number" min="0" step=".1" /></div>
            <div class="field"><label>打字延迟下限</label><input id="typing_delay_min" type="number" min="0" step=".01" /></div>
            <div class="field"><label>打字延迟上限</label><input id="typing_delay_max" type="number" min="0" step=".01" /></div>
          </div>
          <div class="field">
            <label>输入模式</label>
            <select id="input_mode">
              <option value="clipboard">剪贴板粘贴</option>
              <option value="keyboard">键盘逐字</option>
            </select>
          </div>
          <div class="field">
            <label>发送动作</label>
            <select id="send_hotkey">
              <option value="button">点击发送按钮</option>
              <option value="enter">Enter</option>
              <option value="ctrl_enter">Ctrl + Enter</option>
            </select>
          </div>
        </div>
      </details>
    </aside>
  </main>
  <script>
    const ids = [
      "api_base","api_key","model","vision_model","temperature","max_tokens","wechat_window_keyword",
      "system_prompt","owner_profile","owner_style","style_samples","contact_profiles","reply_rules","reply_template","vision_rules",
      "context_messages",
      "all_contacts_reply","dry_run","require_confirmation","enable_auto_send",
      "auto_reply_contacts","excluded_contacts","blocked_keywords","trigger_keywords",
      "reply_wait_seconds","max_batch_messages","max_reply_bubbles",
      "poll_interval","screenshot_interval","min_msg_interval","typing_delay_min","typing_delay_max",
      "send_delay_min","send_delay_max","bubble_delay_min","bubble_delay_max","focus_delay","input_mode","send_hotkey"
    ];
    const listFields = new Set(["auto_reply_contacts","excluded_contacts","blocked_keywords","trigger_keywords"]);
    const boolFields = new Set(["all_contacts_reply","dry_run","require_confirmation","enable_auto_send"]);
    const numberFields = new Set(["temperature","max_tokens","context_messages","reply_wait_seconds","max_batch_messages","max_reply_bubbles","poll_interval","screenshot_interval","min_msg_interval","typing_delay_min","typing_delay_max","send_delay_min","send_delay_max","bubble_delay_min","bubble_delay_max","focus_delay"]);
    const promptPresets = {
      owner_online: {
        label: "本人在线",
        context_messages: 8,
        reply_wait_seconds: 7,
        max_batch_messages: 4,
        max_reply_bubbles: 2,
        system_prompt: `你是号主本人的微信代聊助手。目标不是回答问题，而是像号主本人在线聊天。你必须贴合号主的性格、关系边界和聊天习惯，不说自己是 AI，不解释规则。`,
        owner_style: `短句为主，语气自然，熟人之间不要太正式。句末少用标点，不要每句都问问题。`,
        reply_rules: `1. 像号主本人，不像客服
2. 看关系和上下文，不逐条机械回复
3. 可以对方几句后只接一个重点
4. 1 到 2 条微信气泡，换行分隔
5. 拿不准就含糊一点或短问一句
6. 涉及钱、验证码、隐私、承诺和决定时不代答`,
        reply_template: `你正在替号主本人微信聊天

号主设定：
{owner_profile}

号主聊天习惯：
{owner_style}

号主聊天样本：
{style_samples}

聊天对象与关系：
{contact_profile}

最近上下文：
{context}

{contact} 这一轮说：
{message}

当前时间：{now}

按号主本人的习惯自然接话。不要逐条答题，不要解释。输出 1 到 2 条微信气泡，多条用换行分隔。`
      },
      familiar_light: {
        label: "熟人轻松",
        context_messages: 10,
        reply_wait_seconds: 8,
        max_batch_messages: 5,
        max_reply_bubbles: 2,
        system_prompt: `你是号主本人的微信代聊助手。回复要有熟人感，轻松一点，但不能油腻或过度热情。优先模仿号主自己的说话习惯。`,
        owner_style: `像熟人微信聊天，短句，能用“哈哈”“行”“好呀”“我看下”就别写长。少用标点，不连续追问。`,
        reply_rules: `1. 像熟人接话，不像回答题
2. 等对方这一轮说完再接
3. 抓一个重点聊，不必每句都回
4. 可分 1 到 2 条气泡
5. 不编造经历，不替号主承诺`,
        reply_template: `号主本人设定：
{owner_profile}

号主平时怎么聊：
{owner_style}

聊天样本：
{style_samples}

对方关系：
{contact_profile}

上下文：
{context}

{contact} 这一轮说：
{message}

像号主本人和熟人聊天一样自然接一句。`
      },
      work_owner: {
        label: "工作克制",
        context_messages: 8,
        reply_wait_seconds: 5,
        max_batch_messages: 4,
        max_reply_bubbles: 2,
        system_prompt: `你是号主本人的微信代聊助手，用号主本人的口吻处理工作聊天。回复要短、清楚、稳，不替号主做未经确认的承诺。`,
        owner_style: `工作微信里简洁一点，需要确认就说“我看下”“我确认下”。不写长段，不用感叹号。`,
        reply_rules: `1. 像号主本人处理工作微信
2. 合并理解对方这一轮消息
3. 简洁回复，不逐条解释
4. 不确定就说确认一下
5. 排期、报价、合同、转账等不代拍板`,
        reply_template: `号主设定：
{owner_profile}

工作聊天习惯：
{owner_style}

对象关系：
{contact_profile}

上下文：
{context}

{contact} 这一轮说：
{message}

用号主本人工作微信口吻回复。`
      }
    };
    let configDirty = false;
    let configLoaded = false;

    function el(id) { return document.getElementById(id); }
    async function api(path, options = {}) {
      const res = await fetch(path, {
        headers: { "Content-Type": "application/json" },
        ...options
      });
      const data = await res.json();
      if (!res.ok || data.ok === false) throw new Error(data.error || res.statusText);
      return data;
    }
    function fillConfig(config) {
      for (const id of ids) {
        const node = el(id);
        if (!node || id === "api_key") continue;
        const value = config[id];
        if (boolFields.has(id)) node.checked = !!value;
        else if (listFields.has(id)) node.value = Array.isArray(value) ? value.join("\n") : "";
        else node.value = value ?? "";
      }
      el("api_key").placeholder = config.api_key_set ? `已保存 ${config.api_key_preview}` : "请输入 API Key";
      el("keyPill").textContent = config.api_key_set ? "API Key 已配置" : "API Key 未配置";
      el("keyPill").className = config.api_key_set ? "pill on" : "pill off";
      configLoaded = true;
    }
    function markDirty() {
      configDirty = true;
      el("saveHint").textContent = "有未保存配置";
    }
    function collectConfig() {
      const config = {};
      for (const id of ids) {
        const node = el(id);
        if (!node) continue;
        if (id === "api_key" && !node.value.trim()) continue;
        if (boolFields.has(id)) config[id] = node.checked;
        else if (listFields.has(id)) config[id] = node.value.split(/\n|,/).map(x => x.trim()).filter(Boolean);
        else if (numberFields.has(id)) config[id] = Number(node.value);
        else config[id] = node.value;
      }
      return config;
    }
    function initPromptPresets() {
      const select = el("promptPreset");
      if (!select) return;
      select.innerHTML = Object.entries(promptPresets).map(([key, preset]) => `<option value="${key}">${escapeHtml(preset.label)}</option>`).join("");
      select.value = "owner_online";
    }
    function applyPromptPreset(key) {
      const preset = promptPresets[key] || promptPresets.owner_online;
      for (const field of ["system_prompt", "owner_style", "reply_rules", "reply_template", "context_messages", "reply_wait_seconds", "max_batch_messages", "max_reply_bubbles"]) {
        const node = el(field);
        if (node && preset[field] !== undefined) node.value = preset[field];
      }
      markDirty();
    }
    async function saveConfig() {
      el("saveHint").textContent = "保存中...";
      const data = await api("/api/config", { method: "POST", body: JSON.stringify(collectConfig()) });
      configDirty = false;
      fillConfig(data.config);
      el("api_key").value = "";
      el("saveHint").textContent = "已保存";
      setTimeout(() => el("saveHint").textContent = "", 1800);
    }
    function renderStatus(data) {
      if (!configLoaded || !configDirty) fillConfig(data.config);
      el("runPill").textContent = data.running ? "运行中" : "未运行";
      el("runPill").className = data.running ? "pill on" : "pill off";
      for (const key of ["seen","generated","sent","skipped"]) el(key).textContent = data.stats[key] || 0;
      el("lastError").textContent = data.last_error ? `最近错误：${data.last_error}` : "";
      const readiness = data.readiness || [];
      el("readiness").style.display = readiness.length ? "block" : "none";
      el("readiness").innerHTML = readiness.map(escapeHtml).join("<br>");
      el("pending").innerHTML = data.pending.length ? data.pending.map(item => `
        <div class="item">
          <div class="item-head"><b>${escapeHtml(item.contact)}</b><span>${escapeHtml(item.time)}</span></div>
          <div class="msg">${escapeHtml(item.message)}</div>
          <div class="reply">${escapeHtml(item.reply)}</div>
          <div class="row">
            <button class="primary" onclick="sendPending('${item.id}')">发送</button>
            <button onclick="skipPending('${item.id}')">跳过</button>
          </div>
        </div>
      `).join("") : '<div class="muted">暂无待确认回复</div>';
      const queued = data.queued || [];
      el("queued").innerHTML = queued.length ? queued.map(item => `
        <div class="item">
          <div class="item-head"><b>${escapeHtml(item.contact)}</b><span>${Number(item.count || 0)} 条</span></div>
          <div class="msg">${escapeHtml(item.last_seen)}</div>
        </div>
      `).join("") : '<div class="muted">暂无等待中的对话</div>';
      el("logs").innerHTML = data.logs.length ? data.logs.map(log => `
        <div class="log">
          <span>${escapeHtml(log.time.slice(11))}</span>
          <span class="level-${escapeHtml(log.level)}">${escapeHtml(log.level)}</span>
          <span>${escapeHtml(log.message)}</span>
        </div>
      `).join("") : '<div class="log-empty">暂无日志</div>';
    }
    function escapeHtml(value) {
      return String(value ?? "").replace(/[&<>"']/g, ch => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#039;" }[ch]));
    }
    async function refresh() {
      try {
        const data = await api("/api/status");
        renderStatus(data);
      } catch (err) {
        el("lastError").textContent = err.message;
      }
    }
    async function sendPending(id) { await api(`/api/pending/${id}/send`, { method: "POST", body: "{}" }); await refresh(); }
    async function skipPending(id) { await api(`/api/pending/${id}/skip`, { method: "POST", body: "{}" }); await refresh(); }
    window.sendPending = sendPending;
    window.skipPending = skipPending;

    el("saveBtn").onclick = () => saveConfig().catch(err => el("saveHint").textContent = err.message);
    el("applyPresetBtn").onclick = () => applyPromptPreset(el("promptPreset").value);
    el("applyDefaultPromptBtn").onclick = () => {
      el("promptPreset").value = "owner_online";
      applyPromptPreset("owner_online");
    };
    el("startBtn").onclick = async () => {
      await saveConfig();
      await api("/api/start", { method: "POST", body: "{}" });
      await refresh();
    };
    el("stopBtn").onclick = async () => { await api("/api/stop", { method: "POST", body: "{}" }); await refresh(); };
    el("testApiBtn").onclick = async () => {
      el("saveHint").textContent = "测试中...";
      try {
        await saveConfig();
        const data = await api("/api/test-api", { method: "POST", body: "{}" });
        el("saveHint").textContent = data.reply;
      } catch (err) {
        el("saveHint").textContent = err.message;
      }
    };
    el("testReplyBtn").onclick = async () => {
      el("testReplyResult").textContent = "生成中...";
      try {
        await saveConfig();
        const data = await api("/api/test-reply", { method: "POST", body: JSON.stringify({ contact: el("test_contact").value, message: el("test_message").value }) });
        el("testReplyResult").textContent = data.reply;
      } catch (err) {
        el("testReplyResult").textContent = err.message;
      }
    };
    for (const id of ids) {
      const node = el(id);
      if (!node) continue;
      node.addEventListener("input", markDirty);
      node.addEventListener("change", markDirty);
    }
    initPromptPresets();
    refresh();
    setInterval(refresh, 2200);
  </script>
</body>
</html>
"""


def read_json_body(handler: BaseHTTPRequestHandler) -> dict[str, Any]:
    length = int(handler.headers.get("Content-Length") or 0)
    if length <= 0:
        return {}
    body = handler.rfile.read(length).decode("utf-8")
    return json.loads(body or "{}")


class AppHandler(BaseHTTPRequestHandler):
    store: ConfigStore
    bot: BotController

    def log_message(self, format: str, *args: Any) -> None:
        return

    def send_json(self, payload: dict[str, Any], status: HTTPStatus = HTTPStatus.OK) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == "/":
            raw = INDEX_HTML.encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        if parsed.path == "/api/config":
            self.send_json({"ok": True, "config": public_config(self.store.get())})
            return
        if parsed.path == "/api/status":
            payload = self.bot.status()
            payload["ok"] = True
            self.send_json(payload)
            return
        self.send_json({"ok": False, "error": "Not found"}, HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        try:
            body = read_json_body(self)
            if parsed.path == "/api/config":
                config = self.store.save(body)
                self.send_json({"ok": True, "config": public_config(config)})
                return
            if parsed.path == "/api/start":
                self.bot.start()
                self.send_json({"ok": True})
                return
            if parsed.path == "/api/stop":
                self.bot.stop()
                self.send_json({"ok": True})
                return
            if parsed.path == "/api/test-api":
                self.send_json({"ok": True, "reply": self.bot.test_api()})
                return
            if parsed.path == "/api/test-reply":
                self.send_json({"ok": True, "reply": self.bot.test_reply(str(body.get("contact", "")), str(body.get("message", "")))})
                return
            pending_match = re.fullmatch(r"/api/pending/([^/]+)/(send|skip)", parsed.path)
            if pending_match:
                item_id, action = pending_match.groups()
                item = self.bot.send_pending(item_id) if action == "send" else self.bot.skip_pending(item_id)
                self.send_json({"ok": True, "item": item})
                return
            self.send_json({"ok": False, "error": "Not found"}, HTTPStatus.NOT_FOUND)
        except Exception as exc:
            self.bot.log("error", str(exc))
            self.send_json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_REQUEST)


def run_server(host: str, port: int, open_browser: bool) -> None:
    store = ConfigStore(CONFIG_PATH)
    bot = BotController(store)
    AppHandler.store = store
    AppHandler.bot = bot
    server = ThreadingHTTPServer((host, port), AppHandler)
    url = f"http://{host}:{port}/"
    print(f"微信 AI RPA 控制台已启动: {url}")
    print("按 Ctrl+C 停止")
    if open_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        bot.stop()
        server.server_close()


def check_config() -> None:
    store = ConfigStore(CONFIG_PATH)
    config = store.get()
    print("配置文件:", CONFIG_PATH)
    print("API Base:", config["api_base"])
    print("模型:", config["model"])
    print("API Key:", "已配置" if config.get("api_key") or os.getenv("WECHAT_AI_API_KEY") else "未配置")
    print("默认仅预览:", config["dry_run"])
    print("发送前确认:", config["require_confirmation"])


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="微信 AI RPA 控制台")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址")
    parser.add_argument("--port", type=int, default=8765, help="监听端口")
    parser.add_argument("--open", action="store_true", help="启动后打开浏览器")
    parser.add_argument("--check", action="store_true", help="检查配置后退出")
    return parser.parse_args()


if __name__ == "__main__":
    args = parse_args()
    if args.check:
        check_config()
    else:
        run_server(args.host, args.port, args.open)
