FROM python:3.11-slim

WORKDIR /app

ENV HTTP_PROXY=http://10.230.14.1:8080
ENV HTTPS_PROXY=http://10.230.14.1:8080
ENV NO_PROXY=localhost,127.0.0.1,postgres,redis,letta,litellm,10.230.22.2

COPY requirements.txt .
RUN pip config set global.timeout 300 && \
    pip config set global.retries 5 && \
    pip install --no-cache-dir -r requirements.txt

COPY graph.py .

EXPOSE 8100

CMD ["uvicorn", "graph:app", "--host", "0.0.0.0", "--port", "8100"]