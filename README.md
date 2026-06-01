# WeChat AI RPA Console

本工具通过本地桌面自动化工作：截取微信窗口、调用兼容 OpenAI Chat Completions 的模型分析和生成回复，再在用户确认后通过桌面输入发送。它不注入、不修改微信客户端，也不读取微信本地数据库。

> 无法承诺任何平台账号风控结果。请遵守微信使用规则，建议开启确认发送、限频和敏感词拦截。

## 安装

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

## 启动

```powershell
.\run.ps1
```

默认地址：

```text
http://127.0.0.1:8765/
```

如果手动启动，请使用虚拟环境里的 Python，避免全局 Python 缺少桌面自动化依赖：

```powershell
.\.venv\Scripts\python.exe main.py --open
```

首次启动会生成 `config.json`。也可以用环境变量提供密钥：

```powershell
$env:WECHAT_AI_API_KEY="你的 API Key"
python main.py --open
```

## 使用建议

- 先在控制台保存 API Base、API Key、模型和 Prompt。
- 保持 `仅预览` 和 `发送前需要确认` 开启，确认流程稳定后再调整策略。
- 回复名单为空且未开启“回复所有联系人”时，不会自动处理任何联系人。
- 敏感词命中时会跳过生成和发送，适合拦截验证码、转账、收款等消息。
- 中文输入默认使用剪贴板粘贴；键盘逐字模式只适合 ASCII 文本。

## 快速检查

```powershell
.\.venv\Scripts\python.exe main.py --check
.\.venv\Scripts\python.exe -m py_compile main.py test_api.py test_multimodal.py
```
