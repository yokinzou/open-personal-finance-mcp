FROM python:3.12-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN pip install --no-cache-dir \
    "fastapi>=0.115.0" \
    "uvicorn[standard]>=0.34.0" \
    "mcp>=2.0.0" \
    "pydantic>=2.10.0" \
    "python-multipart>=0.0.20" \
    "httpx>=0.28.0" \
    "pyjwt[crypto]>=2.9.0"

COPY pyproject.toml README.md ./
COPY src ./src

RUN pip install --no-cache-dir --no-deps .

EXPOSE 8000

CMD ["personal-finance-mcp"]
