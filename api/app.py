"""
AI Employee Platform - FastAPI 主服务
员工管理、任务调度、对外 API
"""

import os
import uuid
from datetime import datetime
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
from typing import Optional
import httpx
import redis.asyncio as aioredis
import json

# ── 配置 ──────────────────────────────────────────────

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://ai_employee:ChangeMe123!@postgres:5432/ai_employee_os")
REDIS_URL = os.getenv("REDIS_URL", "redis://redis:6379/0")
LITELLM_URL = os.getenv("LITELLM_URL", "http://litellm:4000")
LETTA_URL = os.getenv("LETTA_URL", "http://letta:8283")
LANGGRAPH_URL = os.getenv("LANGGRAPH_URL", "http://langgraph:8100")

# 向量服务器（RAG）各组件地址
EMBEDDING_URL = os.getenv("EMBEDDING_URL", "http://10.230.22.2:8081")
RERANKER_URL = os.getenv("RERANKER_URL", "http://10.230.22.2:8082")
QDRANT_URL = os.getenv("QDRANT_URL", "http://10.230.22.2:6333")

# ── 全局连接池 ───────────────────────────────────────

redis_client: Optional[aioredis.Redis] = None
http_client: Optional[httpx.AsyncClient] = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global redis_client, http_client
    redis_client = aioredis.from_url(REDIS_URL, decode_responses=True)
    http_client = httpx.AsyncClient(timeout=300.0)
    yield
    await redis_client.close()
    await http_client.aclose()


app = FastAPI(
    title="AI Employee Platform",
    version="0.1.0",
    lifespan=lifespan,
)


# ── 数据模型 ────────────────────────────────────────

class EmployeeCreate(BaseModel):
    name: str
    department: str
    role: str


class Employee(BaseModel):
    id: str
    name: str
    department: str
    role: str
    status: str = "active"
    created_at: str


class TaskCreate(BaseModel):
    employee_id: str
    content: str
    priority: str = "medium"


class TaskSubmit(BaseModel):
    """提交任务给 LangGraph 执行"""
    employee_id: str
    task_content: str
    priority: str = "medium"


class ChatRequest(BaseModel):
    employee_id: str
    message: str


class ChatResponse(BaseModel):
    employee_id: str
    reply: str
    sources: list = []


class KnowledgeAddRequest(BaseModel):
    employee_id: str
    text: str
    metadata: dict = {}


class KnowledgeBatchRequest(BaseModel):
    employee_id: str
    documents: list[str]
    metadata: dict = {}


class KnowledgeSearchRequest(BaseModel):
    employee_id: str
    query: str
    top_n: int = 5


# ── 健康检查 ────────────────────────────────────────

@app.get("/health")
async def health():
    return {
        "status": "healthy",
        "service": "employee-api",
        "version": "0.1.0",
        "timestamp": datetime.now().isoformat(),
    }


# ── 员工管理 API ─────────────────────────────────────

@app.post("/api/employees", response_model=Employee)
async def create_employee(data: EmployeeCreate):
    """创建 AI 员工，同时在 Letta 中创建对应 Agent"""
    employee_id = str(uuid.uuid4())

    # 1. 在 Letta 中创建 Agent（对应 AI 员工的记忆空间）
    try:
        resp = await http_client.post(
            f"{LETTA_URL}/v1/agents/",
            json={
                "name": data.name,
                "model": "letta/letta-free",
                "embedding": "letta/letta-free",
                "persona": f"你是一名{data.department}部门的{data.role}，名叫{data.name}。"
                           f"你的职责是高效完成分配给你的任务，并不断从经验中学习和成长。",
            },
            timeout=60.0,
        )
        if resp.status_code == 200:
            letta_agent = resp.json()
            letta_agent_id = letta_agent.get("id", "")
        else:
            letta_agent_id = ""
    except Exception as e:
        letta_agent_id = ""

    # 2. 记录到数据库（通过 Redis 缓存，后续同步到 PostgreSQL）
    employee = Employee(
        id=employee_id,
        name=data.name,
        department=data.department,
        role=data.role,
        status="active",
        created_at=datetime.now().isoformat(),
    )
    # 缓存到 Redis
    await redis_client.hset(
        f"employee:{employee_id}",
        mapping={
            "id": employee_id,
            "name": data.name,
            "department": data.department,
            "role": data.role,
            "status": "active",
            "letta_agent_id": letta_agent_id,
            "created_at": datetime.now().isoformat(),
        },
    )
    # 记录到 PostgreSQL（通过 LangGraph 的依赖间接写入）
    try:
        async with http_client.stream("POST", f"{LANGGRAPH_URL}/internal/employee/create", json=employee.model_dump()) as resp:
            pass
    except Exception:
        pass

    return employee


@app.get("/api/employees")
async def list_employees():
    """列出所有 AI 员工"""
    keys = await redis_client.keys("employee:*")
    employees = []
    for key in keys:
        data = await redis_client.hgetall(key)
        if data:
            employees.append(data)
    return employees


@app.get("/api/employees/{employee_id}")
async def get_employee(employee_id: str):
    """获取单个 AI 员工详情"""
    data = await redis_client.hgetall(f"employee:{employee_id}")
    if not data:
        raise HTTPException(status_code=404, detail="Employee not found")
    return data


# ── 任务提交 API ──────────────────────────────────────

@app.post("/api/tasks/submit")
async def submit_task(data: TaskSubmit):
    """提交任务给 LangGraph 执行"""
    task_id = str(uuid.uuid4())

    # 构造任务记录
    task_record = {
        "task_id": task_id,
        "employee_id": data.employee_id,
        "content": data.task_content,
        "priority": data.priority,
        "status": "submitted",
        "created_at": datetime.now().isoformat(),
    }
    await redis_client.hset(f"task:{task_id}", mapping=task_record)

    # 获取员工的 letta_agent_id
    emp_data = await redis_client.hgetall(f"employee:{data.employee_id}")
    letta_agent_id = emp_data.get("letta_agent_id", "") if emp_data else ""

    # 转发给 LangGraph 执行
    try:
        resp = await http_client.post(
            f"{LANGGRAPH_URL}/execute",
            json={
                "employee_id": data.employee_id,
                "letta_agent_id": letta_agent_id,
                "task_id": task_id,
                "task_content": data.task_content,
                "priority": data.priority,
            },
            timeout=300.0,
        )
        if resp.status_code == 200:
            result = resp.json()
            await redis_client.hset(f"task:{task_id}", "status", "completed")
            await redis_client.hset(f"task:{task_id}", "result", json.dumps(result, ensure_ascii=False))
            return {"task_id": task_id, "status": "completed", "result": result}
        else:
            await redis_client.hset(f"task:{task_id}", "status", "failed")
            return {"task_id": task_id, "status": "failed", "error": resp.text}
    except Exception as e:
        await redis_client.hset(f"task:{task_id}", "status", "failed")
        return {"task_id": task_id, "status": "failed", "error": str(e)}


@app.get("/api/tasks/{task_id}")
async def get_task(task_id: str):
    """查询任务状态"""
    data = await redis_client.hgetall(f"task:{task_id}")
    if not data:
        raise HTTPException(status_code=404, detail="Task not found")
    return data


# ── 聊天接口（通过 LangGraph 执行） ───────────────────

@app.post("/api/chat", response_model=ChatResponse)
async def chat(data: ChatRequest):
    """AI 员工对话接口"""
    try:
        # 获取员工的 letta_agent_id
        emp_data = await redis_client.hgetall(f"employee:{data.employee_id}")
        letta_agent_id = emp_data.get("letta_agent_id", "") if emp_data else ""

        resp = await http_client.post(
            f"{LANGGRAPH_URL}/execute",
            json={
                "employee_id": data.employee_id,
                "letta_agent_id": letta_agent_id,
                "task_id": str(uuid.uuid4()),
                "task_content": data.message,
                "priority": "medium",
            },
            timeout=300.0,
        )
        if resp.status_code == 200:
            result = resp.json()
            return ChatResponse(
                employee_id=data.employee_id,
                reply=result.get("reply", ""),
                sources=result.get("sources", []),
            )
        else:
            raise HTTPException(status_code=500, detail=f"LangGraph error: {resp.text}")
    except httpx.TimeoutException:
        raise HTTPException(status_code=504, detail="Request timeout")
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# ── 直接调用 LLM（通过 LiteLLM） ─────────────────────

@app.post("/api/llm/chat")
async def llm_chat(data: dict):
    """直接通过 LiteLLM 代理调用 LLM（调试/测试用）"""
    model = data.get("model", "gpt-4o")
    messages = data.get("messages", [])

    try:
        resp = await http_client.post(
            f"{LITELLM_URL}/v1/chat/completions",
            json={
                "model": model,
                "messages": messages,
                "temperature": data.get("temperature", 0.7),
            },
            timeout=120.0,
        )
        if resp.status_code == 200:
            return resp.json()
        else:
            raise HTTPException(status_code=resp.status_code, detail=resp.text)
    except httpx.TimeoutException:
        raise HTTPException(status_code=504, detail="LLM request timeout")


# ── 知识管理接口 ────────────────────────────────────

@app.post("/api/knowledge/add")
async def knowledge_add(data: KnowledgeAddRequest):
    """向员工知识库添加单条知识"""
    try:
        resp = await http_client.post(
            f"{LANGGRAPH_URL}/knowledge/add",
            json={
                "employee_id": data.employee_id,
                "text": data.text,
                "metadata": data.metadata,
            },
            timeout=60.0,
        )
        if resp.status_code == 200:
            return resp.json()
        else:
            raise HTTPException(status_code=resp.status_code, detail=resp.text)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/knowledge/batch")
async def knowledge_batch(data: KnowledgeBatchRequest):
    """批量向员工知识库添加知识"""
    try:
        resp = await http_client.post(
            f"{LANGGRAPH_URL}/knowledge/batch",
            json={
                "employee_id": data.employee_id,
                "documents": data.documents,
                "metadata": data.metadata,
            },
            timeout=120.0,
        )
        if resp.status_code == 200:
            return resp.json()
        else:
            raise HTTPException(status_code=resp.status_code, detail=resp.text)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/knowledge/search")
async def knowledge_search(data: KnowledgeSearchRequest):
    """搜索员工知识库（RAG 检索）"""
    try:
        resp = await http_client.post(
            f"{LANGGRAPH_URL}/knowledge/search",
            json={
                "employee_id": data.employee_id,
                "query": data.query,
                "top_n": data.top_n,
            },
            timeout=60.0,
        )
        if resp.status_code == 200:
            return resp.json()
        else:
            raise HTTPException(status_code=resp.status_code, detail=resp.text)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
