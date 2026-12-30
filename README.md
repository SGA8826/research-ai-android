# Research AI v0.2 — Android + Web 科研助手

## 本阶段实现
- 多来源学术检索：OpenAlex、Crossref、arXiv、Semantic Scholar（并行检索、去重、显示来源）
- PDF 上传和全文文本提取（PyMuPDF；30 MB 限制）
- PDF 分析问答接口（模型回答要求标注原文页码标记）
- SQLite 文献库、收藏、笔记、标签字段
- 多模型切换：服务器端配置多个 OpenAI Chat Completions 兼容模型
- PWA manifest 与 service worker；响应式手机网页

## 本地运行
Python 3.10+

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
```

复制 `.env.example` 为 `.env`，编辑 `AI_MODELS_JSON`，填入模型服务商提供的 API Key、base_url 和 model。不要把密钥提交到 Git 或放进前端代码。

启动：
```bash
uvicorn app:app --reload
```
打开 http://127.0.0.1:8000

## Android 使用
当前交付的是可安装到手机主屏幕的 PWA 起步版。部署到 HTTPS 域名后，用 Android Chrome 打开网页，选择“安装应用/添加到主屏幕”。
若要生成原生 APK，可在下一步用 Capacitor 包装此 Web 前端，并配置 Android Studio 构建签名。当前 ZIP 尚未包含已签名 APK。

## 真实数据库说明
- OpenAlex、Crossref、arXiv、Semantic Scholar API 均为真实外部学术服务。
- 各服务可用性、速率限制和字段覆盖不同；Semantic Scholar 可配置 API Key。
- 结果是元数据与服务提供的摘要，不等于开放全文。全文获取必须遵守出版商许可和开放获取政策。

## PDF 说明
- 支持文本型 PDF。扫描件需要 OCR，当前版本会提示无法提取文本。
- 目前 PDF 全文问答将开头最多 45,000 字符作为上下文，尚未实现向量检索/RAG，也不保证长论文每一页都被模型读到。
- 上传的 PDF 和提取文本保存在本地项目目录；请仅上传你有权处理的文件。尚无用户登录、权限隔离、加密存储或云端备份。

## 数据持久化
SQLite 数据库 `research_ai.db`，PDF 原文件存放 `uploads/`。请定期备份这两个位置。
收藏/笔记目前是本机单实例数据，不提供多用户账号与跨设备同步。

## 下一阶段
1. RAG：按页切片、向量索引、检索相关段落后再问答，提升长文档准确性。
2. OCR：支持扫描版论文。
3. 用户账号、加密、云端同步与权限管理。
4. Capacitor Android 项目、APK 构建和签名。
5. 期刊匹配、期刊指标校验、研究热点与订阅简报。
