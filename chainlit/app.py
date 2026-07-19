"""
Chainlit Web UI for AI Employee Platform
提供 AI 员工对话交互 + 侧边栏管理功能
"""
import os
import httpx
import chainlit as cl
from chainlit.input_widget import TextInput
from chainlit.types import CommandDict

# API endpoints (internal Docker network)
EMPLOYEE_API_URL = os.getenv("EMPLOYEE_API_URL", "http://employee-api:8000")
LANGGRAPH_URL = os.getenv("LANGGRAPH_URL", "http://langgraph:8100")


def get_api_url():
    return EMPLOYEE_API_URL.rstrip("/")


# ── API 调用辅助函数 ──────────────────────────────────

async def api_get(path: str):
    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.get(f"{get_api_url()}{path}")
        resp.raise_for_status()
        return resp.json()


async def api_post(path: str, json_data: dict):
    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.post(f"{get_api_url()}{path}", json=json_data)
        resp.raise_for_status()
        return resp.json()


async def fetch_employees():
    try:
        return await api_get("/api/employees")
    except Exception as e:
        cl.logger.error(f"Failed to fetch employees: {e}")
        return []


async def create_employee_api(name: str, department: str, role: str):
    return await api_post("/api/employees", {"name": name, "department": department, "role": role})


async def send_chat_message(employee_id: str, message: str):
    async with httpx.AsyncClient(timeout=120.0) as client:
        try:
            resp = await client.post(
                f"{get_api_url()}/api/chat",
                json={"employee_id": employee_id, "message": message}
            )
            resp.raise_for_status()
            return resp.json()
        except Exception as e:
            return {"error": str(e)}


async def submit_task(employee_id: str, task_content: str):
    async with httpx.AsyncClient(timeout=10.0) as client:
        try:
            resp = await client.post(
                f"{get_api_url()}/api/tasks/submit",
                json={"employee_id": employee_id, "task_content": task_content, "priority": "medium"}
            )
            resp.raise_for_status()
            return resp.json()
        except Exception as e:
            return {"error": str(e)}


async def get_task_status(task_id: str):
    async with httpx.AsyncClient(timeout=10.0) as client:
        try:
            resp = await client.get(f"{get_api_url()}/api/tasks/{task_id}")
            resp.raise_for_status()
            return resp.json()
        except Exception as e:
            return {"error": str(e)}


async def add_knowledge(employee_id: str, text: str, metadata: dict = None):
    return await api_post("/api/knowledge/add", {
        "employee_id": employee_id,
        "text": text,
        "metadata": metadata or {}
    })


async def batch_add_knowledge(employee_id: str, documents: list, metadata: dict = None):
    return await api_post("/api/knowledge/batch", {
        "employee_id": employee_id,
        "documents": documents,
        "metadata": metadata or {}
    })


async def search_knowledge(employee_id: str, query: str, top_n: int = 5):
    return await api_post("/api/knowledge/search", {
        "employee_id": employee_id,
        "query": query,
        "top_n": top_n
    })


# ── 命令定义 ──────────────────────────────────────────

COMMANDS: list[CommandDict] = [
    {"id": "create", "description": "创建新的 AI 员工", "icon": "user-plus", "button": False},
    {"id": "employees", "description": "查看和切换 AI 员工", "icon": "users", "button": False},
    {"id": "task", "description": "提交复杂任务给 LangGraph", "icon": "send", "button": False},
    {"id": "status", "description": "查询任务执行状态", "icon": "activity", "button": False},
    {"id": "import", "description": "导入知识库文档", "icon": "file-up", "button": False},
    {"id": "search", "description": "搜索知识库", "icon": "search", "button": False},
]


# ── 聊天启动 ──────────────────────────────────────────

@cl.on_chat_start
async def on_chat_start():
    """初始化聊天会话"""
    cl.user_session.set("employee_id", None)
    cl.user_session.set("employee_name", None)
    cl.user_session.set("awaiting", None)  # 标记当前等待的输入类型

    employees = await fetch_employees()
    cl.user_session.set("employees", employees)

    # 注册命令到 Chainlit 命令菜单
    await cl.context.emitter.set_commands(COMMANDS)

    await show_employee_selector()


async def show_employee_selector():
    """显示员工选择器"""
    employees = cl.user_session.get("employees", [])

    if not employees:
        await cl.Message(
            content="**未获取到 AI 员工列表**。\n\n"
                    "员工列表为空，您可以：\n"
                    "1. 输入 `/create` 创建新员工\n"
                    "2. 检查 Employee API 服务是否正常运行",
            author="System"
        ).send()
        return

    actions = []
    for emp in employees:
        emp_id = emp.get("id", "")
        emp_name = emp.get("name", "未命名")
        emp_role = emp.get("role", "未知角色")
        emp_dept = emp.get("department", "")
        label = f"{emp_name} ({emp_role})"
        if emp_dept:
            label += f" [{emp_dept}]"
        actions.append(
            cl.Action(
                name="select_employee",
                payload={"employee_id": emp_id},
                label=label,
                tooltip=f"选择 {emp_name}"
            )
        )

    await cl.Message(
        content=f"已找到 **{len(employees)}** 个 AI 员工。请选择：",
        author="System",
        actions=actions
    ).send()


@cl.action_callback("select_employee")
async def on_select_employee(action: cl.Action):
    """处理员工选择"""
    employee_id = action.payload.get("employee_id", "")
    employees = cl.user_session.get("employees", [])
    selected = next((e for e in employees if e.get("id") == employee_id), None)

    if selected:
        emp_name = selected.get("name", "未命名")
        emp_role = selected.get("role", "")
        emp_dept = selected.get("department", "")
        cl.user_session.set("employee_id", employee_id)
        cl.user_session.set("employee_name", emp_name)

        await cl.Message(
            content=f"已选择 **{emp_name}** ({emp_role})\n"
                    f"部门: {emp_dept}\n\n"
                    f"现在可以开始对话了！\n\n"
                    f"可用命令：`/create` `/employees` `/task` `/status` `/import` `/search`",
            author="System"
        ).send()
    else:
        await cl.Message(content="选择的员工无效。", author="System").send()


# ── 命令处理 ──────────────────────────────────────────

async def cmd_create():
    """创建新员工命令"""
    await cl.Message(
        content="请输入新员工信息（格式：姓名|部门|角色）：\n"
                "例如：`张工|技术部|后端工程师`",
        author="System"
    ).send()
    cl.user_session.set("awaiting", "create")


async def process_create(content: str):
    """处理创建员工输入"""
    parts = content.split("|")
    if len(parts) < 3:
        await cl.Message(
            content="格式错误。正确格式：`姓名|部门|角色`",
            author="System"
        ).send()
        return

    name, dept, role = parts[0].strip(), parts[1].strip(), parts[2].strip()

    try:
        emp = await create_employee_api(name, dept, role)
        emp_id = emp.get("id", "")
        emp_name = emp.get("name", name)

        employees = await fetch_employees()
        cl.user_session.set("employees", employees)
        cl.user_session.set("employee_id", emp_id)
        cl.user_session.set("employee_name", emp_name)

        await cl.Message(
            content=f"成功创建 AI 员工 **{emp_name}**！\n"
                    f"- ID: `{emp_id}`\n"
                    f"- 部门: {dept}\n"
                    f"- 角色: {role}\n\n"
                    f"已自动选中该员工，可以开始对话。",
            author="System"
        ).send()
    except Exception as e:
        await cl.Message(content=f"创建失败：{str(e)}", author="System").send()


async def cmd_employees():
    """查看员工列表"""
    employees = await fetch_employees()
    cl.user_session.set("employees", employees)

    if not employees:
        await cl.Message(content="暂无 AI 员工。输入 `/create` 创建。", author="System").send()
        return

    lines = [f"**共 {len(employees)} 个 AI 员工：**"]
    for emp in employees:
        eid = emp.get("id", "")[:8]
        name = emp.get("name", "未命名")
        role = emp.get("role", "")
        dept = emp.get("department", "")
        lines.append(f"- `{eid}...` **{name}** ({role}) [{dept}]")

    await cl.Message(content="\n".join(lines), author="System").send()
    await show_employee_selector()


async def cmd_task():
    """提交任务命令"""
    employee_id = cl.user_session.get("employee_id")
    if not employee_id:
        await cl.Message(content="请先选择 AI 员工（输入 `/employees`）。", author="System").send()
        return

    await cl.Message(content="请输入任务内容：", author="System").send()
    cl.user_session.set("awaiting", "task")


async def process_task(content: str):
    """处理任务提交"""
    employee_id = cl.user_session.get("employee_id")
    msg = cl.Message(content=f"正在提交任务...", author="System")
    await msg.send()

    result = await submit_task(employee_id, content)
    if "error" in result:
        msg.content = f"任务提交失败：{result['error']}"
    else:
        task_id = result.get("task_id", "unknown")
        msg.content = (
            f"任务已提交！\n"
            f"- 任务 ID: `{task_id}`\n"
            f"- 输入 `/status` 查询执行结果"
        )
    await msg.update()


async def cmd_status():
    """查询任务状态命令"""
    await cl.Message(content="请输入任务 ID：", author="System").send()
    cl.user_session.set("awaiting", "status")


async def process_status(content: str):
    """处理状态查询"""
    task_id = content.strip()
    msg = cl.Message(content="正在查询任务状态...", author="System")
    await msg.send()

    result = await get_task_status(task_id)
    if "error" in result:
        msg.content = f"查询失败：{result['error']}"
    else:
        status = result.get("status", "unknown")
        reply = result.get("reply", result.get("result", "暂无结果"))
        msg.content = f"任务状态：**{status}**\n\n{reply}"
    await msg.update()


async def cmd_import():
    """导入知识库命令"""
    employee_id = cl.user_session.get("employee_id")
    if not employee_id:
        await cl.Message(content="请先选择 AI 员工（输入 `/employees`）。", author="System").send()
        return

    try:
        # 先让用户选择方式：上传文件 or 粘贴文本
        res = await cl.AskActionMessage(
            content="**知识库导入**\n\n选择导入方式：",
            actions=[
                cl.Action(name="import_file", payload={"type": "file"}, label="📁 上传文件"),
                cl.Action(name="import_paste", payload={"type": "paste"}, label="📝 粘贴文本"),
            ],
            timeout=120,
        ).send()

        if not res:
            await cl.Message(content="导入已取消。", author="System").send()
            return

        # AskActionMessage 返回的是 dict，兼容处理
        if isinstance(res, dict):
            chosen = res.get("name", res.get("type", ""))
        else:
            chosen = getattr(res, "name", "")

        if chosen == "import_file" or chosen == "file":
            # 用户选择上传文件
            await cl.Message(
                content="请选择要上传的文件：",
                author="System"
            ).send()
            files = await cl.AskFileMessage(
                content="支持 .txt / .md / .csv / .xlsx / .pptx",
                accept=["text/*", "application/octet-stream", ".txt", ".md", ".csv", ".markdown",
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
                        ".xlsx", ".pptx", ".xls", ".ppt"],
                max_size_mb=20,
                max_files=5,
                timeout=120,
            ).send()
            if files:
                await process_uploaded_files(files)
            else:
                await cl.Message(content="未选择文件，导入已取消。", author="System").send()

        elif chosen == "import_paste" or chosen == "paste":
            # 用户选择粘贴文本
            await cl.Message(
                content="请直接在对话框中粘贴文档内容，然后发送：",
                author="System"
            ).send()
            cl.user_session.set("awaiting", "import")

    except Exception as e:
        await cl.Message(content=f"导入流程出错：{str(e)}。请重试。", author="System").send()
        cl.user_session.set("awaiting", "")


async def process_import_choice(content: str):
    """处理导入方式选择"""
    choice = content.strip()
    if choice in ["2", "文件", "上传", "upload"]:
        files = await cl.AskFileMessage(
            content="请上传知识库文档（支持 .txt, .md, .csv）：",
            accept={"text/plain": [".txt", ".md", ".csv"]},
            max_size_mb=10
        ).send()
        if files:
            await process_uploaded_files(files)
    else:
        await cl.Message(
            content="请输入要导入的文档内容（直接粘贴文本）：",
            author="System"
        ).send()
        cl.user_session.set("awaiting", "import")


async def process_import(content: str):
    """处理知识导入"""
    employee_id = cl.user_session.get("employee_id")
    try:
        result = await add_knowledge(
            employee_id=employee_id,
            text=content,
            metadata={"source": "chat_input"}
        )
        if result.get("status") == "success":
            await cl.Message(
                content="知识已成功导入知识库！",
                author="System"
            ).send()
        else:
            await cl.Message(
                content=f"导入失败：{result.get('message', '未知错误')}",
                author="System"
            ).send()
    except Exception as e:
        await cl.Message(content=f"导入失败：{str(e)}", author="System").send()


async def process_uploaded_files(files):
    """处理上传的文件（用于知识库导入），支持 txt/md/csv/xlsx/pptx"""
    employee_id = cl.user_session.get("employee_id")
    if not employee_id:
        await cl.Message(content="请先选择 AI 员工再上传文件。", author="System").send()
        return

    for file in files:
        try:
            filename = file.name.lower()
            content = ""

            # PPT/Excel 文件：先读取二进制内容，通过 LangGraph API 解析
            if filename.endswith((".xlsx", ".xls")):
                import base64
                file_path = getattr(file, "path", None)
                if file_path:
                    with open(file_path, "rb") as f:
                        file_b64 = base64.b64encode(f.read()).decode()
                    # 调用 LangGraph 的工具来解析
                    from chainlit.server import http_client
                    # 直接在本地解析（Chainlit 容器内也需要安装 openpyxl）
                    try:
                        from openpyxl import load_workbook
                        import io as _io
                        wb = load_workbook(_io.BytesIO(base64.b64decode(file_b64)), read_only=True, data_only=True)
                        sheets = []
                        for ws in wb.worksheets:
                            rows = []
                            for row in ws.iter_rows(values_only=True):
                                cells = [str(c) if c is not None else "" for c in row]
                                rows.append(" | ".join(cells))
                            if rows:
                                sheets.append(f"[Sheet: {ws.title}]\n" + "\n".join(rows))
                        wb.close()
                        content = "\n\n".join(sheets) if sheets else ""
                    except ImportError:
                        # openpyxl 未安装，发送原始字节给 Employee API 处理
                        with open(file_path, "rb") as f:
                            raw = f.read()
                        # 将二进制内容 base64 后作为文档
                        content = f"[Excel文件: {file.name}]\n[二进制内容已编码，请在需要时解析]"

            elif filename.endswith((".pptx", ".ppt")):
                import base64
                file_path = getattr(file, "path", None)
                if file_path:
                    with open(file_path, "rb") as f:
                        file_b64 = base64.b64encode(f.read()).decode()
                    try:
                        from pptx import Presentation
                        import io as _io
                        prs = Presentation(_io.BytesIO(base64.b64decode(file_b64)))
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
                        content = "\n\n".join(slides) if slides else ""
                    except ImportError:
                        content = f"[PPT文件: {file.name}]\n[二进制内容已编码，请在需要时解析]"

            else:
                # 文本文件（txt/md/csv）
                if hasattr(file, "content") and file.content:
                    content = file.content.decode("utf-8", errors="ignore")
                elif hasattr(file, "path") and file.path:
                    with open(file.path, "r", encoding="utf-8", errors="ignore") as f:
                        content = f.read()

            if not content.strip():
                await cl.Message(
                    content=f"文件 `{file.name}` 内容为空，跳过。",
                    author="System"
                ).send()
                continue

            # 分块导入知识库
            chunks = [content[i:i+1000] for i in range(0, len(content), 1000)]

            result = await batch_add_knowledge(
                employee_id=employee_id,
                documents=chunks,
                metadata={"source": "file_upload", "filename": file.name}
            )

            success = result.get("success", 0)
            total = result.get("total", 0)

            await cl.Message(
                content=f"文件 `{file.name}` 导入完成！\n"
                        f"- 总文档数: {total}\n"
                        f"- 成功导入: {success}",
                author="System"
            ).send()
        except Exception as e:
            await cl.Message(
                content=f"文件 `{file.name}` 导入失败：{str(e)}",
                author="System"
            ).send()


async def cmd_search():
    """搜索知识库命令"""
    employee_id = cl.user_session.get("employee_id")
    if not employee_id:
        await cl.Message(content="请先选择 AI 员工（输入 `/employees`）。", author="System").send()
        return

    await cl.Message(content="请输入搜索关键词：", author="System").send()
    cl.user_session.set("awaiting", "search")


async def process_search(content: str):
    """处理知识搜索"""
    employee_id = cl.user_session.get("employee_id")
    query = content.strip()

    msg = cl.Message(content=f"正在搜索知识库：*{query}*...", author="System")
    await msg.send()

    result = await search_knowledge(employee_id, query, top_n=5)
    if result.get("status") == "success":
        docs = result.get("results", [])
        if docs:
            lines = [f"找到 **{len(docs)}** 条相关知识："]
            for i, doc in enumerate(docs, 1):
                lines.append(f"{i}. {doc[:200]}...")
            msg.content = "\n\n".join(lines)
        else:
            msg.content = "知识库中未找到相关内容。"
    else:
        msg.content = f"搜索失败：{result.get('message', '未知错误')}"
    await msg.update()


# ── 消息处理 ──────────────────────────────────────────

@cl.on_message
async def on_message(message: cl.Message):
    """处理用户消息"""
    content = message.content.strip()
    command = getattr(message, "command", None)  # 命令菜单触发的命令 ID
    employee_id = cl.user_session.get("employee_id")
    employee_name = cl.user_session.get("employee_name", "AI 员工")
    awaiting = cl.user_session.get("awaiting")

    # 处理等待状态输入（命令菜单触发的消息也走这里，因为 command 会携带命令 ID）
    if awaiting and not command:
        cl.user_session.set("awaiting", None)
        if awaiting == "create":
            await process_create(content)
            return
        elif awaiting == "task":
            await process_task(content)
            return
        elif awaiting == "status":
            await process_status(content)
            return
        elif awaiting == "import_choice":
            await process_import_choice(content)
            return
        elif awaiting == "import":
            await process_import(content)
            return
        elif awaiting == "search":
            await process_search(content)
            return

    # 处理命令（支持命令菜单和文本输入两种方式）
    if command or content.startswith("/"):
        cmd = command if command else content[1:].split()[0].lower()
        if cmd == "create":
            await cmd_create()
        elif cmd == "employees":
            await cmd_employees()
        elif cmd == "task":
            await cmd_task()
        elif cmd == "status":
            await cmd_status()
        elif cmd == "import":
            await cmd_import()
        elif cmd == "search":
            await cmd_search()
        else:
            await cl.Message(
                content=f"未知命令 `/{cmd}`。\n\n"
                        f"可用命令：`/create` `/employees` `/task` `/status` `/import` `/search`",
                author="System"
            ).send()
        return

    # 检查员工是否已选择
    if not employee_id:
        await cl.Message(
            content="请先选择 AI 员工。输入 `/employees` 查看列表并选择。",
            author="System"
        ).send()
        return

    # 正常对话
    msg = cl.Message(content="", author=employee_name)
    await msg.send()

    result = await send_chat_message(employee_id, content)

    if "error" in result:
        msg.content = f"对话出错：{result['error']}"
    else:
        reply = result.get("reply", result.get("message", "无回复"))

        # 检查回复中是否包含生成的文件（PPTX_BASE64:filename:b64data）
        import re, base64, os
        file_pattern = re.compile(r'PPTX_BASE64:([^:]+):([A-Za-z0-9+/=]+)')
        match = file_pattern.search(reply or "")
        if match:
            filename = match.group(1)
            b64_data = match.group(2)
            try:
                file_bytes = base64.b64decode(b64_data)
                # 保存到临时文件供下载
                tmp_dir = "/tmp/chainlit_files"
                os.makedirs(tmp_dir, exist_ok=True)
                file_path = os.path.join(tmp_dir, filename)
                with open(file_path, "wb") as f:
                    f.write(file_bytes)

                # 从回复中移除 base64 数据（太长），替换为提示
                clean_reply = reply[:match.start()].strip()
                clean_reply += f"\n\n📎 已生成文件：**{filename}**"
                msg.content = clean_reply

                # 发送文件供用户下载
                await cl.Message(
                    content=f"点击下载：{filename}",
                    elements=[cl.File(name=filename, path=file_path)],
                    author="System"
                ).send()
            except Exception as e:
                msg.content = f"文件生成成功但下载失败：{str(e)}\n\n{reply[:200]}"
        else:
            msg.content = reply

    await msg.update()
