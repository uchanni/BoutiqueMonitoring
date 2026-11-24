FROM python:3.12-slim
WORKDIR /app
COPY payment_agent.py .
USER 65532:65532
CMD ["python", "-B", "-u", "payment_agent.py"]
