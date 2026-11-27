FROM python:3.11-slim
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY tenant_ledger/ tenant_ledger/
COPY pyproject.toml .
RUN useradd --create-home appuser && chown -R appuser:appuser /srv
USER appuser
EXPOSE 8000
CMD ["uvicorn", "tenant_ledger.main:app", "--host", "0.0.0.0", "--port", "8000"]
