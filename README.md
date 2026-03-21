# 游戏行业信息收集（每日更新）

一个用于游戏行业资讯抓取、整理、展示和定向查询的 Python 项目，包含：
- 日常采集与报告生成
- 精准采集（按游戏关键词 + 站点范围）
- Web 管理端（本地）
- ai分析（需要使用自己的key）
- 图片识别（需要修改还在整）
后续更新
-ai解读可选
-图片识别修改
-制作可控制面板
-增加邮箱暴力解算逻辑
-继续优化抓取逻辑

## 快速开始

1. 安装依赖
```powershell
pip install -r 环境/requirements.txt
```

2. 准备环境变量
```powershell
Copy-Item .env.example .env
```
然后在 `.env` 中填写你自己的邮箱和 API Key。

3. 准备收件人配置
```powershell
Copy-Item 配置文件/recipients_config.example.json 配置文件/recipients_config.json
```

4. 运行（示例）
```powershell
python 脚本/start_crawler.py
```

## 安全说明

- 仓库不包含真实 `.env`、历史采集数据、日志、真实收件人列表。
- 你需要本地自行创建：
  - `.env`
  - `配置文件/recipients_config.json`

## 开源说明

- `说明文档` 目录仅保留 `README.md`。
- 其余过程记录和内部文件不在开源仓库中。

