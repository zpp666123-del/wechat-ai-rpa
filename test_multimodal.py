import requests
import json
import base64
import os
from pathlib import Path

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

# 创建一个简单的测试图片（微信聊天模拟）
test_image_b64 = ""  # 这里需要实际截图

prompt = """你是一名微信聊天窗口分析助手。请仔细分析这张微信窗口截图，返回以下 JSON：

{
    "contacts": ["当前窗口可见的所有联系人列表"],
    "last_msg": {
        "contact": "最新消息的联系人",
        "text": "最新消息的文本内容",
        "is_self": true/false,
        "contact_pos": {"x": 100, "y": 200},
        "msg_pos": {"x": 100, "y": 300},
        "input_pos": {"x": 200, "y": 500}
    }
}

规则：
1. 如果最新消息是自己发的，last_msg 设为 null
2. 如果最新消息是对方发来的，contact 设为 null
3. 坐标是相对于整个截图的像素位置
4. 只返回 JSON，不要其他内容"""

headers = {
    "Authorization": f"Bearer {API_KEY}",
    "Content-Type": "application/json"
}

# 由于没有实际截图，先用纯文本测试
payload = {
    "model": MODEL,
    "messages": [
        {
            "role": "system",
            "content": "你是一个精确的微信窗口分析助手，只返回 JSON 格式的结果。"
        },
        {
            "role": "user",
            "content": "我现在打开了一个微信聊天窗口，窗口标题是'微信'。请告诉我如何设计一个自动回复功能？"
        }
    ],
    "temperature": 0.1,
    "max_tokens": 500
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
        print("\n✅ 文字分析测试成功！")
    else:
        print("Error:", resp.text)
except Exception as e:
    print("Error:", e)
