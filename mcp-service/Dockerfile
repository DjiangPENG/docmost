FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN pip install --no-cache-dir --timeout 180 --retries 5 -i https://pypi.tuna.tsinghua.edu.cn/simple \
    "mcp>=1.2,<2" fastapi uvicorn httpx cryptography
COPY app /app/app
RUN mkdir -p /data
EXPOSE 3060
CMD ["python", "-m", "uvicorn", "app.server:asgi_app", "--factory", "--host", "0.0.0.0", "--port", "3060"]
