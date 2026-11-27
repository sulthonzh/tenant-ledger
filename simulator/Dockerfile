FROM python:3.11-slim
WORKDIR /srv
RUN pip install --no-cache-dir fastapi==0.165.0 uvicorn==0.54.0 httpx==0.29.0
COPY app.py .
COPY static/ static/
EXPOSE 8000
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000"]
