FROM node:22-bookworm-slim AS client
WORKDIR /build/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/index.html frontend/tsconfig.json frontend/vite.config.mjs ./
COPY frontend/src ./src
RUN npm run build

FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    IK5_APP_PROFILE=softline IK5_ENABLE_LLM=0 IK5_SOFTLINE_INDEX=/data/index.sqlite3
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY backend ./backend
COPY qa-data ./qa-data
COPY --from=client /build/frontend/dist ./frontend/dist
USER 10001:10001
EXPOSE 8059
HEALTHCHECK --interval=20s --timeout=3s CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8059/api/health',timeout=2).close()"]
CMD ["python", "-m", "uvicorn", "backend.unified:create_unified_app", "--factory", "--host", "0.0.0.0", "--port", "8059", "--no-proxy-headers"]
