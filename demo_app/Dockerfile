FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py session_worker.py session_admin.py ./
USER 10001:10001

CMD ["python", "app.py"]
