# 小说角色异步抽取任务清单

目标：点击“生成角色卡”后立即创建可见的角色卡草稿，由后台异步完成原文/RAG 证据召回和角色信息提取。

## 本轮任务

- [x] 梳理现有角色卡、作品原文、RAG、模型调用和后台线程池实现。
- [x] 为 `WorkRole` 增加异步提取状态字段。
- [x] 增加数据库 v24 迁移，兼容已有桌面端数据库。
- [x] 将角色提取接口改为立即创建草稿角色卡。
- [x] 接入现有 `LLM_BUILD_WORKERS` 后台任务队列。
- [x] 实现提取阶段状态：排队、检索证据、提炼、保存、完成、失败。
- [x] 增加服务重启后的中断任务恢复处理。
- [x] 增加失败角色卡的重新提取接口。
- [x] 增加通用角色证据召回，支持 RAG 和无向量索引时的章节切片降级。
- [x] 将外貌、性格、背景、对白词库召回接入异步抽取主流程，并保留无 RAG 时的章节切片降级。
- [x] 将实验版混合排序权重接入主流程：语义相似度 × 5、外貌/性格命中 × 0.5、角色名命中 × 2、外貌与性格同时命中额外加分；背景/对白字段追加对应词库命中分。
- [x] 增加通用角色卡提取 Prompt，限制只能使用提供的原文证据。
- [x] 后台提取只补充空字段，避免覆盖用户手工编辑内容。
- [x] 前端增加处理中状态、旋转提示、自动轮询和失败重试。
- [x] 前端在后台完成后刷新角色卡字段。
- [x] 补充接口级异步创建与重试测试用例。

## 验证状态

- [x] Python 编译检查：`backend/.venv/bin/python -m compileall -q backend`
- [x] 前端构建：`npm run build`
- [x] 数据库迁移检查：确认 `work_roles` 已包含 v24 新字段
- [x] 差异检查：`git diff --check`
- [x] API 冒烟检查：抽取接口立即返回 `extractionStatus=queued`
- [x] 对照代码调用链：确认异步 worker 调用 `retrieve_work_role_extraction_evidence_by_field`。
- [x] 对照代码调用链：确认召回结果按 `appearance / personality / background / dialogue` 标记后再进入抽取 Prompt。
- [ ] 配置真实模型 API Key 后完成一次完整抽取验证
- [ ] 安装 pytest 后执行新增测试和完整测试套件

## 后续任务

- [ ] 在角色卡页面展示“待确认内容”和证据章节。
- [ ] 将实际对白示例加入角色聊天 Prompt 的可编辑参考区。
- [ ] 增加后台任务超时和主动取消能力。
- [ ] 增加角色抽取结果的人工确认状态，确认后再标记为正式角色卡。
- [ ] 使用不同作品、不同角色做回归验证，确认没有角色名和作品案例泄漏。

## 关键接口

```text
POST /api/works/{work_id}/roles/extract
POST /api/works/{work_id}/roles/extract/evidence-preview
POST /api/works/{work_id}/roles/{role_id}/extract/retry
GET  /api/works/{work_id}/roles
```

证据预览接口只读，不创建角色卡；入参为 `name` 和 `aliases`，返回当前作品范围内按评分排序的 Top 5 原文片段。

角色卡状态字段：

```text
extractionStatus
extractionStage
extractionError
```
