FROM python:3.12-slim
WORKDIR /app
COPY src/collector/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY src/collector/*.py src/collector/
COPY src/agent/service_catalog.py src/agent/
COPY src/detection/ src/detection/
COPY src/dashboard/*.html src/dashboard/
USER 65532:65532
CMD ["python", "-B", "-m", "uvicorn", "src.collector.main:app", "--host", "0.0.0.0", "--port", "8000"]
