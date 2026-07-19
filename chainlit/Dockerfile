FROM python:3.11-slim
WORKDIR /app

ENV HTTP_PROXY=http://10.230.14.1:8080
ENV HTTPS_PROXY=http://10.230.14.1:8080
ENV NO_PROXY=localhost,127.0.0.1,postgres,redis,letta,litellm,employee-api,langgraph,10.230.22.2

COPY requirements.txt .
RUN pip config set global.timeout 300 && \
    pip config set global.retries 5 && \
    pip install --no-cache-dir -r requirements.txt

COPY app.py .
COPY chainlit.md .
COPY .chainlit/config.toml .chainlit/config.toml

# Chainlit default port is 8000
EXPOSE 8000

# -h = headless, --host 0.0.0.0 for Docker
CMD ["chainlit", "run", "app.py", "-h", "--host", "0.0.0.0", "--port", "8000"]
