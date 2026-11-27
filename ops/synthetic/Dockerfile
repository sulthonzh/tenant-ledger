FROM python:3.11-slim
WORKDIR /srv
RUN pip install --no-cache-dir httpx==0.29.0 prometheus_client==0.26.0
COPY e2e_check.py .
CMD ["python", "e2e_check.py"]
