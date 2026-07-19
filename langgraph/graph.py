"""
AI Employee Platform - LangGraph 工作流运行时
实现 AI 员工的任务执行图：
  Receive Task -> Planner -> Knowledge Search -> Tool Decision -> Execute -> Reflect -> Memory Update

知识检索流程（RAG）：
  Query -> Embedding(10.230.22.2:8081) -> Qdrant Search(10.230.22.2:6333) -> Reranker(10.230.22.2:8082) -> Results
  每个员工独立 collection: employee_{employee_id}_knowledge
"""

import os
import json
import uuid
from datetime import datetime
from typing import TypedDict, Annotated, Optional
from operator import add

from fastapi import FastAPI
from pydantic import BaseModel
import httpx
from langgraph.graph import StateGraph, START, END
from langgraph.graph.message import add_messages
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg_pool import AsyncConnectionPool
from langchain_core.messages import HumanMessage, AIMessage, SystemMessage
from langchain_core.tools import tool
from langchain_openai import ChatOpenAI
import io

# ── 配置 ──────────────────────────────────────────────

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql://ai_employee:ChangeMe123!@postgres:5432/ai_employee_os",
)
LITELLM_URL = os.getenv("LITELLM_URL", "http://litellm:4000")
LETTA_URL = os.getenv("LETTA_URL", "http://letta:8283")

# 向量服务器各组件地址
EMBEDDING_URL = os.getenv("EMBEDDING_URL", "http://10.230.22.2:8081")
RERANKER_URL = os.getenv("RERANKER_URL", "http://10.230.22.2:8082")
QDRANT_URL = os.getenv("QDRANT_URL", "http://10.230.22.2:6333")

# 不同节点使用不同模型的配置
MODEL_CONFIG = {
    # planner/reflector 使用 DeepSeek（快速 + 成本低）
    "planner": os.getenv("PLANNER_MODEL", "gpugeek-deepseek-v4-flash"),
    "knowledge": os.getenv("KNOWLEDGE_MODEL", "gpugeek-gpt-5-mini"),
    "executor": os.getenv("EXECUTOR_MODEL", "gpugeek-deepseek-v4-flash"),
    "reflector": os.getenv("REFLECTOR_MODEL", "gpugeek-deepseek-v4-flash"),
    "memory": os.getenv("MEMORY_MODEL", "gpugeek-gpt-5-mini"),
}

# ── State 定义 ───────────────────────────────────────

class EmployeeState(TypedDict):
    """LangGraph 共享状态"""
    employee_id: str
    letta_agent_id: str  # Letta Agent ID（非业务 employee_id）
    task_id: str
    task_content: str
    priority: str

    # 消息链（用于 LLM 上下文）
    messages: Annotated[list, add_messages]

    # 各节点的输出
    plan: str
    knowledge_documents: list[str]
    tool_calls: list[dict]
    execution_result: str
    reflection: dict
    memory_update: str
    is_simple_chat: bool  # 是否为简单对话（跳过 tool_decision + reflect）

    # 最终输出
    reply: str
    sources: list[str]
    error: str


# ── LLM 工厂 ────────────────────────────────────────

def get_llm(model_name: str) -> ChatOpenAI:
    """创建指向 LiteLLM Proxy 的 LLM 客户端"""
    return ChatOpenAI(
        model=model_name,
        api_key="sk-ai-employee-master",
        base_url=f"{LITELLM_URL}/v1",
        temperature=0.7,
    )


def extract_content(response) -> str:
    """提取 LLM 回复内容（兼容 DeepSeek reasoning_content）"""
    if response.content:
        return response.content
    # DeepSeek 模型可能把回复放在 reasoning_content 中
    reasoning = response.additional_kwargs.get("reasoning_content", "")
    if reasoning:
        return reasoning
    return ""


# ── 内置 Tools（LLM 可自主调用） ──────────────────────

@tool
def parse_excel_file(file_content_b64: str, filename: str) -> str:
    """解析 Excel (.xlsx) 文件，提取所有 Sheet 的数据为文本。
    
    Args:
        file_content_b64: Excel 文件的 base64 编码内容
        filename: 文件名（用于日志）
    
    Returns:
        每个 Sheet 的数据，格式为 [Sheet名] 列1 | 列2 | 列3 ...
    """
    import base64
    try:
        from openpyxl import load_workbook
        file_bytes = base64.b64decode(file_content_b64)
        wb = load_workbook(io.BytesIO(file_bytes), read_only=True, data_only=True)
        sheets_text = []
        for ws in wb.worksheets:
            rows = []
            for row in ws.iter_rows(values_only=True):
                cells = [str(c) if c is not None else "" for c in row]
                rows.append(" | ".join(cells))
            if rows:
                sheets_text.append(f"[Sheet: {ws.title}]\n" + "\n".join(rows))
        wb.close()
        return "\n\n".join(sheets_text) if sheets_text else "Excel 文件为空"
    except ImportError:
        return "错误：openpyxl 未安装，无法解析 Excel 文件"
    except Exception as e:
        return f"Excel 解析错误：{str(e)}"


@tool
def parse_pptx_file(file_content_b64: str, filename: str) -> str:
    """解析 PowerPoint (.pptx) 文件，提取所有幻灯片的文本内容。
    
    Args:
        file_content_b64: PPT 文件的 base64 编码内容
        filename: 文件名（用于日志）
    
    Returns:
        每张幻灯片的文本，格式为 [幻灯片N] 标题: ... 内容: ...
    """
    import base64
    try:
        from pptx import Presentation
        file_bytes = base64.b64decode(file_content_b64)
        prs = Presentation(io.BytesIO(file_bytes))
        slides_text = []
        for i, slide in enumerate(prs.slides, 1):
            texts = []
            title = ""
            for shape in slide.shapes:
                if shape.has_text_frame:
                    text = shape.text_frame.text.strip()
                    if text:
                        if not title and shape == slide.shapes[0]:
                            title = text
                        texts.append(text)
            slide_content = f"[幻灯片 {i}]"
            if title:
                slide_content += f" 标题: {title}"
            if texts:
                slide_content += "\n" + "\n".join(texts)
            slides_text.append(slide_content)
        return "\n\n".join(slides_text) if slides_text else "PPT 文件为空"
    except ImportError:
        return "错误：python-pptx 未安装，无法解析 PPT 文件"
    except Exception as e:
        return f"PPT 解析错误：{str(e)}"


@tool
def generate_pptx(title: str, slides_content: str, output_filename: str = "") -> str:
    """根据内容生成 PowerPoint (.pptx) 文件，返回 base64 编码的文件内容。

    Args:
        title: 演示文稿标题（也会作为文件名的一部分）
        slides_content: 幻灯片内容，JSON 格式。每个元素是一张幻灯片：
            [{"title": "幻灯片标题", "content": "正文内容（支持多行）", "layout": "title_and_content"}]
            layout 可选: title_only, title_and_content, blank
        output_filename: 输出文件名（可选，默认用 title）

    Returns:
        base64 编码的 pptx 文件内容，前缀 "PPTX_BASE64:"
    """
    import base64, re
    try:
        from pptx import Presentation
        from pptx.util import Inches, Pt, Emu
        from pptx.dml.color import RGBColor
        from pptx.enum.text import PP_ALIGN

        prs = Presentation()
        prs.slide_width = Inches(13.333)
        prs.slide_height = Inches(7.5)

        # 解析 slides_content
        try:
            # 清理可能的 markdown 代码块
            raw = slides_content.strip()
            if raw.startswith("```"):
                lines = raw.split("\n")
                # 去掉首尾的 ```
                if lines[0].startswith("```"):
                    lines = lines[1:]
                if lines and lines[-1].strip() == "```":
                    lines = lines[:-1]
                raw = "\n".join(lines)
            slides_data = json.loads(raw)
        except json.JSONDecodeError:
            # 如果不是 JSON，按段落拆分为多张幻灯片
            paragraphs = [p.strip() for p in slides_content.split("\n\n") if p.strip()]
            slides_data = []
            for i, para in enumerate(paragraphs):
                lines = para.split("\n", 1)
                slides_data.append({
                    "title": lines[0].strip() if lines else f"Slide {i+1}",
                    "content": lines[1].strip() if len(lines) > 1 else "",
                    "layout": "title_and_content"
                })

        if not slides_data:
            slides_data = [{"title": title, "content": slides_content, "layout": "title_and_content"}]

        for slide_info in slides_data:
            slide_title = slide_info.get("title", "")
            slide_content = slide_info.get("content", "")
            layout_type = slide_info.get("layout", "title_and_content")

            # 选择布局
            if layout_type == "title_only":
                slide_layout = prs.slide_layouts[5]  # blank
            elif layout_type == "blank":
                slide_layout = prs.slide_layouts[6]  # blank
            else:
                slide_layout = prs.slide_layouts[5]  # blank (自己画)

            slide = prs.slides.add_slide(slide_layout)

            # 标题
            if slide_title:
                txBox = slide.shapes.add_textbox(Inches(0.8), Inches(0.4), Inches(11.7), Inches(1.2))
                tf = txBox.text_frame
                tf.word_wrap = True
                p = tf.paragraphs[0]
                p.text = slide_title
                p.font.size = Pt(32)
                p.font.bold = True
                p.font.color.rgb = RGBColor(0x33, 0x33, 0x33)

            # 正文
            if slide_content:
                txBox = slide.shapes.add_textbox(Inches(0.8), Inches(1.8), Inches(11.7), Inches(5.0))
                tf = txBox.text_frame
                tf.word_wrap = True

                lines = slide_content.split("\n")
                for i, line in enumerate(lines):
                    if i == 0:
                        p = tf.paragraphs[0]
                    else:
                        p = tf.add_paragraph()

                    line = line.strip()
                    if not line:
                        continue

                    # 处理列表项
                    if line.startswith("- ") or line.startswith("* ") or line.startswith("• "):
                        line = line[2:]
                        p.level = 0
                        p.text = "• " + line
                        p.font.size = Pt(18)
                    elif re.match(r"^\d+[\.\)]\s", line):
                        p.level = 0
                        p.text = line
                        p.font.size = Pt(18)
                    elif line.startswith("## ") or line.startswith("### "):
                        p.text = line.lstrip("# ").strip()
                        p.font.size = Pt(24)
                        p.font.bold = True
                    else:
                        p.text = line
                        p.font.size = Pt(18)

                    p.font.color.rgb = RGBColor(0x44, 0x44, 0x44)
                    p.space_after = Pt(6)

        # 导出为 bytes
        buf = io.BytesIO()
        prs.save(buf)
        buf.seek(0)
        b64_content = base64.b64encode(buf.read()).decode()

        filename = output_filename or f"{title}.pptx"
        if not filename.endswith(".pptx"):
            filename += ".pptx"

        return f"PPTX_BASE64:{filename}:{b64_content}"

    except ImportError:
        return "错误：python-pptx 未安装"
    except Exception as e:
        return f"PPT 生成错误：{str(e)}"


# 所有可用工具列表
ALL_TOOLS = [parse_excel_file, parse_pptx_file, generate_pptx]


# ── 向量检索辅助函数 ─────────────────────────────────

def get_collection_name(employee_id: str) -> str:
    """获取员工对应的 Qdrant collection 名称"""
    return f"employee_{employee_id}_knowledge"


async def ensure_collection_exists(employee_id: str) -> bool:
    """确保员工的 Qdrant collection 存在，不存在则自动创建"""
    collection_name = get_collection_name(employee_id)
    async with httpx.AsyncClient(timeout=10.0) as client:
        try:
            # 检查 collection 是否存在
            resp = await client.get(f"{QDRANT_URL}/collections/{collection_name}")
            if resp.status_code == 200:
                return True
            # 创建 collection
            resp = await client.put(
                f"{QDRANT_URL}/collections/{collection_name}",
                json={
                    "vectors": {
                        "size": 1024,
                        "distance": "Cosine"
                    }
                }
            )
            resp.raise_for_status()
            return True
        except Exception as e:
            print(f"[Qdrant] Collection init failed for {collection_name}: {e}")
            return False


async def embed_text(text: str) -> list[float]:
    """调用 Embedding 服务将文本转为向量"""
    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.post(
            f"{EMBEDDING_URL}/embed",
            json={"inputs": [text], "normalize": True}
        )
        resp.raise_for_status()
        data = resp.json()
        # TEI 返回格式: [[0.1, 0.2, ...]]
        if isinstance(data, list) and len(data) > 0:
            return data[0]
        raise ValueError(f"Unexpected embedding response format: {data}")


async def search_qdrant(employee_id: str, vector: list[float], limit: int = 10) -> list[dict]:
    """在 Qdrant 中搜索相似向量"""
    collection_name = get_collection_name(employee_id)
    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.post(
            f"{QDRANT_URL}/collections/{collection_name}/points/search",
            json={
                "vector": vector,
                "limit": limit,
                "with_payload": True
            }
        )
        resp.raise_for_status()
        result = resp.json()
        return result.get("result", [])


async def rerank_documents(query: str, documents: list[str], top_n: int = 5) -> list[dict]:
    """调用 Reranker 对文档重排序"""
    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.post(
            f"{RERANKER_URL}/rerank",
            json={"query": query, "documents": documents, "top_n": top_n}
        )
        resp.raise_for_status()
        return resp.json()


async def add_knowledge_document(employee_id: str, text: str, metadata: dict = None) -> bool:
    """向员工知识库中添加文档"""
    collection_name = get_collection_name(employee_id)
    # 确保 collection 存在
    await ensure_collection_exists(employee_id)
    # 获取向量
    vector = await embed_text(text)
    # 构造 payload
    payload = {"text": text, "created_at": datetime.utcnow().isoformat()}
    if metadata:
        payload.update(metadata)
    # 写入 Qdrant
    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.put(
            f"{QDRANT_URL}/collections/{collection_name}/points",
            json={
                "points": [
                    {
                        "id": str(uuid.uuid4()),
                        "vector": vector,
                        "payload": payload
                    }
                ]
            }
        )
        resp.raise_for_status()
        return True


# ── Graph 节点函数 ───────────────────────────────────

async def receive_task(state: EmployeeState) -> dict:
    """接收任务，初始化系统提示"""
    employee_id = state["employee_id"]
    system_prompt = (
        f"你是企业 AI 员工（ID: {employee_id}），"
        f"当前任务是：{state['task_content']}。"
        f"请认真规划并执行任务。"
    )
    messages = state.get("messages", [])
    messages = [SystemMessage(content=system_prompt)] + messages
    if not any(isinstance(m, HumanMessage) for m in messages):
        messages.append(HumanMessage(content=state["task_content"]))
    return {"messages": messages, "error": ""}


async def planner(state: EmployeeState) -> dict:
    """Planner：任务拆解与规划，同时判断是否为简单对话"""
    task = state["task_content"].strip()

    # 快速判断：问候/闲聊类简单对话，跳过规划直接执行
    simple_patterns = ["你好", "hi", "hello", "在吗", "在么", "在不在", "你是谁", "介绍一下", "是谁", "早安", "晚安", "谢谢", "再见"]
    is_simple = any(p in task.lower() for p in simple_patterns) and len(task) < 30

    if is_simple:
        return {"messages": state["messages"], "plan": "简单对话，直接回复", "is_simple_chat": True}

    llm = get_llm(MODEL_CONFIG["planner"])
    planning_prompt = (
        "请分析当前任务，制定执行计划。输出格式：\n"
        "1. 任务理解：...\n"
        "2. 执行步骤：...\n"
        "3. 需要调用的工具：...\n"
        "4. 注意事项：...\n"
    )
    messages = state["messages"] + [HumanMessage(content=planning_prompt)]
    response = await llm.ainvoke(messages)
    plan_text = extract_content(response)
    return {"messages": [response], "plan": plan_text, "is_simple_chat": False}


async def knowledge_search(state: EmployeeState) -> dict:
    """Knowledge Search：RAG 三阶段检索（Embedding → Qdrant → Reranker）"""
    employee_id = state["employee_id"]
    query = state["task_content"]
    documents = []

    try:
        # 阶段 1：确保 collection 存在
        await ensure_collection_exists(employee_id)

        # 阶段 2：Embedding — 将查询转为向量
        query_vector = await embed_text(query)

        # 阶段 3：Qdrant 向量搜索
        search_results = await search_qdrant(employee_id, query_vector, limit=10)

        if not search_results:
            # 知识库为空，跳过 reranker
            return {"messages": state["messages"], "knowledge_documents": []}

        # 提取文档文本
        raw_documents = []
        for point in search_results:
            payload = point.get("payload", {})
            text = payload.get("text", "")
            if text:
                raw_documents.append(text)

        if not raw_documents:
            return {"messages": state["messages"], "knowledge_documents": []}

        # 阶段 4：Reranker 重排序
        rerank_results = await rerank_documents(query, raw_documents, top_n=5)

        # 按重排序结果取 top 文档
        top_documents = []
        for r in rerank_results[:5]:
            idx = r.get("index", 0)
            if 0 <= idx < len(raw_documents):
                top_documents.append(raw_documents[idx])

        documents = top_documents

    except Exception as e:
        print(f"[Knowledge Search] Error: {e}")
        documents = [f"[知识检索失败: {str(e)}]"]

    # 将知识注入 LLM 上下文
    if documents and not documents[0].startswith("[知识检索失败"):
        knowledge_context = "相关知识：\n" + "\n---\n".join(documents)
        messages = state["messages"] + [SystemMessage(content=knowledge_context)]
    else:
        messages = state["messages"]

    return {"messages": messages, "knowledge_documents": documents}


async def tool_decision(state: EmployeeState) -> dict:
    """Tool Decision：使用 LLM 原生 function calling 判断是否需要调用工具"""
    llm = get_llm(MODEL_CONFIG["planner"])
    # 绑定工具到 LLM
    llm_with_tools = llm.bind_tools(ALL_TOOLS)

    tool_prompt = (
        "根据当前任务和已有知识，判断是否需要调用工具来完成任务。\n"
        "你有以下工具可用：\n"
        "- parse_excel_file: 解析 Excel (.xlsx) 文件，提取数据\n"
        "- parse_pptx_file: 解析 PowerPoint (.pptx) 文件，提取文本\n"
        "- generate_pptx: 根据内容生成 PowerPoint 文件（需要提供标题和幻灯片内容）\n\n"
        "注意：只有在任务涉及解析文件或生成 PPT 时才调用对应工具。\n"
        "如果任务不需要工具，则不需要调用任何工具。"
    )
    messages = state["messages"] + [HumanMessage(content=tool_prompt)]
    response = await llm_with_tools.ainvoke(messages)

    # 从 LLM 响应中提取 tool_calls
    tool_calls_raw = response.tool_calls if hasattr(response, "tool_calls") else []

    tool_calls = []
    for tc in tool_calls_raw:
        tool_calls.append({
            "tool_name": tc["name"],
            "tool_args": tc["args"],
            "tool_id": tc["id"],
        })

    return {"messages": [response], "tool_calls": tool_calls}


async def execute(state: EmployeeState) -> dict:
    """Execute：执行任务（如果有工具调用则执行工具，否则由 LLM 直接回答）"""
    llm = get_llm(MODEL_CONFIG["executor"])

    # 构建工具映射
    tool_map = {t.name: t for t in ALL_TOOLS}

    # 如果有工具调用，执行 tools
    if state.get("tool_calls"):
        tool_messages = []
        for tc in state["tool_calls"]:
            tool_name = tc["tool_name"]
            tool_args = tc.get("tool_args", {})
            try:
                if tool_name in tool_map:
                    # 直接调用 LangChain Tool
                    result = await tool_map[tool_name].ainvoke(tool_args)
                    tool_messages.append({"role": "tool", "content": str(result), "tool_call_id": tc.get("tool_id", "")})
                else:
                    tool_messages.append({"role": "tool", "content": f"未知工具: {tool_name}", "tool_call_id": tc.get("tool_id", "")})
            except Exception as e:
                tool_messages.append({"role": "tool", "content": f"工具执行错误: {str(e)}", "tool_call_id": tc.get("tool_id", "")})

        # 将工具结果加入消息链
        from langchain_core.messages import ToolMessage
        tool_msg_objects = []
        for tm in tool_messages:
            tool_msg_objects.append(ToolMessage(content=tm["content"], tool_call_id=tm.get("tool_call_id", "")))
        messages = state["messages"] + tool_msg_objects
    else:
        messages = state["messages"]

    # 让 LLM 生成最终回答
    response = await llm.ainvoke(messages)
    return {"messages": [response], "execution_result": extract_content(response)}


async def reflect(state: EmployeeState) -> dict:
    """Reflect：任务完成后反思，生成经验"""
    llm = get_llm(MODEL_CONFIG["reflector"])
    reflect_prompt = json.dumps({
        "task_type": state["task_content"][:100],
        "plan": state.get("plan", "")[:200],
        "result": state.get("execution_result", "")[:500],
    }, ensure_ascii=False)

    reflection_instruction = (
        "任务已完成。请对本次任务执行进行反思总结，输出 JSON 格式：\n"
        '{"what_worked": ["成功做法1", "成功做法2"], '
        '"mistakes": ["失误1"], '
        '"best_practice": ["最佳实践1"], '
        '"confidence": 0.9, '
        '"summary": "一句话总结"}\n'
        f"任务信息：{reflect_prompt}"
    )
    messages = state["messages"] + [HumanMessage(content=reflection_instruction)]
    response = await llm.ainvoke(messages)

    reflection = {}
    try:
        content = extract_content(response).strip()
        if "```json" in content:
            json_str = content.split("```json")[1].split("```")[0].strip()
        elif "```" in content:
            json_str = content.split("```")[1].split("```")[0].strip()
        else:
            json_str = content
        reflection = json.loads(json_str)
    except (json.JSONDecodeError, KeyError):
        reflection = {"summary": extract_content(response) or "反思完成", "confidence": 0.5}

    return {"messages": [response], "reflection": reflection}


async def update_memory(state: EmployeeState) -> dict:
    """Memory Update：将反思和经验写入 Letta 记忆，同时将关键知识写入 Qdrant"""
    employee_id = state["employee_id"]
    letta_agent_id = state.get("letta_agent_id", "")

    # 1. 写入 Letta 记忆（使用正确的 letta_agent_id）
    if letta_agent_id:
        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                await client.post(
                    f"{LETTA_URL}/v1/agents/{letta_agent_id}/messages",
                    json={
                        "input": (
                            f"[系统自动记录] 本次任务反思：\n"
                            f"总结：{state.get('reflection', {}).get('summary', '')}\n"
                            f"成功做法：{json.dumps(state.get('reflection', {}).get('what_worked', []), ensure_ascii=False)}\n"
                            f"最佳实践：{json.dumps(state.get('reflection', {}).get('best_practice', []), ensure_ascii=False)}"
                        ),
                        "role": "system",
                    },
                )
        except Exception:
            pass  # 记忆更新失败不影响主流程

    # 2. 将反思中的关键知识写入 Qdrant（动态知识积累）
    try:
        reflection = state.get("reflection", {})
        best_practices = reflection.get("best_practice", [])
        what_worked = reflection.get("what_worked", [])
        summary = reflection.get("summary", "")

        knowledge_items = []
        if summary:
            knowledge_items.append(f"任务总结：{summary}")
        for item in what_worked:
            knowledge_items.append(f"成功做法：{item}")
        for item in best_practices:
            knowledge_items.append(f"最佳实践：{item}")

        for text in knowledge_items:
            await add_knowledge_document(
                employee_id=employee_id,
                text=text,
                metadata={"source": "reflection", "task_id": state["task_id"]}
            )
    except Exception:
        pass  # 知识写入失败不影响主流程

    reply = state.get("execution_result", "任务已完成")
    return {
        "reply": reply,
        "sources": state.get("knowledge_documents", []),
    }


# ── 构建 Graph ───────────────────────────────────────

def build_graph() -> StateGraph:
    """构建 AI 员工任务执行图"""
    builder = StateGraph(EmployeeState)

    # 添加节点（注意：节点名不能与 state key 同名）
    builder.add_node("receive_task", receive_task)
    builder.add_node("planner", planner)
    builder.add_node("knowledge_search", knowledge_search)
    builder.add_node("tool_decision", tool_decision)
    builder.add_node("execute", execute)
    builder.add_node("reflect", reflect)
    builder.add_node("update_memory", update_memory)

    # 条件分支：简单对话跳过 tool_decision + reflect
    def is_simple_chat(state: EmployeeState) -> str:
        return "simple" if state.get("is_simple_chat") else "complex"

    def after_execute(state: EmployeeState) -> str:
        return "simple" if state.get("is_simple_chat") else "complex"

    # 添加边
    builder.add_edge(START, "receive_task")
    builder.add_edge("receive_task", "planner")
    builder.add_edge("planner", "knowledge_search")

    # knowledge_search 后分流
    builder.add_conditional_edges(
        "knowledge_search",
        is_simple_chat,
        {"simple": "execute", "complex": "tool_decision"}
    )

    builder.add_edge("tool_decision", "execute")

    # execute 后分流
    builder.add_conditional_edges(
        "execute",
        after_execute,
        {"simple": "update_memory", "complex": "reflect"}
    )

    builder.add_edge("reflect", "update_memory")
    builder.add_edge("update_memory", END)

    return builder


# ── FastAPI 服务 ──────────────────────────────────────

app = FastAPI(title="LangGraph Runtime", version="0.1.0")

# 全局 checkpointer 和 compiled graph
checkpointer = None
compiled_graph = None
http_client = None


@app.on_event("startup")
async def startup():
    global checkpointer, compiled_graph, http_client

    # 初始化 PostgreSQL checkpointer
    try:
        pool = AsyncConnectionPool(conninfo=DATABASE_URL, max_size=20, kwargs={"autocommit": True})
        checkpointer = AsyncPostgresSaver(conn=pool)
        await checkpointer.setup()
        builder = build_graph()
        compiled_graph = builder.compile(checkpointer=checkpointer)
    except Exception as e:
        print(f"Warning: Checkpoint init failed: {e}, running without persistence")
        checkpointer = None
        # 编译 Graph（无持久化）
        builder = build_graph()
        compiled_graph = builder.compile()

    http_client = httpx.AsyncClient(timeout=300.0)


@app.on_event("shutdown")
async def shutdown():
    global http_client, checkpointer
    if http_client:
        await http_client.aclose()
    if checkpointer:
        await checkpointer.conn.close()


@app.get("/health")
async def health():
    return {"status": "healthy", "service": "langgraph"}


class ExecuteRequest(BaseModel):
    employee_id: str
    letta_agent_id: str = ""
    task_id: str
    task_content: str
    priority: str = "medium"


@app.post("/execute")
async def execute_task(request: ExecuteRequest):
    """执行 AI 员工任务"""
    config = {"configurable": {"thread_id": request.task_id}}

    initial_state = EmployeeState(
        employee_id=request.employee_id,
        letta_agent_id=request.letta_agent_id,
        task_id=request.task_id,
        task_content=request.task_content,
        priority=request.priority,
        messages=[],
        plan="",
        knowledge_documents=[],
        tool_calls=[],
        execution_result="",
        reflection={},
        memory_update="",
        reply="",
        sources=[],
        error="",
    )

    try:
        result = await compiled_graph.ainvoke(initial_state, config)
        return {
            "task_id": request.task_id,
            "employee_id": request.employee_id,
            "reply": result.get("reply", ""),
            "sources": result.get("sources", []),
            "reflection": result.get("reflection", {}),
            "plan": result.get("plan", "")[:200],
        }
    except Exception as e:
        return {
            "task_id": request.task_id,
            "employee_id": request.employee_id,
            "reply": "",
            "error": str(e),
        }


@app.get("/state/{task_id}")
async def get_state(task_id: str):
    """查询任务执行状态"""
    if compiled_graph and checkpointer:
        config = {"configurable": {"thread_id": task_id}}
        state = await compiled_graph.aget_state(config)
        return {
            "task_id": task_id,
            "values": {
                "reply": state.values.get("reply", ""),
                "plan": state.values.get("plan", "")[:200],
                "error": state.values.get("error", ""),
            },
            "next": [n.name for n in state.next],
        }
    return {"task_id": task_id, "error": "Graph not initialized"}


# ── 知识管理 API ─────────────────────────────────────

class AddKnowledgeRequest(BaseModel):
    employee_id: str
    text: str
    metadata: dict = {}


class BatchKnowledgeRequest(BaseModel):
    employee_id: str
    documents: list[str]
    metadata: dict = {}


@app.post("/knowledge/add")
async def add_knowledge(request: AddKnowledgeRequest):
    """向员工知识库添加单条知识"""
    try:
        success = await add_knowledge_document(
            employee_id=request.employee_id,
            text=request.text,
            metadata=request.metadata
        )
        if success:
            return {"status": "success", "message": "知识已添加"}
        return {"status": "error", "message": "添加失败"}
    except Exception as e:
        return {"status": "error", "message": str(e)}


@app.post("/knowledge/batch")
async def batch_add_knowledge(request: BatchKnowledgeRequest):
    """批量向员工知识库添加知识"""
    results = []
    for i, text in enumerate(request.documents):
        try:
            await add_knowledge_document(
                employee_id=request.employee_id,
                text=text,
                metadata={**request.metadata, "batch_index": i}
            )
            results.append({"index": i, "status": "success"})
        except Exception as e:
            results.append({"index": i, "status": "error", "message": str(e)})

    success_count = sum(1 for r in results if r["status"] == "success")
    return {
        "status": "completed",
        "total": len(request.documents),
        "success": success_count,
        "failed": len(request.documents) - success_count,
        "details": results
    }


@app.post("/knowledge/search")
async def search_knowledge(request: dict):
    """搜索员工知识库"""
    employee_id = request.get("employee_id", "")
    query = request.get("query", "")
    top_n = request.get("top_n", 5)

    try:
        await ensure_collection_exists(employee_id)
        query_vector = await embed_text(query)
        search_results = await search_qdrant(employee_id, query_vector, limit=10)

        documents = []
        for point in search_results:
            payload = point.get("payload", {})
            text = payload.get("text", "")
            if text:
                documents.append(text)

        if documents:
            rerank_results = await rerank_documents(query, documents, top_n=top_n)
            top_documents = []
            for r in rerank_results[:top_n]:
                idx = r.get("index", 0)
                if 0 <= idx < len(documents):
                    top_documents.append(documents[idx])
            documents = top_documents

        return {
            "status": "success",
            "employee_id": employee_id,
            "query": query,
            "results": documents
        }
    except Exception as e:
        return {"status": "error", "message": str(e)}
