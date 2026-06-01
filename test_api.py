import json
import os
from pathlib import Path

import requests

API_BASE = "https://apihub.agnes-ai.com/v1"
MODEL = "agnes-2.0-flash"

config_path = Path(__file__).resolve().parent / "config.json"
if config_path.exists():
    config = json.loads(config_path.read_text(encoding="utf-8"))
    API_BASE = config.get("api_base") or API_BASE
    MODEL = config.get("model") or MODEL

API_KEY = os.getenv("WECHAT_AI_API_KEY") or (config.get("api_key") if config_path.exists() else "")

if not API_KEY:
    raise SystemExit("请先在 config.json 或 WECHAT_AI_API_KEY 中配置 API Key")

# 测试纯文本对话
payload = {
    "model": MODEL,
    "messages": [
        {
            "role": "system",
            "content": "你是一个微信聊天自动回复助手。"
        },
        {
            "role": "user",
            "content": "你好，帮我测试一下这个 API 是否正常工作？"
        }
    ],
    "temperature": 0.7,
    "max_tokens": 200
}

headers = {
    "Authorization": f"Bearer {API_KEY}",
    "Content-Type": "application/json"
}

try:
    resp = requests.post(
        f"{API_BASE}/chat/completions",
        headers=headers,
        json=payload,
        timeout=30
    )
    print("Status:", resp.status_code)
    if resp.status_code == 200:
        data = resp.json()
        reply = data["choices"][0]["message"]["content"]
        print("Response:", reply)
        print("\n✅ API 连接成功！")
    else:
        print("Error:", resp.text)
        print("\n❌ API 连接失败！")
except Exception as e:
    print("Error:", e)
    print("\n❌ API 连接失败！")
