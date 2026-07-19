"""
AI Employee Knowledge MCP Server
通过 MCP 协议对外暴露知识库能力（搜索、添加、批量导入、文件导入、文件夹导入、员工列表）
"""

import json
import io
import base64
import httpx
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings

# ── 配置 ─────────────────────────────────────────────
import os

EMPLOYEE_API_URL = os.getenv("EMPLOYEE_API_URL", "http://employee-api:8000")
# 文件上传临时目录
UPLOAD_DIR = os.getenv("UPLOAD_DIR", "/tmp/knowledge-mcp-uploads")
os.makedirs(UPLOAD_DIR, exist_ok=True)

# ── 创建 FastMCP Server ──────────────────────────────
# transport_security 关闭 DNS rebinding 保护，允许所有来源（解决 TRAE 本地加载问题）
mcp = FastMCP(
    "ai-employee-knowledge",
    transport_security=TransportSecuritySettings(
        enable_dns_rebinding_protection=False,
        allowed_origins=["*"],
    ),
)


# ── 工具定义 ──────────────────────────────────────────

@mcp.tool(description="语义搜索 AI 员工的知识库。输入员工 ID 和查询文本，返回最相关的知识片段。")
async def knowledge_search(
    employee_id: str,
    query: str,
    top_n: int = 5,
) -> str:
    async with httpx.AsyncClient(timeout=60.0) as client:
        resp = await client.post(
            f"{EMPLOYEE_API_URL}/api/knowledge/search",
            json={"employee_id": employee_id, "query": query, "top_n": top_n},
        )
        resp.raise_for_status()
        data = resp.json()
        results = data.get("results", [])
        if not results:
            return "未找到相关知识。"
        lines = [f"找到 {len(results)} 条相关知识：\n"]
        for i, r in enumerate(results, 1):
            # results 可能是字符串列表，也可能是字典列表（兼容两种格式）
            if isinstance(r, str):
                text = r
                lines.append(f"[{i}]")
                lines.append(f"    内容: {text[:500]}")
            elif isinstance(r, dict):
                score = r.get("score", 0)
                text = r.get("text", r.get("content", ""))
                source = r.get("source", r.get("metadata", {}).get("source", ""))
                lines.append(f"[{i}] 相关度: {score:.2f}")
                if source:
                    lines.append(f"    来源: {source}")
                lines.append(f"    内容: {text[:500]}")
            lines.append("")
        return "\n".join(lines)


# ── 文件解析函数 ──────────────────────────────────────

def parse_file_to_text(filename: str, file_content_b64: str) -> str:
    """将 base64 编码的文件内容解析为纯文本"""
    try:
        file_bytes = base64.b64decode(file_content_b64)
    except Exception:
        return f"[文件解码失败: {filename}]"

    lower_name = filename.lower()

    if lower_name.endswith((".xlsx", ".xls")):
        try:
            from openpyxl import load_workbook
            wb = load_workbook(io.BytesIO(file_bytes), read_only=True, data_only=True)
            sheets = []
            for ws in wb.worksheets:
                rows = []
                for row in ws.iter_rows(values_only=True):
                    cells = [str(c) if c is not None else "" for c in row]
                    rows.append(" | ".join(cells))
                if rows:
                    sheets.append(f"[Sheet: {ws.title}]\n" + "\n".join(rows))
            wb.close()
            return "\n\n".join(sheets) if sheets else f"[空 Excel: {filename}]"
        except ImportError:
            return f"[缺少 openpyxl，无法解析 Excel: {filename}]"

    elif lower_name.endswith((".pptx", ".ppt")):
        try:
            from pptx import Presentation
            prs = Presentation(io.BytesIO(file_bytes))
            slides = []
            for i, slide in enumerate(prs.slides, 1):
                texts = []
                for shape in slide.shapes:
                    if shape.has_text_frame:
                        t = shape.text_frame.text.strip()
                        if t:
                            texts.append(t)
                if texts:
                    slides.append(f"[幻灯片 {i}]\n" + "\n".join(texts))
            return "\n\n".join(slides) if slides else f"[空 PPT: {filename}]"
        except ImportError:
            return f"[缺少 python-pptx，无法解析 PPT: {filename}]"

    elif lower_name.endswith(".csv"):
        try:
            return file_bytes.decode("utf-8", errors="ignore")
        except Exception:
            return file_bytes.decode("gbk", errors="ignore")

    elif lower_name.endswith((".txt", ".md", ".markdown")):
        return file_bytes.decode("utf-8", errors="ignore")

    else:
        # 其他文件尝试按文本读取
        try:
            return file_bytes.decode("utf-8", errors="ignore")
        except Exception:
            return f"[不支持的文件格式: {filename}]"


@mcp.tool(description=(
    "批量导入文件到 AI 员工知识库。支持 .txt / .md / .csv / .xlsx / .pptx 格式。"
    "传入文件列表（每个文件包含 filename 和 base64 编码的 content），"
    "自动解析文件内容后分块导入知识库。"
))
async def import_files(
    employee_id: str,
    files: list[dict],
    metadata: dict = {},
) -> str:
    """批量导入文件到知识库。

    Args:
        employee_id: AI 员工 ID
        files: 文件列表，每个元素 {"filename": "xxx.xlsx", "content_b64": "base64编码的文件内容"}
        metadata: 可选元数据
    """
    all_texts = []
    results_summary = []

    for file_info in files:
        filename = file_info.get("filename", "unknown")
        content_b64 = file_info.get("content_b64", "")

        text = parse_file_to_text(filename, content_b64)
        if text.startswith("["):
            results_summary.append(f"  {filename}: 跳过（{text}）")
            continue

        # 按 1000 字符分块
        chunks = [text[i:i+1000] for i in range(0, len(text), 1000)]
        all_texts.extend(chunks)
        results_summary.append(f"  {filename}: {len(chunks)} 块")

    if not all_texts:
        return f"没有可导入的内容：\n" + "\n".join(results_summary)

    # 批量调用知识库导入
    async with httpx.AsyncClient(timeout=120.0) as client:
        resp = await client.post(
            f"{EMPLOYEE_API_URL}/api/knowledge/batch",
            json={
                "employee_id": employee_id,
                "documents": all_texts,
                "metadata": metadata,
            },
        )
        resp.raise_for_status()
        data = resp.json()

    return (
        f"文件导入完成：\n"
        f"  文件处理：\n" + "\n".join(results_summary) + "\n"
        f"  总文档块: {data.get('total', 0)}\n"
        f"  成功: {data.get('success', 0)}\n"
        f"  失败: {data.get('failed', 0)}"
    )


@mcp.tool(description=(
    "导入整个文件夹到 AI 员工知识库。传入文件夹路径，"
    "自动扫描文件夹内所有 .txt / .md / .csv / .xlsx / .pptx 文件并导入。"
    "注意：仅支持 MCP Server 所在机器上的本地路径。"
))
async def import_folder(
    employee_id: str,
    folder_path: str,
    metadata: dict = {},
) -> str:
    """导入文件夹内所有文件到知识库。

    Args:
        employee_id: AI 员工 ID
        folder_path: 文件夹的绝对路径
        metadata: 可选元数据
    """
    import pathlib

    folder = pathlib.Path(folder_path)
    if not folder.is_dir():
        return f"文件夹不存在: {folder_path}"

    supported_ext = {".txt", ".md", ".csv", ".xlsx", ".xls", ".pptx", ".ppt", ".markdown"}
    all_texts = []
    results_summary = []

    for filepath in sorted(folder.rglob("*")):
        if not filepath.is_file():
            continue
        if filepath.suffix.lower() not in supported_ext:
            continue

        try:
            file_bytes = filepath.read_bytes()
            content_b64 = base64.b64encode(file_bytes).decode()
            text = parse_file_to_text(filepath.name, content_b64)

            if text.startswith("["):
                results_summary.append(f"  {filepath.name}: 跳过（{text}）")
                continue

            chunks = [text[i:i+1000] for i in range(0, len(text), 1000)]
            all_texts.extend(chunks)
            results_summary.append(f"  {filepath.name}: {len(chunks)} 块")
        except Exception as e:
            results_summary.append(f"  {filepath.name}: 读取失败（{str(e)}）")

    if not all_texts:
        return f"文件夹内没有可导入的文件：\n" + "\n".join(results_summary) if results_summary else "文件夹为空"

    async with httpx.AsyncClient(timeout=180.0) as client:
        resp = await client.post(
            f"{EMPLOYEE_API_URL}/api/knowledge/batch",
            json={
                "employee_id": employee_id,
                "documents": all_texts,
                "metadata": metadata,
            },
        )
        resp.raise_for_status()
        data = resp.json()

    return (
        f"文件夹导入完成 ({folder_path})：\n"
        f"  文件处理：\n" + "\n".join(results_summary) + "\n"
        f"  总文档块: {data.get('total', 0)}\n"
        f"  成功: {data.get('success', 0)}\n"
        f"  失败: {data.get('failed', 0)}"
    )


@mcp.tool(description="向 AI 员工知识库添加一条知识文档。文档会被自动 Embedding 并存入向量数据库。")
async def knowledge_add(
    employee_id: str,
    text: str,
    metadata: dict = {},
) -> str:
    async with httpx.AsyncClient(timeout=60.0) as client:
        resp = await client.post(
            f"{EMPLOYEE_API_URL}/api/knowledge/add",
            json={"employee_id": employee_id, "text": text, "metadata": metadata},
        )
        resp.raise_for_status()
        return f"知识添加成功：{resp.json()}"


@mcp.tool(description="批量向 AI 员工知识库添加多条知识文档。")
async def knowledge_batch(
    employee_id: str,
    documents: list[str],
    metadata: dict = {},
) -> str:
    async with httpx.AsyncClient(timeout=120.0) as client:
        resp = await client.post(
            f"{EMPLOYEE_API_URL}/api/knowledge/batch",
            json={"employee_id": employee_id, "documents": documents, "metadata": metadata},
        )
        resp.raise_for_status()
        data = resp.json()
        return (
            f"批量导入完成：\n"
            f"  总计: {data.get('total', 0)}\n"
            f"  成功: {data.get('success', 0)}\n"
            f"  失败: {data.get('failed', 0)}"
        )


@mcp.tool(description="列出所有可用的 AI 员工及其 ID")
async def list_employees() -> str:
    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.get(f"{EMPLOYEE_API_URL}/api/employees")
        resp.raise_for_status()
        employees = resp.json()
        if not employees:
            return "暂无 AI 员工。"
        lines = ["可用 AI 员工：\n"]
        for emp in employees:
            eid = emp.get("id", "")
            name = emp.get("name", "")
            role = emp.get("role", "")
            lines.append(f"- {name} (ID: {eid})")
            if role:
                lines.append(f"  角色: {role}")
        return "\n".join(lines)


# ── 启动（Streamable HTTP 模式） ─────────────────────
if __name__ == "__main__":
    # 获取 FastMCP 内部的 Starlette app，用 uvicorn 手动启动以控制 host
    app = mcp.streamable_http_app()
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
