FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN pip install --no-cache-dir --timeout 180 --retries 5 -i https://pypi.tuna.tsinghua.edu.cn/simple \
    "fastapi>=0.115" "uvicorn[standard]>=0.30" "httpx>=0.27" "langgraph>=0.2" "psycopg[binary]>=3.2" pyjwt
COPY app /app/app
EXPOSE 3050
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "3050"]
