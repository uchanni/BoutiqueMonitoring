FROM python:3.12-slim
WORKDIR /app
COPY payment_agent.py service_agent.py service_catalog.py ./
USER 65532:65532
CMD ["python", "-B", "-u", "service_agent.py"]
