# Repair API: forwards repair requests to the model server (Ollama) named by REPAIR_LLM_BASE_URL / REPAIR_MODEL.
FROM python:3.12-slim
WORKDIR /srv
COPY contracts contracts
COPY ml/repair_api ml/repair_api
RUN pip install --no-cache-dir ./contracts ./ml/repair_api && useradd -m app
USER app
EXPOSE 8100
CMD ["uvicorn", "repair_service.app:app", "--host", "0.0.0.0", "--port", "8100"]
