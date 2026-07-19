# AI Employee Platform

欢迎使用 **AI Employee Platform** 交互界面。

## 快速开始

1. **选择 AI 员工** — 聊天开始时，系统会列出所有可用的 AI 员工，点击选择一个开始对话
2. **直接对话** — 像聊天一样输入消息，AI 员工会实时响应
3. **提交任务** — 使用 `/task 任务内容` 提交需要多步骤执行的复杂任务
4. **查询状态** — 使用 `/status 任务ID` 查看任务执行进度和结果

## 可用命令

| 命令 | 说明 |
|------|------|
| `/task <内容>` | 提交复杂任务给 LangGraph 执行引擎 |
| `/status <ID>` | 查询已提交任务的执行状态 |
| `/switch` | 切换到其他 AI 员工 |
| `/help` | 显示帮助信息 |

## 系统架构

本界面通过 HTTP API 与后端服务通信：

- **Employee API** — 员工管理、对话、任务提交
- **LangGraph** — AI 任务执行引擎（7 节点工作流）
- **Letta** — AI 员工记忆管理
- **LiteLLM** — 统一 LLM 网关

---

*服务器: 101.251.219:42 | 项目: /data/ai-employee-platform*
